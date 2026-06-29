"""SerpApi harvest layer.

Pulls an author's publications from Google Scholar (engine
``google_scholar_author``), then for every publication that has a "cited by"
link, pages through the citing papers (engine ``google_scholar``) and emits a
normalized, de-duplicated list of citing-paper records.

Secret handling: the API key flows only through :mod:`scholar_citations.config`
and into the request params. It is never logged, never written to the on-disk
cache, and never embedded in a cache filename. We log redacted params only.

Caching is two-layered:
  * SerpApi's own server-side cache — we simply do NOT pass ``no_cache``, so
    repeated identical queries during development do not burn credits.
  * A local JSON cache of raw responses keyed by the (key-free) query params,
    so the results can be re-parsed offline without any network call.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Iterator

import requests

from . import config
from .errors import ConfigError

log = logging.getLogger("scholar_citations.harvest")

_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")


# --------------------------------------------------------------------------
# Low-level SerpApi access (caching + secret-safe logging)
# --------------------------------------------------------------------------


def _redacted(params: dict[str, Any]) -> dict[str, Any]:
    """Return params safe for logging — the API key is dropped entirely."""
    return {k: v for k, v in params.items() if k != "api_key"}


def _cache_key(params: dict[str, Any]) -> str:
    """Stable hash of the query params, excluding the secret api_key.

    Excluding the key keeps the cache stable across key rotations and ensures
    the secret never appears in a filename.
    """
    safe = _redacted(params)
    blob = json.dumps(safe, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _cache_path(params: dict[str, Any]):
    engine = params.get("engine", "search")
    return config.CACHE_DIR / f"{engine}_{_cache_key(params)}.json"


def serpapi_get(params: dict[str, Any]) -> dict[str, Any]:
    """Fetch one SerpApi page, using the on-disk cache when available.

    ``params`` must NOT contain the api_key; it is injected here so callers
    never handle the secret.
    """
    if "api_key" in params:
        raise ValueError("Do not pass api_key in params; it is injected here.")

    cache_file = _cache_path(params)
    if cache_file.exists():
        log.info("cache hit: %s", _redacted(params))
        with cache_file.open(encoding="utf-8") as fh:
            return json.load(fh)

    log.info("SerpApi request: %s", _redacted(params))
    # api_key is added only for the actual request and never logged.
    request_params = {**params, "api_key": config.get_serpapi_key()}
    resp = requests.get(
        config.SERPAPI_ENDPOINT,
        params=request_params,
        timeout=config.REQUEST_TIMEOUT,
    )
    # raise_for_status's message includes resp.url (which contains the key);
    # re-raise with a redacted message instead so the key cannot leak.
    if not resp.ok:
        raise RuntimeError(
            f"SerpApi request failed: HTTP {resp.status_code} "
            f"for params {_redacted(params)}"
        )

    data = resp.json()
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"SerpApi error: {data['error']}")

    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with cache_file.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    return data


# --------------------------------------------------------------------------
# Step 1 — the author's publication list (paginate past 100)
# --------------------------------------------------------------------------


def fetch_author_articles(author_id: str) -> list[dict[str, Any]]:
    """Return every article on the author's Scholar profile."""
    articles: list[dict[str, Any]] = []
    start = 0
    page_size = config.AUTHOR_RESULTS_PER_PAGE
    while True:
        params = {
            "engine": config.SERPAPI_AUTHOR_ENGINE,
            "author_id": author_id,
            "start": start,
            "num": page_size,
        }
        data = serpapi_get(params)
        batch = data.get("articles") or []
        articles.extend(batch)
        log.info("author page start=%d -> %d articles (total %d)",
                 start, len(batch), len(articles))

        # Stop when Scholar offers no "next" page, or the page came back short.
        has_next = bool((data.get("serpapi_pagination") or {}).get("next"))
        if not batch or len(batch) < page_size or not has_next:
            break
        start += page_size

    log.info("collected %d publications for author %s", len(articles), author_id)
    return articles


def cited_works(articles: list[dict[str, Any]]) -> list[dict[str, str]]:
    """From the author's articles, keep those with a cited_by/cites_id.

    Returns one record per cited work: {title, citation_id, cites_id}.
    """
    works: list[dict[str, str]] = []
    for art in articles:
        cited_by = art.get("cited_by") or {}
        cites_id = cited_by.get("cites_id")
        if not cites_id:
            continue
        works.append({
            "title": art.get("title", ""),
            "citation_id": art.get("citation_id", ""),
            "cites_id": cites_id,
        })
    log.info("%d of %d publications have citing papers", len(works), len(articles))
    return works


