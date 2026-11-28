/* Manual WING Compact T55 loader and bench checks; never used from init. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <linux/if_alg.h>
#include <linux/gpio.h>
#include <linux/magic.h>
#include <linux/spi/spidev.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/random.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/vfs.h>
#include <time.h>
#include <unistd.h>

#define BUNDLE "/usr/share/wing-t55/"
#define MANIFEST BUNDLE "manifest.json"
#define RECEIPT "omc-wing-fpga.json"
#define SS0 "/dev/spidev1.0"
#define SS3 "/dev/spidev1.2" /* Stock target 3 (G1), Linux chip-select index 2. */
#define SS3_HZ 1875000u
#define SPI_HZ 2000000u
#define RESET_MASK 0x0fu /* DSP1-4 on U12, B14, A9, A2; released (1) at rest, as stock idles them. */
#include "spibone_uapi.h"
#define SS1 "/dev/spibone0"
_Static_assert(SPIBONE_IOC_WING_ENABLE == _IOW(0xB5, 8, uint32_t), "incompatible WING SPIBone enable ioctl");

#define IOMUXC_BASE 0x020e0000u
#define CLOCK_LIMIT_PPM 500.0
#define CLOCK_UNCERTAINTY_PPM 100.0

struct input { const char *name; size_t size; const char *hash; };
struct counter { const char *name; uint32_t addr, nominal_hz; };
#include "wing-t55-bundle.h"

static int changing_ctrl = -1;
static int local_ctrl = -1; /* Set only AFTER positive fabric identification. */
/* Armed from a DSP's reset pulse until it is qualified; a failure holds it in reset. */
static int reset_ctrl = -1;
static uint32_t reset_restore;
static void require(bool ok, const char *what) {
    if (!ok) {
        if (local_ctrl >= 0) {
            /* Never raise M15 here: idle=0x18 would latch a short shift. */
            struct spibone_wb_xfer reg = {.addr = ADDA, .val = ADDA_COMPACT_LANES};
            if (ioctl(local_ctrl, SPIBONE_IOC_POKE, &reg) || ioctl(local_ctrl, SPIBONE_IOC_PEEK, &reg) ||
                reg.val != ADDA_COMPACT_LANES)
                fputs("wing-t55: cannot confirm local mute/reset; disconnect outputs and power-cycle\n", stderr);
            reg = (struct spibone_wb_xfer){.addr = HA, .val = 0};
            if (ioctl(local_ctrl, SPIBONE_IOC_POKE, &reg) || ioctl(local_ctrl, SPIBONE_IOC_PEEK, &reg) || reg.val)
                fputs("wing-t55: cannot confirm closed SS3 gate; power-cycle\n", stderr);
        }
        if (reset_ctrl >= 0) {
            /* Put the DSP back into reset before going offline; offline alone leaves it running. */
            struct spibone_wb_xfer reg = {.addr = RESET_RELEASE, .val = reset_restore};
            int fd = reset_ctrl;
            reset_ctrl = -1;
            if (ioctl(fd, SPIBONE_IOC_POKE, &reg) || ioctl(fd, SPIBONE_IOC_PEEK, &reg) || reg.val != reset_restore)
                fputs("wing-t55: could not hold the DSP in reset; power-cycle the console\n", stderr);
            else
                fputs("wing-t55: DSP held in reset; reload the FPGA before retrying\n", stderr);
        }
        uint32_t state = SPIBONE_STATE_OFFLINE;
        if (changing_ctrl >= 0 && ioctl(changing_ctrl, SPIBONE_IOC_SET_STATE, &state))
            fputs("wing-t55: could not restore offline state\n", stderr);
        fprintf(stderr, "wing-t55: %s\n", what);
        exit(EXIT_FAILURE);
    }
}

static void pause_ms(unsigned ms) {
    struct timespec remaining = {.tv_sec = ms / 1000, .tv_nsec = (ms % 1000) * 1000000L};
    while (nanosleep(&remaining, &remaining) < 0)
        require(errno == EINTR, "nanosleep failed");
}

static void pause_us(unsigned us) {
    struct timespec remaining = {.tv_sec = us / 1000000, .tv_nsec = (us % 1000000) * 1000L};
    while (nanosleep(&remaining, &remaining) < 0)
        require(errno == EINTR, "nanosleep failed");
}

/* Not slewed by NTP: interval measurements use the raw oscillator. */
static double now_s(void) {
    struct timespec t;
    require(!clock_gettime(CLOCK_MONOTONIC_RAW, &t), "CLOCK_MONOTONIC_RAW unavailable");
    return t.tv_sec + t.tv_nsec * 1e-9;
}

static bool trusted_file(int fd, mode_t mode, off_t size) {
    struct stat st;
    return fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_uid == 0 &&
           (st.st_mode & 07777) == mode && st.st_size == size;
}

