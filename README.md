# Cameras on the Arduino VENTUNO Q with open drivers: IMX477 and IMX708 at full size

Software, patches and a how-to for running Raspberry Pi style MIPI cameras on an
Arduino VENTUNO Q (Qualcomm QCS8275) **without Qualcomm's camera stack**: the kernel's
open drivers, a device tree, a small capture program and a frame server.

Everything stated as fact here was measured on one board in December 2026. Where
something was not checked, it says so.

**In short**

- Three cameras run at once at their full size: two IMX477 at 4056×3040 and one
  IMX708 at 4608×2592, each at 30 frames a second, raw 10-bit. A ten-minute run
  delivered 18,000 frames from each camera and lost none.
- It needs four kernel modules built for your kernel (`kernel/build-modules.sh` does it),
  a device tree that names your cameras (`devicetree/make-camera-dtb.py` writes it) and
  a GRUB entry that loads that tree. The stock boot entry stays as a way back.
- Ubuntu's 6.8 kernel for this board has four faults in its open camera drivers and no
  IMX477 or IMX708 driver. The patches here fix the faults; the sensor drivers are
  Raspberry Pi's, with small changes. [docs/REFERENCE.md](docs/REFERENCE.md) lists each
  fault and what it looks like.
- Link frequency, bit depth and frame rate are settings.
  [docs/LINK-RATES.md](docs/LINK-RATES.md) has the measured table.
- Two IMX477s can run in hardware sync: one wire between the camera boards, two
  settings, off by default. Their frames then start 12 µs apart on average instead of
  up to half a frame apart. [docs/SYNC.md](docs/SYNC.md) has the how-to and the
  measurements.
- The frame server here is a preview tool: it turns about 4 full-size frames a second
  into JPEGs on the processor. The 30 raw frames a second reach memory; a program that
  turns all of them into colour is not part of this repository.

Start with **[docs/INSTALL.md](docs/INSTALL.md)**.

## Tested with

| Part | What |
| --- | --- |
| Board | Arduino VENTUNO Q (Qualcomm QCS8275), Ubuntu 24.04.5, kernel `6.8.0-1093-qcom` |
| CAMERA0 | Arducam B0270 (IMX477, CS mount, motorised IR-cut filter), 2 lanes |
| CAMERA1 | Arducam IMX477 board, the same as CAMERA0 without the IR-cut motor and light sensor, 15-pin connector, 2 lanes. Sold as "for Raspberry Pi HQ Camera"; it is not Raspberry Pi's own HQ Camera board |
| CAMERA2 | Arducam IMX708 board with an M12 manual-focus lens, 2 lanes |

Other kernel versions, other camera boards and other sensors were not tried. Raspberry Pi's own HQ Camera board was not tried.

## What is in here

| Folder | What |
| --- | --- |
| [`kernel/`](kernel) | Patches for `qcom-camss` and `i2c-qcom-cci`, the `imx477` and `imx708` sensor drivers, and `build-modules.sh`, which fetches the kernel's own source, patches, builds and installs. GPL-2.0. |
| [`devicetree/`](devicetree) | `make-camera-dtb.py` writes a device tree with your cameras on the open drivers. `41_ventunoq_camera` is the GRUB entry that loads it. |
| [`capture/`](capture) | `vq-camera.c`: raw frames in, exposure control, colour, JPEG out. Also converts a saved raw file. |
| [`server/`](server) | `ventunoq-camera.py`: JPEG frames over HTTP, on demand. Its systemd unit. |
| [`tools/`](tools) | Frame-count, timing and sync tests, a safe driver reload, an I2C bus rescue, a CAMERA2 power check for the stock stack. |
| [`docs/`](docs) | [INSTALL](docs/INSTALL.md), [REFERENCE](docs/REFERENCE.md) (how it works, checks, faults), [LINK-RATES](docs/LINK-RATES.md) (what was measured), [SYNC](docs/SYNC.md) (hardware sync between IMX477s), [CAMERA2-POWER](docs/CAMERA2-POWER.md) (a camera on CAMERA2 that is not found). |
| [`qualcomm-stack/`](qualcomm-stack) | The earlier work on the stock Qualcomm stack. See below. |

## If you stay on Qualcomm's stack

The first version of this repository was about the stock packages (`cam-server`,
`qtiqmmfsrc`): 1920×1080 works, the full sensor does not, and why. Those notes are still
here as [docs/QUALCOMM-STACK.md](docs/QUALCOMM-STACK.md), with the frame server for that
stack in [`qualcomm-stack/`](qualcomm-stack). The full-resolution fault is reported as
[Launchpad bug #2192128](https://bugs.launchpad.net/ubuntu-qcom-iot/+bug/2192128).
A camera on CAMERA2 that the stock stack does not find: [docs/CAMERA2-POWER.md](docs/CAMERA2-POWER.md).

The two paths do not run side by side. The open drivers and Qualcomm's kernel driver
claim the same hardware.

## Why leave the stock stack

Measured on this board with the stock packages:

- Its processed colour output stops at 4000×3000. Only its raw output is the sensor's
  4056×3040.
- As shipped, any size above 1920×1080 delivers no frame (the bug above).
- `cam-server` stops answering after a failed session and has to be restarted. It lists
  each sensor twice, and one of the two entries hangs the client.
- It is closed, so none of that can be read or fixed by the user.

## Not checked

- Any kernel other than `6.8.0-1093-qcom`. A kernel update needs the modules rebuilt
  (see [docs/REFERENCE.md](docs/REFERENCE.md#kernel-updates)).
- Camera combinations other than the one above. `make-camera-dtb.py` writes trees for
  others, and they compile, but none was booted.
- Four data lanes. The connectors carry four; every camera board tested uses two, and
  both sensor drivers take two only.
- Sync with more than one sink, or in any mode other than 4056×3040, 10-bit, 30 a
  second ([docs/SYNC.md](docs/SYNC.md#not-known) lists what else is open).
- Runs longer than ten minutes, heat in a closed case.
- Picture tuning: lens shading, denoise, sharpening, a colour matrix for each lens.
- The IMX708's HDR mode.

## Links

- Arduino forum topic:
  [IMX477 on the VENTUNO Q](https://forum.arduino.cc/t/imx477-on-the-ventuno-q-1080p-works-full-resolution-4056x3040-does-not-cause-found/1471405)
- The sensor drivers come from the
  [Raspberry Pi kernel](https://github.com/raspberrypi/linux) (`imx477.c` from branch
  `rpi-6.12.y`; `imx708.c` and `ccs-pll.c` from `rpi-6.18.y`).

## Licence

- Everything under [`kernel/`](kernel) is GPL-2.0, like the kernel code it changes or
  comes from. The text is in [`kernel/COPYING`](kernel/COPYING); each file carries its
  own notice.
- Everything else is under the [MIT licence](LICENSE).
- Nothing from Qualcomm's packages is included.
