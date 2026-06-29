"""Command-line entry point for the scholar-citations pipeline.

Run from the project root:

    python main.py harvest <author_id>   # author_id = the user= value in URL
    python main.py harvest               # uses SCHOLAR_AUTHOR_ID from env/.env
    python main.py enrich                # enrich data/citing_papers.json
    python main.py export                # write output/citations_report.csv

SERPAPI_KEY is validated lazily: only ``harvest`` requires it; ``enrich`` and
``export`` read local data and run without it. A missing key fails fast with a
clear error (never echoing the value) when harvest actually calls SerpApi.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

# Make the src/ layout importable without requiring an editable install.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Harvest and enrich Google Scholar citing papers."
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable debug logging."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_harvest = sub.add_parser("harvest", help="Fetch citing papers via SerpApi.")
    p_harvest.add_argument(
        "author_id",
        nargs="?",
        default=None,
        help="Google Scholar author id (the 'user=' value from your profile "
        "URL). Falls back to SCHOLAR_AUTHOR_ID from the environment.",
    )

    sub.add_parser("enrich", help="Add affiliations + citation context.")
    sub.add_parser("export", help="Write the CSV report + print a summary.")

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # ConfigError (e.g. a missing SerpApi key, raised lazily when harvest calls
    # SerpApi) is caught below and reported cleanly instead of as a traceback.
    from scholar_citations.errors import ConfigError

    try:
        if args.command == "harvest":
            from scholar_citations import harvest

            harvest.run(args.author_id)
        elif args.command == "enrich":
            from scholar_citations import enrich

            enrich.run()
        elif args.command == "export":
            from scholar_citations import export

            export.run()
    except ConfigError as exc:
        # Configuration problems (missing key / author id) are user-fixable;
        # show a clean message. Such messages never include secret values.
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
