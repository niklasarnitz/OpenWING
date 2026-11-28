#!/usr/bin/env python3
"""Generate the manual loader's identity and payload pins from the built T55 CSR map."""

import csv
import json
import sys
from collections import Counter
from pathlib import Path

from stage_wing_dsp import DSP_BOARD_PROFILE, DSP_IMAGES, digest


CONTRACT = Path(__file__).resolve().parent.parent / "configs" / "t55-route-contract.json"
FPGA_IMAGE = "wing-fpga.hex.bin"


def endpoint(entry):
    """The contract tuple of one manifest route endpoint."""
    if "dsp" in entry:
        return [entry["id"], f"DSP{entry['dsp']}", entry["lane"], entry["slot"], entry["slot_id"], entry["dai"]]
    if "local" in entry:
        return [entry["id"], entry["local"], entry["channel"], entry["lane"], entry["slot"]]
    return [entry["id"], f"AES50{entry['aes50']}", entry["channel"]]


def check_routes(manifest, profile, contract):
    """Exact (id, label, slot/channel) agreement with the checked-in board contract, not just counts."""
    unavailable = sorted(entry["dsp"] for entry in manifest.get("unavailable_dsp", []))
    if unavailable != contract["unavailable_dsp"]:
        raise ValueError(f"T55 manifest must mark exactly DSP{contract['unavailable_dsp']} unavailable for live routing")
    slots = {core["id"]: core["slots_used"] for core in profile["dsp"] if core["id"] not in unavailable}
    for direction in ("sources", "destinations"):
        channels = manifest["channels"][direction]
        if Counter(entry["dsp"] for entry in channels if "dsp" in entry) != Counter(slots):
            raise ValueError(f"T55 routing {direction} exceed or omit the pinned SHARC profile slots")
        actual = [endpoint(entry) for entry in channels]
        for index, (got, want) in enumerate(zip(actual, contract[direction])):
            if got != want:
                raise ValueError(f"T55 routing {direction}[{index}] is {got}, board contract says {want}")
        if len(actual) != len(contract[direction]):
            raise ValueError(f"T55 routing has {len(actual)} {direction}, board contract has {len(contract[direction])}")


def check_contract(bundle, contract_path=CONTRACT):
    manifest = json.loads((bundle / "manifest.json").read_text())
    if manifest.get("benchmark_only") is not False or manifest["num_aes50_ports"] != 1 or any(
        {entry["aes50"] for entry in manifest["channels"][direction] if "aes50" in entry} != {"B"}
        for direction in ("sources", "destinations")
    ):
        raise ValueError("T55 SPIBone V1 requires the non-benchmark image with only physical AES50 port B (IC10)")
    profile = json.loads((bundle / DSP_BOARD_PROFILE).read_text())
    check_routes(manifest, profile, json.loads(contract_path.read_text()))
    if profile["bclk_hz"] > 28_125_000:
        raise ValueError("SPORT BCLK exceeds the SHARC slave-TX maximum at 450 MHz CCLK; need a revised paired profile")
    if manifest["audio"] != {name: value for name, value in profile.items() if name != "dsp"}:
        raise ValueError("FPGA manifest audio metadata disagrees with the paired SHARC profile")
    transport = manifest["transport"]
    expected_transport = {
        "device": "/dev/spibone0", "compatible": "openmixer,wing-spibone", "chip_select": 1,
        "mode": 0, "max_hz": 2000000, "protocol": "litex-spibone-burst", "address_unit": "byte",
    }
    if any(transport[key] != value for key, value in expected_transport.items()):
        raise ValueError("T55 SPIBone transport disagrees with the WING DTS")
    with (bundle / "csr.csv").open(newline="") as stream:
        rows = {row[1]: row[2:] for row in csv.reader(stream)
                if row and row[0] in ("csr_register", "memory_region", "constant")}
    fabric_hz = manifest["fabric_clock_hz"]
    # Stock clocking: E3 (1024 fs) is the fabric clock; R2 (25 MHz) the BL PLL
    # reference that yields 50 MHz RMII and feeds the DSP CLKINs.
    if (type(fabric_hz) is not int or fabric_hz <= 0 or
        fabric_hz != int(rows["config_clock_frequency"][0], 0) or manifest["rmii_clock_hz"] != 50_000_000 or
        manifest.get("reference_clock_hz") != 25_000_000 or profile["clkin_hz"] != 25_000_000):
        raise ValueError("T55 clock requirements disagree with the generated fabric clock, 25 MHz R2 or 50 MHz RMII")
    routing = manifest["routing"]
    if routing["base"] != 0x80000000 or int(rows["routing"][0], 0) != routing["base"]:
        raise ValueError("expected the generated WING routing window at 0x80000000")

    # The kernel must bootstrap at these ABI addresses; validate both the manifest
    # and the generated map. The loader uses the validated generated values below.
    names = "magic abi_version build_id capabilities status dsp_reset_release dsp_audio_enable dsp_audio_valid".split()
    regs = []
    for index, name in enumerate(names):
        key = f"wing_{name}"
        matches = [reg for reg in manifest["registers"] if reg["name"] == key]
        addr, count, access = rows[key]
        offset, mode = int(addr, 0), "RO" if index < 5 else "RW"
        if len(matches) != 1 or count != "1" or access.upper() != mode or offset != 0x1800 + 4*index or any(
            matches[0][field] != value for field, value in {"offset": offset, "width": 32, "access": mode}.items()
        ):
            raise ValueError(f"unexpected T55 register: {key}")
        regs.append(matches[0])

    # Appended after the ABI-2 block: pad releases held low at reset (W9, the
    # Port B sync pads, L5), free-running clock counters and the MDC/MDIO pads.
    def generated(key, offset, mode):
        addr, count, access = rows[key]
        return int(addr, 0) == offset and count == "1" and access.upper() == mode

    def control(key, offset, write_mask, bits):
        matches = [reg for reg in manifest["registers"] if reg["name"] == key]
        if (len(matches) != 1 or not generated(key, offset, "RW") or
            any(matches[0].get(field) != value for field, value in {
                "offset": offset, "width": 32, "access": "RW", "reset": 0, "write_mask": write_mask,
                "bits": bits}.items())):
            raise ValueError(f"unexpected T55 register: {key}")
        return matches[0]

    io = control("wing_io_enable", 0x1820, 7, {"phy_ab_reset_w9": 0, "sync_b": 1, "phy_reset_l5": 2})
    mdio = control("wing_mdio", 0x1834, 3, {"mdc_aa10": 0, "mdio_ab10": 1})
    adda = control("wing_adda", 0x1838, 0x6041140, {"fsync_enable": 6, "muteoff_u14": 8, "compact_lanes": 12,
                    "adda_hold": 18, "da_reset_g14": 25, "ad_reset_d14": 26})
    ha = control("wing_ha", 0x183c, 31, {"select_k15": 0, "select_r12": 1, "ss3_gate": 2,
                 "latch_m15": 3, "l15_low": 4})
    audio = manifest["audio"]
    nominal = {"audio": fabric_hz, "ref": 25_000_000, "rmii": 50_000_000, "dsp_bclk": audio["bclk_hz"]}
    counters = []
    for index, (label, hz) in enumerate(nominal.items()):
        key = f"wing_{'clk_' if index < 3 else ''}{label}_count"
        matches = [reg for reg in manifest["registers"] if reg["name"] == key]
        offset = 0x1824 + 4*index
        if len(matches) != 1 or not generated(key, offset, "RO") or any(
            matches[0].get(field) != value for field, value in {
                "offset": offset, "width": 32, "access": "RO", "nominal_hz": hz}.items()):
            raise ValueError(f"unexpected T55 register: {key}")
        counters.append((label, offset, hz))

    identity = (0x57494E47, 0x20000, manifest["build_id"], 0xFF)
    if (tuple(reg["value"] for reg in regs[:4]) != identity or
        (manifest["magic"], manifest["abi_version"], manifest["feature_flags"]) != (identity[0], identity[1], identity[3]) or
        regs[4]["bits"]["ready"] != 0 or
        [(reg["reset"], reg["write_mask"]) for reg in regs[5:]] != [(15, 15), (0, 15), (0, 15)]):
        raise ValueError("incompatible T55 identity, ready bit or DSP reset controls")
    if any((bundle / name).stat().st_size >= 65536 for name in DSP_IMAGES):
        raise ValueError("DSP loader plus target byte must fit one 65536-byte SPI message")

    return manifest, regs, io, mdio, adda, ha, counters


