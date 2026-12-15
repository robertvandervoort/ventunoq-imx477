#!/usr/bin/env python3
"""Does a sync sink wait for the pulse with its shutter open?

Stop the frame server first. A Raspberry Pi engineer (forum name 6by9,
forums.raspberrypi.com p=1708041, 2020-08-05) describes
the IMX477 sink like this: the pulse on XVS starts the readout; the exposure of the next frame
starts a set number of lines after the pulse; if the next pulse comes later than the sink
expects, the exposure runs on until it comes. If that is right, a sink whose frame is N lines
shorter than the source's is exposed N lines longer than its exposure control says.

This test checks that (measured: it is not so, ../docs/SYNC.md). CAMERA0 is the source
(device tree made with --sync 0,1), CAMERA1 the sink. Both get a fixed
gain. The source keeps one exposure for the whole test, so its brightness shows whether the
light in the room changed. The sink is run with pairs of (exposure control, lines shorter):
the prediction is that brightness depends only on the sum of the two.

usage (root): sync-exposure-test.py OUTDIR [BASE_EXPOSURE_LINES=100] [GAIN=978] [ROWS_IN_A_BAND=20]

Brightness is the mean of the top 8 bits of every pixel of 6 raw frames (10-bit packed, the
format the capture node delivers), after 25 frames have gone by. Nothing is subtracted for the
black level, so compare runs with each other, not ratios against zero. It is printed for the
whole picture and for the sink's rows in bands of 20 from the first row read out: rows whose
exposure began before the pulse (the first rows) can behave differently from the rest.
"""
import importlib.machinery, importlib.util, os, subprocess, sys, threading

outdir = sys.argv[1]
base = int(sys.argv[2]) if len(sys.argv) > 2 else 100
gain = int(sys.argv[3]) if len(sys.argv) > 3 else 978
PARAM = "/sys/module/imx477/parameters/trigger_mode"
SKIP, KEEP = 25, 6
here = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader(
    "service", os.path.join(here, "..", "server", "ventunoq-camera.py"))
service = importlib.util.module_from_spec(importlib.util.spec_from_loader("service", loader))
sys.modules["service"] = service
loader.exec_module(service)
cams = {c.index: c for c in service.parse_cameras(service.CAMERAS_SPEC or service.detect_cameras())
        if c.index in (0, 1)}


def get(sub: str, name: str) -> int:
    out = subprocess.run(["v4l2-ctl", "-d", sub, "--get-ctrl", name], capture_output=True, text=True).stdout
    return int(out.split(":")[1])


def put(sub: str, **ctrls: int) -> None:
    for name, value in ctrls.items():
        subprocess.run(["v4l2-ctl", "-d", sub, "--set-ctrl", f"{name}={value}"], check=True)


BAND = int(sys.argv[4]) if len(sys.argv) > 4 else 20  # rows in a band
BANDS = 20  # bands reported from the first row read out; then the rest in one figure


def brightness(path: str, width: int, stride: int, size: int) -> tuple[float, list[float], float, int]:
    """Mean of the top 8 bits of each pixel over every whole frame in the file: whole picture,
    each band of BAND rows from the first row read out, the rows below the bands; and the frame count."""
    used = width * 5 // 4  # 10-bit packed: 4 pixels in 5 bytes, the 5th holds the low bits
    per_row = used - used // 5
    rows = size // stride
    sums = [0] * rows
    frames = 0
    with open(path, "rb") as f:
        while len(frame := f.read(size)) == size:
            frames += 1
            for k in range(rows):
                r = frame[k * stride:k * stride + used]
                sums[k] += sum(r) - sum(r[4::5])
    if not frames:
        return float("nan"), [], float("nan"), 0
    n = frames * per_row
    bands = [sum(sums[b * BAND:(b + 1) * BAND]) / (n * BAND) for b in range(BANDS)]
    rest = sum(sums[BAND * BANDS:]) / (n * (rows - BAND * BANDS))
    return sum(sums) / (n * rows), bands, rest, frames


def run(sink_exposure: int, shorter: int):
    open(PARAM, "w").write("2")
    paths = {i: service.configure_camera(c) for i, c in cams.items()}
    src, snk = paths[0].sensor, paths[1].sensor
    put(snk, vertical_blanking=get(src, "vertical_blanking") - shorter)
    put(src, exposure=base, analogue_gain=gain)
    put(snk, exposure=sink_exposure, analogue_gain=gain)
    files = {i: os.path.join(outdir, f"cam{i}.raw") for i in paths}

    def stream(i: int, extra: int) -> None:
        subprocess.run(["timeout", "30", "v4l2-ctl", "-d", paths[i].video, "--stream-mmap=4",
                        f"--stream-skip={SKIP + extra}", f"--stream-count={KEEP}",
                        f"--stream-to={files[i]}"], capture_output=True)

    # The source runs 15 frames longer, so the sink has pulses until its last frame.
    threads = [threading.Thread(target=stream, args=(0, 15)), threading.Thread(target=stream, args=(1, 0))]
    [t.start() for t in threads]; [t.join() for t in threads]
    fmt = subprocess.run(["v4l2-ctl", "-d", paths[1].video, "--get-fmt-video"], capture_output=True, text=True).stdout
    width = int(fmt.split("Width/Height")[1].split(":")[1].split("/")[0])
    stride = int(fmt.split("Bytes per Line")[1].split(":")[1].split()[0])
    size = int(fmt.split("Size Image")[1].split(":")[1].split()[0])
    result = []
    for i in (0, 1):
        result.append(brightness(files[i], width, stride, size) if os.path.exists(files[i])
                      else (float("nan"), [], float("nan"), 0))
        if os.path.exists(files[i]):
            os.remove(files[i])
    return result


steps = [100, 163]  # how many lines shorter; 163 is the most the driver allows at 30 frames a second
plan = ([(base, 2)] + [(base + s - 2, 2) for s in steps] + [(base, s) for s in steps]
        + [(2 * base, steps[-1]), (base, 2)])
print(f"source: exposure {base} lines, gain {gain}, every run. sink: gain {gain}.")
print("sink exposure | sink lines shorter | sink whole picture | source whole picture | frames sink/source")
print(f"   then the sink's rows in bands of {BAND} from the first row read out, and the rows below row {BAND * BANDS}")
try:
    for exposure, shorter in plan:
        (s, _, _, ns), (k, bands, rest, nk) = run(exposure, shorter)
        print(f"{exposure:13d} | {shorter:18d} | {k:18.2f} | {s:20.2f} | {nk}/{ns}")
        print("   " + " ".join(f"{b:.1f}" for b in bands) + f" | rest {rest:.2f}", flush=True)
finally:
    # The frame server sets every sensor control again when it next starts a camera.
    open(PARAM, "w").write("0")
