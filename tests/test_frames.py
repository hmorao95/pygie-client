"""This module tests pygie.frames."""

from __future__ import annotations  # For postponed evaluation of annotations

import pytest  # For raises

from fakes import umm_records  # For the UMM records
from pygie import frames  # For the frame helpers


def test_flatten_records() -> None:
    """This function checks that nested blocks become prefixed columns; entities become code and name."""
    flat = frames._flatten(
        {
            "gasDayStart": "2024-01-01",
            "inventory": {"lng": "1", "gwh": "2"},
            "info": ["a", "b"],
        }
    )
    assert flat == {
        "gas_day_start": "2024-01-01",
        "inventory_lng": "1",
        "inventory_gwh": "2",
        "info": "a; b",
    }
    entity = frames._flatten(
        {"company": {"name": "N", "eic": "E"}, "x": {"a": 1}}, entities=True
    )
    assert entity == {"company": "E", "company_name": "N", "x_a": 1}
    umm = frames._flatten_umm(umm_records()[0])
    assert umm["message_id"] == "24010521X-ES-FIXTURE-1001"
    assert umm["start"] == "2024-02-01T06:00:00+01:00"
    assert umm["unavailable_unit"] == "GWh/d"
    assert not {"rss", "prev", "asset_string", "message_string"} & set(umm)
    assert frames._flatten_umm({"tags": ["a"]}) == {"tags": "a"}


def test_listing_shapes() -> None:
    """This function checks that the listing is grouped by operator type, or a bare list."""
    assert frames._listing_companies({"SSO": [{"a": 1}, "junk"], "error": None}) == [
        {"a": 1}
    ]
    assert frames._listing_companies([{"b": 2}]) == [{"b": 2}]
    with pytest.raises(RuntimeError, match="Unexpected listing"):
        frames._listing_companies("nope")
