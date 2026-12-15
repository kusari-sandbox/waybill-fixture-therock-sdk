#!/bin/sh
# Owning package per file, from apk itself: path<TAB>package<TAB>version.
set -eu
apk info -v 2>/dev/null | sort | while read -r pv; do
  n=$(printf '%s' "$pv" | sed -E 's/-[0-9][^-]*-r[0-9]+$//')
  v=${pv#"$n"-}
  apk info -qL "$n" 2>/dev/null | sed -n "s|^\(.\+\)\$|\1\t$n\t$v|p"
done
