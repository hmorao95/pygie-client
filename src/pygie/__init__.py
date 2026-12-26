"""
This module is the public package interface for :mod:`pygie`.

This package wraps the APIs of GIE's transparency platforms: AGSI+ (daily gas
storage inventories), ALSI (daily LNG terminal inventories and send-out), their
unavailability reports, and IIP (urgent market messages). The client lives in
:mod:`pygie.client`, the dataset registry in :mod:`pygie.datasets` and the
command line in :mod:`pygie.cli`; the names most callers need are re-exported
here, so ``from pygie import GIE`` is enough.

Exports:
    GIE: The client for listing operators and downloading the data.
    Dataset: Immutable description of one known dataset.
    DATASETS: The datasets known by short key.
    BASE_URLS: Root of each platform's API.
    KEY_ENV: Environment variable read for the API key (``GIE_API_KEY``).
    RATE_LIMIT: GIE's request limit (60 calls a minute), which the client
        enforces.
    RateLimitError: Raised when a client is asked for a faster rate.
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from pygie.cli import main  # For re-exporting the CLI entry point
from pygie.client import GIE, KEY_ENV, RATE_LIMIT  # For the public client and constants
from pygie.datasets import BASE_URLS, DATASETS, Dataset  # For the public dataset names
from pygie.exceptions import RateLimitError  # For re-exporting the rate-limit error

__version__ = "0.4.0"

__all__ = [
    "BASE_URLS",
    "DATASETS",
    "GIE",
    "KEY_ENV",
    "RATE_LIMIT",
    "Dataset",
    "RateLimitError",
    "main",
]
