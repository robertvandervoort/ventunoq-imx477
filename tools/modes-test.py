#!/usr/bin/env python3
"""Run the frame server's own setup code for one combination of settings and count what
the sensors then deliver. Root (it sets kernel camera routing).

usage: modes-test.py LINK_MHZ|max BITS FPS [FRAMES=60] [CAMERAS=0,1,2] [WxH]
prints one line per camera: what the service set, and frames a second counted by the kernel.
"""
import importlib.machinery, importlib.util, os, re, subprocess, sys, threading

link, bits, fps = sys.argv[1], sys.argv[2], sys.argv[3]
frames = int(sys.argv[4]) if len(sys.argv) > 4 else 60
wanted = [int(x) for x in (sys.argv[5] if len(sys.argv) > 5 else "0,1,2").split(",")]
os.environ.update(VQ_CAM_LINK_MHZ=link, VQ_CAM_BITS=bits, VQ_CAM_SENSOR_FPS=fps)
if len(sys.argv) > 6:
    w, h = sys.argv[6].split("x")
    os.environ.update(VQ_CAM_WIDTH=w, VQ_CAM_HEIGHT=h)
here = os.path.dirname(os.path.abspath(__file__))
path = os.path.join(here, "..", "server", "ventunoq-camera.py")
loader = importlib.machinery.SourceFileLoader("service", path)
spec = importlib.util.spec_from_loader("service", loader)
service = importlib.util.module_from_spec(spec)
sys.modules["service"] = service  # dataclasses look the module up by name
loader.exec_module(service)
service.logging.basicConfig(level="WARNING", format="   %(message)s")
cameras = [c for c in service.parse_cameras(service.CAMERAS_SPEC or service.detect_cameras()) if c.index in wanted]
service.check_settings(cameras)
paths = {c.index: service.configure_camera(c) for c in cameras}
results = {}

def stream(cam):
    p = paths[cam.index]
    r = subprocess.run(["v4l2-ctl", "-d", p.video, "--stream-mmap=4", f"--stream-count={frames}",
                        "--verbose", "--stream-to=/dev/null"], capture_output=True, text=True, timeout=120 + frames)
    out = r.stdout + r.stderr
    ts = [float(x) for x in re.findall(r"ts: (\d+\.\d+)", out)]
    seq = [int(x) for x in re.findall(r"seq:\s*(\d+)", out)]
    results[cam.index] = (len(ts), (len(ts) - 1) / (ts[-1] - ts[0]) if len(ts) > 1 else 0.0,
                          sum(1 for a, b in zip(seq, seq[1:]) if b != a + 1))

threads = [threading.Thread(target=stream, args=(c,)) for c in cameras]
[t.start() for t in threads]; [t.join() for t in threads]
for c in cameras:
    p = paths[c.index]; n, got, gaps = results[c.index]
    ok = "ok" if n == frames and gaps == 0 and abs(got - p.sensor_fps) < 0.05 else "FAIL"
    print(f"{ok} CAMERA{c.index} {c.sensor} {c.size[0]}x{c.size[1]} asked link {link} bits {bits} fps {fps} | "
          f"set {p.link_mhz} MHz {p.bits}-bit {p.sensor_fps:.3f} fps (most {p.sensor_fps_max:.2f}) | "
          f"counted {n} frames at {got:.3f} fps, lost {gaps}")
