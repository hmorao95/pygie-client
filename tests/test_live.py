"""Live smoke test against the real GIE APIs (run with -m live)."""

from __future__ import annotations

import os

import pytest

from pygie import GIE


# --------------------------------------------------------------------------- #
# Live smoke test (opt in with -m live; needs a key)
# --------------------------------------------------------------------------- #
@pytest.mark.live
@pytest.mark.skipif(
    not (os.environ.get("GIE_API_KEY") or os.environ.get("GIE_APIKEY")),
    reason="needs GIE_API_KEY",
)
def test_live_spain_storage_and_lng() -> None:
    """Live: Spain's storage and LNG for one month, and the LNG listing."""
    gie = GIE()
    terminals = gie.facilities("lng", "ES")
    assert len(terminals) >= 5
    storage = gie.storage("ES", start="2024-01", end="2024-01")
    assert len(storage) == 31
    assert storage["gas_in_storage"].notna().all()
    lng = gie.lng("ES", start="2024-01", end="2024-01", tidy=True)
    assert set(lng["variable"]) >= {"inventory_lng", "send_out"}
