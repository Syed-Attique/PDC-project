/* repro_main.c — run the target once on a file. Used to reproduce/triage crashes:
 *     ./build/fzimg_repro path/to/input
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size);

int main(int argc, char **argv) {
    if (argc != 2) { fprintf(stderr, "usage: %s <input-file>\n", argv[0]); return 2; }
    FILE *f = fopen(argv[1], "rb");
    if (!f) { perror("fopen"); return 2; }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *buf = malloc(n > 0 ? n : 1);
    if (fread(buf, 1, n, f) != (size_t)n) { perror("fread"); return 2; }
    fclose(f);
    LLVMFuzzerTestOneInput(buf, n);
    printf("ok: no crash (%ld bytes)\n", n);
    free(buf);
    return 0;
}
