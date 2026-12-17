"""Tests for pygie.exceptions."""

from __future__ import annotations

from wrapkit import http

import pygie
from pygie import exceptions


def test_rate_limit_error_is_wrapkits() -> None:
    """RateLimitError is wrapkit's, re-exported by the package."""
    assert exceptions.RateLimitError is http.RateLimitError
    assert pygie.RateLimitError is exceptions.RateLimitError
