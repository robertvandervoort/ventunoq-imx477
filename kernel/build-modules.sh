#!/usr/bin/env bash
# Build and install the four kernel modules the open camera path needs on an Arduino
# VENTUNO Q (Ubuntu linux-qcom kernel), for the running kernel:
#
#   qcom-camss     the kernel's own source plus three patches:
#                  qcom-camss-qcs8300-csiphy-gen2.patch (without it the qcs8300 receiver
#                  gets the wrong lane settings and no frame arrives),
#                  qcom-camss-qcs8300-lite.patch (without it the five small "lite" capture
#                  paths deliver no frame, and only two cameras can run at once) and
#                  qcom-camss-csid-buf-done-mask.patch (without it a program that opens
#                  the video device before it sets the links, as libcamera does, gets no
#                  frame; this one is our own fix, mainline has the same code)
#   i2c-qcom-cci   the kernel's own source plus i2c-qcom-cci-scl-stretch.patch (without it
#                  the camera I2C bus corrupts transfers at 400 kHz and locks up)
#   imx477         Raspberry Pi's sensor driver (their branch rpi-6.12.y, GPL-2.0), changed
#                  so it builds on this kernel and so the link frequency is a setting
#   imx708         Raspberry Pi's sensor driver (their branch rpi-6.18.y, GPL-2.0: the one
#                  with the 960 MHz link), changed the same way, built together with
#                  their ccs-pll.c (this kernel's own ccs-pll fails its clock calculation)
#                  This kernel ships neither sensor driver. The changes are listed at the
#                  top of imx477.c and imx708/imx708-core.c.
#
# They go to /lib/modules/<kernel>/updates/ventunoq-camera/, which depmod prefers over the
# kernel's own copies. Run again after every kernel update: the new kernel loads its own
# unpatched modules until this has run for it. It also rebuilds the early boot image
# (initramfs), which would otherwise load the kernel's own i2c-qcom-cci first.
#
# Needs: gcc make curl patch and linux-headers for that kernel.
# Usage: sudo ./build-modules.sh [--no-install] [kernel version, default the running one]
#        --no-install builds the modules, prints their srcversion and stops; no root needed.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
INSTALL=1
if [ "${1:-}" = "--no-install" ]; then INSTALL=0; shift; fi
KVER=${1:-$(uname -r)}
PKGVER=$(dpkg-query -W -f='${Version}' "linux-modules-$KVER")
TAG="Ubuntu-qcom-$PKGVER"
BASE="https://git.launchpad.net/~canonical-kernel/ubuntu/+source/linux-qcom/+git/noble/plain"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
fetch() { curl -fsS -m 60 -A curl -o "$2" "$BASE/$1?h=$TAG"; }

echo "kernel $KVER, source tag $TAG"
mkdir -p "$WORK/camss" "$WORK/cci" "$WORK/imx477" "$WORK/imx708"

CAMSS_FILES="Makefile camss-csid-4-1.c camss-csid-4-7.c camss-csid-gen1.h camss-csid-gen2.c
camss-csid-gen2.h camss-csid-gen3.c camss-csid-gen3.h camss-csid.c camss-csid.h
camss-csiphy-2ph-1-0.c camss-csiphy-3ph-1-0.c camss-csiphy.c camss-csiphy.h camss-format.c
camss-format.h camss-ispif.c camss-ispif.h camss-tpg-gen1.c camss-tpg.c camss-tpg.h
camss-vfe-17x.c camss-vfe-4-1.c camss-vfe-4-7.c camss-vfe-4-8.c camss-vfe-480.c
camss-vfe-690.c camss-vfe-gen1.c camss-vfe-gen1.h camss-vfe.c camss-vfe.h camss-video.c
camss-video.h camss.c camss.h"
for f in $CAMSS_FILES; do fetch "drivers/media/platform/qcom/camss/$f" "$WORK/camss/$f"; done
# The kernel's Makefile builds the module only when its config symbol is set.
sed -i 's/^obj-\$(CONFIG_VIDEO_QCOM_CAMSS) += qcom-camss.o$/obj-m += qcom-camss.o/' "$WORK/camss/Makefile"
grep -q '^obj-m += qcom-camss.o$' "$WORK/camss/Makefile"
patch -s "$WORK/camss/camss-csiphy-3ph-1-0.c" < "$HERE/qcom-camss-qcs8300-csiphy-gen2.patch"
patch -s -p1 -d "$WORK/camss" < "$HERE/qcom-camss-qcs8300-lite.patch"
patch -s -p1 -d "$WORK/camss" < "$HERE/qcom-camss-csid-buf-done-mask.patch"

fetch drivers/i2c/busses/i2c-qcom-cci.c "$WORK/cci/i2c-qcom-cci.c"
patch -s "$WORK/cci/i2c-qcom-cci.c" < "$HERE/i2c-qcom-cci-scl-stretch.patch"
echo "obj-m += i2c-qcom-cci.o" > "$WORK/cci/Makefile"

cp "$HERE/imx477.c" "$WORK/imx477/"
echo "obj-m += imx477.o" > "$WORK/imx477/Makefile"
cp -r "$HERE/imx708/." "$WORK/imx708/"
printf 'obj-m += imx708.o\nimx708-objs := imx708-core.o ccs-pll.o\n' > "$WORK/imx708/Makefile"

DEST="/lib/modules/$KVER/updates/ventunoq-camera"
[ "$INSTALL" = 1 ] && install -d "$DEST"
for d in camss cci imx477 imx708; do
  make -s -C "/lib/modules/$KVER/build" M="$WORK/$d" modules 2>&1 | grep -vE "compiler differs|kernel was built by|You are using|^$|Skipping BTF" || true
  for ko in "$WORK/$d"/*.ko; do
    if [ "$INSTALL" = 1 ]; then install -m 0644 "$ko" "$DEST/"; echo "installed $DEST/$(basename "$ko") srcversion $(modinfo -F srcversion "$ko")"
    else echo "built $(basename "$ko") srcversion $(modinfo -F srcversion "$ko")"; fi
  done
done
[ "$INSTALL" = 1 ] || exit 0
depmod -a "$KVER"
install -m 0755 "$HERE/initramfs-hook" /etc/initramfs-tools/hooks/ventunoq-camera
update-initramfs -u -k "$KVER" | tail -1
lsinitramfs "/boot/initrd.img-$KVER" > "$WORK/initramfs.list"
if grep -q "updates/ventunoq-camera/i2c-qcom-cci.ko" "$WORK/initramfs.list"; then
  echo "early boot image carries the patched i2c-qcom-cci"
else
  echo "the early boot image does NOT carry the patched i2c-qcom-cci" >&2; exit 1
fi
for m in qcom-camss i2c-qcom-cci imx477 imx708; do echo "$m -> $(modinfo -F filename "$m")"; done
