#!/usr/bin/env python3
"""Serve frames from an Arduino VENTUNO Q's MIPI CSI cameras over HTTP.

No vendor camera stack. The kernel's open drivers (qcom-camss, i2c-qcom-cci, imx477,
imx708; see ../kernel) deliver raw sensor frames. ../capture/vq-camera.c sets exposure
and gain and turns each frame into a colour JPEG of the sensor's full size. This server
starts and stops that program and hands out its pictures, so another machine can use the
cameras without any camera software of its own.

It streams on demand. A camera's capture starts on the first frame request and stops
when nobody has asked for VQ_CAM_IDLE_STOP_S seconds, so the board carries no camera load
while no one is looking.

Three settings pick how the sensors run (docs/LINK-RATES.md has the table of what each
combination gives):

    VQ_CAM_LINK_MHZ     the fastest link frequency a camera may use: "max" or MHz
    VQ_CAM_BITS         raw bit depth: 10 or 12
    VQ_CAM_SENSOR_FPS   frames a second the sensors deliver

VQ_CAM_PICTURE_FPS is a different thing: how many of those frames a second this
server turns into JPEGs.

    GET /health                       liveness, no camera work
    GET /status                       the cameras this server offers, and their state
    GET /frame.jpg?camera=<id>        the newest JPEG (starts the stream if needed)

Settings are environment variables; docs/REFERENCE.md lists them. Set VQ_CAM_TOKEN to
require the header "x-camera-token" on /status and /frame.jpg. Runs as root: it sets the
kernel's camera routing and the sensor controls. Python 3 standard library only.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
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

BIND = os.getenv("VQ_CAM_BIND", "127.0.0.1")
PORT = int(os.getenv("VQ_CAM_PORT", "8088"))
# One entry per camera: "<camera id>|<connector number>|<sensor>|<label>", joined by ";".
# The connector number is the one printed on the board (CAMERA0, CAMERA1, CAMERA2); it
# is also the number of the receiver (msm_csiphyN) the sensor is wired to. The sensor is
# a key of SENSORS below. Not set: every sensor the kernel found, see detect_cameras().
CAMERAS_SPEC = os.getenv("VQ_CAMERAS", "").strip()


@dataclass(frozen=True)
class Sensor:
    # Modes of the sensor's kernel driver: size -> the raw bit depths it has at that
    # size. The first one is the whole sensor, no binning, no crop.
    modes: dict[tuple[int, int], tuple[int, ...]]
    # 3x3 colour matrix, row by row, from white-balanced sensor colour to sRGB:
    # Raspberry Pi's published matrix for about 4600 K (their tuning files imx477.json
    # and imx708.json), made for their own infrared filters.
    colour_matrix: str


SENSORS = {
    # 4056 x 3040 on two lanes at 1050 MHz: up to 31.59 frames a second in 10-bit,
    # 26.58 in 12-bit (measured 2026-12-13).
    "imx477": Sensor(
        modes={
            (4056, 3040): (10, 12),
            (2028, 1520): (10, 12),
            (2028, 1080): (10, 12),
            (1332, 990): (10,),
        },
        colour_matrix="2.1542,-0.9814,-0.1728,-0.3813,2.1476,-0.7663,-0.1007,-0.5438,1.6445",
    ),
    # 4608 x 2592 on two lanes at 960 MHz: up to 30.04 frames a second (measured
    # 2026-12-13). The sensor's raw output is 10-bit only.
    "imx708": Sensor(
        modes={
            (4608, 2592): (10,),
            (2304, 1296): (10,),
            (1536, 864): (10,),
        },
        colour_matrix="1.5297,-0.3517,-0.1780,-0.2831,1.6710,-0.3879,0.0169,-0.5721,1.5552",
    ),
}
# The picture size picks the sensor mode. Unset: each sensor's whole picture. Set: that
# size on every camera, and every camera's sensor must have a mode of that size.
WIDTH = int(os.getenv("VQ_CAM_WIDTH", "0"))
HEIGHT = int(os.getenv("VQ_CAM_HEIGHT", "0"))
# Each receiver feeds one decoder and one capture node. Measured with three cameras
# running at once (2026-12-13): connector 0 through csid1/vfe1, connector 1 through
# csid0/vfe0, connector 2 through csid2/vfe2 (one of the small "lite" pairs).
ROUTES = {0: (1, 1), 1: (0, 0), 2: (2, 2)}
# How the sensors run. Three settings, the same for every camera.
#
# The fastest link frequency a camera may use, in MHz, or "max". Each camera takes the
# highest one its driver offers that is not above this (IMX477: 450, 750, 900, 1050;
# IMX708: 450, 960). Bits per second on one lane = 2 x the link frequency.
LINK_MHZ = os.getenv("VQ_CAM_LINK_MHZ", "max").strip().lower()
# Raw bit depth, 10 or 12. A sensor mode that does not have it uses the one it has (the
# IMX708 is 10-bit only). 12-bit frames are a fifth bigger, so fewer fit down the link.
BITS = int(os.getenv("VQ_CAM_BITS", "10"))
# Frames a second the sensors deliver. If the link cannot carry that many at the chosen
# bit depth, the camera runs at the next usual rate below (STEP_RATES) and says so in
# the log and in /status.
SENSOR_FPS = float(os.getenv("VQ_CAM_SENSOR_FPS", "30"))
STEP_RATES = (120, 90, 60, 50, 40, 30, 25, 20, 15, 10, 5, 2, 1)
# Most pictures a second to turn into JPEGs. Each full-size picture costs about 0.4 s of
# processor time, so this is a ceiling on the load, not the sensors' frame rate.
PICTURE_FPS = float(os.getenv("VQ_CAM_PICTURE_FPS", "5"))
JPEG_QUALITY = int(os.getenv("VQ_CAM_JPEG_QUALITY", "90"))
IDLE_STOP_S = float(os.getenv("VQ_CAM_IDLE_STOP_S", "10"))
FIRST_FRAME_TIMEOUT_S = float(os.getenv("VQ_CAM_FIRST_FRAME_TIMEOUT_S", "8"))
STALL_S = float(os.getenv("VQ_CAM_STALL_S", "5"))
# White balance, as red, green and blue gains on the raw sensor values, or "auto" for a
# grey-world estimate from each frame. Fixed gains keep the colour from shifting with
# what is in view, which is what calibration wants.
WB_GAINS = os.getenv("VQ_CAM_WB_GAINS", "auto").strip()
# 3x3 colour matrix, row by row, from white-balanced sensor colour to sRGB. Unset: each
# sensor's own (SENSORS). Set: that matrix on every camera.
COLOUR_MATRIX = os.getenv("VQ_CAM_COLOUR_MATRIX", "").strip()
# Exposure target: the mean of the green channel as a share of full scale.
EXPOSURE_TARGET = float(os.getenv("VQ_CAM_EXPOSURE_TARGET", "0.15"))
CAPTURE_BIN = os.getenv("VQ_CAM_CAPTURE_BIN", "/usr/local/bin/vq-camera")
STATE_DIR = os.getenv("VQ_CAM_STATE_DIR", "/run/ventunoq-camera")

BOUNDARY = b"vqframe"


@dataclass(frozen=True)
class CameraConfig:
    camera_id: str
    index: int  # connector number, also the receiver (msm_csiphyN)
    sensor: str  # key of SENSORS
    label: str

    @property
    def size(self) -> tuple[int, int]:
        """The picture size: the setting, or the sensor's whole picture."""
        if WIDTH or HEIGHT:
            return WIDTH, HEIGHT
        return next(iter(SENSORS[self.sensor].modes))

    @property
    def colour_matrix(self) -> str:
        return COLOUR_MATRIX or SENSORS[self.sensor].colour_matrix


