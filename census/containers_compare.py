"""Compare a scan with archives opened against a scan of the same archive
extracted as a directory (waybill spec 1683, SC-001/SC-002).

Usage: python3 -I -B containers_compare.py <tree.cdx.json> <extracted.cdx.json> <archive-rel-path>

- SC-001: whether `waybill:archives-not-opened` is present in the tree scan.
- SC-002: the components with a path inside `<archive>!/`, those paths with
  the prefix stripped, against the extracted scan's components (purl and
  paths). Components are counted recursively: CycloneDX components nest.

A comparison of two outputs, not a model of a reader.
"""

import json
import sys

tree = json.load(open(sys.argv[1]))
extracted = json.load(open(sys.argv[2]))
prefix = sys.argv[3].rstrip("/") + "!/"


def walk(cs):
    for c in cs or []:
        yield c
        yield from walk(c.get("components"))


def paths(c):
    for p in c.get("properties") or []:
        if p.get("name") == "waybill:source-files":
            v = p.get("value") or ""
            try:
                vals = json.loads(v)
                return vals if isinstance(vals, list) else [str(vals)]
            except ValueError:
                return [s for s in v.split(",") if s]
    return []


def cls(c):
    return next((p["value"] for p in c.get("properties") or [] if p.get("name") == "waybill:binary-class"), None)


inside = set()
for c in walk(tree.get("components")):
    ps = sorted(p[len(prefix):] for p in paths(c) if p.startswith(prefix))
    if ps:
        inside.add((c.get("purl"), tuple(ps)))
direct = set()
for c in walk(extracted.get("components")):
    if cls(c) == "archive":
        continue
    ps = sorted(paths(c))
    if ps:
        direct.add((c.get("purl"), tuple(ps)))

c252 = next((p["value"] for p in tree.get("metadata", {}).get("properties") or [] if p.get("name") == "waybill:archives-not-opened"), None)
print(f"SC-001: waybill:archives-not-opened = {c252!r}")
print(f"SC-002: components inside the archive: {len(inside)}; components of the extracted directory: {len(direct)}; "
      f"equal: {inside == direct}")
for label, diff in (("only inside the archive", inside - direct), ("only in the extracted directory", direct - inside)):
    print(f"- {label}: {len(diff)}")
    for purl, ps in sorted(diff, key=str)[:20]:
        print(f"  - `{purl}` {list(ps)[:3]}")
