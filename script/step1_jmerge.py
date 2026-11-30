#!/usr/bin/env python3
"""
Merge journals from three sources by ISSN, keep only those that SCImago or
DOAJ classify under the humanities, and flag their DH level.

Sources
  - DH journals list (TSV):  title, e-ISSN, p-ISSN, DH level
  - SCImago 2025 (CSV, ';'):  title, ISSNs, Categories, Areas
  - DOAJ export (CSV, ','):   title, p-ISSN, e-ISSN, Subjects

Two records are treated as the same journal if they share at least one ISSN
(print or electronic). Matching is transitive: if A shares an ISSN with B and
B shares one with C, all three are merged.

Output columns
  title, issns, scimago_categories, scimago_areas, doaj_subjects,
  humanities_by, dh_level, sources

Usage
  python merge_journals.py DH.tsv SCIMAGO.csv DOAJ.csv [-o humanities_journals.csv]
"""

import argparse
import csv
import re
import sys

csv.field_size_limit(sys.maxsize)

ISSN_RE = re.compile(r"[0-9]{7}[0-9X]")


def normalize_issns(*values):
    """Extract all ISSNs from one or more raw strings, as 8-char uppercase codes."""
    found = []
    for value in values:
        if not value:
            continue
        cleaned = value.upper().replace("-", "").replace(" ", "")
        for issn in ISSN_RE.findall(cleaned):
            if issn not in found:
                found.append(issn)
    return found


def pretty_issn(issn):
    return f"{issn[:4]}-{issn[4:]}"


# --------------------------------------------------------------------------- #
# Humanities filter
# --------------------------------------------------------------------------- #

# SCImago: the subject area that covers the humanities
SCIMAGO_HUMANITIES_AREAS = {"Arts and Humanities"}

# DOAJ uses the Library of Congress Classification. These top-level classes
# are humanities as a whole...
DOAJ_HUMANITIES_CLASSES = {
    "Language and Literature",
    "History (General) and history of Europe",
    "History America",
    "Auxiliary sciences of history",   # archaeology, numismatics, genealogy...
    "Fine Arts",
    "Music and books on Music",
    "Philosophy. Psychology. Religion",  # minus Psychology, see below
}
# ...except these subdivisions, which belong to other fields
DOAJ_EXCLUDED_SUBDIVISIONS = {
    ("Philosophy. Psychology. Religion", "Psychology"),
}
# ...plus these humanities subdivisions of otherwise non-humanities classes
DOAJ_EXTRA_SUBDIVISIONS = {
    ("Geography. Anthropology. Recreation", "Folklore"),
    ("Geography. Anthropology. Recreation", "Manners and customs (General)"),
    ("General Works", "History of scholarship and learning. The humanities"),
}


def is_humanities_doaj_subject(subject):
    parts = [p.strip() for p in subject.split(":")]
    top = parts[0]
    sub = parts[1] if len(parts) > 1 else None
    if sub and (top, sub) in DOAJ_EXTRA_SUBDIVISIONS:
        return True
    if top not in DOAJ_HUMANITIES_CLASSES:
        return False
    return not (sub and (top, sub) in DOAJ_EXCLUDED_SUBDIVISIONS)


def split_multi(value, sep=";"):
    return [part.strip() for part in value.split(sep) if part.strip()] if value else []


# --------------------------------------------------------------------------- #
# Readers: each returns a list of dicts with a common shape
# --------------------------------------------------------------------------- #

def read_dh(path):
    records = []
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            records.append({
                "source": "DH",
                "title": (row.get("TITLE") or "").strip(),
                "issns": normalize_issns(row.get("E_ISSN"), row.get("P_ISSN")),
                "dh_level": (row.get("DH LEVEL") or "").strip(),
            })
    return records


def read_scimago(path):
    records = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, delimiter=";")
        header = next(reader)
        idx = {name: header.index(name) for name in ("Title", "Issn", "Categories", "Areas")}
        for row in reader:
            if len(row) < len(header):
                continue
            records.append({
                "source": "SCImago",
                "title": row[idx["Title"]].strip(),
                "issns": normalize_issns(row[idx["Issn"]]),
                "categories": split_multi(row[idx["Categories"]]),
                "areas": split_multi(row[idx["Areas"]]),
            })
    return records


