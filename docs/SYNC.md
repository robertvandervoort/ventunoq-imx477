# Hardware sync between IMX477 cameras

Two IMX477 cameras can start every frame together, a few hundredths of a millisecond
apart, instead of up to half a frame apart. One camera (the **source**) sends a pulse on
its XVS pin at the start of each frame; the other (the **sink**) starts its frame on that
pulse. It takes one wire between the two camera boards and two settings. It is off by
default.

Everything here was measured on one board on 2026-12-14 (US Central time), with the two
IMX477 boards listed in the [README](../README.md#tested-with), CAMERA0 as the source and
CAMERA1 as the sink, at 4056×3040, 10-bit, 1050 MHz, 30 frames a second. What was not
checked says so.

**In short**

| | Without sync | With sync |
| --- | --- | --- |
| Time between the two cameras' frames | 5.7 to 11.9 ms, different at every start | 12 µs on average, never more than 46 µs |
| Frames lost | none | none after the first frame (ten minutes, five minutes) |
| Frame rate | each its own (30.003 a second, 0.3 parts in a million apart) | the source's, on both |
| Picture size | 4056×3040 | 4056×3040 on both |
| Exposure | each camera its own | the sink copies the source's exposure time and gain |

## What you need

- **Two IMX477 camera boards that bring out the XVS pin.** Both boards tested have a row
  of nine labelled through-holes along one edge. Counting from the square pad: 3V3,
  FSTROBE, SIOD, SIOC, GPO, **XVS**, **GND**, IR, 3V3. XVS and GND are side by side.
- **A wire from XVS to XVS, and one from GND to GND.** Nothing else on these pins. The
  VENTUNO Q's camera connectors carry no sync pin, so the wire goes from board to board.
  XVS is a 1.8 V signal: idle high, pulsing low ("The quiescent level should be 1.8V,
  pulsing to 0V", a Raspberry Pi engineer, forum link below). Do not connect it to 3.3 V
  logic.
- Only the IMX477 driver has sync. The IMX708 driver has none, so an IMX708 camera always
  runs by itself.

GPO is the sensor's line pulse (XHS). It is not wired and not used here. See
[Not known](#not-known).

## Turning it on

1. **Device tree.** Add `--sync` to the cameras you already name. The first connector is
   the source:

   ```bash
   sudo devicetree/make-camera-dtb.py --camera0 imx477 --camera1 imx477 --camera2 imx708 --sync 0,1
   ```

   Reboot into the camera entry. This gives the source's sensor node
   `trigger-mode = <1>`, and keeps the power of every camera in the list on from boot
   (`regulator-always-on`). A camera board without power pulls XVS down and takes the
   pulse away from the others (Raspberry Pi's "always-on", below).

2. **Frame server.** In `/etc/default/ventunoq-camera`:

   ```
   VQ_CAM_SYNC=0:1
   ```

   Then restart the server:

   ```bash
   sudo systemctl restart ventunoq-camera
   ```

   The format is `source:sink`. `0:1,2` would name two sinks; not tested.

**Turning it off:** `VQ_CAM_SYNC=off`, or leave the line out. The tree does not need to
change. The source keeps sending its pulse, and with the sync setting off that pulse
reaches no one: every camera runs by itself (measured, wire in).

The server refuses to start on a setting it cannot do: a connector that is not an IMX477,
a connector named twice, or an IMX477 left out of the list while sync is on (it would wait
for a pulse it never gets). Measured with `0:2`, `2:0`, `1` and `0:0`; the left-out case
needs a third IMX477 and was not tried.

## What the frame server does with sync on

- **Starts the source whenever the sink is asked for**, and keeps it running while the sink
  is. A sink gives no frame at all unless the source streams. Measured: asking only for the
  sink for 25 seconds, the source stayed up. When the source's capture program was killed,
  the next sink request started it again: 29 sink requests in the next 20 seconds, none
  failed.
- **Sets the sink's frame-length setting 2 lines shorter than the source's.** Only the
  blank gap after the picture is shorter (209 lines against 211); the picture is the same
  4056×3040 and the sink runs at the source's rate. Why this is needed is the next section.
- **Has the sink copy the source's exposure time and gain** on every frame
  (`vq-camera --follow`). Each camera measuring its own light would give two exposure
  times, and a sync where the two exposures do not cover the same instant.
- **Leaves out the sink's first 4 frames.** Its first frame comes out white (brightness
  255 of 255, measured), exposed while it waited for the first pulse.
- **Puts each receiver's interrupt on its own processor core.** The kernel stamps a frame's
  time in that interrupt. With both on core 0 (the default), two frames that end together
  are stamped one after the other, and the second stamp was 0.65 ms late. The cameras were
  in step; the timestamps said otherwise. The server moves `msm_csid0`, `msm_csid1` and
  `msm_csid2` to cores 1, 2 and 3.
- **Puts each frame's kernel timestamp on the picture**: header `X-Frame-Monotonic-Us`, and
  `last_frame_monotonic_us` in `/status`. The server still picks each camera's pictures by
  itself, so two JPEGs fetched one after the other are not a pair from the same frame. Pair
  them by timestamp.
- `/status` also says `sync_role` (`source`, `sink` or null) and, for a sink, `sync_source`.

## Why the sink's frame-length setting is 2 lines shorter

With equal settings, the sink skips a frame about every 30 seconds. This is why, and why
2 lines shorter stops it at no cost.

1. **Once synced, the sink's frame-length setting is not its frame length.** The pulse
   decides how long the sink's frame really is. The setting only says how early the sink
   is ready for the next pulse.
2. **The pulse must not come before the sink is ready.** A pulse that comes later is fine:
   the sink waits. A pulse that comes early is not taken, and that frame is lost.
3. **The same setting is not the same time.** Both sensors are set to 3251 lines per frame
   (3040 picture lines and 211 blank). Each times a line from its own board's crystal.
   Running free, CAMERA1's frame lasted 33330.4394 µs and CAMERA0's 33330.4298 µs (6000
   frames each, measured). CAMERA1's is 0.287 parts in a million longer: 9.6 ns more per
   frame. So with equal settings the sink is always the one that is very slightly late.
4. **The sink works in whole lines of its own.** Only the frame pulse is shared, not the
   line pulse. So those 9.6 ns a frame add up inside one line, which lasts 10.25 µs in
   this mode. After about 1070 frames (36 seconds) they make a whole line: the pulse now
   comes one line before the sink is ready, is not taken, and a frame is lost. Then it
   starts over.
5. **Two lines shorter** means the sink is ready about 20 µs before every pulse and waits
   for it. The pulse can never be early.

What was measured to check each step:

- **The skips match the clocks.** With equal settings for 5 minutes, the sink skipped 9
  frames, one every 873 to 1028 frames. Point 3 predicts one every 1071.
- **The one-line slide is visible.** The time between the two cameras, averaged over each
  100 frames, rises by about 9 µs over about 950 frames and then drops back at once: a
  sawtooth one line high. With equal settings every drop is at a skipped frame (frames
  882, 1859, 2760, ...). With the sink 2 lines shorter the sawtooth is the same and no frame
  is skipped (−17 to −10 µs, then back).
- **Early does not work at all.** With the sink's setting 2 lines longer than the source's,
  the sink gave 2 frames in 2 minutes.
- **The shorter setting does not change the exposure.** With a fixed exposure and gain on
  both cameras, the sink's brightness was measured in bands of rows from the first row read
  out, with the sink 2, 100 and 163 lines shorter (163 is the most the driver allows at 30
  a second). At an exposure of 1000 lines, the first bands read `19.3 19.7 20.8 34.0 42.7
  46.8` at 2 lines shorter and `19.3 19.6 20.8 33.9 42.7 46.9` at 163. They are the same to
  0.1 in every band. The test can see a change: 1161 lines of exposure instead of 1000 gave
  `19.9 20.4 21.7 35.7 44.5 48.8`. The same result held at 100 and 200 lines of exposure.
  This was not expected: a Raspberry Pi engineer's description (below) suggests a sink that
  waits should expose longer. With a steady pulse it does not.
- **Not tested: a pair whose sink has the faster crystal.** Equal settings should then
  never skip, since the sink is always ready first. The 2 lines cover both cases. By
  arithmetic, not tested: the sink stays ready first unless the two crystals differ by
  more than about 300 parts in a million (one spare line in 3251), a thousand times the
  0.287 measured here.

Sony states the rule for the IMX477 in a manual that is not public (below), so steps 1, 2
and 4 are what our measurements and other people's show, not Sony's own text.

## Results

All with the wire in, CAMERA0 source, CAMERA1 sink, 4056×3040, 10-bit, 1050 MHz, 30 a
second. Timestamps are the kernel's, with the interrupts on separate cores.

| Run | Frames (source / sink) | Frames lost after the start | Sink minus source, mean (standard deviation) | Furthest apart |
| --- | --- | --- | --- | --- |
| Equal settings, 5 min | 9000 / 8987 | 9 | +4.3 µs (4.0) | 31 µs |
| Sink 2 lines shorter, 10 min | 18,000 / 17,996 | 0 | −13.3 µs (3.7) | 46 µs |
| Sink 2 lines shorter, 5 min, this repository's code | 9000 / 8996 | 0 | −12.1 µs (3.9) | 35 µs |
| Sink 2 lines longer, 2 min | 3600 / 2 | almost all | | |

- The sink always loses its first frame (the first gap is two frames long) and starts
  about 5 frames after the source. The table's last-but-one column counts losses after
  that.
- Before the wire: both cameras as sources ran normally (300 frames each), so a source
  with nothing attached is harmless. Both as sinks gave 0 frames in 15 seconds.
- The 10-minute run ended at 37.1 °C board temperature, with nothing in the kernel log.
- The frame server with sync on (this repository's code): first sink picture normal
  (brightness 72, not white), source kept up by sink requests alone, recovery after the
  source's capture program was killed, both cameras idle 14 seconds after the last
  request.
- With sync off and the wire still in: each camera runs and exposes by itself, CAMERA1 on
  its own included, and both blank gaps are 211 lines.
- `devicetree/make-camera-dtb.py --sync 0,1` writes the same tree as the one these runs
  booted, node names aside (compared with `dtc`).
- The exposure test, repeated with `tools/sync-exposure-test.py` from this repository:
  sink 2, 100 and 163 lines shorter gave the same row bands to 0.1 (`18.4 18.6 19.2 29.6
  38.5 44.7`), and 1098 and 1161 lines of exposure read brighter, in order. The first run
  of that series is left out: the view in front of the sink changed during it (the
  source's brightness did not).

## Measuring it yourself

Stop the frame server first (`sudo systemctl stop ventunoq-camera`); the tests set the
cameras up with its code.

```bash
sudo SYNC_TEST_DUMP=/tmp/sync tools/sync-test.py 2 9000
```

That streams 9000 frames (5 minutes) from CAMERA0 and CAMERA1 as source and sink, with the
sink 2 lines shorter, and prints frames, losses and offsets. Then print the sawtooth:

```bash
tools/sync-analyse.py /tmp/sync
```

`SYNC_TEST_SINK_LINES=0` gives equal settings, and shows the skips. `MODE` 0 runs both
cameras by themselves. Every option is in each script's header.

- `tools/sync-server-test.py`: the frame server checks above, against a server you run
  by hand on a spare port.
- `tools/sync-exposure-test.py`: the exposure-by-rows test.
- `tools/offset-test.py`: the free-running clocks (its "ppm" figure).

## What is published

Read in December 2026. Forum quotes are as written there.

- **Sony's IMX477 datasheet**, section 6-9-5, "Dual sensor synchronization operation
  (Multi camera compatible)": the sensor "supports synchronized shooting operation of two
  or more image sensors by implementing both slave and master mode for each sensor... See
  'Dual Camera' of Software reference manual for details." That manual is not public, and
  no copy was found. This is why the rule is not written down anywhere public. (A copy of
  the datasheet: [Arducam](https://docs.arducam.com/Raspberry-Pi-Camera/Native-camera/source/IMX477-DS.pdf).)
- **Raspberry Pi's engineers**, on the
  [Raspberry Pi forum](https://forums.raspberrypi.com/viewtopic.php?t=281913):
  - 6by9, 2020-08-05: "The XVS signal triggers/denotes the start of readout. Exposure
    started a configured number of lines before that... If the rate of trigger pulses
    coming in on XVS isn't very close to that expected, then the exposure is going to be
    far longer than intended... All a bit weird and unclear in the datasheet, so it's
    likely to need a bit of experimentation."
  - njh, 2026-02-07
    ([thread](https://forums.raspberrypi.com/viewtopic.php?t=394860)): "XVS is supposed to
    be used to synchronize identically configured cameras." A pulse from outside "must be
    very close to the configured frame rate". And: "ISTR it's better to err on one side
    than the other, but I can't remember if that's fast or slow." Our measurement answers
    that: the pulse may come late, not early.
  - njh, 2025-03-25 ([thread](https://forums.raspberrypi.com/viewtopic.php?t=385319)):
    "The quiescent level should be 1.8V, pulsing to 0V." "Idle cameras would sink large
    currents, and confuse the others. The "always-on" parameter is supposed to put a stop
    to that."
- **The same rule, measured on the IMX477 by a forum user** (HermannSW, 2020-10-11, in the
  first thread above): sink set to 80 frames a second, pulses from a signal generator. At
  80 pulses a second, every frame arrived. At 84 (pulses earlier than the sink expects), no
  frames at all. At 60 (later), 60 frames a second.
- **The same periodic loss, reported by another user** (catubc, 2025-12-23, second thread
  above): "it seems that periodic frame drops are unavoidable... off by 1-5 frames over a
  60 sec period." No cause is given there. Ours was 2 a minute, before the 2 lines.
- **The rule stated outright for another sensor**: Kurokesu's
  [AR0234 driver](https://github.com/Kurokesu/ar0234-rpi-driver), mode `sync-sink`:
  "Trigger period must not be shorter than configured frame length."
- **Why the slide is counted in whole lines**: Framos's
  [note on Sony rolling-shutter sensors](https://docs.framos.com/en/latest/FSMEcosystem/ApplicationGuides/MultiSensorSynchronization.html).
  With only XVS shared, the sensors line up "within one horizontal line period (1H)", and
  "when sensors use different INCK sources, some frame-to-frame phase drift can occur".
  With XVS and XHS both shared, it is "a few sensor clock periods".
- Raspberry Pi's own how-to for the HQ camera:
  [Synchronous Captures](https://github.com/raspberrypi/documentation/blob/master/documentation/asciidoc/accessories/camera/synchronous_cameras.adoc)
  (wiring, `always-on`, the `trigger_mode` switch this driver also has). The parts read
  say nothing about frame length.

## Not known

- What the sensor does inside. Sony's "Dual Camera" chapter would say.
- Why an early pulse gives no frames at all, not every other frame. HermannSW saw the same,
  and no one explains it.
- Whether 1 line shorter would be enough. 2 has margin and costs nothing that was
  measured.
- Whether also wiring GPO (the line pulse, XHS) would remove the one-line slide. The
  driver has no setting for it. Not tried.
- Two or more sinks, other sizes, 12-bit, other frame rates, runs longer than ten minutes:
  not tried with sync.
- Whether both exposures cover the same instant optically (for example, a flash seen by
  both). The timestamps and the copied exposure say they should. Not tested.
