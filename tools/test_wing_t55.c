/* Linux-only test double: exercise the actual CLI with real staged FPGA/LDR bytes.
 * Wrap open, ioctl, fopen, getrandom, mmap and munmap; never maps or opens hardware. */
#define _GNU_SOURCE
#include <assert.h>
#include <fcntl.h>
#include <linux/gpio.h>
#include <linux/spi/spidev.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include "spibone_uapi.h"

enum { NONE, SS0, SS1, SS3, GPIO2, GPIO4, GPIO6, CDONE, CRESET, GATE, MEM };
static unsigned adda, ha, ss3_frames;
static bool full_shift;
static int kinds[1024];
static bool released, no_cs, trailer;
static unsigned offset, image_size;
static FILE *reference;
static bool offline_set, enabled;
static unsigned booted_core, io_bits, mdio_bits, mdio_count;
static uint64_t mdio_frame;
/* DSP reset CSR: 0xf (all released) at rest; one pulse per process. */
static unsigned reset_reg = 15, pulsed_core;
static bool pulse_low, held;
static double pulse_at, l5_at = -1, w9_at = -1;
static uint32_t iomuxc[0x1000 / 4];

static double now(void) {
    struct timespec t;
    assert(!clock_gettime(CLOCK_MONOTONIC, &t));
    return t.tv_sec + t.tv_nsec * 1e-9;
}

static unsigned env(const char *name, unsigned fallback) {
    const char *value = getenv(name);
    return value ? strtoul(value, NULL, 10) : fallback;
}

static bool fault(const char *name) {
    const char *value = getenv("FAULT");
    return value && !strcmp(value, name);
}

ssize_t __wrap_getrandom(void *buffer, size_t size, unsigned flags) {
    (void)flags;
    uint32_t nonce = 0x12345678;
    assert(size == sizeof nonce);
    memcpy(buffer, &nonce, size);
    return size;
}

static void decode(const char *hex, uint8_t *bytes, size_t size) {
    assert(hex && strlen(hex) == 2 * size);
    for (size_t i = 0; i < size; ++i) {
        unsigned byte;
        assert(sscanf(hex + 2*i, "%2x", &byte) == 1);
        bytes[i] = byte;
    }
}

int __real_open(const char *, int, ...);
int __wrap_open(const char *path, int flags, ...) {
    int kind = NONE;
    if (!strcmp(path, "/dev/spidev1.0")) kind = SS0;
    else if (!strcmp(path, "/dev/spidev1.2")) kind = SS3;
    else if (!strcmp(path, "/dev/spibone0")) kind = SS1;
    else if (!strcmp(path, "/dev/gpiochip50")) kind = GPIO2;
    else if (!strcmp(path, "/dev/gpiochip51")) kind = GPIO4;
    else if (!strcmp(path, "/dev/gpiochip52")) kind = GPIO6;
    else if (!strcmp(path, "/dev/mem")) {
        assert((flags & O_ACCMODE) == O_RDONLY);
        kind = MEM;
    }
    if (!kind) {
        assert(strncmp(path, "/dev/", 5));
        return __real_open(path, flags);
    }
    int fd = __real_open("/dev/null", O_RDWR | O_CLOEXEC);
    assert(fd >= 0 && (size_t)fd < sizeof kinds / sizeof kinds[0]);
    kinds[fd] = kind;
    return fd;
}

