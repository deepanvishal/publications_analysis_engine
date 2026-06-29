"""Exception types for scholar_citations.

Kept separate from :mod:`scholar_citations.config` so that callers can import
the exception type without triggering config validation (which runs at config
import time and may raise).
"""

from __future__ import annotations


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""
