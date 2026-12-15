# Reference: how the open camera path works on the VENTUNO Q

What the path is made of, what was wrong in the stock kernel, how to check it and what
to do when it breaks. Measured on one Arduino VENTUNO Q, Ubuntu 24.04.5, kernel
`6.8.0-1093-qcom`, December 2026, unless a line says otherwise.

## The path

```
sensor ────────MIPI CSI-2, 2 lanes──▶ receiver (msm_csiphyN) ─▶ decoder (msm_csidN)
     ▲                                                              │
     │ I2C (i2c-qcom-cci): exposure, gain                           ▼
     │                                              capture node (/dev/videoN), raw Bayer
vq-camera  ◀────────────────────────────────────────────────────────┘
     │  black level → white balance → demosaic → colour matrix → sRGB → JPEG
     ▼
ventunoq-camera  (HTTP)
```

| Piece | What it is | Where |
| --- | --- | --- |
| `qcom-camss` | kernel driver: receivers, decoders, capture nodes | the kernel's source + three patches in `kernel/` |
| `i2c-qcom-cci` | kernel driver: the camera I2C controllers | the kernel's source + one patch in `kernel/` |
| `imx477`, `imx708` | kernel drivers: the sensors | `kernel/imx477.c`, `kernel/imx708/` |
| device tree | tells the kernel which sensor is on which connector | `devicetree/make-camera-dtb.py` |
| `vq-camera` | capture, exposure control, colour, JPEG (C) | `capture/vq-camera.c` |
| `ventunoq-camera` | HTTP frame server (Python, standard library) | `server/ventunoq-camera.py` |

The cameras are ordinary V4L2 devices on this path. Anything that speaks V4L2 and the
media controller can use them; the capture program and server here are one such user.

## Wiring

| Connector (printed on the board) | I2C controller | SDA / SCL | Receiver | Power switch | Second control pin |
| --- | --- | --- | --- | --- | --- |
| CAMERA0 / MIPI_CSI_0 | CCI0, `cci@ac13000` | TLMM 57 / 58 | CSIPHY0 | TLMM 64 | TLMM 24 |
| CAMERA1 / MIPI_CSI_1 | CCI1, `cci@ac14000`, bus 0 | TLMM 59 / 60 | CSIPHY1 | TLMM 75 | TLMM 41 |
| CAMERA2 / MIPI_CSI_2 | CCI2, `cci@ac15000`, bus 0 | TLMM 61 / 62 | CSIPHY2 | TLMM 82 | none known |

- All three camera boards answer at I2C address 0x1a and have their own 24 MHz crystal.
- **The second control pin of CAMERA0 and CAMERA1 must be high or no frame arrives.** The
  device tree holds both high from boot. Tested: low, no frame in 5 seconds on either
  camera, with I2C still fine; high, frames.
- CAMERA2: Qualcomm's tree names no second control pin for it, and frames arrive without
  one.
- CCI1's second pin pair (TLMM 31 / 32) belongs to the fan controller's I2C bus. CCI2's
  second pair names TLMM 55, the Bluetooth enable pin. The device tree gives CCI1 and CCI2
  only their first pair.
- Each connector carries four data lanes. The camera boards tested use two.

## What was wrong in the stock kernel

Ubuntu's `linux-qcom` 6.8.0-1093 ships `qcom-camss` with three faults and `i2c-qcom-cci`
with one, and ships no IMX477 or IMX708 driver.

