#!/usr/bin/env bash
set -euo pipefail

ARCH=arm
CROSS_COMPILE=arm-linux-gnueabihf-
ROOTFS_DIR="${BUILD_DIR}/rootfs"
LINUX_URL="https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-${LINUX_VER}.tar.xz"
BUSYBOX_URL="https://busybox.net/downloads/busybox-${BUSYBOX_VER}.tar.bz2"
HTOP_URL="https://github.com/htop-dev/htop/releases/download/${HTOP_VER}/htop-${HTOP_VER}.tar.xz"
UBOOT_VER="2024.01"
UBOOT_URL="https://ftp.denx.de/pub/u-boot/u-boot-${UBOOT_VER}.tar.bz2"
BUNDLE_DIR="${PAYLOAD_DIR:?run compile.sh}/wing-t55"
OMC_BIN="${BUNDLE_DIR}/omc"
UI_BIN="${BUNDLE_DIR}/openwing-ui"
GPU_ROOT="${PAYLOAD_DIR}/gpu-root"

(
    cd "${BUNDLE_DIR}"
    sha256sum --strict -c SHA256SUMS
)
arm_hard_float() {
    local elf
    elf="$(LC_ALL=C "${CROSS_COMPILE}readelf" -h -l "$1")"
    [[ "${elf}" == *ELF32* && "${elf}" == *'hard-float ABI'* ]] && grep -Eq 'Machine:[[:blank:]]+ARM$' <<<"${elf}"
}
if ! arm_hard_float "${OMC_BIN}" || LC_ALL=C "${CROSS_COMPILE}readelf" -l "${OMC_BIN}" | grep -Eq 'INTERP|DYNAMIC'; then
    echo "[error] expected a static ARM hard-float OMC executable" >&2
    exit 1
fi
if ! arm_hard_float "${UI_BIN}"; then
    echo "[error] expected an ARM hard-float openwing-ui executable" >&2
    exit 1
fi
for runtime in lib/ld-linux-armhf.so.3 usr/lib/arm-linux-gnueabihf/gbm/dri_gbm.so; do
    if [[ ! -e "${GPU_ROOT}/${runtime}" ]]; then
        echo "[error] GPU runtime root lacks ${runtime}; see tools/stage_t55_gpu_runtime.py" >&2
        exit 1
    fi
done

# Keep the build host, user, time and incrementing kernel build number out of the image.
umask 022
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1767225600
export KBUILD_BUILD_TIMESTAMP="$(date -u -d "@${SOURCE_DATE_EPOCH}")"
export KBUILD_BUILD_USER=openwing KBUILD_BUILD_HOST=builder KBUILD_BUILD_VERSION=1

#######################################################################
#
#  ########  ########  ######## ########     ###    ########  ######## 
#  ##     ## ##     ## ##       ##     ##   ## ##   ##     ## ##       
#  ##     ## ##     ## ##       ##     ##  ##   ##  ##     ## ##       
#  ########  ########  ######   ########  ##     ## ########  ######   
#  ##        ##   ##   ##       ##        ######### ##   ##   ##       
#  ##        ##    ##  ##       ##        ##     ## ##    ##  ##       
#  ##        ##     ## ######## ##        ##     ## ##     ## ######## 
#
#######################################################################
mkdir -p "${BUILD_DIR}" "${OUT_DIR}" "${ROOTFS_DIR}"
cd "${BUILD_DIR}"

download() {
    if curl --fail --location --connect-timeout 15 --max-time 300 -o "$1.part" "$2"; then
        mv "$1.part" "$1"
    else
        rm -f "$1.part"
        return 1
    fi
}

for source in "linux-${LINUX_VER}.tar.xz ${LINUX_URL}" "busybox-${BUSYBOX_VER}.tar.bz2 ${BUSYBOX_URL}" \
              "htop-${HTOP_VER}.tar.xz ${HTOP_URL}" "u-boot-${UBOOT_VER}.tar.bz2 ${UBOOT_URL}"; do
    set -- ${source}
    if [[ ! -f "$1" ]]; then download "$1" "$2"; fi
