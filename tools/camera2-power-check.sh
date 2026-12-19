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
#   2. Saves the kernel log of the CAMERA2 probe with Qualcomm's sensor, I2C and GPIO debug
#      log on. The driver probes only at boot (a cam-server restart does not probe again),
#      so this takes a reboot: "log" turns the debug log on for the next boot, "collect"
#      (after the reboot) saves the log, turns the debug log off and removes the setting.
#      The log shows when TLMM 82 went high and when the sensor ID read failed.
#
# Usage: sudo sh camera2-power-check.sh [measure|log|collect|both]
#   both (the default) = measure, then log. Reboot, then run collect.
# Needs: gpiodetect and gpioset (package gpiod), systemd's cam-server unit.
set -eu

STEP=${1:-both}
LINE=82
# Qualcomm debug module bits: CAM_SENSOR (5), CAM_CCI (14), CAM_RES (21), CAM_SENSOR_UTIL (36).
MDL=0x1000204020
PARAM=/sys/module/camera_qcs8300/parameters/debug_mdl
CONF=/etc/modprobe.d/camera2-debug.conf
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

debug_on() {
	echo "options camera_qcs8300 debug_mdl=$MDL" > "$CONF"
	echo "== Wrote $CONF: Qualcomm's debug log is on from the next boot."
	echo "Qualcomm's driver probes the sensors only at boot (a cam-server restart does not),"
	echo "so reboot now, then run:"
	echo "  sudo sh $0 collect"
}

collect() {
	if [ -r "$PARAM" ] && [ "$(cat "$PARAM")" != "$MDL" ]; then
		echo "debug_mdl is $(cat "$PARAM"), not $MDL: did you run '$0 log' and reboot?"
	fi
	dmesg > "$OUT"
	echo "== Saved $(wc -l < "$OUT") lines to $OUT"
	echo "== CAMERA2 (slot 27) probes, the lines that matter (full log in the file):"
	# Slot 27's GPIO (its Linux number, from the request line), its reset steps, and what
	# CCI2 (CAMERA2's I2C controller) got back.
	awk '/cam-sensor2727, i: 0, gpio/ {for (k = 1; k < NF; k++) if ($k == "gpio") g = $(k + 1); print; next}
		g && $0 ~ ("set val " g " *$") {print; s8 = 1; next}
		s8 && /Seq type: 8/ {print; s8 = 0; next}
		{s8 = 0}
		/CCI2_.*ERROR with Slave/ {print; c2 = 1; next}
		/CCI[013-9]_/ {c2 = 0}
		c2 && /read id/ {print; next}
		/Probe (failed|success).*slot:27/ {print; print "--"; c2 = 0}' "$OUT" || true
	grep -q "Probe" "$OUT" || echo "No probe lines: the kernel log may have rolled over. Run collect soon after boot."
	[ -w "$PARAM" ] && echo 0 > "$PARAM"
	rm -f "$CONF"
	echo "== Debug log off; removed $CONF."
}

case "$STEP" in
	measure) measure ;;
	log) debug_on ;;
	collect) collect ;;
	both) measure; debug_on ;;
	*) echo "usage: $0 [measure|log|collect|both]"; exit 1 ;;
esac
