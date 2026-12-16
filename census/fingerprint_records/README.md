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
- `static-sha256.c`: the lightest static use of a fork's `libcrypto`, one
  SHA-256. With `static-tls.c` it gives the low end of a fork's own-symbol
  share in statically linked code (kusari-sandbox/waybill-fingerprints#5).
- `build-static.sh`: builds the controls inside an Alpine container, once per
  fork: OpenSSL and LibreSSL from Alpine's static packages, BoringSSL from a
  pinned upstream tag, which is also built as shared libraries. It checks the
  SHA-256 program's output against `sha256sum`.
- `fetch_vendored.py`: fetches builds that vendor BoringSSL, as census roots:
  Python's `grpcio` wheels through pip, and Electron's release archive
  checked against its published SHA-256.