def read_doaj(path):
    records = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            records.append({
                "source": "DOAJ",
                "title": (row.get("Journal title") or "").strip(),
                "issns": normalize_issns(row.get("Journal ISSN (print version)"),
                                         row.get("Journal EISSN (online version)")),
                # DOAJ separates multiple subjects with '|'
                "subjects": split_multi(row.get("Subjects"), sep="|"),
            })
    return records


# --------------------------------------------------------------------------- #
# Union-find over records, linked through shared ISSNs
# --------------------------------------------------------------------------- #

class UnionFind:
    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def merge(records):
    uf = UnionFind(len(records))
    first_owner = {}  # ISSN -> index of the first record that had it
    for i, rec in enumerate(records):
        for issn in rec["issns"]:
            if issn in first_owner:
                uf.union(first_owner[issn], i)
            else:
                first_owner[issn] = i

    groups = {}
    for i in range(len(records)):
        groups.setdefault(uf.find(i), []).append(records[i])

    # Title preference: DH (curated) > SCImago > DOAJ
    title_priority = {"DH": 0, "SCImago": 1, "DOAJ": 2}
    dh_rank = {"Exclusively": 0, "Significantly": 1, "Marginally": 2, "Mega-journal": 3}

    merged = []
    for group in groups.values():
        def collect(key):
            out = []
            for rec in group:
                for v in rec.get(key, []):
                    if v not in out:
                        out.append(v)
            return out

        titled = [r for r in group if r["title"]]
        titled.sort(key=lambda r: title_priority[r["source"]])

        # If a journal appears more than once in the DH list, keep the strongest level
        dh_levels = sorted({r["dh_level"] for r in group if r.get("dh_level")},
                           key=lambda lvl: dh_rank.get(lvl, 99))

        areas, subjects = collect("areas"), collect("subjects")
        humanities_by = []
        if any(a in SCIMAGO_HUMANITIES_AREAS for a in areas):
            humanities_by.append("SCImago")
        if any(is_humanities_doaj_subject(s) for s in subjects):
            humanities_by.append("DOAJ")

        merged.append({
            "title": titled[0]["title"] if titled else "",
            "issns": "; ".join(pretty_issn(i) for i in collect("issns")),
            "scimago_categories": "; ".join(collect("categories")),
            "scimago_areas": "; ".join(areas),
            "doaj_subjects": " | ".join(subjects),
            "humanities_by": ", ".join(humanities_by),
            "dh_level": dh_levels[0] if dh_levels else "",
            "sources": ", ".join(sorted({r["source"] for r in group},
                                        key=lambda s: title_priority[s])),
        })

    merged.sort(key=lambda r: r["title"].casefold())
    return merged


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dh", help="DH journals TSV")
    ap.add_argument("scimago", help="SCImago CSV (semicolon-separated)")
    ap.add_argument("doaj", help="DOAJ journal CSV")
    ap.add_argument("-o", "--output", default="humanities_journals.csv")
    ap.add_argument("--dropped-dh", default="dh_not_humanities.csv",
                    help="where to list DH journals excluded by the filter ('' to skip)")
    args = ap.parse_args()

    dh, sjr, doaj = read_dh(args.dh), read_scimago(args.scimago), read_doaj(args.doaj)
    print(f"Read {len(dh)} DH, {len(sjr)} SCImago, {len(doaj)} DOAJ records")

    merged = merge(dh + sjr + doaj)

    # Keep only journals that SCImago or DOAJ classify under the humanities
    kept = [r for r in merged if r["humanities_by"]]
    dropped_dh = [r for r in merged if r["dh_level"] and not r["humanities_by"]]

    fields = ["title", "issns", "scimago_categories", "scimago_areas",
              "doaj_subjects", "humanities_by", "dh_level", "sources"]
    with open(args.output, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(kept)

    print(f"Wrote {len(kept)} humanities journals (of {len(merged)}) to {args.output}")
    for label in ("SCImago", "DOAJ", "SCImago, DOAJ"):
        n = sum(1 for r in kept if r["humanities_by"] == label)
        print(f"  humanities by {label + ':':15} {n}")
    print(f"  with a DH level:            {sum(1 for r in kept if r['dh_level'])}")

    if args.dropped_dh:
        with open(args.dropped_dh, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(dropped_dh)
        print(f"{len(dropped_dh)} DH journals not classed as humanities -> {args.dropped_dh}")


if __name__ == "__main__":
    main()
