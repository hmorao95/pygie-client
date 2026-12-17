"""
Exception types raised by pygie.

:class:`RateLimitError` is wrapkit's: a client built with a
``requests_per_second`` above :data:`pygie.client.RATE_LIMIT` raises it.
Other errors are ``ValueError`` (bad arguments), ``RuntimeError`` (an error
answer from GIE) and the ``requests`` exceptions.
"""

from __future__ import annotations

from wrapkit.http import RateLimitError

__all__ = ["RateLimitError"]
