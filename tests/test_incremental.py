"""This module tests pygie.incremental through update_csv: what an update fetches, and how often."""

from __future__ import annotations  # For postponed evaluation of annotations

import logging  # For log levels
from pathlib import Path  # For the temporary output paths
from typing import Any  # For type hints

import pandas as pd  # For the gas days and the stored files
import pytest  # For fixtures, parametrising and raises
from wrapkit.incremental import SchemaChangeError  # For the column-change error

from fakes import (
    ES_LNG2,  # For a second Spanish LNG company code
    FAKE_KEY,  # For the fake key
    FR,  # For the French fixture company code
    FR_A,  # For a French fixture facility code
    FR_B,  # For another French facility code
    MUG,  # For the terminal of the second LNG company
    PT,  # For the Portuguese fixture company code
    FakeGIE,  # For the fake API client
    series_queries,  # For the series requests made
)
from pygie import GIE  # For the client
from pygie import client as client_module  # For the page size

# Pages of 30 days and a look-back of 3 stand for GIE's 300 and the default 30.
PAGE, LOOKBACK = 30, 3
DAYS = pd.date_range("2022-01-01", periods=120)
SHAPES = pytest.mark.parametrize("tidy", [False, True], ids=["wide", "tidy"])
NO_DATA = pytest.mark.parametrize(
    "records", [False, True], ids=["left out", "status N"]
)


def text(days: pd.DatetimeIndex) -> set[str]:
    """This function returns days as the fake API writes them."""
    return {f"{d:%Y-%m-%d}" for d in days}


class Keeper:
    """This class updates one file as the gas days go by, each time with a new client."""

    def __init__(self, fake: FakeGIE, path: Path, dataset: str, **options: Any) -> None:
        """This method sets up the file and the options of every run."""
        self.fake, self.path, self.dataset, self.options = fake, path, dataset, options

    def run(self, published: int, **options: Any) -> list[dict[str, str]]:
        """This method updates once ``published`` days are out; returns the series requests made."""
        self.fake.days = DAYS[:published]
        self.fake.calls.clear()
        gie = GIE(FAKE_KEY)
        kwargs: dict[str, Any] = {"lookback_days": LOOKBACK, **self.options, **options}
        gie.update_csv(self.path, self.dataset, **kwargs)
        return series_queries(self.fake)

    def is_complete(self) -> bool:
        """This method tells whether the file is, byte for byte, what a first run from its first day writes."""
        again = self.path.with_name("again.csv")
        again.unlink(missing_ok=True)
        first = pd.read_csv(self.path)["date"].min()
        GIE(FAKE_KEY).update_csv(again, self.dataset, start=first, **self.options)
        return again.read_bytes() == self.path.read_bytes()


@pytest.fixture(autouse=True)
def short_pages(client: GIE, monkeypatch: pytest.MonkeyPatch) -> None:
    """This function puts the fake API in place for every test here, with short pages."""
    del client
    monkeypatch.setattr(client_module, "_PAGE_SIZE", PAGE)


@SHAPES
@pytest.mark.parametrize(
    ("dataset", "options"),
    [
        ("storage", {"country": "FR", "level": "facility"}),
        ("storage", {"level": "company"}),
        ("lng", {"country": "ES", "level": "facility"}),
    ],
)
def test_entity_new_to_the_listing_gets_its_history(
    fake: FakeGIE, tmp_path: Path, dataset: str, options: dict[str, Any], *, tidy: bool
) -> None:
    """This function checks that a facility or operator that GIE lists later is fetched from the file's first day, once."""
    groups = {"storage": ("agsi", "SSO"), "lng": ("alsi", "LSO")}
    platform, kind = groups[dataset]
    group = fake.listings[platform][kind]
    holder = group[0]["facilities"] if options["level"] == "facility" else group
    later = holder.pop()
    keeper = Keeper(fake, tmp_path / "x.csv", dataset, tidy=tidy, **options)
    keeper.run(70)
    before = len(keeper.run(71))
    holder.append(later)
    # 72 days are three pages; the others need one request each.
    assert len(keeper.run(72)) == before + 3
    assert keeper.is_complete()
    # From then on it is an entity like any other.
    asked = keeper.run(73)
    assert len(asked) == before + 1
    assert {q["from"] for q in asked} == {f"{DAYS[71 - LOOKBACK]:%Y-%m-%d}"}
    assert keeper.is_complete()


