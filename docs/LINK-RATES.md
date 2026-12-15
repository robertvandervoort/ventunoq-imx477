# Link rates and frame rates: what was measured

How fast the IMX477 and IMX708 run on an Arduino VENTUNO Q with two data lanes, at full
size, on the drivers in this repository. Measured in December 2026 on one board (kernel
`6.8.0-1093-qcom`). "Published" marks a figure from a datasheet or a vendor, not measured
here.

## Words

- **Lane**: one pair of wires carrying data. Each camera connector on the board has four.
  The camera boards tested use two.
- **Link frequency** (what Linux calls it): the frequency of the clock that travels with
  the data. Data goes on both edges of that clock, so
  **bits per second on one lane = 2 × link frequency**. 450 MHz is 0.9 Gbit/s per lane;
  1050 MHz is 2.1 Gbit/s.
- **Blanking**: idle time the sensor adds after each line and each frame. Less blanking
  means more frames a second.

## Short answer

| Camera | Size | Link | Bits | Most frames a second | Runs at |
| --- | --- | --- | --- | --- | --- |
| IMX477 | 4056×3040 | 1050 MHz | 10 | 31.59 | **30** |
| IMX477 | 4056×3040 | 1050 MHz | 12 | 26.58 | 25 |
| IMX708 | 4608×2592 | 960 MHz | 10 | 30.04 | **30** |

All three cameras run at those rates at the same time. A second or third camera did not
slow any camera.

## Why a stock setup gives only 10 to 14 frames a second

Raspberry Pi's IMX477 driver takes its link frequency from the device tree, and the
default in Raspberry Pi's own overlay is 450 MHz (published). At 450 MHz the full-size IMX477 can do 14.00 frames a second in 10-bit
and 11.72 in 12-bit, and the IMX708 14.35. That is a setting, not a limit of the board.

The drivers here offer every link frequency the device tree lists, as the sensor control
`link_frequency`, and start on the highest. The device tree written by
`devicetree/make-camera-dtb.py` lists 450, 750, 900 and 1050 MHz for the IMX477 and 450
and 960 MHz for the IMX708.

By hand, while the camera is not streaming:

```bash
v4l2-ctl -d <sensor subdevice> -L
```

```bash
v4l2-ctl -d <sensor subdevice> -c link_frequency=3
```

The number is the index in the list the first command prints. The frame server does this
for you (`VQ_CAM_LINK_MHZ`).

## Every combination, full size

"Most" is what the link can carry with the shortest blanking. "Runs at" is the rate the
frame server sets when asked for 30: the next usual rate at or below "most". Every row was
run with all three cameras at once, 45 frames each, none lost.

| Camera | Link | Per lane | Bits | Most | Runs at |
| --- | --- | --- | --- | --- | --- |
| IMX477 4056×3040 | 450 MHz | 0.9 Gbit/s | 12 | 11.72 | 10 |
| IMX477 4056×3040 | 450 MHz | 0.9 Gbit/s | 10 | 14.00 | 10 |
| IMX477 4056×3040 | 750 MHz | 1.5 Gbit/s | 12 | 19.25 | 15 |
| IMX477 4056×3040 | 750 MHz | 1.5 Gbit/s | 10 | 22.94 | 20 |
| IMX477 4056×3040 | 900 MHz | 1.8 Gbit/s | 12 | 22.94 | 20 |
| IMX477 4056×3040 | 900 MHz | 1.8 Gbit/s | 10 | 27.30 | 25 |
| IMX477 4056×3040 | 1050 MHz | 2.1 Gbit/s | 12 | 26.58 | 25 |
| **IMX477 4056×3040** | **1050 MHz** | 2.1 Gbit/s | **10** | 31.59 | **30** |
| IMX477 4056×3040 | 1200 MHz | 2.4 Gbit/s | any | no frames | not offered |
| IMX708 4608×2592 | 450 MHz | 0.9 Gbit/s | 10 | 14.35 | 10 |
| **IMX708 4608×2592** | **960 MHz** | 1.92 Gbit/s | **10** | 30.04 | **30** |

- The measured "most" equals the driver's own formula at every step, so the rate is set by
  the link frequency, not by the receiver or by memory. For the IMX477:
  `line length = width × bits × 840,000,000 / (link frequency × 4) + 500` and
  `frames a second = 840,000,000 / (line length × (height + vertical blanking))`, with a
  vertical blanking of at least 48 lines.
- Any lower rate can be asked for at any link. Run at the top link, 10-bit: 25, 20, 15, 10
  and 5 a second, all three cameras, none lost.
- "30" is exact to the nearest sensor line: 30.003 on the IMX477, 30.004 on the IMX708.
- Switching down to 450 MHz and back up to 1050 MHz between two streams works.
- Smaller sizes, frames counted, pictures not looked at: IMX477 2028×1520 and 2028×1080 at
  30 in both bit depths, 2028×1080 at 60, 1332×990 at 120; IMX708 2304×1296 at 30 and 60,
  1536×864 at 30 and 120.

