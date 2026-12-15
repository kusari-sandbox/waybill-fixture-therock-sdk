/* A typical static TLS client setup with OpenSSL's libssl: no connection made. */
#include <stdio.h>
#include <openssl/ssl.h>
#include <openssl/err.h>
int main(void) {
    if (OPENSSL_init_ssl(0, NULL) != 1) return 1;
    SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx) { printf("%lu\n", ERR_get_error()); return 1; }
    SSL *ssl = SSL_new(ctx);
    printf("%s\n", ssl ? "waybill-fixture-static-tls" : "no ssl");
    SSL_free(ssl);
    SSL_CTX_free(ctx);
    return 0;
}
