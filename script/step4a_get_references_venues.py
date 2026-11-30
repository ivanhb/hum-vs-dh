#!/usr/bin/env python3
"""
Add the ISSN of the cited entity to the references produced by
fetch_references.py, querying the OpenCitations Meta SPARQL endpoint.

The script works in two phases:

  1. LOOKUP: collects the unique cited OMIDs (column "cited_br") and asks
     OpenCitations Meta, in batches, for the venue each one is published in
     and that venue's ISSN(s). Results go to a lookup CSV:
        br, venue, venue_title, issn      (one row per ISSN)
     This phase is checkpointed after every page of results, so it can be
     stopped at any moment and resumed by running the same command again.

  2. JOIN: reads the references CSV row by row and writes a copy with three
     extra columns: cited_issn, cited_venue, cited_venue_title.
     Multiple values (e.g. print and electronic ISSN) are joined with "; ".
     Cited entities with no ISSN (books, chapters, preprints, or venues
     without an ISSN in Meta) get empty values.

To be gentle with the endpoint, the script puts a limited number of OMIDs in
each query (--batch-size), pages through results (--page-size), waits between
requests (--delay) and backs off when an error occurs.

Usage
  python fetch_cited_issn.py references.csv -o references_with_cited_issn.csv

Requires: pip install requests
"""

import argparse
import csv
import json
import os
import re
import sys
import time

import requests

csv.field_size_limit(sys.maxsize)

ENDPOINT = "https://sparql.opencitations.net/meta"
USER_AGENT = "cited-issn-harvester/1.0 (python-requests)"
OMID_RE = re.compile(r"^https://w3id\.org/oc/meta/br/[0-9]+$")

QUERY_TEMPLATE = """
PREFIX datacite: <http://purl.org/spar/datacite/>
PREFIX literal:  <http://www.essepuntato.it/2010/06/literalreification/>
PREFIX frbr:     <http://purl.org/vocab/frbr/core#>
PREFIX dcterms:  <http://purl.org/dc/terms/>

SELECT DISTINCT ?br ?venue ?venueTitle ?issn
WHERE {{
  VALUES ?br {{ {values} }}

  # The venue may be reached directly or through an issue and a volume
  ?br frbr:partOf+ ?venue .

  ?venue datacite:hasIdentifier ?issnId .
  ?issnId datacite:usesIdentifierScheme datacite:issn ;
          literal:hasLiteralValue ?issn .

  OPTIONAL {{ ?venue dcterms:title ?venueTitle . }}
}}
ORDER BY ?br ?issn
LIMIT {limit}
OFFSET {offset}
"""

SPARQL_VARS = ["br", "venue", "venueTitle", "issn"]
LOOKUP_FIELDS = ["br", "venue", "venue_title", "issn"]
EXTRA_FIELDS = ["cited_issn", "cited_venue", "cited_venue_title"]


# --------------------------------------------------------------------------- #
# Input
# --------------------------------------------------------------------------- #

def read_cited(path):
    """Return the unique cited OMIDs, in file order."""
    seen, order, skipped = set(), [], 0
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            br = (row.get("cited_br") or "").strip()
            if not OMID_RE.match(br):
                skipped += br != ""
                continue
            if br not in seen:
                seen.add(br)
                order.append(br)
    if skipped:
        print(f"Skipped {skipped} rows whose 'cited_br' is not a Meta OMID",
              file=sys.stderr)
    return order


def make_batches(omids, batch_size, done, partial_keys):
    """Batches interrupted in a previous run first, then the remaining OMIDs."""
    batches = [key.split("|") for key in partial_keys]
    in_partial = {o for b in batches for o in b}
    pending = [o for o in omids if o not in done and o not in in_partial]
    batches += [pending[k:k + batch_size] for k in range(0, len(pending), batch_size)]
    return batches


# --------------------------------------------------------------------------- #
# SPARQL
# --------------------------------------------------------------------------- #

