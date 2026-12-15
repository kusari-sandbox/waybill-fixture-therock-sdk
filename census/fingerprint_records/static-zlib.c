/* A typical static user of zlib: compress and uncompress one buffer. */
#include <stdio.h>
#include <string.h>
#include <zlib.h>
int main(void) {
    const char *in = "waybill-fixture-static-zlib";
    unsigned char packed[128], out[128];
    uLongf n = sizeof packed, m = sizeof out;
    if (compress(packed, &n, (const Bytef *)in, strlen(in) + 1) != Z_OK) return 1;
    if (uncompress(out, &m, packed, n) != Z_OK) return 1;
    printf("%s %lu\n", out, crc32(0L, out, (uInt)m));
    return 0;
}
