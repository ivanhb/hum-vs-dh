#!/usr/bin/env python3
"""
Enrich the references produced by fetch_cited_issn.py with the journal
information of the CITED entity, taken from the three original sources:

  - DH journals list (TSV):   DH level
  - SCImago 2025 (CSV, ';'):  categories (with quartiles) and areas
  - DOAJ export (CSV, ','):   subjects

The journals of the three sources are merged by ISSN exactly as in
merge_journals.py (same ISSN = same journal, transitively), but WITHOUT the
humanities filter, so that a cited journal is found whatever its field.
Each reference is then matched through its "cited_issn" column.

Columns added (after the existing ones):
  cited_journal_title, cited_scimago_categories, cited_scimago_areas,
  cited_doaj_subjects, cited_humanities_by, cited_dh_level, cited_sources

  cited_humanities_by  "SCImago", "DOAJ" or both, when that source classifies
                       the cited journal under the humanities (same rules as
                       merge_journals.py)
  cited_sources        which of the three sources contain the cited journal;
                       empty when the cited ISSN is in none of them

With --citing, the same columns are also added for the CITING journal
(prefixed "citing_", matched through the "citing_issn" column).

The input file is only read; the result is written to a new file.

Usage
  python add_journal_info.py references_with_cited_issn.csv \\
      dhjournals.tsv "scimagojr 2025.csv" doaj_journalcsv.csv \\
      -o references_enriched.csv
"""

import argparse
import csv
import os
import re
import sys

csv.field_size_limit(sys.maxsize)

ISSN_RE = re.compile(r"[0-9]{7}[0-9X]")

INFO_FIELDS = ["journal_title", "scimago_categories", "scimago_areas",
               "doaj_subjects", "humanities_by", "dh_level", "sources"]


# --------------------------------------------------------------------------- #
# ISSN helpers
# --------------------------------------------------------------------------- #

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


def split_multi(value, sep=";"):
    return [part.strip() for part in value.split(sep) if part.strip()] if value else []


# --------------------------------------------------------------------------- #
# Humanities rules (same as merge_journals.py)
# --------------------------------------------------------------------------- #

SCIMAGO_HUMANITIES_AREAS = {"Arts and Humanities"}

DOAJ_HUMANITIES_CLASSES = {
    "Language and Literature",
    "History (General) and history of Europe",
    "History America",
    "Auxiliary sciences of history",
    "Fine Arts",
    "Music and books on Music",
    "Philosophy. Psychology. Religion",
}
DOAJ_EXCLUDED_SUBDIVISIONS = {
    ("Philosophy. Psychology. Religion", "Psychology"),
}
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


# --------------------------------------------------------------------------- #
# Readers for the three original sources
# --------------------------------------------------------------------------- #

def read_dh(path):
    with open(path, encoding="utf-8", newline="") as f:
        return [{
            "source": "DH",
            "title": (row.get("TITLE") or "").strip(),
            "issns": normalize_issns(row.get("E_ISSN"), row.get("P_ISSN")),
            "dh_level": (row.get("DH LEVEL") or "").strip(),
        } for row in csv.DictReader(f, delimiter="\t")]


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
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [{
            "source": "DOAJ",
            "title": (row.get("Journal title") or "").strip(),
            "issns": normalize_issns(row.get("Journal ISSN (print version)"),
                                     row.get("Journal EISSN (online version)")),
            "subjects": split_multi(row.get("Subjects"), sep="|"),
        } for row in csv.DictReader(f)]


# --------------------------------------------------------------------------- #
# Merge by ISSN and build the ISSN -> journal lookup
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


TITLE_PRIORITY = {"DH": 0, "SCImago": 1, "DOAJ": 2}
DH_RANK = {"Exclusively": 0, "Significantly": 1, "Marginally": 2, "Mega-journal": 3}