@SHAPES
def test_country_added_to_the_call_gets_its_history(
    fake: FakeGIE, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a country the file does not hold is fetched from the file's first day."""
    keeper = Keeper(fake, tmp_path / "x.csv", "storage", country="ES", tidy=tidy)
    keeper.run(50, start="2022-02")
    keeper.options["country"] = ["ES", "PT"]
    asked = keeper.run(55)
    assert [(q["country"], q["from"]) for q in asked] == [
        ("ES", f"{DAYS[49 - LOOKBACK]:%Y-%m-%d}"),
        ("PT", "2022-02-01"),
    ]
    assert keeper.is_complete()


@SHAPES
def test_two_calls_on_one_file_leave_no_gap(
    fake: FakeGIE, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that each entity is updated from its own last day, not from the file's."""
    keeper = Keeper(fake, tmp_path / "x.csv", "storage", tidy=tidy)
    keeper.run(10, country="ES", start="2022")
    keeper.run(10, country="FR", start="2022")
    keeper.run(70, country="ES")
    keeper.run(70, country="FR")
    keeper.options["country"] = ["ES", "FR"]
    assert keeper.is_complete()
    assert len(keeper.run(71)) == 2


@SHAPES
@NO_DATA
@pytest.mark.parametrize("silence", [10, 50])
def test_days_delivered_late_are_filled_in(
    fake: FakeGIE, tmp_path: Path, silence: int, *, records: bool, tidy: bool
) -> None:
    """This function checks that an operator that was silent for longer than the look-back has its days filled in."""
    keeper = Keeper(
        fake, tmp_path / "x.csv", "storage", country="FR", level="facility", tidy=tidy
    )
    silent = fake.no_data if records else fake.left_out
    silent[FR_B] = text(DAYS[40:])
    keeper.run(40)
    for day in (45, *range(60, 40 + silence, 20), 40 + silence):
        assert len(keeper.run(day)) == 2
    del silent[FR_B]
    keeper.run(40 + silence + 1)
    assert keeper.is_complete()
    assert len(keeper.run(40 + silence + 2)) == 2


@SHAPES
@NO_DATA
def test_closed_plant_costs_one_request_a_run(
    fake: FakeGIE, tmp_path: Path, *, records: bool, tidy: bool
) -> None:
    """This function checks that the days since a plant closed are not read again at every run."""
    silent = fake.no_data if records else fake.left_out
    silent[FR_B] = text(DAYS[10:])
    keeper = Keeper(
        fake, tmp_path / "x.csv", "storage", country="FR", level="facility", tidy=tidy
    )
    keeper.run(11)
    # Also around the day from which its last value is on an older page.
    for day in (12, 38, 41, 42, 44, 70, 71):
        asked = keeper.run(day)
        assert sorted(q["facility"] for q in asked) == [FR_A, FR_B]
    assert keeper.is_complete()
    # After a pause longer than a page the days without data are complete too.
    keeper.run(110)
    assert keeper.is_complete()
    assert len(keeper.run(110)) == 2


@SHAPES
@NO_DATA
def test_plant_that_never_reports_costs_one_request_a_run(
    fake: FakeGIE,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    records: bool,
    tidy: bool,
) -> None:
    """This function checks that a plant without a value is asked for once a run, and completed when it reports."""
    silent = fake.no_data if records else fake.left_out
    silent[FR_B] = text(DAYS)
    keeper = Keeper(
        fake, tmp_path / "x.csv", "storage", country="FR", level="facility", tidy=tidy
    )
    keeper.run(70)
    with caplog.at_level(logging.WARNING, logger="pygie"):
        assert [len(keeper.run(day)) for day in (71, 72, 73)] == [2, 2, 2]
    # The tidy file cannot show that the plant was asked for: the log says so.
    named = f"FR/{FR}/{FR_B}" in caplog.text
    assert named is (tidy and records)
    if named:
        assert "start='2022-01-01'" in caplog.text
        assert "--lookback-days 70 " in caplog.text
    silent[FR_B] = text(DAYS[:65])  # its first values, delivered in one go
    keeper.run(74)
    assert keeper.is_complete()
    assert len(keeper.run(75)) == 2


@SHAPES
@NO_DATA
def test_plant_that_has_just_opened_costs_one_request_a_run(
    fake: FakeGIE, tmp_path: Path, *, records: bool, tidy: bool
) -> None:
    """This function checks that the days before a plant opened are not asked for again."""
    silent = fake.no_data if records else fake.left_out
    silent[FR_B] = text(DAYS[:69])
    france = fake.listings["agsi"]["SSO"][0]["facilities"]
    opened = france.pop()
    keeper = Keeper(
        fake, tmp_path / "x.csv", "storage", country="FR", level="facility", tidy=tidy
    )
    keeper.run(69)
    france.append(opened)
    keeper.run(70)
    assert keeper.is_complete()
    assert [len(keeper.run(day)) for day in (71, 72, 78)] == [2, 2, 2]
    assert keeper.is_complete()


def test_default_lookback_is_thirty_days(fake: FakeGIE, tmp_path: Path) -> None:
    """This function checks how far back an update goes when nothing is said."""
    path = tmp_path / "x.csv"
    fake.days = DAYS[:50]
    GIE(FAKE_KEY).update_csv(path, "storage", country="ES")
    GIE(FAKE_KEY).update_csv(path, "storage", country="ES")
    assert series_queries(fake)[-1]["from"] == f"{DAYS[49 - 30]:%Y-%m-%d}"


def test_the_way_out_that_the_warning_names(fake: FakeGIE, tmp_path: Path) -> None:
    """This function checks that a start, or a look-back over the whole file, finds values older than the newest page."""
    fake.no_data[FR_B] = text(DAYS[20:])
    france = fake.listings["agsi"]["SSO"][0]["facilities"]
    closed = france.pop()
    ways: dict[str, dict[str, Any]] = {
        "start.csv": {"start": "2022-01-01"},
        "lookback.csv": {"lookback_days": 70},
    }
    for name, way in ways.items():
        keeper = Keeper(
            fake, tmp_path / name, "storage", country="FR", level="facility", tidy=True
        )
        keeper.run(70)
        france.append(closed)
        keeper.run(71)
        assert not keeper.is_complete()
        keeper.run(71, **way)
        assert keeper.is_complete()
        france.pop()


@SHAPES
def test_lookback_stops_at_the_first_day_of_the_file(
    fake: FakeGIE, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a second, identical run does not lengthen a short file backwards."""
    keeper = Keeper(fake, tmp_path / "x.csv", "lng", country=["ES", "FR"], tidy=tidy)
    keeper.run(33, start=DAYS[31].date())
    written = keeper.path.read_bytes()
    assert {q["from"] for q in keeper.run(33)} == {"2022-02-01"}
    assert keeper.path.read_bytes() == written
    keeper.run(33, lookback_days=40)
    assert keeper.path.read_bytes() == written
    # An explicit start still goes further back.
    keeper.run(33, start="2022-01-20")
    assert pd.read_csv(keeper.path)["date"].min() == "2022-01-20"


def test_a_longer_lookback_is_read_in_full(fake: FakeGIE, tmp_path: Path) -> None:
    """This function checks that revisions inside a look-back of several pages are found, for a silent plant too."""
    fake.no_data[FR_B] = text(DAYS[30:])
    for tidy in (False, True):
        fake.revised.clear()
        keeper = Keeper(
            fake,
            tmp_path / f"{tidy}.csv",
            "storage",
            country="FR",
            level="facility",
            tidy=tidy,
            lookback_days=50,
        )
        keeper.run(70)
        fake.revised = {(c, f"{DAYS[25]:%Y-%m-%d}"): "9.0000" for c in (FR_A, FR_B)}
        keeper.run(71)
        assert keeper.is_complete()


def test_an_order_from_the_oldest_day_is_read_in_full(
    fake: FakeGIE, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that no page is left out should GIE list the oldest day first."""
    newest_first = fake._series
    monkeypatch.setattr(fake, "_series", lambda p, q: newest_first(p, q)[::-1])
    fake.no_data[FR_B] = text(DAYS[10:])
    keeper = Keeper(fake, tmp_path / "x.csv", "storage", country="FR", level="facility")
    keeper.run(20)
    keeper.run(90)
    assert keeper.is_complete()


def test_update_before_the_last_stored_days_is_refused(
    fake: FakeGIE, tmp_path: Path
) -> None:
    """This function checks that an end before the look-back is an error, as a reversed range is."""
    keeper = Keeper(fake, tmp_path / "x.csv", "storage", country="ES")
    keeper.run(50)
    with pytest.raises(ValueError, match="is after end"):
        keeper.run(50, end="2022-01")


# --------------------------------------------------------------------------- #
# Columns
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("begun", "asked", "named"),
    [
        (("storage", False), ("storage", True), "does not hold tidy storage data"),
        (("storage", True), ("storage", False), "does not hold wide storage data"),
        (
            ("storage", False),
            ("lng", False),
            r"wide lng data: it has \['gas_in_storage'",
        ),
    ],
)
def test_another_shape_is_refused_before_a_request(
    fake: FakeGIE,
    tmp_path: Path,
    begun: tuple[str, bool],
    asked: tuple[str, bool],
    named: str,
) -> None:
    """This function checks that a file of another shape or dataset is refused, also with allow_schema_change."""
    path = tmp_path / "x.csv"
    Keeper(fake, path, begun[0], tidy=begun[1], country="ES").run(50)
    written = path.read_bytes()
    keeper = Keeper(fake, path, asked[0], tidy=asked[1], country="ES")
    for options in ({}, {"allow_schema_change": True}, {"start": "2022"}):
        with pytest.raises(SchemaChangeError, match=named):
            keeper.run(51, **options)
        assert fake.calls == []
    assert path.read_bytes() == written


def test_a_file_without_an_entity_column_is_refused(
    fake: FakeGIE, tmp_path: Path
) -> None:
    """This function checks that a CSV that lacks a key column is refused before a request."""
    path = tmp_path / "x.csv"
    path.write_text("date,country\n2022-01-01,ES\n", "utf-8")
    with pytest.raises(SchemaChangeError, match=r"lacks \['region', 'company'"):
        Keeper(fake, path, "storage", country="ES").run(50)
    assert fake.calls == []


def test_a_field_that_gie_adds_has_a_way_on(fake: FakeGIE, tmp_path: Path) -> None:
    """This function checks both remedies of the message for a wide file once GIE adds a field."""
    keeper = Keeper(fake, tmp_path / "x.csv", "storage", country=["ES", "FR"])
    keeper.run(10)
    written = keeper.path.read_bytes()
    fake.added = {"strategicStock": "1.5000"}
    with pytest.raises(SchemaChangeError) as excinfo:
        keeper.run(11)
    message = str(excinfo.value)
    assert "['strategic_stock']" in message
    assert "allow_schema_change=True (--allow-schema-change" in message
    assert "delete the file and run the same call again" in message
    assert keeper.path.read_bytes() == written
    # The first: go on with the file. The days fetched now get the field.
    keeper.run(11, allow_schema_change=True)
    stored = pd.read_csv(keeper.path)
    assert len(stored) == 2 * 11
    has_field = stored.dropna(subset=["strategic_stock"])
    assert set(has_field["date"]) == text(DAYS[9 - LOOKBACK : 11])
    assert stored["gas_in_storage"].notna().all()
    # The option is needed once, and an unchanged file stays as it is.
    merged = keeper.path.read_bytes()
    keeper.run(11)
    assert keeper.path.read_bytes() == merged
    keeper.run(12)
    assert len(pd.read_csv(keeper.path)) == 2 * 12
    # The second: delete the file.
    keeper.path.unlink()
    keeper.run(12)
    assert pd.read_csv(keeper.path)["strategic_stock"].notna().all()


def test_a_field_that_gie_drops_has_a_way_on(fake: FakeGIE, tmp_path: Path) -> None:
    """This function checks that a field gone from the answers is refused, and left empty with the option."""
    fake.added = {"strategicStock": "1.5000"}
    keeper = Keeper(fake, tmp_path / "x.csv", "storage", country="ES")
    keeper.run(10)
    fake.added = {}
    with pytest.raises(SchemaChangeError, match="which GIE's answer lacks"):
        keeper.run(11)
    keeper.run(11, allow_schema_change=True)
    stored = pd.read_csv(keeper.path)
    assert list(stored["strategic_stock"].notna()) == [True] * 10 + [False]
    assert stored["gas_in_storage"].notna().all()


def test_a_new_field_leaves_a_tidy_file_alone(fake: FakeGIE, tmp_path: Path) -> None:
    """This function checks that a tidy file, which has no column per field, goes on without the option."""
    keeper = Keeper(fake, tmp_path / "x.csv", "storage", country="ES", tidy=True)
    keeper.run(10)
    fake.added = {"strategicStock": "1.5000"}
    keeper.run(11)
    assert keeper.is_complete()


def test_entities_are_told_apart_by_every_code(fake: FakeGIE, tmp_path: Path) -> None:
    """This function checks that aggregates, countries, companies and facilities in one file keep their own days."""
    path = tmp_path / "x.csv"
    calls: list[dict[str, Any]] = [
        {"region": "eu"},
        {"country": "PT"},
        {"country": "PT", "company": PT},
        {"country": "ES", "company": ES_LNG2, "facility": MUG},
    ]
    for number, call in enumerate(calls):
        Keeper(fake, path, "lng", **call).run(10 + 2 * number, start="2022")
    for number, call in enumerate(calls):
        [query] = Keeper(fake, path, "lng", **call).run(20)
        assert query["from"] == f"{DAYS[10 + 2 * number - 1 - LOOKBACK]:%Y-%m-%d}"
    assert len(pd.read_csv(path)) == 4 * 20
