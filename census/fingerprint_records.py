"""Census: what tells libraries apart inside binaries (waybill spec 1963, #1832).

Usage:
    python3 -I -B fingerprint_records.py --records records-1963.json \
        --expect elf|macho|pe [--expect ...] --root <label>=<dir> [--root ...] \
        [--owners <label>=<owners.tsv>] [--expect-candidates <label>] \
        [--keep-all <label>] [--keep-owner <regex>] [--keep-name <regex>] \
        --out <out.json> [--jobs N]

Reads every regular file under each root (symbolic links are not followed)
whose magic is ELF, thin Mach-O or PE, with the platform's own tools only. The
symbol readers are spec 1688's (`defined_symbols.py`, imported, not copied):
defined means not undefined, on ELF `.dynsym`, Mach-O external symbols and PE
exports. ELF `.symtab` is read separately, global and weak definitions only,
so statically linked code is visible. No waybill code is used.

Per file, for each of the records in `--records` (spec 1963 T002: 7 built-in,
15 bundled, 7 external fingerprints): how many of its symbols the file defines
in `.dynsym` (`dyn`) and in `.symtab` (`tab`), out of how many, kept when
either count is at least 2.

A file is a *candidate* when some record reaches half its `required` count on
either table. For candidates only, it also records:
- `defined`: the full sorted defined-symbol list (`.dynsym`, or `.symtab` when
  the file has no dynamic definitions), so symbol presence and absence can be
  compared across libraries;
- `tab_only`: when the file has both tables, the `.symtab` global and weak
  definitions `.dynsym` lacks, so the union the model counts (waybill spec
  1963, design note section 2) can be rebuilt;
- `sections`: section names;
- `soname` (ELF SONAME, Mach-O install name), `symbol_versions` (ELF
  `.gnu.version_d` definitions other than the base), `build_id` (ELF build ID,
  Mach-O LC_UUID, PE CodeView GUID; present only);
- `strings`: per banner prefix or text anchor of the 18 library entries, the
  printable strings that contain it: those with a digit within two characters
  after it (`versioned`, at most 8), and a count and up to 3 examples of the
  rest (`other`). A prefix whose entry has a `nul-only` boundary must begin
  its C string (the byte before is not printable, or is one space that is);
  an `anchored` prefix and a text anchor may sit anywhere, as spec 1643
  defines the two boundaries;
- `pe_exports`: for PE, exports in total and exports with a name.

`--keep-all <label>` treats every file of that root as a candidate, so a file
with no symbols left (a stripped control) is still listed with its facts.
`--keep-owner <regex>` does the same for every file whose owning package
(from `--owners`, or its Homebrew keg) matches, and `--keep-name <regex>` for
every file whose name matches, where no package database owns the files
(waybill-fingerprints#5: full lists for every file a fork package owns).
`kept_for` says which rule kept a file that no record did.

`--owners <label>=<tsv>` gives the owning package per root-relative path
(`path<TAB>package<TAB>version`), produced by the package manager itself; a
file under a Homebrew keg (`<formula>/<version>/...`) is owned by its keg.

Fails (exit 1) when an `--expect`ed format's tool is missing or no file of that
format was read, or an `--expect-candidates` root has no candidate, so a
silent zero cannot pass for "nothing found".
"""

import argparse
import concurrent.futures
import datetime
import hashlib
import importlib.util
import json
import mmap
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("defined_symbols", os.path.join(HERE, "defined_symbols.py"))
ds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ds)

SONAME = re.compile(r"\(SONAME\)\s+Library soname: \[([^\]]+)\]")
VERDEF = re.compile(r"Index:\s*(\d+)\s+Cnt:\s*\d+\s+Name:\s*(\S+)")
VERDEF_FLAGS = re.compile(r"Flags:\s*(\S+)")
BUILD_ID = re.compile(r"Build ID:\s*([0-9a-fA-F]+)")
ELF_SECTION = re.compile(r"^\s*\[\s*\d+\]\s+(\S+)\s+\S+")
PRINTABLE = re.compile(rb"[\x20-\x7e]*")
MAX_STRINGS = 8


