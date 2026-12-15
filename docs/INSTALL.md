# Install: cameras on the open drivers

For an Arduino VENTUNO Q on Ubuntu 24.04 with kernel `6.8.0-1093-qcom` and IMX477 or
IMX708 camera boards on the CAMERA connectors.

Read this first:

- **It replaces Qualcomm's camera stack.** `cam-server` and `qtiqmmfsrc` do not work on
  the new boot entry. The stock boot entry stays in the menu and still boots the stock
  tree.
- **The board I did this on got there step by step over three days.** The steps below are
  that work put in order. The list was not run top to bottom on a freshly flashed image.
- **The software here is what runs on my board, with project-specific names changed**
  (folder names, setting names, the GRUB entry id) and two additions: the device tree
  script takes the cameras as options, and the frame server finds the cameras by itself.
  Checked again after those changes: the device tree script writes the same tree my board
  boots; the build script produces modules with the same `srcversion` as the ones
  installed; the capture program and frame server, run by hand, served full-size pictures
  from three cameras; the tools ran. **Not run again under the new names:** the steps that
  write to `/boot`, `/etc` and `/lib/modules`, a boot of the `ventunoq-camera` entry, and
  the frame server as a boot service. If a step fails for you, please open an issue.
- **Plug cameras in with the board powered off.**
- Commands are run from the top of this repository.

## 1. Packages

```bash
sudo apt install git gcc make patch curl device-tree-compiler v4l-utils libjpeg-turbo8-dev linux-headers-$(uname -r)
```

```bash
git clone https://github.com/robertvandervoort/ventunoq-imx477 && cd ventunoq-imx477
```

## 2. Remove Qualcomm's camera software, if it is installed

```bash
sudo apt purge qcom-camera-server 'qcom-camx*' 'qcom-chicdk-*' 'libqmmf*' gstreamer1.0-plugins-qcom gstreamer1.0-plugins-qcom-qmmfsrc
```

*(not run as written: the packages were removed one at a time)*. Leaving them installed
was not tried. To get them back later: `sudo apt-get install gstreamer1.0-plugins-qcom`.

## 3. Device tree

Boot the stock `Ubuntu` entry for this step (a fresh board already has). Name the sensor
on each connector that has a camera, and only those:

```bash
sudo devicetree/make-camera-dtb.py --camera0 imx477
```

More cameras, for example the set this was tested with:

```bash
sudo devicetree/make-camera-dtb.py --camera0 imx477 --camera1 imx477 --camera2 imx708
```

- It saves the running tree as `/boot/ventunoq-camera/monaco-base.dtb` and writes
  `/boot/ventunoq-camera/monaco-camera.dtb` (with its `.dts` source next to it).
- Later, to change cameras, run it again with the new list and reboot. It starts from the
  saved base, so it also works when booted on the camera entry.
- **Name only cameras that are plugged in.** By how the kernel works, a sensor that is in
  the tree but not on the connector should keep the whole camera driver from finishing its
  start, so no camera would work. Not tested.
- Two IMX477s wired for hardware sync: add `--sync 0,1` (the first connector is the
  source). Without the wire, leave it out. [SYNC.md](SYNC.md) has the wiring and the second
  setting.
- Booted and measured: IMX477 on CAMERA0 and CAMERA1 with an IMX708 on CAMERA2. An IMX708
  on CAMERA0 or CAMERA1, an IMX477 on CAMERA2 and single-camera trees were written and
  compile, but were not booted.

## 4. Boot entry

```bash
sudo install -m 0755 devicetree/41_ventunoq_camera /etc/grub.d/
```

```bash
grep GRUB_DEFAULT /etc/default/grub
```

That must print `GRUB_DEFAULT=saved`. If it prints something else, change the line in
`/etc/default/grub` to that. Then:

```bash
sudo update-grub
```

Do not make it the default yet. Step 9 boots it once first.

## 5. Let the open camera driver load

```bash
sudo install -m 0644 kernel/blacklist-qcom-camera.conf /etc/modprobe.d/blacklist-qcom-camera.conf
```

The vendor's file of the same name keeps `qcom_camss` (the open driver) from loading.
This one replaces it and keeps Qualcomm's own camera drivers out instead.

## 6. Kernel modules

```bash
sudo kernel/build-modules.sh
```

- Takes a few minutes. It downloads the source of two drivers for your exact kernel from
  Canonical's git, applies the patches, builds four modules and installs them in
  `/lib/modules/<kernel>/updates/ventunoq-camera/`.
- It also rebuilds the early boot image. Its last lines must say
  `early boot image carries the patched i2c-qcom-cci` and list the four modules under
  `updates/ventunoq-camera/`.
- If a patch does not apply (another kernel version), it stops with an error and installs
  nothing.

## 7. Capture program and frame server

```bash
gcc -O3 -fopenmp -o /tmp/vq-camera capture/vq-camera.c -ljpeg -lm
```

The compiler prints two warnings about `memcpy`; the program is fine.

```bash
sudo install -m 0755 /tmp/vq-camera /usr/local/bin/vq-camera
```

```bash
sudo install -m 0755 server/ventunoq-camera.py /usr/local/sbin/ventunoq-camera
```

```bash
sudo install -m 0644 server/ventunoq-camera.service /etc/systemd/system/
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable ventunoq-camera
```

