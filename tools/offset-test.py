#!/usr/bin/env python3
"""How far apart are the free-running cameras, and how fast do they drift apart?
Sets the cameras up with the frame server's own code, streams FRAMES frames from each at once and
compares the kernel's capture timestamps. usage (root): offset-test.py [FRAMES=1800] [FPS=30]"""
import importlib.machinery, importlib.util, os, re, subprocess, sys, threading
frames = int(sys.argv[1]) if len(sys.argv) > 1 else 1800
os.environ.update(VQ_CAM_SENSOR_FPS=sys.argv[2] if len(sys.argv) > 2 else "30")
here = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("service", os.path.join(here, "..", "server", "ventunoq-camera.py"))
service = importlib.util.module_from_spec(importlib.util.spec_from_loader("service", loader))
sys.modules["service"] = service
loader.exec_module(service)
cameras = service.parse_cameras(service.CAMERAS_SPEC or service.detect_cameras())
paths = {c.index: service.configure_camera(c) for c in cameras}
stamps = {}
def stream(cam):
    r = subprocess.run(["v4l2-ctl", "-d", paths[cam.index].video, "--stream-mmap=4", f"--stream-count={frames}",
                        "--verbose", "--stream-to=/dev/null"], capture_output=True, text=True, timeout=120 + frames)
    stamps[cam.index] = [float(x) for x in re.findall(r"ts: (\d+\.\d+)", r.stdout + r.stderr)]
threads = [threading.Thread(target=stream, args=(c,)) for c in cameras]
[t.start() for t in threads]; [t.join() for t in threads]
ref = stamps[cameras[0].index]
period = (ref[-1] - ref[0]) / (len(ref) - 1)
print(f"reference CAMERA{cameras[0].index}: {len(ref)} frames, period {period*1e3:.4f} ms, "
      f"frame-to-frame jitter {max(abs((b-a)-period) for a, b in zip(ref, ref[1:]))*1e6:.0f} us worst")
for c in cameras[1:]:
    ts = stamps[c.index]
    def offset(t):  # distance to the nearest reference frame, folded into +-half a period
        d = (t - ref[0]) % period
        return d - period if d > period / 2 else d
    first, last = offset(ts[0]), offset(ts[-1])
    span = ts[-1] - ts[0]
    own = span / (len(ts) - 1)
    print(f"CAMERA{c.index} {c.sensor}: period {own*1e3:.4f} ms ({(own/period-1)*1e6:+.1f} ppm against the reference); "
          f"offset to the reference's frames {first*1e3:+.3f} ms at the start, {last*1e3:+.3f} ms after {span:.0f} s")
