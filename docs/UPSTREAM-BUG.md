# Bug report for the package owners

For the `ubuntu-qcom-iot` project on Launchpad (https://bugs.launchpad.net/ubuntu-qcom-iot),
which is where Qualcomm's "Ubuntu on Qualcomm IoT platforms" support page sends bugs in
these packages.

**Status: filed on 2026-12-12 as [bug #2192128](https://bugs.launchpad.net/ubuntu-qcom-iot/+bug/2192128).**
If you hit the same failure, mark the bug as affecting you there. A search of the tracker on 2026-12-11 for "imx477", "frame size error" and
"full resolution" had found no earlier report.

There is also a topic on the Arduino forum's VENTUNO Q category:
https://forum.arduino.cc/t/imx477-on-the-ventuno-q-1080p-works-full-resolution-4056x3040-does-not-cause-found/1471405

The text below is the report as filed. The filed one ends with a link to this repository.

---

**Title**

qcom-chicdk-qcs9100 1.0.13+repack1: rpi_imx477 full-size mode (4056x3040) delivers no frames, frame length 3085 is too short (CSID Frame Size Error, 3034 of 3040 lines)

**Text**

```
Summary

With an IMX477 on an Arduino VENTUNO Q, the sensor's full-size mode (4056x3040)
never delivers a frame. The IFE CSID drops every frame with a frame size error:
the sensor sends 3034 lines, the mode says 3040. The 1920x1080 mode works.

The cause is the frame length of the full-size mode in the rpi_imx477 sensor
module files: 3085 lines. Changing only that value to 3111 makes the mode work.

System

Board:    Arduino VENTUNO Q (QCS8275), Ubuntu 24.04.5, kernel 6.8.0-1093-qcom
Sensor:   Sony IMX477 (Arducam B0270) on connector CAMERA0, seen as rpi_imx477
Packages: qcom-chicdk-qcs9100 1.0.13+repack1 (source qcom-camx)
          qcom-camera-server 1.8.1-0ubuntu2
          gstreamer1.0-plugins-qcom-qmmfsrc 2:0.1.3-0ubuntu1
          all from ppa:ubuntu-qcom-iot/qcom-ppa (noble)

Steps to reproduce

1. Connect an IMX477 to CAMERA0. 1920x1080 works:
   gst-launch-1.0 -e qtiqmmfsrc camera=1 ! \
     'video/x-raw,format=NV12,width=1920,height=1080,framerate=30/1' ! fakesink
2. Ask for anything larger, which selects sensor mode 0 (4056x3040):
   gst-launch-1.0 -e qtiqmmfsrc camera=1 ! \
     'video/x-raw,format=NV12,width=4000,height=3000,framerate=30/1' ! fakesink

Actual result

No frame arrives. The kernel log repeats, for every frame:

  CSID[1] Frame Size Error Expected[h: 3040 w: 4056] Actual[h: 3034 w: 4056]
  (ERROR_LINE_COUNT)

It is the same at 30, 15 and 10 fps, and for raw Bayer at 4056x3040. After the
failed session cam-server stops answering new clients until it is restarted.

Expected result

The full-size mode streams 4056x3040 (4000x3000 processed).

Cause

cam-server reports the mode as "modeIndex: 0 ... W=4056, H=3040, FPS:30". While it
streams, it writes a frame length of 3085 lines to the sensor with every exposure
update. From "journalctl -u cam-server":

  IMX477: FillExposure: addr: 0x340, value: 0xc
  IMX477: FillExposure: addr: 0x341, value: 0xd        (0x0C0D = 3085)

0x0340/0x0341 is FRM_LENGTH_LINES. 3085 lines leaves 45 lines of vertical blanking
for a 3040-line picture, and the sensor cuts the picture short by 6 lines.

Test

On a local copy of the sensor module files only the full-size mode's frame length
was changed (the value stored next to the line length of 9000), nothing else.
Measured with the sensor on CAMERA0 (the two csi0 files):

  frame length 3085 (as shipped)        3034 lines arrive, every frame dropped
  frame length 3087                     3036 lines arrive, every frame dropped
  frame length 3089, 3090, 3091, 3100   3040 lines arrive, frames flow
  frame length 3111                     3040 lines arrive, frames flow

With 3111, cam-server writes 0x340 = 0xc, 0x341 = 0x27, the kernel logs no frame
size error, NV12 4000x3000 streams at 30 fps, raw Bayer 4056x3040 works
(rows 3034 to 3039 hold picture), and the 1920x1080 mode still works.

3111 is also the value the mode's own register settings give 0x0340/0x0341 before
the exposure update replaces it, and with the line length of 9000 it comes to
30 fps by our calculation.

Request

Set the full-size mode's frame length to 3111 in the rpi_imx477 sensor module,
for all three camera connectors. All five shipped files carry 3085 next to the
line length of 9000:
  rpi_imx477_csi0, _csi0_exp, _csi1, _csi1_exp, _csi2
The csi1 and csi2 files differ from the csi0 files in 3 or 4 bytes, none of them
in the mode's timing, so CAMERA1 and CAMERA2 should fail the same way. With the
same change made in all five files, cam-server loads all of them and CAMERA0
streams at full size. No sensor was available on CAMERA1 or CAMERA2, so those
two connectors were not tested with a camera.

Other things seen with this sensor, which may deserve their own reports

- Colour: automatic white balance is wrong (a white board comes out pink,
  R/G 1.20, B/G 1.13, with an IR-cut filter in place). cam-server logs
  "Failed to obtain tuned color correction data" for rpi_imx477. Manual RGB gains
  (white-balance-mode=manual-rgb-gains) give a neutral picture.
- One sensor on CAMERA0 probes on two slots, so two cameras are listed. camera=1
  works; camera=0 opens, gets no frames (IFEFenceUnsignaled) and hangs the client.

Full logs and the exact location of the changed value are available on request.
```
