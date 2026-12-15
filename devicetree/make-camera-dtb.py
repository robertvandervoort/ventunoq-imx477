#!/usr/bin/env python3
"""Build a device tree for the Arduino VENTUNO Q with the cameras on the open kernel drivers.

The stock tree hands the camera hardware to Qualcomm's camera stack. This takes the tree
the board booted with and hands the connectors you name to the upstream drivers instead:
qcom-camss (receivers and capture), i2c-qcom-cci (camera I2C) and a sensor driver, imx477
or imx708. The kernel has no runtime overlays (CONFIG_OF_OVERLAY is unset), so the result
is a whole tree that GRUB loads with `devicetree` (41_ventunoq_camera).

Usage: sudo ./make-camera-dtb.py --camera0 imx477 [--camera1 imx477] [--camera2 imx708]
                                 [--sync SOURCE,SINK[,SINK]] [--power-on LIST]
                                 [--base in.dtb] [--out out.dtb]

  --cameraN MODEL   the sensor on connector CAMERAn: imx477 or imx708. Name only the
                    connectors that have a camera plugged in.
  --base FILE       the tree to start from. Default: /boot/ventunoq-camera/monaco-base.dtb
                    if it exists; otherwise the running tree (/sys/firmware/fdt), which is
                    then saved under that name. The base must be a tree without the
                    cameras, so the first run has to happen on the stock boot entry.
  --out FILE        default /boot/ventunoq-camera/monaco-camera.dtb
  --sync LIST       hardware sync between IMX477s whose XVS pads are wired together
                    (../docs/SYNC.md), for example --sync 0,1. The first connector is
                    the source. Leave it out for no sync.
  --power-on LIST   connectors whose power switch stays on from boot, for example
                    --power-on 2. Without it a switch is on only while the sensor driver
                    uses the camera. Use it to measure the enable pin with a meter, or
                    for a camera board that needs time to start (not tested to help).

What it adds, for each connector named:

  - camss switched on, with the two receiver supply rails it needs.
  - The connector's I2C controller in its upstream form, at 400 kHz:
    CAMERA0 cci@ac13000 (gpio57/58), CAMERA1 cci@ac14000 (gpio59/60, first pin state only:
    the second one, gpio31/32, belongs to the fan controller's I2C bus), CAMERA2
    cci@ac15000 (gpio61/62, first pin state only: the second one names gpio55, the
    Bluetooth enable pin).
  - The sensor at 0x1a, two data lanes, linked to the connector's receiver (CSIPHYn).
    Its link-frequencies lists every link frequency in LINK_HZ below; the sensor drivers
    in ../kernel offer them as a setting and start on the highest.
  - The connector's power switch: TLMM 64 (CAMERA0), TLMM 75 (CAMERA1), TLMM 82 (CAMERA2).
  - CAMERA0 and CAMERA1: the connector's second control pin held high (TLMM 24, TLMM 41;
    "CAM_CUSTOM1" and "CAM_CUSTOM2" in Qualcomm's tree). Measured: low, no frame arrives;
    high, frames arrive.
  - With --sync: the source's sensor node gets `trigger-mode = <1>`, so the imx477 driver
    makes it drive a pulse on XVS at every frame start. The sinks get no property: they
    follow the imx477 module parameter `trigger_mode` (0 = run alone, 2 = sink), which the
    frame server sets, so sync can be switched off without a new tree. The power switches
    of every connector in the list stay on from boot (`regulator-always-on`): a camera
    board without power pulls XVS down and takes the pulse away from the others
    (Raspberry Pi's HQ camera documentation, "always-on").

The kernel must not load Qualcomm's camera driver on this tree (both claim the same
hardware): 41_ventunoq_camera passes module_blacklist=camera_qcs8300.

Booted and measured: IMX477 on CAMERA0 and CAMERA1 with IMX708 on CAMERA2, without
sync and with --sync 0,1. Other combinations produce a tree that compiles; they were not
booted. See ../docs/INSTALL.md.
"""