def run_query(session, query, timeout, max_retries, delay):
    """POST a query to the endpoint, retrying with exponential backoff."""
    for attempt in range(1, max_retries + 1):
        try:
            resp = session.post(
                ENDPOINT,
                data={"query": query},
                headers={"Accept": "application/sparql-results+json"},
                timeout=timeout,
            )
            if resp.status_code == 200:
                return resp.json()["results"]["bindings"]
            if resp.status_code not in (429, 500, 502, 503, 504):
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            reason = f"HTTP {resp.status_code}"
        except (requests.RequestException, json.JSONDecodeError, KeyError) as e:
            reason = type(e).__name__
        wait = delay * (2 ** attempt)
        print(f"    attempt {attempt}/{max_retries} failed ({reason}), "
              f"waiting {wait:.0f}s", file=sys.stderr)
        time.sleep(wait)
    raise RuntimeError(f"giving up after {max_retries} attempts")


def fetch_page(session, omids, offset, args):
    values = " ".join(f"<{o}>" for o in omids)
    query = QUERY_TEMPLATE.format(values=values, limit=args.page_size, offset=offset)
    rows = run_query(session, query, args.timeout, args.max_retries, args.delay)
    return [{v: b.get(v, {}).get("value", "") for v in SPARQL_VARS} for b in rows]


# --------------------------------------------------------------------------- #
# Checkpoint (for the lookup phase)
# --------------------------------------------------------------------------- #
#
# Saved after EVERY page:
#   {"output_size": bytes of the lookup CSV that are complete,
#    "done":    [cited OMIDs fully looked up, with or without an ISSN],
#    "partial": {"omid|omid|...": next offset},
#    "failed":  {"omid|omid|...": error}}
#
# Rows are written and flushed first, then the checkpoint is replaced
# atomically. On restart the lookup CSV is truncated to "output_size", so a
# page written but not yet checkpointed is fetched again, never duplicated.

def load_checkpoint(path):
    cp = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cp = json.load(f)
    for k, v in (("output_size", 0), ("done", []), ("partial", {}), ("failed", {})):
        cp.setdefault(k, v)
    return cp


def save_checkpoint(path, cp, done):
    cp["done"] = sorted(done)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cp, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def sync(fh):
    fh.flush()
    os.fsync(fh.fileno())


# --------------------------------------------------------------------------- #
# Phase 1: lookup
# --------------------------------------------------------------------------- #

def run_lookup(omids, args, lookup_path, cp_path):
    cp = load_checkpoint(cp_path)
    done = set(cp["done"])
    cp["failed"] = {}  # failed batches are retried on every run
    batches = make_batches(omids, args.batch_size, done, list(cp["partial"]))
    print(f"[lookup] {len(omids)} unique cited entities, "
          f"{len(done & set(omids))} already looked up; "
          f"{len(batches)} batches of up to {args.batch_size} to run"
          + (f" ({len(cp['partial'])} resuming mid-way)" if cp["partial"] else ""))

    # Bring the lookup file back to the last checkpointed state
    if os.path.exists(lookup_path) and cp["output_size"] > 0:
        actual = os.path.getsize(lookup_path)
        if actual > cp["output_size"]:
            print(f"Discarding {actual - cp['output_size']} bytes written after "
                  f"the last checkpoint")
        with open(lookup_path, "r+b") as f:
            f.truncate(cp["output_size"])
    else:
        with open(lookup_path, "w", encoding="utf-8", newline="") as f:
            csv.DictWriter(f, fieldnames=LOOKUP_FIELDS).writeheader()
            sync(f)
        cp["output_size"] = os.path.getsize(lookup_path)
        save_checkpoint(cp_path, cp, done)

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT

    with open(lookup_path, "a", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=LOOKUP_FIELDS)

        for n, batch in enumerate(batches, 1):
            key = "|".join(batch)
            offset = cp["partial"].get(key, 0)
            print(f"[{n}/{len(batches)}] {len(batch)} cited entities"
                  + (f", resuming at offset {offset}" if offset else ""))

            found = set()
            try:
                while True:
                    rows = fetch_page(session, batch, offset, args)
                    for r in rows:
                        writer.writerow({"br": r["br"], "venue": r["venue"],
                                         "venue_title": r["venueTitle"],
                                         "issn": r["issn"]})
                        found.add(r["br"])
                    sync(out)
                    offset += len(rows)
                    cp["output_size"] = out.tell()
                    if len(rows) < args.page_size:
                        cp["partial"].pop(key, None)
                        done.update(batch)  # also those with no ISSN
                        save_checkpoint(cp_path, cp, done)
                        break
                    cp["partial"][key] = offset
                    save_checkpoint(cp_path, cp, done)
                    time.sleep(args.delay)
            except RuntimeError as e:
                cp["failed"][key] = str(e)[:300]
                save_checkpoint(cp_path, cp, done)
                print(f"    FAILED: {e}", file=sys.stderr)
                continue

            print(f"    {len(found)}/{len(batch)} have an ISSN")
            time.sleep(args.delay)

    return len(cp["failed"])


