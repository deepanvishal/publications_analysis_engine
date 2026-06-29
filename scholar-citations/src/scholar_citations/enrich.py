"""Enrichment layer.

Reads ``data/citing_papers.json`` (produced by :mod:`scholar_citations.harvest`)
and, for each citing paper, tries to resolve it to a record in three free,
keyless scholarly APIs — in priority order, stopping escalation at the first
confident match:

  1. Crossref   — fuzzy title + year match; yields DOI and author affiliations.
  2. OpenAlex   — exact match by the Crossref DOI when available, else title;
                  yields authorships[].institutions (name / type / country).
  3. Semantic Scholar — match by DOI/title; yields author affiliations and the
                  citation *contexts* (the sentences where the paper cites one
                  of the author's works), when the API exposes them.

Design notes
------------
* match_source / match_confidence always record the FIRST source that produced
  a confident match. A DOI discovered by Crossref is carried forward so the
  later lookups become exact rather than fuzzy — this is why we keep querying
  after a Crossref hit (unless ``config.ENRICH_STOP_AT_FIRST_MATCH`` is set):
  the institution data and citation contexts are unique to OpenAlex / S2.
* Weak matches are never silently accepted. Anything below
  ``config.TITLE_MATCH_THRESHOLD`` is recorded as attempted-but-rejected, and a
  paper that no source confidently matches is kept with
  ``enrichment_status="unmatched"`` rather than dropped.
* All access is politely rate-limited and cached on disk; cache hits skip both
  the network and the sleep.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from difflib import SequenceMatcher
from typing import Any

import requests

from . import __version__, config

log = logging.getLogger("scholar_citations.enrich")

_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s]")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")


# --------------------------------------------------------------------------
# HTTP with on-disk cache + polite rate limiting
# --------------------------------------------------------------------------


def _user_agent() -> str:
    """Descriptive User-Agent; includes a mailto when CONTACT_EMAIL is set."""
    base = f"{config.PROJECT_NAME}/{__version__} ({config.PROJECT_URL}"
    if config.CONTACT_EMAIL:
        return f"{base}; mailto:{config.CONTACT_EMAIL})"
    return f"{base})"


def _cache_path(url: str, params: dict[str, Any]):
    blob = json.dumps([url, params], sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
    host = re.sub(r"[^a-z0-9]+", "-", url.split("//", 1)[-1].split("/", 1)[0].lower())
    return config.CACHE_DIR / f"{host}_{digest}.json"


def get_json(url: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """GET JSON with caching, a descriptive UA, and a polite delay.

    Returns the parsed body, or None on any network/HTTP/JSON error (callers
    treat that as "no match from this source" and move on).
    """
    cache_file = _cache_path(url, params)
    if cache_file.exists():
        with cache_file.open(encoding="utf-8") as fh:
            return json.load(fh)

    headers = {"User-Agent": _user_agent(), "Accept": "application/json"}
    try:
        time.sleep(config.API_SLEEP_SECONDS)  # be a good neighbor
        resp = requests.get(
            url, params=params, headers=headers, timeout=config.REQUEST_TIMEOUT
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("request failed (%s): %s", url, exc)
        return None

    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with cache_file.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    return data


# --------------------------------------------------------------------------
# Fuzzy title matching
# --------------------------------------------------------------------------


def _norm(title: str) -> str:
    return _WS_RE.sub(" ", _PUNCT_RE.sub(" ", (title or "").lower())).strip()


def title_similarity(a: str, b: str) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def _year_of(value: Any) -> int | None:
    m = _YEAR_RE.search(str(value or ""))
    return int(m.group(0)) if m else None


def _year_ok(want: int | None, got: int | None) -> bool:
    """A year match if either side is unknown, or they're within tolerance."""
    if want is None or got is None:
        return True
    return abs(want - got) <= config.YEAR_TOLERANCE


def _confident(score: float) -> bool:
    return score >= config.TITLE_MATCH_THRESHOLD


# --------------------------------------------------------------------------
# Source 1: Crossref
# --------------------------------------------------------------------------