/* The DT pad state: GPIO mux for CRESET/CDONE/STATUS/SS0/SS1/GPIO6_IO03, ECSPI2 ALT2 with input select 2. */
static void fill_iomuxc(void) {
    static const uint16_t gpio[][2] = {{0x124, 0x4f4}, {0x120, 0x4f0}, {0x1dc, 0x5ac}, {0x1d4, 0x5a4}, {0x068, 0x37c}};
    static const uint16_t spi[][3] = {{0x13c, 0x50c, 0x7f4}, {0x140, 0x510, 0x7fc}, {0x1d8, 0x5a8, 0x7f8}};
    for (unsigned i = 0; i < 5; ++i) {
        iomuxc[gpio[i][0] / 4] = 5;
        iomuxc[gpio[i][1] / 4] = gpio[i][0] == 0x120 ? 0x13008 : 0x1b0b0;
    }
    for (unsigned i = 0; i < 3; ++i) {
        iomuxc[spi[i][0] / 4] = 2;
        iomuxc[spi[i][1] / 4] = 0x1b0b0 | 0x40000; /* reserved bit 18 is masked */
        iomuxc[spi[i][2] / 4] = 2;
    }
    iomuxc[0xfc / 4] = 0x15;
    iomuxc[0x410 / 4] = 0x1b008;
    iomuxc[0x168 / 4] = fault("pad-ss3") ? 0 : 5;
    iomuxc[0x538 / 4] = 0x1b0b0;
    if (fault("pad-cdone")) iomuxc[0xfc / 4] = 0x05; /* SION lost: CDONE reads the output latch */
    if (fault("pad-miso")) iomuxc[0x7f8 / 4] = 0;
    if (fault("pad-gate")) iomuxc[0x068 / 4] = 0;
}

void *__real_mmap(void *, size_t, int, int, int, off_t);
void *__wrap_mmap(void *addr, size_t size, int prot, int flags, int fd, off_t off) {
    if (fd < 0 || kinds[fd] != MEM) return __real_mmap(addr, size, prot, flags, fd, off);
    assert(prot == PROT_READ && size == sizeof iomuxc && off == 0x020e0000);
    fill_iomuxc();
    return iomuxc;
}

int __real_munmap(void *, size_t);
int __wrap_munmap(void *addr, size_t size) {
    return addr == iomuxc ? 0 : __real_munmap(addr, size);
}

/* Free-running fabric counters derived from the host's raw clock. */
static uint32_t counter(double nominal, double ppm) {
    struct timespec t;
    assert(!clock_gettime(CLOCK_MONOTONIC_RAW, &t));
    return (uint32_t)(uint64_t)((t.tv_sec + t.tv_nsec * 1e-9) * nominal * (1 + ppm * 1e-6));
}

FILE *__real_fopen(const char *, const char *);
FILE *__wrap_fopen(const char *path, const char *mode) {
    assert(!strcmp(path, "/sys/module/spidev/parameters/bufsiz") && !strcmp(mode, "r"));
    static char enough[] = "65536\n", small[] = "4096\n";
    char *text = fault("bufsiz") ? small : enough;
    return fmemopen(text, strlen(text), "r");
}

