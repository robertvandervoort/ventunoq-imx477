#!/usr/bin/env python3
"""Read the two CSV files sync-test.py wrote (SYNC_TEST_DUMP) and report, frame by frame, how
far the second camera's kernel timestamp is from the first camera's nearest frame.

usage: sync-analyse.py PREFIX [REFERENCE=0] [OTHER=1]

The mean offset per 100 pairs shows the one-line sawtooth ../docs/SYNC.md describes.
"""
import bisect, csv, sys

prefix = sys.argv[1]
a, b = (int(sys.argv[2]), int(sys.argv[3])) if len(sys.argv) > 3 else (0, 1)
ts = {n: [float(r["timestamp_s"]) for r in csv.DictReader(open(f"{prefix}-camera{n}.csv"))] for n in (a, b)}
for n in (a, b):
    gaps = [y - x for x, y in zip(ts[n], ts[n][1:])]
    med = sorted(gaps)[len(gaps) // 2]
    doubles = [(i, round(g * 1e3, 2)) for i, g in enumerate(gaps) if g > 1.5 * med]
    off = sum(1 for g in gaps if abs(g - med) > 100e-6 and g <= 1.5 * med)
    print(f"CAMERA{n}: {len(ts[n])} frames over {ts[n][-1] - ts[n][0]:.1f} s, usual gap {med * 1e3:.4f} ms, "
          f"gaps more than 0.1 ms off the usual: {off}, missing frames (gap of two periods or more): {len(doubles)} {doubles[:10]}")
ref = ts[a]
offs = []
for t in ts[b]:
    if t < ref[0] - 0.01 or t > ref[-1] + 0.01:
        continue  # the other camera was not delivering then
    j = bisect.bisect(ref, t)
    offs.append(t - min(ref[max(j - 1, 0):j + 1], key=lambda r: abs(r - t)))
# The offset averaged over each 100 frame pairs, in time order: shows a slow drift.
blocks = [offs[i:i + 100] for i in range(0, len(offs) - 99, 100)]
print("mean offset per 100 pairs, microseconds: " + " ".join(f"{sum(b) / len(b) * 1e6:+.1f}" for b in blocks))
us = sorted(o * 1e6 for o in offs)
mean = sum(us) / len(us)
sd = (sum((o - mean) ** 2 for o in us) / len(us)) ** 0.5
pick = lambda q: us[min(len(us) - 1, int(q * len(us)))]
print(f"CAMERA{b} minus CAMERA{a}, {len(us)} frame pairs, microseconds: middle value {pick(0.5):+.1f}, mean {mean:+.1f}, "
      f"standard deviation {sd:.1f}, 1% {pick(0.01):+.1f}, 99% {pick(0.99):+.1f}, smallest {us[0]:+.1f}, largest {us[-1]:+.1f}")
print(f"pairs further apart than 100 us: {sum(1 for o in us if abs(o) > 100)}; than 1 ms: {sum(1 for o in us if abs(o) > 1000)}")
