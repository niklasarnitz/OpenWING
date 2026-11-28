#!/usr/bin/env python3
"""Refuse WING images that could change the stock eMMC partition layout or the NOR.

The accepted rollback is reinstalling a rewrapped stock .wingfw, which only
works while the stock eMMC partition layout is intact. So nothing OpenWING
wraps may be able to write the eMMC or the NOR: U-Boot has no storage or
flash commands, and Linux sees no SD/MMC controller and only read-only NOR
partitions.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

# U-Boot options that can write a block device, flash or the environment.
FORBIDDEN_UBOOT = (
    "CMD_MMC", "CMD_GPT", "CMD_USB_MASS_STORAGE", "USB_FUNCTION_MASS_STORAGE", "CMD_USB",
    "CMD_FASTBOOT", "USB_FUNCTION_FASTBOOT", "CMD_DFU", "CMD_SF", "CMD_MTD", "CMD_NAND", "CMD_UBI",
    "CMD_SAVEENV", "CMD_ERASEENV", "CMD_FS_GENERIC", "CMD_EXT4_WRITE", "CMD_FAT", "FAT_WRITE",
)
MMC = ("/soc/bus@2100000/mmc@2190000", "/soc/bus@2100000/mmc@2194000",
       "/soc/bus@2100000/mmc@2198000", "/soc/bus@2100000/mmc@219c000")
NOR = "/soc/bus@2000000/spba-bus@2000000/spi@2008000/flash@0/partitions"


def check_uboot_config(path):
    enabled = {match[1] for match in re.finditer(r"^CONFIG_(\w+)=y$", Path(path).read_text(), re.M)}
    bad = sorted(enabled & set(FORBIDDEN_UBOOT))
    if bad:
        raise ValueError(f"{path}: U-Boot could write eMMC/NOR or the environment: {', '.join(bad)}")


def fdtget(dtb, *args):
    result = subprocess.run(["fdtget", str(dtb), *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def check_dtb(path):
    for node in MMC:
        status = fdtget(path, "-t", "s", node, "status")
        if status is None and fdtget(path, "-p", node) is not None:
            status = "okay"  # Present without status means enabled.
        if status not in (None, "disabled"):
            raise ValueError(f"{path}: {node} must be disabled (no eMMC/SD access)")
    for partition in (fdtget(path, "-l", NOR) or "").split():
        if "read-only" not in fdtget(path, "-p", f"{NOR}/{partition}").split():
            raise ValueError(f"{path}: NOR {partition} must be read-only")


def check_product_dtb(path):
    """G1 is either a flash pin or the product's active-low HA select, never both."""
    check_dtb(path)
    bus = "/soc/bus@2000000"
    spi = bus + "/spba-bus@2000000/spi@200c000"
    child = spi + "/headamp@2"
    pad = bus + "/pinctrl@20e0000/ss3grp"
    def prop(node, name, kind="x"):
        value = fdtget(path, "-t", kind, node, name)
        if not value:
            raise ValueError(f"{path}: missing {node}/{name}")
        return value

    if prop(bus + "/spba-bus@2000000/spi@2008000", "status", "s") != "disabled":
        raise ValueError("product NOR controller must be disabled")
    gpio2 = prop(bus + "/gpio@20a0000", "phandle")
    gpio3 = prop(bus + "/gpio@20a4000", "phandle")
    if (prop(spi, "cs-gpios") != f"{gpio2} 1b 1 {gpio2} 1a 1 {gpio3} 19 1" or
        prop(pad, "fsl,pins") != "168 538 0 5 0 1b0b0" or prop(pad, "phandle") not in prop(spi, "pinctrl-0").split() or
        prop(spi, "status", "s") != "okay" or fdtget(path, "-ts", child, "status") not in (None, "okay") or
        prop(child, "reg") != "2" or prop(child, "spi-max-frequency", "u") != "1875000" or
        prop(child, "compatible", "s") != "rohm,dh2228fv" or
        {"spi-cpol", "spi-cpha", "spi-cs-high", "spi-no-cs", "spi-lsb-first", "spi-3wire"} &
        set(fdtget(path, "-p", child).split())):
        raise ValueError("product SS3 must be ECSPI2 CS2, GPIO3_IO25 active-low, mode 0, 1875000 Hz")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uboot-config", type=Path)
    parser.add_argument("--dtb", type=Path)
    parser.add_argument("--product-dtb", type=Path)
    args = parser.parse_args()
    try:
        if args.uboot_config:
            check_uboot_config(args.uboot_config)
        if args.dtb:
            check_dtb(args.dtb)
        if args.product_dtb:
            check_product_dtb(args.product_dtb)
    except (OSError, ValueError) as error:
        sys.exit(f"[error] layout guard: {error}")


if __name__ == "__main__":
    main()