@dataclass(frozen=True)
class CapturePath:
    video: str  # /dev/videoN, the capture node
    sensor: str  # /dev/v4l-subdevN, the sensor's controls
    link_mhz: int  # link frequency in use
    bits: int  # raw bit depth in use
    sensor_fps: float  # frames a second the sensor delivers
    sensor_fps_max: float  # the most this link and bit depth can carry at this size


def parse_cameras(spec: str) -> list[CameraConfig]:
    cameras: list[CameraConfig] = []
    for entry in spec.split(";"):
        entry = entry.strip()
        if not entry:
            continue
        parts = [part.strip() for part in entry.split("|")]
        if len(parts) != 4 or not parts[0] or not parts[3]:
            raise ValueError(f"bad camera entry {entry!r}, want 'id|index|sensor|label'")
        if parts[2] not in SENSORS:
            raise ValueError(f"camera entry {entry!r}: no sensor {parts[2]!r}, "
                             f"have {', '.join(SENSORS)}")
        cameras.append(CameraConfig(parts[0], int(parts[1]), parts[2], parts[3]))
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


def detect_cameras() -> str:
    """A camera entry for every connector whose receiver has a known sensor linked to it,
    read from the kernel's media graph. The ids come out as "ventunoq:camera0-imx477"."""
    topology = _run(["media-ctl", "-d", find_media_device(), "-p"])
    entries = []
    index = None
    for line in topology.splitlines():
        if line.startswith("- entity"):
            match = re.search(r": msm_csiphy(\d+) ", line)
            index = int(match.group(1)) if match else None
        elif index in ROUTES:
            match = re.search(r'<- "(\w+)', line)
            if match and match.group(1) in SENSORS:
                model = match.group(1)
                entries.append(f"ventunoq:camera{index}-{model}|{index}|{model}|"
                               f"VENTUNO Q CAMERA{index} {model.upper()}")
                index = None
    if not entries:
        raise RuntimeError("the kernel lists no IMX477 or IMX708 on any connector "
                           "(media-ctl -p shows what it found)")
    return ";".join(entries)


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


