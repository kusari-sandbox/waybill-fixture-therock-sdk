"""waybill spec 1705 census (#1541, #1894, #1820, #1893).

Usage: python3 -I -B rocm_1705.py <tree> <cdx.json> <out.json>

Reads one scanned tree and the CycloneDX document waybill wrote for it, and
reports, without interpreting waybill's other output:

  a. components by version class (file, versioned, commit-pinned, versionless)
  b. C225's embedded-path outcomes
  c. files exactly one versioned package lists: their incoming linkage edges,
     and whether an edge from the file reaches the package
  d. bundled trees beside a versioned package of the same name, with the
     evidence beyond the name each pair has
  e. scoped containers holding unscoped nested components, per scope
  f. per librocm_sysdeps_* file: what lists it, its edges, its symbol versions
  g. TheRock's manifest, and binaries whose strings hold `/<submodule_path>/`
     or a `/build/<domain>/<subproject>/` path
  h. per submodule, the versioned packages listing the binaries matched to it

Files are read, never executed. readelf (binutils) is the only tool used.
"""

import collections
import json
import mmap
import os
import re
import subprocess
import sys

HEX40 = re.compile(r"^[0-9a-f]{40}$")
VERSION_LIKE = re.compile(rb"^[0-9]+(\.[0-9]+){1,3}$")
SOURCE_PATH = re.compile(rb"/[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+){2,}\.(?:c|cc|cpp|cxx|h|hh|hpp|hxx|hip|cu|inc|def)\x00")
BUILD_PATH = re.compile(rb"/build/([A-Za-z0-9_.+-]+)/([A-Za-z0-9_.+-]+)/")


def walk(cs, parent=None):
    for c in cs:
        yield c, parent
        yield from walk(c.get("components", []), c)


def prop(c, name):
    for p in c.get("properties", []):
        if p["name"] == name:
            return p["value"]
    return None


def is_file(c):
    return "file-sha256=" in c.get("purl", "")


def version_class(c):
    if is_file(c):
        return "file"
    v = c.get("version") or ""
    purl = c.get("purl", "")
    if HEX40.match(v) or re.search(r"@[0-9a-f]{40}(\?|$)", purl):
        return "commit-pinned"
    return "versioned" if v else "versionless"


def locations(c):
    return [o["location"] for o in c.get("evidence", {}).get("occurrences", [])]


