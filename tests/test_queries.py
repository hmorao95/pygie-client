"""This module tests pygie.queries: argument checks and query parameters."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import Any  # For type hints

import pandas as pd  # For the expected timestamps
import pytest  # For parametrising and raises

from fakes import ES, ES_GROUP  # For fixture company and facility codes
from pygie import client as client_module  # For the client's small helpers
from pygie import frames, queries  # For the frame and query helpers


@pytest.mark.parametrize(
    ("start", "end", "first", "last"),
    [
        ("2024", "2024", "2024-01-01", "2024-12-31"),
        ("2024-Q2", "2024-Q2", "2024-04-01", "2024-06-30"),
        ("2024-02", "2024-02", "2024-02-01", "2024-02-29"),
        ("2024-06-15", "2024-06-15T12:00", "2024-06-15", "2024-06-15"),
        (pd.Timestamp("2024-01-05").date(), None, "2024-01-05", None),
        (pd.Timestamp("2024-01-05 18:00"), None, "2024-01-05", None),
        ("2024.10", "2024.10", "2024-10-01", "2024-10-31"),
        (2024, 202410, "2024-01-01", "2024-10-31"),
        # One reading only: 13 or more cannot be a month.
        ("30/11/2026", "11/30/2026", "2026-11-30", "2026-11-30"),
        ("11/11/2026", "1 Dec 2026", "2026-11-11", "2026-12-01"),
        ("20261101", "11/2026", "2026-11-01", "2026-11-30"),
        (None, None, None, None),
    ],
)
def test_day_bounds(start: Any, end: Any, first: str | None, last: str | None) -> None:
    """This function checks that bounds are inclusive periods turned into first and last gas days."""
    lo, hi = queries._day_bounds(start, end)
    assert (lo and f"{lo:%Y-%m-%d}") == first
    assert (hi and f"{hi:%Y-%m-%d}") == last


def test_day_bounds_reject_reversed_and_bad() -> None:
    """This function checks that a reversed range or an unreadable bound is an error."""
    with pytest.raises(ValueError, match="is after end"):
        queries._day_bounds("2024-02", "2024-01")
    with pytest.raises(ValueError, match="Cannot parse"):
        queries._day_bounds("someday", None)


@pytest.mark.parametrize(
    "bound",
    [
        "01/11/2026",
        "01.11.2026",
        "1-11-2026 12:00",
        "Sun 01/11/2026",
        "01 / 11 / 2026",
        "30/11/26",
        "1 Dec",
        "12:00",
        2024.1,
    ],
)
def test_day_bounds_reject_two_readings(bound: Any) -> None:
    """This function checks that a date with more than one reading is an error that names the accepted form."""
    with pytest.raises(ValueError, match=r"start=.* more than one way.*2026-11-01"):
        queries._day_bounds(bound, None)
    with pytest.raises(ValueError, match=r"end=.* more than one way.*2026-11-01"):
        queries._day_bounds(None, bound)


@pytest.mark.parametrize(
    ("given", "text"),
    [
        ("30/11/2026", "2026-11-30"),
        ("11-30-2026", "2026-11-30"),
        ("7. 7. 2026", "2026-07-07"),
        ("30.11.2026 18:00", "2026-11-30 18:00"),
        ("2026-11-30", "2026-11-30"),
        ("11/2026", "11/2026"),
    ],
)
def test_a_day_with_its_year_last_is_rewritten(given: str, text: str) -> None:
    """This function checks that a day with one reading reaches the period parser in ISO form."""
    assert queries._bound_text(given, "start") == text


def test_day_bounds_today_is_included() -> None:
    """This function checks that end="today" keeps the current day, though the clock is read twice."""
    day = pd.Timestamp.now().normalize()
    for _ in range(50):
        _, last = queries._day_bounds(None, "today")
        assert last is not None
        assert last >= day


def test_small_helpers() -> None:
    """This function checks the list, country, choice, page-count and text helpers."""
    assert queries._as_list(None) == []
    assert queries._as_list("ES") == ["ES"]
    assert queries._as_list([" es", "", 3]) == ["es", "3"]
    assert queries._countries(["es", "FR", "ES"]) == ["ES", "FR"]
    assert queries._choice(None, ("eu",), "region") is None
    assert queries._choice(" EU ", ("eu",), "region") == "eu"
    with pytest.raises(ValueError, match="region must be one of eu, got 'x'"):
        queries._choice("x", ("eu",), "region")
    assert client_module._as_int("3") == 3
    assert client_module._as_int(2.0) == 2
    assert client_module._as_int(None) == 0
    assert client_module._as_int("inf") == 0
    assert frames._text(None) is None
    assert frames._text({"url": "u"}) == "u"
    assert frames._text({"other": 1}) == "{'other': 1}"
    assert frames._join([None, "a", {"name": "b"}]) == "a; b"
    assert frames._join([]) is None
    assert frames._code({"eic": "X"}) == "X"
    assert frames._code({"name": "no code"}) is None
    assert frames._code("") is None
    assert frames._code("FR") == "FR"
    assert queries._date_params(None, None, ("from", "to")) == []


def test_target_params_and_label() -> None:
    """This function checks that a target selects an aggregate or a country/company/facility chain."""
    assert queries._Target(region="eu").params() == [("type", "eu")]
    target = queries._Target(country="ES", company=ES, facility=ES_GROUP)
    assert target.params() == [
        ("country", "ES"),
        ("company", ES),
        ("facility", ES_GROUP),
    ]
    assert target.label() == f"ES/{ES}/{ES_GROUP}"
    assert queries._Target().params() == []
