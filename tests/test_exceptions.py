"""This module tests pygie.exceptions."""

from __future__ import annotations  # For postponed evaluation of annotations

from wrapkit import http  # For wrapkit's rate-limit error

import pygie  # For the package-level export
from pygie import exceptions  # For the re-exported error


def test_rate_limit_error_is_wrapkits() -> None:
    """This function checks that RateLimitError is wrapkit's, re-exported by the package."""
    assert exceptions.RateLimitError is http.RateLimitError
    assert pygie.RateLimitError is exceptions.RateLimitError