def wb_argument() -> str:
    gains = parse_wb_gains(WB_GAINS)
    if gains is None:
        return "auto"
    red, green, blue = gains
    return f"{red / green:.4f},{blue / green:.4f}"


def check_settings(cameras: list[CameraConfig]) -> None:
    for cam in cameras:
        modes = SENSORS[cam.sensor].modes
        if cam.size not in modes:
            sizes = ", ".join(f"{w}x{h}" for w, h in modes)
            raise ValueError(f"{cam.camera_id}: no {cam.sensor} mode {cam.size[0]}x"
                             f"{cam.size[1]}; the driver has {sizes}")
        if cam.index not in ROUTES:
            raise ValueError(f"{cam.camera_id}: connector {cam.index} has no route set up")
        if len(cam.colour_matrix.split(",")) != 9:
            raise ValueError("the colour matrix needs nine numbers")
    wb_argument()
    if BITS not in (10, 12):
        raise ValueError(f"VQ_CAM_BITS is {BITS}, want 10 or 12")
    if LINK_MHZ != "max" and not LINK_MHZ.isdigit():
        raise ValueError(f"VQ_CAM_LINK_MHZ is {LINK_MHZ!r}, want 'max' or a number of MHz")
    if not 1 <= SENSOR_FPS <= STEP_RATES[0]:
        raise ValueError(f"VQ_CAM_SENSOR_FPS is {SENSOR_FPS:g}, want 1 to {STEP_RATES[0]}")
    if not 0 < PICTURE_FPS <= SENSOR_FPS:
        raise ValueError(f"VQ_CAM_PICTURE_FPS is {PICTURE_FPS:g}, want more than 0 and "
                         f"no more than VQ_CAM_SENSOR_FPS ({SENSOR_FPS:g})")
    if not 0.02 <= EXPOSURE_TARGET <= 0.6:
        raise ValueError(f"exposure target {EXPOSURE_TARGET} out of range 0.02 to 0.6")


def _run(args: list[str]) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=20).stdout


def find_media_device() -> str:
    for name in sorted(os.listdir("/dev")):
        if not name.startswith("media"):
            continue
        try:
            if "msm_csid0" in _run(["media-ctl", "-d", f"/dev/{name}", "-p"]):
                return f"/dev/{name}"
        except (subprocess.SubprocessError, OSError):
            continue
    raise RuntimeError("the open camera driver (qcom-camss) is not loaded")


_CONTROL_LINE = re.compile(r"^\s*(\w+) 0x[0-9a-f]+ \((\w+)\)\s*:\s*(.*)$")
_MENU_LINE = re.compile(r"^\s+(\d+): (\d+) \(0x")


def sensor_controls(subdev: str) -> dict[str, dict]:
    """The sensor's controls as the kernel reports them: name -> {min, max, value, ...},
    with "menu" (index -> number) for the link frequency."""
    controls: dict[str, dict] = {}
    last: Optional[dict] = None
    for line in _run(["v4l2-ctl", "-d", subdev, "-L"]).splitlines():
        match = _CONTROL_LINE.match(line)
        if match:
            last = {"menu": {}}
            for field in match.group(3).split():
                key, _, value = field.partition("=")
                if value.lstrip("-").isdigit():
                    last[key] = int(value)
            controls[match.group(1)] = last
            continue
        match = _MENU_LINE.match(line)
        if match and last is not None:
            last["menu"][int(match.group(1))] = int(match.group(2))
    return controls


