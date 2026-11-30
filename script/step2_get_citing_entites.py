#!/usr/bin/env python3
"""
Retrieve from OpenCitations Meta all the bibliographic resources published in
the journals listed in the CSV files produced by merge_journals.py.

For each journal, the script sends its ISSNs (a few at a time) to the
OpenCitations Meta SPARQL endpoint, pages through the results, and appends
every resource found to a CSV file.

To be gentle with the endpoint, the script:
  - puts a limited number of ISSNs in each query (--batch-size, default 20),
    packing several journals into the same query
  - pages through large results with LIMIT/OFFSET (--page-size)
  - waits between requests (--delay) and backs off when an error occurs
  - saves a checkpoint after every page of results, so it can be stopped at
    any moment (Ctrl+C, crash, lost connection) and resumed by running the
    same command again, without losing or duplicating results

Usage
  python fetch_meta_by_issn.py humanities_journals.csv dh_not_humanities.csv \
      -o meta_resources.csv

Requires: pip install requests
"""

import argparse
import csv
import json
import os
import sys
import time

import requests

ENDPOINT = "https://sparql.opencitations.net/meta"
USER_AGENT = "journal-meta-harvester/1.0 (python-requests)"

QUERY_TEMPLATE = """
PREFIX datacite: <http://purl.org/spar/datacite/>
PREFIX literal:  <http://www.essepuntato.it/2010/06/literalreification/>
PREFIX frbr:     <http://purl.org/vocab/frbr/core#>
PREFIX fabio:    <http://purl.org/spar/fabio/>
PREFIX dcterms:  <http://purl.org/dc/terms/>
PREFIX prism:    <http://prismstandard.org/namespaces/basic/2.0/>

SELECT DISTINCT ?issn ?venue ?venueTitle ?br ?title ?pubDate ?doi
WHERE {{
  VALUES ?issn {{ {values} }}

  ?issnId datacite:usesIdentifierScheme datacite:issn ;
          literal:hasLiteralValue ?issn .
  ?venue  datacite:hasIdentifier ?issnId .
  OPTIONAL {{ ?venue dcterms:title ?venueTitle . }}

  ?br frbr:partOf+ ?venue .
  FILTER NOT EXISTS {{ ?br a fabio:JournalIssue }}
  FILTER NOT EXISTS {{ ?br a fabio:JournalVolume }}

  OPTIONAL {{ ?br dcterms:title ?title . }}
  OPTIONAL {{ ?br prism:publicationDate ?pubDate . }}
  OPTIONAL {{
    ?br datacite:hasIdentifier ?doiId .
    ?doiId datacite:usesIdentifierScheme datacite:doi ;
           literal:hasLiteralValue ?doi .
  }}
}}
ORDER BY ?br
LIMIT {limit}
OFFSET {offset}
"""

SPARQL_VARS = ["issn", "venue", "venueTitle", "br", "title", "pubDate", "doi"]
OUTPUT_FIELDS = ["issn", "venue", "venue_title", "br", "title", "pub_date", "doi",
                 "journal_title", "dh_level", "source_file"]


# --------------------------------------------------------------------------- #
# Input
# --------------------------------------------------------------------------- #

