#!/usr/bin/env python3
"""
Plot what the references of humanities and DH journals cite, by 5-year period.

Reads the enriched references dump produced by add_journal_info.py and creates
two figures:

  1. references_humanities_only.png
     Citing journals that are humanities only, with NO DH affinity
     (empty "dh_level").

  2. references_dh_related.png
     Citing journals in the DH list, one row per DH affinity of the citing
     journal (Exclusively, Significantly, Marginally, Mega-journal).

Each row of a figure has two panels, one stacked bar per period:

  left   SCImago area of the CITED journal, as % of all references in the
         period. A reference to a journal with several areas is split equally
         among them (fractional counting), so each bar sums to 100%. The most
         frequent areas get their own color; the rest is grouped as "Other
         SCImago areas". References with an ISSN not found in SCImago, and
         references with no ISSN at all (books, chapters, preprints...), are
         shown as separate gray segments. With --area-base scimago these two
         gray blocks are dropped and the bars show the split among
         references to SCImago journals only.

  right  DH affinity of the CITED journal, as % of all references in the
         period. Only references to journals in the DH list are shown, so a
         bar's height is the share of references that go to DH journals.

The number of references in each period is written above the bars.
Periods: 5-year blocks from --start to --end; a final block shorter than 5
years is merged into the previous one (1990-2025 gives 1990-1994, ...,
2015-2019, 2020-2025). The period of a reference is the publication year of
the citing entity ("creation_date").

The data behind both figures is also saved as a CSV, for inspection or for
re-plotting elsewhere.

Usage
  python plot_references.py references_enriched.csv -o plots/

Requires: pip install matplotlib
"""

import argparse
import csv
import os
import re
import sys
from collections import Counter, defaultdict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter

csv.field_size_limit(sys.maxsize)

YEAR_RE = re.compile(r"^\s*(\d{4})")

DH_LEVELS = ["Exclusively", "Significantly", "Marginally", "Mega-journal"]
HUM_ONLY = "Humanities only (no DH affinity)"

OTHER_AREAS = "Other SCImago areas"
NOT_IN_SCIMAGO = "ISSN not in SCImago"
NO_ISSN = "No ISSN (books, chapters, ...)"

# --------------------------------------------------------------------------- #
# Colors
# --------------------------------------------------------------------------- #
# Areas: categorical slots in a fixed order (color follows the area, so the
# same area has the same color in both figures); neutral grays for the
# residual categories.
AREA_SLOTS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100",
              "#e87ba4", "#008300", "#6250d6"]
RESIDUAL_COLORS = {OTHER_AREAS: "#8c8b85",
                   NOT_IN_SCIMAGO: "#c4c3bd",
                   NO_ISSN: "#e2e1dc"}
# DH affinity: one blue ramp, darker = stronger affinity; mega-journals are a
# different kind of venue, so they get their own hue.
DH_COLORS = {"Exclusively": "#104281",
             "Significantly": "#2a78d6",
             "Marginally": "#86b6ef",
             "Mega-journal": "#eb6834"}

SURFACE = "#ffffff"
TEXT_PRIMARY = "#0b0b0b"
TEXT_SECONDARY = "#52514e"
GRID = "#e4e3de"


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #

def make_periods(start, end, step):
    """[(1990, 1994), ..., (2020, 2025)]; a short final block is merged."""
    periods = []
    y = start
    while y <= end:
        periods.append([y, min(y + step - 1, end)])
        y += step
    if len(periods) > 1 and periods[-1][1] - periods[-1][0] + 1 < step:
        last = periods.pop()
        periods[-1][1] = last[1]
    return [tuple(p) for p in periods]


def period_label(p):
    return f"{p[0]}–{p[1]}"


def period_of(year, periods):
    for p in periods:
        if p[0] <= year <= p[1]:
            return p
    return None


# --------------------------------------------------------------------------- #
# Aggregation
# --------------------------------------------------------------------------- #

def split_values(value, sep=";"):
    return [v.strip() for v in value.split(sep) if v.strip()] if value else []


DH_RANK = {lvl: i for i, lvl in enumerate(DH_LEVELS)}


def strongest_level(value):
    """
    "Exclusively; Significantly" -> "Exclusively". Several levels appear when a
    venue in Meta carries the ISSNs of two journals of the DH list (e.g. a
    journal and the one that continued it); a journal has one level, so the
    strongest is kept.
    """
    levels = split_values(value)
    return min(levels, key=lambda l: DH_RANK.get(l, 99)) if levels else ""