def build_lookup(records):
    """Return {ISSN (8 chars): journal info dict}, one shared dict per journal."""
    uf = UnionFind(len(records))
    first_owner = {}
    for i, rec in enumerate(records):
        for issn in rec["issns"]:
            if issn in first_owner:
                uf.union(first_owner[issn], i)
            else:
                first_owner[issn] = i

    groups = {}
    for i, rec in enumerate(records):
        if rec["issns"]:  # journals without ISSN can never be matched
            groups.setdefault(uf.find(i), []).append(rec)

    lookup = {}
    for group in groups.values():
        def collect(key):
            out = []
            for rec in group:
                for v in rec.get(key, []):
                    if v not in out:
                        out.append(v)
            return out

        titled = sorted((r for r in group if r["title"]),
                        key=lambda r: TITLE_PRIORITY[r["source"]])
        dh_levels = sorted({r["dh_level"] for r in group if r.get("dh_level")},
                           key=lambda lvl: DH_RANK.get(lvl, 99))
        areas, subjects = collect("areas"), collect("subjects")
        humanities_by = []
        if any(a in SCIMAGO_HUMANITIES_AREAS for a in areas):
            humanities_by.append("SCImago")
        if any(is_humanities_doaj_subject(s) for s in subjects):
            humanities_by.append("DOAJ")

        info = {
            "journal_title": titled[0]["title"] if titled else "",
            "scimago_categories": "; ".join(collect("categories")),
            "scimago_areas": "; ".join(areas),
            "doaj_subjects": " | ".join(subjects),
            "humanities_by": ", ".join(humanities_by),
            "dh_level": dh_levels[0] if dh_levels else "",
            "sources": ", ".join(sorted({r["source"] for r in group},
                                        key=lambda s: TITLE_PRIORITY[s])),
        }
        for issn in collect("issns"):
            lookup[issn] = info
    return lookup


def journal_info(issn_value, lookup):
    """
    Info for a cell such as "0950-7051; 1872-7409". Normally all the ISSNs lead
    to the same journal; if they lead to different ones, values are combined.
    """
    infos = []
    for issn in normalize_issns(issn_value):
        info = lookup.get(issn)
        if info is not None and all(info is not x for x in infos):
            infos.append(info)
    if not infos:
        return {f: "" for f in INFO_FIELDS}
    if len(infos) == 1:
        return infos[0]
    combined = {}
    for f in INFO_FIELDS:
        sep = " | " if f == "doaj_subjects" else "; "
        values = []
        for info in infos:
            for v in split_multi(info[f], sep=sep.strip()):
                if v not in values:
                    values.append(v)
        combined[f] = sep.join(values)
    return combined


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("references", help="CSV produced by fetch_cited_issn.py")
    ap.add_argument("dh", help="DH journals TSV")
    ap.add_argument("scimago", help="SCImago CSV (semicolon-separated)")
    ap.add_argument("doaj", help="DOAJ journal CSV")
    ap.add_argument("-o", "--output", default="references_enriched.csv")
    ap.add_argument("--citing", action="store_true",
                    help="also add the same columns for the citing journal")
    args = ap.parse_args()

    if os.path.abspath(args.output) == os.path.abspath(args.references):
        sys.exit("The output file must be different from the input file.")

    dh, sjr, doaj = read_dh(args.dh), read_scimago(args.scimago), read_doaj(args.doaj)
    lookup = build_lookup(dh + sjr + doaj)
    print(f"Read {len(dh)} DH, {len(sjr)} SCImago, {len(doaj)} DOAJ records "
          f"-> {len(lookup)} ISSNs indexed")

    sides = [("cited", "cited_issn")] + ([("citing", "citing_issn")] if args.citing else [])

    n_rows = 0
    matched = {side: 0 for side, _ in sides}
    tmp = args.output + ".tmp"
    with open(args.references, encoding="utf-8", newline="") as fin, \
         open(tmp, "w", encoding="utf-8", newline="") as fout:
        reader = csv.DictReader(fin)
        fields = list(reader.fieldnames)
        for side, issn_col in sides:
            if issn_col not in fields:
                sys.exit(f"Column '{issn_col}' not found in {args.references}")
            fields += [f"{side}_{f}" for f in INFO_FIELDS if f"{side}_{f}" not in fields]
        writer = csv.DictWriter(fout, fieldnames=fields)
        writer.writeheader()

        for row in reader:
            for side, issn_col in sides:
                info = journal_info(row.get(issn_col, ""), lookup)
                for f in INFO_FIELDS:
                    row[f"{side}_{f}"] = info[f]
                matched[side] += bool(info["sources"])
            writer.writerow(row)
            n_rows += 1
    os.replace(tmp, args.output)

    print(f"Wrote {n_rows} references to {args.output}")
    for side, _ in sides:
        print(f"  {side} journal found in at least one source: {matched[side]}")


if __name__ == "__main__":
    main()