done
sha256sum --strict -c "${ROOT_DIR}/configs/t55-build.SHA256SUMS"
for archive in "linux-${LINUX_VER}.tar.xz" "busybox-${BUSYBOX_VER}.tar.bz2" "htop-${HTOP_VER}.tar.xz" \
               "u-boot-${UBOOT_VER}.tar.bz2"; do
    if [[ ! -d "${archive%.tar.*}" ]]; then tar -xf "${archive}"; fi
done

###########################################################
#
#  ##     ## ########   #######   #######  ######## 
#  ##     ## ##     ## ##     ## ##     ##    ##    
#  ##     ## ##     ## ##     ## ##     ##    ##    
#  ##     ## ########  ##     ## ##     ##    ##    
#  ##     ## ##     ## ##     ## ##     ##    ##    
#  ##     ## ##     ## ##     ## ##     ##    ##    
#   #######  ########   #######   #######     ##    
#
###########################################################
echo "[build] U-Boot bootloader"
cd "${BUILD_DIR}/u-boot-${UBOOT_VER}"
if [[ ! -f .patched ]]; then
    patch -p1 < "${ROOT_DIR}/patches/uboot/behringer-wing-imx6s.patch"
    touch .patched
fi
cp "${ROOT_DIR}/configs/uboot/mx6d_linux_defconfig" configs/
mkdir -p "$(dirname "${UBOOT_IMX}")"

UBOOT_NEED_BUILD=0
if [[ ! -f "${UBOOT_IMX}" ]]; then
    UBOOT_NEED_BUILD=1
else
    # Check if config or patch is newer than the output
    for f in "${ROOT_DIR}/patches/uboot/behringer-wing-imx6s.patch" "${ROOT_DIR}/configs/uboot/mx6d_linux_defconfig"; do
        if [[ "$f" -nt "${UBOOT_IMX}" ]]; then
            UBOOT_NEED_BUILD=1
            break
        fi
    done
fi

if [[ "${UBOOT_NEED_BUILD}" -eq 1 ]]; then
    rm -rf SPL
    make ARCH="${ARCH}" CROSS_COMPILE="${CROSS_COMPILE}" distclean
    make ARCH="${ARCH}" CROSS_COMPILE="${CROSS_COMPILE}" mx6d_linux_defconfig
    make ARCH="${ARCH}" CROSS_COMPILE="${CROSS_COMPILE}" -j"$(nproc)"
    cp u-boot-dtb.imx "${UBOOT_IMX}"
else
    echo "[build] U-Boot bootloader: up to date, skipping"
fi
UBOOT_CONFIG="${BUILD_DIR}/u-boot-${UBOOT_VER}/.config"
cp "${UBOOT_CONFIG}" "${OUT_DIR}/u-boot-linux.config"

##########################################################################
#
#  ########   #######   #######  ######## ########  ######  
#  ##     ## ##     ## ##     ##    ##    ##       ##    ## 
#  ##     ## ##     ## ##     ##    ##    ##       ##       
#  ########  ##     ## ##     ##    ##    ######    ######  
#  ##   ##   ##     ## ##     ##    ##    ##             ## 
#  ##    ##  ##     ## ##     ##    ##    ##       ##    ## 
#  ##     ##  #######   #######     ##    ##        ######  
#
##########################################################################

rm -rf "${ROOTFS_DIR}"
mkdir -p "${ROOTFS_DIR}"

