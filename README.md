# Open Source Operating System for the Behringer WING Audio Mixing Console

This repository contains software to load and start the Linux-Kernel on the Behringer WING and some userland tools.
The main logic of our custom firmware lives in its own repository at [OpenMixerControl](https://github.com/OpenMixerProject/OpenMixerControl)

## Bugs and Ideas

Please report Bugs or submit Ideas in our central [Ticketsystem](https://github.com/OpenMixerProject/Ticketsystem/issues)

## Progress-O-Meter

Description | State
-----|-------
Linux boots | ✔️ May 2026
Stable Networking | 👀 In Progress
Scribble Strip LCDs | ✔️ June 2026
Surface Input and Output (Buttons, Encoders, Faders, LCDs, LEDs, Touchscreen) | ✔️ June 2026
OpenMixerControl ported to iMX6 | ✔️ June 2026
Trion FPGA Firmware Upload | ✔️ September 2026
Implement FPGA Firmware (TDM Audio Routing) | 👀 In Progress
DSP Firmware Upload | ✔️ November 2026
Implement DSP1 Firmware (Input) | 👀 In Progress
Implement DSP2 Firmware (Bus) | 👀 In Progress
Implement DSP3 Firmware (FX1) | 👀 In Progress
Implement DSP4 Firmware (FX2) | 👀 In Progress
ADDA-Chips |
StageConnect |
AES/EBU | 
AES50 |

# OS and Devices

- Linux boots 🐧
- USB works
- Screen, Touch and Network is working
- Buttons, Encoders and Faders are basically working, needs more mapping
- LCDs are understood 

<img width="300" height="400" alt="IMG_20260601_073527" src="https://github.com/user-attachments/assets/17ea719a-ec58-4a85-a6ef-fc72c6bbbfd8" />
<img width="300" height="400" alt="IMG_20260605_050305" src="https://github.com/user-attachments/assets/dab998ef-cbfc-46bb-8f70-65311aed5435" />

# Software

- OpenMixerControl starts and can be "used", but without the WING audio hardware

<img width="300" height="400" alt="IMG_20260607_182549" src="https://github.com/user-attachments/assets/a6c39231-d984-4066-8214-f5afbd509c15" />
<img width="400" height="300" alt="IMG_20260607_174217" src="https://github.com/user-attachments/assets/50e9e0c2-e282-453f-a69b-497ceb20157a" />
<img width="300" height="400" alt="IMG_20260607_182642" src="https://github.com/user-attachments/assets/13924386-fbdd-4a5d-8371-0ff2e37143da" />

# Sponsors

[Analog Devices](https://www.analog.com) sponsored us a licence for CrossCore Embedded Studio - many thanks!

<img width="200" alt="grafik" src="https://github.com/user-attachments/assets/5e1ba20c-b4e0-454a-b10e-205d58897fa8" />

# Hardware

## CPU

<img width="93" height="96" alt="Screenshot_2026-06-06-01-28-27-64_92460851df6f172a4592fca41cc2d2e6" src="https://github.com/user-attachments/assets/1299e5a3-b6a4-4dac-8973-80b8576476b5" />

i.MX 6 series 32-bit MPU, single ARM Cortex-A9 core, 1GHz, MAPBGA 624 (With VPU, GPU, MLB, EPDC)

- Product Page: https://www.nxp.com/part/MCIMX6S8DVM10AC
- Datasheet: https://www.nxp.com/docs/en/data-sheet/IMX6SDLCEC.pdf

# WING Compact T55 bring-up

One flow, one product image. Every step only reads or loads volatile state
until the step after it is explicitly started by hand. The bench has no
speakers; no step unmutes anything or enables FS/VALID.

## Rollback

The only rollback is reinstalling a **rewrapped stock `.wingfw` without
changing the eMMC partition layout**. Unpack the stock file with
`tools/wingfw_unpack.py STOCK.wingfw -o DIR` and rewrap it with
`tools/wingfw_repack.py DIR -o OUT.wingfw`; the repack refuses (and deletes
its output) unless header and both payloads equal the original. Nothing in
this repository may change the eMMC partitions or write the NOR:

- U-Boot (`configs/uboot/mx6d_linux_defconfig`) has no MMC, GPT, USB
  mass-storage, SF, filesystem or `saveenv` command. It only runs `bootm` on
  the FIT in RAM.
- The product DT disables USDHC3 (eMMC) and marks every NOR partition
  `read-only`; the kernel has no USB mass-storage gadget.
- `tools/build_linux_wingfw.py` runs `tools/wing_layout_guard.py` on the
  U-Boot `.config` and the DTB and refuses to wrap anything else.

## 1. Build

Initialize the packer with `git submodule update --init lib/private`, then:

```sh
WING_T55_FPGA_DIR=…  WING_T55_DSP_DIR=…  WING_T55_OMC_DIR=…  WING_T55_UI_DIR=… \
WING_T55_GPU_ROOT=…  OPENAUDIOFPGA_DIR=…  ./compile.sh
```

- `WING_T55_FPGA_DIR`: the bound OpenAudioFPGA WING image (schema 2,
  ABI 0x20000, capabilities 0xff): `wing-fpga.hex.bin`, `manifest.json`, the
  three generated CSR files and `dsp_board_profile.json`.
- `OPENAUDIOFPGA_DIR`: the clean OpenAudioFPGA checkout at the manifest's
  `source_commit`. The SPIBone kernel driver is copied from that commit.
- `WING_T55_DSP_DIR`: the OpenAudioDSP `wing-wdsp-v1-stock-tdm16-21489` build
  (four raw ADSP-21489 loaders, `SHA256SUMS`, `provenance.txt` with
  `source_commit`, board profile `1849b434…`: A9 as DSP3's reset and a
  25 MHz CLKIN). The firmware must program the SHARC PLL to ×16 for that
  25 MHz CLKIN, as the stock DSP code does (400 MHz CCLK); WDSP IDENTIFY
  reports CCLK, which must be at least 393.216 MHz for the 24.576 MHz
  slave-TX BCLK. OpenAudioDSP `combined` does this since 2ed0e4e; the
  pinned loaders are that commit's CCES 2.12.1 build.
- `WING_T55_OMC_DIR`: static ARM hard-float `omc` (OpenMixerControl `combined`
  branch) with `SHA256SUMS` and provenance binding `TARGET_WING`, SPIBone,
  the UAPI, the board profile, `omc_sha256` and `source_commit`.
- `WING_T55_UI_DIR`: [OpenWING UI](https://github.com/OpenMixerProject/OpenWING-ui)
  built with `cargo build --locked --release --no-default-features --features wing
  --target armv7-unknown-linux-gnueabihf`, with `SHA256SUMS` and provenance
  (`target=`, `openwing_ui_sha256=`, `source_commit=`).
- `WING_T55_GPU_ROOT`: `python3 tools/stage_t55_gpu_runtime.py OPENWING_UI
  MESA_DESTDIR GPU_ROOT` with an armhf Mesa 25.0.7 (Etnaviv, EGL/GLES2, GBM).

On a case-insensitive host, set `WING_BUILD_VOLUME` to a Docker volume.

## 2. Stage

`compile.sh` runs `tools/stage_wing_t55.py`, which checks every input against
its hashes and provenance, and `tools/wing_spibone_header.py`, which compares
the FPGA manifest with the checked-in board contract
(`configs/t55-route-contract.json`): every route endpoint as an exact
(ID, label, lane/slot/DAI or AES50 channel) tuple including DSP3's 32 slots
(sources 205–236, destinations 204–235), the register layout, identity,
clock counters, MDIO and local ADDA/headamp CSRs. LOCAL IN 1–24 are sources
469–492; LOCAL OUT 1–8 and AUX OUT 7/8 (both phones sockets) are destinations
468–477. The contract pins each local channel, pad and slot. Sources are 1-based (0 = OFF),
destinations 0-based; AES50 B sources are 373–420, destinations 372–419.
`tools/stage_wing_dsp.py DSP_BUILD NEW_DIR` stages the loaders alone; the
four loader hashes are pinned in the script.

## 3. Wrap

Output in `build/output-t55/`: `wing-compact-t55.wingfw` and
`wing-compact-t55.release.json`. The release manifest pins the SHA-256 of
U-Boot (binary and `.config`), kernel (zImage and `.config`), DTB, initramfs,
FPGA bitstream, CSR files and board profile, the four DSP loaders, OMC and
UI, with the source commits of OpenWING, OpenAudioFPGA (image and driver),
OpenAudioDSP, OMC and UI.

## 4. RAM boot or install

The embedded U-Boot boots the FIT from RAM and never writes storage. Use
only a boot path you have verified; the rollback is the rewrapped stock
`.wingfw` above. Consoles: `ttymxc1` (115200) and USB-B CDC ACM
(`ttyGS0`). PID 1 starts both gettys before any panel MMIO, then panel init,
the PNLC touch bridge and the UI. To apply a MAC from a supplied config dump,
use `wing.apply_mac=1` or `/etc/wing-apply-mac`. The product disables ECSPI1
and compiles out raw NOR access: flash /HOLD shares the headamp select.

## 5. Passive diagnostics

See [the diagnostic image and USB recorder](tools/wing-t55-diag/README.md):
Linux enumeration without SPI children or FPGA probe.

## 6. Fabric identity

The OpenAudioFPGA `platforms/wing_trion/fabric_id` bench image checks the
five identity words and measures E3 (49.152 MHz, the audio clock) and R2
(25 MHz, the PLL reference) from the fabric clock counters. It uses only two
selects, never the product's headamp select. Do not continue without its pass result.

## 7. DSP identity (product image, as root)

```sh
wing-t55 pads                               # read-only IOMUXC check against the DT
wing-t55 load --bench-muted --clocks-verified
wing-t55 clocks                             # E3, R2, RMII, BCLK: Hz and ppm, ±500 ppm
wing-t55 boot-dsp {1|2|3|4} --bench-muted   # one core per call
wing-t55 io-enable {0-7}                    # bit 0 W9, bit 1 Port B sync, bit 2 L5
wing-t55 mdio-init                          # after io-enable 5 or 7
```

`load` checks the pads, uploads the bitstream over SS0 with no chip select
(CRESET_N low 2 ms, 5 ms after release, then 16 bytes of 0xFF after the
image, as stock), prints how long CDONE takes after CRESET_N, enables
SPIBone only for the expected build ID and verifies identity. It makes one
attempt; stock retries every 100 ms, but a silent retry would hide a failed
load and pulse CRESET again. `clocks` reads the counters twice about 1 s
apart with `CLOCK_MONOTONIC_RAW` and only reads.

As in the stock image, all four DSP resets (U12, B14, A9, A2) are released
from configuration on and between operations (`wing_dsp_reset_release` =
0xf). `boot-dsp` pulses one reset low for 2 ms, waits 2 ms, sends the
target-prefixed loader as one SS0 message and requires an armed, CRC- and
nonce-checked WDSP v1 IDENTIFY reply. Any failure after the pulse starts
holds that DSP in reset; reload the fabric before retrying.

W9, L5 and the Port B sync pads are driven low until `io-enable`, which runs
after identity and releases in stock order: L5, 20 ms, W9, 20 ms, then the
sync pads. W9 is never released without L5. `mdio-init` then does what the
stock host does: if GPIO6_IO03 (CSI0_DAT17, meaning unknown) reads 0, it
bit-bangs a clause-22 write of BMCR = 0x2100 (100 Mb/s full duplex,
autonegotiation off) to PHY address 0 twice over MDC/MDIO (AA10/AB10); if it
reads 1 it writes nothing, as stock. As in stock, ECSPI2 CS1 is J2 (GPIO2_26,
register select) and CS0 is V6 (GPIO2_27, DSP passthrough).

Local analog bring-up is manual. `/usr/bin/wing-t55 adda-init` holds mute,
starts Compact FS, checks the fabric clocks, programs the converters, and
latches a complete nominal 0 dB / phantom-off image for all 24 inputs.
**Initialization leaves the board muted.** Only after checking routing and
safe output levels, use `wing-t55 adda-mute off`; `adda-mute on` mutes again.
`wing-t55 ha-write <54 hex digits>` replaces the entire 27-byte image in
wire order. It preserves mute, restoring a previously unmuted board only on
success. Stock SS3 (G1) is Linux CS2, `/dev/spidev1.2`, mode 0, ≤1.875 MHz.
A short/failed shift never triggers a latch; reload before retry. On entry
with latch low, init shifts a known full image before the first codec select
(which also raises the latch). These checks do not measure analog behavior.

`wing-t55` and OMC coordinate through `/run/wing-t55.lock` and the root-only
receipt `/run/omc-wing-fpga.json`, which binds manifest, bitstream, build ID
and SS1 endpoint. `dsp_runtime_mask` gains bit `n − 1` only after DSP `n`
qualified. A failed mutating step leaves no receipt; reload the fabric.

OMC `combined` accepts this FPGA ABI since 42b5409: runtime masks up to
`0x0f` (DSP3 included), the required capability bits rather than one exact
mask (the image reports `0xff`), `wing_dsp_reset_release` reading `0x0f`
before any WDSP command, and only board profile `1849b434…`. OMC `wing`
predates it and rejects this image.

## 8. Product

OMC is never started automatically. After step 7:
`omc --wing-t55-loaded /run/omc-wing-fpga.json --wing-t55-run`. Without the
FPGA, `omc --wing-t55-ui-offline` serves the UI's OSC on loopback. Logs:
`/tmp/openwing-ui.log`, `/tmp/wing-touch-uinput.log`,
`/run/openwing-ui/{render,touch}`.

The SPIBone driver is based on Mala's [OpenAudioFPGA history](https://github.com/malarisch/OpenAudioFPGA/commit/c56ef3ecdd7b2c2c0b7844788cd40c45964d87c4)
and [SPIBone/Wishbone implementation](https://github.com/malarisch/OpenAudioFPGA/commit/7d2869acdcff4a0a1952b74bf9b5fe45e37ff7dd).
Driver source and notices are copied byte-for-byte; the UAPI keeps
`GPL-2.0-or-later WITH Linux-syscall-note`.

## Tests (no hardware)

```sh
(cd tools && python3 -m unittest)       # OPENAUDIOFPGA_DIR=… also runs the driver staging test
python3 -B tools/wing-t55-diag/test_diag.py
```

`tools/test_wing_t55.py` runs `wing-t55` linked with `tools/test_wing_t55.c`
(`-Wl,--wrap=open,--wrap=ioctl,--wrap=fopen,--wrap=getrandom,--wrap=mmap,--wrap=munmap`)
in a disposable root container with a staged bundle in `/usr/share/wing-t55`
and a tmpfs `/run`; see the header of `tools/test_wing_t55.c`.
`cc -Wall -Wextra -Werror tools/test_wing_touch_uinput.c -o /tmp/test-touch && /tmp/test-touch`
tests the PNLC touch bridge (it includes `wing-touch-uinput.c`).

# Social, Web, Community

- [OpenMixerProject on Github](https://github.com/OpenMixerProject)
- [OpenX32 Website](https://openx32.com/)
- [Discourse Community](https://discourse.openmixerproject.de/)
- [Sponsor us](https://buymeacoffee.com/chrisnoeding)