def set_link(config: CameraConfig, subdev: str) -> int:
    """Pick the link frequency: the highest the driver offers that the setting allows.
    Returns it in MHz."""
    menu = sensor_controls(subdev)["link_frequency"]["menu"]
    offered = sorted((hz // 1_000_000, index) for index, hz in menu.items())
    allowed = [item for item in offered if LINK_MHZ == "max" or item[0] <= int(LINK_MHZ)]
    if not allowed:
        raise RuntimeError(
            f"{config.sensor} offers link frequencies {', '.join(str(m) for m, _ in offered)} "
            f"MHz; VQ_CAM_LINK_MHZ is {LINK_MHZ}")
    mhz, index = allowed[-1]
    if len(offered) > 1:  # with one entry the driver makes the control read-only
        _run(["v4l2-ctl", "-d", subdev, "-c", f"link_frequency={index}"])
    return mhz


def set_sensor_fps(config: CameraConfig, subdev: str, link_mhz: int, bits: int) -> tuple[float, float]:
    """Set the frame length so the sensor delivers SENSOR_FPS frames a second, or the next
    usual rate below if the link cannot carry that many. Returns (rate set, most possible).

    frames a second = pixel rate / (line length x frame length); the line length is fixed
    by the link frequency and bit depth, the frame length is height + vertical blanking."""
    width, height = config.size
    controls = sensor_controls(subdev)
    pixel_rate = controls["pixel_rate"]["value"]
    line_length = width + controls["horizontal_blanking"]["value"]
    blanking = controls["vertical_blanking"]
    fps_max = pixel_rate / (line_length * (height + blanking["min"]))
    fps = SENSOR_FPS
    if fps > fps_max:
        fps = next(rate for rate in STEP_RATES if rate <= fps_max)
        LOG.warning(
            "%s: %s at %d MHz, %d-bit, %dx%d carries at most %.2f frames a second; "
            "running at %g, not the %g asked for",
            config.camera_id, config.sensor, link_mhz, bits, width, height, fps_max,
            fps, SENSOR_FPS)
    frame_length = round(pixel_rate / (line_length * fps))
    vblank = min(max(frame_length - height, blanking["min"]), blanking["max"])
    _run(["v4l2-ctl", "-d", subdev, "-c", f"vertical_blanking={vblank}"])
    return pixel_rate / (line_length * (height + vblank)), fps_max


def configure_camera(config: CameraConfig) -> CapturePath:
    """Route the camera's connector to its capture node, pick the link frequency, set
    the sensor mode on every stage and set the frame rate. The settings are kept by the
    kernel until the drivers reload, so this runs before every stream start and costs
    well under a second."""
    index = config.index
    width, height = config.size
    csid, vfe = ROUTES[index]
    media = find_media_device()
    topology = _run(["media-ctl", "-d", media, "-p"])
    sensor = ""
    in_phy = False
    for line in topology.splitlines():
        if line.startswith("- entity"):
            in_phy = f": msm_csiphy{index} " in line
        elif in_phy and f'<- "{config.sensor}' in line:
            # The kernel names the entity after the sensor: "imx477 16-001a", "imx708".
            sensor = line.split('"')[1]
            break
    if not sensor:
        raise RuntimeError(f"no {config.sensor} found on connector {index}")
    depths = SENSORS[config.sensor].modes[(width, height)]
    bits = BITS if BITS in depths else depths[0]
    code = f"SRGGB{bits}_1X{bits}"
    fourcc = {10: "pRAA", 12: "pRCC"}[bits]  # MIPI-packed raw Bayer
    phy, dec, out = f"msm_csiphy{index}", f"msm_csid{csid}", f"msm_vfe{vfe}_rdi0"
    subdev = _run(["media-ctl", "-d", media, "-e", sensor]).strip()
    # The link frequency first: the driver works out the shortest line from it when the
    # mode is set.
    link_mhz = set_link(config, subdev)
    _run(["media-ctl", "-d", media, "-l", f'"{phy}":1->"{dec}":0[1]'])
    _run(["media-ctl", "-d", media, "-l", f'"{dec}":1->"{out}":0[1]'])
    fmt = f"[fmt:{code}/{width}x{height} field:none]"
    for pad in (f'"{sensor}":0', f'"{phy}":0', f'"{phy}":1', f'"{dec}":0', f'"{dec}":1',
                f'"{out}":0', f'"{out}":1'):
        _run(["media-ctl", "-d", media, "-V", f"{pad} {fmt}"])
    video = _run(["media-ctl", "-d", media, "-e", f"msm_vfe{vfe}_video0"]).strip()
    _run(["v4l2-ctl", "-d", video,
          f"--set-fmt-video=width={width},height={height},pixelformat={fourcc}"])
    sensor_fps, sensor_fps_max = set_sensor_fps(config, subdev, link_mhz, bits)
    return CapturePath(video=video, sensor=subdev, link_mhz=link_mhz, bits=bits,
                       sensor_fps=sensor_fps, sensor_fps_max=sensor_fps_max)


def capture_args(config: CameraConfig, path: CapturePath) -> list[str]:
    return [
        CAPTURE_BIN,
        "--device", path.video,
        "--sensor", path.sensor,
        "--fps", f"{PICTURE_FPS:g}",
        "--quality", str(JPEG_QUALITY),
        "--wb", wb_argument(),
        "--ccm", config.colour_matrix,
        "--target", f"{EXPOSURE_TARGET:g}",
        # Exposure is counted in lines, and a line's duration follows the link frequency
        # and bit depth, so each combination remembers its own.
        "--state", os.path.join(
            STATE_DIR, f"camera{config.index}-{path.link_mhz}mhz-{path.bits}bit.exposure"),
    ]


class CameraStream:
    def __init__(self, config: CameraConfig) -> None:
        self.config = config
        self._device = ""
        self._path: Optional[CapturePath] = None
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
        path = configure_camera(self.config)
        self._device = path.video
        self._path = path
        proc = subprocess.Popen(
            capture_args(self.config, path),
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._proc = proc
        LOG.info("%s: stream started (pid %d): %d MHz, %d-bit, %.2f frames a second",
                 self.config.camera_id, proc.pid, path.link_mhz, path.bits, path.sensor_fps)
        threading.Thread(
            target=self._read_frames,
            args=(proc,),
            name=f"read-{self.config.camera_id}",
            daemon=True,
        ).start()

    def _read_frames(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        try:
            while True:
                jpeg = read_multipart_jpeg(proc.stdout)
                if jpeg is None:
                    break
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
            # SIGINT lets the capture program stop the stream and save its exposure.
            try:
                os.killpg(proc.pid, signal.SIGINT)
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                LOG.warning("%s: capture ignored SIGINT, killing", self.config.camera_id)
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
                self._stop("capture exited")
                try:
                    self._start()
                except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
                    message = f"camera setup failed: {exc}"
                    with self._cond:
                        self._error = message
                    LOG.error("%s: %s", self.config.camera_id, message)
                    raise RuntimeError(message) from exc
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
            message = "camera capture exited with code %s before the first frame" % proc.returncode
        else:
            message = "no frame within %.0f s of starting the stream" % FIRST_FRAME_TIMEOUT_S
        self._fail(proc, message)
        raise RuntimeError(message)

    def _fail(self, proc: Optional[subprocess.Popen], message: str) -> None:
        """Stop the stream `proc` belongs to. No-op if that stream has already been
        replaced. The next request starts a fresh one."""
        with self._lifecycle:
            if proc is None or self._proc is not proc:
                return
            with self._cond:
                self._error = message
            LOG.error("%s: %s", self.config.camera_id, message)
            self._stop("failed")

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
        path = self._path
        with self._cond:
            return {
                "id": self.config.camera_id,
                "label": self.config.label,
                "source": "csi",
                "host": socket.gethostname(),
                "index": self.config.index,
                "device": self._device,
                "sensor": self.config.sensor,
                "width": self.config.size[0],
                "height": self.config.size[1],
                # How the sensor ran at the last stream start; null before the first.
                "link_mhz": path.link_mhz if path else None,
                "bits": path.bits if path else None,
                "sensor_fps": round(path.sensor_fps, 2) if path else None,
                "sensor_fps_max": round(path.sensor_fps_max, 2) if path else None,
                "sensor_fps_setting": SENSOR_FPS,
                "picture_fps": PICTURE_FPS,
                "white_balance_gains": WB_GAINS,
                "exposure_target": EXPOSURE_TARGET,
                "streaming": self._running(),
                "frames_total": self._frames_total,
                "starts_total": self._starts_total,
                "last_frame_age_ms": (
                    int((now - self._frame_at) * 1000) if self._frame_at else None
                ),
                "error": self._error,
            }


class Handler(BaseHTTPRequestHandler):
    server_version = "ventunoq-camera/2"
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
            self._send_json(401, {"ok": False, "error": "missing or wrong internal token"})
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
    cameras = parse_cameras(CAMERAS_SPEC or detect_cameras())
    check_settings(cameras)  # a bad setting stops the service here, not at the first frame
    os.makedirs(STATE_DIR, exist_ok=True)
    streams = {cam.camera_id: CameraStream(cam) for cam in cameras}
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
        "serving %s on http://%s:%d (sensors: link %s MHz, %d-bit, %g frames a second; "
        "up to %g pictures a second, idle stop %.0f s, white balance %s, exposure target %g)",
        ", ".join(f"{cam.camera_id} {cam.size[0]}x{cam.size[1]}" for cam in cameras),
        BIND, PORT, LINK_MHZ, BITS, SENSOR_FPS, PICTURE_FPS, IDLE_STOP_S, WB_GAINS,
        EXPOSURE_TARGET,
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
