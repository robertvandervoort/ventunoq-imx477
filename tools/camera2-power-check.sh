#!/bin/sh
# Check the power-enable line of the CAMERA2 connector on the stock camera stack.
#
# CAMERA2's enable line (CAM_IO0: pin 17 of the 22-pin connector, pin 11 of a 15-pin
# camera board) is TLMM 82. Qualcomm's stock device tree names it CAM_RESET2 for sensor
# slot 27, and Qualcomm's sensor driver drives it only while it probes or streams the
# sensor. After a failed probe it sets it low and lets it go. So 0 V on the pin after boot
# is expected and says nothing about the probe.
#
# This script does two things, both on the stock camera stack (Qualcomm's driver loaded):
#   1. Stops cam-server, drives TLMM 82 high and waits while you measure the enable pin on
#      the camera board. Press Enter to end; the line goes back low.
#   2. Turns on the debug log of Qualcomm's sensor, I2C and GPIO code, restarts cam-server
#      so it probes again, and saves the kernel log of that probe to a file. The log shows
#      whether TLMM 82 went high, for how long, and what the sensor ID read returned.
#
# Usage: sudo sh camera2-power-check.sh [measure|log|both]   (default: both)
# Needs: gpiodetect and gpioset (package gpiod), systemd's cam-server unit.
set -eu

STEP=${1:-both}
LINE=82
# Qualcomm debug module bits: CAM_SENSOR (5), CAM_CCI (14), CAM_RES (21), CAM_SENSOR_UTIL (36).
MDL=0x1000204020
PARAM=/sys/module/camera_qcs8300/parameters/debug_mdl
OUT=${OUT:-camera2-probe-$(date +%Y%m%d-%H%M%S).log}

[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }

CHIP=$(gpiodetect | awk '/\[f100000\.pinctrl\]/ {print $1; exit}')
[ -n "$CHIP" ] || { echo "no GPIO chip f100000.pinctrl: is this a VENTUNO Q?"; exit 1; }

measure() {
	echo "== Who holds TLMM $LINE now:"
	gpioinfo "$CHIP" | grep -E "line +$LINE:" || true
	echo "== Stopping cam-server so nothing probes the cameras meanwhile"
	systemctl stop cam-server
	# libgpiod 1.x needs --mode=signal to keep the line; 2.x keeps it by default.
	if gpioset --version 2>/dev/null | grep -q 'v1\.'; then
		gpioset --mode=signal "$CHIP" "$LINE=1" &
	else
		gpioset -c "$CHIP" "$LINE=1" &
	fi
	PID=$!
	sleep 0.5
	if ! kill -0 "$PID" 2>/dev/null; then
		echo "gpioset could not take TLMM $LINE (busy?). Nothing changed."
		systemctl start cam-server
		return 1
	fi
	echo
	echo "TLMM $LINE is now HIGH. Measure the enable pin on the camera board against ground"
	echo "(15-pin board: pin 11; 22-pin: pin 17). Note the voltage."
	echo "Press Enter to set it low again."
	read -r _
	kill "$PID"
	wait "$PID" 2>/dev/null || true
	if gpioset --version 2>/dev/null | grep -q 'v1\.'; then
		gpioset "$CHIP" "$LINE=0"
	else
		gpioset -c "$CHIP" -t 0 "$LINE=0"
	fi
	echo "TLMM $LINE low again. Starting cam-server."
	systemctl start cam-server
}

probe_log() {
	[ -w "$PARAM" ] || { echo "$PARAM not found: Qualcomm's camera driver is not loaded"; return 1; }
	OLD=$(cat "$PARAM")
	echo "$MDL" > "$PARAM"
	MARK="camera2-power-check $(date +%s)"
	echo "$MARK" > /dev/kmsg
	echo "== Restarting cam-server so it probes the sensors again (30 s)"
	systemctl restart cam-server
	sleep 30
	echo "$OLD" > "$PARAM"
	dmesg | sed -n "/$MARK/,\$p" > "$OUT"
	echo "== Saved $(wc -l < "$OUT") lines to $OUT"
	echo "== The lines that matter (full log in the file):"
	grep -E "gpio $LINE |set val $LINE|Seq type: 8|Probe (failed|success)|read id|CCI|cci" "$OUT" | head -60 || true
	if ! grep -q "Probe" "$OUT"; then
		echo "No probe lines after the restart. Make the setting survive a reboot instead:"
		echo "  echo 'options camera_qcs8300 debug_mdl=$MDL' | sudo tee /etc/modprobe.d/camera-debug.conf"
		echo "  sudo reboot   # then: sudo dmesg > camera2-probe-boot.log"
		echo "  (remove /etc/modprobe.d/camera-debug.conf afterwards)"
	fi
}

case "$STEP" in
	measure) measure ;;
	log) probe_log ;;
	both) measure; probe_log ;;
	*) echo "usage: $0 [measure|log|both]"; exit 1 ;;
esac
