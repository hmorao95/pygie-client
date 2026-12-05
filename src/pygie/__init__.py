"""
Public package interface for :mod:`pygie`.

This package wraps the APIs of GIE's transparency platforms: AGSI+ (daily gas
storage inventories), ALSI (daily LNG terminal inventories and send-out), their
unavailability reports, and IIP (urgent market messages). The implementation
lives in :mod:`pygie.core`; the names most callers need are re-exported here,
so ``from pygie import GIE`` is enough.

Exports:
    GIE: The client for listing operators and downloading the data.
    Dataset: Immutable description of one known dataset.
    DATASETS: The datasets known by short key.
    BASE_URLS: Root of each platform's API.
    KEY_ENV: Environment variable read for the API key (``GIE_API_KEY``).
    RATE_LIMIT: GIE's request limit (60 calls a minute), which the client
        enforces.
    RateLimitError: Raised when a client is asked for a faster rate.
    DEFAULT_CACHE_DIR: Default ``cache_dir`` (``~/.cache/pygie``); pass
        ``cache_dir=None`` instead to turn the on-disk cache off.
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations

from pygie.core import (
    BASE_URLS,
    DATASETS,
    DEFAULT_CACHE_DIR,
    GIE,
    KEY_ENV,
    RATE_LIMIT,
    Dataset,
    RateLimitError,
    main,
)

__all__ = [
    "BASE_URLS",
    "DATASETS",
    "DEFAULT_CACHE_DIR",
    "GIE",
    "KEY_ENV",
    "RATE_LIMIT",
    "Dataset",
    "RateLimitError",
    "main",
]