def generate(bundle, contract_path=CONTRACT):
    manifest, regs, io, mdio, adda, ha, counters = check_contract(bundle, contract_path)
    lines = [f"#define FABRIC_BUILD_ID 0x{manifest['build_id']:08x}u",
             f"#define FABRIC_READY (1u << {regs[4]['bits']['ready']})"]
    for name, reg in zip(("FABRIC_STATUS", "RESET_RELEASE", "AUDIO_ENABLE", "AUDIO_VALID"), regs[4:]):
        lines.append(f"#define {name} 0x{reg['offset']:08x}u")
    lines.append("static const struct { uint32_t addr, val; } identity[] = {")
    lines.extend(f"    {{0x{reg['offset']:08x}u, 0x{reg['value']:08x}u}}," for reg in regs[:4])
    lines.append("};")
    lines.append(f"#define IO_ENABLE 0x{io['offset']:08x}u")
    lines.append(f"#define IO_ENABLE_MASK 0x{io['write_mask']:x}u")
    lines.extend(f"#define IO_{name.upper()} (1u << {bit})" for name, bit in io["bits"].items())
    lines.append(f"#define MDIO 0x{mdio['offset']:08x}u")
    for prefix, reg in (("ADDA", adda), ("HA", ha)):
        lines.append(f"#define {prefix} 0x{reg['offset']:08x}u")
        lines.extend(f"#define {prefix}_{name.upper()} (1u << {bit})" for name, bit in reg["bits"].items())
    lines.extend(f"#define {name.split('_')[0].upper()}_BIT (1u << {bit})" for name, bit in mdio["bits"].items())
    lines.append("static const struct counter counters[] = {")
    lines.extend(f'    {{"{label}", 0x{offset:08x}u, {hz}u}},' for label, offset, hz in counters)
    lines.extend(("};", "static const struct input inputs[] = {"))
    for name in (FPGA_IMAGE, "manifest.json", *DSP_IMAGES):
        path = bundle / name
        lines.append(f'    {{"{name}", {path.stat().st_size}, "{digest(path)}"}},')
    return "\n".join([*lines, "};", ""])


if __name__ == "__main__":
    try:
        sys.stdout.write(generate(Path(sys.argv[1])))
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"[error] T55 SPIBone CSR contract: {error}")
