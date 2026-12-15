#!/bin/sh
# Owning package per file, from dpkg's own database: path<TAB>package<TAB>version.
# Usage: owners-dpkg.sh [<root>]   (default /; reads <root>/var/lib/dpkg)
set -eu
root=${1:-/}
admin="$root/var/lib/dpkg"
dpkg-query --admindir="$admin" -W -f='${binary:Package}\t${Version}\n' | sort > /tmp/owners-versions.$$
for l in "$admin"/info/*.list; do
  p=$(basename "$l" .list)
  v=$(awk -F'\t' -v p="$p" '$1==p || $1==p":amd64" {print $2; exit}' /tmp/owners-versions.$$)
  [ -n "$v" ] || v=$(awk -F'\t' -v p="${p%%:*}" '$1==p || $1 ~ "^"p":" {print $2; exit}' /tmp/owners-versions.$$)
  sed -n "s|^/\(.\+\)\$|\1\t${p%%:*}\t$v|p" "$l"
done
rm -f /tmp/owners-versions.$$
