#!/usr/bin/env python3
"""Hardware sync test for the IMX477s (../docs/SYNC.md): set the driver's sync switch,
stream from the cameras at once and compare the kernel's capture timestamps. Sets the
cameras up with the frame server's own code; stop the frame server first.

usage (root): sync-test.py MODE [FRAMES=300] [CAMERAS=0,1] [WAIT_S=20]

MODE is written to /sys/module/imx477/parameters/trigger_mode before the cameras start and
set back to 0 afterwards: 0 = each camera runs by itself, 1 = source (drives the XVS pin;
refused once the device tree names a source, see below), 2 = sink (starts each frame on the pulse on its XVS pin). A camera whose device-tree node
has a `trigger-mode` property keeps that value whatever MODE is.

Each camera's stream is given WAIT_S seconds plus the time FRAMES frames take; a camera
that delivers nothing in that time is reported with 0 frames (a sink with no pulse).

With MODE 2, each sink's frame-length setting is made SYNC_TEST_SINK_LINES lines longer
(negative: shorter) than the source's. The default is the frame server's own: 2 lines
shorter (-2). SYNC_TEST_SINK_LINES=0 gives equal settings, which skip a frame now and
then (../docs/SYNC.md says why).

With SYNC_TEST_DUMP=prefix in the environment, every frame's sequence number and kernel
timestamp go to prefix-cameraN.csv.
"""
import importlib.machinery, importlib.util, os, re, subprocess, sys, threading

mode = int(sys.argv[1])
frames = int(sys.argv[2]) if len(sys.argv) > 2 else 300
wanted = [int(x) for x in (sys.argv[3] if len(sys.argv) > 3 else "0,1").split(",")]
wait_s = float(sys.argv[4]) if len(sys.argv) > 4 else 20
PARAM = "/sys/module/imx477/parameters/trigger_mode"
here = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader(
    "service", os.path.join(here, "..", "server", "ventunoq-camera.py"))
service = importlib.util.module_from_spec(importlib.util.spec_from_loader("service", loader))
sys.modules["service"] = service
loader.exec_module(service)
cameras = [c for c in service.parse_cameras(service.CAMERAS_SPEC or service.detect_cameras())
           if c.index in wanted]
sink_lines = int(os.environ.get("SYNC_TEST_SINK_LINES", str(-service.SYNC_SINK_LINES)))


def of_mode(subdev: str) -> str:
    """The sensor's device-tree trigger-mode, or 'none'."""
    node = os.path.realpath(f"/sys/class/video4linux/{os.path.basename(subdev)}/device/of_node")
    try:
        return str(int.from_bytes(open(node + "/trigger-mode", "rb").read(), "big"))
    except OSError:
        return "none"


# With the sync wire in, two sources would drive the same wire against each other.
# A device tree made with --sync gives the source `trigger-mode`; refuse MODE 1 then.
if mode == 1 and any(of_mode(f"/dev/v4l-subdev{n}") != "none" for n in range(32)
                     if os.path.exists(f"/sys/class/video4linux/v4l-subdev{n}")):
    sys.exit("refused: this device tree already names a sync source, and MODE 1 would make "
             "every other IMX477 a source too (two outputs on one wire)")
