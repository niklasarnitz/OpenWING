#!/usr/bin/env python3
"""Wrapper shim: delegate to the private implementation in lib/private/tools.

Before wrapping, refuse a U-Boot configuration or DTB that could change the
eMMC partition layout or write the NOR (see wing_layout_guard.py).
"""
import argparse
import importlib.util
import sys
from pathlib import Path

from wing_layout_guard import check_dtb, check_uboot_config


def _guard():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--uboot-config", type=Path, required=True,
                        help="the .config of the U-Boot build passed as --uboot-imx")
    parser.add_argument("--dtb", type=Path, required=True)
    args, rest = parser.parse_known_args()
    try:
        check_uboot_config(args.uboot_config)
        check_dtb(args.dtb)
    except (OSError, ValueError) as error:
        raise SystemExit(f"[error] refusing to wrap: {error}")
    sys.argv = [sys.argv[0], *rest, "--dtb", str(args.dtb)]


def _load_and_run():
    root = Path(__file__).resolve().parents[0]
    private = root / ".." / "lib" / "private" / "tools" / "build_linux_wingfw.py"
    private = private.resolve()
    spec = importlib.util.spec_from_file_location("_build_linux_wingfw", str(private))
    if spec is None or spec.loader is None:
        raise SystemExit("private implementation not found")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(private.parent))
    spec.loader.exec_module(mod)
    if hasattr(mod, "main"):
        mod.main()
    else:
        raise SystemExit("private implementation missing entrypoint")


if __name__ == "__main__":
    _guard()
    _load_and_run()