| Module | Fault | What you see | Fix in `kernel/` |
| --- | --- | --- | --- |
| `qcom-camss` | The receiver code leaves `qcs8300` out of two switch statements, so the receiver gets the wrong lane settings. | No frame arrives. | `qcom-camss-qcs8300-csiphy-gen2.patch` |
| `qcom-camss` | The five small "lite" capture paths (`msm_csid2` to `6`, `msm_vfe2` to `6`) deliver no frame: their clock tables are wrong (three clocks missing, rates in the wrong columns), the decoder uses the wrong "frame finished" interrupt bit, and the writer is never told to keep every frame. Only the two full paths work. | A third camera gives nothing. Kernel log: `CSID reset timeout`, `Failed to power up pipeline: -5`. | `qcom-camss-qcs8300-lite.patch`, values taken from mainline |
| `qcom-camss` | The decoder switches on its "frame finished" interrupt only during its reset, and only for streams whose link is enabled at that moment. | A program that opens the video device first and sets the links afterwards, as libcamera does, streams but never gets a frame. | `qcom-camss-csid-buf-done-mask.patch`: switch the interrupt on again at stream start. My own fix, not from mainline. |
| `i2c-qcom-cci` | Clock stretching is off for this controller. | At 400 kHz, transfers get bit errors and time out within 30 to 130 transfers, and the data line stays low. Kernel log: `cci ... master 0 queue 0 timeout`, `imx477 ... Error writing reg ...: -110`, wrong chip id. | `i2c-qcom-cci-scl-stretch.patch` |
| `imx477` | Not in this kernel. | | Raspberry Pi's driver (branch `rpi-6.12.y`), changed so it builds here and so the link frequency is a setting. Nothing above 1050 MHz is offered. Two lanes only. |
| `imx708` | Not in this kernel. | | Raspberry Pi's driver (branch `rpi-6.18.y`, the one with the 960 MHz link), changed the same way, built together with their `ccs-pll.c`: with this kernel's own clock helper it fails with `PLL calculation failed: -22`. Two lanes only. |

The changes to Raspberry Pi's files are listed at the top of `imx477.c` and
`imx708/imx708-core.c`.

**Mainline.** Checked on 2026-12-13 against `torvalds/linux` master (7.4-rc6): mainline
already has the first, second and fourth fix (QCS8300 in the receiver code, commit
`9ca5d17f5e2e`; the lite units' clocks, interrupt bit and writer settings; SCL stretching,
commit `0265dfc5d2a8`). They are gaps in Ubuntu's 6.8 vendor kernel. The third is
different: mainline's decoder code has the same condition, but mainline powers the capture
path when streaming starts, not when the device is opened, so by reading it should not
fail this way. Not run on mainline. Mainline has no `imx477.c` or `imx708.c`.

Not tested one by one: which of the lite changes are each needed. Together they work.

### What `build-modules.sh` does

- Fetches the kernel's own source for the two drivers from Canonical's git, at the tag
  of the installed kernel package.
- Applies the patches and builds the four modules. The compiler prints two "unused
  variable" warnings for `qcom-camss`; they are in the kernel's own code.
- Installs them in `/lib/modules/<kernel>/updates/ventunoq-camera/`. The kernel prefers
  `updates/` over its own copies.
- Installs an initramfs hook and rebuilds the early boot image. Without the hook the
  early boot image loads the kernel's unpatched `i2c-qcom-cci` before the disk is mounted.
- `--no-install` builds only and prints each module's `srcversion`.

For `6.8.0-1093-qcom` the modules come out as:

| Module | `srcversion` |
| --- | --- |
| `qcom-camss` | `1454402459BB0D4BB0FAB67` |
| `i2c-qcom-cci` | `23B44B6394659EC26CEB403` |
| `imx477` | `55B61185980044C5A2D6341` |
| `imx708` | `B8738B322759F6138740965` |

### What keeps the right drivers loading

- `module_blacklist=camera_qcs8300` on the kernel command line (in the GRUB entry).
  Qualcomm's camera driver is part of the kernel's module package and cannot be removed;
  it claims the same hardware as the open drivers.
- `/etc/modprobe.d/blacklist-qcom-camera.conf`. It replaces the vendor's file of the same
  name, which blacklists `qcom_camss` too.

## Device tree and boot

The kernel has no runtime overlays (`CONFIG_OF_OVERLAY` is unset), so the camera nodes
have to be in the tree the board boots with. The board's firmware loads its own tree;
GRUB's `devicetree` command replaces it. Secure Boot is off on this board, so GRUB
allows that.

`devicetree/make-camera-dtb.py` takes the tree the board booted with and adds, for each
camera you name:

