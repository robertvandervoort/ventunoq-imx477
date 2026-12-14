#!/usr/bin/env python3
"""Serve frames from an Arduino VENTUNO Q's MIPI CSI camera over HTTP.

The cameras on this board are reached through Qualcomm's camera service (cam-server)
and the GStreamer element qtiqmmfsrc, not through V4L2, so another machine cannot open
them the way it opens a USB webcam. This small server hands out JPEG frames instead.

It streams on demand. A camera's pipeline starts on the first frame request and stops
when nobody has asked for VQ_CAM_IDLE_STOP_S seconds, so the board carries no camera
load while no one is looking.

    GET /health                       liveness, no camera work
    GET /status                       the cameras this server offers, and their state
    GET /frame.jpg?camera=<id>        the newest JPEG (starts the stream if needed)

Settings are environment variables, listed below with their defaults. Set
VQ_CAM_TOKEN to require the header "x-camera-token" on /status and /frame.jpg.
It needs root (or rights to restart cam-server.service) only for the automatic
cam-server restart; set VQ_CAM_RESTART_CAM_SERVER=0 to run without.

Python 3 standard library only. Tested with an IMX477 on CAMERA0; see ../docs/QUALCOMM-STACK.md.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import BinaryIO, Optional
from urllib.parse import parse_qs, urlparse

LOG = logging.getLogger("ventunoq-camera")

# Listens on this machine only by default. Set the board's address to serve others.
BIND = os.getenv("VQ_CAM_BIND", "127.0.0.1")
PORT = int(os.getenv("VQ_CAM_PORT", "8088"))
# One entry per camera: "<camera id>|<qtiqmmfsrc camera index>|<label>", joined by ";".
# The index is cam-server's, which is not the number printed next to the connector.
CAMERAS_SPEC = os.getenv(
    "VQ_CAMERAS",
    "camera0-imx477|1|CAMERA0 IMX477",
)
# The picture size picks the sensor mode. 1920 x 1080 picks the IMX477's binned mode,
# which works with the stock packages. Anything larger picks the full-size mode
# (4056 x 3040; 4000 x 3000 is the largest processed picture the board offers), and
# with qcom-chicdk-qcs9100 1.0.13+repack1 that mode delivers no frames at all: see
# README.md, "The full-resolution bug".
WIDTH = int(os.getenv("VQ_CAM_WIDTH", "1920"))
HEIGHT = int(os.getenv("VQ_CAM_HEIGHT", "1080"))
SENSOR_FPS = int(os.getenv("VQ_CAM_SENSOR_FPS", "30"))
FPS = int(os.getenv("VQ_CAM_FPS", "15"))
JPEG_QUALITY = int(os.getenv("VQ_CAM_JPEG_QUALITY", "90"))
IDLE_STOP_S = float(os.getenv("VQ_CAM_IDLE_STOP_S", "10"))
FIRST_FRAME_TIMEOUT_S = float(os.getenv("VQ_CAM_FIRST_FRAME_TIMEOUT_S", "8"))
STALL_S = float(os.getenv("VQ_CAM_STALL_S", "5"))
# The first frames after a start are garbage (measured: 5 sensor frames, before the
# exposure settles). This many output frames are dropped after every start.
WARMUP_FRAMES = int(os.getenv("VQ_CAM_WARMUP_FRAMES", "5"))
# A capture session that fails leaves cam-server unable to serve the next one. When a
# pipeline starts and delivers nothing, restart cam-server, at most this often.
RESTART_CAM_SERVER = os.getenv("VQ_CAM_RESTART_CAM_SERVER", "1") == "1"
CAM_SERVER_RESTART_MIN_GAP_S = 60.0
CAM_SERVER_SETTLE_S = 7.0
# White balance, as red, green and blue gains. The board's automatic white balance is
# wrong for this sensor (measured 2026-12-11 with the lens's infrared filter in place:
# "auto" turns a white board pink, R/G 1.16 and B/G 1.12), so the server sets the gains
# itself. The default was measured on one bench under one set of lights with the
# infrared filter in place: measure your own. Other light needs other gains, and so
# does the filter being out of the light path (1.25,1.0,1.75 under the same lights).
# "auto" hands white balance back to the board.
WB_GAINS = os.getenv("VQ_CAM_WB_GAINS", "1.65,1.0,2.05").strip()
# Exposure compensation for the board's automatic exposure, -12 to 12, 0 is the
# board's own target.
EXPOSURE_COMPENSATION = int(os.getenv("VQ_CAM_EXPOSURE_COMPENSATION", "0"))
# off | fast | hq. The board's own default is "fast", which smears fine detail.
NOISE_REDUCTION = os.getenv("VQ_CAM_NOISE_REDUCTION", "off").strip()

BOUNDARY = b"camframe"


@dataclass(frozen=True)
class CameraConfig:
    camera_id: str
    index: int
    label: str


def parse_cameras(spec: str) -> list[CameraConfig]:
    cameras: list[CameraConfig] = []
    for entry in spec.split(";"):
        entry = entry.strip()
        if not entry:
            continue
        parts = [part.strip() for part in entry.split("|")]
        if len(parts) != 3 or not parts[0] or not parts[2]:
            raise ValueError(f"bad camera entry {entry!r}, want 'id|index|label'")
        cameras.append(CameraConfig(parts[0], int(parts[1]), parts[2]))
    if not cameras:
        raise ValueError("no cameras configured")
    if len({cam.camera_id for cam in cameras}) != len(cameras):
        raise ValueError("camera ids must be unique")
    return cameras


def read_multipart_jpeg(stream: BinaryIO) -> Optional[bytes]:
    """Read the next part from a multipartmux stream. None at end of stream."""
    marker = b"--" + BOUNDARY
    while True:
        line = stream.readline()
        if not line:
            return None
        if line.strip() == marker:
            break
    length = -1
    while True:
        line = stream.readline()
        if not line:
            return None
        text = line.strip()
        if not text:
            break
        name, _, value = text.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value.strip())
    if length <= 0:
        return None
    data = stream.read(length)
    if len(data) != length:
        return None
    return data


def parse_wb_gains(spec: str) -> Optional[tuple[float, float, float]]:
    """Red, green and blue gains from "r,g,b". None for "auto"."""
    if spec.lower() == "auto":
        return None
    parts = [part.strip() for part in spec.split(",")]
    if len(parts) != 3:
        raise ValueError(f"bad white balance gains {spec!r}, want 'r,g,b' or 'auto'")
    red, green, blue = (float(part) for part in parts)
    if not all(0.1 <= gain <= 8.0 for gain in (red, green, blue)):
        raise ValueError(f"white balance gains {spec!r} out of range 0.1 to 8.0")
    return red, green, blue


def source_properties() -> list[str]:
    """The qtiqmmfsrc settings that shape the picture."""
    if NOISE_REDUCTION not in ("off", "fast", "hq"):
        raise ValueError(f"bad noise reduction {NOISE_REDUCTION!r}, want off, fast or hq")
    if not -12 <= EXPOSURE_COMPENSATION <= 12:
        raise ValueError(f"bad exposure compensation {EXPOSURE_COMPENSATION}, want -12 to 12")
    props = [
        f"noise-reduction={NOISE_REDUCTION}",
        f"exposure-compensation={EXPOSURE_COMPENSATION}",
    ]
    gains = parse_wb_gains(WB_GAINS)
    if gains is not None:
        red, green, blue = gains
        props += [
            "white-balance-mode=manual-rgb-gains",
            "manual-wb-settings=org.codeaurora.qcamera3.manualWB,"
            f"gains=<{red:.3f},{green:.3f},{blue:.3f}>;",
        ]
    return props


def pipeline_args(index: int) -> list[str]:
    return [
        "gst-launch-1.0", "-q", "-e",
        "qtiqmmfsrc", f"camera={index}", *source_properties(), "!",
        f"video/x-raw,format=NV12,width={WIDTH},height={HEIGHT},framerate={SENSOR_FPS}/1", "!",
        "queue", "leaky=downstream", "max-size-buffers=2", "!",
        "videorate", "drop-only=true", "!",
        f"video/x-raw,framerate={FPS}/1", "!",
        "jpegenc", f"quality={JPEG_QUALITY}", "!",
        "multipartmux", f"boundary={BOUNDARY.decode()}", "!",
        "fdsink", "fd=1",
    ]


class CamServer:
    """Rate-limited restart of the Qualcomm camera service."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_restart = 0.0

    def restart(self, reason: str) -> bool:
        if not RESTART_CAM_SERVER:
            return False
        with self._lock:
            now = time.monotonic()
            if self._last_restart and now - self._last_restart < CAM_SERVER_RESTART_MIN_GAP_S:
                return False
            self._last_restart = now
            LOG.warning("restarting cam-server: %s", reason)
            try:
                subprocess.run(
                    ["systemctl", "restart", "cam-server.service"],
                    check=True,
                    timeout=30,
                )
            except (subprocess.SubprocessError, OSError) as exc:
                LOG.error("cam-server restart failed: %s", exc)
                return False
            time.sleep(CAM_SERVER_SETTLE_S)
            return True