import argparse
import os
import re
import subprocess
import sys

I2C_HZ = 400000
# Link frequencies each sensor may use, in Hz. Bits per second on one lane = 2 x this.
# All measured on this board with full-size frames, 2026-12-13 (../docs/LINK-RATES.md).
# IMX477: 1050 MHz is the sensor's limit.
# IMX708: 450 and 960 MHz are the two rates Raspberry Pi's driver has timings for.
LINK_HZ = {
    "imx477": (450000000, 750000000, 900000000, 1050000000),
    "imx708": (450000000, 960000000),
}


def node_span(s: str, header: str) -> tuple[int, int]:
    """Start and end (after the closing brace line) of the node that starts with header."""
    start = s.index(header)
    indent = header[: len(header) - len(header.lstrip("\t"))]
    end = s.index("\n" + indent + "};", start) + len("\n" + indent + "};")
    return start, end


BASE = "/boot/ventunoq-camera/monaco-base.dtb"
OUT = "/boot/ventunoq-camera/monaco-camera.dtb"


def read_base(path: str) -> str:
    """The base tree as source text, with /chosen cut down to stdout-path. The EFI stub
    writes bootargs, the memory map, the system table and the KASLR seed afresh on every
    boot; stale copies could point at memory that no longer holds what they say."""
    s = subprocess.run(["dtc", "-q", "-I", "dtb", "-O", "dts", path],
                       capture_output=True, check=True).stdout.decode()
    m = re.search(r"\n\tchosen \{\n(.*?)\n\t\};", s, re.S)
    assert m, "no /chosen node in the base tree"
    keep = [line for line in m.group(1).split("\n") if "stdout-path" in line]
    return s[: m.start()] + "\n\tchosen {\n" + "\n".join(keep) + "\n\t};" + s[m.end():]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    for n in (0, 1, 2):
        parser.add_argument(f"--camera{n}", choices=sorted(LINK_HZ), metavar="MODEL",
                            help=f"sensor on connector CAMERA{n}: imx477 or imx708")
    parser.add_argument("--base", help=f"tree to start from (default {BASE}, else the running tree)")
    parser.add_argument("--out", default=OUT, help=f"default {OUT}")
    parser.add_argument("--power-on", metavar="LIST",
                        help="connectors whose power switch stays on from boot, e.g. 2 or 0,2")
    parser.add_argument("--sync", metavar="SOURCE,SINK[,SINK]",
                        help="IMX477 connectors with XVS wired together; the first is the source")
    args = parser.parse_args()
    models = {n: getattr(args, f"camera{n}") for n in (0, 1, 2)}
    if not any(models.values()):
        parser.error("name at least one camera, for example --camera0 imx477")
    sync: tuple[int, ...] = ()
    if args.sync:
        if not re.fullmatch(r"[012](,[012])+", args.sync):
            parser.error("--sync wants two or three connector numbers, for example 0,1")
        sync = tuple(int(n) for n in args.sync.split(","))
        if len(set(sync)) != len(sync):
            parser.error("--sync names a connector twice")
        for n in sync:
            if models[n] != "imx477":
                parser.error(f"--sync names CAMERA{n}, which is not given as --camera{n} imx477; "
                             "only the imx477 driver has hardware sync")
    source = sync[0] if sync else None
    power_on: tuple[int, ...] = ()
    if args.power_on:
        if not re.fullmatch(r"[012](,[012])*", args.power_on):
            parser.error("--power-on wants connector numbers, for example 2 or 0,2")
        power_on = tuple(int(n) for n in args.power_on.split(","))
        for n in power_on:
            if not models[n]:
                parser.error(f"--power-on names CAMERA{n}, which has no --camera{n}")
    dst = args.out
    src = args.base or (BASE if os.path.exists(BASE) else "/sys/firmware/fdt")
    s = read_base(src)
    assert "qcom,qcs8300-camss" in s, "no camss node in the base tree: is this a VENTUNO Q?"
    if "sony,imx" in s:
        sys.exit(f"{src} already has the cameras. Boot the stock 'Ubuntu' entry once and "
                 f"run this again, or pass --base with a tree from before the change.")
    if src == "/sys/firmware/fdt":
        os.makedirs(os.path.dirname(BASE), exist_ok=True)
        with open(BASE + ".dts", "w") as handle:
            handle.write(s)
        subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", BASE, BASE + ".dts"], check=True)
        os.remove(BASE + ".dts")
        print("saved the running tree as", BASE)

    def named_phandle(name: str) -> str:
        m = re.search(r"\n(\t+)" + re.escape(name) + r" \{\n(?:\1\t[^\n]*\n)*?\1\tphandle = <(0x[0-9a-f]+)>;", s)
        assert m, name
        return m.group(2)

    def regulator_phandle(name: str) -> str:
        i = s.index(f'regulator-name = "{name}";')
        m = re.search(r"phandle = <(0x[0-9a-f]+)>;", s[i:s.index("};", i)])
        assert m, name
        return m.group(1)

    tlmm = re.search(r"pinctrl@f100000 \{.*?\n\t\t\tphandle = <(0x[0-9a-f]+)>;", s, re.S).group(1)
    camcc = re.search(r"clock-controller@ade0000 \{.*?\n\t\t\tphandle = <(0x[0-9a-f]+)>;", s, re.S).group(1)
    scl0_on, sda0_on = named_phandle("cci_i2c_scl0_active"), named_phandle("cci_i2c_sda0_active")
    scl0_off, sda0_off = named_phandle("cci_i2c_scl0_suspend"), named_phandle("cci_i2c_sda0_suspend")
    cci1_on, cci1_off = named_phandle("cci1-0-default-state"), named_phandle("cci1-0-sleep-state")
    cci2_on, cci2_off = named_phandle("cci2-0-default-state"), named_phandle("cci2-0-sleep-state")
    rst0_on, rst2_on = named_phandle("cam_sensor_active_rst0"), named_phandle("cam_sensor_active_rst2")
    l4a, l5a = regulator_phandle("vreg_l4a"), regulator_phandle("vreg_l5a")
    top = max(int(x, 16) for x in re.findall(r"phandle = <(0x[0-9a-f]+)>;", s))
    (ph_clk, ph_pwr0, ph_pwr1, ph_s0, ph_c0, ph_s1, ph_c1,
     ph_pwr2, ph_s2, ph_c2) = (hex(top + i) for i in range(1, 11))

    # What each sensor driver asks the device tree for: its supply names, and the name it
    # gives its clock (imx477 takes the first clock, unnamed).
    SENSORS = {
        "imx477": (("VANA", "VDIG", "VDDL"), None),
        "imx708": (("vana1", "vana2", "vdig", "vddl"), "inclk"),
    }

    def sensor(model: str, power: str, own: str, remote: str, tabs: str, connector: int) -> str:
        supplies, clock_name = SENSORS[model]
        props = [f"clocks = <{ph_clk}>;"]
        if connector == source:
            props.append("trigger-mode = <0x01>;")
        if clock_name:
            props.append(f'clock-names = "{clock_name}";')
        props += [f"{name}-supply = <{power}>;" for name in supplies]
        props = "\n".join("\t" + line for line in props)
        text = f"""
camera@1a {{
\tcompatible = "sony,{model}";
\treg = <0x1a>;
{props}

\tport {{

\t\tendpoint {{
\t\t\tdata-lanes = <0x01 0x02>;
\t\t\tclock-noncontinuous;
\t\t\tlink-frequencies = /bits/ 64 <{" ".join(str(hz) for hz in LINK_HZ[model])}>;
\t\t\tphandle = <{own}>;
\t\t\tremote-endpoint = <{remote}>;
\t\t}};
\t}};
}};"""
        return "\n".join((tabs + line) if line else line for line in text.split("\n"))

    # 1. camss on, with the receiver rails (0.88 V and 1.2 V) and the three camera links.
    a, b = node_span(s, "\t\tisp@ac7a000 {\n")
    block = s[a:b]
    assert block.count('status = "disabled";') == 1
    block = block.replace('status = "disabled";', 'status = "okay";')
    block = block.replace("isp@ac7a000 {\n", f"isp@ac7a000 {{\n\t\t\tvdda-phy-supply = <{l4a}>;\n\t\t\tvdda-pll-supply = <{l5a}>;\n", 1)
    for port, own, remote in ((0, ph_c0, ph_s0), (1, ph_c1, ph_s1), (2, ph_c2, ph_s2)):
        if not models[port]:
            continue
        empty = f"\t\t\t\tport@{port} {{\n\t\t\t\t\treg = <0x0{port}>;\n\t\t\t\t}};"
        assert block.count(empty) == 1, f"camss port@{port}"
        block = block.replace(empty, f"""\t\t\t\tport@{port} {{
\t\t\t\t\treg = <0x0{port}>;

\t\t\t\t\tendpoint {{
\t\t\t\t\t\tclock-lanes = <0x07>;
\t\t\t\t\t\tdata-lanes = <0x00 0x01>;
\t\t\t\t\t\tremote-endpoint = <{remote}>;
\t\t\t\t\t\tphandle = <{own}>;
\t\t\t\t\t}};
\t\t\t\t}};""")
    s = s[:a] + block + s[b:]

    # 2. CCI1 (CAMERA1): on, first pin state only, clock rate, sensor on bus 0.
    if models[1]:
        a, b = node_span(s, "\t\tcci@ac14000 {\n")
        block = s[a:b]
        assert block.count('status = "disabled";') == 1
        block = block.replace('status = "disabled";',
                              f'status = "okay";\n\t\t\tassigned-clocks = <{camcc} 0x07>;\n\t\t\tassigned-clock-rates = <37500000>;')
        block, n0 = re.subn(r"pinctrl-0 = <[^>]*>;", f"pinctrl-0 = <{cci1_on}>;", block)
        block, n1 = re.subn(r"pinctrl-1 = <[^>]*>;", f"pinctrl-1 = <{cci1_off}>;", block)
        assert n0 == 1 and n1 == 1
        i = block.index("i2c-bus@0 {")
        j = block.index("\n\t\t\t};", i)
        bus = block[i:j]
        bus, n = re.subn(r"clock-frequency = <[^>]*>;", f"clock-frequency = <{I2C_HZ}>;", bus)
        assert n == 1
        bus += "\n" + sensor(models[1], ph_pwr1, ph_s1, ph_c1, "\t\t\t\t", 1)
        block = block[:i] + bus + block[j:]
        s = s[:a] + block + s[b:]

    # 3. CCI0 (CAMERA0) and CCI2 (CAMERA2) in their upstream form, after CCI1. Clocks,
    # interrupts and pins are the ones Qualcomm's own cci0 and cci2 nodes name, and the
    # ones mainline's monaco.dtsi has: cci_0_clk index 4 with its source index 5, SPI
    # interrupt 0x1cc, gpio57/58; cci_2_clk index 8 with its source index 9, SPI interrupt
    # 0x28b, gpio61/62. Both sources run at 37.5 MHz.
    def cci(address: str, interrupt: str, clock: int, pins_on: str, pins_off: str, camera: str) -> str:
        return f"""

\t\tcci@{address} {{
\t\t\tcompatible = "qcom,qcs8300-cci", "qcom,msm8996-cci";
\t\t\treg = <0x00 0x{address} 0x00 0x1000>;
\t\t\tinterrupts = <0x00 {interrupt} 0x01>;
\t\t\tclocks = <{camcc} 0x0d {camcc} {clock:#04x}>;
\t\t\tclock-names = "cpas_ahb", "cci";
\t\t\tassigned-clocks = <{camcc} {clock + 1:#04x}>;
\t\t\tassigned-clock-rates = <37500000>;
\t\t\tpower-domains = <{camcc} 0x00>;
\t\t\tpinctrl-0 = <{pins_on}>;
\t\t\tpinctrl-1 = <{pins_off}>;
\t\t\tpinctrl-names = "default", "sleep";
\t\t\t#address-cells = <0x01>;
\t\t\t#size-cells = <0x00>;
\t\t\tstatus = "okay";

\t\t\ti2c-bus@0 {{
\t\t\t\treg = <0x00>;
\t\t\t\tclock-frequency = <{I2C_HZ}>;
\t\t\t\t#address-cells = <0x01>;
\t\t\t\t#size-cells = <0x00>;
{camera}
\t\t\t}};
\t\t}};"""

    a, b = node_span(s, "\t\tcci@ac14000 {\n")
    cci0 = cci("ac13000", "0x1cc", 0x04, f"{scl0_on} {sda0_on}", f"{scl0_off} {sda0_off}",
               sensor(models[0], ph_pwr0, ph_s0, ph_c0, chr(9) * 4, 0)) if models[0] else ""
    cci2 = cci("ac15000", "0x28b", 0x08, cci2_on, cci2_off,
               sensor(models[2], ph_pwr2, ph_s2, ph_c2, chr(9) * 4, 2)) if models[2] else ""
    s = s[:b] + cci0 + cci2 + s[b:]

    # 4. Second control pin of each connector, held high from boot.
    a, b = node_span(s, "\t\tpinctrl@f100000 {\n")
    hog = """

\t\t\tcam{n}-custom-hog {{
\t\t\t\tgpio-hog;
\t\t\t\tgpios = <{pin:#04x} 0x00>;
\t\t\t\toutput-high;
\t\t\t\tline-name = "cam{n}-custom";
\t\t\t}};"""
    hogs = "".join(hog.format(n=n, pin=pin) for n, pin in ((0, 24), (1, 41)) if models[n])
    hogs += "\n\t\t};"
    assert s[b - len("\n\t\t};"):b] == "\n\t\t};"
    s = s[:b - len("\n\t\t};")] + hogs + s[b:]

    # 5. The cameras' 24 MHz crystal (each module has its own; one node stands for all)
    # and their power switches. On the camera connector one GPIO switches the camera
    # board's regulators on: TLMM 64 for CAMERA0, TLMM 75 for CAMERA1, TLMM 82 for CAMERA2.
    root_end = s.rindex("\n};")
    extra = f"""

\tcam-xclk {{
\t\tcompatible = "fixed-clock";
\t\t#clock-cells = <0x00>;
\t\tclock-frequency = <24000000>;
\t\tphandle = <{ph_clk}>;
\t}};"""
    switches = ((0, 64, ph_pwr0, rst0_on), (1, 75, ph_pwr1, None), (2, 82, ph_pwr2, rst2_on))
    for n, pin, phandle, pins in switches:
        if not models[n]:
            continue
        pinctrl = f'\n\t\tpinctrl-names = "default";\n\t\tpinctrl-0 = <{pins}>;' if pins else ""
        always_on = "\t\tregulator-always-on;\n" if n in sync or n in power_on else ""
        extra += f"""

\tcam{n}-power {{
\t\tcompatible = "regulator-fixed";
\t\tregulator-name = "cam{n}_power";
{always_on}\t\tgpio = <{tlmm} {pin:#04x} 0x00>;
\t\tenable-active-high;
\t\tstartup-delay-us = <300000>;{pinctrl}
\t\tphandle = <{phandle}>;
\t}};"""
    s = s[:root_end] + extra + s[root_end:]

    dts = os.path.splitext(dst)[0] + ".dts"
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dts, "w") as handle:
        handle.write(s)
    subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", dst, dts], check=True)
    print("wrote", dst, os.path.getsize(dst), "bytes; source kept as", dts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