##########################################################################
#
#  ########  ##     ##  ######  ##    ## ########   #######  ##      ## 
#  ##     ## ##     ## ##    ##  ##  ##  ##     ## ##     ##  ##    ##  
#  ##     ## ##     ## ##         ####   ##     ## ##     ##   ##  ##   
#  ########  ##     ##  ######     ##    ########  ##     ##    ####    
#  ##     ## ##     ##       ##    ##    ##     ## ##     ##   ##  ##   
#  ##     ## ##     ## ##    ##    ##    ##     ## ##     ##  ##    ##  
#  ########   #######   ######     ##    ########   #######  ##      ## 
#
#########################################################################-
echo "[build] BusyBox static rootfs"
cd "${BUILD_DIR}/busybox-${BUSYBOX_VER}"
cp "${ROOT_DIR}/configs/config_busybox" .config
make ARCH="${ARCH}" CROSS_COMPILE="${CROSS_COMPILE}" -j"$(nproc)"
make ARCH="${ARCH}" CROSS_COMPILE="${CROSS_COMPILE}" CONFIG_PREFIX="${ROOTFS_DIR}" install

#########################################
#
#  ##     ## ########  #######  ########  
#  ##     ##    ##    ##     ## ##     ## 
#  ##     ##    ##    ##     ## ##     ## 
#  #########    ##    ##     ## ########  
#  ##     ##    ##    ##     ## ##        
#  ##     ##    ##    ##     ## ##        
#  ##     ##    ##     #######  ##        
#
#########################################
echo "[build] htop"
cd "${BUILD_DIR}/htop-${HTOP_VER}"
if [[ ! -f htop ]]; then
    make distclean >/dev/null 2>&1 || true
    PKG_CONFIG_LIBDIR="/usr/lib/arm-linux-gnueabihf/pkgconfig:/usr/share/pkgconfig" \
    ./configure \
        --build="$(gcc -dumpmachine)" \
        --host="${CROSS_COMPILE%-}" \
        --prefix=/usr \
        --enable-static \
        --disable-unicode \
        --disable-hwloc \
        --disable-sensors \
        --disable-affinity \
        --disable-capabilities \
        LIBS="-ltinfo"
    make -j"$(nproc)" LDFLAGS="-static"
    "${CROSS_COMPILE}strip" htop
else
    echo "[build] htop: already built, skipping compilation"
fi
install -D -m 0755 htop "${ROOTFS_DIR}/usr/bin/htop"

########################################################################################################################################################
#
#   #######  ########  ######## ##    ## ##     ## #### ##      ## ######## ########   ######   #######  ##    ## ######## ########   #######  ##       
#  ##     ## ##     ## ##       ###   ## ###   ###  ##   ##    ##  ##       ##     ## ##    ## ##     ## ###   ##    ##    ##     ## ##     ## ##       
#  ##     ## ##     ## ##       ####  ## #### ####  ##    ##  ##   ##       ##     ## ##       ##     ## ####  ##    ##    ##     ## ##     ## ##       
#  ##     ## ########  ######   ## ## ## ## ### ##  ##     ####    ######   ########  ##       ##     ## ## ## ##    ##    ########  ##     ## ##       
#  ##     ## ##        ##       ##  #### ##     ##  ##    ##  ##   ##       ##   ##   ##       ##     ## ##  ####    ##    ##   ##   ##     ## ##       
#  ##     ## ##        ##       ##   ### ##     ##  ##   ##    ##  ##       ##    ##  ##    ## ##     ## ##   ###    ##    ##    ##  ##     ## ##       
#   #######  ##        ######## ##    ## ##     ## #### ##      ## ######## ##     ##  ######   #######  ##    ##    ##    ##     ##  #######  ######## 
#
########################################################################################################################################################
# The staged bundle stays byte-identical; OMC is started by hand only.
echo "[install] T55 bundle, OMC and OpenWING UI"
bundle="${ROOTFS_DIR}/usr/share/wing-t55"
mkdir -p "${bundle}" "${ROOTFS_DIR}/etc" "${ROOTFS_DIR}/usr/bin"
cp -R "${BUNDLE_DIR}/." "${bundle}/"
find "${bundle}" -type f -exec chmod 0444 {} +
chmod 0555 "${bundle}/omc" "${bundle}/openwing-ui"
ln -s ../share/wing-t55/omc "${ROOTFS_DIR}/usr/bin/omc"
ln -s ../share/wing-t55/openwing-ui "${ROOTFS_DIR}/usr/bin/openwing-ui"
touch "${ROOTFS_DIR}/etc/wing-t55"
# EGL/GBM/Etnaviv runtime for the UI; it must not replace anything.
(
    cd "${GPU_ROOT}"
    find . -mindepth 1 ! -type d -print | while IFS= read -r path; do
        if [[ -e "${ROOTFS_DIR}/${path}" || -L "${ROOTFS_DIR}/${path}" ]]; then
            echo "[error] GPU runtime would overwrite ${path}" >&2
            exit 1
        fi
    done
)
cp -a "${GPU_ROOT}/." "${ROOTFS_DIR}/"

