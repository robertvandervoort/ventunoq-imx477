#!/usr/bin/env python3
"""Free a camera I2C bus whose data line is held low by a sensor left mid-byte.
usage: sudo i2c-unstick.py SDA_PIN SCL_PIN   (TLMM numbers; CAMERA0 57 58, CAMERA1 59 60)
Takes the two pins away from the I2C controller, sends clock pulses and a stop, gives them back."""
import mmap, os, struct, sys, time
sda_n, scl_n = int(sys.argv[1]), int(sys.argv[2])
fd = os.open('/dev/mem', os.O_RDWR | os.O_SYNC)
pin = lambda p: mmap.mmap(fd, 0x1000, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=0xf100000 + 0x1000 * p)
sda, scl = pin(sda_n), pin(scl_n)
w = lambda m, off, v: m.__setitem__(slice(off, off + 4), struct.pack('<I', v))
r = lambda m, off: struct.unpack('<I', m[off:off + 4])[0]
cfg_sda, cfg_scl = r(sda, 0), r(scl, 0)
before = (r(sda, 4) & 1, r(scl, 4) & 1)
w(scl, 4, 2); w(scl, 0, 0x203); time.sleep(0.001)
seen = []
for _ in range(18):
    w(scl, 4, 0); time.sleep(0.0005); w(scl, 4, 2); time.sleep(0.0005); seen.append(r(sda, 4) & 1)
w(scl, 4, 0); time.sleep(0.0005)
w(sda, 4, 0); w(sda, 0, 0x203); time.sleep(0.0005)
w(scl, 4, 2); time.sleep(0.0005)
w(sda, 0, cfg_sda); time.sleep(0.0005); w(scl, 0, cfg_scl); time.sleep(0.01)
print('before sda=%d scl=%d; sda during pulses %s; after sda=%d scl=%d' % (before + (''.join(map(str, seen)), r(sda, 4) & 1, r(scl, 4) & 1)))