# --------------------------------------------------------------------------
# Step 2 — citing papers for a given cites_id (paginate 20/page)
# --------------------------------------------------------------------------


def _iter_citing_pages(cites_id: str) -> Iterator[list[dict[str, Any]]]:
    start = 0
    page_size = config.RESULTS_PER_PAGE
    while True:
        params = {
            "engine": config.SERPAPI_ENGINE,
            "cites": cites_id,
            "start": start,
            "num": page_size,
        }
        data = serpapi_get(params)
        results = data.get("organic_results") or []
        yield results

        has_next = bool((data.get("serpapi_pagination") or {}).get("next"))
        if not results or len(results) < page_size or not has_next:
            break
        start += page_size


def _normalize_citing(result: dict[str, Any]) -> dict[str, Any]:
    """Map a google_scholar organic result to our normalized record."""
    pub = result.get("publication_info") or {}
    summary = pub.get("summary", "") or ""

    # "Authors - Journal, Year - publisher": the literal author string Scholar
    # shows is the part before the first " - ". Prefer the structured author
    # names when SerpApi provides them.
    structured = [a.get("name", "") for a in (pub.get("authors") or []) if a.get("name")]
    authors = structured if structured else (summary.split(" - ")[0] if summary else "")

    year_match = _YEAR_RE.search(summary)

    return {
        "result_id": result.get("result_id", ""),
        "title": result.get("title", ""),
        "authors": authors,
        "publication_info": summary,
        "year": year_match.group(0) if year_match else None,
        "snippet": result.get("snippet", ""),
        "link": result.get("link", ""),
        "cites": [],  # filled in by the caller (which of MY works it cites)
    }


def fetch_citing_papers(cites_id: str) -> list[dict[str, Any]]:
    """Return all citing papers for one cites_id."""
    papers: list[dict[str, Any]] = []
    for page in _iter_citing_pages(cites_id):
        papers.extend(_normalize_citing(r) for r in page)
    log.info("cites_id %s -> %d citing papers", cites_id, len(papers))
    return papers


# --------------------------------------------------------------------------
# Orchestration + dedupe
# --------------------------------------------------------------------------


def _dedupe_key(paper: dict[str, Any]) -> str:
    """Identity for a citing paper. Prefer Scholar's stable result_id."""
    return paper.get("result_id") or f"{paper.get('title','')}|{paper.get('link','')}"


def harvest(author_id: str) -> list[dict[str, Any]]:
    """Run the full harvest and return a normalized, de-duplicated list."""
    articles = fetch_author_articles(author_id)
    works = cited_works(articles)

    merged: dict[str, dict[str, Any]] = {}
    for work in works:
        log.info("harvesting citers of: %r (cites_id=%s)",
                 work["title"], work["cites_id"])
        cited_ref = {
            "title": work["title"],
            "citation_id": work["citation_id"],
            "cites_id": work["cites_id"],
        }
        for paper in fetch_citing_papers(work["cites_id"]):
            key = _dedupe_key(paper)
            existing = merged.get(key)
            if existing is None:
                paper["cites"] = [cited_ref]
                merged[key] = paper
            else:
                # Same citing paper cites another of my works — merge the ref.
                seen = {c["cites_id"] for c in existing["cites"]}
                if cited_ref["cites_id"] not in seen:
                    existing["cites"].append(cited_ref)

    result = list(merged.values())
    log.info("harvest complete: %d unique citing papers across %d works",
             len(result), len(works))
    return result


def write_results(papers: list[dict[str, Any]]) -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with config.OUTPUT_PATH.open("w", encoding="utf-8") as fh:
        json.dump(papers, fh, ensure_ascii=False, indent=2)
    log.info("wrote %d citing papers to %s", len(papers), config.OUTPUT_PATH)


def resolve_author_id(cli_author_id: str | None) -> str:
    """CLI arg wins, else the config constant. Fail fast if neither is set."""
    author_id = cli_author_id or config.SCHOLAR_AUTHOR_ID
    if not author_id:
        raise ConfigError(
            "No Google Scholar author id provided. Pass it as a CLI argument "
            "or set SCHOLAR_AUTHOR_ID in your environment / .env. It is the "
            "'user=' value from your Scholar profile URL."
        )
    return author_id


def run(cli_author_id: str | None = None) -> list[dict[str, Any]]:
    """End-to-end entry point: harvest and write data/citing_papers.json."""
    author_id = resolve_author_id(cli_author_id)
    papers = harvest(author_id)
    write_results(papers)
    return papers
