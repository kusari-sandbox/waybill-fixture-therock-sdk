/* The lightest static use of libcrypto: one SHA-256 of one buffer. */
#include <stdio.h>
#include <string.h>
#include <openssl/sha.h>
int main(void) {
    const char *in = "waybill-fixture-static-sha256";
    unsigned char md[SHA256_DIGEST_LENGTH];
    if (!SHA256((const unsigned char *)in, strlen(in), md)) return 1;
    for (int i = 0; i < SHA256_DIGEST_LENGTH; i++) printf("%02x", md[i]);
    printf("\n");
    return 0;
}
