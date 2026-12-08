"""waybill spec 1706 census (#1896): test and benchmark programs recognised
by what is inside them.

    python3 -I -B test_runners.py evidence <tree> <label> <out.json> [--cdx <doc>] [--label-rules <rules>]
    python3 -I -B test_runners.py candidates <contents.gz>... --out <candidates.json>

`evidence` lists every ELF file under <tree> with, per framework, the runner
evidence found (imported, defined in .dynsym, defined in .symtab, framework
strings), whether it is a program or a library, what in the tree links it,
whether it keeps a .symtab, and a ground-truth label from provenance only:
  - <label> is the tree's default: `product` for a control tree, `unknown`
    otherwise;
  - --label-rules adds provenance labels: `installed-tests` (a file under
    `/installed-tests/`), `package-tests` (the tree is a `*-tests` package);
  - with --cdx, a file spec 1533's declarations test-scope is labelled
    `test`. What waybill scoped, by any rule, is recorded separately in
    `waybill-scope`, so the label never comes from the rule under measure.
Labels only measure rules. Never used as evidence.

`candidates` reads Debian/Ubuntu `Contents-<arch>.gz` indexes and lists
packages shipping files under `/installed-tests/` or named `*-tests`.

Files are read, never executed. Pure Python: ELF64 little-endian only (the
census's targets are x86_64); other files are counted and skipped.
"""

import collections
import gzip
import json
import os
import re
import struct
import sys

# Research R2: candidate runner evidence per framework. Mangled-name prefixes
# (C++) or exact names (C). Kind: test or benchmark.
FRAMEWORKS = {
    # framework: (kind, runner symbols, init or helper symbols). A runner is
    # what runs the tests; an init function can be called by a product (a
    # GTK build tool imports g_test_*: census-1706 run 48065391254).
    "googletest": ("test", [b"_ZN7testing8UnitTest3RunEv"], [b"_ZN7testing14InitGoogleTest", b"_ZN7testing8internal17InitGoogleTestImpl"]),
    "google-benchmark": ("benchmark", [b"_ZN9benchmark22RunSpecifiedBenchmarks"], [b"_ZN9benchmark10Initialize"]),
    "catch2": ("test", [b"_ZN5Catch7Session3run"], [b"_ZN5Catch7SessionC"]),
    "doctest": ("test", [b"_ZN7doctest7Context3run"], [b"_ZN7doctest7ContextC"]),
    "boost-test": ("test", [b"_ZN5boost9unit_test14unit_test_main"], []),
    "cmocka": ("test", [b"_cmocka_run_group_tests"], []),
    "unity": ("test", [b"UnityEnd"], [b"UnityBegin"]),
    "glib-test": ("test", [b"g_test_run"], [b"g_test_init"]),
    "check": ("test", [b"srunner_run_all"], []),
    "cppunit": ("test", [b"_ZN7CppUnit10TextRunner3run", b"_ZN7CppUnit8TestRunner3run"], []),
}
# Strings a framework's own `main` prints.
MAIN_STRINGS = {
    "googletest": [b"Running main() from "],
}
# Candidate strings a framework compiles into every program that uses it
# (flag help, version banners): upstream text, independent of the builder.
# Whether each appears, and only where the framework runs, is measured.
FRAMEWORK_STRINGS = {
    "googletest": [b"This program contains tests written using Google Test"],
    "google-benchmark": [b"benchmark_list_tests"],
    "catch2": [b"Catch2 v"],
    "doctest": [b"[doctest] doctest version is"],
    "boost-test": [b"Boost.Test"],
}


def exact_or_prefix(name, pats):
    for p in pats:
        if name == p or (p.startswith(b"_Z") and name.startswith(p)):
            return True
    return False


