"""Tests for the package interface: exports and versions."""

from __future__ import annotations

from pathlib import Path

import pygie
from pygie import client as client_module


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """The version in pyproject.toml, __version__ and CITATION.cff agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert pygie.__version__ == version
    assert f'version: "{version}"' in citation


def test_exports() -> None:
    """The package exports its public names, the client from pygie.client."""
    assert sorted(pygie.__all__) == [
        "BASE_URLS",
        "DATASETS",
        "Dataset",
        "GIE",
        "KEY_ENV",
        "RATE_LIMIT",
        "RateLimitError",
        "main",
    ]
    assert pygie.GIE is client_module.GIE
