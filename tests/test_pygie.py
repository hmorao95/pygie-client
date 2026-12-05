"""Unit tests for :mod:`pygie`.

The tests never touch the network. A small in-memory stand-in for the GIE APIs
(:class:`FakeGIE`) answers the client's single HTTP choke point,
:meth:`GIE._request`, or a fake ``requests.Session`` is put underneath it.

Every payload here is HAND-MADE from the response format in GIE's API manual
v013 (March 2025, sections 2.1 to 2.5) and its cURL example: no key was
available when the package was written, so none of it was captured from the
live API. The EIC codes (``21X-ES-FIXTURE-1`` and so on) are made up; names
and magnitudes are only meant to look plausible.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import fire
import pandas as pd
import polars as pl
import pytest
import requests

import pygie
from pygie import DATASETS, GIE, KEY_ENV, core

if TYPE_CHECKING:
    from collections.abc import Iterator

# A made-up key, long enough for the redaction filter to register it.
_KEY = "fixture0key0abcdef0123456789abcd"  # a made-up key

# --------------------------------------------------------------------------- #
# Hand-made fixtures (shapes from the API manual v013, values invented)
# --------------------------------------------------------------------------- #
_ES, _FR, _PT = "21X-ES-FIXTURE-1", "21X-FR-FIXTURE-1", "21X-PT-FIXTURE-1"
_ES_GROUP, _FR_A, _FR_B = "21W-ES-FIXTURE-A", "21W-FR-FIXTURE-A", "21W-FR-FIXTURE-B"
_ES_LNG, _ES_LNG2 = "21X-ES-FIXTURE-L", "21X-ES-FIXTURE-R"
_BCN, _CTG, _MUG = "21W-ES-FIXTURE-BCN", "21W-ES-FIXTURE-CTG", "21W-ES-FIXTURE-MUG"
_FR_LNG, _MONTOIR = "21X-FR-FIXTURE-L", "21W-FR-FIXTURE-MON"


def _facility(
    name: str,
    eic: str,
    kind: str,
    country: Any,
    company: str,
    start: Any = "2011-01-01",
) -> dict[str, Any]:
    """One facility of the ``about?show=listing`` answer (manual 2.1.1)."""
    return {
        "name": name,
        "type": kind,
        "eic": eic,
        "country": country,
        "company": company,
        "url": f"{eic}/{company}",
        "operational_start_date": start,
        "operational_end_date": None,
    }


def _listings() -> dict[str, Any]:
    """The company listings of AGSI+ and ALSI, grouped by operator type."""
    france = {"code": "FR", "name": "France"}  # the listing may nest the country
    return {
        "agsi": {
            "SSO": [
                {
                    "name": "Storengy",
                    "short_name": "Storengy",
                    "type": "SSO",
                    "eic": _FR,
                    "country": france,
                    "url": f"FR/{_FR}",
                    "facilities": [
                        _facility("Sediane B", _FR_A, "ASR", france, _FR),
                        _facility("Manosque", _FR_B, "ASF", france, _FR),
                    ],
                },
                {
                    "name": "Enagas GTS",
                    "short_name": "Enagas",
                    "type": "SSO",
                    "eic": _ES,
                    "country": "ES",
                    "url": f"ES/{_ES}",
                    "facilities": [
                        _facility("Enagas storage group", _ES_GROUP, "GRP", "ES", _ES)
                    ],
                },
                {
                    "name": "REN Armazenagem",
                    "short_name": "REN",
                    "type": "SSO",
                    "eic": _PT,
                    "country": "PT",
                    "url": f"PT/{_PT}",
                    "facilities": [
                        _facility("Carrico", "21W-PT-FIXTURE-A", "ASF", "PT", _PT, None)
                    ],
                },
            ]
        },
        "alsi": {
            "LSO": [
                {
                    "name": "Enagas Transporte",
                    "short_name": "Enagas",
                    "type": "LSO",
                    "eic": _ES_LNG,
                    "country": "ES",
                    "facilities": [
                        _facility("Barcelona", _BCN, "LAND", "ES", _ES_LNG),
                        _facility("Cartagena", _CTG, "LAND", "ES", _ES_LNG),
                    ],
                },
                {
                    "name": "Reganosa",
                    "short_name": "Reganosa",
                    "type": "LSO",
                    "eic": _ES_LNG2,
                    "country": "ES",
                    "facilities": [_facility("Mugardos", _MUG, "LAND", "ES", _ES_LNG2)],
                },
                {
                    "name": "Elengy",
                    "short_name": "Elengy",
                    "type": "LSO",
                    "eic": _FR_LNG,
                    "country": "FR",
                    "facilities": [
                        _facility("Montoir", _MONTOIR, "LAND", "FR", _FR_LNG)
                    ],
                },
            ]
        },
    }


# The gas days the fake serves for every entity.
_DAYS = pd.date_range("2024-01-01", "2024-01-12", freq="D")

_NAMES = {
    "ES": "Spain",
    "FR": "France",
    "PT": "Portugal",
    _ES: "Enagas GTS",
    _FR: "Storengy",
    _ES_GROUP: "Enagas storage group",
    _FR_A: "Sediane B",
    _FR_B: "Manosque",
    _ES_LNG: "Enagas Transporte",
    _ES_LNG2: "Reganosa",
    _BCN: "Barcelona",
    _CTG: "Cartagena",
    _MUG: "Mugardos",
}


def _storage_record(
    code: str, day: pd.Timestamp, i: int, kind: str | None
) -> dict[str, Any]:
    """One AGSI+ facility report (manual 2.3.1); numbers arrive as text."""
    record: dict[str, Any] = {
        "name": _NAMES.get(code, code.upper()),
        "code": code,
        "url": code,
        "updatedAt": f"{(day + pd.Timedelta(days=1)):%Y-%m-%d} 18:31:04",
        "gasDayStart": f"{day:%Y-%m-%d}",
        "gasInStorage": f"{30 + i / 10:.4f}",
        # The first day has no injection reported: GIE sends "-".
        "injection": "-" if i == 0 else f"{10 + i:.2f}",
        "withdrawal": f"{50 + i:.2f}",
        "netWithdrawal": f"{40:.2f}",
        "workingGasVolume": "35.0000",
        "injectionCapacity": "130.00",
        "withdrawalCapacity": "190.00",
        "status": "E" if i == len(_DAYS) - 1 else "C",
        "trend": "-0.13",
        "full": f"{(30 + i / 10) / 35 * 100:.2f}",
        "info": [] if i else ["https://agsi.gie.eu/news/371616"],
    }
    if kind is None:  # countries and aggregates
        record |= {
            "consumption": "330.5000",
            "consumptionFull": "9.11",
            "coveredCapacity": "100.00",
        }
    else:
        record |= {
            "type": kind,
            "contractedCapacity": "33.0000",
            "availableCapacity": "2.0000",
        }
    return record


def _lng_record(
    code: str, day: pd.Timestamp, i: int, kind: str | None
) -> dict[str, Any]:
    """One ALSI facility report (manual 2.4.1): inventory and DTMI are arrays."""
    record: dict[str, Any] = {
        "name": _NAMES.get(code, code.upper()),
        "code": code,
        "url": code,
        "updatedAt": f"{(day + pd.Timedelta(days=1)):%Y-%m-%d} 19:02:11",
        "gasDayStart": f"{day:%Y-%m-%d}",
        "inventory": {"lng": f"{350 + i:.2f}", "gwh": f"{2345.6 + i:.1f}"},
        "sendOut": f"{150 + i:.1f}",
        "dtmi": {"lng": "760.00", "gwh": "5092.0"},
        "dtrs": "544.0",
        "status": "C",
        "info": [],
    }
    if kind is None:
        record["coveredCapacity"] = "-"
    else:
        record |= {
            "type": kind,
            "contractedCapacity": "300.0",
            "availableCapacity": "244.0",
        }
    return record


def _facility_kinds() -> dict[str, str]:
    """Facility EIC to type, from the listings."""
    return {
        f["eic"]: f["type"]
        for listing in _listings().values()
        for group in listing.values()
        for company in group
        for f in company["facilities"]
    }


def _unavailability() -> dict[str, list[dict[str, Any]]]:
    """Unavailability reports (manual 2.3.2 and 2.4.2)."""
    return {
        "agsi": [
            {
                "published": "2024-01-03 10:00:00",
                "country": {"name": "France", "code": "FR"},
                "company": {"name": "Storengy", "eic": _FR},
                "facility": {"name": "Manosque", "eic": _FR_B},
                "start": "2024-02-10 06:00:00",
                "end": "2024-02-20 06:00:00",
                "volume": "0.120",
                "injection": "10.0",
                "withdrawal": "25.5",
                "description": "Annual maintenance",
                "end_flag": "Estimated",
                "type": "Planned",
            },
            {
                "published": "2024-01-02 08:15:00",
                "country": {"name": "Spain", "code": "ES"},
                "company": {"name": "Enagas GTS", "eic": _ES},
                "facility": {"name": "Enagas storage group", "eic": _ES_GROUP},
                "start": "2024-01-02 06:00:00",
                "end": "2024-01-04 06:00:00",
                "volume": "-",
                "injection": "5.0",
                "withdrawal": "0.0",
                "description": "Compressor trip",
                "end_flag": "Confirmed",
                "type": "Unplanned",
            },
        ],
        "alsi": [
            {
                "published": "2024-01-04 12:00:00",
                "country": {"name": "Spain", "code": "ES"},
                "company": {"name": "Reganosa", "eic": _ES_LNG2},
                "facility": {"name": "Mugardos", "eic": _MUG},
                "start": "2024-03-01 06:00:00",
                "end": "2024-03-05 06:00:00",
                "capacity": "120.000",
                "description": "Jetty works",
                "end_flag": "Confirmed",
                "type": "Planned",
            }
        ],
    }


def _umm() -> list[dict[str, Any]]:
    """Urgent market messages (manual 2.5.1), with offsets on the timestamps."""
    return [
        {
            "submitted": "2024-01-05T09:00:00+01:00",
            "reportingEntity": {"name": "Enagas GTS", "code": _ES, "type": "TSO"},
            "reportingEntityString": "Enagas GTS 21X-ES-FIXTURE-1 TSO",
            "message": {
                "messageId": "24010521X-ES-FIXTURE-1001",
                "messageType": "Transmission system unavailability",
                "reportType": "Gas",
                "unavailabilityType": "Planned",
            },
            "messageString": "...",
            "status": "Active",
            "from": "2024-02-01T06:00:00+01:00",
            "to": "2024-02-03T06:00:00+01:00",
            "duration": "2 days",
            "marketParticipant": {"code": _ES, "name": "Enagas GTS"},
            "marketParticipantString": "...",
            "asset": {"name": "VIP Pirineos", "code": "21Z-FIXTURE-VIP"},
            "assetString": "...",
            "direction": "Exit",
            "unavailable": {"capacity": "45.5", "unit": "GWh/d"},
            "available": {"capacity": "180.0", "unit": "GWh/d"},
            "technical": {"capacity": "225.5", "unit": "GWh/d"},
            "balancingZone": {"code": "ES-PVB", "name": "PVB Spain"},
            "balancingZoneString": "...",
            "unavailabilityReason": "Maintenance",
            "remarks": "",
            "Published": "2024-01-05T09:01:00+01:00",
            "rss": "PD94bWwgdmVyc2lvbj0iMS4wIj8+",
            "prev": [{"message": {"messageId": "older"}}],
        },
        {
            "submitted": "2024-01-04T09:00:00+01:00",
            "reportingEntity": {"name": "Storengy", "code": _FR, "type": "SSO"},
            "message": {
                "messageId": "24010421X-FR-FIXTURE-1001",
                "messageType": "Storage unavailability",
                "reportType": "Gas",
                "unavailabilityType": "Unplanned",
            },
            "status": "Inactive",
            "from": "2024-01-04T06:00:00+01:00",
            "to": "2024-01-05T06:00:00+01:00",
            "duration": "1 day",
            "asset": {"name": "Manosque", "code": _FR_B},
            "direction": "Entry",
            "unavailable": {"capacity": "-", "unit": "GWh/d"},
            "unavailabilityReason": "Trip",
            "Published": "2024-01-04T09:00:30+01:00",
        },
    ]


def _envelope(
    data: list[dict[str, Any]], params: dict[str, str], dataset: str
) -> dict[str, Any]:
    """Page ``data`` the way the API does (``size`` capped at 300)."""
    size = min(int(params.get("size", "30")), 300)
    page = int(params.get("page", "1"))
    chunk = data[(page - 1) * size : page * size]
    return {
        "last_page": math.ceil(len(data) / size),
        "total": len(chunk),
        "dataset": dataset,
        "gas_day": "2024-01-12",
        "data": chunk,
    }


class FakeGIE:
    """An in-memory stand-in for the AGSI+, ALSI and IIP APIs."""

    def __init__(self) -> None:
        """Set up the fake."""
        self.listings = _listings()
        self.unavailability = _unavailability()
        self.umm = _umm()
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.ignore_dates = False  # behave as if the API ignored from/to
        self.revised: dict[tuple[str, str], str] = {}  # (code, day) -> gasInStorage
        self.confirmed: set[tuple[str, str]] = set()  # (code, day) now status C
        self.kinds = _facility_kinds()

    def request(self, platform: str, path: str = "", params: Any = ()) -> Any:
        """Answer one request like the API would."""
        query = dict(params)
        self.calls.append((platform, path, query))
        if path == "about":
            return self.listings[platform]
        if path == "unavailability":
            rows = [
                r
                for r in self.unavailability[platform]
                if "country" not in query or r["country"]["code"] == query["country"]
            ]
            return _envelope(rows, query, "Unavailability Reports")
        if platform == "iip":
            return _envelope(self.umm, query, "UMM")
        return _envelope(self._series(platform, query), query, "storage")

    def _series(self, platform: str, query: dict[str, str]) -> list[dict[str, Any]]:
        """The daily records of the entity a query selects, newest first."""
        code = (
            query.get("facility")
            or query.get("company")
            or query.get("country")
            or query["type"]
        )
        kind = self.kinds.get(query["facility"]) if "facility" in query else None
        build = _storage_record if platform == "agsi" else _lng_record
        rows = []
        for i, day in enumerate(_DAYS):
            text = f"{day:%Y-%m-%d}"
            if not self.ignore_dates and (
                ("from" in query and text < query["from"])
                or ("to" in query and text > query["to"])
            ):
                continue
            row = build(code, day, i, kind if "facility" in query else None)
            if (code, text) in self.revised:
                row["gasInStorage"] = self.revised[code, text]
            if (code, text) in self.confirmed:
                row["status"] = "C"
            rows.append(row)
        return rows[::-1]


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """Remove the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("pygie")
    for handler in list(logger.handlers):
        if getattr(handler, core._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture(autouse=True)
def _no_key_in_env(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Start every test except the live one without a key in the environment."""
    if request.node.get_closest_marker("live") is None:
        for name in core._KEY_ENVS:
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fake() -> FakeGIE:
    """The fake API behind the ``client`` fixture."""
    return FakeGIE()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeGIE) -> GIE:
    """A cache-free client answered by the fake API."""
    monkeypatch.setattr(
        GIE,
        "_request",
        lambda self, platform, path="", params=(): fake.request(platform, path, params),
    )
    return GIE(api_key=_KEY, cache_dir=None, requests_per_second=None)


def _series(fake: FakeGIE) -> list[dict[str, str]]:
    """Parameters of the time-series requests (not the listing)."""
    return [q for platform, path, q in fake.calls if not path and platform != "iip"]


# --------------------------------------------------------------------------- #
# Registry and parameters
# --------------------------------------------------------------------------- #
def test_datasets_and_dataset_properties() -> None:
    """The registry lists every dataset with its endpoint and units."""
    table = GIE.datasets()
    assert list(table["key"]) == list(DATASETS)
    assert list(table.columns) == ["key", "platform", "endpoint", "title", "units"]
    storage = DATASETS["storage"]
    assert storage.url == "https://agsi.gie.eu/api"
    assert storage.units["gas_in_storage"] == "TWh"
    assert storage.is_series
    assert (
        DATASETS["lng_unavailability"].url == "https://alsi.gie.eu/api/unavailability"
    )
    assert not DATASETS["umm"].is_series
    assert "1000 m3 LNG" in str(table.set_index("key").loc["lng", "units"])


def test_known_series_and_platform() -> None:
    """Dataset and platform spellings resolve, others fail clearly."""
    assert core._known(" Storage ").key == "storage"
    with pytest.raises(ValueError, match="Unknown dataset 'gas'"):
        core._known("gas")
    with pytest.raises(ValueError, match="not a daily time series"):
        core._series_spec("umm")
    assert core._platform("LNG") == "alsi"
    assert core._platform("agsi") == "agsi"
    with pytest.raises(ValueError, match="'storage' \\(AGSI\\+\\) or 'lng'"):
        core._platform("iip")
    assert core._platform_name("alsi") == "lng"
    assert core._platform_name("agsi") == "storage"


@pytest.mark.parametrize(
    ("start", "end", "first", "last"),
    [
        ("2024", "2024", "2024-01-01", "2024-12-31"),
        ("2024-Q2", "2024-Q2", "2024-04-01", "2024-06-30"),
        ("2024-02", "2024-02", "2024-02-01", "2024-02-29"),
        ("2024-06-15", "2024-06-15T12:00", "2024-06-15", "2024-06-15"),
        (pd.Timestamp("2024-01-05").date(), None, "2024-01-05", None),
        (None, None, None, None),
    ],
)
def test_day_bounds(start: Any, end: Any, first: str | None, last: str | None) -> None:
    """Bounds are inclusive periods turned into first and last gas days."""
    lo, hi = core._day_bounds(start, end)
    assert (lo and f"{lo:%Y-%m-%d}") == first
    assert (hi and f"{hi:%Y-%m-%d}") == last


def test_day_bounds_reject_reversed_and_bad() -> None:
    """A reversed range or an unreadable bound is an error."""
    with pytest.raises(ValueError, match="is after end"):
        core._day_bounds("2024-02", "2024-01")
    with pytest.raises(ValueError, match="Cannot parse"):
        core._day_bounds("someday", None)


def test_small_helpers() -> None:
    """List, country, choice, page-count and text helpers."""
    assert core._as_list(None) == []
    assert core._as_list("ES") == ["ES"]
    assert core._as_list([" es", "", 3]) == ["es", "3"]
    assert core._countries(["es", "FR", "ES"]) == ["ES", "FR"]
    assert core._choice(None, ("eu",), "region") is None
    assert core._choice(" EU ", ("eu",), "region") == "eu"
    with pytest.raises(ValueError, match="region must be one of eu, got 'x'"):
        core._choice("x", ("eu",), "region")
    assert core._as_int("3") == 3
    assert core._as_int(2.0) == 2
    assert core._as_int(None) == 0
    assert core._as_int("inf") == 0
    assert core._text(None) is None
    assert core._text({"url": "u"}) == "u"
    assert core._text({"other": 1}) == "{'other': 1}"
    assert core._join([None, "a", {"name": "b"}]) == "a; b"
    assert core._join([]) is None
    assert core._code({"eic": "X"}) == "X"
    assert core._code({"name": "no code"}) is None
    assert core._code("") is None
    assert core._code("FR") == "FR"
    assert core._date_params(None, None, ("from", "to")) == []


def test_target_params_and_label() -> None:
    """A target selects an aggregate or a country/company/facility chain."""
    assert core._Target(region="eu").params() == [("type", "eu")]
    target = core._Target(country="ES", company=_ES, facility=_ES_GROUP)
    assert target.params() == [
        ("country", "ES"),
        ("company", _ES),
        ("facility", _ES_GROUP),
    ]
    assert target.label() == f"ES/{_ES}/{_ES_GROUP}"
    assert core._Target().params() == []


def test_flatten_records() -> None:
    """Nested blocks become prefixed columns; entities become code and name."""
    flat = core._flatten(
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
    entity = core._flatten(
        {"company": {"name": "N", "eic": "E"}, "x": {"a": 1}}, entities=True
    )
    assert entity == {"company": "E", "company_name": "N", "x_a": 1}
    umm = core._flatten_umm(_umm()[0])
    assert umm["message_id"] == "24010521X-ES-FIXTURE-1001"
    assert umm["start"] == "2024-02-01T06:00:00+01:00"
    assert umm["unavailable_unit"] == "GWh/d"
    assert not {"rss", "prev", "asset_string", "message_string"} & set(umm)
    assert core._flatten_umm({"tags": ["a"]}) == {"tags": "a"}


def test_listing_shapes() -> None:
    """The listing is grouped by operator type, or a bare list."""
    assert core._listing_companies({"SSO": [{"a": 1}, "junk"], "error": None}) == [
        {"a": 1}
    ]
    assert core._listing_companies([{"b": 2}]) == [{"b": 2}]
    with pytest.raises(RuntimeError, match="Unexpected listing"):
        core._listing_companies("nope")


# --------------------------------------------------------------------------- #
# Key handling and redaction
# --------------------------------------------------------------------------- #
def test_key_from_environment_and_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    """GIE_API_KEY wins over GIE_APIKEY; an explicit argument wins over both."""
    monkeypatch.setenv("GIE_APIKEY", "cran-style-key-123456")
    assert GIE(cache_dir=None)._key() == "cran-style-key-123456"
    monkeypatch.setenv(KEY_ENV, f" {_KEY} ")
    assert GIE(cache_dir=None)._key() == _KEY
    assert (
        GIE(api_key="explicit-key-0000", cache_dir=None)._key() == "explicit-key-0000"
    )
    # An explicit empty key means "no key", whatever the environment says.
    with pytest.raises(ValueError, match="No GIE API key"):
        GIE(api_key="", cache_dir=None)._key()


def test_missing_key_fails_before_any_request() -> None:
    """Without a key no request is sent; the message says how to get one."""
    session = FakeSession()
    gie = _session_client(session, api_key=None)
    with pytest.raises(
        ValueError,
        match=r"set the GIE_API_KEY environment variable.*agsi\.gie\.eu/account",
    ):
        gie.storage("ES")
    assert session.calls == []


def test_repr_hides_key(fake_home: Path) -> None:
    """The repr says whether a key is set, never what it is."""
    gie = GIE(api_key=_KEY)
    assert _KEY not in repr(gie)
    assert repr(gie).endswith("api_key=set)")
    assert repr(GIE(api_key="")).endswith("api_key=unset)")
    assert gie.cache_dir == fake_home / ".cache" / "pygie"
    assert "gie-api" in str(gie.session.headers["User-Agent"])
    # The key is sent per request, never stored on the session.
    assert _KEY not in json.dumps(dict(gie.session.headers))


def test_key_is_redacted_from_logs(caplog: pytest.LogCaptureFixture) -> None:
    """A registered key is masked in URLs, headers and messages of every HTTP logger."""
    GIE(api_key=_KEY, cache_dir=None)  # registers the key with the filter
    lines = [
        (
            "urllib3.connectionpool",
            '%s://%s:%s "GET %s HTTP/1.1" 200 120',
            ("https", "agsi.gie.eu", 443, f"/api?country=ES&key={_KEY}"),
        ),
        (
            "urllib3.connectionpool",
            "send: headers %s",
            ({"x-key": _KEY, "User-Agent": "ua"},),
        ),
        ("httpx", "HTTP Request: GET %s", (f"https://alsi.gie.eu/api?x-key={_KEY}",)),
        ("pygie", "leak %s", (_KEY,)),
    ]
    for name, fmt, args in lines:
        with caplog.at_level(logging.DEBUG, logger=name):
            logging.getLogger(name).debug(fmt, *args)
    assert _KEY not in caplog.text
    assert "key=***" in caplog.text
    assert "'x-key': '***'" in caplog.text
    assert "leak ***" in caplog.text
    # An unregistered key is still masked after "key=" in a URL.
    assert core._REDACT.redact("https://agsi.gie.eu/api?key=other123&page=1") == (
        "https://agsi.gie.eu/api?key=***&page=1"
    )


class FakeResponse:
    """A minimal stand-in for :class:`requests.Response`."""

    def __init__(self, status: int, body: Any = None, text: str = "") -> None:
        """Set up the fake."""
        self.status_code = status
        self._body = body
        self.text = text if body is None else json.dumps(body)
        self.reason = "Reason"
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        """Return the decoded body, or fail like a non-JSON answer."""
        if self._body is None:
            msg = "not JSON"
            raise ValueError(msg)
        return self._body


class FakeSession:
    """Answers GETs from a queue of responses (or exceptions) and records the calls."""

    def __init__(self, *responses: FakeResponse | Exception) -> None:
        """Set up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """Return (or raise) the next queued response."""
        self.calls.append({"url": url, **kwargs})
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _session_client(
    session: FakeSession,
    tmp_path: Path | None = None,
    api_key: str | None = _KEY,
    **kwargs: Any,
) -> GIE:
    """Build a client on a fake session (the throttle sleeps instantly)."""
    return GIE(
        api_key=api_key,
        cache_dir=tmp_path,
        requests_per_second=None,
        session=cast("requests.Session", session),
        **kwargs,
    )


def test_request_sends_key_header_and_caches_without_it(tmp_path: Path) -> None:
    """The key goes in the x-key header only; the cache never holds it."""
    payload = {"last_page": 1, "total": 1, "data": [{"name": "EU"}]}
    session = FakeSession(FakeResponse(200, payload))
    gie = _session_client(session, tmp_path)
    params = [("type", "eu"), ("page", "1")]
    assert gie._request("agsi", "", params) == payload
    call = session.calls[0]
    assert call["url"] == "https://agsi.gie.eu/api"
    assert call["params"] == params
    assert call["headers"] == {"x-key": _KEY}
    assert all(_KEY not in str(v) for k, v in params)
    # A second client with another key reads the same cache entry.
    again = _session_client(session, tmp_path, api_key="another-key-123456")
    assert again._request("agsi", "", params) == payload
    assert len(session.calls) == 1
    files = list(tmp_path.iterdir())
    assert len(files) == 1
    assert _KEY not in files[0].name
    assert _KEY not in files[0].read_text("utf-8")


def test_error_payload_with_status_200(tmp_path: Path) -> None:
    """GIE's HTTP 200 'access denied' answer is an error, not data, and is not cached."""
    denied = {
        "last_page": 0,
        "total": 0,
        "dataset": "storage ERROR",
        "error": "access denied",
        "message": "Invalid or missing API key",
        "data": [],
    }
    session = FakeSession(
        FakeResponse(200, denied),
        FakeResponse(
            200,
            {
                "SSO": [],
                "error": "access denied",
                "message": "Invalid or missing API key",
            },
        ),
    )
    gie = _session_client(session, tmp_path)
    with pytest.raises(
        RuntimeError,
        match=r"GIE API error for agsi/api: access denied: Invalid or missing API key \(check GIE_API_KEY",
    ):
        gie._request("agsi", "", [("country", "ES")])
    with pytest.raises(RuntimeError, match="agsi/api/about"):
        gie._request("agsi", "about", [("show", "listing")])
    assert list(tmp_path.iterdir()) == []


def test_errors_never_quote_the_key() -> None:
    """An answer or exception that echoes the key is reported with it masked."""
    session = FakeSession(
        FakeResponse(200, {"error": "denied", "message": f"bad key {_KEY}"}),
        FakeResponse(403, {"message": f"forbidden for {_KEY}"}),
        FakeResponse(404, None, f"<html>no {_KEY}</html>"),
        FakeResponse(200, None, f"oops {_KEY}"),
        requests.ConnectionError(f"refused, headers={{'x-key': '{_KEY}'}}"),
    )
    gie = _session_client(session, max_retries=0)
    messages = []
    for _ in range(5):
        with pytest.raises(RuntimeError) as excinfo:
            gie._request("alsi", "", [("country", "ES")])
        messages.append(str(excinfo.value))
        assert excinfo.value.__cause__ is None
        assert excinfo.value.__suppress_context__ or excinfo.value.__context__ is None
    assert all(_KEY not in m for m in messages)
    assert "HTTP 403" in messages[1]
    assert "HTTP 404" in messages[2]
    assert "other than JSON" in messages[3]
    assert "request to alsi/api failed" in messages[4]


def test_http_error_shapes() -> None:
    """HTTP errors give a short message whatever the body."""
    session = FakeSession(
        FakeResponse(500, None, ""),
        FakeResponse(400, ["odd"]),
        FakeResponse(400, {"error": "bad request"}),
    )
    gie = _session_client(session, max_retries=0)
    with pytest.raises(RuntimeError, match=r"HTTP 500\) for iip/api: Reason"):
        gie._request("iip")
    with pytest.raises(RuntimeError, match=r"\['odd'\]"):
        gie._request("iip")
    with pytest.raises(RuntimeError, match=r"bad request$"):
        gie._request("iip")


def _count_turns(gie: GIE, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record each wait on the client's throttle, without sleeping."""
    turns: list[float] = []
    monkeypatch.setattr(gie._throttle, "wait", lambda: turns.append(1.0))
    return turns


def _limited(retry_after: str | None = None) -> FakeResponse:
    """A 429 'too many requests' answer, with a Retry-After if given."""
    resp = FakeResponse(429, {"message": "Too Many Requests"})
    if retry_after is not None:
        resp.headers["Retry-After"] = retry_after
    return resp


def test_retries_on_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 429 with Retry-After is waited out in full and retried through the throttle."""
    sleeps: list[float] = []
    monkeypatch.setattr("pygie.core.time.sleep", sleeps.append)
    session = FakeSession(_limited("90"), FakeResponse(200, {"data": []}))
    gie = _session_client(session, max_retries=2)
    turns = _count_turns(gie, monkeypatch)
    assert gie._request("agsi") == {"data": []}
    assert sleeps == [90.0]
    assert len(turns) == 2


def test_rate_limit_without_retry_after_waits_out_the_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bare 429 waits GIE's 60-second block, not a short back-off."""
    sleeps: list[float] = []
    monkeypatch.setattr("pygie.core.time.sleep", sleeps.append)
    session = FakeSession(_limited(), _limited(), FakeResponse(200, {"data": []}))
    gie = _session_client(session, max_retries=2)
    turns = _count_turns(gie, monkeypatch)
    assert gie._request("alsi") == {"data": []}
    assert sleeps == [60.0, 60.0]
    assert len(turns) == 3


def test_rate_limit_not_retried_past_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retries end at max_retries, or at once for a Retry-After over 120 s."""
    sleeps: list[float] = []
    monkeypatch.setattr("pygie.core.time.sleep", sleeps.append)
    session = FakeSession(_limited(), _limited(), _limited("600"))
    gie = _session_client(session, max_retries=1)
    turns = _count_turns(gie, monkeypatch)
    with pytest.raises(RuntimeError, match=r"HTTP 429"):
        gie._request("iip")
    assert sleeps == [60.0]
    with pytest.raises(RuntimeError, match=r"HTTP 429"):
        gie._request("iip")
    assert sleeps == [60.0]
    assert session.responses == []
    assert len(turns) == 3


def test_server_errors_retry_through_the_throttle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 5xx retry waits on the throttle again; a cache hit does not."""
    monkeypatch.setattr("wrapkit.http._jitter", lambda: 1.0)
    session = FakeSession(FakeResponse(503), FakeResponse(200, {"data": []}))
    gie = GIE(
        api_key=_KEY,
        cache_dir=None,
        session=cast("requests.Session", session),
        max_retries=1,
    )
    turns = _count_turns(gie, monkeypatch)
    assert gie._request("agsi") == {"data": []}
    assert len(turns) == 2
    assert len(session.calls) == 2


def test_cache_hits_skip_the_throttle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only network requests wait on the throttle."""
    session = FakeSession(FakeResponse(200, {"data": []}))
    gie = _session_client(session, tmp_path)
    turns = _count_turns(gie, monkeypatch)
    gie._request("agsi")
    gie._request("agsi")
    assert len(turns) == 1


def test_every_page_waits_on_the_throttle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Paging sends one throttled request per page."""
    session = FakeSession(
        FakeResponse(200, {"last_page": 2, "data": [{"a": "1"}]}),
        FakeResponse(200, {"last_page": 2, "data": [{"a": "2"}]}),
    )
    gie = _session_client(session)
    turns = _count_turns(gie, monkeypatch)
    assert gie._pages("agsi", "", []) == [{"a": "1"}, {"a": "2"}]
    assert len(turns) == 2


def test_rate_limit_is_gies_published_limit() -> None:
    """RATE_LIMIT states 60 calls a minute and where GIE says so."""
    assert pygie.RATE_LIMIT.per_minute == 60
    assert pygie.RATE_LIMIT.interval == pytest.approx(1.0)
    assert "GIE_API_documentation" in pygie.RATE_LIMIT.source
    assert "2026-12-05" in pygie.RATE_LIMIT.source


def test_default_throttle_stays_under_sixty_a_minute() -> None:
    """The default rate (0.9 a second) is slower than the limit."""
    gie = GIE(api_key=_KEY, cache_dir=None)
    assert gie._throttle.interval == pytest.approx(1 / 0.9)
    assert gie._throttle.limit is pygie.RATE_LIMIT


@pytest.mark.parametrize("rate", [None, 0])
def test_throttle_cannot_be_turned_off(rate: float | None) -> None:
    """None or 0 means the limit's own rate: one call a second."""
    gie = GIE(api_key=_KEY, cache_dir=None, requests_per_second=rate)
    assert gie._throttle.interval == pytest.approx(1.0)


def test_slower_rate_allowed_faster_rate_rejected() -> None:
    """A slower rate is kept; one above 60 a minute raises RateLimitError."""
    slow = GIE(api_key=_KEY, cache_dir=None, requests_per_second=0.5)
    assert slow._throttle.interval == pytest.approx(2.0)
    with pytest.raises(pygie.RateLimitError, match=r"every 1 s"):
        GIE(api_key=_KEY, cache_dir=None, requests_per_second=2)


def test_platforms_and_clients_share_one_budget() -> None:
    """GIE counts calls per IP, so every client shares one throttle history."""
    one = GIE(api_key=_KEY, cache_dir=None)
    two = GIE(api_key="another-key-123456", cache_dir=None, requests_per_second=0.5)
    assert one._throttle._state is two._throttle._state


# --------------------------------------------------------------------------- #
# Paging
# --------------------------------------------------------------------------- #
def test_pages_follow_last_page(
    client: GIE, fake: FakeGIE, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every page up to last_page is fetched, with size and page set."""
    monkeypatch.setattr(core, "_PAGE_SIZE", 5)
    rows = client._pages("agsi", "", [("country", "ES")])
    assert len(rows) == 12
    assert [q["page"] for _, _, q in fake.calls] == ["1", "2", "3"]
    assert {q["size"] for _, _, q in fake.calls} == {"5"}


def test_pages_reject_bad_envelope_and_cap(
    client: GIE, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A payload without a data list is an error; runaway paging stops."""
    monkeypatch.setattr(
        GIE, "_request", lambda self, *a, **k: ["not", "an", "envelope"]
    )
    with pytest.raises(RuntimeError, match="Unexpected answer from agsi/api/"):
        client._pages("agsi", "", [])
    monkeypatch.setattr(
        GIE, "_request", lambda self, *a, **k: {"last_page": 10**6, "data": [{"x": 1}]}
    )
    monkeypatch.setattr(core, "_MAX_PAGES", 3)
    with caplog.at_level(logging.WARNING, logger="pygie"):
        assert len(client._pages("agsi", "", [])) == 3
    assert "Stopped after 3 pages" in caplog.text


# --------------------------------------------------------------------------- #
# Listings
# --------------------------------------------------------------------------- #
def test_companies(client: GIE, fake: FakeGIE) -> None:
    """Companies are listed per platform, filtered by country, fetched once."""
    table = client.companies()
    assert list(table.columns) == [
        "country",
        "company",
        "name",
        "short_name",
        "type",
        "facilities",
    ]
    assert list(table["country"]) == ["ES", "FR", "PT"]
    assert table.set_index("company").loc[_FR, "facilities"] == 2
    assert list(client.companies("lng", "es")["name"]) == [
        "Enagas Transporte",
        "Reganosa",
    ]
    client.companies("storage", ["PT"])
    assert [p for p, path, _ in fake.calls if path == "about"] == ["agsi", "alsi"]


def test_facilities(client: GIE) -> None:
    """Facilities carry their company, type and operating dates."""
    table = client.facilities("storage")
    assert list(table.columns) == [
        "country",
        "company",
        "company_name",
        "facility",
        "name",
        "type",
        "operational_start_date",
        "operational_end_date",
    ]
    assert list(table["name"]) == [
        "Enagas storage group",
        "Manosque",
        "Sediane B",
        "Carrico",
    ]
    assert table["operational_start_date"].dtype == "datetime64[ns]"
    assert table["operational_end_date"].isna().all()
    lng = client.facilities("lng", "ES", _ES_LNG)
    assert list(lng["facility"]) == [_BCN, _CTG]
    assert set(lng["type"]) == {"LAND"}


# --------------------------------------------------------------------------- #
# Time series
# --------------------------------------------------------------------------- #
def test_storage_country_frame(client: GIE, fake: FakeGIE) -> None:
    """A country series is typed, sorted by day and complete."""
    frame = client.storage("es", start="2024-01-01", end="2024-01-12")
    assert _series(fake) == [
        {
            "country": "ES",
            "from": "2024-01-01",
            "to": "2024-01-12",
            "page": "1",
            "size": "300",
        }
    ]
    assert list(frame.columns[:8]) == [
        "date",
        "region",
        "country",
        "company",
        "facility",
        "name",
        "facility_type",
        "status",
    ]
    assert list(frame.columns[-2:]) == ["info", "updated_at"]
    assert len(frame) == 12
    assert frame["date"].is_monotonic_increasing
    assert frame["date"].dtype == "datetime64[ns]"
    assert frame["updated_at"].iloc[0] == pd.Timestamp("2024-01-02 18:31:04")
    assert frame["gas_in_storage"].iloc[0] == pytest.approx(30.0)
    assert math.isnan(frame["injection"].iloc[0])  # "-" is missing
    assert frame["consumption"].iloc[0] == pytest.approx(330.5)
    assert frame["contracted_capacity"].isna().all()  # facility-only field
    assert frame["info"].iloc[0] == "https://agsi.gie.eu/news/371616"
    assert list(frame["status"].iloc[-2:]) == ["C", "E"]
    assert set(frame["country"]) == {"ES"}
    assert frame["region"].isna().all()
    assert "code" not in frame.columns
    assert "url" not in frame.columns


def test_storage_default_region_and_countries(client: GIE, fake: FakeGIE) -> None:
    """No entity is the EU aggregate; several countries are fetched one by one."""
    eu = client.storage()
    assert set(eu["region"]) == {"eu"}
    assert set(eu["name"]) == {"EU"}
    assert _series(fake)[0] == {"type": "eu", "page": "1", "size": "300"}
    ne = client.storage(region="NE", end="2024-01-03")
    assert len(ne) == 3
    frame = client.storage(["ES", "FR", "PT"], start="2024-01-10")
    assert list(frame.drop_duplicates("country")["country"]) == ["ES", "FR", "PT"]
    assert len(frame) == 9


@pytest.mark.parametrize("country", [[], "", [" ", ""]])
def test_empty_country_filter_is_refused(
    client: GIE, fake: FakeGIE, country: str | list[str]
) -> None:
    """A country filter given but empty raises instead of widening the call."""
    with pytest.raises(ValueError, match="holds no country code"):
        client.storage(country=country, start="2024-01-01")
    with pytest.raises(ValueError, match="holds no country code"):
        client.lng(country=country, level="company")
    with pytest.raises(ValueError, match="holds no country code"):
        client.unavailability("storage", country=country)
    assert fake.calls == []


def test_storage_company_and_facility_lookup(client: GIE, fake: FakeGIE) -> None:
    """A company or facility gets its country (and company) from the listing."""
    company = client.storage(company=_FR, start="2024-01-12")
    assert _series(fake)[-1]["country"] == "FR"
    assert list(company["company"]) == [_FR]
    facility = client.storage(facility=_FR_B, start="2024-01-12")
    assert _series(fake)[-1] == {
        "country": "FR",
        "company": _FR,
        "facility": _FR_B,
        "from": "2024-01-12",
        "page": "1",
        "size": "300",
    }
    assert list(facility["facility_type"]) == ["ASF"]
    assert list(facility["name"]) == ["Manosque"]
    assert facility["contracted_capacity"].iloc[0] == pytest.approx(33.0)
    # With country and company given, no lookup is needed.
    calls = len(fake.calls)
    client.storage("ES", _ES, _ES_GROUP, start="2024-01-12")
    assert len(fake.calls) == calls + 1


def test_storage_levels(client: GIE, fake: FakeGIE) -> None:
    """level= expands to every company, facility or country of the listing."""
    facilities = client.storage("FR", level="facility", start="2024-01-11")
    assert sorted(set(facilities["facility"])) == [_FR_A, _FR_B]
    assert len(facilities) == 4
    companies = client.storage(["ES", "PT"], level="company", end="2024-01-01")
    assert list(companies["company"]) == [_ES, _PT]
    countries = client.storage(level="country", start="2024-01-12")
    assert list(countries["country"]) == ["ES", "FR", "PT"]
    one = client.storage(
        "FR", company=_FR, facility=_FR_A, level="facility", start="2024-01-12"
    )
    assert list(one["facility"]) == [_FR_A]
    same = client.storage(company=_FR, level="company", start="2024-01-12")
    assert list(same["company"]) == [_FR]


def test_storage_argument_errors(client: GIE) -> None:
    """Contradictory or unknown entities fail before fetching data."""
    with pytest.raises(ValueError, match="region selects an aggregate"):
        client.storage("ES", region="eu")
    with pytest.raises(ValueError, match="level must be one of"):
        client.storage("ES", level="terminal")
    with pytest.raises(ValueError, match="single country"):
        client.storage(["ES", "FR"], company=_ES)
    with pytest.raises(
        ValueError, match="No facility 21W-NOPE in the AGSI listing for country FR"
    ):
        client.storage("FR", facility="21W-NOPE")
    with pytest.raises(ValueError, match=r"No company 21X-NOPE in the AGSI listing\.$"):
        client.storage(company="21X-NOPE")
    with pytest.raises(
        ValueError, match="No facility in the ALSI listing for country DE"
    ):
        client.lng("DE", level="facility")
    with pytest.raises(
        ValueError, match="No company in the AGSI listing for country ES, company X"
    ):
        client.storage("ES", company="X", level="company")


def test_dates_are_also_filtered_locally(client: GIE, fake: FakeGIE) -> None:
    """Should the API ignore from/to, the client still keeps only the asked days."""
    fake.ignore_dates = True
    frame = client.storage("ES", start="2024-01-03", end="2024-01-04")
    assert [f"{d:%d}" for d in frame["date"]] == ["03", "04"]


def test_series_skip_records_without_a_day(
    client: GIE, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record without a readable gas day is dropped; an empty answer gives the columns."""
    monkeypatch.setattr(
        GIE,
        "_request",
        lambda self, *a, **k: {
            "last_page": 1,
            "data": [{"gasDayStart": None, "gasInStorage": "1"}],
        },
    )
    frame = client.storage("ES")
    assert frame.empty
    assert "gas_in_storage" in frame.columns
    assert client.storage("ES", tidy=True).empty


def test_lng_frame(client: GIE, fake: FakeGIE) -> None:
    """ALSI arrays become inventory_lng/gwh and dtmi_lng/gwh columns."""
    frame = client.lng("ES", level="facility", start="2024-01-12")
    assert list(frame["name"]) == ["Barcelona", "Cartagena", "Mugardos"]
    assert set(frame["facility_type"]) == {"LAND"}
    assert frame["inventory_lng"].iloc[0] == pytest.approx(361.0)
    assert frame["inventory_gwh"].iloc[0] == pytest.approx(2356.6)
    assert frame["dtmi_gwh"].iloc[0] == pytest.approx(5092.0)
    assert frame["send_out"].iloc[0] == pytest.approx(161.0)
    assert "inventory" not in frame.columns
    tvb = client.lng(region="ai", start="2024-01-12")
    assert list(tvb["region"]) == ["ai"]
    assert math.isnan(tvb["covered_capacity"].iloc[0])


def test_unexpected_fields_are_kept(
    client: GIE, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A field GIE adds later is kept after the known columns."""
    record = {
        "gasDayStart": "2024-01-01",
        "gasInStorage": "1.0",
        "newField": "x",
        "children": [],
    }
    monkeypatch.setattr(
        GIE, "_request", lambda self, *a, **k: {"last_page": 1, "data": [record]}
    )
    frame = client.storage("ES")
    assert frame.columns[-1] == "new_field"
    assert "children" not in frame.columns


def test_tidy_shape(client: GIE) -> None:
    """tidy=True gives the shared long shape with units."""
    tidy = client.storage("ES", end="2024-01-02", tidy=True)
    assert list(tidy.columns) == [
        "date",
        "region",
        "country",
        "company",
        "facility",
        "name",
        "variable",
        "value",
        "unit",
    ]
    # Two days of 12 country measures, less the missing injection on the first day.
    assert len(tidy) == 2 * 12 - 1
    units = dict(zip(tidy["variable"], tidy["unit"], strict=False))
    assert units["gas_in_storage"] == "TWh"
    assert units["withdrawal"] == "GWh/d"
    assert units["full"] == "%"
    assert tidy["value"].dtype == "float64"
    lng = client.lng("ES", _ES_LNG, _BCN, end="2024-01-01", tidy=True)
    assert (
        dict(zip(lng["variable"], lng["unit"], strict=False))["inventory_lng"]
        == "1000 m3 LNG"
    )


def test_polars_output(client: GIE) -> None:
    """as_polars=True returns polars for every fetcher."""
    frame = client.storage("ES", as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.height == 12
    tidy = client.lng("ES", _ES_LNG, _BCN, tidy=True, as_polars=True)
    assert tidy.columns[-3:] == ["variable", "value", "unit"]
    assert isinstance(client.unavailability(as_polars=True), pl.DataFrame)
    assert isinstance(client.umm(as_polars=True), pl.DataFrame)


def test_polars_missing_gives_hint(
    client: GIE, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without polars the error names the extra to install."""
    monkeypatch.setitem(sys.modules, "polars", None)
    with pytest.raises(ImportError, match=r"gie-api\[polars\]"):
        client.storage("ES", as_polars=True)


# --------------------------------------------------------------------------- #
# Unavailability and UMMs
# --------------------------------------------------------------------------- #
def test_storage_unavailability(client: GIE, fake: FakeGIE) -> None:
    """Storage reports are flattened, typed and sorted by start."""
    frame = client.unavailability(
        start="2024-01", end="2024-03", kind="Planned", end_flag="estimate"
    )
    assert fake.calls[-1] == (
        "agsi",
        "unavailability",
        {
            "start": "2024-01-01",
            "end": "2024-03-31",
            "type": "Planned",
            "end_flag": "estimate",
            "page": "1",
            "size": "300",
        },
    )
    assert list(frame.columns[:11]) == [
        "published",
        "country",
        "country_name",
        "company",
        "company_name",
        "facility",
        "facility_name",
        "start",
        "end",
        "type",
        "end_flag",
    ]
    assert list(frame["facility_name"]) == ["Enagas storage group", "Manosque"]
    assert frame["start"].dtype == "datetime64[ns]"
    assert math.isnan(frame["volume"].iloc[0])
    assert frame["withdrawal"].iloc[1] == pytest.approx(25.5)
    assert frame["description"].iloc[1] == "Annual maintenance"


def test_lng_unavailability_by_country(client: GIE, fake: FakeGIE) -> None:
    """LNG reports carry the unavailable send-out capacity."""
    frame = client.unavailability("lng", "ES", _ES_LNG2, _MUG, kind="unplanned")
    assert fake.calls[-1][2] == {
        "country": "ES",
        "company": _ES_LNG2,
        "facility": _MUG,
        "type": "Unplanned",
        "page": "1",
        "size": "300",
    }
    assert frame["capacity"].iloc[0] == pytest.approx(120.0)
    both = client.unavailability("storage", ["ES", "FR"])
    assert sorted(both["country"]) == ["ES", "FR"]
    with pytest.raises(ValueError, match="company needs one country"):
        client.unavailability(company=_FR)
    with pytest.raises(ValueError, match="company needs one country"):
        client.unavailability(country="FR", facility=_FR_B)
    with pytest.raises(ValueError, match="kind must be one of"):
        client.unavailability(kind="maybe")


def test_umm(client: GIE, fake: FakeGIE) -> None:
    """UMMs are flattened, filtered by the documented parameters and sorted."""
    frame = client.umm(
        "2024-01",
        "2024-01",
        reporting_entity="Enagas",
        reporting_entity_type="TSO",
        balancing_zone="PVB",
        direction="exit",
        status="active",
        message="planned",
        report_type="gas",
        published="2024-01",
    )
    assert fake.calls[-1][0] == "iip"
    assert fake.calls[-1][2] == {
        "from": "2024-01-01",
        "to": "2024-01-31",
        "reportingEntity": "Enagas",
        "reportingEntityType": "TSO",
        "balancingZone": "PVB",
        "direction": "exit",
        "status": "active",
        "message": "planned",
        "message_reportType": "gas",
        "published": "2024-01",
        "page": "1",
        "size": "300",
    }
    assert list(frame["asset_name"]) == ["Manosque", "VIP Pirineos"]
    # Offsets are converted to UTC, naive.
    assert frame["start"].iloc[1] == pd.Timestamp("2024-02-01 05:00:00")
    assert frame["unavailable_capacity"].iloc[1] == pytest.approx(45.5)
    assert math.isnan(frame["unavailable_capacity"].iloc[0])
    assert "rss" not in frame.columns
    assert "prev" not in frame.columns
    assert frame.columns[0] == "message_id"
    client.umm(asset="Manosque", market_participant=_FR)
    assert fake.calls[-1][2] == {
        "marketParticipant": _FR,
        "asset": "Manosque",
        "page": "1",
        "size": "300",
    }


# --------------------------------------------------------------------------- #
# Generic access and writers
# --------------------------------------------------------------------------- #
def test_get_data_dispatches(client: GIE) -> None:
    """get_data reaches every dataset by key, always as pandas."""
    assert len(client.get_data("storage", country="ES", as_polars=True)) == 12
    assert (
        len(client.get_data("lng", country="ES", company=_ES_LNG, facility=_BCN)) == 12
    )
    assert len(client.get_data("storage_unavailability")) == 2
    assert len(client.get_data("lng_unavailability")) == 1
    assert len(client.get_data("umm")) == 2
    with pytest.raises(ValueError, match="Unknown dataset"):
        client.get_data("news")


def test_writers(client: GIE, tmp_path: Path) -> None:
    """Every writer fetches and writes one format."""
    csv = client.to_csv(tmp_path / "s.csv", "storage", country="ES")
    assert len(pd.read_csv(csv)) == 12
    xlsx = client.to_excel(tmp_path / "s.xlsx", "storage", country="ES", tidy=True)
    assert len(pd.read_excel(xlsx, sheet_name="data")) == 12 * 12 - 1
    parquet = client.to_parquet(tmp_path / "u.parquet", "storage_unavailability")
    assert len(pd.read_parquet(parquet)) == 2
    out = client.to_json(tmp_path / "l.json", "lng", region="eu")
    assert json.loads(out.read_text("utf-8"))[0]["date"].startswith("2024-01-01")


# --------------------------------------------------------------------------- #
# Incremental updates
# --------------------------------------------------------------------------- #
def test_new_observations(client: GIE, fake: FakeGIE, tmp_path: Path) -> None:
    """Only new and revised rows come back."""
    first = client.storage("ES", end="2024-01-10")
    assert client.new_observations(
        first, "storage", country="ES", end="2024-01-10"
    ).empty
    fake.revised["ES", "2024-01-05"] = "31.9999"
    new = client.new_observations(first, "storage", country="ES")
    assert sorted(f"{d:%d}" for d in new["date"]) == ["05", "11", "12"]
    only_new = client.new_observations(
        first, "storage", country="ES", include_revisions=False
    )
    assert len(only_new) == 2
    path = tmp_path / "t.csv"
    client.lng(region="eu", tidy=True).to_csv(path, index=False)
    assert client.new_observations(path, "lng", region="eu", tidy=True).empty
    assert (
        len(client.new_observations(tmp_path / "missing.csv", "lng", region="eu")) == 12
    )
    with pytest.raises(ValueError, match="not a daily time series"):
        client.new_observations(first, "umm")


def test_update_csv_cycle(client: GIE, fake: FakeGIE, tmp_path: Path) -> None:
    """First run writes, unchanged runs leave the file, later runs upsert."""
    path = tmp_path / "storage.csv"
    created = client.update_csv(path, "storage", country=["ES", "FR"], end="2024-01-10")
    assert len(created) == 20
    before = path.read_text("utf-8")
    # The look-back starts 30 days before the last stored day.
    assert client.update_csv(
        path, "storage", country=["ES", "FR"], end="2024-01-10"
    ).empty
    assert path.read_text("utf-8") == before
    assert _series(fake)[-1]["from"] == "2023-12-11"
    # A revision and two new days are upserted; history is kept.
    fake.revised["FR", "2024-01-09"] = "35.0000"
    changed = client.update_csv(path, "storage", lookback_days=2, country=["ES", "FR"])
    assert _series(fake)[-1]["from"] == "2024-01-08"
    assert len(changed) == 5
    stored = pd.read_csv(path)
    assert len(stored) == 24
    assert list(stored["country"]) == ["ES"] * 12 + ["FR"] * 12
    assert 35.0 in set(stored["gas_in_storage"])


def test_update_csv_status_confirmation(
    client: GIE, fake: FakeGIE, tmp_path: Path
) -> None:
    """An estimate confirmed with unchanged values (E -> C) is a revision."""
    path = tmp_path / "storage.csv"
    client.update_csv(path, "storage", country="ES")
    first = client.storage("ES")
    assert first["status"].iloc[-1] == "E"
    fake.confirmed.add(("ES", "2024-01-12"))
    new = client.new_observations(first, "storage", country="ES")
    assert list(new["status"]) == ["C"]
    changed = client.update_csv(path, "storage", country="ES")
    assert list(changed["date"]) == [pd.Timestamp("2024-01-12")]
    assert list(changed["status"]) == ["C"]
    stored = pd.read_csv(path)
    assert len(stored) == 12
    assert set(stored["status"]) == {"C"}
    assert client.update_csv(path, "storage", country="ES").empty


def test_update_csv_tidy_and_explicit_start(
    client: GIE, fake: FakeGIE, tmp_path: Path
) -> None:
    """Tidy files are upserted per variable; an explicit start wins."""
    path = tmp_path / "lng.csv"
    client.update_csv(
        path,
        "lng",
        country="ES",
        company=_ES_LNG,
        facility=_BCN,
        start="2024-01-11",
        tidy=True,
    )
    assert _series(fake)[-1]["from"] == "2024-01-11"
    changed = client.update_csv(
        path,
        "lng",
        country="ES",
        company=_ES_LNG,
        facility=_BCN,
        start="2024-01-10",
        tidy=True,
    )
    assert set(changed["date"]) == {pd.Timestamp("2024-01-10")}
    stored = pd.read_csv(path)
    assert list(stored.columns) == [
        "date",
        "region",
        "country",
        "company",
        "facility",
        "name",
        "variable",
        "value",
        "unit",
    ]
    assert list(stored["variable"])[:3] == ["available_capacity"] * 3
    with pytest.raises(ValueError, match="not a daily time series"):
        client.update_csv(path, "storage_unavailability")


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(client: GIE, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(core, "GIE", lambda: client)
    return core._Cli


def test_cli_listings(cli: Any, tmp_path: Path) -> None:
    """The listing commands print or write tables."""
    assert "storage_unavailability" in fire.Fire(cli, command=["datasets"])
    assert "Reganosa" in fire.Fire(
        cli, command=["companies", "--dataset", "lng", "--country", "ES"]
    )
    text = fire.Fire(cli, command=["facilities", "--country", "FR;PT"])
    assert "Manosque" in text
    assert "Enagas" not in text
    status = fire.Fire(
        cli,
        command=[
            "facilities",
            "--dataset",
            "lng",
            "--company",
            _ES_LNG,
            "--out",
            "f.csv",
        ],
    )
    assert status == f"Wrote 2 rows -> {Path('outputs') / 'f.csv'}"
    assert (tmp_path / "outputs" / "f.csv").exists()


def test_cli_series(cli: Any, fake: FakeGIE, tmp_path: Path) -> None:
    """Storage and lng take ;-separated countries, EICs as text, and --tidy."""
    text = fire.Fire(
        cli, command=["storage", "--country", "ES;FR", "--start", "2024-01-12"]
    )
    assert "Spain" in text
    assert "France" in text
    status = fire.Fire(
        cli, command=["storage", "--facility", _FR_B, "--tidy", "--out", "s.parquet"]
    )
    assert status.startswith("Wrote 131 rows")
    assert _series(fake)[-1]["facility"] == _FR_B
    fire.Fire(
        cli, command=["lng", "--region", "ai", "--end", "2024", "--out", "tvb.csv"]
    )
    assert _series(fake)[-1] == {
        "type": "ai",
        "to": "2024-12-31",
        "page": "1",
        "size": "300",
    }
    fire.Fire(
        cli,
        command=["lng", "--country", "ES", "--level", "facility", "--out", "es.xlsx"],
    )
    assert (tmp_path / "outputs" / "es.xlsx").exists()


@pytest.mark.parametrize("command", ["storage", "unavailability"])
def test_cli_empty_country_is_refused(cli: Any, fake: FakeGIE, command: str) -> None:
    """``--country ";"`` is an error, not the EU aggregate or every country."""
    with pytest.raises(ValueError, match="holds no country code"):
        fire.Fire(cli, command=[command, "--country", ";"])
    assert fake.calls == []


def test_cli_unavailability_and_umm(cli: Any, fake: FakeGIE) -> None:
    """The report commands pass their filters through."""
    text = fire.Fire(
        cli,
        command=[
            "unavailability",
            "--dataset",
            "lng",
            "--country",
            "ES",
            "--kind",
            "planned",
        ],
    )
    assert "Mugardos" in text
    fire.Fire(
        cli,
        command=[
            "umm",
            "--published",
            "2024",
            "--asset",
            "Manosque",
            "--out",
            "u.json",
        ],
    )
    assert fake.calls[-1][2] == {
        "asset": "Manosque",
        "published": "2024",
        "page": "1",
        "size": "300",
    }


def test_cli_update_csv(cli: Any, fake: FakeGIE) -> None:
    """update-csv creates, then updates from the look-back."""
    status = fire.Fire(
        cli,
        command=[
            "update-csv",
            "es.csv",
            "storage",
            "--country",
            "ES",
            "--start",
            "2024-01-05",
        ],
    )
    assert status == f"Wrote 8 new/revised rows -> {Path('outputs') / 'es.csv'}"
    assert _series(fake)[-1]["from"] == "2024-01-05"
    status = fire.Fire(
        cli,
        command=[
            "update-csv",
            "es.csv",
            "storage",
            "--country",
            "ES",
            "--start",
            "2024-01-05",
            "--lookback-days",
            "3",
        ],
    )
    assert status.startswith("Wrote 0 new/revised rows")
    assert _series(fake)[-1]["from"] == "2024-01-09"


def test_split() -> None:
    """Multi-value CLI arguments split on semicolons."""
    assert core._split(None) is None
    assert core._split("ES; FR;;") == ["ES", "FR"]


def test_main_error_exit_without_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no key the CLI exits 1 with a one-line hint."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["gie-api", "storage", "--country", "ES"])
    with pytest.raises(SystemExit) as excinfo:
        core.main()
    assert excinfo.value.code == 1
    assert "Error: No GIE API key" in capsys.readouterr().err


def test_main_never_prints_the_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A rejected key is reported on stderr and in the log file without the key."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(KEY_ENV, _KEY)
    session = FakeSession(
        FakeResponse(
            200,
            {"error": "access denied", "message": f"Invalid or missing API key {_KEY}"},
        )
    )
    real = core.GIE
    monkeypatch.setattr(
        core,
        "GIE",
        lambda: real(
            cache_dir=None,
            requests_per_second=None,
            session=cast("requests.Session", session),
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gie-api",
            "lng",
            "--country",
            "ES",
            "--log-file",
            "run.log",
            "--log-level",
            "debug",
        ],
    )
    with pytest.raises(SystemExit):
        core.main()
    captured = capsys.readouterr()
    assert "Error: GIE API error for alsi/api: access denied" in captured.err
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert "Traceback" in log
    for text in (captured.out, captured.err, log):
        assert _KEY not in text
    assert session.calls[0]["headers"] == {"x-key": _KEY}


def test_main_runs_and_logs_to_file(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A successful run logs its summary line to the file."""
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gie-api",
            "storage",
            "--country",
            "PT",
            "--log-file",
            "run.log",
            "--log-level",
            "info",
        ],
    )
    core.main()
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert "storage: fetched 12 rows" in log
    assert _KEY not in log


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """The version in pyproject.toml and CITATION.cff agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation


# --------------------------------------------------------------------------- #
# Live smoke test (opt in with -m live; needs a key)
# --------------------------------------------------------------------------- #
@pytest.mark.live
@pytest.mark.skipif(
    not (os.environ.get("GIE_API_KEY") or os.environ.get("GIE_APIKEY")),
    reason="needs GIE_API_KEY",
)
def test_live_spain_storage_and_lng(tmp_path: Path) -> None:
    """Live: Spain's storage and LNG for one month, and the LNG listing."""
    gie = GIE(cache_dir=tmp_path)
    terminals = gie.facilities("lng", "ES")
    assert len(terminals) >= 5
    storage = gie.storage("ES", start="2024-01", end="2024-01")
    assert len(storage) == 31
    assert storage["gas_in_storage"].notna().all()
    lng = gie.lng("ES", start="2024-01", end="2024-01", tidy=True)
    assert set(lng["variable"]) >= {"inventory_lng", "send_out"}
