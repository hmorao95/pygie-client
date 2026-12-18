"""
Shared pytest fixtures.

The provider's rate limit cannot be turned off, so an autouse fixture gives
every test a fresh throttle history and makes its sleeps instant. The
``client`` fixture is a client answered by the fake API (``fake``).
"""

from __future__ import annotations

import pytest
from wrapkit.testing import cli_logger_fixture

from fakes import FAKE_KEY, FakeGIE
from pygie import GIE
from pygie import cli as cli_module
from pygie import client as client_module

# wrapkit's fixtures: fresh throttles and a fake clock.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def instant_throttle(
    wrapkit_fresh_throttles: None, wrapkit_sleeps: list[float]
) -> None:
    """
    Start every test with no request on record and make sleeps instant.

    The throttle's history is shared per key across clients, so without the
    reset one test's requests would delay the next. Tests that check waits
    ask for ``wrapkit_sleeps`` themselves to read them.

    Args:
        wrapkit_fresh_throttles (None): Clears the shared throttle history.
        wrapkit_sleeps (list[float]): wrapkit's recorded (instant) sleeps.
    """
    del wrapkit_fresh_throttles, wrapkit_sleeps


# Remove the handlers a CLI run attached, so no log file stays open.
_close_cli_log_handlers = cli_logger_fixture("pygie", cli_module._CLI_HANDLER_FLAG)


@pytest.fixture(autouse=True)
def _no_key_in_env(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Start every test except the live one without a key in the environment."""
    if request.node.get_closest_marker("live") is None:
        for name in client_module._KEY_ENVS:
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fake() -> FakeGIE:
    """The fake API behind the ``client`` fixture."""
    return FakeGIE()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeGIE) -> GIE:
    """A client answered by the fake API."""
    monkeypatch.setattr(
        GIE,
        "_request",
        lambda self, platform, path="", params=(): fake.request(platform, path, params),
    )
    return GIE(api_key=FAKE_KEY, requests_per_second=None)
