#!/usr/bin/env python3
"""
Retrieve the references (cited entities) of the bibliographic resources found
by fetch_meta_by_issn.py, using the OpenCitations Index SPARQL endpoint.

Every resource in the input CSV (column "br", an OMID such as
https://w3id.org/oc/meta/br/06010000636) is used as the CITING entity, and the
script collects all the entities it cites. Each output row is one citation.

To be gentle with the endpoint, the script:
  - puts a limited number of OMIDs in each query (--batch-size, default 50)
  - pages through large results with LIMIT/OFFSET (--page-size)
  - waits between requests (--delay) and backs off when an error occurs
  - saves a checkpoint after every page of results, so it can be stopped at
    any moment (Ctrl+C, crash, lost connection) and resumed by running the
    same command again, without losing or duplicating results

Usage
  python fetch_references.py meta_resources.csv -o references.csv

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

ENDPOINT = "https://sparql.opencitations.net/index"
USER_AGENT = "journal-references-harvester/1.0 (python-requests)"
OMID_RE = re.compile(r"^https://w3id\.org/oc/meta/br/[0-9]+$")

QUERY_TEMPLATE = """
PREFIX cito: <http://purl.org/spar/cito/>

SELECT ?citation ?citing ?cited
WHERE {{
  VALUES ?citing {{ {values} }}

  ?citation cito:hasCitingEntity ?citing ;
            cito:hasCitedEntity  ?cited .
}}
ORDER BY ?citation
LIMIT {limit}
OFFSET {offset}
"""

SPARQL_VARS = ["citation", "citing", "cited"]
# creation_date is the publication date of the citing entity, taken from the
# "pub_date" column of the input (it is not stored in the Index triplestore)
OUTPUT_FIELDS = ["citing_br", "cited_br", "oci", "citation", "creation_date",
                 "citing_issn", "journal_title", "dh_level", "source_file"]


# --------------------------------------------------------------------------- #
# Input
# --------------------------------------------------------------------------- #

def read_citing(paths):
    """
    Return the unique citing OMIDs, in file order, and a map OMID -> context
    (journal info from the first row where the OMID appears; a resource with
    several DOIs appears on several rows in the input).
    """
    order, context, skipped = [], {}, 0
    for path in paths:
        with open(path, encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                br = (row.get("br") or "").strip()
                if not OMID_RE.match(br):
                    skipped += br != ""
                    continue
                if br not in context:
                    order.append(br)
                    context[br] = {
                        "creation_date": row.get("pub_date", ""),
                        "citing_issn": row.get("issn", ""),
                        "journal_title": row.get("journal_title", ""),
                        "dh_level": row.get("dh_level", ""),
                        "source_file": row.get("source_file", ""),
                    }
    if skipped:
        print(f"Skipped {skipped} rows whose 'br' is not a Meta OMID", file=sys.stderr)
    return order, context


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


def oci_from_iri(iri):
    """https://w3id.org/oc/index/ci/0601-0602 -> 0601-0602"""
    return iri.rsplit("/", 1)[-1] if iri else ""


# --------------------------------------------------------------------------- #
# Checkpoint
# --------------------------------------------------------------------------- #
#
# Saved after EVERY page:
#   {"output_size": bytes of the output CSV that are complete,
#    "done":    [citing OMIDs fully processed],
#    "partial": {"omid|omid|...": next offset},
#    "failed":  {"omid|omid|...": error}}
#
# Rows are written and flushed first, then the checkpoint is replaced
# atomically. On restart the output is truncated to "output_size", so a page
# written but not yet checkpointed is fetched again, never duplicated.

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
# Main
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+",
                    help="CSV file(s) produced by fetch_meta_by_issn.py")
    ap.add_argument("-o", "--output", default="references.csv")
    ap.add_argument("--checkpoint", default=None,
                    help="checkpoint file (default: <output>.checkpoint.json)")
    ap.add_argument("--batch-size", type=int, default=50,
                    help="max citing OMIDs per query (default 50)")
    ap.add_argument("--page-size", type=int, default=10000,
                    help="rows per page (default 10000)")
    ap.add_argument("--delay", type=float, default=1.0,
                    help="seconds to wait between requests (default 1)")
    ap.add_argument("--timeout", type=int, default=120,
                    help="HTTP timeout in seconds (default 120)")
    ap.add_argument("--max-retries", type=int, default=5)
    args = ap.parse_args()
    cp_path = args.checkpoint or args.output + ".checkpoint.json"

    omids, context = read_citing(args.inputs)
    cp = load_checkpoint(cp_path)
    done = set(cp["done"])
    cp["failed"] = {}  # failed batches are retried on every run
    batches = make_batches(omids, args.batch_size, done, list(cp["partial"]))
    print(f"{len(omids)} citing resources, {len(done)} already done; "
          f"{len(batches)} batches of up to {args.batch_size} to run"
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
        with open(args.output, "w", encoding="utf-8", newline="") as f:
            csv.DictWriter(f, fieldnames=OUTPUT_FIELDS).writeheader()
            sync(f)
        cp["output_size"] = os.path.getsize(args.output)
        save_checkpoint(cp_path, cp, done)

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    n_refs = 0

    try:
        with open(args.output, "a", encoding="utf-8", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=OUTPUT_FIELDS)

            for n, batch in enumerate(batches, 1):
                key = "|".join(batch)
                offset = cp["partial"].get(key, 0)
                print(f"[{n}/{len(batches)}] {len(batch)} citing resources"
                      + (f", resuming at offset {offset}" if offset else ""))

                total = 0
                try:
                    while True:
                        rows = fetch_page(session, batch, offset, args)
                        for r in rows:
                            ctx = context.get(r["citing"], {})
                            writer.writerow({
                                "citing_br": r["citing"],
                                "cited_br": r["cited"],
                                "oci": oci_from_iri(r["citation"]),
                                "citation": r["citation"],
                                **ctx,
                            })
                        sync(out)
                        total += len(rows)
                        offset += len(rows)
                        cp["output_size"] = out.tell()
                        if len(rows) < args.page_size:
                            cp["partial"].pop(key, None)
                            done.update(batch)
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

                n_refs += total
                print(f"    {total} references")
                time.sleep(args.delay)

    except KeyboardInterrupt:
        print("\nStopped. Progress is saved; run the same command again to resume.")
        sys.exit(130)

    failed = len(cp["failed"])
    print(f"Done. {len(done & context.keys())}/{len(omids)} citing resources complete, "
          f"{n_refs} references added this run. Results in {args.output}"
          + (f"; {failed} batches failed (rerun the script to retry them)" if failed else ""))


if __name__ == "__main__":
    main()