def readelf(args, path):
    try:
        return subprocess.run(["readelf", *args, path], capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def defined_dynsyms(path):
    out = set()
    for line in readelf(["--dyn-syms", "-W"], path).splitlines():
        f = line.split()
        if len(f) >= 8 and f[0].endswith(":") and f[6] != "UND" and f[4] in ("GLOBAL", "WEAK"):
            out.add(f[7].split("@")[0])
    return out


def verdefs(path):
    out = []
    sect = False
    for line in readelf(["-V", "-W"], path).splitlines():
        if "Version definition section" in line:
            sect = True
            continue
        if sect and "Version needs section" in line:
            break
        if sect:
            m = re.search(r"Name:\s*(\S+)", line)
            if m:
                out.append(m.group(1))
    return sorted(set(out))


def strings_matching(path, needles):
    """Per needle, whether the file's bytes contain it; plus build paths and
    source-path prefixes (first four segments) for unmatched reporting."""
    hit = set()
    builds = collections.Counter()
    sources = 0
    prefixes = collections.Counter()
    try:
        with open(path, "rb") as f:
            if os.fstat(f.fileno()).st_size == 0:
                return hit, builds, sources, prefixes
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                for i, n in enumerate(needles):
                    if m.find(n) >= 0:
                        hit.add(i)
                for mm in BUILD_PATH.finditer(m):
                    builds[(mm.group(1).decode(), mm.group(2).decode())] += 1
                for mm in SOURCE_PATH.finditer(m):
                    sources += 1
                    segs = mm.group(0).rstrip(b"\x00").decode("ascii", "replace").split("/")[1:5]
                    prefixes["/" + "/".join(segs)] += 1
    except (OSError, ValueError):
        pass
    return hit, builds, sources, prefixes


def main():
    tree, cdx_path, out_path = sys.argv[1:4]
    doc = json.load(open(cdx_path))
    comps = list(walk(doc.get("components", [])))
    meta = {p["name"]: p["value"] for p in doc.get("metadata", {}).get("properties", [])}
    deps = {d["ref"]: d.get("dependsOn", []) for d in doc.get("dependencies", [])}
    by_ref = {c.get("bom-ref"): c for c, _ in comps}
    incoming = collections.Counter(t for ds in deps.values() for t in ds)
    report = {"tree": os.path.basename(tree.rstrip("/"))}

    # a
    a = collections.Counter(version_class(c) for c, _ in comps)
    a["total"] = len(comps)
    report["a_version_classes"] = dict(sorted(a.items()))

    # b
    c225 = json.loads(meta.get("waybill:installed-library-coverage", "{}"))
    report["b_c225_embedded_paths"] = c225.get("embedded-paths")
    report["b_c225_exported_targets"] = c225.get("exported-targets")

    # c
    files = {}
    file_comps = []
    for c, parent in comps:
        if is_file(c) and parent is None:
            file_comps.append(c)
            for loc in locations(c):
                files.setdefault(loc, c)

    def real_path(c):
        """The file a file component is, not one of its links."""
        locs = locations(c)
        for loc in locs:
            p = os.path.join(tree, loc)
            if os.path.isfile(p) and not os.path.islink(p):
                return loc
        return locs[0] if locs else None
    listed_by = collections.defaultdict(set)
    packages = [c for c, _ in comps if version_class(c) == "versioned" and not prop(c, "waybill:evidence-kind")]
    for p in packages:
        for loc in locations(p):
            f = files.get(loc)
            if f is not None:
                listed_by[f["bom-ref"]].add(p["bom-ref"])
    single = {f: next(iter(ps)) for f, ps in listed_by.items() if len(ps) == 1}
    with_edge = [f for f, p in single.items() if p in deps.get(f, [])]
    top = sorted(single, key=lambda f: -incoming[f])[:15]
    several = {f: ps for f, ps in listed_by.items() if len(ps) > 1}
    report["c_several_detail"] = [
        {"file": by_ref[f].get("name"), "incoming": incoming[f],
         "packages": sorted(by_ref[p].get("purl") for p in ps),
         "edges-to": sorted(by_ref[p].get("purl") for p in ps if p in deps.get(f, []))}
        for f, ps in sorted(several.items(), key=lambda kv: -incoming[kv[0]])[:10]
    ]
    report["c_files_listed"] = {
        "by-one-package": len(single),
        "by-several-packages": sum(1 for ps in listed_by.values() if len(ps) > 1),
        "with-edge-to-package": len(with_edge),
        "incoming-edges-to-single-listed-files": sum(incoming[f] for f in single),
        "top": [
            {"file": by_ref[f].get("name"), "incoming": incoming[f], "package": by_ref[p].get("purl"),
             "package-incoming": incoming[p], "edge": p in deps.get(f, [])}
            for f in top for p in [single[f]]
        ],
    }

    # d
    pkg_by_name = collections.defaultdict(list)
    for p in packages:
        pkg_by_name[(p.get("name") or "").lower()].append(p)
    pairs = []
    for c, parent in comps:
        if prop(c, "waybill:evidence-kind") != "embedded-source-path" or parent is None:
            continue
        for p in pkg_by_name.get((c.get("name") or "").lower(), []):
            container = next(iter(locations(parent)), None)
            cpath = os.path.join(tree, container) if container else None
            ver = (p.get("version") or "").encode()
            ev = {"bundled": c.get("name"), "container": container, "record": p.get("purl")}
            if cpath and os.path.isfile(cpath):
                with open(cpath, "rb") as f:
                    data = f.read()
                ev["version-string-in-container"] = bool(ver) and ver in data
                name = (c.get("name") or "").encode()
                segs = set(re.findall(rb"/" + re.escape(name) + rb"[-_]([0-9][0-9A-Za-z._-]*)/", data))
                ev["versioned-path-segments"] = sorted(s.decode("ascii", "replace") for s in segs)[:5]
                rec_files = [os.path.join(tree, l) for l in locations(p) if os.path.isfile(os.path.join(tree, l))]
                rec_syms = set()
                for rf in rec_files:
                    rec_syms |= defined_dynsyms(rf)
                mine = defined_dynsyms(cpath)
                ev["record-defined-symbols"] = len(rec_syms)
                ev["container-defined-symbols"] = len(mine)
                ev["shared-defined-symbols"] = len(rec_syms & mine)
            pairs.append(ev)
    report["d_bundled_beside_record"] = {"pairs": len(pairs), "detail": pairs[:60]}

    # e
    e = collections.Counter()
    runtime_nested = 0
    for c, parent in comps:
        if parent is None:
            continue
        pscope = parent.get("scope")
        if pscope in ("excluded", "optional"):
            key = f"{pscope}/{prop(parent, 'waybill:lifecycle-scope')}"
            e[key + (":scoped" if c.get("scope") else ":unscoped")] += 1
        else:
            runtime_nested += 1
    report["e_nested_in_scoped"] = dict(sorted(e.items()))
    report["e_nested_in_runtime"] = runtime_nested
    # Per nested PURL: the scopes of its copies' containers. Unanimous
    # non-runtime PURLs are what spec 1705 FR-012 scopes.
    per_purl = collections.defaultdict(lambda: {"containers": collections.Counter(), "scoped": 0, "copies": 0, "runtime": []})
    for c, parent in comps:
        if parent is None:
            continue
        slot = per_purl[c.get("purl")]
        ps = parent.get("scope") if parent.get("scope") in ("excluded", "optional") else "required"
        slot["containers"][f"{ps}/{prop(parent, 'waybill:lifecycle-scope')}"] += 1
        slot["copies"] += 1
        slot["scoped"] += 1 if c.get("scope") else 0
        if ps == "required" and len(slot["runtime"]) < 12:
            slot["runtime"].append(next(iter(locations(parent)), parent.get("name")))
    unanimous = {k: v for k, v in per_purl.items() if len(v["containers"]) == 1 and not next(iter(v["containers"])).startswith("required")}
    mixed = {k: v for k, v in per_purl.items() if len(v["containers"]) > 1}
    report["e_purls"] = {
        "unanimous-non-runtime": len(unanimous),
        "unanimous-non-runtime-copies": sum(v["copies"] for v in unanimous.values()),
        "unanimous-non-runtime-copies-scoped": sum(v["scoped"] for v in unanimous.values()),
        "mixed": len(mixed),
        "mixed-detail": {k: {"containers": dict(v["containers"]), "runtime": v["runtime"]} for k, v in sorted(mixed.items(), key=lambda kv: -kv[1]["copies"])[:10]},
    }
    # Spec 1705's other effects.
    vcs = [c for c, _ in comps if any(r.get("type") == "vcs" and str(r.get("url", "")).startswith("git+") for r in c.get("externalReferences", []))]
    cand = collections.Counter(json.loads(prop(c, "waybill:bundled-candidate"))["reason"] for c, _ in comps if prop(c, "waybill:bundled-candidate"))
    joined = sum(1 for c, _ in comps for x in json.loads(prop(c, "waybill:embedded-path-binaries") or "[]") if x.get("bundled"))
    report["i_spec1705"] = {
        "components-with-pinned-source": len(vcs),
        "pinned-source-sample": sorted({c.get("purl") for c in vcs})[:8],
        "therock-manifest-components": sum(1 for c, _ in comps if prop(c, "waybill:source-mechanism") == "therock-manifest"),
        "therock-sysdeps-components": sorted(c.get("purl") for c, _ in comps if prop(c, "waybill:source-mechanism") == "therock-sysdeps"),
        "bundled-candidates": dict(cand),
        "bundled-joined": joined,
        "c225-file-package-edges": c225.get("file-package-edges"),
    }

    # f
    sysdeps = []
    file_comps.sort(key=lambda c: real_path(c) or "")
    for f in file_comps:
        loc = real_path(f)
        if not loc or not os.path.basename(loc).startswith("librocm_sysdeps_"):
            continue
        ps = [by_ref[p] for p in listed_by.get(f["bom-ref"], [])]
        path = os.path.join(tree, loc)
        sysdeps.append({
            "file": loc,
            "listed-by": [{"purl": p.get("purl"), "mechanism": prop(p, "waybill:source-mechanism")} for p in ps],
            "edge-to-package": any(p["bom-ref"] in deps.get(f["bom-ref"], []) for p in ps),
            "incoming": incoming[f["bom-ref"]],
            "verdefs": verdefs(path) if os.path.isfile(path) else None,
        })
    report["f_sysdeps"] = {
        "files": len(sysdeps),
        "listed": sum(1 for s in sysdeps if s["listed-by"]),
        "unlisted": [s["file"] for s in sysdeps if not s["listed-by"]],
        "detail": sysdeps,
    }

    # g, h
    manifests = []
    for d, _, fs in os.walk(tree):
        if "therock_manifest.json" in fs and d.endswith(os.path.join("share", "therock")):
            manifests.append(os.path.join(d, "therock_manifest.json"))
    report["g_manifests"] = [os.path.relpath(m, tree) for m in manifests]
    subs = []
    if manifests:
        m = json.load(open(manifests[0]))
        report["g_manifest_fields"] = sorted(m.keys())
        report["g_release"] = {k: m.get(k) for k in ("rocm_package_version", "rocm_version", "the_rock_commit")}
        subs = m.get("submodules", [])
    needles = [f"/{s['submodule_path']}/".encode() for s in subs]
    per_sub = collections.defaultdict(list)
    builds = collections.Counter()
    unmatched_with_sources = 0
    unmatched_prefixes = collections.Counter()
    elf_files = 0
    for f in file_comps:
        loc = real_path(f)
        if not loc:
            continue
        path = os.path.join(tree, loc)
        try:
            with open(path, "rb") as h:
                if h.read(4) != b"\x7fELF":
                    continue
        except OSError:
            continue
        elf_files += 1
        hit, b, sources, prefixes = strings_matching(path, needles)
        builds.update({f"{k[0]}/{k[1]}": 1 for k in b})
        if hit:
            longest = max(hit, key=lambda i: len(needles[i]))
            per_sub[longest].append(f)
        elif sources:
            unmatched_with_sources += 1
            unmatched_prefixes.update({k: 1 for k in prefixes})
    report["g_elf_files"] = elf_files
    report["g_build_paths"] = dict(builds.most_common(60))
    report["g_unmatched_with_source_paths"] = unmatched_with_sources
    report["g_unmatched_prefixes"] = dict(unmatched_prefixes.most_common(25))
    h = []
    for i, s in enumerate(subs):
        bins = per_sub.get(i, [])
        recs = collections.Counter()
        none = 0
        for f in bins:
            ps = listed_by.get(f["bom-ref"], set())
            if not ps:
                none += 1
            for p in ps:
                recs[by_ref[p].get("purl")] += 1
        case = "none" if not recs else ("one" if len(recs) == 1 else "several")
        h.append({"submodule": s["submodule_name"], "path": s["submodule_path"], "pin": s.get("pin_sha"),
                  "patches": len(s.get("patches", [])), "binaries": len(bins), "binaries-without-package": none,
                  "packages": len(recs), "case": case, "top-packages": dict(recs.most_common(12))})
    report["h_submodules"] = h

    json.dump(report, open(out_path, "w"), indent=1, sort_keys=True)
    short = {k: v for k, v in report.items() if k not in ("f_sysdeps", "d_bundled_beside_record", "c_files_listed")}
    short["c"] = {k: v for k, v in report["c_files_listed"].items() if k != "top"}
    short["c_top5"] = report["c_files_listed"]["top"][:5]
    short["c_several"] = report["c_several_detail"]
    short["d_pairs"] = report["d_bundled_beside_record"]["pairs"]
    short["d_sample"] = report["d_bundled_beside_record"]["detail"][:8]
    short["f"] = {k: v for k, v in report["f_sysdeps"].items() if k != "detail"}
    short["e_purls"] = {k: v for k, v in report["e_purls"].items() if k != "mixed-detail"}
    print("```json\n" + json.dumps(short, indent=1, sort_keys=True) + "\n```")


if __name__ == "__main__":
    main()
