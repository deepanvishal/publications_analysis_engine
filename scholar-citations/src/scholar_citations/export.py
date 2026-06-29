"""Export layer.

Turns ``data/enriched.json`` (from :mod:`scholar_citations.enrich`) into a
flat, human-readable ``output/citations_report.csv`` — one row per citing
paper — and prints a coverage summary to stdout.

List/struct fields (affiliations, institution types, countries, contexts) are
flattened to semicolon-separated strings rather than raw JSON so the CSV opens
cleanly in a spreadsheet.
"""

from __future__ import annotations

import csv
import json
import logging
import sys
from typing import Any

from . import config

log = logging.getLogger("scholar_citations.export")

CSV_COLUMNS = [
    "citing_title",
    "citing_authors",
    "citing_year",
    "cited_my_paper(s)",
    "author_affiliations",
    "affiliation_types",
    "countries",
    "citation_context",
    "source_of_data",
    "match_confidence",
    "resolved",
]

# OpenAlex institution.type -> our coarse bucket.
_TYPE_BUCKET = {
    "education": "university",
    "company": "company",
}


def _join(values: list[str]) -> str:
    """Semicolon-join, dropping blanks/dupes while preserving order."""
    seen: dict[str, None] = {}
    for v in values:
        v = (v or "").strip()
        if v and v not in seen:
            seen[v] = None
    return "; ".join(seen)


def _authors_str(authors: Any) -> str:
    if isinstance(authors, list):
        return _join([str(a) for a in authors])
    return (authors or "").strip()


def _affiliations(paper: dict[str, Any]) -> str:
    names: list[str] = []
    names.extend(paper.get("crossref_affiliations") or [])
    names.extend(
        inst.get("display_name", "")
        for inst in paper.get("openalex_institutions") or []
    )
    names.extend(paper.get("semantic_scholar_affiliations") or [])
    return _join(names)


def _affiliation_types(paper: dict[str, Any]) -> str:
    buckets = [
        _TYPE_BUCKET.get((inst.get("type") or "").lower(), "other")
        for inst in paper.get("openalex_institutions") or []
        if inst.get("display_name")
    ]
    return _join(buckets)


def _countries(paper: dict[str, Any]) -> str:
    return _join([
        inst.get("country_code", "")
        for inst in paper.get("openalex_institutions") or []
    ])


def _citation_context(paper: dict[str, Any]) -> str:
    snippets: list[str] = []
    for ctx in paper.get("citation_contexts") or []:
        snippets.extend(ctx.get("contexts") or [])
    # Collapse internal whitespace/newlines so each snippet stays one cell-line.
    return _join([" ".join(s.split()) for s in snippets])


def _cited_my_papers(paper: dict[str, Any]) -> str:
    return _join([c.get("title", "") for c in paper.get("cites") or []])


def to_row(paper: dict[str, Any]) -> dict[str, Any]:
    resolved = paper.get("enrichment_status") == "matched"
    confidence = paper.get("match_confidence")
    return {
        "citing_title": paper.get("title", ""),
        "citing_authors": _authors_str(paper.get("authors")),
        "citing_year": paper.get("year") or "",
        "cited_my_paper(s)": _cited_my_papers(paper),
        "author_affiliations": _affiliations(paper),
        "affiliation_types": _affiliation_types(paper),
        "countries": _countries(paper),
        "citation_context": _citation_context(paper),
        "source_of_data": paper.get("match_source") or "",
        "match_confidence": "" if confidence is None else f"{confidence:.3f}",
        "resolved": "yes" if resolved else "no",
    }


def load_enriched() -> list[dict[str, Any]]:
    if not config.ENRICHED_PATH.exists():
        raise FileNotFoundError(
            f"{config.ENRICHED_PATH} not found — run the enrich step first "
            f"(python main.py enrich)."
        )
    with config.ENRICHED_PATH.open(encoding="utf-8") as fh:
        return json.load(fh)


def write_csv(rows: list[dict[str, Any]]) -> None:
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with config.REPORT_PATH.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def print_summary(rows: list[dict[str, Any]]) -> None:
    # Titles may contain non-Latin characters (e.g. Korean) that a legacy
    # Windows console (cp1252) cannot encode. Switch stdout to UTF-8 and never
    # let an undisplayable character crash the summary.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    total = len(rows)
    with_aff = sum(1 for r in rows if r["author_affiliations"])
    with_ctx = sum(1 for r in rows if r["citation_context"])
    unmatched = [r for r in rows if r["resolved"] == "no"]

    def pct(n: int) -> str:
        return f"{(100 * n / total):.0f}%" if total else "0%"

    print("\n=== Citation report summary ===")
    print(f"Total citing papers:        {total}")
    print(f"Resolved (any source):      {total - len(unmatched)} ({pct(total - len(unmatched))})")
    print(f"With author affiliations:   {with_aff} ({pct(with_aff)})")
    print(f"With citation context:      {with_ctx} ({pct(with_ctx)})")
    print(f"Report written to:          {config.REPORT_PATH}")

    if unmatched:
        print(f"\nUnmatched - check these {len(unmatched)} manually:")
        for r in unmatched:
            year = f" ({r['citing_year']})" if r["citing_year"] else ""
            print(f"  - {r['citing_title']}{year}")
    else:
        print("\nAll citing papers were resolved. Nothing to check manually.")


def run() -> list[dict[str, Any]]:
    papers = load_enriched()
    rows = [to_row(p) for p in papers]
    write_csv(rows)
    log.info("wrote %d rows to %s", len(rows), config.REPORT_PATH)
    print_summary(rows)
    return rows