def run(argv):
    return ds.run(argv)


def symtab_defined(path, tools):
    """Global and weak definitions in ELF `.symtab`, or an empty set."""
    code, out = run([tools["elf"], "--syms", "-W", path])
    if code != 0:
        return None
    found, table = set(), None
    for line in out.splitlines():
        if line.startswith("Symbol table "):
            table = ".symtab" if "'.symtab'" in line else ".dynsym"
            continue
        if table != ".symtab":
            continue
        m = ds.ELF_SYM.match(line)
        if not m:
            continue
        _type, bind, ndx, name = m.groups()
        name = name.split("@", 1)[0]
        if name and ndx != "UND" and bind in ("GLOBAL", "WEAK"):
            found.add(name)
    return found


def elf_facts(path, tools, sections):
    facts = {"sections": sections}
    _, out = run([tools["elf"], "-d", "-W", path])
    m = SONAME.search(out)
    facts["soname"] = m.group(1) if m else None
    _, out = run([tools["elf"], "-V", "-W", path])
    versions, in_d = [], False
    for line in out.splitlines():
        if "Version definition section" in line:
            in_d = True
            continue
        if in_d and ("Version needs section" in line or "Version symbols section" in line):
            in_d = False
        if in_d:
            m = VERDEF.search(line)
            f = VERDEF_FLAGS.search(line)
            if m and not (f and "BASE" in f.group(1)):
                versions.append(m.group(2))
    facts["symbol_versions"] = sorted(set(versions))
    _, out = run([tools["elf"], "-n", "-W", path])
    m = BUILD_ID.search(out)
    facts["build_id"] = m.group(1) if m else None
    return facts


def macho_facts(path):
    _, out = run(["otool", "-l", path])
    facts = {"soname": None, "symbol_versions": [], "build_id": None, "sections": []}
    lines = out.splitlines()
    for i, line in enumerate(lines):
        s = line.strip()
        if s == "cmd LC_ID_DYLIB":
            for nxt in lines[i + 1 : i + 4]:
                if nxt.strip().startswith("name "):
                    facts["soname"] = nxt.strip().split()[1]
        elif s == "cmd LC_UUID":
            for nxt in lines[i + 1 : i + 3]:
                if nxt.strip().startswith("uuid "):
                    facts["build_id"] = nxt.strip().split()[1]
        elif s.startswith("sectname "):
            facts["sections"].append(s.split()[1])
    facts["sections"] = sorted(set(facts["sections"]))
    return facts