#########################################################################
#
#  ######## ######## ########  ##     ## #### ##    ## ########  #######  
#     ##    ##       ##     ## ###   ###  ##  ###   ## ##       ##     ## 
#     ##    ##       ##     ## #### ####  ##  ####  ## ##       ##     ## 
#     ##    ######   ########  ## ### ##  ##  ## ## ## ######   ##     ## 
#     ##    ##       ##   ##   ##     ##  ##  ##  #### ##       ##     ## 
#     ##    ##       ##    ##  ##     ##  ##  ##   ### ##       ##     ## 
#     ##    ######## ##     ## ##     ## #### ##    ## ##        #######  
#
#########################################################################
echo "[build] Copy terminfo database"
mkdir -p "${ROOTFS_DIR}/lib/terminfo"
for term in x/xterm x/xterm-color x/xterm-256color x/xterm-ghostty g/ghostty l/linux a/ansi v/vt100 v/vt102 v/vt220 d/dumb; do
    if [ -f "/lib/terminfo/${term}" ]; then
        mkdir -p "${ROOTFS_DIR}/lib/terminfo/$(dirname ${term})"
        cp "/lib/terminfo/${term}" "${ROOTFS_DIR}/lib/terminfo/${term}"
    elif [ -f "/usr/share/terminfo/${term}" ]; then
        mkdir -p "${ROOTFS_DIR}/lib/terminfo/$(dirname ${term})"
        cp "/usr/share/terminfo/${term}" "${ROOTFS_DIR}/lib/terminfo/${term}"
    fi
done

# If the build host has no Ghostty terminfo entry, fall back to xterm-256color
# so clients using TERM=xterm-ghostty or TERM=ghostty still work.
if [ -f "${ROOTFS_DIR}/lib/terminfo/x/xterm-256color" ]; then
    mkdir -p "${ROOTFS_DIR}/lib/terminfo/x" "${ROOTFS_DIR}/lib/terminfo/g"
    [ -f "${ROOTFS_DIR}/lib/terminfo/x/xterm-ghostty" ] || \
        ln -sf xterm-256color "${ROOTFS_DIR}/lib/terminfo/x/xterm-ghostty"
    [ -f "${ROOTFS_DIR}/lib/terminfo/g/ghostty" ] || \
        ln -sf ../x/xterm-256color "${ROOTFS_DIR}/lib/terminfo/g/ghostty"
fi

###################################################
#
#  ########  #######   #######  ##        ######  
#     ##    ##     ## ##     ## ##       ##    ## 
#     ##    ##     ## ##     ## ##       ##       
#     ##    ##     ## ##     ## ##        ######  
#     ##    ##     ## ##     ## ##             ## 
#     ##    ##     ## ##     ## ##       ##    ## 
#     ##     #######   #######  ########  ######  
#
###################################################
echo "[build] System Tools"

