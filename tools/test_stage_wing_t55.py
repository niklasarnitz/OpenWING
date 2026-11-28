import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import stage_wing_dsp
import stage_wing_t55
from stage_wing_dsp import DSP_BOARD_PROFILE_SHA256
from wing_spibone_header import CONTRACT, generate

FIXTURE = Path(__file__).with_name("testdata") / "t55-fpga"
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def sha(data):
    return hashlib.sha256(data).hexdigest()


class T55StagingTest(unittest.TestCase):
    """Staging of the product bundle with fixture DSP pins and a stubbed driver checkout."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fpga, self.dsp, self.omc, self.ui, self.output = (
            self.root / name for name in ("fpga", "dsp", "omc", "ui", "staged")
        )
        shutil.copytree(FIXTURE, self.fpga)
        for directory in (self.dsp, self.omc, self.ui):
            directory.mkdir()
        self.image = bytes(range(250)) + b"not a header\x00\xff"
        (self.fpga / "wing-fpga.hex.bin").write_bytes(self.image)
        self.manifest = json.loads((FIXTURE / "manifest.json").read_text())
        self.manifest["bitstream"]["sha256"] = sha(self.image)
        self.dsp_images = {f"dsp{i}.ldr": b"\x00\xff" + bytes([i]) for i in range(1, 5)}
        self.make_payload(self.dsp, self.dsp_images, "".join(
            f"{key}={value}\n" for key, value in {**stage_wing_dsp.PROVENANCE, "source_commit": COMMIT}.items()))
        shutil.copyfile(FIXTURE / "dsp_board_profile.json", self.dsp / "dsp_board_profile.json")
        omc = b"synthetic fixture, not an ARM executable"
        self.make_payload(self.omc, {"omc": omc}, "".join(f"{key}={value}\n" for key, value in {
            "target": "TARGET_WING", "transport": "spibone", "spibone_uapi_sha256": stage_wing_t55.SPIBONE_UAPI_SHA256,
            "dsp_board_profile_sha256": DSP_BOARD_PROFILE_SHA256, "omc_sha256": sha(omc),
            "source_commit": COMMIT}.items()))
        ui = b"synthetic UI fixture"
        self.make_payload(self.ui, {"openwing-ui": ui}, f"target={stage_wing_t55.UI_TARGET}\n"
                          f"openwing_ui_sha256={sha(ui)}\nsource_commit={COMMIT}\n")
        pins = mock.patch.dict(stage_wing_dsp.LOADERS, {name: sha(data) for name, data in self.dsp_images.items()})
        pins.start()
        self.addCleanup(pins.stop)
        driver = mock.patch.object(stage_wing_t55, "stage_driver", self.fake_driver)
        driver.start()
        self.addCleanup(driver.stop)

    def fake_driver(self, manifest, source, output):
        (output / "spibone.provenance.txt").write_text(f"source_commit={COMMIT}\n")

    def make_payload(self, directory, files, provenance):
        for name, data in files.items():
            (directory / name).write_bytes(data)
        (directory / "SHA256SUMS").write_text("".join(f"{sha(data)}  {name}\n" for name, data in files.items()))
        (directory / "provenance.txt").write_text(provenance)

    def stage(self):
        (self.fpga / "manifest.json").write_text(json.dumps(self.manifest))
        stage_wing_t55.stage(self.fpga, self.dsp, self.omc, self.ui, self.output, self.root / "unused")

    def assert_rejected(self, message):
        with self.assertRaisesRegex(ValueError, message):
            self.stage()
        self.assertFalse(self.output.exists())

    def test_stages_fpga_dsp_omc_and_ui_byte_for_byte(self):
        self.stage()
        self.assertEqual((self.output / "wing-fpga.hex.bin").read_bytes(), self.image)
        for name, data in self.dsp_images.items():
            self.assertEqual((self.output / name).read_bytes(), data)
        for name in ("omc", "openwing-ui", "csr.csv", "software/include/generated/csr.h"):
            self.assertTrue((self.output / name).is_file(), name)
        listed = {line.split("  ", 1)[1] for line in (self.output / "SHA256SUMS").read_text().splitlines()}
        self.assertIn("openwing-ui", listed)
        self.assertIn("dsp.provenance.txt", listed)

    def test_rejects_manifest_for_different_bytes_with_same_basename(self):
        (self.fpga / "wing-fpga.hex.bin").write_bytes(self.image[::-1])
        self.assert_rejected("manifest SHA-256 does not match")

    def test_rejects_a_hash_matched_non_raw_format(self):
        self.manifest["bitstream"]["format"] = "bit"
        self.assert_rejected("in raw Efinity passive SPI 1x format")

    def test_staging_rejects_wrong_phones_lane(self):
        self.manifest["channels"]["destinations"][-1]["lane"] = "U11"
        self.assert_rejected("board contract says")

    def test_staging_rejects_a_reassigned_latch(self):
        self.manifest["registers"][-1]["bits"]["latch_m15"] = 4
        self.assert_rejected("wing_ha")

    def test_rejects_the_retired_schema_1_manifest(self):
        self.manifest.update(schema_version=1, target="wing-compact-t55f484", abi_version=0x10000)
        self.assert_rejected("schema 2 / ABI 2")

    def test_rejects_missing_dsp3(self):
        (self.dsp / "dsp3.ldr").unlink()
        with self.assertRaises(OSError):
            self.stage()
        self.assertFalse(self.output.exists())

    def test_rejects_a_bundle_from_the_21371_loader(self):
        provenance = self.dsp / "provenance.txt"
        provenance.write_text(provenance.read_text().replace("21489", "21371"))
        self.assert_rejected("exactly one target=ADSP-21489")

    def test_rejects_dsp_loaders_without_a_source_commit(self):
        provenance = self.dsp / "provenance.txt"
        provenance.write_text(provenance.read_text().replace(f"source_commit={COMMIT}\n", ""))
        self.assert_rejected("exactly one source_commit")

    def test_rejects_swapped_dsps_and_tampered_omc(self):
        (self.dsp / "dsp2.ldr").write_bytes(self.dsp_images["dsp4.ldr"])
        self.assert_rejected("dsp2.ldr")
        (self.dsp / "dsp2.ldr").write_bytes(self.dsp_images["dsp2.ldr"])
        (self.omc / "omc").write_bytes(b"wrong OMC")
        self.assert_rejected("SHA-256 mismatch:")

    def test_rejects_a_ui_built_for_another_target(self):
        provenance = self.ui / "provenance.txt"
        provenance.write_text(provenance.read_text().replace("armv7", "aarch64"))
        self.assert_rejected("exactly one target=armv7")

    def test_release_manifest_pins_every_component(self):
        self.stage()
        out = self.root / "out"
        out.mkdir()
        names = ("wing.wingfw", "u-boot.imx", "u-boot.config", "zImage", "kernel.config", "wing.dtb", "initramfs")
        for name in names:
            (out / name).write_bytes(name.encode())
        result = subprocess.run([
            sys.executable, str(Path(__file__).with_name("wing_release_manifest.py")), self.output, out / "release.json",
            *(arg for flag, name in zip(("--wingfw", "--uboot-imx", "--uboot-config", "--kernel", "--kernel-config",
                                         "--dtb", "--initramfs"), names) for arg in (flag, out / name)),
            "--uboot-version", "2024.01", "--linux-version", "6.6.30",
            "--openwing-commit", COMMIT, "--openwing-dirty", "false",
        ], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        release = json.loads((out / "release.json").read_text())
        self.assertEqual(release["dsp"]["files"]["dsp3.ldr"], sha(self.dsp_images["dsp3.ldr"]))
        self.assertEqual(release["fpga"]["files"]["wing-fpga.hex.bin"], sha(self.image))
        self.assertEqual(release["fpga"]["source_commit"], self.manifest["source_commit"])
        for part in ("dsp", "omc", "ui", "spibone_driver"):
            self.assertEqual(release[part]["source_commit"], COMMIT, part)
        self.assertEqual(release["kernel"]["dtb_sha256"], sha(b"wing.dtb"))


@unittest.skipUnless(os.environ.get("OPENAUDIOFPGA_DIR"), "set OPENAUDIOFPGA_DIR to a WING OpenAudioFPGA checkout")
class T55DriverTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "bundle"
        self.output.mkdir()
        self.source = Path(os.environ["OPENAUDIOFPGA_DIR"])
        self.head = subprocess.check_output(["git", "-C", self.source, "rev-parse", "HEAD"], text=True).strip()

    def test_copies_the_driver_of_the_fpga_build_commit(self):
        stage_wing_t55.stage_driver({"source_commit": self.head, "source_dirty": False}, self.source, self.output)
        provenance = (self.output / "spibone.provenance.txt").read_text()
        self.assertIn(f"source_commit={self.head}", provenance)

    def test_rejects_an_fpga_image_from_another_or_dirty_commit(self):
        for manifest in ({"source_commit": "0" * 40, "source_dirty": False},
                         {"source_commit": self.head, "source_dirty": True}):
            with self.assertRaisesRegex(ValueError, "clean OpenAudioFPGA"):
                stage_wing_t55.stage_driver(manifest, self.source, self.output)


class T55RouteContractTest(unittest.TestCase):
    """wing_spibone_header compares exact route tuples, register layout and identity."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bundle = Path(temp.name)
        shutil.copytree(FIXTURE, self.bundle, dirs_exist_ok=True)
        (self.bundle / "wing-fpga.hex.bin").write_bytes(b"fixture")
        for i in range(1, 5):
            (self.bundle / f"dsp{i}.ldr").write_bytes(bytes([i]))
        self.manifest = json.loads((FIXTURE / "manifest.json").read_text())
        self.contract = json.loads(CONTRACT.read_text())

    def generate(self):
        (self.bundle / "manifest.json").write_text(json.dumps(self.manifest))
        return generate(self.bundle)

    def entry(self, direction, entry_id):
        (entry,) = (entry for entry in self.manifest["channels"][direction] if entry["id"] == entry_id)
        return entry

    def test_accepts_the_generated_image(self):
        header = self.generate()
        self.assertIn("{0x0000180cu, 0x000000ffu}", header)
        self.assertIn("#define ADDA 0x00001838u", header)
        self.assertIn("#define HA 0x0000183cu", header)
        self.assertIn('{"audio", 0x00001824u, 49152000u}', header)
        self.assertIn('{"ref", 0x00001828u, 25000000u}', header)
        self.assertIn('{"rmii", 0x0000182cu, 50000000u}', header)
        self.assertIn("#define IO_ENABLE 0x00001820u", header)
        self.assertIn("#define IO_PHY_RESET_L5 (1u << 2)", header)
        self.assertIn("#define MDIO 0x00001834u", header)
        self.assertIn("#define MDC_BIT (1u << 0)", header)

    def test_contract_pins_first_and_last_pairs(self):
        sources, destinations = self.contract["sources"], self.contract["destinations"]
        self.assertEqual((sources[0], destinations[0]), ([1, "DSP1", 0, 0, 0, 1], [0, "DSP1", 0, 0, 0, 7]))
        b_sources = [row for row in sources if row[1] == "AES50B"]
        b_destinations = [row for row in destinations if row[1] == "AES50B"]
        self.assertEqual([row[0] for row in b_sources], list(range(373, 421)))
        self.assertEqual([row[0] for row in b_destinations], list(range(372, 420)))
        self.assertEqual([row[2] for row in b_sources], list(range(1, 49)))
        self.assertEqual((b_sources[0], b_sources[-1]), ([373, "AES50B", 1], [420, "AES50B", 48]))
        self.assertEqual((b_destinations[0], b_destinations[-1]), ([372, "AES50B", 1], [419, "AES50B", 48]))
        self.assertEqual(self.contract["unavailable_dsp"], [])
        for rows, first in ((sources, 205), (destinations, 204)):
            dsp3 = [row for row in rows if row[1] == "DSP3"]
            self.assertEqual([row[0] for row in dsp3], list(range(first, first + 32)))

    def test_rejects_swapped_aes50_b1_b2_sources(self):
        first, second = self.entry("sources", 373), self.entry("sources", 374)
        first["id"], second["id"] = 374, 373
        with self.assertRaisesRegex(ValueError, r"sources\[\d+\] is \[374, 'AES50B', 1\]"):
            self.generate()

    def test_rejects_a_shifted_first_source(self):
        self.entry("sources", 1)["id"] = 0  # 0 is OFF; sources are 1-based.
        with self.assertRaisesRegex(ValueError, "board contract says"):
            self.generate()

    def test_rejects_a_shifted_last_destination(self):
        self.entry("destinations", 419)["channel"] = 47
        with self.assertRaisesRegex(ValueError, "board contract says"):
            self.generate()

    def test_rejects_a_dropped_last_destination(self):
        self.manifest["channels"]["destinations"].pop()
        with self.assertRaisesRegex(ValueError, "AES50 port B|board contract has"):
            self.generate()

    def test_rejects_a_manifest_that_still_withholds_dsp3(self):
        self.manifest["unavailable_dsp"] = [{"dsp": 3, "reason": "no qualified reset control"}]
        with self.assertRaisesRegex(ValueError, "unavailable for live routing"):
            self.generate()
        self.manifest["unavailable_dsp"] = []
        for direction in ("sources", "destinations"):
            self.manifest["channels"][direction] = [
                entry for entry in self.manifest["channels"][direction] if entry.get("dsp") != 3]
        with self.assertRaisesRegex(ValueError, "exceed or omit the pinned SHARC profile slots"):
            self.generate()

    def test_rejects_an_aes50_manifest_for_physical_port_a(self):
        self.entry("sources", 373)["aes50"] = "A"
        with self.assertRaisesRegex(ValueError, "physical AES50 port B"):
            self.generate()

    def test_rejects_the_pre_counter_capabilities(self):
        for flags in (0x0F, 0x3F, 0x7F):
            self.manifest["feature_flags"] = flags
            with self.assertRaisesRegex(ValueError, "incompatible T55 identity"):
                self.generate()

    def test_rejects_dsp_resets_held_at_power_up(self):
        (reg,) = (reg for reg in self.manifest["registers"] if reg["name"] == "wing_dsp_reset_release")
        reg["reset"] = 0
        with self.assertRaisesRegex(ValueError, "DSP reset controls"):
            self.generate()

    def test_rejects_an_mdio_register_that_resets_high(self):
        (reg,) = (reg for reg in self.manifest["registers"] if reg["name"] == "wing_mdio")
        reg["reset"] = 1
        with self.assertRaisesRegex(ValueError, "wing_mdio"):
            self.generate()

    def test_rejects_the_m3_rmii_clock_architecture(self):
        del self.manifest["reference_clock_hz"]
        with self.assertRaisesRegex(ValueError, "25 MHz R2"):
            self.generate()

    def test_rejects_an_io_enable_that_resets_driven(self):
        (reg,) = (reg for reg in self.manifest["registers"] if reg["name"] == "wing_io_enable")
        reg["reset"] = 3
        with self.assertRaisesRegex(ValueError, "wing_io_enable"):
            self.generate()

    def test_rejects_a_counter_with_a_different_nominal_clock(self):
        (reg,) = (reg for reg in self.manifest["registers"] if reg["name"] == "wing_clk_rmii_count")
        reg["nominal_hz"] = 25_000_000
        with self.assertRaisesRegex(ValueError, "wing_clk_rmii_count"):
            self.generate()

    def test_rejects_a_stale_fabric_clock_in_the_manifest(self):
        self.manifest["fabric_clock_hz"] = 98_304_000
        with self.assertRaisesRegex(ValueError, "generated fabric clock"):
            self.generate()


if __name__ == "__main__":
    unittest.main()
