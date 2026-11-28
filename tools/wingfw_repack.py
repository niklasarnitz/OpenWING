#!/usr/bin/env python3
"""Shim: delegate to private implementation in lib/private/tools.

Rollback rewraps a stock .wingfw without changing it. After the private
repack, the output is unpacked again and must match the .wingfw recorded in
the source directory's metadata.json in header and both payloads; otherwise
the output is deleted. A changed header or payload could install something
that alters the eMMC partition layout, which the rollback must never do.
"""
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ARTIFACTS = ("header.ngc.txt", "app.lz4.dec", "rsrc.lz4.dec")


def _load(private_dir, name):
    spec = importlib.util.spec_from_file_location(f"_{name}", str(private_dir / f"{name}.py"))
    if spec is None or spec.loader is None:
        raise SystemExit("private implementation not found")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_and_run():
    private_dir = (Path(__file__).resolve().parent / ".." / "lib" / "private" / "tools").resolve()
    sys.path.insert(0, str(private_dir))
    repack, unpack = _load(private_dir, "wingfw_repack"), _load(private_dir, "wingfw_unpack")
    if len(sys.argv) not in (2, 4) or (len(sys.argv) == 4 and sys.argv[2] not in ("-o", "--output")):
        raise SystemExit("usage: wingfw_repack.py UNPACKED_DIR [-o OUTPUT.wingfw]")
    source = Path(sys.argv[1]).resolve()
    original = Path(json.loads((source / "metadata.json").read_text())["input"])
    if not original.is_file():
        raise SystemExit(f"[error] the original {original} must exist to prove an unchanged rewrap")
    output = (Path(sys.argv[3]) if len(sys.argv) == 4 else source.with_name(f"{source.name}.repacked.wingfw")).resolve()
    summary = repack.repack_firmware(source, output)
    with tempfile.TemporaryDirectory() as before, tempfile.TemporaryDirectory() as after:
        unpack.unpack_firmware(original, Path(before))
        unpack.unpack_firmware(output, Path(after))
        changed = [name for name in ARTIFACTS
                   if (Path(before) / name).read_bytes() != (Path(after) / name).read_bytes()]
    if changed:
        output.unlink()
        raise SystemExit(f"[error] refusing a rewrap that differs from {original.name}: {', '.join(changed)}")
    print(f"Rewrapped {original.name} unchanged: {summary['output']} ({summary['size']} bytes)")


if __name__ == "__main__":
    _load_and_run()
