"""
Shared pytest fixtures.

The provider's rate limit cannot be turned off, so an autouse fixture gives
every test a fresh throttle history and makes its sleeps instant.
"""

from __future__ import annotations

import pytest
import wrapkit.http


@pytest.fixture(autouse=True)
def instant_throttle(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Start every test with no request on record and make sleeps instant.

    The throttle's history is shared per key across clients, so without the
    reset one test's requests would delay the next. Tests that check waits
    patch ``time.sleep`` again with a recorder.

    Args:
        monkeypatch (pytest.MonkeyPatch): Patches wrapkit's state and sleep.
    """
    monkeypatch.setattr(wrapkit.http, "_SHARED", {})
    monkeypatch.setattr("wrapkit.http.time.sleep", lambda _seconds: None)