def pe_facts(path, tools):
    _, out = run([tools["pe"], "--sections", "--coff-debug-directory", "--coff-exports", path])
    facts = {"soname": os.path.basename(path), "symbol_versions": [], "build_id": None, "sections": []}
    total = named = 0
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Name: ") and "(" in s:
            facts["sections"].append(s.split()[1])
        elif s.startswith("PDBGUID:") or s.startswith("PDBSignature:"):
            facts["build_id"] = s.split(":", 1)[1].strip()
        elif s == "Export {":
            total += 1
        elif s.startswith("Name: ") and "(" not in s:
            named += 1
    facts["sections"] = sorted(set(facts["sections"]))
    facts["pe_exports"] = {"total": total, "named": named}
    return facts


def strings_for(path, terms):
    found = {}
    try:
        with open(path, "rb") as f:
            if os.fstat(f.fileno()).st_size == 0:
                return found
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    except (OSError, ValueError):
        return found
    try:
        for term, nul_only in terms:
            t = term.encode()
            versioned, other, n_other, i = [], [], 0, 0
            while True:
                k = mm.find(t, i)
                if k < 0:
                    break
                i = k + len(t)
                # A banner begins its C string: the byte before is not
                # printable, or is one space that is (zlib's " deflate ").
                start = k
                if not nul_only:
                    while start > 0 and 0x20 <= mm[start - 1] <= 0x7E and k - start < 64:
                        start -= 1
                elif k > 0 and mm[k - 1] == 0x20 and (k == 1 or not 0x20 <= mm[k - 2] <= 0x7E):
                    start = k - 1
                elif k > 0 and 0x20 <= mm[k - 1] <= 0x7E:
                    continue
                m = PRINTABLE.match(mm, start)
                text = m.group(0)[:160].decode("ascii")
                after = text[text.index(term) + len(term):][:2]
                if any(c.isdigit() for c in after):
                    if text not in versioned and len(versioned) < MAX_STRINGS:
                        versioned.append(text)
                else:
                    n_other += 1
                    if text not in other and len(other) < 3:
                        other.append(text)
            if versioned or other:
                found[term] = {"versioned": versioned, "other": other, "other_count": n_other}
    finally:
        mm.close()
    return found


def owner_of(label, rel, owners):
    o = owners.get(label, {}).get(rel)
    if o:
        return {"package": o[0], "version": o[1], "from": "package"}
    parts = rel.split("/")
    # A root of the whole Cellar (`brew-cellar`), or of one keg (`brew-<formula>`).
    if label == "brew-cellar" and len(parts) >= 2:
        return {"package": parts[0], "version": parts[1], "from": "keg"}
    if label.startswith("brew-") and label != "brew-cellar" and parts:
        return {"package": label[len("brew-"):], "version": parts[0], "from": "keg"}
    return None


def probe(job):
    label, root, rel, fmt, tools, records, terms, owners, keep_all, keep_owner, keep_name = job
    path = os.path.join(root, rel)
    got = ds.symbols(fmt, path, tools)
    if got is None:
        return {"root": label, "path": rel, "format": fmt, "error": True}
    dyn = got[0]
    tab, sections = set(), None
    if fmt == "elf":
        _, out = run([tools["elf"], "-S", "-W", path])
        sections = [m.group(1) for m in map(ELF_SECTION.match, out.splitlines()) if m and m.group(1) != "NULL"]
        if ".symtab" in sections:
            t = symtab_defined(path, tools)
            tab = t if t is not None else set()
    counts, candidate = {}, False
    for r in records:
        key = f"{r['source']}:{r['slug']}"
        syms = set(r["symbols"])
        d, t = len(syms & dyn), len(syms & tab)
        if d >= 2 or t >= 2:
            counts[key] = {"dyn": d, "tab": t, "of": len(syms), "required": r["required"]}
        if max(d, t) * 2 >= r["required"]:
            candidate = True
    rec = {"root": label, "path": rel, "format": fmt, "dyn_defined": len(dyn), "tab_defined": len(tab)}
    owner = owner_of(label, rel, owners)
    kept_for = None
    if not candidate:
        if keep_all:
            kept_for = "root"
        elif owner and any(k.search(owner["package"]) for k in keep_owner):
            kept_for = "owner"
        elif any(k.search(os.path.basename(rel)) for k in keep_name):
            kept_for = "name"
    if counts or keep_all or kept_for:
        rec["records"] = counts
    if not candidate and not kept_for:
        return rec
    rec["candidate"] = True
    if kept_for:
        rec["kept_for"] = kept_for
    rec["defined"] = sorted(dyn if dyn else tab)
    if dyn and tab - dyn:
        rec["tab_only"] = sorted(tab - dyn)
    rec["defined_from"] = ".dynsym" if dyn else (".symtab" if tab else None)
    if fmt == "elf":
        rec.update(elf_facts(path, tools, sections))
    elif fmt == "macho":
        rec.update(macho_facts(path))
    elif fmt == "pe":
        rec.update(pe_facts(path, tools))
    rec["file_name"] = os.path.basename(rel)
    rec["strings"] = strings_for(path, terms)
    rec["owner"] = owner
    try:
        rec["sha256"] = ds.sha256_file(path)
    except OSError:
        rec["sha256"] = None
    return rec


def load_owners(specs):
    owners = {}
    for spec in specs or []:
        label, _, f = spec.partition("=")
        m = owners.setdefault(label, {})
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 3 and parts[0]:
                    m.setdefault(parts[0].lstrip("/"), (parts[1], parts[2]))
    return owners


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--records", required=True)
    ap.add_argument("--expect", action="append", required=True, choices=["elf", "macho", "pe"])
    ap.add_argument("--root", action="append", required=True)
    ap.add_argument("--owners", action="append")
    ap.add_argument("--expect-candidates", action="append", default=[])
    ap.add_argument("--keep-all", action="append", default=[])
    ap.add_argument("--keep-owner", action="append", default=[], type=re.compile)
    ap.add_argument("--keep-name", action="append", default=[], type=re.compile)
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    a = ap.parse_args()

    data = json.load(open(a.records))
    records = data["records"]
    terms = sorted(
        {(e["banner"]["prefix"], e["banner"].get("boundary") == "nul-only")
         for e in data["library_entries"].values() if e.get("banner")}
        | {(e["anchor"]["text"], False)
           for e in data["library_entries"].values() if (e.get("anchor") or {}).get("text")}
    )
    owners = load_owners(a.owners)
    tools = {f: t for f in ("elf", "macho", "pe") if (t := ds.find_tool(f))}
    missing = [f for f in a.expect if f not in tools]
    if missing:
        print(f"FAIL: no tool for expected format(s): {missing}", file=sys.stderr)
        return 1

    jobs, roots = [], {}
    for spec in a.root:
        label, _, root = spec.partition("=")
        if not os.path.isdir(root):
            print(f"FAIL: root {label} is not a directory: {root}", file=sys.stderr)
            return 1
        found = {"elf": 0, "macho": 0, "pe": 0, "fat": 0, "unread_no_tool": 0}
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            for fn in sorted(filenames):
                p = os.path.join(dirpath, fn)
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                fmt = ds.classify(p)
                if fmt is None:
                    continue
                found[fmt] += 1
                if fmt == "fat":
                    continue
                if fmt not in tools:
                    found["unread_no_tool"] += 1
                    continue
                rel = os.path.relpath(p, root).replace(os.sep, "/")
                jobs.append((label, root, rel, fmt, tools, records, terms, owners, label in a.keep_all,
                             a.keep_owner, a.keep_name))
        roots[label] = {"found": found, "read": {}, "errors": 0, "error_paths": [], "candidates": 0,
                        "owners": len(owners.get(label, {}))}

    files = []
    with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
        for rec in pool.map(probe, jobs, chunksize=8):
            info = roots[rec["root"]]
            if rec.get("error"):
                info["errors"] += 1
                if len(info["error_paths"]) < 20:
                    info["error_paths"].append(rec["path"])
                continue
            info["read"][rec["format"]] = info["read"].get(rec["format"], 0) + 1
            if rec.get("candidate"):
                info["candidates"] += 1
            if "records" in rec:
                files.append(rec)
    files.sort(key=lambda r: (r["root"], r["path"]))

    out = {
        "schema": "census-1963/v1",
        "date": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "probe_sha256": ds.sha256_file(os.path.abspath(__file__)),
        "readers_sha256": ds.sha256_file(os.path.join(HERE, "defined_symbols.py")),
        "records_sha256": ds.sha256_file(a.records),
        "owners_sha256": {s.partition("=")[0]: ds.sha256_file(s.partition("=")[2]) for s in a.owners or []},
        "tools": {f: {"path": t, "version": ds.tool_version(f, t)} for f, t in tools.items()},
        "terms": [{"term": t, "nul_only": n} for t, n in terms],
        "keep": {"all": sorted(a.keep_all), "owner": [k.pattern for k in a.keep_owner],
                 "name": [k.pattern for k in a.keep_name]},
        "roots": roots,
        "files": files,
    }
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1, sort_keys=True)
        f.write("\n")
    print(json.dumps(roots, sort_keys=True))
    # The guards run after the output is written, so a failed run still
    # leaves the evidence behind.
    status = 0
    for fmt in a.expect:
        if sum(i["read"].get(fmt, 0) for i in roots.values()) == 0:
            print(f"FAIL: expected format {fmt} but read no file of it", file=sys.stderr)
            status = 1
    for label in a.expect_candidates:
        if roots.get(label, {}).get("candidates", 0) == 0:
            print(f"FAIL: root {label} has no candidate file", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