class CameraStream:
    def __init__(self, config: CameraConfig, cam_server: CamServer) -> None:
        self.config = config
        self._cam_server = cam_server
        self._cond = threading.Condition()
        self._proc: Optional[subprocess.Popen] = None
        self._jpeg: Optional[bytes] = None
        self._sequence = 0
        self._frame_at = 0.0
        self._started_at = 0.0
        self._last_request = 0.0
        self._frames_total = 0
        self._starts_total = 0
        self._error = ""
        # Serialises start and stop so two requests never launch two pipelines.
        self._lifecycle = threading.Lock()

    # -- pipeline lifecycle ------------------------------------------------

    def _running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _start(self) -> None:
        with self._cond:
            self._jpeg = None
            self._frame_at = 0.0
            self._error = ""
            self._started_at = time.monotonic()
            self._starts_total += 1
        proc = subprocess.Popen(
            pipeline_args(self.config.index),
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._proc = proc
        LOG.info("%s: stream started (pid %d)", self.config.camera_id, proc.pid)
        threading.Thread(
            target=self._read_frames,
            args=(proc,),
            name=f"read-{self.config.camera_id}",
            daemon=True,
        ).start()

    def _read_frames(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        skipped = 0
        try:
            while True:
                jpeg = read_multipart_jpeg(proc.stdout)
                if jpeg is None:
                    break
                if skipped < WARMUP_FRAMES:
                    skipped += 1
                    continue
                with self._cond:
                    if self._proc is not proc:
                        break
                    self._jpeg = jpeg
                    self._sequence += 1
                    self._frames_total += 1
                    self._frame_at = time.monotonic()
                    self._cond.notify_all()
        except (OSError, ValueError) as exc:
            LOG.warning("%s: frame reader stopped: %s", self.config.camera_id, exc)
        finally:
            with self._cond:
                self._cond.notify_all()

    def _stop(self, reason: str) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.poll() is None:
            # SIGINT with -e ends the capture session cleanly; a hard kill can leave
            # cam-server holding the session.
            try:
                os.killpg(proc.pid, signal.SIGINT)
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                LOG.warning("%s: pipeline ignored SIGINT, killing", self.config.camera_id)
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=5)
            except ProcessLookupError:
                pass
        if proc.stdout is not None:
            proc.stdout.close()
        LOG.info("%s: stream stopped (%s)", self.config.camera_id, reason)

    def stop(self, reason: str) -> None:
        with self._lifecycle:
            self._stop(reason)

    # -- requests ----------------------------------------------------------

    def get_frame(self) -> tuple[bytes, int, float]:
        """Newest frame as (jpeg, sequence, age in seconds). Starts the stream."""
        with self._lifecycle:
            self._last_request = time.monotonic()
            if not self._running():
                self._stop("pipeline exited")
                self._start()
            proc = self._proc
        deadline = time.monotonic() + FIRST_FRAME_TIMEOUT_S
        with self._cond:
            while self._jpeg is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._proc is not proc or proc.poll() is not None:
                    break
                self._cond.wait(timeout=min(remaining, 0.5))
            if self._jpeg is not None:
                return self._jpeg, self._sequence, time.monotonic() - self._frame_at
        if proc is not None and proc.poll() is not None:
            message = "camera pipeline exited with code %s before the first frame" % proc.returncode
        else:
            message = "no frame within %.0f s of starting the stream" % FIRST_FRAME_TIMEOUT_S
        self._fail(proc, message)
        raise RuntimeError(message)

    def _fail(self, proc: Optional[subprocess.Popen], message: str) -> None:
        """Stop the stream `proc` belongs to and recover cam-server. No-op if that
        stream has already been replaced."""
        with self._lifecycle:
            if proc is None or self._proc is not proc:
                return
            with self._cond:
                self._error = message
            LOG.error("%s: %s", self.config.camera_id, message)
            self._stop("failed")
            self._cam_server.restart(f"{self.config.camera_id}: {message}")

    def supervise(self) -> None:
        """Called about once a second: stop an idle stream, recover a stalled one."""
        now = time.monotonic()
        with self._cond:
            proc = self._proc
            idle = now - self._last_request
            since_frame = now - self._frame_at if self._frame_at else None
            since_start = now - self._started_at
        if proc is None or proc.poll() is not None:
            return
        if idle > IDLE_STOP_S:
            self.stop("idle")
        elif since_frame is not None and since_frame > STALL_S:
            self._fail(proc, "stream stalled, no frame for %.0f s" % since_frame)
        elif since_frame is None and since_start > FIRST_FRAME_TIMEOUT_S + 2:
            self._fail(proc, "stream started but delivered no frame")

    def status(self) -> dict:
        now = time.monotonic()
        with self._cond:
            return {
                "id": self.config.camera_id,
                "label": self.config.label,
                "source": "csi",
                "host": socket.gethostname(),
                "index": self.config.index,
                "width": WIDTH,
                "height": HEIGHT,
                "fps": FPS,
                "white_balance_gains": WB_GAINS,
                "noise_reduction": NOISE_REDUCTION,
                "exposure_compensation": EXPOSURE_COMPENSATION,
                "streaming": self._running(),
                "frames_total": self._frames_total,
                "starts_total": self._starts_total,
                "last_frame_age_ms": (
                    int((now - self._frame_at) * 1000) if self._frame_at else None
                ),
                "error": self._error,
            }


class Handler(BaseHTTPRequestHandler):
    server_version = "ventunoq-camera/1"
    streams: dict[str, CameraStream] = {}
    token = ""

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib name
        LOG.debug("%s %s", self.address_string(), format % args)

    def _send(self, status: int, body: bytes, content_type: str, headers: Optional[dict] = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json")

    def _authorised(self) -> bool:
        if not self.token:
            return True
        provided = self.headers.get("x-camera-token", "")
        return hmac.compare_digest(provided, self.token)

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        url = urlparse(self.path)
        if url.path == "/health":
            self._send_json(200, {"ok": True})
            return
        if not self._authorised():
            self._send_json(401, {"ok": False, "error": "missing or wrong token"})
            return
        if url.path == "/status":
            self._send_json(
                200,
                {"ok": True, "cameras": [stream.status() for stream in self.streams.values()]},
            )
            return
        if url.path == "/frame.jpg":
            wanted = (parse_qs(url.query).get("camera") or [""])[0]
            stream = (
                self.streams.get(wanted) if wanted else next(iter(self.streams.values()))
            )
            if stream is None:
                self._send_json(404, {"ok": False, "error": f"unknown camera {wanted!r}"})
                return
            try:
                jpeg, sequence, age_s = stream.get_frame()
            except RuntimeError as exc:
                self._send_json(503, {"ok": False, "error": str(exc)})
                return
            self._send(
                200,
                jpeg,
                "image/jpeg",
                {
                    "X-Frame-Sequence": str(sequence),
                    "X-Frame-Age-Ms": str(int(age_s * 1000)),
                },
            )
            return
        self._send_json(404, {"ok": False, "error": "not found"})


def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(levelname)s %(message)s",
        stream=sys.stdout,
    )
    cameras = parse_cameras(CAMERAS_SPEC)
    source_properties()  # a bad setting stops the service here, not at the first frame
    cam_server = CamServer()
    streams = {cam.camera_id: CameraStream(cam, cam_server) for cam in cameras}
    Handler.streams = streams
    Handler.token = os.getenv("VQ_CAM_TOKEN", "")

    stopping = threading.Event()

    def supervise() -> None:
        while not stopping.wait(1.0):
            for stream in streams.values():
                try:
                    stream.supervise()
                except Exception:  # keep the supervisor alive whatever a stream does
                    LOG.exception("%s: supervise failed", stream.config.camera_id)

    threading.Thread(target=supervise, name="supervise", daemon=True).start()

    httpd = ThreadingHTTPServer((BIND, PORT), Handler)
    httpd.daemon_threads = True

    def shutdown(signum, _frame) -> None:
        LOG.info("signal %d, stopping", signum)
        stopping.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    LOG.info(
        "serving %s on http://%s:%d (%dx%d, %d fps, idle stop %.0f s, "
        "white balance gains %s, noise reduction %s)",
        ", ".join(cam.camera_id for cam in cameras),
        BIND, PORT, WIDTH, HEIGHT, FPS, IDLE_STOP_S, WB_GAINS, NOISE_REDUCTION,
    )
    try:
        httpd.serve_forever()
    finally:
        for stream in streams.values():
            stream.stop("service stopping")
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