static void check_hash(const struct input *file, const uint8_t *bytes) {
    const struct sockaddr_alg algorithm = {.salg_family = AF_ALG, .salg_type = "hash", .salg_name = "sha256"};
    int hash = socket(AF_ALG, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
    require(hash >= 0 && bind(hash, (const struct sockaddr *)&algorithm, sizeof algorithm) == 0,
            "kernel SHA-256 unavailable");
    int job = accept4(hash, NULL, NULL, SOCK_CLOEXEC);
    require(job >= 0, "could not start SHA-256");
    for (size_t offset = 0; offset < file->size;) {
        size_t len = file->size - offset;
        if (len > 4096) len = 4096;
        require(send(job, bytes + offset, len, offset + len < file->size ? MSG_MORE : 0) == (ssize_t)len,
                "could not hash complete input");
        offset += len;
    }
    uint8_t digest[32];
    require(read(job, digest, sizeof digest) == sizeof digest, "SHA-256 result unavailable");
    close(job);
    close(hash);
    char hex[65];
    for (size_t i = 0; i < sizeof digest; ++i) snprintf(hex + 2*i, 3, "%02x", digest[i]);
    if (strcmp(hex, file->hash)) {
        fprintf(stderr, "wing-t55: SHA-256 mismatch: %s\n", file->name);
        exit(EXIT_FAILURE);
    }
}

/* Hash the same private buffer that will be transmitted, not a second open. */
static uint8_t *read_input(size_t index, size_t prefix) {
    const struct input *file = &inputs[index];
    char path[128];
    snprintf(path, sizeof path, BUNDLE "%s", file->name);
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    require(fd >= 0 && trusted_file(fd, 0444, file->size), path);
    uint8_t *bytes = malloc(prefix + file->size);
    require(bytes != NULL, "could not allocate input buffer");
    for (size_t offset = 0; offset < file->size;) {
        ssize_t count = read(fd, bytes + prefix + offset, file->size - offset);
        require(count > 0, "incomplete input read");
        offset += (size_t)count;
    }
    close(fd);
    check_hash(file, bytes + prefix);
    return bytes;
}

static int run_lock(void) {
    int run = open("/run", O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    struct stat st;
    struct statfs fs;
    require(run >= 0 && !fstat(run, &st) && st.st_uid == 0 && !(st.st_mode & 0022) &&
            !fstatfs(run, &fs) && fs.f_type == TMPFS_MAGIC, "need root-owned boot-local /run tmpfs");
    /* Keep the exclusive lock until process exit; C1 holds a shared lock. */
    int lock = openat(run, "wing-t55.lock", O_RDWR | O_CREAT | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0600);
    require(lock >= 0 && trusted_file(lock, 0600, 0) && !flock(lock, LOCK_EX | LOCK_NB),
            "bring-up lock unavailable (another operation may be running)");
    return run;
}

static void clear_receipt(int run) {
    require(unlinkat(run, RECEIPT, 0) == 0 || errno == ENOENT, "cannot invalidate FPGA receipt");
}

static int format_receipt(char *out, size_t capacity, unsigned mask) {
    int size = snprintf(out, capacity,
        "{\"manifest\":\"" MANIFEST "\",\"manifest_sha256\":\"%s\",\"build_id\":%u,\"chip_select\":1,"
        "\"bitstream_sha256\":\"%s\",\"spi_device\":\"" SS1 "\",\"dsp_runtime_mask\":%u}\n",
        inputs[1].hash, FABRIC_BUILD_ID, inputs[0].hash, mask);
    require(size > 0 && (size_t)size < capacity, "receipt too long");
    return size;
}

/* Mutating operations consume the receipt; read-only checks keep it. */
static unsigned take_receipt(int run, bool consume) {
    char actual[384], expected[sizeof actual];
    int fd = openat(run, RECEIPT, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (consume) clear_receipt(run); /* Absent before any mutating operation. */
    ssize_t size = fd < 0 ? -1 : read(fd, actual, sizeof actual);
    if (size > 0 && trusted_file(fd, 0600, size)) {
        for (unsigned mask = 0; mask <= RESET_MASK; ++mask) {
            if (!(mask & ~RESET_MASK) && size == format_receipt(expected, sizeof expected, mask) &&
                !memcmp(actual, expected, size)) {
                close(fd);
                return mask;
            }
        }
    }
    require(false, "no matching boot-local load receipt; do not probe");
    return 0;
}

static void publish_receipt(int run, unsigned mask) {
    char expected[384];
    int size = format_receipt(expected, sizeof expected, mask);
    char temp[] = "/run/.wing-t55.XXXXXX";
    int fd = mkstemp(temp); /* umask and mkstemp keep the staging inode root-only. */
    require(fd >= 0, "cannot create temporary receipt");
    bool complete = write(fd, expected, size) == size;
    complete = close(fd) == 0 && complete;
    if (!complete || renameat(AT_FDCWD, temp, run, RECEIPT) < 0) {
        unlink(temp);
        require(false, "cannot publish FPGA receipt");
    }
}

static int gpio_line(const char *name, unsigned offset, bool output) {
    glob_t chips;
    require(glob("/dev/gpiochip*", 0, NULL, &chips) == 0, "GPIO chips unavailable");
    int chip = -1;
    for (size_t i = 0; i < chips.gl_pathc; ++i) {
        int fd = open(chips.gl_pathv[i], O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
        struct gpio_v2_line_info info = {.offset = offset};
        if (fd >= 0 && !ioctl(fd, GPIO_V2_GET_LINEINFO_IOCTL, &info) && !strcmp(info.name, name)) {
            require(chip < 0, "ambiguous T55 GPIO line");
            chip = fd;
        } else if (fd >= 0) close(fd);
    }
    globfree(&chips);
    require(chip >= 0, name);
    struct gpio_v2_line_request line = {
        .offsets = {offset}, .num_lines = 1, .consumer = "wing-t55",
        .config.flags = output ? GPIO_V2_LINE_FLAG_OUTPUT : GPIO_V2_LINE_FLAG_INPUT,
    };
    /* Output starts at physical low: assert CRESET_N without a high pulse. */
    require(!ioctl(chip, GPIO_V2_GET_LINE_IOCTL, &line), name);
    close(chip);
    return line.fd;
}

static bool cdone(int fd) {
    struct gpio_v2_line_values values = {.mask = 1};
    require(!ioctl(fd, GPIO_V2_LINE_GET_VALUES_IOCTL, &values), "CDONE read failed");
    return (values.bits & 1) != 0;
}

static void spi_mode(int fd, uint32_t mode, uint32_t speed) {
    uint8_t bits = 8;
    require(!ioctl(fd, SPI_IOC_WR_MODE32, &mode) && !ioctl(fd, SPI_IOC_WR_BITS_PER_WORD, &bits) &&
            !ioctl(fd, SPI_IOC_WR_MAX_SPEED_HZ, &speed), "could not configure SPI mode/width/speed");
}

static int open_spi(const char *path) {
    int fd = open(path, O_RDWR | O_CLOEXEC | O_NOFOLLOW);
    require(fd >= 0, path);
    spi_mode(fd, SPI_MODE_0, !strcmp(path, SS3) ? SS3_HZ : SPI_HZ);
    return fd;
}

static bool transfer(int fd, const uint8_t *tx, uint8_t *rx, size_t size, uint32_t speed) {
    struct spi_ioc_transfer xfer = {
        .tx_buf = (uintptr_t)tx, .rx_buf = (uintptr_t)rx, .len = size,
        .speed_hz = speed, .bits_per_word = 8,
    };
    return ioctl(fd, SPI_IOC_MESSAGE(1), &xfer) == (int)size;
}

static uint32_t spibone(int fd, bool write, uint32_t addr, uint32_t data) {
    struct spibone_wb_xfer reg = {.addr = addr, .val = data};
    require(!ioctl(fd, write ? SPIBONE_IOC_POKE : SPIBONE_IOC_PEEK, &reg), "SPIBone register access failed");
    return reg.val;
}

static void verify_identity(int ctrl, int done) {
    require(cdone(done), "CDONE low; do not probe");
    uint32_t state;
    require(!ioctl(ctrl, SPIBONE_IOC_GET_STATE, &state) && state == SPIBONE_STATE_ONLINE,
            "SPIBone not online; do not probe");
    for (size_t i = 0; i < sizeof identity / sizeof identity[0]; ++i) {
        require(spibone(ctrl, false, identity[i].addr, 0) == identity[i].val, "FPGA identity mismatch");
    }
    require((spibone(ctrl, false, FABRIC_STATUS, 0) & FABRIC_READY) && cdone(done), "FPGA fabric not ready");
}

/* Between operations every DSP reset is released, as the stock image idles them. */
static void check_safe(int ctrl) {
    require(spibone(ctrl, false, AUDIO_ENABLE, 0) == 0 && spibone(ctrl, false, AUDIO_VALID, 0) == 0,
            "FS and VALID must both be off");
    require(spibone(ctrl, false, RESET_RELEASE, 0) == RESET_MASK,
            "DSP resets not all released (stock idle); reload the FPGA");
}

static void load_fpga(int ctrl, int done, const uint8_t *bytes) {
    int config = open_spi(SS0);
    /* The SPI core owns both GPIO CS lines; NO_CS clocks the passive loader with neither selected. */
    spi_mode(config, SPI_MODE_0 | SPI_NO_CS, SPI_HZ);
    int reset = gpio_line("T55_CRESET_N", 17, true);
    /* Timestamped polls replace guesses: report how long CDONE takes to follow CRESET_N. */
    double asserted = now_s(), low = -1;
    while (now_s() - asserted < 0.002) {
        if (low < 0 && !cdone(done)) low = now_s();
        pause_us(50);
    }
    require(!cdone(done) && low >= 0, "CDONE did not go low with CRESET_N asserted");
    struct gpio_v2_line_values release = {.mask = 1, .bits = 1};
    require(!ioctl(reset, GPIO_V2_LINE_SET_VALUES_IOCTL, &release), "could not release CRESET_N");
    double released = now_s();
    pause_ms(5);
    require(!cdone(done), "CDONE high before transfer; no trusted load");
    for (size_t offset = 0; offset < inputs[0].size;) {
        size_t len = inputs[0].size - offset;
        if (len > 1024) len = 1024;
        require(transfer(config, bytes + offset, NULL, len, SPI_HZ), "short or failed passive SPI upload");
        offset += len;
    }
    /* As stock: 16 bytes of 0xFF after the image clock the T55 into user mode. */
    static const uint8_t trailer[16] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
                                        0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
    require(transfer(config, trailer, NULL, sizeof trailer, SPI_HZ), "short or failed passive SPI upload");
    double sent = now_s(), high = -1;
    while (now_s() - sent < 0.1 && (high = cdone(done) ? now_s() : -1) < 0) pause_us(50);
    require(high >= 0 && cdone(done), "CDONE did not assert after full passive SPI upload");
    printf("CDONE low %.3f ms after CRESET_N assert; high %.3f ms after the last configuration byte"
           " (%.3f ms after CRESET_N release)\n",
           (low - asserted) * 1e3, (high - sent) * 1e3, (high - released) * 1e3);
    spi_mode(config, SPI_MODE_0, SPI_HZ);
    close(config);
    close(reset);
    uint32_t build_id = FABRIC_BUILD_ID;
    require(cdone(done) && !ioctl(ctrl, SPIBONE_IOC_WING_ENABLE, &build_id),
            "CDONE/driver gate refused this FPGA image");
    verify_identity(ctrl, done);
    check_safe(ctrl); /* Fresh FPGA: all four DSP resets released, as stock after configuration. */
}

static uint32_t crc32(const uint8_t *bytes, size_t length) {
    uint32_t crc = 0xffffffffu;
    while (length--) {
        crc ^= *bytes++;
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1)));
    }
    return ~crc;
}

static uint32_t get_be(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

static void put_be(uint8_t *p, uint32_t value) {
    for (int i = 3; i >= 0; --i, value >>= 8) p[i] = value;
}

static bool qualify_dsp(int dsp, unsigned core) {
    /* Same WDSP v1 IDENTIFY frame and reply window as OMC. No runtime writes. */
    uint8_t tx[73] = {core}, rx[sizeof tx] = {0};
    uint8_t *frame = tx + 1;
    uint32_t nonce;
    require(getrandom(&nonce, sizeof nonce, GRND_NONBLOCK) == sizeof nonce, "WDSP nonce unavailable");
    put_be(frame, 0x57445350u);
    put_be(frame + 4, nonce);
    frame[11] = core;
    uint32_t check = crc32(frame, 36);
    put_be(frame + 36, check);
    require(transfer(dsp, tx, rx, sizeof tx, 10000), "short or failed WDSP identity transfer");
    for (size_t i = 41; i + 24 <= sizeof rx; ++i) {
        const uint8_t *reply = rx + i;
        if (get_be(reply) == 0x57445352u && get_be(reply + 4) == 1 &&
            get_be(reply + 8) == nonce && reply[12] == core && !reply[13] && reply[14] == 1 && !reply[15] &&
            get_be(reply + 16) == check && get_be(reply + 20) == crc32(reply, 20)) return true;
    }
    return false;
}

static unsigned boot_dsp(int ctrl, int done, unsigned core, unsigned mask) {
    const size_t file = core + 1;
    uint8_t *frame = read_input(file, 1);
    frame[0] = core;
    FILE *limit = fopen("/sys/module/spidev/parameters/bufsiz", "r");
    unsigned size = 0;
    require(limit && fscanf(limit, "%u", &size) == 1 && size >= 65536 && inputs[file].size < 65536,
            "spidev buffer too small for one continuous SS0 message");
    fclose(limit);
    int dsp = open_spi(SS0);
    uint32_t bit = 1u << (core - 1);
    check_safe(ctrl);
    require(!(mask & bit), "DSP already booted; reload the FPGA before booting it again");
    require(cdone(done), "CDONE lost before the DSP reset pulse");
    /* Stock boot: reset low for 2 ms, released, 2 ms, then the SPI-slave transfer. */
    reset_restore = RESET_MASK & ~bit;
    reset_ctrl = ctrl;
    spibone(ctrl, true, RESET_RELEASE, RESET_MASK & ~bit);
    require(spibone(ctrl, false, RESET_RELEASE, 0) == (RESET_MASK & ~bit), "DSP reset readback failed");
    pause_ms(2);
    spibone(ctrl, true, RESET_RELEASE, RESET_MASK);
    require(spibone(ctrl, false, RESET_RELEASE, 0) == RESET_MASK, "DSP reset release readback failed");
    pause_ms(2);
    require(cdone(done), "CDONE lost before DSP transfer");
    /* One SPI message, one transfer, no cs_change: SS0 encloses target and all LDR bytes. */
    require(transfer(dsp, frame, NULL, 1 + inputs[file].size, SPI_HZ), "short or failed DSP transfer; do not retry");
    require(cdone(done), "CDONE lost during DSP transfer");
    pause_ms(10); /* Allow SPORT setup before the single WDSP identity request. */
    require(cdone(done) && qualify_dsp(dsp, core), "no matching armed WDSP v1 identity; reload before retrying");
    verify_identity(ctrl, done);
    check_safe(ctrl);
    reset_ctrl = -1;
    close(dsp);
    free(frame);
    return mask | bit;
}

/* Stock releases L5, waits 20 ms, releases W9 and waits 20 ms; the Port B
 * sync pads follow. Clearing is immediate. main() never releases W9 without L5. */
static void io_enable(int ctrl, uint32_t want) {
    static const uint32_t order[] = {IO_PHY_RESET_L5, IO_PHY_AB_RESET_W9, IO_SYNC_B};
    uint32_t now = spibone(ctrl, false, IO_ENABLE, 0) & want; /* First clear what is not wanted. */
    spibone(ctrl, true, IO_ENABLE, now);
    require(spibone(ctrl, false, IO_ENABLE, 0) == now, "IO enable readback failed");
    for (size_t i = 0; i < sizeof order / sizeof order[0]; ++i) {
        if (!(want & order[i]) || (now & order[i])) continue;
        now |= order[i];
        spibone(ctrl, true, IO_ENABLE, now);
        require(spibone(ctrl, false, IO_ENABLE, 0) == now, "IO enable readback failed");
        if (order[i] != IO_SYNC_B) pause_ms(20);
    }
}

/* Stock (0x101f9e0c): if GPIO6_IO03 reads 0, bit-bang a clause-22 write of
 * BMCR = 0x2100 (100 Mb/s full duplex, autonegotiation off) to PHY address 0
 * on MDC/MDIO, twice, MSB first: 32 preamble ones, 01 01 00000 00000 10, data. */
static bool mdio_init(int ctrl) {
    int gate = gpio_line("WING_GPIO6_IO03", 3, false);
    struct gpio_v2_line_values value = {.mask = 1};
    require(!ioctl(gate, GPIO_V2_LINE_GET_VALUES_IOCTL, &value), "GPIO6_IO03 read failed");
    close(gate);
    if (value.bits & 1) return false;
    static const uint16_t frame[] = {0xffff, 0xffff, 0x5002, 0x2100};
    for (unsigned pass = 0; pass < 2; ++pass)
        for (size_t word = 0; word < sizeof frame / sizeof frame[0]; ++word)
            for (int bit = 15; bit >= 0; --bit) {
                uint32_t data = frame[word] >> bit & 1 ? MDIO_BIT : 0;
                spibone(ctrl, true, MDIO, data);
                spibone(ctrl, true, MDIO, data | MDC_BIT);
            }
    spibone(ctrl, true, MDIO, 0); /* Both low again: the stock level before any write. */
    require(spibone(ctrl, false, MDIO, 0) == 0, "MDIO idle readback failed");
    return true;
}

/* Expected IOMUXC state of the T55 link, from configs/imx6dl-wing-t55.dtsi
 * and the fpgactrlgrp/ecspi2grp groups of imx6dl-wing-t55.dts. */
static const struct pad {
    const char *name;
    uint16_t mux, pad, input;
    uint8_t mode, select;
    uint32_t config;
} pads[] = {
    {"CRESET_N EIM_A21", 0x124, 0x4f4, 0, 0x05, 0, 0x1b0b0},
    {"CDONE DISP0_DAT5", 0x0fc, 0x410, 0, 0x15, 0, 0x1b008}, /* GPIO, SION */
    {"STATUS EIM_A20", 0x120, 0x4f0, 0, 0x05, 0, 0x13008},
    {"SCLK EIM_CS0", 0x13c, 0x50c, 0x7f4, 0x02, 2, 0x1b0b0},
    {"MOSI EIM_CS1", 0x140, 0x510, 0x7fc, 0x02, 2, 0x1b0b0},
    {"MISO EIM_OE", 0x1d8, 0x5a8, 0x7f8, 0x02, 2, 0x1b0b0},
    {"SS0 V6 EIM_LBA", 0x1d4, 0x5a4, 0, 0x05, 0, 0x1b0b0},
    {"SS1 J2 EIM_RW", 0x1dc, 0x5ac, 0, 0x05, 0, 0x1b0b0},
    {"SS3 G1 EIM_D25", 0x168, 0x538, 0, 0x05, 0, 0x1b0b0},
    {"GPIO6_3 CSI0_DAT17", 0x068, 0x37c, 0, 0x05, 0, 0x1b0b0}, /* stock's MDIO-force gate */
};
#define MUX_BITS 0x17u     /* MUX_MODE and SION */
#define PAD_BITS 0x1f8f9u  /* HYS, PUS, PUE, PKE, ODE, SPEED, DSE, SRE */

/* Read-only view of the IOMUXC; nothing is written. */
static bool check_pads(void) {
    int mem = open("/dev/mem", O_RDONLY | O_SYNC | O_CLOEXEC);
    require(mem >= 0, "/dev/mem unavailable (read-only IOMUXC check)");
    const volatile uint32_t *iomuxc = mmap(NULL, 0x1000, PROT_READ, MAP_SHARED, mem, IOMUXC_BASE);
    require(iomuxc != MAP_FAILED, "could not map IOMUXC read-only");
    bool ok = true;
    for (size_t i = 0; i < sizeof pads / sizeof pads[0]; ++i) {
        const struct pad *p = &pads[i];
        uint32_t mux = iomuxc[p->mux / 4] & MUX_BITS, pad = iomuxc[p->pad / 4] & PAD_BITS;
        uint32_t select = p->input ? iomuxc[p->input / 4] & 7u : 0;
        bool match = mux == p->mode && pad == p->config && select == p->select;
        printf("%-18s mux 0x%02x pad 0x%05x", p->name, mux, pad);
        if (p->input) printf(" select %u", select);
        printf("  %s\n", match ? "ok" : "MISMATCH");
        if (!match)
            printf("%-18s expected mux 0x%02x pad 0x%05x select %u\n", "", p->mode, p->config, p->select);
        ok = ok && match;
    }
    munmap((void *)iomuxc, 0x1000);
    close(mem);
    return ok;
}

/* Two reads ~1 s apart; each read is bracketed by raw timestamps so the SPI
 * latency becomes an explicit uncertainty instead of hidden error. */
static bool measure_clocks(int ctrl) {
    enum { N = sizeof counters / sizeof counters[0] };
    uint32_t first[N], second[N];
    double t0[N][2], t1[N][2];
    for (size_t i = 0; i < N; ++i) {
        t0[i][0] = now_s();
        first[i] = spibone(ctrl, false, counters[i].addr, 0);
        t0[i][1] = now_s();
    }
    pause_ms(1000);
    for (size_t i = 0; i < N; ++i) {
        t1[i][0] = now_s();
        second[i] = spibone(ctrl, false, counters[i].addr, 0);
        t1[i][1] = now_s();
    }
    bool ok = true;
    printf("%-10s %12s %14s %10s %10s\n", "clock", "nominal Hz", "measured Hz", "ppm", "+/- ppm");
    for (size_t i = 0; i < N; ++i) {
        double elapsed = (t1[i][0] + t1[i][1] - t0[i][0] - t0[i][1]) / 2;
        double spread = (t0[i][1] - t0[i][0] + t1[i][1] - t1[i][0]) / 2 / elapsed * 1e6;
        double hz = (uint32_t)(second[i] - first[i]) / elapsed;
        double ppm = (hz / counters[i].nominal_hz - 1) * 1e6;
        bool pass = ppm <= CLOCK_LIMIT_PPM && ppm >= -CLOCK_LIMIT_PPM && spread <= CLOCK_UNCERTAINTY_PPM;
        printf("%-10s %12u %14.0f %10.1f %10.1f  %s\n", counters[i].name, counters[i].nominal_hz, hz, ppm, spread,
               pass ? "PASS" : spread > CLOCK_UNCERTAINTY_PPM ? "FAIL (read latency too high)" : "FAIL");
        ok = ok && pass;
    }
    printf("limits: |ppm| <= %.0f, read uncertainty <= %.0f ppm\n", CLOCK_LIMIT_PPM, CLOCK_UNCERTAINTY_PPM);
    return ok;
}

#define LOCAL_READY (ADDA_FSYNC_ENABLE | ADDA_COMPACT_LANES | ADDA_DA_RESET_G14 | ADDA_AD_RESET_D14)

static void local_set(int ctrl, uint32_t reg, uint32_t value) {
    spibone(ctrl, true, reg, value);
    require(spibone(ctrl, false, reg, 0) == value, "local control readback failed");
}

static void ss3_frame(int fd, const uint8_t *bytes, size_t len) {
    require(transfer(fd, bytes, NULL, len, SS3_HZ), "short or failed SS3 transfer; reload before retry");
}

static void shift_ha(int ctrl, int done, int fd, const uint8_t image[27]) {
    local_set(ctrl, HA, 0x14);
    ss3_frame(fd, image, 27); /* One message, 216 clocks, no per-byte CS changes. */
    verify_identity(ctrl, done);
    local_set(ctrl, HA, 0x18); /* The only rising latch edge, after the full image. */
}

static void init_adda(int ctrl, int done, int fd) {
    static const uint8_t adc[] = {0x9e, 0x01, 0x8b};
    static const struct { uint8_t len, bytes[9]; } dac[] = {
        {3,{0x98,0x08,0xc0}}, {9,{0x98,0x82,0x10,0x09,0,0,0,0x30,0x40}},
        {4,{0x30,0x82,0x81,0xc0}}, {3,{0x30,0x08,0}}, {3,{0x30,0x02,0x80}},
        {2,{0x40,0xad}}, {2,{0x41,0x86}}, {2,{0x44,0}},
    };
    /* Step 1: inverted code 00, clear each phantom bit. Three identical octets of channels. */
    static const uint8_t unity[27] = {
        0xff,0xff,0xf7,0xdf,0xbd,0xff,0xdf,0x7b,0xdf,
        0xff,0xff,0xf7,0xdf,0xbd,0xff,0xdf,0x7b,0xdf,
        0xff,0xff,0xf7,0xdf,0xbd,0xff,0xdf,0x7b,0xdf,
    };
    pause_ms(2); /* Stock mute-settling interval before reset. */
    local_set(ctrl, ADDA, ADDA_COMPACT_LANES | ADDA_FSYNC_ENABLE); /* Resets low; U10 input. */
    /* FS runs continuously while muted. Qualify its clock source and fabric ready;
     * the ABI has no board-level F13 feedback. */
    require(measure_clocks(ctrl), "fabric clocks outside the limits");
    verify_identity(ctrl, done);
    local_set(ctrl, ADDA, LOCAL_READY); /* Release converter resets onto running clocks. */
    /* 0x1b has M15 high. Never enter it from latch-low (including after reload
     * with unknown board shift contents) without first clocking a full known image. */
    if (!(spibone(ctrl, false, HA, 0) & HA_LATCH_M15)) shift_ha(ctrl, done, fd, unity);
    local_set(ctrl, HA, 0x1b);
    for (unsigned i = 0; i < 27; ++i) ss3_frame(fd, adc, sizeof adc);
    local_set(ctrl, HA, 0x1a);
    for (unsigned i = 0; i < sizeof dac / sizeof dac[0]; ++i) ss3_frame(fd, dac[i].bytes, dac[i].len);
    local_set(ctrl, HA, 0x18);
    shift_ha(ctrl, done, fd, unity);
}

static const char usage[] =
    "usage: wing-t55 pads\n"
    "       wing-t55 load --bench-muted --clocks-verified\n"
    "       wing-t55 clocks\n"
    "       wing-t55 io-enable {0-7}   (bit 0 W9, 1 Port B sync, 2 L5)\n"
    "       wing-t55 mdio-init\n"
    "       wing-t55 adda-init | adda-mute {on|off} | ha-write <54 hex digits>\n"
    "       wing-t55 boot-dsp {1|2|3|4} --bench-muted";

int main(int argc, char **argv) {
    const char *command = argc >= 2 ? argv[1] : "";
    bool load = !strcmp(command, "load"), clocks = !strcmp(command, "clocks") && argc == 2;
    bool pads_only = !strcmp(command, "pads") && argc == 2, mdio = !strcmp(command, "mdio-init") && argc == 2;
    if (!strcmp(command, "help") || !strcmp(command, "--help")) {
        puts(usage);
        return EXIT_SUCCESS;
    }
    if (load)
        require(argc == 4 && !strcmp(argv[2], "--bench-muted") && !strcmp(argv[3], "--clocks-verified"),
                "load requires a bench without speakers and E3/R2 measured by the fabric-ID image"
                "; acknowledge with --bench-muted --clocks-verified");
    unsigned core = 0;
    if (argc == 4 && !strcmp(command, "boot-dsp") && !strcmp(argv[3], "--bench-muted") &&
        strlen(argv[2]) == 1 && argv[2][0] >= '1' && argv[2][0] <= '4') core = argv[2][0] - '0';
    int io = -1;
    bool adda = argc == 2 && !strcmp(command, "adda-init");
    bool mute = argc == 3 && !strcmp(command, "adda-mute") && (!strcmp(argv[2], "on") || !strcmp(argv[2], "off"));
    bool ha = argc == 3 && !strcmp(command, "ha-write");
    uint8_t gain[27];
    if (ha) {
        require(strlen(argv[2]) == 54 && strspn(argv[2], "0123456789abcdefABCDEF") == 54, usage);
        for (size_t i = 0; i < sizeof gain; ++i) {
            char pair[] = {argv[2][2*i], argv[2][2*i+1], 0};
            gain[i] = strtoul(pair, NULL, 16);
        }
    }
    if (argc == 3 && !strcmp(command, "io-enable") && strlen(argv[2]) == 1 && argv[2][0] >= '0' &&
        (unsigned)(argv[2][0] - '0') <= IO_ENABLE_MASK) io = argv[2][0] - '0';
    require(load || core || clocks || pads_only || io >= 0 || mdio || adda || mute || ha, usage);
    require(io < 0 || !(io & IO_PHY_AB_RESET_W9) || (io & IO_PHY_RESET_L5),
            "W9 is released only after L5 (stock order); request both");
    require(geteuid() == 0 && access("/etc/wing-t55", F_OK) == 0, "requires the T55 product image and root");
    if (pads_only) {
        require(check_pads(), "T55 pad mux differs from the device tree; do not load");
        puts("T55 CRESET/CDONE/ECSPI2/GPIO6_IO03 pads match the device tree.");
        return EXIT_SUCCESS;
    }
    umask(077);
    int run = run_lock();
    unsigned mask = 0;
    bool written = false;
    if (load) clear_receipt(run);
    else mask = take_receipt(run, !clocks);
    free(read_input(1, 0));
    uint8_t *image = load ? read_input(0, 0) : NULL;
    if (load) require(check_pads(), "T55 pad mux differs from the device tree; do not load");
    int done = gpio_line("T55_CDONE", 26, false);
    int ctrl = open(SS1, O_RDWR | O_CLOEXEC | O_NOFOLLOW);
    require(ctrl >= 0, SS1);
    if (!clocks) changing_ctrl = ctrl;
    if (load) {
        uint32_t state = SPIBONE_STATE_OFFLINE;
        require(!ioctl(ctrl, SPIBONE_IOC_SET_STATE, &state), "could not take SPIBone offline before reset");
        load_fpga(ctrl, done, image);
        free(image);
    } else if (clocks) {
        verify_identity(ctrl, done);
        bool ok = measure_clocks(ctrl);
        verify_identity(ctrl, done);
        require(ok, "fabric clocks outside the limits");
    } else if (adda || mute || ha) {
        verify_identity(ctrl, done);
        local_ctrl = ctrl;
        uint32_t state = spibone(ctrl, false, ADDA, 0);
        bool unmute = (mute && !strcmp(argv[2], "off")) || (ha && (state & ADDA_MUTEOFF_U14));
        state &= ~ADDA_MUTEOFF_U14;
        local_set(ctrl, ADDA, state); /* Mute first; interrupted shifts remain muted. */
        if (!adda && (ha || unmute))
            require(state == LOCAL_READY && spibone(ctrl, false, HA, 0) == 0x18, "adda-init required");
        if (adda || ha) {
            int fd = open_spi(SS3);
            if (adda) init_adda(ctrl, done, fd);
            else shift_ha(ctrl, done, fd, gain);
            close(fd);
        }
        if (unmute) {
            verify_identity(ctrl, done);
            require(spibone(ctrl, false, ADDA, 0) == LOCAL_READY && spibone(ctrl, false, HA, 0) == 0x18,
                    "cannot confirm local converter configuration");
            local_set(ctrl, ADDA, LOCAL_READY | ADDA_MUTEOFF_U14);
        }
    } else if (io >= 0) {
        /* PHY resets and Port B sync pads: low until requested, released after identity. */
        verify_identity(ctrl, done);
        check_safe(ctrl);
        io_enable(ctrl, io);
    } else if (mdio) {
        verify_identity(ctrl, done);
        check_safe(ctrl);
        uint32_t want = IO_PHY_RESET_L5 | IO_PHY_AB_RESET_W9;
        require((spibone(ctrl, false, IO_ENABLE, 0) & want) == want, "mdio-init needs io-enable with L5 and W9 first");
        written = mdio_init(ctrl);
        if (!written) puts("GPIO6_IO03 reads 1: stock skips the PHY write; MDC/MDIO left low.");
    } else {
        verify_identity(ctrl, done);
        mask = boot_dsp(ctrl, done, core, mask);
    }
    if (!clocks) publish_receipt(run, mask);
    changing_ctrl = -1;
    close(ctrl);
    close(done);
    if (load) puts("T55 volatile load + identity verified; fabric receipt published (not audio readiness).");
    if (io >= 0) printf("L5 %s, W9 %s, Port B sync %s.\n", io & IO_PHY_RESET_L5 ? "released" : "low",
                        io & IO_PHY_AB_RESET_W9 ? "released" : "low", io & IO_SYNC_B ? "driven" : "low");
    if (written) puts("PHY 0 BMCR = 0x2100 written twice over MDC/MDIO (not read back).");
    if (clocks) puts("T55 fabric clocks within limits.");
    if (core) printf("DSP%u WDSP identity qualified; FS/VALID remain off.\n", core);
    return EXIT_SUCCESS;
}
