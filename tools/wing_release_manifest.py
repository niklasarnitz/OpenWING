#!/usr/bin/env python3
"""Write the release manifest of one WING Compact T55 product image.

It pins the SHA-256 and source commit of every component that ends up in the
.wingfw: OMC, UI, kernel, DTB, initramfs, U-Boot, the FPGA bitstream with its
CSR files and board profile, the SPIBone driver and the four DSP loaders.
"""

import argparse
import json
from pathlib import Path

from stage_wing_dsp import DSP_BOARD_PROFILE, DSP_IMAGES, digest, provenance_field
from stage_wing_t55 import COMMIT, CSR_FILES, FPGA_IMAGE


def commit_of(path):
    commit = provenance_field(path, "source_commit")
    if not COMMIT.fullmatch(commit):
        raise ValueError(f"{path.name}: source_commit must be a full 40-digit commit")
    return commit


def files(root, names):
    return {name: digest(root / name) for name in names}


def build(args):
    bundle = args.bundle
    fpga = json.loads((bundle / "manifest.json").read_text())
    if not COMMIT.fullmatch(args.openwing_commit) or args.openwing_dirty not in ("true", "false"):
        raise ValueError("OpenWING commit must be a full commit and dirty must be true or false")
    return {
        "schema_version": 1,
        "target": "wing-compact-t55",
        "openwing": {"source_commit": args.openwing_commit, "source_dirty": args.openwing_dirty == "true"},
        "wingfw": {"file": args.wingfw.name, "sha256": digest(args.wingfw)},
        "uboot": {"version": args.uboot_version, "imx_sha256": digest(args.uboot_imx),
                  "config_sha256": digest(args.uboot_config)},
        "kernel": {"version": args.linux_version, "zimage_sha256": digest(args.kernel),
                   "config_sha256": digest(args.kernel_config), "dtb_sha256": digest(args.dtb)},
        "initramfs_sha256": digest(args.initramfs),
        "fpga": {
            "source_commit": fpga["source_commit"], "source_dirty": fpga["source_dirty"],
            "build_id": fpga["build_id"], "abi_version": fpga["abi_version"],
            "feature_flags": fpga["feature_flags"],
            "files": files(bundle, (FPGA_IMAGE, "manifest.json", *CSR_FILES, DSP_BOARD_PROFILE)),
        },
        "spibone_driver": {"source_commit": commit_of(bundle / "spibone.provenance.txt")},
        "dsp": {"source_commit": commit_of(bundle / "dsp.provenance.txt"), "files": files(bundle, DSP_IMAGES)},
        "omc": {"source_commit": commit_of(bundle / "omc.provenance.txt"), "sha256": digest(bundle / "omc")},
        "ui": {"source_commit": commit_of(bundle / "openwing-ui.provenance.txt"),
               "sha256": digest(bundle / "openwing-ui")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="staged /usr/share/wing-t55 directory")
    parser.add_argument("output", type=Path)
    for name in ("wingfw", "uboot-imx", "uboot-config", "kernel", "kernel-config", "dtb", "initramfs"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    for name in ("uboot-version", "linux-version", "openwing-commit", "openwing-dirty"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args()
    try:
        release = build(args)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"[error] T55 release manifest: {error}\n")
    args.output.write_text(json.dumps(release, indent=2) + "\n")


if __name__ == "__main__":
    main()