tools="${ROOT_DIR}/software/wing-system-tools"
"${CROSS_COMPILE}gcc" -Os -static -Wall -Wextra -o "${ROOTFS_DIR}/usr/bin/wing-sysconfig" "${tools}/wing-sysconfig.c"
"${CROSS_COMPILE}gcc" -Os -static -Wall -Wextra -o "${ROOTFS_DIR}/usr/bin/wing-panel-init" "${tools}/wing-panel-init.c"
"${CROSS_COMPILE}gcc" -mcpu=cortex-a9 -Os -static -Wall -Wextra -Werror \
    -o "${ROOTFS_DIR}/usr/bin/wing-touch-uinput" "${tools}/wing-touch-uinput.c"
"${CROSS_COMPILE}gcc" -Os -static -Wall -Wextra -I"${PAYLOAD_DIR}" -I"${PAYLOAD_DIR}/spibone" \
    -o "${ROOTFS_DIR}/usr/bin/wing-t55" "${tools}/wing-t55.c"

###################################################################################
#
#   #### ##    ## #### ######## ########     ###    ##     ## ########  ######  
#    ##  ###   ##  ##     ##    ##     ##   ## ##   ###   ### ##       ##    ## 
#    ##  ####  ##  ##     ##    ##     ##  ##   ##  #### #### ##       ##       
#    ##  ## ## ##  ##     ##    ########  ##     ## ## ### ## ######    ######  
#    ##  ##  ####  ##     ##    ##   ##   ######### ##     ## ##             ## 
#    ##  ##   ###  ##     ##    ##    ##  ##     ## ##     ## ##       ##    ## 
#   #### ##    ## ####    ##    ##     ## ##     ## ##     ## ##        ######  
#
###################################################################################
cd "${ROOTFS_DIR}"
cp -a "${ROOT_DIR}/initramfs_root/"* .
mkdir -p dev proc root sys tmp
(cd usr/share/wing-t55 && sha256sum --strict -c SHA256SUMS)
find . -exec touch -h -d "@${SOURCE_DATE_EPOCH}" {} +
find . -print0 | sort -z | cpio --null -o -H newc --reproducible --owner=0:0 > "${BUILD_DIR}/initramfs.rootfs.cpio"
python3 - "${BUILD_DIR}/initramfs.rootfs.cpio" "${BUILD_DIR}/initramfs.cpio" <<'PY'
import os
import stat
import sys
import time

src, dst = sys.argv[1:3]
data = open(src, "rb").read()


def align4(value):
    return (value + 3) & ~3


def find_trailer_offset(blob):
    offset = 0
    while offset + 110 <= len(blob):
        entry_start = offset
        header = blob[offset:offset + 110]
        if header[:6] not in (b"070701", b"070702"):
            raise SystemExit(f"invalid cpio header at offset {offset}")
        offset += 110
        namesize = int(header[94:102], 16)
        filesize = int(header[54:62], 16)
        name = blob[offset:offset + namesize].rstrip(b"\0")
        offset = align4(offset + namesize)
        offset = align4(offset + filesize)
        if name == b"TRAILER!!!":
            return entry_start
    raise SystemExit("cpio TRAILER!!! entry not found")


def newc_entry(name, mode, rdevmajor=0, rdevminor=0, inode=0):
    encoded_name = name.encode() + b"\0"
    fields = [
        b"070701",
        f"{inode:08x}".encode(),
        f"{mode:08x}".encode(),
        b"00000000",
        b"00000000",
        b"00000001",
        f"{int(os.environ.get('SOURCE_DATE_EPOCH') or time.time()):08x}".encode(),
        b"00000000",
        b"00000000",
        b"00000000",
        f"{rdevmajor:08x}".encode(),
        f"{rdevminor:08x}".encode(),
        f"{len(encoded_name):08x}".encode(),
        b"00000000",
    ]
    header = b"".join(fields)
    return header + encoded_name + (b"\0" * ((4 - (len(header) + len(encoded_name)) % 4) % 4))


