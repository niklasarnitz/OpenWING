import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from wing_layout_guard import check_dtb, check_product_dtb, check_uboot_config

DEFCONFIG = Path(__file__).resolve().parent.parent / "configs" / "uboot" / "mx6d_linux_defconfig"
DTS = """/dts-v1/;
/ { soc { bus@2100000 { mmc@2198000 { %s }; };
          bus@2000000 { spba-bus@2000000 { spi@2008000 { flash@0 { partitions {
              partition@0 { label = "bootloader"; read-only; };
              partition@100000 { label = "env"; %s }; }; }; }; }; }; }; };
"""


class LayoutGuardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_shipped_uboot_has_no_storage_commands(self):
        check_uboot_config(DEFCONFIG)

    @unittest.skipUnless(os.environ.get("WING_PRODUCT_DTB"), "needs compiled product DTB")
    def test_compiled_product_local_io(self):
        original = Path(os.environ["WING_PRODUCT_DTB"])
        check_product_dtb(original)
        spi = "/soc/bus@2000000/spba-bus@2000000/spi@200c000"
        for node, prop, value in ((spi, "cs-gpios", ["0"]), (spi + "/headamp@2", "spi-no-cs", []),
                                  (spi + "/headamp@2", "spi-max-frequency", ["2000000"])):
            bad = self.root / "modified.dtb"
            shutil.copyfile(original, bad)
            subprocess.run(["fdtput", "-t", "u", bad, node, prop, *value], check=True)
            with self.assertRaisesRegex(ValueError, "product SS3"):
                check_product_dtb(bad)

    def test_rejects_uboot_that_can_export_or_write_the_emmc(self):
        for option in ("CMD_MMC", "CMD_USB_MASS_STORAGE", "CMD_GPT", "CMD_SF", "CMD_SAVEENV"):
            config = self.root / option
            config.write_text(DEFCONFIG.read_text() + f"CONFIG_{option}=y\n")
            with self.assertRaisesRegex(ValueError, option):
                check_uboot_config(config)

    @unittest.skipUnless(shutil.which("dtc") and shutil.which("fdtget"), "needs dtc and fdtget")
    def test_dtb_needs_emmc_off_and_read_only_nor(self):
        def dtb(mmc, env):
            path = self.root / "test.dtb"
            subprocess.run(["dtc", "-q", "-O", "dtb", "-o", path], input=DTS % (mmc, env), text=True, check=True)
            return path

        check_dtb(dtb('status = "disabled";', "read-only;"))
        for mmc, env, error in (('status = "okay";', "read-only;", "mmc@2198000"),
                                ("", "read-only;", "mmc@2198000"),
                                ('status = "disabled";', "", "partition@100000")):
            with self.assertRaisesRegex(ValueError, error):
                check_dtb(dtb(mmc, env))


if __name__ == "__main__":
    unittest.main()
