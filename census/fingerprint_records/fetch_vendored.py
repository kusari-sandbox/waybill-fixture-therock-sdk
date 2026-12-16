"""Fetch builds that vendor BoringSSL, as census roots (waybill-fingerprints#5).

Usage:
    python3 -I -B fetch_vendored.py --platform linux|darwin|win32 --dest <dir> \
        --out <out-dir> [--grpcio <version> ...] [--electron <version>=<zip sha256>]

Each source becomes one root under `--dest`, with an owners listing
`<out-dir>/owners-<label>.tsv` (`path<TAB>package<TAB>version`):
- `grpcio-<version>`: Python's `grpcio` wheel for CPython 3.9 on this
  platform, downloaded by pip itself. The version is the wheel's own
  `METADATA`, and the owned paths are its `RECORD`.
- `electron-<version>`: Electron's release archive, checked against the
  SHA-256 given (from the release's `SHASUMS256.txt`). The version is the
  archive's own `version` file.

On macOS a fat Mach-O is thinned to arm64 with `lipo`, because the census
probe reads thin files only.

Prints one `<label>=<path>` per root, and appends each archive's SHA-256 to
`<out-dir>/inputs.txt`. Fails when a source cannot be fetched or checked.
"""

import argparse
import hashlib
import os
import subprocess
import sys
import urllib.request
import zipfile

WHEEL_PLATFORMS = {
    "linux": ["manylinux2014_x86_64", "manylinux_2_17_x86_64"],
    "darwin": ["macosx_11_0_universal2", "macosx_10_10_universal2", "macosx_10_9_universal2", "macosx_11_0_arm64"],
    "win32": ["win_amd64"],
}
ELECTRON_PLATFORMS = {"linux": "linux-x64", "darwin": "darwin-arm64", "win32": "win32-x64"}
FAT_MAGIC = {b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def thin(root):
    n = 0
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            p = os.path.join(dirpath, fn)
            if os.path.islink(p):
                continue
            with open(p, "rb") as f:
                if f.read(4) not in FAT_MAGIC:
                    continue
            r = subprocess.run(["lipo", p, "-thin", "arm64", "-output", p + ".thin"], capture_output=True, text=True)
            # A Java class file shares the fat magic; lipo refuses it.
            if r.returncode == 0:
                os.replace(p + ".thin", p)
                n += 1
    return n


def write_owners(path, rels, package, version):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for rel in sorted(rels):
            f.write(f"{rel}\t{package}\t{version}\n")


def grpcio(version, platform, dest, out):
    dl = os.path.join(dest, "downloads", f"grpcio-{version}")
    os.makedirs(dl, exist_ok=True)
    argv = [sys.executable, "-I", "-m", "pip", "download", f"grpcio=={version}", "--no-deps",
            "--only-binary=:all:", "--python-version", "3.9", "--implementation", "cp", "--abi", "cp39",
            "--disable-pip-version-check", "-q", "-d", dl]
    for p in WHEEL_PLATFORMS[platform]:
        argv += ["--platform", p]
    subprocess.run(argv, check=True)
    wheels = [f for f in os.listdir(dl) if f.endswith(".whl")]
    if len(wheels) != 1:
        raise SystemExit(f"FAIL: grpcio {version}: expected one wheel, got {wheels}")
    wheel = os.path.join(dl, wheels[0])
    label = f"grpcio-{version}"
    root = os.path.join(dest, label)
    with zipfile.ZipFile(wheel) as z:
        z.extractall(root)
        names = z.namelist()
    info = [n for n in names if n.endswith(".dist-info/METADATA")]
    meta = open(os.path.join(root, info[0]), encoding="utf-8", errors="replace").read().splitlines()
    got = next(l.split(":", 1)[1].strip() for l in meta if l.startswith("Version:"))
    record = os.path.join(root, info[0][: -len("METADATA")] + "RECORD")
    rels = [l.split(",", 1)[0] for l in open(record, encoding="utf-8") if l.strip()]
    write_owners(os.path.join(out, f"owners-{label}.tsv"), rels, "grpcio", got)
    return label, root, f"{sha256_file(wheel)}  {wheels[0]} (METADATA Version {got})"


def electron(spec, platform, dest, out):
    version, _, want = spec.partition("=")
    name = f"electron-v{version}-{ELECTRON_PLATFORMS[platform]}.zip"
    dl = os.path.join(dest, "downloads")
    os.makedirs(dl, exist_ok=True)
    archive = os.path.join(dl, name)
    urllib.request.urlretrieve(f"https://github.com/electron/electron/releases/download/v{version}/{name}", archive)
    got = sha256_file(archive)
    if got != want:
        raise SystemExit(f"FAIL: {name}: sha256 {got}, expected {want}")
    label = f"electron-{version}"
    root = os.path.join(dest, label)
    with zipfile.ZipFile(archive) as z:
        z.extractall(root)
        rels = [n for n in z.namelist() if not n.endswith("/")]
    inside = open(os.path.join(root, "version"), encoding="utf-8").read().strip().lstrip("v")
    write_owners(os.path.join(out, f"owners-{label}.tsv"), rels, "electron", inside)
    return label, root, f"{got}  {name} (version file {inside})"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", required=True, choices=sorted(WHEEL_PLATFORMS))
    ap.add_argument("--dest", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--grpcio", action="append", default=[])
    ap.add_argument("--electron", action="append", default=[])
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    got = [grpcio(v, a.platform, a.dest, a.out) for v in a.grpcio]
    got += [electron(s, a.platform, a.dest, a.out) for s in a.electron]
    with open(os.path.join(a.out, "inputs.txt"), "a", encoding="utf-8", newline="\n") as f:
        for label, root, line in got:
            thinned = thin(root) if a.platform == "darwin" else 0
            f.write(f"{label} {line}" + (f" thinned={thinned}" if thinned else "") + "\n")
            print(f"{label}={root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