def match_crossref(title: str, year: int | None) -> dict[str, Any] | None:
    """Return {confidence, doi, affiliations, matched_title} or None."""
    data = get_json(
        config.CROSSREF_ENDPOINT,
        {"query.bibliographic": title, "rows": 5},
    )
    if not data:
        return None
    items = (data.get("message") or {}).get("items") or []

    best, best_score = None, 0.0
    for item in items:
        cand_title = (item.get("title") or [""])[0]
        score = title_similarity(title, cand_title)
        cand_year = _year_of((item.get("issued") or {}).get("date-parts"))
        if not _year_ok(year, cand_year):
            score *= 0.5  # penalize, don't auto-accept on title alone
        if score > best_score:
            best, best_score = item, score

    if best is None:
        return None

    affiliations = []
    for author in best.get("author") or []:
        for aff in author.get("affiliation") or []:
            name = aff.get("name")
            if name:
                affiliations.append(name)

    return {
        "confidence": round(best_score, 3),
        "doi": best.get("DOI"),
        "affiliations": affiliations,
        "matched_title": (best.get("title") or [""])[0],
    }


# --------------------------------------------------------------------------
# Source 2: OpenAlex
# --------------------------------------------------------------------------


def _openalex_institutions(work: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for authorship in work.get("authorships") or []:
        for inst in authorship.get("institutions") or []:
            out.append({
                "display_name": inst.get("display_name"),
                "type": inst.get("type"),
                "country_code": inst.get("country_code"),
            })
    return out


def match_openalex(title: str, year: int | None, doi: str | None) -> dict[str, Any] | None:
    """Match by DOI (exact) when available, else by fuzzy title."""
    params: dict[str, Any] = {}
    if config.CONTACT_EMAIL:
        params["mailto"] = config.CONTACT_EMAIL  # polite pool

    if doi:
        params["filter"] = f"doi:{doi}"
        data = get_json(config.OPENALEX_ENDPOINT, params)
        results = (data or {}).get("results") or []
        if results:
            work = results[0]
            return {
                "confidence": 1.0,  # exact DOI match
                "matched_by": "doi",
                "institutions": _openalex_institutions(work),
                "matched_title": work.get("display_name"),
            }

    # Fall back to title search.
    params.pop("filter", None)
    params["search"] = title
    params["per_page"] = 5
    data = get_json(config.OPENALEX_ENDPOINT, params)
    results = (data or {}).get("results") or []

    best, best_score = None, 0.0
    for work in results:
        score = title_similarity(title, work.get("display_name") or "")
        if not _year_ok(year, _year_of(work.get("publication_year"))):
            score *= 0.5
        if score > best_score:
            best, best_score = work, score

    if best is None:
        return None
    return {
        "confidence": round(best_score, 3),
        "matched_by": "title",
        "institutions": _openalex_institutions(best),
        "matched_title": best.get("display_name"),
    }


# --------------------------------------------------------------------------
# Source 3: Semantic Scholar (affiliations + citation contexts)
# --------------------------------------------------------------------------

_S2_PAPER_FIELDS = "title,year,externalIds,authors.name,authors.affiliations"


def _s2_affiliations(paper: dict[str, Any]) -> list[str]:
    out = []
    for author in paper.get("authors") or []:
        for aff in author.get("affiliations") or []:
            if aff:
                out.append(aff)
    return out


def _s2_citation_contexts(paper_id: str, cited_titles: list[str]) -> list[dict[str, Any]]:
    """Best-effort: snippets where this paper cites one of the author's works.

    Pulls the paper's references with their in-text contexts and keeps those
    whose referenced title matches one of the author's cited works.
    """
    if not paper_id or not cited_titles:
        return []
    url = f"{config.SEMANTIC_SCHOLAR_ENDPOINT}/paper/{paper_id}/references"
    data = get_json(url, {"fields": "title,contexts", "limit": 100})
    if not data:
        return []

    contexts: list[dict[str, Any]] = []
    for ref in data.get("data") or []:
        cited = ref.get("citedPaper") or {}
        ref_title = cited.get("title") or ref.get("title") or ""
        snippets = ref.get("contexts") or []
        if not ref_title or not snippets:
            continue
        best = max((title_similarity(ref_title, t) for t in cited_titles), default=0.0)
        if _confident(best):
            contexts.append({
                "cited_work_title": ref_title,
                "match_confidence": round(best, 3),
                "contexts": snippets,
            })
    return contexts


def match_semantic_scholar(
    title: str, year: int | None, doi: str | None, cited_titles: list[str]
) -> dict[str, Any] | None:
    paper: dict[str, Any] | None = None
    confidence = 0.0
    matched_by = None

    if doi:
        data = get_json(
            f"{config.SEMANTIC_SCHOLAR_ENDPOINT}/paper/DOI:{doi}",
            {"fields": _S2_PAPER_FIELDS},
        )
        if data and data.get("paperId"):
            paper, confidence, matched_by = data, 1.0, "doi"

    if paper is None:
        data = get_json(
            f"{config.SEMANTIC_SCHOLAR_ENDPOINT}/paper/search",
            {"query": title, "fields": _S2_PAPER_FIELDS, "limit": 5},
        )
        best, best_score = None, 0.0
        for cand in (data or {}).get("data") or []:
            score = title_similarity(title, cand.get("title") or "")
            if not _year_ok(year, _year_of(cand.get("year"))):
                score *= 0.5
            if score > best_score:
                best, best_score = cand, score
        if best is not None:
            paper, confidence, matched_by = best, best_score, "title"

    if paper is None:
        return None

    result = {
        "confidence": round(confidence, 3),
        "matched_by": matched_by,
        "affiliations": _s2_affiliations(paper),
        "matched_title": paper.get("title"),
        "citation_contexts": [],
    }
    # Only chase contexts when we're confident this is the right paper.
    if _confident(confidence):
        result["citation_contexts"] = _s2_citation_contexts(
            paper.get("paperId", ""), cited_titles
        )
    return result


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------


def enrich_paper(paper: dict[str, Any]) -> dict[str, Any]:
    title = paper.get("title", "")
    year = _year_of(paper.get("year"))
    cited_titles = [c.get("title", "") for c in paper.get("cites") or [] if c.get("title")]

    out = dict(paper)
    out.update({
        "doi": None,
        "match_source": None,
        "match_confidence": None,
        "enrichment_status": "unmatched",
        "crossref_affiliations": [],
        "openalex_institutions": [],
        "semantic_scholar_affiliations": [],
        "citation_contexts": [],
        "match_attempts": [],
    })

    def record_attempt(source: str, res: dict[str, Any] | None) -> bool:
        conf = (res or {}).get("confidence", 0.0)
        ok = bool(res) and _confident(conf)
        out["match_attempts"].append({
            "source": source, "confidence": conf, "accepted": ok,
            "matched_title": (res or {}).get("matched_title"),
        })
        if ok and out["match_source"] is None:
            out["match_source"] = source
            out["match_confidence"] = conf
            out["enrichment_status"] = "matched"
        return ok

    stop = config.ENRICH_STOP_AT_FIRST_MATCH

    # 1. Crossref
    cr = match_crossref(title, year)
    cr_ok = record_attempt("crossref", cr)
    if cr_ok:
        out["doi"] = cr.get("doi")
        out["crossref_affiliations"] = cr.get("affiliations", [])
    if cr_ok and stop:
        return out

    # 2. OpenAlex (exact via DOI when Crossref gave us one)
    oa = match_openalex(title, year, out["doi"])
    if record_attempt("openalex", oa):
        out["openalex_institutions"] = oa.get("institutions", [])
        if oa.get("matched_by") == "doi" and not out["doi"]:
            pass  # DOI only comes from Crossref here
        if stop:
            return out

    # 3. Semantic Scholar (affiliations + citation contexts)
    s2 = match_semantic_scholar(title, year, out["doi"], cited_titles)
    if record_attempt("semantic_scholar", s2):
        out["semantic_scholar_affiliations"] = s2.get("affiliations", [])
        out["citation_contexts"] = s2.get("citation_contexts", [])

    return out


def load_citing_papers() -> list[dict[str, Any]]:
    if not config.OUTPUT_PATH.exists():
        raise FileNotFoundError(
            f"{config.OUTPUT_PATH} not found — run the harvest step first "
            f"(python main.py <author_id>)."
        )
    with config.OUTPUT_PATH.open(encoding="utf-8") as fh:
        return json.load(fh)


def run() -> list[dict[str, Any]]:
    if not config.CONTACT_EMAIL:
        log.warning(
            "CONTACT_EMAIL is not set — using the slower anonymous API pools. "
            "Set CONTACT_EMAIL in .env to join the polite pools."
        )

    papers = load_citing_papers()
    log.info("enriching %d citing papers", len(papers))

    enriched: list[dict[str, Any]] = []
    matched = 0
    for i, paper in enumerate(papers, 1):
        result = enrich_paper(paper)
        enriched.append(result)
        if result["enrichment_status"] == "matched":
            matched += 1
        log.info(
            "[%d/%d] %s -> %s (%s)",
            i, len(papers), (paper.get("title") or "")[:70],
            result["enrichment_status"],
            result["match_source"] or "no source",
        )

    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with config.ENRICHED_PATH.open("w", encoding="utf-8") as fh:
        json.dump(enriched, fh, ensure_ascii=False, indent=2)
    log.info(
        "wrote %d records (%d matched, %d unmatched) to %s",
        len(enriched), matched, len(enriched) - matched, config.ENRICHED_PATH,
    )
    return enriched