class Elf:
    """Minimal ELF64 LE reader: type, interpreter, needed, soname, symbols."""

    def __init__(self, data):
        self.ok = len(data) > 64 and data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1
        if not self.ok:
            return
        self.d = data
        (self.e_type, self.machine) = struct.unpack_from("<HH", data, 16)
        e_phoff, e_shoff = struct.unpack_from("<QQ", data, 32)
        e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHHHH", data, 54)
        self.interp = False
        dyn_off = dyn_size = None
        for i in range(e_phnum):
            o = e_phoff + i * e_phentsize
            if o + 56 > len(data):
                break
            p_type, _, p_offset, _, _, p_filesz = struct.unpack_from("<IIQQQQ", data, o)
            if p_type == 3:
                self.interp = True
            if p_type == 2:
                dyn_off, dyn_size = p_offset, p_filesz
        self.sections = []
        for i in range(e_shnum):
            o = e_shoff + i * e_shentsize
            if o + 64 > len(data):
                break
            sh_name, sh_type, _, _, sh_offset, sh_size, sh_link, _, _, sh_entsize = struct.unpack_from("<IIQQQQIIQQ", data, o)
            self.sections.append((sh_name, sh_type, sh_offset, sh_size, sh_link, sh_entsize))
        names = {}
        if e_shstrndx < len(self.sections):
            so = self.sections[e_shstrndx][2]
            for i, s in enumerate(self.sections):
                names[i] = self._str(so, s[0])
        self.has_symtab = any(s[1] == 2 for s in self.sections)
        self.symbols = {"dynsym": [], "symtab": []}  # (name, defined)
        for s in self.sections:
            if s[1] in (2, 11) and s[5]:
                table = "symtab" if s[1] == 2 else "dynsym"
                if s[4] >= len(self.sections):
                    continue
                stroff = self.sections[s[4]][2]
                for k in range(s[3] // s[5]):
                    o = s[2] + k * s[5]
                    if o + 24 > len(data):
                        break
                    st_name, st_info, _, st_shndx = struct.unpack_from("<IBBH", data, o)
                    if not st_name:
                        continue
                    self.symbols[table].append((self._str(stroff, st_name), st_shndx != 0, st_info >> 4))
        self.needed, self.soname = [], None
        dynstr = next((self.sections[s[4]][2] for s in self.sections if s[1] == 6 and s[4] < len(self.sections)), None)
        if dyn_off is not None and dynstr is not None:
            for k in range(dyn_size // 16):
                o = dyn_off + k * 16
                if o + 16 > len(data):
                    break
                tag, val = struct.unpack_from("<qQ", data, o)
                if tag == 0:
                    break
                if tag == 1:
                    self.needed.append(self._str(dynstr, val).decode("utf-8", "replace"))
                if tag == 14:
                    self.soname = self._str(dynstr, val).decode("utf-8", "replace")

    def _str(self, base, off):
        end = self.d.find(b"\0", base + off)
        return self.d[base + off:end] if end >= 0 else b""


def evidence_of(elf, data):
    out = {}
    for fw, (_, runner, init) in FRAMEWORKS.items():
        how = set()
        for table, syms in elf.symbols.items():
            for name, defined, bind in syms:
                for role, pats in (("runner", runner), ("init", init)):
                    if not exact_or_prefix(name, pats):
                        continue
                    if not defined and table == "dynsym":
                        how.add(f"imported-{role}")
                    elif defined and table == "dynsym":
                        how.add(f"defined-dynsym-{role}")
                    elif defined:
                        how.add(f"symtab-{role}")
        if any(s in data for s in MAIN_STRINGS.get(fw, [])):
            how.add("framework-main-string")
        if any(s in data for s in FRAMEWORK_STRINGS.get(fw, [])):
            how.add("framework-string")
        if how:
            out[fw] = sorted(how)
    return out


def walk_tree(tree):
    for d, _, fs in os.walk(tree):
        for f in fs:
            p = os.path.join(d, f)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            yield p


# Spec 1533's declaration rules: the only waybill derivations used as labels.
DECLARATION_DERIVATIONS = {"ctest-declaration", "ctest-discovery-script", "exported-targets-test-package", "test-directory"}


def cdx_scoped(cdx_path, tree):
    """file path -> (scope derivation) for files waybill test-scopes."""
    if not cdx_path:
        return {}
    doc = json.load(open(cdx_path))
    out = {}

    def walk(cs):
        for c in cs:
            yield c
            yield from walk(c.get("components", []))
    for c in walk(doc.get("components", [])):
        props = {p["name"]: p["value"] for p in c.get("properties", [])}
        if c.get("scope") == "excluded" and props.get("waybill:lifecycle-scope") == "test":
            for o in c.get("evidence", {}).get("occurrences", []):
                out[o["location"]] = props.get("waybill:lifecycle-scope-derivation")
    return out


def evidence(tree, default_label, out_path, cdx=None, rules=""):
    rules = set(filter(None, rules.split(",")))
    scoped = cdx_scoped(cdx, tree)
    files = []
    linked_by = collections.defaultdict(set)
    sonames = {}
    skipped = collections.Counter()
    for p in walk_tree(tree):
        try:
            with open(p, "rb") as h:
                if h.read(4) != b"\x7fELF":
                    continue
                h.seek(0)
                data = h.read()
        except OSError:
            skipped["unreadable"] += 1
            continue
        elf = Elf(data)
        if not elf.ok:
            skipped["not-elf64-le"] += 1
            continue
        rel = os.path.relpath(p, tree)
        kind = "program" if elf.interp or elf.e_type == 2 else ("library" if elf.e_type == 3 else "other")
        if elf.soname:
            sonames[elf.soname] = rel
        for n in elf.needed:
            linked_by[n].add(rel)
        label, source = default_label, "tree"
        if scoped.get(rel) in DECLARATION_DERIVATIONS:
            label, source = "test", f"waybill:{scoped[rel]}"
        elif "installed-tests" in rules and "/installed-tests/" in "/" + rel:
            label, source = "test", "installed-tests"
        elif "package-tests" in rules:
            label, source = "test", "package-tests"
        files.append({"path": rel, "kind": kind, "symtab": elf.has_symtab, "soname": elf.soname,
                      "evidence": evidence_of(elf, data), "label": label, "label-source": source,
                      "waybill-scope": scoped.get(rel, False) if cdx else None})
    for f in files:
        f["linked-by"] = sorted(linked_by.get(f["soname"], set())) if f["soname"] else []
    summary = collections.Counter()
    per_fw = collections.defaultdict(collections.Counter)
    for f in files:
        summary[f"{f['kind']}"] += 1
        summary[f"label:{f['label']}"] += 1
        if f["evidence"]:
            summary[f"{f['kind']}-with-evidence"] += 1
            for fw, how in f["evidence"].items():
                per_fw[fw][f"{f['kind']}:{f['label']}"] += 1
                if f["waybill-scope"]:
                    per_fw[fw][f"waybill-scoped:{f['waybill-scope']}"] += 1
                for h in how:
                    per_fw[fw][f"how:{h}"] += 1
    report = {"tree": tree, "files": len(files), "summary": dict(sorted(summary.items())),
              "per-framework": {k: dict(sorted(v.items())) for k, v in sorted(per_fw.items())},
              "skipped": dict(skipped),
              "detail": [f for f in files if f["evidence"] or f["label"] != default_label or f["waybill-scope"]]}
    json.dump(report, open(out_path, "w"), indent=1, sort_keys=True)
    short = {k: v for k, v in report.items() if k != "detail"}
    short["detail-sample"] = report["detail"][:25]
    print("```json\n" + json.dumps(short, indent=1, sort_keys=True) + "\n```")


def candidates(contents, out_path):
    pkgs = collections.defaultdict(lambda: {"installed-tests": 0, "files": 0, "sources": set()})
    for path in contents:
        src = os.path.basename(path)
        with gzip.open(path, "rt", errors="replace") as h:
            for line in h:
                parts = line.rstrip("\n").rsplit(None, 1)
                if len(parts) != 2:
                    continue
                fpath, locs = parts
                for loc in locs.split(","):
                    pkg = loc.rsplit("/", 1)[-1]
                    hit_dir = "/installed-tests/" in "/" + fpath
                    if hit_dir or pkg.endswith("-tests"):
                        e = pkgs[pkg]
                        e["files"] += 1
                        e["installed-tests"] += 1 if hit_dir else 0
                        e["sources"].add(src)
    out = sorted(({"package": k, "files": v["files"], "installed-tests": v["installed-tests"], "sources": sorted(v["sources"])}
                  for k, v in pkgs.items()), key=lambda x: (-x["files"], x["package"]))
    json.dump(out, open(out_path, "w"), indent=1)
    print(f"{len(out)} candidate packages")
    for x in out[:60]:
        print(f"  {x['package']:45} files={x['files']:5} installed-tests={x['installed-tests']:5} {','.join(x['sources'])}")


def main():
    cmd = sys.argv[1]
    if cmd == "evidence":
        args = sys.argv[2:]
        cdx = rules = None
        if "--cdx" in args:
            i = args.index("--cdx"); cdx = args[i + 1]; del args[i:i + 2]
        if "--label-rules" in args:
            i = args.index("--label-rules"); rules = args[i + 1]; del args[i:i + 2]
        evidence(args[0], args[1], args[2], cdx, rules or "")
    elif cmd == "candidates":
        args = sys.argv[2:]
        i = args.index("--out")
        candidates(args[:i], args[i + 1])
    else:
        sys.exit(f"unknown command {cmd}")


if __name__ == "__main__":
    main()
