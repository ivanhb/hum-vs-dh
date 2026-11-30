#!/usr/bin/env python3
"""
Plot what the references of humanities and DH journals cite, by 5-year period.

Reads the enriched references dump produced by step4b_add_j_category.py and
creates two figures:

  1. references_humanities_only.png
     Citing journals that are humanities only, with NO DH affinity
     (empty "dh_level").

  2. references_dh_related.png
     Citing journals in the DH list, one row per DH affinity of the citing
     journal (Exclusively, Significantly, Marginally, Mega-journal).

Each row of a figure has two panels by default, one stacked bar per period:

  left   RESEARCH FIELD of the CITED journal, as % of all references in the
         period. SCImago and DOAJ are merged into seven broad fields (Arts &
         Humanities, Social Sciences, Computer Science, Natural Sciences &
         Mathematics, Engineering & Technology, Life & Health Sciences,
         Multidisciplinary & General). The SCImago areas are used when the
         journal is in SCImago; otherwise the DOAJ subjects (Library of
         Congress classes) are used, with the same humanities rules as
         step1_jmerge.py. A journal in several fields is split equally among
         them (fractional counting), so each bar sums to 100%. References whose
         cited ISSN is in neither source, and references with no ISSN at all
         (books, chapters, preprints...), are shown as separate gray segments.
         With --class-base classified these two gray blocks are dropped.

  right  DH affinity of the CITED journal, as % of all references in the
         period. Only references to journals in the DH list are shown, so a
         bar's height is the share of references that go to DH journals.

--classifications can replace or add to the left panel: 'scimago' (SCImago
areas as they are) and 'doaj' (top-level DOAJ/LCC class), e.g.
--classifications scimago,doaj for one panel each.

The number of references in each period is written above the bars.
Periods: 5-year blocks from --start to --end; a final block shorter than 5
years is merged into the previous one (1990-2025 gives 1990-1994, ...,
2015-2019, 2020-2025; the default 1991-2025 gives seven full blocks). The
period of a reference is the publication year of the citing entity
("creation_date").

The data behind the figures is also saved as a CSV, for inspection or for
re-plotting elsewhere.

Usage
  python step5_plot.py references_enriched.csv -o plots/
  python step5_plot.py references_enriched.csv -o plots/ --classifications scimago,doaj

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

NO_ISSN = "No ISSN (books, chapters, ...)"


# --------------------------------------------------------------------------- #
# Classifications of the cited journal
# --------------------------------------------------------------------------- #
# Each one has a function that turns a reference row into the list of
# categories of the cited journal (empty if the source does not classify it),
# the names of the residual categories, and, for "field", a fixed list of
# categories in stacking order.

def unique(values):
    out = []
    for v in values:
        if v and v not in out:
            out.append(v)
    return out


def scimago_areas(row):
    return unique(split_values(row.get("cited_scimago_areas"), ";"))


def doaj_subjects(row):
    return unique(split_values(row.get("cited_doaj_subjects"), "|"))


def doaj_class(subject):
    """'Language and Literature: Philology. Linguistics' -> 'Language and Literature'"""
    return subject.split(":", 1)[0].strip()


# ---- Broad research fields shared by SCImago and DOAJ ---------------------- #

HUM = "Arts & Humanities"
SOC = "Social Sciences (incl. Psychology, Economics, LIS)"
CS = "Computer Science"
NAT = "Natural Sciences & Mathematics"
ENG = "Engineering & Technology"
LIFE = "Life & Health Sciences"
MULTI = "Multidisciplinary & General"
FIELDS = [HUM, SOC, CS, NAT, ENG, LIFE, MULTI]

# The 27 SCImago subject areas
SCIMAGO_TO_FIELD = {
    "Arts and Humanities": HUM,
    "Social Sciences": SOC,
    "Psychology": SOC,
    "Economics, Econometrics and Finance": SOC,
    "Business, Management and Accounting": SOC,
    "Decision Sciences": SOC,
    "Computer Science": CS,
    "Mathematics": NAT,
    "Physics and Astronomy": NAT,
    "Chemistry": NAT,
    "Earth and Planetary Sciences": NAT,
    "Environmental Science": NAT,
    "Engineering": ENG,
    "Chemical Engineering": ENG,
    "Materials Science": ENG,
    "Energy": ENG,
    "Medicine": LIFE,
    "Nursing": LIFE,
    "Health Professions": LIFE,
    "Dentistry": LIFE,
    "Veterinary": LIFE,
    "Neuroscience": LIFE,
    "Pharmacology, Toxicology and Pharmaceutics": LIFE,
    "Immunology and Microbiology": LIFE,
    "Biochemistry, Genetics and Molecular Biology": LIFE,
    "Agricultural and Biological Sciences": LIFE,
    "Multidisciplinary": MULTI,
}

# Same humanities rules as step1_jmerge.py / step4b_add_j_category.py
DOAJ_HUMANITIES_CLASSES = {
    "Language and Literature",
    "History (General) and history of Europe",
    "History America",
    "Auxiliary sciences of history",
    "Fine Arts",
    "Music and books on Music",
    "Philosophy. Psychology. Religion",
}
DOAJ_EXCLUDED_SUBDIVISIONS = {("Philosophy. Psychology. Religion", "Psychology")}
DOAJ_EXTRA_SUBDIVISIONS = {
    ("Geography. Anthropology. Recreation", "Folklore"),
    ("Geography. Anthropology. Recreation", "Manners and customs (General)"),
    ("General Works", "History of scholarship and learning. The humanities"),
}

# Top-level LCC classes of DOAJ that are not humanities
DOAJ_CLASS_TO_FIELD = {
    "Philosophy. Psychology. Religion": SOC,     # i.e. the Psychology subdivision
    "Geography. Anthropology. Recreation": SOC,
    "Social Sciences": SOC,
    "Political science": SOC,
    "Law": SOC,
    "Education": SOC,
    "Bibliography. Library science. Information resources": SOC,  # LIS, as in SCImago
    "Science": NAT,
    "Medicine": LIFE,
    "Agriculture": LIFE,
    "Technology": ENG,
    "Military Science": ENG,
    "Naval Science": ENG,
    "General Works": MULTI,
}
# Subdivisions of "Science" that belong to other fields
DOAJ_SCIENCE_LIFE = ("Biology", "Botany", "Zoology", "Microbiology", "Physiology",
                     "Human anatomy", "Natural history")
DOAJ_COMPUTING = ("Electronic computers. Computer science",)


def doaj_field(subject):
    parts = [p.strip() for p in subject.split(":")]
    top, sub = parts[0], (parts[1] if len(parts) > 1 else None)
    if sub and (top, sub) in DOAJ_EXTRA_SUBDIVISIONS:
        return HUM
    if top in DOAJ_HUMANITIES_CLASSES and (top, sub) not in DOAJ_EXCLUDED_SUBDIVISIONS:
        return HUM
    if any(c in subject for c in DOAJ_COMPUTING):
        return CS
    if top == "Science" and sub and sub.startswith(DOAJ_SCIENCE_LIFE):
        return LIFE
    return DOAJ_CLASS_TO_FIELD.get(top, MULTI)


FIELD_SOURCE_USED = Counter()   # how many references were classified by each source


def research_field(row):
    """SCImago areas when the journal is in SCImago, otherwise DOAJ subjects."""
    areas = scimago_areas(row)
    if areas:
        FIELD_SOURCE_USED["SCImago"] += 1
        return unique(SCIMAGO_TO_FIELD.get(a, MULTI) for a in areas)
    subjects = doaj_subjects(row)
    if subjects:
        FIELD_SOURCE_USED["DOAJ"] += 1
        return unique(doaj_field(s) for s in subjects)
    return []


CLASSIFICATIONS = {
    "field": {
        "categorize": research_field,
        "fixed": FIELDS,
        "title": "Cited journals by research field (SCImago, else DOAJ)",
        "other": "Other fields",
        "not_in": "ISSN in neither SCImago nor DOAJ",
        "measure": "cited_field",
    },
    "scimago": {
        "categorize": scimago_areas,
        "title": "Cited journals by SCImago area",
        "other": "Other SCImago areas",
        "not_in": "ISSN not in SCImago",
        "measure": "cited_scimago_area",
    },
    "doaj": {
        "categorize": lambda row: unique(doaj_class(s) for s in doaj_subjects(row)),
        "title": "Cited journals by DOAJ subject (LCC class)",
        "other": "Other DOAJ classes",
        "not_in": "ISSN not in DOAJ",
        "measure": "cited_doaj_class",
    },
}


# --------------------------------------------------------------------------- #
# Colors
# --------------------------------------------------------------------------- #
# Categories: slots in a fixed order (color follows the category, so the same
# area has the same color in both figures); neutral grays for the residual
# categories. Each classification panel has its own legend.
CLASS_SLOTS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100",
               "#e87ba4", "#008300", "#6250d6"]
OTHER_COLOR = "#8c8b85"
NOT_IN_COLOR = "#c4c3bd"
NO_ISSN_COLOR = "#e2e1dc"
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


def aggregate(path, periods, class_keys):
    """
    Returns
      n[group][period]                 number of references
      cls[key][group][period]          Counter category -> fractional count
      dh[group][period]                Counter cited DH level -> count
      cls_totals[key]                  Counter category -> total over everything
      stats                            counters of skipped rows
    group is HUM_ONLY or one of the citing DH levels; key is a classification.
    """
    n = defaultdict(Counter)
    cls = {k: defaultdict(lambda: defaultdict(Counter)) for k in class_keys}
    dh = defaultdict(lambda: defaultdict(Counter))
    cls_totals = {k: Counter() for k in class_keys}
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
            has_issn = bool((row.get("cited_issn") or "").strip())

            # Classification of the cited journal (fractional counting)
            for key in class_keys:
                spec = CLASSIFICATIONS[key]
                cats = spec["categorize"](row)
                counter = cls[key][group][period]
                if cats:
                    w = 1 / len(cats)
                    for c in cats:
                        counter[c] += w
                        cls_totals[key][c] += w
                elif has_issn:
                    counter[spec["not_in"]] += 1
                else:
                    counter[NO_ISSN] += 1

            # DH affinity of the cited journal
            level = strongest_level(row.get("cited_dh_level"))
            if level:
                dh[group][period][level] += 1

    return n, cls, dh, cls_totals, stats


def class_categories(totals, spec, top, class_base):
    """Top categories (fixed colors, by overall frequency) + residual ones."""
    if spec.get("fixed"):
        named = list(spec["fixed"])
        cats = named + ([spec["other"]] if set(totals) - set(named) else [])
    else:
        named = [c for c, _ in totals.most_common(top)]
        cats = named + [spec["other"]]
    if class_base == "all":
        cats += [spec["not_in"], NO_ISSN]
    colors = {c: CLASS_SLOTS[i] for i, c in enumerate(named)}
    colors.update({spec["other"]: OTHER_COLOR, spec["not_in"]: NOT_IN_COLOR,
                   NO_ISSN: NO_ISSN_COLOR})
    return named, cats, colors


def collapse(counter, named, spec):
    out = Counter()
    for cat, v in counter.items():
        if cat in named or cat in (spec["not_in"], NO_ISSN):
            out[cat] += v
        else:
            out[spec["other"]] += v
    return out


# --------------------------------------------------------------------------- #
# Plotting
# --------------------------------------------------------------------------- #

def style_axes(ax):
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(TEXT_SECONDARY)
    ax.tick_params(colors=TEXT_SECONDARY, labelsize=8.5, length=0)
    ax.tick_params(axis="x", labelrotation=0)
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
    ax.set_xticklabels([period_label(p).replace("–", "–\n") for p in periods])
    top = max(bottoms) if any(bottoms) else 1
    ax.set_ylim(0, top * 1.12 if top < 100 else 108)
    if annotate_n:
        for i, p in enumerate(periods):
            ax.text(i, bottoms[i] + top * 0.015, f"n={totals.get(p, 0):,}",
                    ha="center", va="bottom", fontsize=7, color=TEXT_SECONDARY)


def class_shares(counter, tot, named, spec, class_base):
    """Percent shares of one period and the total they are a percent of."""
    collapsed = collapse(counter, named, spec)
    if class_base == "classified":
        collapsed.pop(spec["not_in"], None)
        collapsed.pop(NO_ISSN, None)
        base = sum(collapsed.values())
    else:
        base = tot
    shares = {k: 100 * v / base for k, v in collapsed.items()} if base else {}
    return shares, base


def draw_figure(groups, periods, n, cls, dh, class_info, title, out_path, class_base):
    keys = list(class_info)
    ncols = len(keys) + 1
    rows = len(groups)
    fig, axes = plt.subplots(rows, ncols, figsize=(max(14, 6.2 * ncols), 3.6 * rows + 2.2),
                             squeeze=False, constrained_layout=True,
                             facecolor=SURFACE)
    fig.suptitle(title, fontsize=14, color=TEXT_PRIMARY, x=0.01, ha="left",
                 fontweight="bold")
    suffix = " (classified references only)" if class_base == "classified" else ""

    plotted_dh = set()
    for r, group in enumerate(groups):
        totals = n[group]
        label = group if group == HUM_ONLY else f"Citing journals: DH affinity “{group}”"

        for c, key in enumerate(keys):
            spec = CLASSIFICATIONS[key]
            named, cats, colors = class_info[key]
            shares, bases = {}, {}
            for p in periods:
                shares[p], base = class_shares(cls[key][group][p], totals.get(p, 0),
                                               named, spec, class_base)
                bases[p] = round(base)
            ax = axes[r][c]
            style_axes(ax)
            stacked_bars(ax, periods, bases, shares, cats, colors, True)
            ax.set_title(f"{label}\n{spec['title']}{suffix}",
                         loc="left", fontsize=10, color=TEXT_PRIMARY)
            ax.set_ylabel("% of references", fontsize=9, color=TEXT_SECONDARY)

        dh_shares = {}
        for p in periods:
            tot = totals.get(p, 0)
            dh_shares[p] = {k: 100 * v / tot for k, v in dh[group][p].items()} if tot else {}
            plotted_dh.update(dh[group][p])
        dh_cats = DH_LEVELS + sorted({k for s in dh_shares.values() for k in s}
                                     - set(DH_LEVELS))
        dh_colors = {**{c: "#5f5e5a" for c in dh_cats}, **DH_COLORS}
        ax = axes[r][-1]
        style_axes(ax)
        stacked_bars(ax, periods, totals, dh_shares, dh_cats, dh_colors, False)
        ax.set_title(f"{label}\nCited journals in the DH list, by DH affinity",
                     loc="left", fontsize=10, color=TEXT_PRIMARY)
        ax.set_ylabel("% of references", fontsize=9, color=TEXT_SECONDARY)

    # One legend per column, under the bottom row
    legends = []
    for c, key in enumerate(keys):
        _, cats, colors = class_info[key]
        legends.append((axes[-1][c], [Patch(color=colors[k], label=k) for k in cats]))
    dh_present = [c for c in DH_LEVELS if c in plotted_dh] + \
                 sorted(plotted_dh - set(DH_LEVELS))
    legends.append((axes[-1][-1], [Patch(color=DH_COLORS.get(c, "#5f5e5a"), label=c)
                                   for c in dh_present]))
    for ax, handles in legends:
        if handles:
            ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(0, -0.2),
                      ncol=2 if ncols <= 2 else 1, frameon=False, fontsize=8.5, labelcolor=TEXT_PRIMARY,
                      handlelength=1.2)

    fig.savefig(out_path, dpi=200, facecolor=SURFACE)
    plt.close(fig)
    print(f"Saved {out_path}")


# --------------------------------------------------------------------------- #
# Data table
# --------------------------------------------------------------------------- #

def write_table(path, groups, periods, n, cls, dh, class_info):
    """Percentages over all references of the period (the --class-base all view)."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["citing_group", "period", "n_references", "measure",
                    "category", "references", "percent"])
        for group in groups:
            for p in periods:
                tot = n[group].get(p, 0)
                counters = [(CLASSIFICATIONS[k]["measure"],
                             collapse(cls[k][group][p], class_info[k][0], CLASSIFICATIONS[k]))
                            for k in class_info]
                counters.append(("cited_dh_level", dh[group][p]))
                for measure, counter in counters:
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
    ap.add_argument("references", help="CSV produced by step4b_add_j_category.py")
    ap.add_argument("-o", "--outdir", default="plots")
    ap.add_argument("--start", type=int, default=1991)
    ap.add_argument("--end", type=int, default=2025)
    ap.add_argument("--step", type=int, default=5, help="years per period (default 5)")
    ap.add_argument("--classifications", default="field",
                    help="comma-separated classification panels to draw, from "
                         "'field' (SCImago and DOAJ merged into broad research "
                         "fields), 'scimago' and 'doaj' (default: field)")
    ap.add_argument("--class-base", "--area-base", dest="class_base",
                    choices=["all", "classified", "scimago"], default="all",
                    help="100%% of the classification bars: 'all' references "
                         "(default), or only the references the source classifies "
                         "('classified'; 'scimago' is kept as an alias), dropping "
                         "the gray 'no ISSN' and 'not in ...' blocks")
    ap.add_argument("--top-classes", "--top-areas", dest="top", type=int, default=7,
                    help="areas/classes with their own color in each panel "
                         "(max 7, default 7)")
    args = ap.parse_args()
    top = max(1, min(args.top, len(CLASS_SLOTS)))
    class_base = "classified" if args.class_base == "scimago" else args.class_base

    class_keys = [k.strip().lower() for k in args.classifications.split(",") if k.strip()]
    unknown = [k for k in class_keys if k not in CLASSIFICATIONS]
    if unknown or not class_keys:
        sys.exit(f"--classifications: use one or more of {', '.join(CLASSIFICATIONS)}")

    os.makedirs(args.outdir, exist_ok=True)
    periods = make_periods(args.start, args.end, args.step)
    print("Periods:", ", ".join(period_label(p) for p in periods))

    n, cls, dh, cls_totals, stats = aggregate(args.references, periods, class_keys)
    print(f"Read {stats['rows']:,} references; skipped {stats['no date']:,} with no "
          f"date and {stats['outside the periods']:,} outside {args.start}–{args.end}")

    if FIELD_SOURCE_USED:
        print(f"Research field taken from SCImago for {FIELD_SOURCE_USED['SCImago']:,} "
              f"references and from DOAJ for {FIELD_SOURCE_USED['DOAJ']:,}")
    class_info = {k: class_categories(cls_totals[k], CLASSIFICATIONS[k], top, class_base)
                  for k in class_keys}
    dh_groups = [g for g in DH_LEVELS if g in n] + \
                sorted(g for g in n if g not in DH_LEVELS and g != HUM_ONLY)

    for group in [HUM_ONLY] + dh_groups:
        print(f"  {group}: {sum(n[group].values()):,} references")

    if HUM_ONLY in n:
        draw_figure([HUM_ONLY], periods, n, cls, dh, class_info,
                    "What humanities journals with no DH affinity cite",
                    os.path.join(args.outdir, "references_humanities_only.png"),
                    class_base)
    else:
        print("No references from humanities-only citing journals; figure 1 skipped")

    if dh_groups:
        draw_figure(dh_groups, periods, n, cls, dh, class_info,
                    "What DH-related journals cite, by DH affinity of the citing journal",
                    os.path.join(args.outdir, "references_dh_related.png"),
                    class_base)
    else:
        print("No references from DH-related citing journals; figure 2 skipped")

    write_table(os.path.join(args.outdir, "plot_data.csv"),
                ([HUM_ONLY] if HUM_ONLY in n else []) + dh_groups,
                periods, n, cls, dh, class_info)


if __name__ == "__main__":
    main()
