#!/usr/bin/env python3
"""Stage the reviewed WING ADSP-21489 WDSP-v1 loader set, without hardware."""

import argparse
import hashlib
import re
import shutil
from pathlib import Path


DSP_BOARD_PROFILE = "dsp_board_profile.json"
DSP_BOARD_PROFILE_SHA256 = "1849b434f1c5a974d67a49795cff04ec26caa582a1336396ae022934aab9ee6a"
# The profile assigns DSP1=input, DSP2=bus, DSP3=fx1, DSP4=fx2. Pin each
# loader independently of the supplied checksums so a rewritten list cannot
# make a swap or an otherwise different build pass.
LOADERS = {
    "dsp1.ldr": "35b0072d3a8134e931a9a12414cff9163936832242db7e6f36043bcceb85de2d",
    "dsp2.ldr": "a259c5825e151384353238088dc1fb7648b8aa24e4ea943d9bc36bb62268e347",
    "dsp3.ldr": "511f6d67e897728c2e562a5ac4604452d9b333e12655096719807bc081d5fc68",
    "dsp4.ldr": "7cca1df8c76584af68050b1d7409c791e3c5de3ce687635692055fb68334efc1",
}
DSP_IMAGES = tuple(LOADERS)
PROVENANCE = {
    "target": "ADSP-21489",
    "boot": "spi-slave",
    "format": "raw-binary",
    "dsp_runtime_abi": "wdsp-v1",
    "dsp_board_profile_sha256": DSP_BOARD_PROFILE_SHA256,
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def provenance_field(path, key, value=None):
    """Return the single key=... line of a provenance file; check it if value is given."""
    lines = [line for line in path.read_text().splitlines() if line.startswith(f"{key}=")]
    if len(lines) != 1 or (value is not None and lines[0] != f"{key}={value}"):
        raise ValueError(f"{path.name} must declare exactly one {key}={value if value is not None else '...'}")
    return lines[0].split("=", 1)[1]


def stage(dsp, output):
    output.mkdir()
    try:
        with (dsp / "SHA256SUMS").open() as stream:
            actual = stream.read().splitlines()
        sums = [f"{value}  {name}" for name, value in LOADERS.items()]
        if sorted(actual) != sorted(sums):
            raise ValueError("DSP SHA256SUMS does not name the four reviewed role-bound loaders")
        for name, expected in {**LOADERS, DSP_BOARD_PROFILE: DSP_BOARD_PROFILE_SHA256}.items():
            shutil.copyfile(dsp / name, output / name)
            if digest(output / name) != expected:
                raise ValueError(f"DSP SHA-256 mismatch: {name}")
        shutil.copyfile(dsp / "provenance.txt", output / "dsp.provenance.txt")
        for key, value in PROVENANCE.items():
            provenance_field(output / "dsp.provenance.txt", key, value)
        # The release manifest records which OpenAudioDSP commit built the loaders.
        commit = provenance_field(output / "dsp.provenance.txt", "source_commit")
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("DSP provenance source_commit must be a full 40-digit commit")
        (output / "dsp.SHA256SUMS").write_text("\n".join(sums) + "\n")
    except Exception:
        shutil.rmtree(output)
        raise
    return commit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dsp", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        print(f"DSP loaders from OpenAudioDSP {stage(args.dsp, args.output)}")
    except (OSError, ValueError) as error:
        parser.exit(1, f"[error] WING DSP inputs: {error}\n")
