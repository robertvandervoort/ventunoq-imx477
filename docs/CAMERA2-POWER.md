# A camera board on CAMERA2 that is not found: the power-enable line

Written for a Raspberry Pi HQ Camera (V1.0) on CAMERA2 that Qualcomm's stock camera stack
does not find:

```
CAM_INFO: CAM-SENSOR: cam_sensor_driver_cmd: 1250: Probe failed for rpi_imx477 slot:27, slave_addr:0x34, sensor_id:0x477
```

Each line below says how it is known: **read** (from Qualcomm's device tree or driver
source, or Raspberry Pi's source), **measured** (on our board, or by the forum user named),
or **not checked**. We do not have a Raspberry Pi HQ Camera; the HQ Camera results below
are ralphjy's, from the
[Arduino forum topic](https://forum.arduino.cc/t/imx477-on-the-ventuno-q-1080p-works-full-resolution-4056x3040-does-not-cause-found/1471405)
(posts 15 and 16).

## What was found

The enable reaches the camera board, and the stock stack raises it before it reads the
sensor. It reads the sensor about 13 ms after raising it. Raspberry Pi waits about 308 ms
for this camera. The HQ Camera does not answer in 13 ms.

- **The enable reaches the board, at 3.3 V logic.** With TLMM 82 held high by the script
  below, the enable pin on the HQ Camera read 3.14 V (measured, ralphjy).
- **The stock stack raises the enable, then reads the sensor 13 ms later.** From ralphjy's
  boot log with the debug log on (measured, ralphjy; Linux GPIO 618 is TLMM 82):

  ```
  [   24.918925] ... msm_cam_sensor_handle_reg_gpio: 2231: Seq type: 8, config: 0
  [   24.925442] ... msm_cam_sensor_handle_reg_gpio: 2231: Seq type: 8, config: 1
  [   24.938744] CAM_INFO: CAM-CCI: cam_cci_read: 2241: CCI2_I2C_M0_Q1 ERROR with Slave 0x34
  [   24.938787] ... cam_sensor_match_id: 1091: rpi_imx477 read id: 0x0 expected id 0x477:
  [   24.938795] ... Probe failed for rpi_imx477 slot:27, slave_addr:0x34, sensor_id:0x477
  ```

  Seq type 8 is the reset step, here the enable line (read, driver source): low, then high
  at 24.925442. The sensor ID read gets no answer at 24.938744, 13.3 ms later.
- **Raspberry Pi waits about 308 ms.** Raspberry Pi's HQ Camera overlay
  (`imx477_378-overlay.dtsi`, branch `rpi-6.12.y`) gives the camera's power regulator
  `startup-delay-us = <300000>`, 300 ms. Their `imx477` driver then waits another 8 ms
  (`IMX477_XCLR_MIN_DELAY_US`) before it reads the sensor (read). Their IMX219 overlay has no
  such delay, which fits an IMX219 board probing fine where the HQ Camera does not.
- **The delay cannot be changed in the device tree on the stock stack.** Qualcomm's sensor
  driver takes the power-up steps and their delays only from the sensor module file in
  Qualcomm's camera package. The `qcom,cam-power-seq-*` device-tree properties are read only
  by the EEPROM driver (read, driver source). On Ubuntu the sensor files come from Qualcomm's
  `qcom-chicdk` package in the ubuntu-qcom-iot PPA, so the fix belongs to whoever ships that
  file. ralphjy has reported it:
  [qualcomm-linux/meta-qcom-arduino#76](https://github.com/qualcomm-linux/meta-qcom-arduino/issues/76).
- **That 13 ms is too short is likely, not proven.** It fits the log and Raspberry Pi's
  numbers, but nobody has yet run the HQ Camera on the VENTUNO Q with a longer wait. The open
  drivers below wait 300 ms and would show it (not checked with an HQ Camera).

## What the stock tree and driver do with the enable line

The camera board's power-enable pin (CAM_IO0: pin 17 on the VENTUNO Q's 22-pin connector,
pin 11 on a 15-pin camera board) is a SoC pin on each connector. Read from the stock device
tree:

| Connector | Qualcomm sensor slots | I2C controller | Enable line (Qualcomm's name) | Second line |
| --- | --- | --- | --- | --- |
| CAMERA0 | 23, 24 | CCI0 | TLMM 64 (`CAM_RESET0`) | TLMM 24 (`CAM_CUSTOM1`) |
| CAMERA1 | 25, 26 | CCI1 | TLMM 75 (`CAM_RESET1`) | TLMM 41 (`CAM_CUSTOM2`) |
| CAMERA2 | 27 | CCI2 | TLMM 82 (`CAM_RESET2`) | none |

So GPIO_82 already is CAMERA2's enable in the stock tree; Qualcomm calls it a reset line.

What Qualcomm's sensor driver does with it (read, `camera/drivers/cam_sensor_module/` in
Ubuntu's `linux-qcom` source, tag `Ubuntu-qcom-6.8.0-1093.98`):

- It takes the line only while it powers the sensor up: at the probe and while streaming. The
  steps and delays come from the sensor file (`com.qti.sensormodule.rpi_imx477_csi2.bin` for
  CAMERA2), not from the device tree. We did not decode the steps in that file.
- After a failed probe it powers the sensor down, sets the line low and releases it. **So 0 V
  on the enable pin after boot is expected, whether the probe failed or not.** (Read from the
  source. We have not measured it on a camera that probes fine on the stock stack.)
- It requests the line at every power-up. If something else holds it (a GPIO hog in the
  device tree, a running `gpioset`), the request fails and the power-up stops with
  `request gpio failed`. **So a device-tree change that holds GPIO_82 high would stop the
  stock stack from probing CAMERA2 at all.** That is why there is no such tree for the
  stock stack here.
- `sensor_id:0x477` in the "Probe failed" line is the ID the driver expected. It reads the ID
  over I2C; if the read gets no answer, the value it compares stays 0. So "read 0x0" means
  no answer on I2C, not a wrong sensor.

## Check it on the stock stack

[`tools/camera2-power-check.sh`](../tools/camera2-power-check.sh), run on the board with the
camera on CAMERA2 and the stock stack loaded:

1. **Voltage.**

   ```bash
   sudo sh tools/camera2-power-check.sh measure
   ```

   It stops `cam-server`, drives TLMM 82 high and waits. Measure the enable pin on the camera
   board against ground (pin 11 on the HQ Camera's 15-pin connector), then press Enter. The
   line goes low again and `cam-server` starts.
2. **Probe log.** Qualcomm's driver probes the sensors once, at boot. Restarting `cam-server`
   does not probe them again (measured, ralphjy: the log after a restart was empty). So the
   log needs a reboot:

   ```bash
   sudo sh tools/camera2-power-check.sh log       # turns the debug log on for the next boot
   sudo reboot
   sudo sh tools/camera2-power-check.sh collect   # after the reboot
   ```

   `log` writes `/etc/modprobe.d/camera2-debug.conf`, which turns on the debug log of
   Qualcomm's sensor, I2C and GPIO code (`debug_mdl`) when the driver loads. `collect` saves
   the kernel log to `camera2-probe-<time>.log`, shows the lines that matter, turns the debug
   log off and removes that file.

How to read the results:

| Result | Means |
| --- | --- |
| Step 1: 0 V on pin 11 while TLMM 82 is high | The line does not reach the camera board: cable, adapter, or a different pin mapping. |
| Step 1: about 3.1 V | The enable reaches the board (ralphjy measured 3.14 V on an HQ Camera). |
| Step 2: `Seq type: 8, config: 1` after `gpio set val 618`, then the probe fails | The stock stack raises the enable before it reads the ID. Compare the time of that line with the time of the `ERROR with Slave` line: that gap is how long the board had to wake up. |
| Step 2: no `Seq type: 8` around the CAMERA2 probe | The sensor file never raises the enable. The fix is in the sensor file, not the device tree. |

Post the voltage and the log file and we can tell which.

## Or: the open drivers

On the open drivers (see [INSTALL.md](INSTALL.md)) TLMM 82 is CAMERA2's power switch, a
regulator with a 300 ms start-up delay before the driver reads the sensor, the same wait as
Raspberry Pi's overlay:

```bash
sudo ./devicetree/make-camera-dtb.py --camera2 imx477 --power-on 2
```

`--power-on 2` keeps the switch on from boot, so the enable pin can be checked with a meter
(it should read high whenever the board is on). Without it the switch is on only while the
`imx477` driver uses the camera. Then `dmesg | grep imx477` says `Device found is imx477` or
why not.

Status: the tree builds (checked). We have not booted an IMX477 on CAMERA2. Our CAMERA2
carries an IMX708 board, which powers up through the same switch and streams (measured).
