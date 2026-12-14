#!/bin/bash
# Reload the sensor drivers and qcom-camss without a reboot (after build-modules.sh, say).
# udev's exec queue is held while qcom-camss registers its nodes: without that, udev's
# v4l_id can open a video node mid-probe and the driver dereferences a null pointer
# (kernel oops, seen 2026-12-13). Stop anything that has a camera open first.
# Usage: sudo tools/reload-sensors.sh
set -u
udevadm control --stop-exec-queue
trap 'udevadm control --start-exec-queue' EXIT
timeout 60 rmmod qcom_camss || { echo "rmmod qcom_camss failed (is a camera in use?)"; exit 1; }
for m in imx477 imx708; do
  if [ -d /sys/module/$m ]; then timeout 30 rmmod $m || { echo "rmmod $m failed"; exit 1; }; fi
done
for m in imx477 imx708; do timeout 30 modprobe $m || { echo "modprobe $m failed"; exit 1; }; done
timeout 60 modprobe qcom_camss || { echo "modprobe qcom_camss failed"; exit 1; }
sleep 6
udevadm control --start-exec-queue; trap - EXIT
sleep 4
echo reloaded
