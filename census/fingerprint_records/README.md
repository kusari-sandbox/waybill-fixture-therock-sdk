# census-1963 helpers (waybill spec 1963, #1832)

- `owners-apk.sh`, `owners-dpkg.sh`: each file's owning package and version,
  from the package manager's own database, as `path<TAB>package<TAB>version`.
  They are the census's ground truth for "which library is this file", and
  never derive it from the symbols under test.
- `static-zlib.c`, `static-tls.c`: two small programs, built statically on
  Alpine (musl) against zlib and OpenSSL, then also stripped. They are the
  positive control for statically linked and stripped code: how many of a
  record's symbols a typical static link keeps, and what is left once the
  binary is stripped.