You can skip this step if you only want raw frames ([by hand](#raw-frames-by-hand)).

## 8. Hold the kernel packages

The four modules are built for one exact kernel. A kernel update that arrives by itself
would boot without them, and no camera would work. Put the kernel on hold (replace
`6.8.0-1093` if yours differs):

```bash
sudo apt-mark hold linux-image-qcom linux-image-6.8.0-1093-qcom linux-modules-6.8.0-1093-qcom linux-headers-6.8.0-1093-qcom linux-qcom-headers-6.8.0-1093
```

The hold also holds back kernel security fixes until you update on purpose. How to do
that is in [REFERENCE.md](REFERENCE.md#kernel-updates).

## 9. Boot it once, then make it the default

```bash
sudo grub-reboot ventunoq-camera && sudo reboot
```

`grub-reboot` picks the new entry for the next boot only. If the board does not come up,
power-cycle it and it boots the stock entry again.

When it is up, run the checks below. If they pass, make the entry the default:

```bash
sudo grub-set-default ventunoq-camera
```

## Checks

```bash
sudo dmesg | grep -E "imx477|imx708"
```

Expect `Device found is imx477` once per IMX477, and `camera module ID` for an IMX708.

```bash
curl -s http://127.0.0.1:8088/status
```

Expect one entry per camera you named.

```bash
curl -s -o frame.jpg 'http://127.0.0.1:8088/frame.jpg?camera=ventunoq:camera0-imx477'
```

Expect a 4056×3040 JPEG of 2 to 3 MB within about 2 seconds (`camera2-imx708`:
4608×2592). After it, `/status` shows `link_mhz` 1050 (IMX477) or 960 (IMX708), `bits`
10 and `sensor_fps` 30.0.

To count raw frames at full rate from every camera (300 frames each, none should be
lost):

```bash
sudo tools/modes-test.py max 10 30 300
```

In the first minutes after a boot the counted rate can read up to 0.2 % off, because the
system clock is still being corrected.

If something is wrong, [REFERENCE.md](REFERENCE.md#when-it-breaks) has a table of faults.

## Using the frame server from another machine

It listens on `127.0.0.1` only. To serve other machines, put this in
`/etc/default/ventunoq-camera` and restart the service:

```
VQ_CAM_BIND=0.0.0.0
VQ_CAM_TOKEN=some-long-secret
```

Requests must then carry the header `x-camera-token: some-long-secret`. All settings are
in [REFERENCE.md](REFERENCE.md#frame-server-settings).

## Raw frames by hand

No frame server needed. This routes CAMERA0 to its capture node and saves 30 raw frames.
Run as root.

```bash
M=$(for m in /dev/media*; do media-ctl -d $m -p 2>/dev/null | grep -q msm_csid0 && echo $m; done)
```

```bash
media-ctl -d $M -p | grep -A6 'msm_csiphy0 '
```

The line `<- "imx477 16-001a":0` in that output names the sensor on CAMERA0. The number
may differ on your board. Use your name in place of `imx477 16-001a` below.

```bash
media-ctl -d $M -l '"msm_csiphy0":1->"msm_csid1":0[1]'
```

```bash
media-ctl -d $M -l '"msm_csid1":1->"msm_vfe1_rdi0":0[1]'
```

```bash
for pad in '"imx477 16-001a":0' '"msm_csiphy0":0' '"msm_csiphy0":1' '"msm_csid1":0' '"msm_csid1":1' '"msm_vfe1_rdi0":0' '"msm_vfe1_rdi0":1'; do media-ctl -d $M -V "$pad [fmt:SRGGB10_1X10/4056x3040 field:none]"; done
```

```bash
V=$(media-ctl -d $M -e msm_vfe1_video0)
```

```bash
v4l2-ctl -d $V --set-fmt-video=width=4056,height=3040,pixelformat=pRAA
```

```bash
v4l2-ctl -d $V --stream-mmap=4 --stream-count=30 --stream-to=frames.raw
```

Each frame is 15,418,880 bytes: 10-bit Bayer, MIPI-packed, RGGB, 5072 bytes a line. Turn
the last one into a JPEG:

```bash
vq-camera --file frames.raw --width 4056 --height 3040 --stride 5072 --bits 10 --frame 29 --out frame.jpg
```

- CAMERA1 uses `msm_csiphy1`, `msm_csid0`, `msm_vfe0_rdi0`, `msm_vfe0_video0`.
- CAMERA2 uses `msm_csiphy2`, `msm_csid2`, `msm_vfe2_rdi0`, `msm_vfe2_video0`.
- An IMX708 is 4608×2592 (`SRGGB10_1X10`, 14,929,920 bytes a frame, 5760 bytes a line).
- 12-bit on the IMX477: `SRGGB12_1X12` and `pixelformat=pRCC`, 18,531,840 bytes a frame.
- Exposure and gain are sensor controls: `v4l2-ctl -d <sensor subdevice> -L` lists them.
  The sensor has no automatic exposure of its own; `vq-camera` does that when it runs live.

## Going back

*(not run)* Boot the stock entry by default again and put the vendor's files back:

```bash
sudo grub-set-default 0
```

```bash
sudo systemctl disable --now ventunoq-camera
```

```bash
sudo rm /etc/grub.d/41_ventunoq_camera /etc/modprobe.d/blacklist-qcom-camera.conf /etc/initramfs-tools/hooks/ventunoq-camera
```

```bash
sudo rm -r /lib/modules/$(uname -r)/updates/ventunoq-camera && sudo depmod -a && sudo update-initramfs -u && sudo update-grub
```

Then reinstall Qualcomm's packages (step 2) and reboot.
