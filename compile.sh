#!/usr/bin/env bash
# Build the WING Compact T55 product image: one .wingfw with the T55 loader
# (wing-t55), OMC and the touch UI, plus a release manifest that pins every
# input. Nothing loads the FPGA, boots a DSP or starts OMC at boot.
set -euo pipefail
umask 022

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_PATH=build/linux-t55
OUT_PATH=build/output-t55
WINGFW_NAME=wing-compact-t55.wingfw
BUILD_DIR="${ROOT_DIR}/${BUILD_PATH}"
OUT_DIR="${ROOT_DIR}/${OUT_PATH}"
DOCKER_IMAGE=wing-t55-builder:trixie
BUILDER_BASE=debian@sha256:9c6e381421d0f48d1b8133e573f33c185ee16cbf505eda9c4a8a4791b25ea8a6
DOCKER_CONFIG_DIR="${BUILD_DIR}/docker-config"

if [[ -n "${DOCKER_HOST:-}" ]]; then
    DOCKER_HOST_URI="${DOCKER_HOST}"
elif [[ -S "${HOME}/.docker/run/docker.sock" ]]; then
    DOCKER_HOST_URI="unix://${HOME}/.docker/run/docker.sock"
else
    DOCKER_HOST_URI="unix:///var/run/docker.sock"
fi

LINUX_VER="6.6.30"
BUSYBOX_VER="1.38.0"
HTOP_VER="3.3.0"

: "${WING_T55_FPGA_DIR:?set WING_T55_FPGA_DIR to the bound OpenAudioFPGA WING image directory}"
: "${WING_T55_DSP_DIR:?set WING_T55_DSP_DIR to the reviewed ADSP-21489 loader build}"
: "${WING_T55_OMC_DIR:?set WING_T55_OMC_DIR to the static ARM OMC artifact directory}"
: "${WING_T55_UI_DIR:?set WING_T55_UI_DIR to the ARM openwing-ui artifact directory}"
: "${WING_T55_GPU_ROOT:?set WING_T55_GPU_ROOT to the output of tools/stage_t55_gpu_runtime.py}"
: "${OPENAUDIOFPGA_DIR:?set OPENAUDIOFPGA_DIR to the OpenAudioFPGA checkout of the FPGA image}"

if [[ ! -f "${ROOT_DIR}/lib/private/tools/build_linux_wingfw.py" ]]; then
    echo "[error] missing firmware packer; run git submodule update --init lib/private" >&2
    exit 1
fi

mkdir -p "${BUILD_DIR}" "${OUT_DIR}" "${DOCKER_CONFIG_DIR}"
PAYLOAD_DIR="$(mktemp -d "${BUILD_DIR}/payload.XXXXXX")"
trap 'rm -rf -- "${PAYLOAD_DIR}"' EXIT

python3 "${ROOT_DIR}/tools/stage_wing_t55.py" \
    "${WING_T55_FPGA_DIR}" "${WING_T55_DSP_DIR}" "${WING_T55_OMC_DIR}" "${WING_T55_UI_DIR}" \
    "${PAYLOAD_DIR}/wing-t55" --spibone "${OPENAUDIOFPGA_DIR}"
python3 "${ROOT_DIR}/tools/wing_spibone_header.py" "${PAYLOAD_DIR}/wing-t55" > "${PAYLOAD_DIR}/wing-t55-bundle.h"
cp -a "${WING_T55_GPU_ROOT}" "${PAYLOAD_DIR}/gpu-root"

# Record which OpenWING tree produced the image; the container has no .git.
OPENWING_COMMIT="$(git -C "${ROOT_DIR}" rev-parse HEAD)"
OPENWING_DIRTY=false
if ! git -C "${ROOT_DIR}" diff --quiet HEAD --; then OPENWING_DIRTY=true; fi

DOCKER_CONFIG="${DOCKER_CONFIG_DIR}" DOCKER_HOST="${DOCKER_HOST_URI}" DOCKER_BUILDKIT=0 \
docker build --build-arg BUILDER_BASE="${BUILDER_BASE}" -t "${DOCKER_IMAGE}" - <<'DOCKERFILE'
ARG BUILDER_BASE
FROM ${BUILDER_BASE}
ENV DEBIAN_FRONTEND=noninteractive
RUN dpkg --add-architecture armhf \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
    bc \
    bison \
    bzip2 \
    ca-certificates \
    cpio \
    curl \
    device-tree-compiler \
    flex \
    gcc \
    gcc-arm-linux-gnueabihf \
    g++-arm-linux-gnueabihf \
    libc6-dev \
    libc6-dev-armhf-cross \
    libncurses-dev:armhf \
    libncurses-dev \
    ncurses-dev:armhf \
    ncurses-dev \
    libssl-dev \
    make \
    patch \
    pkg-config \
    python3 \
    u-boot-tools \
    xz-utils \
  && rm -rf /var/lib/apt/lists/*
DOCKERFILE

docker_tty=()
if [[ -t 0 && -t 1 ]]; then docker_tty=(-t); fi
build_volume=()
CONTAINER_BUILD_DIR="/openwing/${BUILD_PATH}"
if [[ -n "${WING_BUILD_VOLUME:-}" ]]; then
    # Linux needs a case-sensitive tree; on such hosts pass a Docker volume.
    CONTAINER_BUILD_DIR=/wing-build/t55
    build_volume=(-v "${WING_BUILD_VOLUME}:/wing-build")
fi

DOCKER_CONFIG="${DOCKER_CONFIG_DIR}" DOCKER_HOST="${DOCKER_HOST_URI}" \
docker run --rm \
  -i ${docker_tty[@]+"${docker_tty[@]}"} \
  -u "$(id -u):$(id -g)" \
  -v "${ROOT_DIR}:/openwing" \
  ${build_volume[@]+"${build_volume[@]}"} \
  -w "/openwing" \
  -e ROOT_DIR="/openwing" \
  -e BUILD_DIR="${CONTAINER_BUILD_DIR}" \
  -e OUT_DIR="/openwing/${OUT_PATH}" \
  -e PAYLOAD_DIR="/openwing/${PAYLOAD_DIR#"${ROOT_DIR}/"}" \
  -e LINUX_VER="${LINUX_VER}" \
  -e BUSYBOX_VER="${BUSYBOX_VER}" \
  -e HTOP_VER="${HTOP_VER}" \
  -e OPENWING_COMMIT="${OPENWING_COMMIT}" \
  -e OPENWING_DIRTY="${OPENWING_DIRTY}" \
  -e UBOOT_IMX="/openwing/${OUT_PATH}/u-boot-linux.imx" \
  -e OUTPUT_WINGFW="/openwing/${OUT_PATH}/${WINGFW_NAME}" \
  "${DOCKER_IMAGE}" \
  ./compile_step2.sh
