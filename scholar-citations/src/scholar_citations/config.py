"""Centralized configuration for the scholar-citations scraper.

This module is the *single* place allowed to read from the process
environment. Everything else imports the values it needs from here, so the
secret-handling rules live in exactly one file:

    from scholar_citations import config
    config.get_serpapi_key()  # the key, validated lazily on first use
    config.SERPAPI_ENDPOINT   # constants

The key is loaded from a local ``.env`` file (via python-dotenv) or from the
real environment. It is validated *lazily* — only the steps that actually call
SerpApi (harvest) require it; the enrich/export steps read local data and run
without it. We fail fast with a clear error when it is needed but missing, and
we never print, log, or interpolate the key value anywhere — including in
exception messages.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

from .errors import ConfigError

# Load variables from a local .env file if present. Real environment
# variables always take precedence (override=False).
load_dotenv(override=False)


def _require(name: str) -> str:
    """Return a required environment variable or fail fast.

    The variable's *value* is deliberately never included in the error
    message — only its name — so secrets cannot leak into logs or tracebacks.
    """
    value = os.environ.get(name)
    if not value or not value.strip():
        raise ConfigError(
            f"Required environment variable {name!r} is not set. "
            f"Copy .env.example to .env and fill in {name}, "
            f"or export it in your environment."
        )
    return value.strip()


# --- Secrets ---------------------------------------------------------------


def get_serpapi_key() -> str:
    """Return the SerpApi key, validating it on demand.

    Validated lazily (not at import time) so that steps which never touch
    SerpApi — enrich, export — can run without the key set. Treat the returned
    value as sensitive: do not print, log, or echo it.
    """
    return _require("SERPAPI_KEY")


# --- Optional config -------------------------------------------------------

# Google Scholar author id — the ``user=`` value from a profile URL, e.g.
# https://scholar.google.com/citations?user=XXXXXXXXXXXX
# Optional here (may instead be passed on the CLI). Default is None — we do
# NOT ship a realistic-looking placeholder that could be mistaken for valid.
SCHOLAR_AUTHOR_ID: str | None = os.environ.get("SCHOLAR_AUTHOR_ID") or None

# Contact email used for API "polite pool" etiquette (OpenAlex mailto= param
# and the Crossref User-Agent). Optional but strongly recommended — without it
# these APIs route you to the slower anonymous pool. Not a secret.
CONTACT_EMAIL: str | None = os.environ.get("CONTACT_EMAIL") or None


# --- Constants -------------------------------------------------------------

SERPAPI_ENDPOINT: str = "https://serpapi.com/search.json"
SERPAPI_ENGINE: str = "google_scholar"
SERPAPI_AUTHOR_ENGINE: str = "google_scholar_author"

# Networking defaults (seconds).
REQUEST_TIMEOUT: int = 30

# Pagination defaults.
RESULTS_PER_PAGE: int = 20          # google_scholar (citing-papers) page size
AUTHOR_RESULTS_PER_PAGE: int = 100  # google_scholar_author max page size

# Filesystem paths. PROJECT_ROOT is scholar-citations/ (parents: config.py ->
# scholar_citations -> src -> scholar-citations).
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]
DATA_DIR: Path = PROJECT_ROOT / "data"
CACHE_DIR: Path = DATA_DIR / "cache"          # raw API responses
OUTPUT_PATH: Path = DATA_DIR / "citing_papers.json"
ENRICHED_PATH: Path = DATA_DIR / "enriched.json"

# Human-facing exports live outside data/ (which holds machine state + cache).
OUTPUT_DIR: Path = PROJECT_ROOT / "output"
REPORT_PATH: Path = OUTPUT_DIR / "citations_report.csv"


# --- Enrichment (Crossref / OpenAlex / Semantic Scholar) -------------------

CROSSREF_ENDPOINT: str = "https://api.crossref.org/works"
OPENALEX_ENDPOINT: str = "https://api.openalex.org/works"
SEMANTIC_SCHOLAR_ENDPOINT: str = "https://api.semanticscholar.org/graph/v1"

PROJECT_NAME: str = "scholar-citations"
PROJECT_URL: str = "https://github.com/deepanvishal/scholar-citations"

# Fuzzy-title acceptance threshold (0-1). Below this we do NOT accept a match.
TITLE_MATCH_THRESHOLD: float = 0.85
# Within this many years counts as a year agreement (Scholar years can drift).
YEAR_TOLERANCE: int = 1

# Polite delay between live API calls (seconds). Cache hits do not sleep.
API_SLEEP_SECONDS: float = 1.0

# If True, accept the first confident source and stop. If False (default), keep
# layering: Crossref's DOI feeds exact OpenAlex/Semantic-Scholar lookups, so the
# institution data and citation contexts those APIs uniquely provide are still
# collected. match_source/match_confidence always reflect the FIRST good match.
ENRICH_STOP_AT_FIRST_MATCH: bool = False
