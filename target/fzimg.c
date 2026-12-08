/*
 * fzimg.c — a deliberately buggy parser for a toy image format called "FZIMG".
 *
 * This is our fuzzing TARGET. It plays the role libpng would play in the
 * proposal: a binary-format parser with planted memory bugs at increasing depth,
 * so we can measure how fast (and whether) the fuzzer finds each one.
 *
 * Entry point uses the standard libFuzzer harness signature:
 *     int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size);
 * so it works with our MPI fuzzer, with libFuzzer, and with LibAFL unchanged.
 *
 * ---------------------------------------------------------------------------
 * FILE FORMAT
 *   offset 0 : "FZIMG"              (5-byte magic)
 *   offset 5 : version              (1 byte: 1 or 2)
 *   then a sequence of chunks:
 *       type[4] | len (u16, little-endian) | body[len] | checksum (u8, v2 only)
 *   checksum (v2) = sum of body bytes mod 256
 *
 *   HEAD : width u16, height u16       (1..64 each)  -> allocates pixel buffer
 *   PALT : 1..16 RGB triples (len % 3 == 0)        -> allocates palette
 *   DATA : v1 = raw palette index per pixel
 *          v2 = RLE pairs (count, index)
 *   TEXT : "key\0value"
 *   END! : end of image, computes a pixel checksum
 *
 * ---------------------------------------------------------------------------
 * PLANTED BUGS (difficulty increases)
 *   BUG 1  [easy]    TEXT key longer than 15 bytes -> stack-buffer-overflow
 *   BUG 2  [medium]  v1 DATA index >= palette size  -> heap-buffer-overflow READ
 *   BUG 3  [hard]    v2 RLE run past end of image   -> heap-buffer-overflow WRITE
 *                    (fuzzer must also fix up the checksum byte)
 *   BUG 4  [deepest] TEXT key "dbg" + value DE AD BE EF frees the pixel buffer,
 *                    END! then reads it            -> heap-use-after-free
 *                    (7 exact bytes; each byte is its own branch, so coverage
 *                     feedback gives the fuzzer a step-by-step gradient)
 */
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    uint8_t  version;
    uint16_t width, height;
    uint8_t *palette;      /* pal_count * 3 bytes */
    uint8_t  pal_count;
    uint8_t *pixels;       /* npixels * 3 bytes (RGB) */
    size_t   npixels;
} image_t;

/* volatile sink: stops the compiler from merging our byte-by-byte checks
 * into one big compare (which would hide the coverage gradient). */
static volatile int g_sink;

static uint16_t rd16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }

static uint8_t checksum(const uint8_t *p, size_t n) {
    uint8_t s = 0;
    for (size_t i = 0; i < n; i++) s += p[i];
    return s;
}

static void handle_head(image_t *img, const uint8_t *b, size_t len) {
    if (len < 4) return;
    uint16_t w = rd16(b), h = rd16(b + 2);
    if (w == 0 || h == 0 || w > 64 || h > 64) return;
    free(img->pixels);
    img->width = w;
    img->height = h;
    img->npixels = (size_t)w * h;
    img->pixels = calloc(img->npixels, 3);
}

static void handle_palt(image_t *img, const uint8_t *b, size_t len) {
    if (len == 0 || len % 3 != 0 || len / 3 > 16) return;
    free(img->palette);
    img->pal_count = (uint8_t)(len / 3);
    img->palette = malloc(len);
    memcpy(img->palette, b, len);
}

static void handle_data_v1(image_t *img, const uint8_t *b, size_t len) {
    if (!img->pixels || !img->palette) return;
    for (size_t i = 0; i < len && i < img->npixels; i++) {
        uint8_t idx = b[i];
        if (idx >= 16) continue;            /* BUG 2: should be idx >= pal_count */
        memcpy(img->pixels + i * 3, img->palette + idx * 3, 3);
    }
}

static void handle_data_v2(image_t *img, const uint8_t *b, size_t len) {
    if (!img->pixels || !img->palette) return;
    size_t out = 0;
    for (size_t i = 0; i + 1 < len; i += 2) {
        uint8_t count = b[i], idx = b[i + 1];
        if (idx >= img->pal_count) continue;
        if (out >= img->npixels) break;     /* BUG 3: checks the run's start,  */
        for (uint8_t k = 0; k < count; k++) /*        not out + count          */
            memcpy(img->pixels + (out + k) * 3, img->palette + idx * 3, 3);
        out += count;
    }
}

static void handle_text(image_t *img, const uint8_t *b, size_t len) {
    char key[16];
    size_t i;
    for (i = 0; i < len && b[i]; i++)       /* BUG 1: no bound on key[16] */
        key[i] = (char)b[i];
    key[i] = '\0';

    const uint8_t *val = b + i + 1;
    size_t vlen = (i + 1 < len) ? len - i - 1 : 0;

    /* BUG 4: hidden debug command, gated byte-by-byte */
    if (key[0] == 'd') { g_sink = 1;
     if (key[1] == 'b') { g_sink = 2;
      if (key[2] == 'g') { g_sink = 3;
       if (key[3] == '\0' && vlen >= 4) { g_sink = 4;
        if (val[0] == 0xDE) { g_sink = 5;
         if (val[1] == 0xAD) { g_sink = 6;
          if (val[2] == 0xBE) { g_sink = 7;
           if (val[3] == 0xEF) { g_sink = 8;
               free(img->pixels);         /* freed but not set to NULL */
           }}}}}}}}
}

static void handle_end(image_t *img) {
    if (!img->pixels) return;
    g_sink = checksum(img->pixels, img->npixels * 3);   /* UAF if BUG 4 fired */
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    if (size < 6 || memcmp(data, "FZIMG", 5) != 0) return 0;

    image_t img = {0};
    img.version = data[5];
    if (img.version != 1 && img.version != 2) return 0;

    size_t pos = 6;
    while (pos + 6 <= size) {
        const uint8_t *type = data + pos;
        uint16_t len = rd16(data + pos + 4);
        pos += 6;

        size_t need = (size_t)len + (img.version == 2 ? 1 : 0);
        if (pos + need > size) break;
        const uint8_t *body = data + pos;
        if (img.version == 2 && checksum(body, len) != body[len]) break;
        pos += need;

        if      (!memcmp(type, "HEAD", 4)) handle_head(&img, body, len);
        else if (!memcmp(type, "PALT", 4)) handle_palt(&img, body, len);
        else if (!memcmp(type, "DATA", 4)) {
            if (img.version == 1) handle_data_v1(&img, body, len);
            else                  handle_data_v2(&img, body, len);
        }
        else if (!memcmp(type, "TEXT", 4)) handle_text(&img, body, len);
        else if (!memcmp(type, "END!", 4)) { handle_end(&img); break; }
    }

    free(img.pixels);
    free(img.palette);
    return 0;
}
