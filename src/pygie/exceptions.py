"""
This module defines the exception types raised by pygie.

:class:`RateLimitError` is wrapkit's: a client built with a
``requests_per_second`` above :data:`pygie.client.RATE_LIMIT` raises it.
Other errors are ``ValueError`` (bad arguments), ``RuntimeError`` (an error
answer from GIE) and the ``requests`` exceptions.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from wrapkit.http import RateLimitError  # For re-exporting wrapkit's rate-limit error

__all__ = ["RateLimitError"]
