# A camera board on CAMERA2 that is not found: the power-enable line

Written for a Raspberry Pi HQ Camera (V1.0) on CAMERA2 that Qualcomm's stock camera stack
does not find:

```
CAM_INFO: CAM-SENSOR: cam_sensor_driver_cmd: 1250: Probe failed for rpi_imx477 slot:27, slave_addr:0x34, sensor_id:0x477
```

Each line below says how it is known: **read** (from Qualcomm's device tree or driver
source), **measured** (on our board), or **not checked**. We do not have a Raspberry Pi HQ
Camera, so nothing here was tried with one.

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

```bash
sudo sh tools/camera2-power-check.sh
```

1. **Voltage.** It stops `cam-server`, drives TLMM 82 high and waits. Measure the enable pin
   on the camera board against ground (pin 11 on the HQ Camera's 15-pin connector), then
   press Enter. The line goes low again and `cam-server` starts.
2. **Probe log.** It turns on the debug log of Qualcomm's sensor, I2C and GPIO code
   (`debug_mdl`), restarts `cam-server`, waits 30 s, restores the setting and saves the kernel
   log to `camera2-probe-<time>.log`. If the restart does not probe again, it prints how to
   get the same log from a reboot. (Not checked: whether a restart of `cam-server` probes
   again.)

How to read the results:

| Result | Means |
| --- | --- |
| Step 1: 0 V on pin 11 while TLMM 82 is high | The line does not reach the camera board: cable, adapter, or a different pin mapping. |
| Step 1: about 1.8 V (not checked what level the VENTUNO Q gives) | The enable reaches the board. If the board's own supplies still do not come up, its enable input may want a higher voltage (not checked). |
| Step 2: `Seq type: 8, config: 1` near `gpio 82`, then the probe fails | The stock stack does raise the enable before reading the ID. The cause is elsewhere: how long the board needs before it answers, or I2C levels. |
| Step 2: no `Seq type: 8` around the CAMERA2 probe | The sensor file never raises the enable. The fix is in the sensor file, not the device tree. |

Post the voltage and the log file and we can tell which.

## Or: the open drivers

On the open drivers (see [INSTALL.md](INSTALL.md)) TLMM 82 is CAMERA2's power switch, a
regulator with a 300 ms start-up delay before the driver reads the sensor:

```bash
sudo ./devicetree/make-camera-dtb.py --camera2 imx477 --power-on 2
```

`--power-on 2` keeps the switch on from boot, so the enable pin can be checked with a meter
(it should read high whenever the board is on). Without it the switch is on only while the
`imx477` driver uses the camera. Then `dmesg | grep imx477` says `Device found is imx477` or
why not.

Status: the tree builds (checked). We have not booted an IMX477 on CAMERA2. Our CAMERA2
carries an IMX708 board, which powers up through the same switch and streams (measured).