def aggregate(path, periods):
    """
    Returns
      n[group][period]          number of references
      areas[group][period]      Counter area -> fractional count
      dh[group][period]         Counter cited DH level -> count
      area_totals               Counter area -> total over everything
      stats                     counters of skipped rows
    group is HUM_ONLY or one of the citing DH levels.
    """
    n = defaultdict(Counter)
    areas = defaultdict(lambda: defaultdict(Counter))
    dh = defaultdict(lambda: defaultdict(Counter))
    area_totals = Counter()
    stats = Counter()

    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            stats["rows"] += 1
            m = YEAR_RE.match(row.get("creation_date") or "")
            if not m:
                stats["no date"] += 1
                continue
            period = period_of(int(m.group(1)), periods)
            if period is None:
                stats["outside the periods"] += 1
                continue

            group = strongest_level(row.get("dh_level")) or HUM_ONLY

            n[group][period] += 1

            # Area of the cited journal (fractional counting)
            cited_areas = split_values(row.get("cited_scimago_areas"))
            if cited_areas:
                w = 1 / len(cited_areas)
                for a in cited_areas:
                    areas[group][period][a] += w
                    area_totals[a] += w
            elif (row.get("cited_issn") or "").strip():
                areas[group][period][NOT_IN_SCIMAGO] += 1
            else:
                areas[group][period][NO_ISSN] += 1

            # DH affinity of the cited journal
            level = strongest_level(row.get("cited_dh_level"))
            if level:
                dh[group][period][level] += 1

    return n, areas, dh, area_totals, stats


def area_categories(area_totals, top):
    """Top areas (fixed colors, by overall frequency) + residual categories."""
    named = [a for a, _ in area_totals.most_common(top)]
    return named, named + [OTHER_AREAS, NOT_IN_SCIMAGO, NO_ISSN]


def collapse_areas(counter, named):
    out = Counter()
    for area, v in counter.items():
        if area in named or area in (NOT_IN_SCIMAGO, NO_ISSN):
            out[area] += v
        else:
            out[OTHER_AREAS] += v
    return out


# --------------------------------------------------------------------------- #
# Plotting
# --------------------------------------------------------------------------- #

def style_axes(ax):
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(TEXT_SECONDARY)
    ax.tick_params(colors=TEXT_SECONDARY, labelsize=9, length=0)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}%"))


def stacked_bars(ax, periods, totals, shares, categories, colors, annotate_n):
    """shares[period][category] = percent of the period's references."""
    x = range(len(periods))
    bottoms = [0.0] * len(periods)
    for cat in categories:
        heights = [shares[p].get(cat, 0.0) for p in periods]
        if not any(heights):
            continue
        ax.bar(x, heights, bottom=bottoms, width=0.68, color=colors[cat],
               edgecolor=SURFACE, linewidth=1.2, label=cat)
        bottoms = [b + h for b, h in zip(bottoms, heights)]
    ax.set_xticks(list(x))
    ax.set_xticklabels([period_label(p) for p in periods])
    top = max(bottoms) if any(bottoms) else 1
    ax.set_ylim(0, top * 1.12 if top < 100 else 108)
    if annotate_n:
        for i, p in enumerate(periods):
            ax.text(i, bottoms[i] + top * 0.015, f"n={totals.get(p, 0):,}",
                    ha="center", va="bottom", fontsize=7.5, color=TEXT_SECONDARY)


def draw_figure(groups, periods, n, areas, dh, named, area_cats, title, out_path,
                area_base="all"):
    area_colors = {a: AREA_SLOTS[i] for i, a in enumerate(named)}
    area_colors.update(RESIDUAL_COLORS)

    rows = len(groups)
    fig, axes = plt.subplots(rows, 2, figsize=(14, 3.4 * rows + 1.6),
                             squeeze=False, constrained_layout=True,
                             facecolor=SURFACE)
    fig.suptitle(title, fontsize=14, color=TEXT_PRIMARY, x=0.01, ha="left",
                 fontweight="bold")

    plotted_dh = set()
    for r, group in enumerate(groups):
        totals = n[group]
        area_totals = {}
        area_shares, dh_shares = {}, {}
        for p in periods:
            tot = totals.get(p, 0)
            collapsed = collapse_areas(areas[group][p], named)
            if area_base == "scimago":
                # Only references to journals in SCImago form the 100%
                collapsed.pop(NOT_IN_SCIMAGO, None)
                collapsed.pop(NO_ISSN, None)
                area_tot = sum(collapsed.values())
            else:
                area_tot = tot
            area_totals[p] = round(area_tot)
            area_shares[p] = ({k: 100 * v / area_tot for k, v in collapsed.items()}
                              if area_tot else {})
            dh_shares[p] = {k: 100 * v / tot for k, v in dh[group][p].items()} if tot else {}
            plotted_dh.update(dh[group][p])

        ax_a, ax_d = axes[r]
        style_axes(ax_a)
        style_axes(ax_d)
        stacked_bars(ax_a, periods, area_totals, area_shares, area_cats, area_colors, True)
        dh_cats = DH_LEVELS + sorted(set(dh_shares_keys(dh_shares)) - set(DH_LEVELS))
        dh_colors = {**{c: "#5f5e5a" for c in dh_cats}, **DH_COLORS}
        stacked_bars(ax_d, periods, totals, dh_shares, dh_cats, dh_colors, False)

        label = group if group == HUM_ONLY else f"Citing journals: DH affinity “{group}”"
        area_title = ("Cited journals by SCImago area (references to SCImago journals only)"
                      if area_base == "scimago" else "Cited journals by SCImago area")
        ax_a.set_title(f"{label}\n{area_title}",
                       loc="left", fontsize=10.5, color=TEXT_PRIMARY)
        ax_d.set_title(f"{label}\nCited journals in the DH list, by DH affinity",
                       loc="left", fontsize=10.5, color=TEXT_PRIMARY)
        ax_a.set_ylabel("% of references", fontsize=9, color=TEXT_SECONDARY)
        ax_d.set_ylabel("% of references", fontsize=9, color=TEXT_SECONDARY)

    # One legend per column, under the bottom row
    area_handles = [Patch(color=area_colors[c], label=c) for c in area_cats]
    dh_present = [c for c in DH_LEVELS if c in plotted_dh] + \
                 sorted(plotted_dh - set(DH_LEVELS))
    dh_handles = [Patch(color=DH_COLORS.get(c, "#5f5e5a"), label=c) for c in dh_present]
    for ax, handles in ((axes[-1][0], area_handles), (axes[-1][1], dh_handles)):
        if handles:
            ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(0, -0.14),
                      ncol=2, frameon=False, fontsize=8.5, labelcolor=TEXT_PRIMARY,
                      handlelength=1.2, columnspacing=1.5)

    fig.savefig(out_path, dpi=200, facecolor=SURFACE)
    plt.close(fig)
    print(f"Saved {out_path}")