int __wrap_ioctl(int fd, unsigned long op, ...) {
    va_list va;
    va_start(va, op);
    void *arg = va_arg(va, void *);
    va_end(va);
    assert(fd >= 0 && (size_t)fd < sizeof kinds / sizeof kinds[0]);
    int kind = kinds[fd];
    if (getenv("READ_ONLY"))  /* clocks: the receipt stays; only reads reach the hardware. */
        assert(op == SPIBONE_IOC_PEEK || op == SPIBONE_IOC_GET_STATE || op == GPIO_V2_GET_LINEINFO_IOCTL ||
               op == GPIO_V2_LINE_GET_VALUES_IOCTL ||
               (op == GPIO_V2_GET_LINE_IOCTL && kind == GPIO4));
    else assert(access("/run/omc-wing-fpga.json", F_OK) != 0);
    if (op == GPIO_V2_GET_LINEINFO_IOCTL) {
        struct gpio_v2_line_info *line = arg;
        if (kind == GPIO2 && line->offset == 17) strcpy(line->name, "T55_CRESET_N");
        if (kind == GPIO4 && line->offset == 26) strcpy(line->name, "T55_CDONE");
        if (kind == GPIO6 && line->offset == 3) strcpy(line->name, "WING_GPIO6_IO03");
    } else if (op == GPIO_V2_GET_LINE_IOCTL) {
        struct gpio_v2_line_request *line = arg;
        assert(line->num_lines == 1);
        int pin = line->fd = __real_open("/dev/null", O_RDWR | O_CLOEXEC);
        assert(pin >= 0 && (size_t)pin < sizeof kinds / sizeof kinds[0]);
        if (kind == GPIO2) {
            assert(line->offsets[0] == 17 && line->config.flags == GPIO_V2_LINE_FLAG_OUTPUT);
            assert(offline_set && !enabled);
            puts("CRESET asserted");
            kinds[pin] = CRESET;
        } else if (kind == GPIO6) {
            assert(line->offsets[0] == 3 && line->config.flags == GPIO_V2_LINE_FLAG_INPUT);
            kinds[pin] = GATE;
        } else {
            assert(kind == GPIO4 && line->offsets[0] == 26 && line->config.flags == GPIO_V2_LINE_FLAG_INPUT);
            kinds[pin] = CDONE;
        }
    } else if (op == GPIO_V2_LINE_SET_VALUES_IOCTL) {
        struct gpio_v2_line_values *v = arg;
        assert(kind == CRESET && v->mask == 1 && v->bits == 1);
        puts("CRESET released");
        released = true;
    } else if (op == GPIO_V2_LINE_GET_VALUES_IOCTL) {
        struct gpio_v2_line_values *v = arg;
        assert((kind == CDONE || kind == GATE) && v->mask == 1);
        if (kind == GATE) v->bits = env("GPIO6_IO03", 0);
        else v->bits = !fault("no-done") && (fault("stale-done") || getenv("PRELOADED") || trailer);
    } else if (op == SPIBONE_IOC_SET_STATE) {
        assert(kind == SS1 && *(uint32_t *)arg == SPIBONE_STATE_OFFLINE);
        offline_set = true;
        enabled = false;
        puts("SPIBone offline");
    } else if (op == SPIBONE_IOC_WING_ENABLE) {
        assert(kind == SS1 && offline_set && !enabled && !no_cs && image_size && offset == image_size && trailer);
        assert(*(uint32_t *)arg == strtoul(getenv("TEST_BUILD_ID"), NULL, 10));
        puts("SPIBone identity gate");
        if (fault("gate")) return -1;
        enabled = true;
    } else if (op == SPIBONE_IOC_GET_STATE) {
        assert(kind == SS1);
        *(uint32_t *)arg = enabled || getenv("PRELOADED") ? SPIBONE_STATE_ONLINE : SPIBONE_STATE_OFFLINE;
    } else if (op == SPIBONE_IOC_PEEK || op == SPIBONE_IOC_POKE) {
        assert(kind == SS1 && (enabled || getenv("PRELOADED")));
        struct spibone_wb_xfer *reg = arg;
        static bool started;
        if (!started) {
            started = true;
            reset_reg = env("PRIOR_RESET", 15);
            io_bits = env("PRIOR_IO", 0);
            adda = env("PRIOR_ADDA", 0);
            ha = env("PRIOR_HA", 0);
        }
        if (op == SPIBONE_IOC_POKE && reg->addr == 0x1838) {
            adda = reg->val;
            printf("ADDA %x\n", adda);
        } else if (op == SPIBONE_IOC_POKE && reg->addr == 0x183c) {
            assert(!(adda & 0x100));
            if (!(ha & 8) && (reg->val & 8)) assert(full_shift);
            ha = reg->val;
            full_shift = false;
            printf("HA %x\n", ha);
        } else if (op == SPIBONE_IOC_POKE && reg->addr == 0x1820) {
            /* Clear at once, then one release per write in stock order with 20 ms gaps. */
            unsigned added = reg->val & ~io_bits;
            assert(reg->val <= 7 && reset_reg == 15 && !(added & (added - 1)));
            assert(!(reg->val & 1) || (reg->val & 4));
            if (added == 4) l5_at = now();
            if (added == 1) {
                assert(l5_at >= 0 && now() - l5_at >= 0.020);
                w9_at = now();
            }
            if (added == 2 && (reg->val & 1)) assert(w9_at < 0 || now() - w9_at >= 0.020);
            io_bits = reg->val;
            printf("IO enable %u\n", io_bits);
        } else if (op == SPIBONE_IOC_POKE && reg->addr == 0x1834) {
            /* MDC/MDIO bit-bang: sample MDIO on each MDC rising edge, as a PHY does. */
            assert(reg->val <= 3 && (io_bits & 5) == 5);
            if ((reg->val & 1) && !(mdio_bits & 1)) {
                assert((reg->val & 2) == (mdio_bits & 2)); /* Data set up before the edge. */
                mdio_frame = mdio_frame << 1 | (reg->val >> 1);
                if (++mdio_count % 64 == 0) printf("MDIO frame %016llx\n", (unsigned long long)mdio_frame);
            }
            mdio_bits = reg->val;
            if (!reg->val && mdio_count && mdio_count % 64 == 0) printf("MDIO idle after %u bits\n", mdio_count);
        } else if (op == SPIBONE_IOC_POKE) {
            assert(reg->addr == 0x1814);
            unsigned low = 15 ^ reg->val;
            if (pulsed_core && low == 1u << (pulsed_core - 1)) {
                assert(!held);
                puts("DSP reset re-asserted");
                held = true;
            } else if (low) {
                assert(reset_reg == 15 && !pulsed_core && (low == 1 || low == 2 || low == 4 || low == 8));
                pulsed_core = __builtin_ctz(low) + 1;
                pulse_low = true;
                pulse_at = now();
            } else {
                assert(pulse_low && !held && now() - pulse_at >= 0.002);
                pulse_low = false;
                pulse_at = now();
                printf("DSP%u reset pulsed\n", pulsed_core);
            }
            reset_reg = reg->val;
        } else {
            switch (reg->addr) {
            case 0x1800: reg->val = 0x57494e47; break;
            case 0x1804: reg->val = 0x20000; break;
            case 0x1808: reg->val = strtoul(getenv("TEST_BUILD_ID"), NULL, 10) ^ fault("wrong-build"); break;
            case 0x180c: reg->val = fault("old-caps") ? 0x7f : 0xff; break;
            case 0x1810: reg->val = !fault("not-ready"); break;
            case 0x1814: reg->val = pulse_low && !held && fault("bad-reset-readback") ? 15 : reset_reg; break;
            case 0x1818: reg->val = 0; break;
            case 0x181c: reg->val = fault("audio-active"); break;
            case 0x1820: reg->val = io_bits; break;
            case 0x1824: reg->val = counter(49152000, 0); break;
            case 0x1828: reg->val = counter(25000000, fault("slow-r2") ? 900 : 0); break;
            case 0x182c: reg->val = counter(50000000, fault("slow-rmii") ? -800 : 0); break;
            case 0x1830: reg->val = fault("no-bclk") ? 7 : counter(24576000, 0); break;
            case 0x1834: reg->val = mdio_bits; break;
            case 0x1838: reg->val = adda; break;
            case 0x183c: reg->val = ha; break;
            default: assert(!"unexpected WING CSR");
            }
        }
    } else if (op == SPI_IOC_WR_MODE32) {
        uint32_t mode = *(uint32_t *)arg;
        assert(kind == SS0 || kind == SS3);
        assert(mode == SPI_MODE_0 || (kind == SS0 && mode == SPI_NO_CS));
        if (kind == SS0) no_cs = mode == SPI_NO_CS;
    } else if (op == SPI_IOC_WR_BITS_PER_WORD) {
        assert((kind == SS0 || kind == SS3) && *(uint8_t *)arg == 8);
    } else if (op == SPI_IOC_WR_MAX_SPEED_HZ) {
        assert((kind == SS0 || kind == SS3) && *(uint32_t *)arg == (kind == SS3 ? 1875000u : 2000000u));
    } else if (op == SPI_IOC_MESSAGE(1)) {
        struct spi_ioc_transfer *x = arg;
        const uint8_t *tx = (const uint8_t *)(uintptr_t)x->tx_buf;
        uint8_t *rx = (uint8_t *)(uintptr_t)x->rx_buf;
        if (kind == SS3) {
            assert(adda == 0x6001040 && !rx && !x->cs_change && x->bits_per_word == 8 && x->speed_hz == 1875000);
            printf("SS3 %02x ", ha);
            for (unsigned i = 0; i < x->len; i++) printf("%02x", tx[i]);
            puts("");
            if (++ss3_frames == env("SHORT_FRAME", 0)) return x->len - 1;
            if (fault("ss3-error")) return -1;
            full_shift = ha == 0x14 && x->len == 27;
            return x->len;
        }
        assert(kind == SS0 && x->bits_per_word == 8 && !x->cs_change);
        assert(x->speed_hz == (rx ? 10000 : 2000000));
        if (kind == SS0 && no_cs && image_size && offset == image_size) {
            /* Exactly one 16-byte 0xFF trailer after the complete image, as stock. */
            assert(!trailer && !rx && x->len == 16);
            for (unsigned i = 0; i < 16; ++i) assert(tx[i] == 0xff);
            trailer = true;
            puts("16-byte 0xFF trailer");
        } else if (kind == SS0 && no_cs) {
            assert(released && !rx && x->len <= 1024);
            if (!reference) {
                puts("passive transfer started");
                reference = __real_fopen("/usr/share/wing-t55/wing-fpga.hex.bin", "rb");
                assert(reference && !fseek(reference, 0, SEEK_END));
                image_size = ftell(reference);
                rewind(reference);
            }
            for (unsigned i = 0; i < x->len; ++i) assert(fgetc(reference) == tx[i]);
            if (fault("short-fpga")) return x->len - 1;
            offset += x->len;
            if (offset == image_size) puts("full FPGA from byte zero");
        } else if (rx) {
            assert(booted_core && tx[0] == booted_core && x->len == 73);
            uint8_t expected[40];
            decode(getenv("WDSP_REQUEST"), expected, sizeof expected);
            assert(!memcmp(tx + 1, expected, sizeof expected));
            for (size_t i = 41; i < x->len; ++i) assert(!tx[i]);
            // First or last legal reply position; the rest of RX is zero.
            uint8_t *reply = rx + (tx[0] == 4 ? 49 : 41);
            decode(getenv("WDSP_REPLY"), reply, 24);
            if (fault("bad-crc")) reply[23] ^= 1;
            if (fault("short-reply")) return x->len - 1;
        } else {
            assert(kind == SS0 && !rx && tx[0] >= 1 && tx[0] <= 4);
            assert(!booted_core && pulsed_core == tx[0] && !pulse_low && reset_reg == 15);
            assert(now() - pulse_at >= 0.002); /* Stock: 2 ms from reset release to the transfer. */
            char filename[] = "/usr/share/wing-t55/dsp1.ldr";
            filename[sizeof filename - 6] = '0' + tx[0];
            FILE *ldr = __real_fopen(filename, "rb");
            assert(ldr);
            for (unsigned i = 1; i < x->len; ++i) assert(fgetc(ldr) == tx[i]);
            assert(fgetc(ldr) == EOF && !ferror(ldr));
            fclose(ldr);
            printf("one full SS0 message for DSP%u\n", tx[0]);
            if (fault("short-dsp")) return x->len - 1;
            booted_core = tx[0];
        }
        return x->len;
    } else assert(!"unexpected ioctl");
    return 0;
}
