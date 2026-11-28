#!/usr/bin/env python3
"""Run the wrapped wing-t55 binary in a disposable root Linux container."""

import fcntl
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import zlib

from stage_wing_dsp import digest


def run(*args, error=None, **env):
    result = subprocess.run([sys.argv[1], *args], env={**os.environ, **env}, capture_output=True, text=True)
    assert result.returncode == int(error is not None) and (error is None or error in result.stderr), result
    return result


def main():
    bundle = Path("/usr/share/wing-t55")
    manifest = json.loads((bundle / "manifest.json").read_text())
    os.environ["TEST_BUILD_ID"] = str(manifest["build_id"])
    # Regular dummy glob entries; all open/ioctl calls for these are wrapped.
    for core in (50, 51, 52):
        Path(f"/dev/gpiochip{core}").touch(exist_ok=False)
    Path("/etc/wing-t55").touch(exist_ok=False)
    receipt = Path("/run/omc-wing-fpga.json")
    load = ("load", "--bench-muted", "--clocks-verified")
    boot1 = ("boot-dsp", "1", "--bench-muted")

    def expect_mask(mask):
        file = receipt.stat()
        assert (file.st_uid, file.st_mode & 0o777) == (0, 0o600)
        assert json.loads(receipt.read_text()) == {
            "manifest": str(bundle / "manifest.json"), "manifest_sha256": digest(bundle / "manifest.json"),
            "build_id": manifest["build_id"], "chip_select": 1, "bitstream_sha256": manifest["bitstream"]["sha256"],
            "spi_device": "/dev/spibone0", "dsp_runtime_mask": mask,
        }

    def frames(core, nonce=0x12345678, flags=1, reply_core=None, reserved=0):
        request = struct.pack(">4sI3xB24x", b"WDSP", 0x12345678, core)
        check = zlib.crc32(request)
        reply = struct.pack(">4sIIBBBBI", b"WDSR", 1, nonce, reply_core or core, 0, flags, reserved, check)
        return dict(WDSP_REQUEST=(request + struct.pack(">I", check)).hex(),
                    WDSP_REPLY=(reply + struct.pack(">I", zlib.crc32(reply))).hex())

    assert "wing-t55 clocks" in run("help").stdout
    assert "match the device tree" in run("pads").stdout
    run("pads", FAULT="pad-cdone", error="pad mux differs")
    run("pads", FAULT="pad-gate", error="pad mux differs")
    run("pads", FAULT="pad-ss3", error="pad mux differs")
    run(*boot1, error="no matching boot-local")
    run("clocks", READ_ONLY="1", error="no matching boot-local")
    run("load", "--bench-muted", error="clocks-verified")
    run(*load, FAULT="pad-miso", error="pad mux differs")
    run(*load, FAULT="short-fpga", error="short or failed passive SPI")
    assert not receipt.exists()
    run(*load, FAULT="old-caps", error="FPGA identity mismatch")
    assert not receipt.exists()
    loaded = run(*load)
    assert "ms after the last configuration byte" in loaded.stdout, loaded
    assert loaded.stdout.index("full FPGA from byte zero") < loaded.stdout.index("16-byte 0xFF trailer"), loaded
    expect_mask(0)
    pristine = receipt.read_bytes()

    unity = "fffff7dfbdffdf7bdf" * 3
    ready = 0x6001040
    live = dict(PRELOADED="1", PRIOR_ADDA=str(ready | 0x100), PRIOR_HA="24")
    def trace(result):
        return [s for s in result.stdout.splitlines() if s.startswith(("SS3 ", "HA ", "ADDA "))]

    codecs = (["SS3 1b 9e018b"] * 27 + ["HA 1a"] + ["SS3 1a " + frame for frame in
              ("9808c0", "988210090000003040", "308281c0", "300800", "300280", "40ad", "4186", "4400")])
    shift = ["HA 14", "SS3 14 " + unity, "HA 18"]
    assert trace(run("adda-init", PRELOADED="1")) == (["ADDA 0", "ADDA 1040", "ADDA 6001040"] + shift +
                ["HA 1b"] + codecs + ["HA 18"] + shift)
    patterned = bytes(range(27)).hex()
    assert trace(run("ha-write", patterned.upper(), **live)) == ["ADDA 6001040", "HA 14", "SS3 14 " + patterned,
                                                                "HA 18", "ADDA 6001140"]
    assert trace(run("ha-write", patterned, **{**live, "PRIOR_ADDA": str(ready)})) == [
        "ADDA 6001040", "HA 14", "SS3 14 " + patterned, "HA 18"]
    assert trace(run("adda-mute", "on", **live)) == ["ADDA 6001040"]
    assert trace(run("adda-mute", "off", PRIOR_ADDA=str(ready), PRIOR_HA="24", PRELOADED="1"))[-1] == "ADDA 6001140"
    for bad in ("0" * 53, "11" * 28, "0x" + patterned[2:], "+1" + patterned[2:]):
        run("ha-write", bad, error="usage")
    expect_mask(0)
    for args, env, error in ((["adda-mute", "off"], {}, "adda-init required"),
                             (["adda-init"], {"FAULT": "wrong-build"}, "identity mismatch"),
                             (["adda-init"], {"FAULT": "no-bclk"}, "fabric clocks outside"),
                             (["adda-init"], {"SHORT_FRAME": "3"}, "failed SS3"),
                             (["adda-init"], {"SHORT_FRAME": "37"}, "failed SS3"),
                             (["ha-write", patterned], {**live, "FAULT": "ss3-error"}, "failed SS3")):
        result = trace(run(*args, error=error, **{"PRELOADED": "1", **env}))
        assert not receipt.exists() and "ADDA 6001140" not in result
        if "identity mismatch" in error:
            assert not result
        else:
            assert result[-2:] == ["ADDA 1000", "HA 0"]
        run("adda-init", PRELOADED="1", error="no matching boot-local")
        receipt.write_bytes(pristine)
        receipt.chmod(0o600)

    # Read-only clock check keeps the receipt and touches nothing but reads.
    clocks = run("clocks", READ_ONLY="1", PRELOADED="1")
    assert clocks.stdout.count("PASS") == 4 and "within limits" in clocks.stdout, clocks
    assert receipt.read_bytes() == pristine
    slow = run("clocks", READ_ONLY="1", PRELOADED="1", FAULT="slow-rmii", error="outside the limits")
    assert "rmii" in slow.stdout and slow.stdout.count("PASS") == 3, slow
    run("clocks", READ_ONLY="1", PRELOADED="1", FAULT="no-bclk", error="outside the limits")
    slow = run("clocks", READ_ONLY="1", PRELOADED="1", FAULT="slow-r2", error="outside the limits")
    assert "ref" in slow.stdout and slow.stdout.count("PASS") == 3, slow
    assert receipt.read_bytes() == pristine
    # Stock order: L5, 20 ms, W9, 20 ms, then the sync pads; the mock checks the gaps.
    enabled = run("io-enable", "7", PRELOADED="1")
    assert [line for line in enabled.stdout.splitlines() if line.startswith("IO enable")] == [
        "IO enable 0", "IO enable 4", "IO enable 5", "IO enable 7"], enabled
    assert "L5 released, W9 released, Port B sync driven" in enabled.stdout, enabled
    expect_mask(0)
    cleared = run("io-enable", "4", PRELOADED="1", PRIOR_IO="7")
    assert "IO enable 4" in cleared.stdout and "L5 released, W9 low, Port B sync low" in cleared.stdout, cleared
    run("io-enable", "1", PRELOADED="1", error="only after L5")
    run("io-enable", "8", error="usage")
    run("boot-dsp", "5", "--bench-muted", error="usage")
    expect_mask(0)

    # MDIO: only after L5 and W9, skipped like stock when GPIO6_IO03 reads 1.
    run("mdio-init", PRELOADED="1", PRIOR_IO="4", error="needs io-enable")
    assert not receipt.exists()  # A refused mutating command still consumes the receipt.
    receipt.write_bytes(pristine)
    receipt.chmod(0o600)
    mdio = run("mdio-init", PRELOADED="1", PRIOR_IO="5")
    assert mdio.stdout.count("MDIO frame ffffffff50022100") == 2 and "MDIO idle after 128 bits" in mdio.stdout, mdio
    skipped = run("mdio-init", PRELOADED="1", PRIOR_IO="5", GPIO6_IO03="1")
    assert "stock skips" in skipped.stdout and "MDIO frame" not in skipped.stdout, skipped
    expect_mask(0)
    with open("/run/wing-t55.lock", "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        run(*boot1, error="bring-up lock unavailable")
    expect_mask(0)
    for core, mask in ((1, 0), (4, 1), (3, 9), (2, 13)):
        booted = run("boot-dsp", str(core), "--bench-muted", PRELOADED="1", **frames(core))
        assert f"DSP{core} reset pulsed" in booted.stdout, booted
        expect_mask(mask | (1 << (core - 1)))
    run("boot-dsp", "3", "--bench-muted", PRELOADED="1", error="already booted", **frames(3))

    def reject(error, fault="", prior="15", released=False, **reply):
        receipt.write_bytes(pristine)
        receipt.chmod(0o600)
        result = run(*boot1, error=error, PRELOADED="1", PRIOR_RESET=prior, FAULT=fault, **frames(1, **reply))
        assert not receipt.exists()
        # Any failure after the reset pulse starts must hold that DSP in reset.
        assert ("DSP reset re-asserted" in result.stdout) == released, result
        assert ("DSP held in reset" in result.stderr) == released, result

    reject("not all released", prior="14")
    reject("DSP reset readback", "bad-reset-readback", released=True)
    reject("FS and VALID", "audio-active")
    reject("FPGA identity mismatch", "wrong-build")
    reject("one continuous SS0 message", "bufsiz")
    reject("short or failed DSP transfer", "short-dsp", released=True)
    reject("short or failed WDSP", "short-reply", released=True)
    reject("no matching armed WDSP", "bad-crc", released=True)
    reject("no matching armed WDSP", nonce=0x12345679, released=True)
    reject("no matching armed WDSP", reply_core=4, released=True)
    reject("no matching armed WDSP", flags=0, released=True)
    reject("no matching armed WDSP", reserved=1, released=True)
    loader = bundle / "dsp1.ldr"
    wrong = (bundle / "dsp2.ldr").read_bytes()
    loader.write_bytes(wrong.ljust(loader.stat().st_size, b"\0"))  # Exercise hash, not stat.
    reject("SHA-256 mismatch: dsp1.ldr")
    print("Mocked pads, FPGA load, clocks, IO enable, MDIO init and DSP1/4/3/2 qualification passed;"
          " all negative paths failed closed.")


if __name__ == "__main__":
    main()