stamps = {}
try:
    open(PARAM, "w").write(str(mode))
    paths = {c.index: service.configure_camera(c) for c in cameras}
    if mode == 2 and sink_lines:
        # Change the sinks' frame length by sink_lines lines (the control is vertical_blanking).
        for c in cameras:
            sub = paths[c.index].sensor
            if of_mode(sub) != "none":
                continue
            now = int(subprocess.run(["v4l2-ctl", "-d", sub, "--get-ctrl", "vertical_blanking"],
                                     capture_output=True, text=True).stdout.split(":")[1])
            subprocess.run(["v4l2-ctl", "-d", sub, "--set-ctrl", f"vertical_blanking={now + sink_lines}"], check=True)
            print(f"CAMERA{c.index} sink: vertical_blanking {now} -> {now + sink_lines} lines")

    def stream(cam):
        limit = wait_s + frames / paths[cam.index].sensor_fps
        r = subprocess.run(["timeout", f"{limit:.0f}", "v4l2-ctl", "-d", paths[cam.index].video,
                            "--stream-mmap=4", f"--stream-count={frames}", "--verbose",
                            "--stream-to=/dev/null"], capture_output=True, text=True)
        out = r.stdout + r.stderr
        stamps[cam.index] = ([float(x) for x in re.findall(r"ts: (\d+\.\d+)", out)],
                             [int(x) for x in re.findall(r"seq:\s*(\d+)", out)])

    threads = [threading.Thread(target=stream, args=(c,)) for c in cameras]
    [t.start() for t in threads]; [t.join() for t in threads]
finally:
    open(PARAM, "w").write("0")

print(f"trigger_mode parameter {mode}; " + "; ".join(
    f"CAMERA{c.index} device tree trigger-mode {of_mode(paths[c.index].sensor)}" for c in cameras))
for c in cameras:
    ts, seq = stamps[c.index]
    if len(ts) < 2:
        print(f"CAMERA{c.index} {c.sensor}: {len(ts)} frames")
        continue
    lost = (seq[-1] - seq[0] + 1) - len(seq)
    period = (ts[-1] - ts[0]) / (len(ts) - 1)
    worst = max(abs((b - a) - period) for a, b in zip(ts, ts[1:]))
    print(f"CAMERA{c.index} {c.sensor}: {len(ts)} frames, lost {lost}, {1 / period:.3f} a second, "
          f"period {period * 1e3:.4f} ms, frame-to-frame jitter {worst * 1e6:.0f} us worst")
    gaps = [f"{(y - x) * 1e3:.2f}" for x, y in zip(ts, ts[1:6])]
    print(f"  first frame at {ts[0]:.6f} s, first gaps {' '.join(gaps)} ms")
if os.environ.get("SYNC_TEST_DUMP"):  # every frame's sequence number and timestamp, one file per camera
    for c in cameras:
        with open(f"{os.environ['SYNC_TEST_DUMP']}-camera{c.index}.csv", "w") as f:
            f.write("seq,timestamp_s\n")
            f.writelines(f"{q},{t:.6f}\n" for t, q in zip(*stamps[c.index]))
SETTLE = 60  # frames left out of the "settled" figures: the first two seconds after the start
ref_cam = cameras[0]
ref = stamps[ref_cam.index][0]
if len(ref) > 1:
    for c in cameras[1:]:
        ts = stamps[c.index][0]
        if len(ts) < 2:
            continue
        # Each frame against the reference frame nearest to it in time.
        offs = [t - min(ref, key=lambda r: abs(r - t)) for t in ts]
        print(f"CAMERA{c.index} against CAMERA{ref_cam.index}: offset {offs[0] * 1e3:+.3f} ms at the start, "
              f"{offs[-1] * 1e3:+.3f} ms at the end, between {min(offs) * 1e3:+.3f} and {max(offs) * 1e3:+.3f} ms "
              f"over {ts[-1] - ts[0]:.0f} s")
        first_10 = " ".join(f"{o * 1e3:+.3f}" for o in offs[:10])
        print(f"  first 10 frames, ms: {first_10}")
        late = offs[SETTLE:]
        if len(late) > 1:
            mean = sum(late) / len(late)
            sd = (sum((o - mean) ** 2 for o in late) / len(late)) ** 0.5
            print(f"  after the first {SETTLE} frames ({len(late)} frames): mean {mean * 1e6:+.1f} us, "
                  f"spread (standard deviation) {sd * 1e6:.1f} us, between {min(late) * 1e6:+.1f} and {max(late) * 1e6:+.1f} us")