- `qcom-camss` switched on, with its two receiver supply rails (`vreg_l4a`, `vreg_l5a`);
- the connector's I2C controller in its upstream form, at 400 kHz, with only its first
  pin pair;
- the sensor at 0x1a, two data lanes, linked to the connector's receiver, with every
  link frequency in the script's `LINK_HZ` (IMX477: 450, 750, 900, 1050 MHz; IMX708: 450,
  960 MHz). The sensor drivers offer exactly those;
- the connector's power switch as a regulator;
- for CAMERA0 and CAMERA1, the second control pin held high;
- with `--sync`: `trigger-mode = <1>` on the source's sensor node, and
  `regulator-always-on` on the power switch of every camera in the list
  ([SYNC.md](SYNC.md)).

`devicetree/41_ventunoq_camera` is the GRUB entry (id `ventunoq-camera`). It is the
stock kernel line plus `devicetree` and `module_blacklist=camera_qcs8300`.

After a firmware update that changes the board's own tree: delete
`/boot/ventunoq-camera/monaco-base.dtb`, boot the stock entry once and run the script
again. Not done so far.

## Capture and colour: `vq-camera`

One process per running camera, started and stopped by the frame server.

- IMX477: 10-bit raw Bayer at 4056×3040 (15,418,880 bytes a frame; 12-bit when set,
  18,531,840). IMX708: 10-bit at 4608×2592 (14,929,920 bytes a frame).
- Auto-exposure is done here; the sensor has none. It measures each frame, raises
  exposure time first and then analogue gain (up to ×16), and waits until the level has
  settled before it sends the first picture. The longest exposure is one frame: at 30
  frames a second that is 3229 lines (33 ms) on the IMX477.
- Colour: black level (64 at 10 bit, 256 at 12 bit) → white balance → Malvar-He-Cutler
  demosaic → 3×3 colour matrix → sRGB curve → JPEG (libjpeg-turbo, OpenMP).
- It exits with status 2 after 5 seconds without a frame.
- With `--follow <sensor subdevice>` (a hardware-sync sink) it does no exposure control
  of its own: it copies that sensor's exposure and gain every frame, and leaves out its
  first 4 frames ([SYNC.md](SYNC.md)).
- Each JPEG part carries the header `X-Monotonic-Us`: the kernel's timestamp of that
  frame, microseconds on the board's monotonic clock.
- It can also convert a saved raw file (`--file`). Its header lists every option.

Cost: about 0.4 seconds of processor time for one full-size picture. With one camera
running the server gets about 4 pictures a second; with three, about 3.5 each. The
sensors still deliver 30 raw frames a second; the rest are skipped.

Routing, set up by the server with `media-ctl` before each start:

| Camera | Path | Capture node |
| --- | --- | --- |
| CAMERA0 | sensor → `msm_csiphy0` → `msm_csid1` → `msm_vfe1_rdi0` | `msm_vfe1_video0` |
| CAMERA1 | sensor → `msm_csiphy1` → `msm_csid0` → `msm_vfe0_rdi0` | `msm_vfe0_video0` |
| CAMERA2 | sensor → `msm_csiphy2` → `msm_csid2` → `msm_vfe2_rdi0` (a lite pair) | `msm_vfe2_video0` |

## Frame server: `ventunoq-camera`

| Request | Answer |
| --- | --- |
| `GET /health` | liveness, no camera work |
| `GET /status` | the cameras, their size, device, state and last error |
| `GET /frame.jpg?camera=<id>` | the newest JPEG; starts the camera if it is idle |

- Camera ids look like `ventunoq:camera0-imx477`. The number is the connector number
  printed on the board.
- A camera runs only while someone asks for frames, and stops 10 seconds after the last
  request. Idle, the board carries no camera load.
- First picture 0.7 to 2.4 seconds after a request from idle.
- `/status` reports, per camera, how the sensor ran at its last start: `link_mhz`,
  `bits`, `sensor_fps`, `sensor_fps_max`; and `sync_role`, `sync_source` and
  `last_frame_monotonic_us`.