## Is the data intact at the top rate

- IMX477 at 1050 MHz, sensor test patterns compared byte for byte on CAMERA0: colour bars
  and the pseudo-random pattern, 7 frames each, in 10-bit and in 12-bit, 0 bytes differ.
  CAMERA1 gave the same pattern frame as CAMERA0. That is about a billion bits per check
  without an error. A short sample; it does not prove hours of error-free running.
- IMX708 at 960 MHz: colour bars, 7 frames identical, and the same checksum as at 450 MHz.
  Its pseudo-random pattern delivers no frames at any link frequency; that is the pattern,
  not the link.
- Ten minutes at the default (1050 / 1050 / 960 MHz, 10-bit, 30 a second): 18,000 frames
  from each of three cameras, none lost. Board temperature 36.0 °C before and 36.4 °C
  after, on an open bench, with the frames counted and thrown away.
- Real pictures at these rates were looked at: intact scenes from all three cameras.

## What limits what

- **IMX477 on two lanes: the sensor's link speed.** 2.1 Gbit/s per lane (1050 MHz) is
  Sony's published limit. At 1200 MHz no frame arrives and nothing is logged. The board's
  receivers are published as D-PHY v1.2, 2.5 Gbit/s per lane.
- **10-bit or 12-bit.** 12-bit frames are 20 % bigger, so the same link carries fewer of
  them: 26.58 against 31.59.
- **IMX708 on two lanes.** 30.04 is what Raspberry Pi's `rpi-6.18.y` driver offers at
  960 MHz. Whether the sensor could go faster with other settings is not known.
- **Four lanes** would double the link. Sony publishes 60 frames a second (10-bit) and 40
  (12-bit) for the full-size IMX477 on four lanes. It needs a camera board that routes
  four lanes and a driver that uses four; Raspberry Pi's boards and drivers do not. Not
  tried. The board's connectors carry four (published).
- **Turning raw frames into pictures is the slow part.** `vq-camera` needs about 0.4
  seconds of processor time for one full-size JPEG. All three cameras at 30 a second put
  about 1.4 GB of raw data a second into memory; this repository has no program that turns
  all of it into colour.

## The cost of 30 a second in a dim room

One exposure cannot be longer than one frame. Measured in a dark room, IMX477, gain at
its limit:

| Sensor rate | Longest exposure | Picture level reached (target 0.15) |
| --- | --- | --- |
| 30 a second | 3229 lines, 33 ms | 0.004 |
| 10 a second | 9732 lines, 100 ms | 0.013 |
| 5 a second | 19486 lines, 200 ms | 0.018 |

In good light it makes no difference. In dim light a lower `VQ_CAM_SENSOR_FPS` gives a
brighter, cleaner picture.

## Timing between cameras

Without hardware sync ([SYNC.md](SYNC.md)) the cameras free-run, each on its own crystal. Nothing lines up their frames. Measured
with `tools/offset-test.py`, all three at 30 a second, 60 seconds, kernel timestamps:

| Pair | Offset between frames | Drift over 60 s |
| --- | --- | --- |
| CAMERA0 and CAMERA1 (both IMX477) | 11.93 ms | 0.007 ms (under 1 part in a million) |
| CAMERA0 and CAMERA2 (IMX708) | 13.1 ms growing to 16.3 ms | 3.2 ms (53 parts in a million) |

- The offset at the start is different every time the cameras start. A second run gave
  5.7 ms between the two IMX477s.
- The two IMX477s hold their offset almost perfectly once running. The IMX708 drifts,
  partly because its frame length rounds to a slightly different rate (30.004 against
  30.003).
- The kernel's timestamps wobbled by at most 29 to 57 microseconds from frame to frame.
- The timestamps follow the system clock. In the first minutes after a boot the time
  service is still correcting that clock, and counted rates read up to 0.2 % off.
- With hardware sync (one wire between the two IMX477 boards,
  [SYNC.md](SYNC.md)), the two IMX477s' frames start 12 µs apart on average and never
  more than 46 µs apart in ten minutes, against the 5.7 to 11.9 ms above.

## How it was measured

- `tools/modes-test.py LINK BITS FPS [FRAMES] [CAMERAS] [WxH]` sets the cameras up with
  the frame server's own code, streams with `v4l2-ctl` and counts frames and gaps in the
  kernel's sequence numbers.
- `tools/offset-test.py [FRAMES] [FPS]` streams from every camera at once and compares the
  kernel's capture timestamps.
- The first rate measurements, before the link frequency was a setting, used test copies
  of the sensor drivers with the link frequency forced by a module parameter.