def read_journals(paths):
    """Return a list of journals, each with its ISSNs and some context fields."""
    journals, seen = [], set()
    for path in paths:
        with open(path, encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                issns = [i.strip().upper() for i in (row.get("issns") or "").split(";")
                         if i.strip() and i.strip().upper() not in seen]
                if not issns:
                    continue
                seen.update(issns)
                journals.append({
                    "title": row.get("title", ""),
                    "dh_level": row.get("dh_level", ""),
                    "source_file": os.path.basename(path),
                    "issns": issns,
                })
    return journals


def make_batches(journals, batch_size, done_issns, partial_keys):
    """
    Group the ISSNs still to be fetched into batches of at most batch_size.

    - Batches interrupted mid-way in a previous run come first, rebuilt exactly
      as they were, so they can resume from their saved offset.
    - The remaining ISSNs are packed in order, several journals per batch.
      A journal's ISSNs are kept in the same batch whenever they fit.
    """
    batches = [key.split("|") for key in partial_keys]
    in_partial = {i for b in batches for i in b}

    current = []
    for j in journals:
        pending = [i for i in j["issns"] if i not in done_issns and i not in in_partial]
        if not pending:
            continue
        if current and len(current) + len(pending) > batch_size:
            batches.append(current)
            current = []
        current.extend(pending)
        while len(current) >= batch_size:
            batches.append(current[:batch_size])
            current = current[batch_size:]
    if current:
        batches.append(current)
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
            # 429 / 5xx: worth retrying; other codes are probably a query problem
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


def fetch_page(session, issns, offset, args):
    """Fetch one page of results for a batch of ISSNs."""
    values = " ".join(f'"{i}"' for i in issns)
    query = QUERY_TEMPLATE.format(values=values, limit=args.page_size, offset=offset)
    rows = run_query(session, query, args.timeout, args.max_retries, args.delay)
    return [{v: b.get(v, {}).get("value", "") for v in SPARQL_VARS} for b in rows]


# --------------------------------------------------------------------------- #
# Checkpoint (so the job can be stopped and resumed without losing work)
# --------------------------------------------------------------------------- #
#
# The checkpoint is a small JSON file saved after EVERY page of results:
#   {
#     "output_size": 123456,          # bytes of the output CSV that are complete
#     "done":    ["1234-5678", ...],         # ISSNs fully downloaded
#     "partial": {"1234-5678|...": 10000}, # batches in progress -> next offset
#     "failed":  {"1234-5678": "HTTP 400: ..."}
#   }
#
# The order of operations makes it safe to kill the script at any moment:
#   1. a page of rows is appended to the CSV and flushed to disk
#   2. the checkpoint is rewritten atomically (temp file + os.replace) with
#      the new output size and offset
# On restart, the CSV is truncated back to "output_size", so a page that was
# written but not yet recorded in the checkpoint is discarded and re-fetched,
# never duplicated.

def batch_key(issns):
    return "|".join(issns)


def load_checkpoint(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cp = json.load(f)
    else:
        cp = {}
    cp.setdefault("output_size", 0)
    cp.setdefault("done", [])
    cp.setdefault("partial", {})
    cp.setdefault("failed", {})
    return cp


def save_checkpoint(path, cp, done_set):
    cp["done"] = sorted(done_set)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cp, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)  # atomic: the checkpoint is never half-written


def sync(fh):
    fh.flush()
    os.fsync(fh.fileno())


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="CSV files with an 'issns' column")
    ap.add_argument("-o", "--output", default="meta_resources.csv")
    ap.add_argument("--checkpoint", default=None,
                    help="checkpoint file (default: <output>.checkpoint.json)")
    ap.add_argument("--batch-size", type=int, default=20,
                    help="max ISSNs per query, across journals (default 20)")
    ap.add_argument("--page-size", type=int, default=5000,
                    help="rows per page (default 5000)")
    ap.add_argument("--delay", type=float, default=1.0,
                    help="seconds to wait between requests (default 1)")
    ap.add_argument("--timeout", type=int, default=120,
                    help="HTTP timeout in seconds (default 120)")
    ap.add_argument("--max-retries", type=int, default=5)
    args = ap.parse_args()
    cp_path = args.checkpoint or args.output + ".checkpoint.json"

    journals = read_journals(args.inputs)
    issn_to_journal = {i: j for j in journals for i in j["issns"]}
    total_issns = len(issn_to_journal)

    cp = load_checkpoint(cp_path)
    # "done" holds single ISSNs (older checkpoints stored "a|b" batch keys)
    done = {i for key in cp["done"] for i in key.split("|")}
    cp["failed"] = {}  # failed batches are retried on every run

    # Batches are rebuilt on every run from the ISSNs still missing, so
    # --batch-size can be changed between runs
    batches = make_batches(journals, args.batch_size, done, list(cp["partial"]))
    print(f"{len(journals)} journals, {total_issns} ISSNs, {len(done)} already done; "
          f"{len(batches)} batches of up to {args.batch_size} ISSNs to run"
          + (f" ({len(cp['partial'])} resuming mid-way)" if cp["partial"] else ""))

    # Bring the output back to the last checkpointed state
    if os.path.exists(args.output) and cp["output_size"] > 0:
        actual = os.path.getsize(args.output)
        if actual > cp["output_size"]:
            print(f"Discarding {actual - cp['output_size']} bytes written after "
                  f"the last checkpoint")
        with open(args.output, "r+b") as f:
            f.truncate(cp["output_size"])
    else:
        # No checkpoint yet: start a fresh output file with its header
        with open(args.output, "w", encoding="utf-8", newline="") as f:
            csv.DictWriter(f, fieldnames=OUTPUT_FIELDS).writeheader()
            sync(f)
        cp["output_size"] = os.path.getsize(args.output)
        save_checkpoint(cp_path, cp, done)

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT

    try:
        with open(args.output, "a", encoding="utf-8", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=OUTPUT_FIELDS)

            for n, issns in enumerate(batches, 1):
                key = batch_key(issns)
                offset = cp["partial"].get(key, 0)
                n_journals = len({id(issn_to_journal[i]) for i in issns if i in issn_to_journal})
                print(f"[{n}/{len(batches)}] {len(issns)} ISSNs from {n_journals} journals "
                      f"({issns[0]} ... {issns[-1]})"
                      + (f" resuming at offset {offset}" if offset else ""))

                total = 0
                try:
                    while True:
                        rows = fetch_page(session, issns, offset, args)
                        for r in rows:
                            journal = issn_to_journal.get(r["issn"].upper(), {})
                            writer.writerow({
                                "issn": r["issn"], "venue": r["venue"],
                                "venue_title": r["venueTitle"], "br": r["br"],
                                "title": r["title"], "pub_date": r["pubDate"],
                                "doi": r["doi"],
                                "journal_title": journal.get("title", ""),
                                "dh_level": journal.get("dh_level", ""),
                                "source_file": journal.get("source_file", ""),
                            })
                        sync(out)                               # step 1
                        total += len(rows)
                        offset += len(rows)
                        cp["output_size"] = out.tell()
                        if len(rows) < args.page_size:          # last page
                            cp["partial"].pop(key, None)
                            done.update(issns)
                            save_checkpoint(cp_path, cp, done)  # step 2
                            break
                        cp["partial"][key] = offset
                        save_checkpoint(cp_path, cp, done)      # step 2
                        time.sleep(args.delay)
                except RuntimeError as e:
                    # Pages already saved stay saved; the next run resumes at "offset"
                    cp["failed"][key] = str(e)[:300]
                    save_checkpoint(cp_path, cp, done)
                    print(f"    FAILED: {e}", file=sys.stderr)
                    continue

                print(f"    {total} rows")
                time.sleep(args.delay)

    except KeyboardInterrupt:
        print("\nStopped. Progress is saved; run the same command again to resume.")
        sys.exit(130)

    failed = len(cp["failed"])
    print(f"Done. {len(done & issn_to_journal.keys())}/{total_issns} ISSNs complete. "
          f"Results in {args.output}"
          + (f"; {failed} batches failed (rerun the script to retry them)" if failed else ""))


if __name__ == "__main__":
    main()