def dh_shares_keys(dh_shares):
    return {k for shares in dh_shares.values() for k in shares}


# --------------------------------------------------------------------------- #
# Data table
# --------------------------------------------------------------------------- #

def write_table(path, groups, periods, n, areas, dh, named):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["citing_group", "period", "n_references", "measure",
                    "category", "references", "percent"])
        for group in groups:
            for p in periods:
                tot = n[group].get(p, 0)
                for measure, counter in (
                        ("cited_scimago_area", collapse_areas(areas[group][p], named)),
                        ("cited_dh_level", dh[group][p])):
                    for cat, v in sorted(counter.items(), key=lambda kv: -kv[1]):
                        w.writerow([group, period_label(p), tot, measure, cat,
                                    round(v, 2), round(100 * v / tot, 2) if tot else ""])
    print(f"Saved {path}")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("references", help="CSV produced by add_journal_info.py")
    ap.add_argument("-o", "--outdir", default="plots")
    ap.add_argument("--start", type=int, default=1991)
    ap.add_argument("--end", type=int, default=2025)
    ap.add_argument("--step", type=int, default=5, help="years per period (default 5)")
    ap.add_argument("--area-base", choices=["all", "scimago"], default="all",
                    help="100%% of the area bars: 'all' references (default), or only "
                         "references to journals in SCImago, dropping the gray "
                         "'no ISSN' and 'not in SCImago' blocks")
    ap.add_argument("--top-areas", type=int, default=7,
                    help="SCImago areas with their own color (max 7, default 7)")
    args = ap.parse_args()
    top = max(1, min(args.top_areas, len(AREA_SLOTS)))

    os.makedirs(args.outdir, exist_ok=True)
    periods = make_periods(args.start, args.end, args.step)
    print("Periods:", ", ".join(period_label(p) for p in periods))

    n, areas, dh, area_totals, stats = aggregate(args.references, periods)
    print(f"Read {stats['rows']:,} references; skipped {stats['no date']:,} with no "
          f"date and {stats['outside the periods']:,} outside {args.start}–{args.end}")

    named, area_cats = area_categories(area_totals, top)
    if args.area_base == "scimago":
        area_cats = [c for c in area_cats if c not in (NOT_IN_SCIMAGO, NO_ISSN)]
    dh_groups = [g for g in DH_LEVELS if g in n] + \
                sorted(g for g in n if g not in DH_LEVELS and g != HUM_ONLY)

    for group in [HUM_ONLY] + dh_groups:
        print(f"  {group}: {sum(n[group].values()):,} references")

    if HUM_ONLY in n:
        draw_figure([HUM_ONLY], periods, n, areas, dh, named, area_cats,
                    "What humanities journals with no DH affinity cite",
                    os.path.join(args.outdir, "references_humanities_only.png"),
                    args.area_base)
    else:
        print("No references from humanities-only citing journals; figure 1 skipped")

    if dh_groups:
        draw_figure(dh_groups, periods, n, areas, dh, named, area_cats,
                    "What DH-related journals cite, by DH affinity of the citing journal",
                    os.path.join(args.outdir, "references_dh_related.png"),
                    args.area_base)
    else:
        print("No references from DH-related citing journals; figure 2 skipped")

    write_table(os.path.join(args.outdir, "plot_data.csv"),
                ([HUM_ONLY] if HUM_ONLY in n else []) + dh_groups,
                periods, n, areas, dh, named)


if __name__ == "__main__":
    main()