- Each picture comes with the headers `X-Frame-Sequence`, `X-Frame-Age-Ms` and
  `X-Frame-Monotonic-Us` (the frame's kernel timestamp, microseconds on the board's
  monotonic clock). Use the timestamp to pair pictures from cameras in sync.

### Frame server settings

Environment variables, in `/etc/default/ventunoq-camera`. Restart the service after a
change.

| Setting | Default | Meaning |
| --- | --- | --- |
| `VQ_CAMERAS` | not set: every IMX477 and IMX708 the kernel found | `id\|connector number\|sensor\|label`, joined by `;`; sensor is `imx477` or `imx708` |
| `VQ_CAM_WIDTH`, `VQ_CAM_HEIGHT` | not set: each sensor's full size | when set, that size on every camera; each sensor must have a mode of that size. IMX477: 4056×3040, 2028×1520, 2028×1080, 1332×990. IMX708: 4608×2592, 2304×1296, 1536×864 |
| `VQ_CAM_LINK_MHZ` | `max` | the fastest link frequency a camera may use, in MHz. Each camera takes the highest one its driver offers that is not above this |
| `VQ_CAM_BITS` | 10 | raw bit depth, 10 or 12. The IMX708 is 10-bit only and stays at 10 |
| `VQ_CAM_SENSOR_FPS` | 30 | frames a second the sensors deliver. If the link cannot carry that many, the camera runs at the next usual rate below (25, 20, 15, 10, 5) and `/status` says so |
| `VQ_CAM_SYNC` | `off` | hardware sync between IMX477s, `source:sink`, for example `0:1`. Needs the wire and a tree made with `--sync` ([SYNC.md](SYNC.md)) |
| `VQ_CAM_PICTURE_FPS` | 5 | most pictures a second to turn into JPEGs (a ceiling on load) |
| `VQ_CAM_WB_GAINS` | `auto` | `auto` (grey world per frame) or fixed `r,g,b` gains |
| `VQ_CAM_COLOUR_MATRIX` | not set: Raspberry Pi's matrix for each sensor, about 4600 K | nine numbers, row by row, used for every camera |
| `VQ_CAM_EXPOSURE_TARGET` | 0.15 | mean green as a share of full scale |
| `VQ_CAM_JPEG_QUALITY` | 90 | |
| `VQ_CAM_IDLE_STOP_S` | 10 | stop this long after the last request |
| `VQ_CAM_FIRST_FRAME_TIMEOUT_S`, `VQ_CAM_STALL_S` | 8, 5 | give up waiting for a picture |
| `VQ_CAM_BIND`, `VQ_CAM_PORT` | 127.0.0.1, 8088 | |
| `VQ_CAM_TOKEN` | not set | when set, requests must carry the header `x-camera-token` |

The smaller sensor modes: their frames were counted (30 a second in both bit depths; 60
at 2028×1080 and 2304×1296; 120 at 1332×990 and 1536×864), but no picture from them was
looked at.

## Checks

- `sudo dmesg | grep imx` shows `Device found is imx477` once per IMX477 and
  `imx708 ...: camera module ID 0x0301`.
- `modinfo -F filename qcom-camss i2c-qcom-cci imx477 imx708` names files under
  `updates/ventunoq-camera/`.
- `cat /sys/module/i2c_qcom_cci/srcversion` equals `modinfo -F srcversion i2c-qcom-cci`
  (the loaded one is the patched one). Same for `qcom_camss`.
- `sudo grep -E "gpio(24|41) " /sys/kernel/debug/gpio` shows `out high` for each camera on
  CAMERA0 and CAMERA1.
- `v4l2-ctl -d <sensor subdevice> -L` lists the link frequencies under `link_frequency`.
- `sudo tools/modes-test.py max 10 30 300` counts 300 frames from each camera and prints
  `lost 0`.

## When it breaks

