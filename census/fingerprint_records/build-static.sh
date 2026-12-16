#!/bin/sh
# Static light-use controls for one fork, built inside an Alpine container.
# Usage: build-static.sh openssl|libressl|boringssl [<boringssl tag> <commit>]
# Reads /src/static-*.c, writes /out, and prints the owners listing
# (path<TAB>package<TAB>version) on stdout; everything else goes to stderr.
# The package column names the library, as the first census did; the version
# is apk's for the static package linked, or the pinned upstream tag for
# BoringSSL, which no Alpine package ships.
set -eu
fork=$1
exec 3>&1 1>&2
ver() { apk list --installed "$1" 2>/dev/null | sed -n "s/^$1-\([0-9][^ ]*\) .*/\1/p"; }
own() { for f in "$1"*; do printf '%s\t%s\t%s\n' "$f" "$2" "$3" >&3; done; }
stripped() { for f in "$@"; do cp "$f" "$f-stripped"; strip --strip-all "$f-stripped"; done; }
want=$(printf '%s' waybill-fixture-static-sha256 | sha256sum | cut -d' ' -f1)
check() {
  got=$("$1"); [ "$got" = "$want" ] || { echo "FAIL: $1 printed $got, sha256sum says $want"; exit 1; }
}
mkdir -p /out && cd /out
case "$fork" in
openssl)
  apk add -q --no-cache build-base zlib-dev zlib-static openssl-dev openssl-libs-static binutils >/dev/null
  mkdir -p shared
  gcc -O2 -static -o waybill-fixture-static-zlib /src/static-zlib.c -lz
  gcc -O2 -static -o waybill-fixture-static-tls /src/static-tls.c -lssl -lcrypto
  gcc -O2 -static -o waybill-fixture-static-sha256 /src/static-sha256.c -lcrypto
  cp /usr/lib/libcrypto.so.3 /usr/lib/libz.so.1.* shared/
  stripped waybill-fixture-static-zlib waybill-fixture-static-tls waybill-fixture-static-sha256 shared/*
  ./waybill-fixture-static-zlib; ./waybill-fixture-static-tls; check ./waybill-fixture-static-sha256
  own waybill-fixture-static-zlib zlib "$(ver zlib-static)"
  own waybill-fixture-static-tls openssl "$(ver openssl-libs-static)"
  own waybill-fixture-static-sha256 openssl "$(ver openssl-libs-static)"
  own shared/libcrypto libcrypto3 "$(ver libcrypto3)"
  own shared/libz zlib "$(ver zlib)"
  ;;
libressl)
  apk add -q --no-cache build-base libressl-dev binutils >/dev/null
  gcc -O2 -static -o waybill-fixture-static-tls /src/static-tls.c -lssl -lcrypto
  gcc -O2 -static -o waybill-fixture-static-sha256 /src/static-sha256.c -lcrypto
  stripped waybill-fixture-static-tls waybill-fixture-static-sha256
  ./waybill-fixture-static-tls; check ./waybill-fixture-static-sha256
  own waybill-fixture-static- libressl "$(ver libressl-dev)"
  ;;
boringssl)
  tag=$2; commit=$3
  apk add -q --no-cache build-base cmake samurai git linux-headers binutils >/dev/null
  git init -q /bssl && cd /bssl
  git fetch -q --depth 1 https://github.com/google/boringssl "$commit"
  git checkout -q FETCH_HEAD
  [ "$(git rev-parse HEAD)" = "$commit" ] || { echo "FAIL: fetched $(git rev-parse HEAD), not $commit"; exit 1; }
  cmake -S . -B /b-static -GNinja -DCMAKE_BUILD_TYPE=Release >/dev/null
  ninja -C /b-static crypto ssl >/dev/null
  cmake -S . -B /b-shared -GNinja -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=1 >/dev/null
  ninja -C /b-shared crypto ssl >/dev/null
  cd /out && mkdir -p shared
  # Older tags write each library into its own directory.
  lib() { if [ -f "$1/$3" ]; then echo "$1/$3"; else echo "$1/$2/$3"; fi; }
  a_crypto=$(lib /b-static crypto libcrypto.a); a_ssl=$(lib /b-static ssl libssl.a)
  cp "$(lib /b-shared crypto libcrypto.so)" "$(lib /b-shared ssl libssl.so)" shared/
  g++ -O2 -static -I/bssl/include -o waybill-fixture-static-tls -x c /src/static-tls.c -x none "$a_ssl" "$a_crypto" -lpthread
  g++ -O2 -static -I/bssl/include -o waybill-fixture-static-sha256 -x c /src/static-sha256.c -x none "$a_crypto" -lpthread
  stripped waybill-fixture-static-tls waybill-fixture-static-sha256
  ./waybill-fixture-static-tls; check ./waybill-fixture-static-sha256
  own waybill-fixture-static- boringssl "$tag"
  own shared/lib boringssl "$tag"
  ;;
*) echo "unknown fork $fork"; exit 2 ;;
esac