trailer_offset = find_trailer_offset(data)
out = bytearray(data[:trailer_offset])
out += newc_entry("dev/console", stat.S_IFCHR | 0o600, 5, 1, 0x100001)
out += newc_entry("dev/null", stat.S_IFCHR | 0o666, 1, 3, 0x100002)
out += newc_entry("TRAILER!!!", 0)
out += b"\0" * ((512 - len(out) % 512) % 512)
open(dst, "wb").write(out)
PY
gzip -9 -n -f "${BUILD_DIR}/initramfs.cpio"

#############################################################
#
#  ##     ## ######## ########  ##    ## ######## ##       
#  ##    ##  ##       ##     ## ###   ## ##       ##       
#  ##   ##   ##       ##     ## ####  ## ##       ##       
#  #####     ######   ########  ## ## ## ######   ##       
#  ##   ##   ##       ##   ##   ##  #### ##       ##       
#  ##    ##  ##       ##    ##  ##   ### ##       ##       
#  ##     ## ######## ##     ## ##    ## ######## ######## 
#
#############################################################
echo "[build] Linux kernel + T55 product DTS"
cd "${BUILD_DIR}/linux-${LINUX_VER}"
cp "${ROOT_DIR}/configs/imx6dl-wing-t55.dts" "${ROOT_DIR}/configs/imx6dl-wing-t55.dtsi" arch/arm/boot/dts/nxp/imx/
echo "[build] In-tree SPIBone driver from OpenAudioFPGA"
install -D -m 0644 "${ROOT_DIR}/configs/spibone/Kconfig" drivers/misc/spibone/Kconfig
install -m 0644 "${ROOT_DIR}/configs/spibone/Kbuild" drivers/misc/spibone/
cp "${PAYLOAD_DIR}/spibone/"* drivers/misc/spibone/
if ! grep -Fxq 'source "drivers/misc/spibone/Kconfig"' drivers/misc/Kconfig; then
    printf '\nsource "drivers/misc/spibone/Kconfig"\n' >> drivers/misc/Kconfig
fi
if ! grep -Fxq 'obj-$(CONFIG_SPIBONE) += spibone/' drivers/misc/Makefile; then
    printf '\nobj-$(CONFIG_SPIBONE) += spibone/\n' >> drivers/misc/Makefile
fi

if ! grep -q "imx6dl-wing-t55.dtb" arch/arm/boot/dts/nxp/imx/Makefile; then
    echo 'dtb-$(CONFIG_SOC_IMX6Q) += imx6dl-wing-t55.dtb' >> arch/arm/boot/dts/nxp/imx/Makefile
fi

cp "${ROOT_DIR}/configs/config_linux" .config
# U-Boot replaces chosen.bootargs. Extend its arguments only in this kernel.
# The UI needs evdev, uinput, HID multitouch and Etnaviv. No USB mass-storage
# gadget: nothing in this image may expose or rewrite the eMMC.
scripts/config --disable CMDLINE_FROM_BOOTLOADER --enable CMDLINE_EXTEND \
    --set-str CMDLINE 'spidev.bufsiz=65536' --enable CRYPTO_USER_API_HASH --enable SPIBONE \
    --enable INPUT_EVDEV --enable INPUT_MISC --enable INPUT_UINPUT --enable HID_MULTITOUCH --enable DRM_ETNAVIV \
    --disable USB_CONFIGFS_MASS_STORAGE --disable USB_MASS_STORAGE --disable USB_F_MASS_STORAGE
make ARCH="${ARCH}" CROSS_COMPILE="${CROSS_COMPILE}" olddefconfig
for option in SPIBONE SERIAL_IMX DEVTMPFS INPUT_EVDEV INPUT_UINPUT HID_MULTITOUCH DRM_ETNAVIV; do
    if ! grep -Fxq "CONFIG_${option}=y" .config; then
        echo "[error] CONFIG_${option} was not enabled in the kernel configuration" >&2
        exit 1
    fi
