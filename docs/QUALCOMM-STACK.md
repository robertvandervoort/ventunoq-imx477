# IMX477 on the VENTUNO Q with Qualcomm's stock camera stack: what works, what does not

> This is the first version of this repository, kept for people who stay on the stock
> packages. The cameras now run at full size on the open drivers instead: see the
> [README](../README.md) and [INSTALL.md](INSTALL.md). The two paths do not run side by
> side.

Notes from bringing up a Sony IMX477 (Arducam B0270, the "HQ camera" sensor) on an
Arduino VENTUNO Q in December 2026, plus a small HTTP frame server.

Everything here was measured on one board with one camera on the CAMERA0 connector.
Where something was not checked, it says so.

**In short**

- 1920×1080 at 30 frames a second works out of the box.
- The full sensor (4056×3040) does **not** work with the stock packages: every frame is
  dropped. The cause is one wrong number in the sensor's vendor files, and it is in
  the files for all three camera connectors. It is reported upstream as
  [Launchpad bug #2192128](https://bugs.launchpad.net/ubuntu-qcom-iot/+bug/2192128); see
  [The full-resolution bug](#the-full-resolution-bug).
- Automatic white balance is unusable with the stock tuning. Fixed gains work.
- The camera is `camera=1`, not `camera=0`.

## Tested with

| Part | Version |
| --- | --- |
| Board | Arduino VENTUNO Q (Qualcomm QCS8275), Ubuntu 24.04.5, kernel 6.8.0-1093-qcom |
| Camera | Arducam B0270 (IMX477, CS mount, motorised IR-cut filter) on CAMERA0 |
| `qcom-chicdk-qcs9100` | 1.0.13+repack1 (holds the IMX477 sensor and tuning files) |
| `qcom-camera-server` | 1.8.1-0ubuntu2 (`cam-server`) |
| `gstreamer1.0-plugins-qcom-qmmfsrc` | 2:0.1.3-0ubuntu1 (`qtiqmmfsrc`) |

The packages come from the `ubuntu-qcom-iot` PPA and were installed with
`sudo apt-get install gstreamer1.0-plugins-qcom`.

## Getting a picture

The camera is not a V4L2 device. It is reached through Qualcomm's camera service
(`cam-server`) and the GStreamer element `qtiqmmfsrc`.

```bash
gst-launch-1.0 -e qtiqmmfsrc camera=1 ! \
  'video/x-raw,format=NV12,width=1920,height=1080,framerate=30/1' ! \
  queue ! videoconvert ! jpegenc ! multifilesink location=f_%04d.jpg
```

Things that cost time and are easy to avoid:

- **Use `camera=1`.** With one IMX477 on CAMERA0 the kernel reports the sensor on two
  slots and `cam-server` lists two cameras. `camera=0` opens, delivers no frames and
  hangs the client.
- **One client at a time.** A second program that opens the camera fails.
- **After a failed session, restart the service.** `cam-server` stops answering and new
  clients hang with no output. `sudo systemctl restart cam-server` clears it; allow
  about 7 seconds before the next capture.
- **Drop the first 5 frames** after a stream starts. They are garbage (posterised
  magenta and grey).
- **Stop with Ctrl-C and `-e`**, not a hard kill. A killed client can leave `cam-server`
  holding the session.
- **The picture size picks the sensor mode.** 1920×1080 picks a 2×2 binned mode.
  Anything larger picks the full-size mode.
- **Largest processed picture: 4000×3000.** The full 4056×3040 is only available as
  raw Bayer.
- **Hardware H.264 works** at 1920×1080 (`v4l2h264enc`). There is no hardware JPEG
  encoder element; software `jpegenc` manages about 19 frames a second at 4000×3000
  and uses most of one core.

## The full-resolution bug

**Symptom.** Any request above 1920×1080 starts, delivers no frames, and the kernel
log fills with:

```
CSID[1] Frame Size Error Expected[h: 3040 w: 4056] Actual[h: 3034 w: 4056]
```

The sensor sends 3034 lines where the board expects 3040, so the receiver throws
every frame away. It is the same at 30, 15 and 10 frames a second, and for raw Bayer.

**Cause.** The frame length. While it streams, `cam-server` writes a frame length of
3085 lines to the sensor with every exposure update. You can see it in the service's
own log:

```bash
journalctl -u cam-server | grep -E 'FillExposure: addr: 0x34[01]'
# FillExposure: addr: 0x340, value: 0xc
# FillExposure: addr: 0x341, value: 0xd      <- 0x0C0D = 3085
```

0x0340/0x0341 is the IMX477's frame length register. 3085 lines leaves only 45 lines
between one 3040-line picture and the next, and the sensor cuts the picture short.

**What fixes it.** A longer frame length. Measured on this board, with nothing else
changed:

| Frame length (lines) | Lines that arrive | Frames |
| --- | --- | --- |
| 3085 (as shipped) | 3034 | all dropped |
| 3087 | 3036 | all dropped |
| 3089, 3090, 3091, 3100, 3111 | 3040 | flow |

With 3111 the full sensor streams at 30 frames a second, processed at 4000×3000 and raw
at 4056×3040, and the 1920×1080 mode still works. Why 3089 is already enough was not
worked out.

**All three connectors.** The package ships one set of IMX477 sensor files for each
camera connector (CAMERA0, CAMERA1, CAMERA2), five files in all, and every one carries
the same frame length of 3085. So expect the same failure whichever connector the
camera is on, and the fix has to go into all five. Checked here: with 3111 in all
five files, `cam-server` loads them all and CAMERA0 streams at full size. A camera on
CAMERA1 or CAMERA2 was not tested; there was only one camera.

**Why there is no patch here.** The value sits inside Qualcomm's sensor module files
(`/usr/lib/qcs9100/camera/com.qti.sensormodule.rpi_imx477_*.bin`). No user-facing
setting for it was found. Those files are proprietary, and the package's licence
forbids reverse engineering them, so this repository does not describe their layout
and does not ship a tool that edits them. The details went to the owners instead. The
report is [Launchpad bug #2192128](https://bugs.launchpad.net/ubuntu-qcom-iot/+bug/2192128)
in the `ubuntu-qcom-iot` project, filed 2026-12-12; its text is also in
[UPSTREAM-BUG.md](UPSTREAM-BUG.md). If you have the same failure, mark the bug as affecting
you. The lasting fix is a corrected
package, because a package update puts the shipped files back.

## Colour

- **Automatic white balance is wrong** with the stock tuning. With the IR-cut filter in
  the light path a white board comes out pink (red/green 1.20, blue/green 1.13). The
  colour-temperature mode is pink to orange at every setting from 2800 K to 6500 K.
  `cam-server` logs `Failed to obtain tuned color correction data` for `rpi_imx477`.
- **Fixed gains work.** Under one set of LED workshop lights, red 1.65, green 1.0,
  blue 2.05 gave a neutral white (0.997, 0.982). Other light needs other gains.

  ```bash
  gst-launch-1.0 -e qtiqmmfsrc camera=1 \
    white-balance-mode=manual-rgb-gains \
    'manual-wb-settings=org.codeaurora.qcamera3.manualWB,gains=<1.65,1.0,2.05>;' ! ...
  ```
- **Noise reduction:** the default (`fast`) smears fine detail. `noise-reduction=off`
  is sharper.
- **Dark areas keep a slight blue-violet tint** that the raw data does not have. The
  board's processing adds it. Not solved.
- **Check the IR-cut filter first.** On the B0270 a light sensor on the board moves the
  filter by itself. In an ordinarily lit room it had moved the filter out, and the
  picture was purple and could not be balanced. With the filter out, the same lights
  needed different gains (1.25 / 1.0 / 1.75).

## Raw capture

Works once the full-size mode streams:

```bash
gst-launch-1.0 -e qtiqmmfsrc camera=1 exposure-mode=off manual-exposure-time=16000000 \
  iso-mode=manual manual-iso-value=200 ! \
  'video/x-bayer,format=rggb,bpp=(string)16,width=4056,height=3040' ! \
  multifilesink location=raw_%04d.bin
```

- 24,662,016 bytes a frame: 10-bit values in 16-bit words, RGGB order. Black level 64.
- `bggr` fails.
- A raw-only stream needs a manual exposure, as above, or it comes out black.
- Raw at 1920×1080 failed with "Failed to create stream".

## The frame server

[`camera_server.py`](../qualcomm-stack/camera_server.py) serves the camera as JPEG over HTTP, so another
machine can use it without the Qualcomm stack. Python 3 standard library plus
`gst-launch-1.0`; nothing to install.

```bash
sudo python3 qualcomm-stack/camera_server.py
curl -s http://127.0.0.1:8088/status
curl -s -o frame.jpg http://127.0.0.1:8088/frame.jpg
```

- Streams on demand: the pipeline starts on the first request and stops after 10 idle
  seconds, so the board carries no camera load while nobody is looking.
- Drops the warm-up frames, sets the white-balance gains, turns noise reduction off.
- Restarts `cam-server` when a session delivers nothing (that is why it wants root),
  at most once a minute. `VQ_CAM_RESTART_CAM_SERVER=0` turns that off.
- Listens on `127.0.0.1` unless `VQ_CAM_BIND` says otherwise. Set `VQ_CAM_TOKEN` to
  require an `x-camera-token` header before serving other machines.
- Settings are environment variables; the top of the script lists them.
  [`ventunoq-camera-qualcomm.service`](../qualcomm-stack/ventunoq-camera-qualcomm.service)
  is a systemd unit for it.

Measured at 4000×3000: 15 frames a second (its setting), JPEGs of about 1.6 MB, first
frame 0.85 s after a cold start, 82% of one core for the encoder and 54% of one core
for `cam-server`.

## Not checked

- A camera on CAMERA1 or CAMERA2, and more than one camera at a time.
- How many data lanes the stock IMX477 modes use.
- Any package version other than the ones in the table.
- Frame sync between cameras.

## Licence

This text and the code in `qualcomm-stack/` are under the [MIT licence](../LICENSE). Nothing
from Qualcomm's packages is included.
