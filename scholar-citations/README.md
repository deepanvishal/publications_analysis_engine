# scholar-citations

A SerpApi-based tool that harvests Google Scholar citing papers, enriches them
with affiliations and citation context from free scholarly APIs, and exports a
CSV report.

## Project layout

```
scholar-citations/
├── .env.example                  # template for .env (committed)
├── .gitignore                    # ignores .env, data/, output/, artifacts
├── requirements.txt
├── main.py                       # CLI entry point (harvest / enrich / export)
└── src/
    └── scholar_citations/
        ├── __init__.py
        ├── config.py             # the ONLY place that reads the environment
        ├── errors.py             # ConfigError
        ├── harvest.py            # SerpApi -> data/citing_papers.json
        ├── enrich.py             # Crossref/OpenAlex/S2 -> data/enriched.json
        └── export.py             # -> output/citations_report.csv
```

## Setup

1. **Create and activate a virtual environment**

   ```bash
   python -m venv .venv
   # Windows (PowerShell)
   .venv\Scripts\Activate.ps1
   # macOS / Linux
   source .venv/bin/activate
   ```

2. **Install dependencies**

   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment**

   Copy the example file and fill it in:

   ```bash
   cp .env.example .env
   ```

   ```
   SERPAPI_KEY=your_real_key_here     # required only for the harvest step
   CONTACT_EMAIL=you@example.com       # optional; enables API "polite pools"
   ```

   Get a SerpApi key from <https://serpapi.com/manage-api-key>.

4. **Run the pipeline**

   ```bash
   python main.py harvest <author_id>   # SerpApi -> data/citing_papers.json
   python main.py enrich                # -> data/enriched.json
   python main.py export                # -> output/citations_report.csv
   ```

   `author_id` is the `user=` value from your Scholar profile URL (or set
   `SCHOLAR_AUTHOR_ID` in `.env`).

## Secret handling

- `SERPAPI_KEY` is read **only** from the environment (a local `.env` file is
  loaded via [python-dotenv](https://pypi.org/project/python-dotenv/)).
- `.env` is git-ignored and must never be committed. Only `.env.example`
  (with empty values) is committed.
- All environment access is centralized in
  [`config.py`](src/scholar_citations/config.py) — no other module reads
  `os.environ`.
- The key value is never printed, logged, or included in exception messages.
- The key is validated **lazily**: only `harvest` requires it (it fails fast
  with a clear error, naming the variable but never its value, if missing).
  `enrich` and `export` operate on local data and run without it.