| What you see | Cause | What to do |
| --- | --- | --- |
| Server log or `/frame.jpg`: "the open camera driver (qcom-camss) is not loaded" | The vendor's modprobe file is back (a package update), or the modules were not built for this kernel. | Install step 5, or run `build-modules.sh`; `sudo modprobe qcom-camss`. |
| Kernel log: `cci ... master 0 queue 0 timeout`, `imx477 ... Error writing reg ...: -110`, wrong chip id | The unpatched `i2c-qcom-cci` is loaded. | Compare the srcversions (Checks). Run `build-modules.sh`, reboot. |
| An I2C data line stays low after such an error | The sensor was left in mid-byte. | `sudo tools/i2c-unstick.py 57 58` (CAMERA0) or `59 60` (CAMERA1). It writes pin registers through `/dev/mem`; read it first. |
| `no frame for 5 s`, sensor found, I2C fine | Second control pin low, or the unpatched `qcom-camss` is loaded. | Check gpio24/41 and the module files (Checks). |
| Kernel log: `pin GPIO_31 already requested by cci1_i2c1_gpio`, CAMERA1 missing | The device tree gives CCI1 its second pin pair. | Build the tree with `make-camera-dtb.py`. |
| Sensor not found on one connector | Cable, or the camera board has no power. | Reseat with the board shut down. The power switch (TLMM 64 / 75 / 82) is only high while the sensor is in use. |
| Kernel log: `CSID reset timeout`, `Failed to power up pipeline: -5`; CAMERA2 gives no picture while the others work | The `qcom-camss` loaded lacks the lite patch. | Run `build-modules.sh`, reboot. |
| libcamera (`cam`) configures a camera, then times out with no frame | The `qcom-camss` loaded lacks the "frame finished" interrupt patch. | Run `build-modules.sh`, reboot. |
| Pictures dark and noisy in a dim room | At 30 frames a second one exposure can last 33 ms at most. | `VQ_CAM_SENSOR_FPS=10` (100 ms), restart the service. |
| `/frame.jpg` gives 503 with `media-ctl ... returned non-zero exit status 1` | Another program left camera links switched (seen with libcamera's `cam`). The server does not undo them. | `sudo media-ctl -d /dev/mediaN -r`, then ask again. |
| A camera gives no frame after a test | A sensor test pattern was left on. The IMX708's pseudo-random pattern delivers no frames at all. | `v4l2-ctl -d <sensor subdevice> -c test_pattern=0` |
| Kernel oops in `camss_find_sensor` after reloading `qcom-camss` by hand; cameras dead until reboot | While the driver registers its video nodes, udev's `v4l_id` opens one too early. Seen once in about 12 reloads. | Reload with `sudo tools/reload-sensors.sh`, which holds udev meanwhile (7 reloads that way, no fault). |
| Counted frame rates a little off right after boot | The kernel stamps frames with the system clock, and the time service is still correcting it. Measured: 30.057 one minute after boot, 29.990 four minutes after. | Wait, or allow for it. |

## Kernel updates

The four modules are built for one exact kernel version. A new kernel loads Ubuntu's own
unpatched `qcom-camss` and `i2c-qcom-cci`, has no `imx477` or `imx708`, and no camera
works. That is why install step 8 puts the kernel packages on hold.

To update the kernel on purpose (`<new>` is the new version, for example
`6.8.0-1096-qcom`):

1. `sudo apt-mark unhold` the five packages from install step 8.
2. `sudo apt update && sudo apt install linux-image-qcom linux-headers-<new>`
3. `sudo kernel/build-modules.sh <new>`, **before** rebooting into the new kernel.
4. Reboot, run the checks, and hold again with the new names.

If a patch no longer applies to the new source, the script stops with an error. Do not
reboot into the new kernel until the patch is redone; the old kernel still boots.

Not yet done across a real kernel update.

## libcamera

Not part of this repository, and not what runs here. For the record: a test build of
libcamera 0.8.0 with its software image pipeline (colour conversion on the graphics chip)
did deliver frames from all three cameras on these drivers, at 10 to 14 frames a second,
after the third `qcom-camss` patch above. It crashed in 3 of 12 three-camera runs until
one more fix in libcamera itself. Not tried at 30 frames a second.
