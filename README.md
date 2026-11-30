# Humanities and Digital Humanities Reference Lists: A Disciplinary Citing Analysis with OpenCitations

> **Status:** research project in progress. Method and structure below describe the planned analysis; results will be added as they are produced.

## Overview

This project analyses the **reference lists** of journal articles indexed in [OpenCitations](https://opencitations.net) to study how the **disciplinary nature of cited works** is evolving in the humanities.

Two corpora of citing publications are compared:

| Corpus | Definition | Journal classification source |
|---|---|---|
| **H** (Humanities) | Publications in OpenCitations published in journals classified as *Humanities* | [Scimago](https://www.scimagojr.com/) (Arts and Humanities subject area), [DOAJ](https://doaj.org/) |
| **DH** (Digital Humanities) | Publications in OpenCitations published in journals classified as *Digital Humanities* | [DH Journals list](https://dhjournals.github.io/list/) |

For each corpus, the project retrieves the works cited by these publications, assigns each cited work to a discipline, and tracks how the disciplinary mix of references changes over time.

## Motivation

Digital Humanities is often described as an interdisciplinary field, drawing on computer science, information science, linguistics, history, and other domains. If that is true, it should be visible in what DH articles cite. This project tests that idea with open citation data, and asks whether traditional humanities journals are showing a similar shift toward references from other disciplines.

## Research Questions

**Main research question**

> How is the disciplinary composition of reference lists evolving in Humanities journals compared with Digital Humanities journals, and are Humanities publications moving toward the interdisciplinary citing patterns observed in Digital Humanities?

**Sub-questions**

1. **Composition.** Which disciplines are most cited by publications in Humanities journals (H) and in Digital Humanities journals (DH)?
2. **Interdisciplinarity.** Do DH reference lists show a higher degree of disciplinary diversity than H reference lists?
3. **Temporal trend.** Is the share of references to non-humanities disciplines (e.g. computer science, social sciences, natural sciences) growing over time in H, in DH, or in both?
4. **Convergence.** Is the gap in disciplinary diversity between H and DH narrowing, widening, or stable over time?
5. **Cross-over.** How often do H publications cite DH venues, and how often do DH publications cite traditional humanities venues?

## Data Sources

- **[OpenCitations Index](https://opencitations.net/index)**: citation links between citing and cited works.
- **[OpenCitations Meta](https://opencitations.net/meta)**: bibliographic metadata (title, venue, ISSN, publication date, identifiers).
- **[Scimago Journal & Country Rank](https://www.scimagojr.com/)**: journal subject areas and categories.
- **[DOAJ](https://doaj.org/)**: open access journal directory, with subject classification.
- **[DH Journals list](https://dhjournals.github.io/list/)**: curated list of Digital Humanities journals.

## Methodology

1. **Journal selection.** Build the list of Humanities journals (Scimago, ERIH PLUS, DOAJ) and of DH journals (DH Journals list), using ISSN as the main key. Define how journals present in both lists are handled (e.g. a separate overlap group, or assigned to DH only).
2. **Citing publications.** Use OpenCitations Meta to select all publications in the selected journals, with their publication year.
3. **Reference retrieval.** Use the OpenCitations Index to retrieve the works cited by each selected publication.
4. **Discipline assignment.** Assign a discipline to each cited work through the ISSN of its venue (e.g. Scimago subject areas and categories). Cited works with no usable venue or classification are kept in an explicit *unclassified* category and reported, not silently dropped.
5. **Indicators.** For each corpus and each time window, compute:
   - share of references per discipline;
   - share of references outside the humanities;
   - diversity indices over the discipline distribution (e.g. Shannon entropy, Simpson index, Rao-Stirling diversity);
   - H-to-DH and DH-to-H citation flows.
6. **Temporal analysis.** Compare the indicators across years or multi-year windows, and test trends and group differences statistically.

The detailed Methodology is described step-by-step in the **humanities_vs_dh_references.ipynb** python notebook file. The scripts to run are stored in the `script/` directory. The results of each step produces in some occasions large files that could not be included in the following repository for data limitation sizes (the repository includes only data samples inside `data/` directory).