# --------------------------------------------------------------------------- #
# Phase 2: join
# --------------------------------------------------------------------------- #

def load_lookup(path):
    """br -> {"issn": [...], "venue": [...], "venue_title": [...]}"""
    lookup = {}
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            entry = lookup.setdefault(row["br"],
                                      {"issn": [], "venue": [], "venue_title": []})
            for field in ("issn", "venue", "venue_title"):
                value = row[field]
                if value and value not in entry[field]:
                    entry[field].append(value)
    return lookup


def run_join(references_path, lookup_path, output_path):
    lookup = load_lookup(lookup_path)
    n_rows = n_with_issn = 0
    tmp = output_path + ".tmp"
    with open(references_path, encoding="utf-8", newline="") as fin, \
         open(tmp, "w", encoding="utf-8", newline="") as fout:
        reader = csv.DictReader(fin)
        fields = list(reader.fieldnames)
        # Place the new columns right after cited_br
        pos = fields.index("cited_br") + 1 if "cited_br" in fields else len(fields)
        fields[pos:pos] = [f for f in EXTRA_FIELDS if f not in fields]
        writer = csv.DictWriter(fout, fieldnames=fields)
        writer.writeheader()

        for row in reader:
            entry = lookup.get((row.get("cited_br") or "").strip())
            row["cited_issn"] = "; ".join(entry["issn"]) if entry else ""
            row["cited_venue"] = "; ".join(entry["venue"]) if entry else ""
            row["cited_venue_title"] = "; ".join(entry["venue_title"]) if entry else ""
            writer.writerow(row)
            n_rows += 1
            n_with_issn += bool(row["cited_issn"])
    os.replace(tmp, output_path)
    print(f"[join] {n_rows} references written to {output_path}, "
          f"{n_with_issn} with a cited ISSN")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("references", help="CSV produced by fetch_references.py")
    ap.add_argument("-o", "--output", default="references_with_cited_issn.csv")
    ap.add_argument("--lookup", default="cited_issn_lookup.csv",
                    help="lookup CSV cited OMID -> ISSN (default cited_issn_lookup.csv)")
    ap.add_argument("--checkpoint", default=None,
                    help="checkpoint file (default: <lookup>.checkpoint.json)")
    ap.add_argument("--batch-size", type=int, default=100,
                    help="max cited OMIDs per query (default 100)")
    ap.add_argument("--page-size", type=int, default=10000,
                    help="rows per page (default 10000)")
    ap.add_argument("--delay", type=float, default=1.0,
                    help="seconds to wait between requests (default 1)")
    ap.add_argument("--timeout", type=int, default=120,
                    help="HTTP timeout in seconds (default 120)")
    ap.add_argument("--max-retries", type=int, default=5)
    ap.add_argument("--join-only", action="store_true",
                    help="skip the lookup and only rebuild the output from the lookup CSV")
    args = ap.parse_args()
    cp_path = args.checkpoint or args.lookup + ".checkpoint.json"

    if not args.join_only:
        omids = read_cited(args.references)
        try:
            failed = run_lookup(omids, args, args.lookup, cp_path)
        except KeyboardInterrupt:
            print("\nStopped. Progress is saved; run the same command again to resume.")
            sys.exit(130)
        if failed:
            print(f"Warning: {failed} batches failed; their cited entities will have "
                  f"no ISSN in this output. Rerun the script to retry them.",
                  file=sys.stderr)

    run_join(args.references, args.lookup, args.output)


if __name__ == "__main__":
    main()
