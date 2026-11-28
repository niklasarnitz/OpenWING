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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uboot-config", type=Path)
    parser.add_argument("--dtb", type=Path)
    args = parser.parse_args()
    try:
        if args.uboot_config:
            check_uboot_config(args.uboot_config)
        if args.dtb:
            check_dtb(args.dtb)
    except (OSError, ValueError) as error:
        sys.exit(f"[error] layout guard: {error}")


if __name__ == "__main__":
    main()