done
make ARCH="${ARCH}" CROSS_COMPILE="${CROSS_COMPILE}" -j"$(nproc)" zImage nxp/imx/imx6dl-wing-t55.dtb
# The image must not reach the eMMC or rewrite the NOR: keep USDHC3 off and
# every NOR partition read-only in the DTB that actually ships.
dtb=arch/arm/boot/dts/nxp/imx/imx6dl-wing-t55.dtb
nor=/soc/bus@2000000/spba-bus@2000000/spi@2008000/flash@0/partitions
if [[ "$(fdtget -t s "${dtb}" /soc/bus@2100000/mmc@2198000 status)" != disabled ]]; then
    echo "[error] USDHC3 (eMMC) must be disabled in the T55 DTB" >&2
    exit 1
fi
for partition in $(fdtget -l "${dtb}" "${nor}"); do
    if ! fdtget -p "${dtb}" "${nor}/${partition}" | grep -Fxq read-only; then
        echo "[error] NOR ${partition} must be read-only in the T55 DTB" >&2
        exit 1
    fi
done
for symbol in spibone_probe uinput_misc_init; do
    if ! grep -qw "${symbol}" System.map; then
        echo "[error] ${symbol} missing from linked ARM kernel" >&2
        exit 1
    fi
done
cp .config "${OUT_DIR}/wing-t55-kernel.config"

############################################################
#
#  ##      ## #### ##    ##  ######   ######## ##      ## 
#  ##  ##  ##  ##  ###   ## ##    ##  ##       ##  ##  ## 
#  ##  ##  ##  ##  ####  ## ##        ##       ##  ##  ## 
#  ##  ##  ##  ##  ## ## ## ##   #### ######   ##  ##  ## 
#  ##  ##  ##  ##  ##  #### ##    ##  ##       ##  ##  ## 
#  ##  ##  ##  ##  ##   ### ##    ##  ##       ##  ##  ## 
#   ###  ###  #### ##    ##  ######   ##        ###  ###  
#
############################################################
cp arch/arm/boot/zImage "${OUT_DIR}/wing-t55-zImage"
cp arch/arm/boot/dts/nxp/imx/imx6dl-wing-t55.dtb "${OUT_DIR}/imx6dl-wing-t55.dtb"
cp "${BUILD_DIR}/initramfs.cpio.gz" "${OUT_DIR}/wing-t55-initramfs.cpio.gz"

echo "[build] wingfw package"
python3 "${ROOT_DIR}/tools/build_linux_wingfw.py" \
    --uboot-imx "${UBOOT_IMX}" \
    --kernel "${OUT_DIR}/wing-t55-zImage" \
    --dtb "${OUT_DIR}/imx6dl-wing-t55.dtb" \
    --initramfs "${OUT_DIR}/wing-t55-initramfs.cpio.gz" \
    --fit-output "${OUT_DIR}/wing-t55.itb" \
    --version linux-t55 \
    --cdate "$(date -u -d "@${SOURCE_DATE_EPOCH}" +%Y-%m-%d_%H:%M:%S)" \
    -o "${OUTPUT_WINGFW}"

echo "[build] release manifest"
python3 "${ROOT_DIR}/tools/wing_release_manifest.py" "${BUNDLE_DIR}" "${OUTPUT_WINGFW%.wingfw}.release.json" \
    --wingfw "${OUTPUT_WINGFW}" \
    --uboot-imx "${UBOOT_IMX}" --uboot-config "${OUT_DIR}/u-boot-linux.config" --uboot-version "${UBOOT_VER}" \
    --kernel "${OUT_DIR}/wing-t55-zImage" --kernel-config "${OUT_DIR}/wing-t55-kernel.config" \
    --linux-version "${LINUX_VER}" --dtb "${OUT_DIR}/imx6dl-wing-t55.dtb" \
    --initramfs "${OUT_DIR}/wing-t55-initramfs.cpio.gz" \
    --openwing-commit "${OPENWING_COMMIT}" --openwing-dirty "${OPENWING_DIRTY}"

echo "[done] ${OUTPUT_WINGFW}"
