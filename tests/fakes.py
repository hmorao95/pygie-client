"""
This module provides fakes and hand-made fixtures shared by the tests.

The tests never touch the network. A small in-memory stand-in for the GIE APIs
(:class:`FakeGIE`) answers the client's single HTTP choke point,
:meth:`GIE._request`, or a fake ``requests.Session`` is put underneath it.

Every payload here is HAND-MADE from the response format in GIE's API manual
v013 (March 2025, sections 2.1 to 2.5) and its cURL example: no key was
available when the package was written, so none of it was captured from the
live API. The EIC codes (``21X-ES-FIXTURE-1`` and so on) are made up; names
and magnitudes are only meant to look plausible.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For the canned response bodies
import math  # For the page count
from collections.abc import Callable  # For the hook between two pages
from typing import Any, cast  # For type hints and casts

import pandas as pd  # For the synthetic dates
import pytest  # For the monkeypatch type
import requests  # For the session type in casts and the canned answers
from requests.adapters import BaseAdapter  # For answers below a real session

from pygie import GIE  # For the client the fakes build

# A made-up key, long enough for the redaction filter to register it.
FAKE_KEY = "fixture0key0abcdef0123456789abcd"  # a made-up key

# --------------------------------------------------------------------------- #
# Hand-made fixtures (shapes from the API manual v013, values invented)
# --------------------------------------------------------------------------- #
ES, FR, PT = "21X-ES-FIXTURE-1", "21X-FR-FIXTURE-1", "21X-PT-FIXTURE-1"
ES_GROUP, FR_A, FR_B = "21W-ES-FIXTURE-A", "21W-FR-FIXTURE-A", "21W-FR-FIXTURE-B"
ES_LNG, ES_LNG2 = "21X-ES-FIXTURE-L", "21X-ES-FIXTURE-R"
BCN, CTG, MUG = "21W-ES-FIXTURE-BCN", "21W-ES-FIXTURE-CTG", "21W-ES-FIXTURE-MUG"
FR_LNG, MONTOIR = "21X-FR-FIXTURE-L", "21W-FR-FIXTURE-MON"


def facility(
    name: str,
    eic: str,
    kind: str,
    country: Any,
    company: str,
    start: Any = "2011-01-01",
) -> dict[str, Any]:
    """This function returns one facility of the ``about?show=listing`` answer (manual 2.1.1)."""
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


def listings() -> dict[str, Any]:
    """This function returns the company listings of AGSI+ and ALSI, grouped by operator type."""
    france = {"code": "FR", "name": "France"}  # the listing may nest the country
    return {
        "agsi": {
            "SSO": [
                {
                    "name": "Storengy",
                    "short_name": "Storengy",
                    "type": "SSO",
                    "eic": FR,
                    "country": france,
                    "url": f"FR/{FR}",
                    "facilities": [
                        facility("Sediane B", FR_A, "ASR", france, FR),
                        facility("Manosque", FR_B, "ASF", france, FR),
                    ],
                },
                {
                    "name": "Enagas GTS",
                    "short_name": "Enagas",
                    "type": "SSO",
                    "eic": ES,
                    "country": "ES",
                    "url": f"ES/{ES}",
                    "facilities": [
                        facility("Enagas storage group", ES_GROUP, "GRP", "ES", ES)
                    ],
                },
                {
                    "name": "REN Armazenagem",
                    "short_name": "REN",
                    "type": "SSO",
                    "eic": PT,
                    "country": "PT",
                    "url": f"PT/{PT}",
                    "facilities": [
                        facility("Carrico", "21W-PT-FIXTURE-A", "ASF", "PT", PT, None)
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
                    "eic": ES_LNG,
                    "country": "ES",
                    "facilities": [
                        facility("Barcelona", BCN, "LAND", "ES", ES_LNG),
                        facility("Cartagena", CTG, "LAND", "ES", ES_LNG),
                    ],
                },
                {
                    "name": "Reganosa",
                    "short_name": "Reganosa",
                    "type": "LSO",
                    "eic": ES_LNG2,
                    "country": "ES",
                    "facilities": [facility("Mugardos", MUG, "LAND", "ES", ES_LNG2)],
                },
                {
                    "name": "Elengy",
                    "short_name": "Elengy",
                    "type": "LSO",
                    "eic": FR_LNG,
                    "country": "FR",
                    "facilities": [facility("Montoir", MONTOIR, "LAND", "FR", FR_LNG)],
                },
            ]
        },
    }


# The gas days the fake serves for every entity.
DAYS = pd.date_range("2024-01-01", "2024-01-12", freq="D")

NAMES = {
    "ES": "Spain",
    "FR": "France",
    "PT": "Portugal",
    ES: "Enagas GTS",
    FR: "Storengy",
    ES_GROUP: "Enagas storage group",
    FR_A: "Sediane B",
    FR_B: "Manosque",
    ES_LNG: "Enagas Transporte",
    ES_LNG2: "Reganosa",
    BCN: "Barcelona",
    CTG: "Cartagena",
    MUG: "Mugardos",
}


def storage_record(
    code: str, day: pd.Timestamp, i: int, kind: str | None
) -> dict[str, Any]:
    """This function returns one AGSI+ facility report (manual 2.3.1); numbers arrive as text."""
    record: dict[str, Any] = {
        "name": NAMES.get(code, code.upper()),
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
        "status": "E" if i == len(DAYS) - 1 else "C",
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


def lng_record(
    code: str, day: pd.Timestamp, i: int, kind: str | None
) -> dict[str, Any]:
    """This function returns one ALSI facility report (manual 2.4.1): inventory and DTMI are arrays."""
    record: dict[str, Any] = {
        "name": NAMES.get(code, code.upper()),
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


def without_data(record: dict[str, Any]) -> dict[str, Any]:
    """This function returns a report as GIE gives it for a day without data: status N and "-" for each number."""
    labels = {"name", "code", "url", "updatedAt", "gasDayStart", "type", "info"}
    empty = {
        k: v if k in labels else dict.fromkeys(v, "-") if isinstance(v, dict) else "-"
        for k, v in record.items()
    }
    return empty | {"status": "N"}


def facility_kinds() -> dict[str, str]:
    """This function maps each facility EIC to its type, from the listings."""
    return {
        f["eic"]: f["type"]
        for listing in listings().values()
        for group in listing.values()
        for company in group
        for f in company["facilities"]
    }


def unavailability_records() -> dict[str, list[dict[str, Any]]]:
    """This function returns unavailability reports (manual 2.3.2 and 2.4.2)."""
    return {
        "agsi": [
            {
                "published": "2024-01-03 10:00:00",
                "country": {"name": "France", "code": "FR"},
                "company": {"name": "Storengy", "eic": FR},
                "facility": {"name": "Manosque", "eic": FR_B},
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
                "company": {"name": "Enagas GTS", "eic": ES},
                "facility": {"name": "Enagas storage group", "eic": ES_GROUP},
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
                "company": {"name": "Reganosa", "eic": ES_LNG2},
                "facility": {"name": "Mugardos", "eic": MUG},
                "start": "2024-03-01 06:00:00",
                "end": "2024-03-05 06:00:00",
                "capacity": "120.000",
                "description": "Jetty works",
                "end_flag": "Confirmed",
                "type": "Planned",
            }
        ],
    }


def umm_records() -> list[dict[str, Any]]:
    """This function returns urgent market messages (manual 2.5.1), with offsets on the timestamps."""
    return [
        {
            "submitted": "2024-01-05T09:00:00+01:00",
            "reportingEntity": {"name": "Enagas GTS", "code": ES, "type": "TSO"},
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
            "marketParticipant": {"code": ES, "name": "Enagas GTS"},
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
            "reportingEntity": {"name": "Storengy", "code": FR, "type": "SSO"},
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
            "asset": {"name": "Manosque", "code": FR_B},
            "direction": "Entry",
            "unavailable": {"capacity": "-", "unit": "GWh/d"},
            "unavailabilityReason": "Trip",
            "Published": "2024-01-04T09:00:30+01:00",
        },
    ]


def envelope(
    data: list[dict[str, Any]], params: dict[str, str], dataset: str
) -> dict[str, Any]:
    """This function pages ``data`` the way the API does (``size`` capped at 300)."""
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
    """This class is an in-memory stand-in for the AGSI+, ALSI and IIP APIs."""

    def __init__(self) -> None:
        """This method sets up the fake."""
        self.listings = listings()
        self.unavailability = unavailability_records()
        self.umm = umm_records()
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.ignore_dates = False  # behave as if the API ignored from/to
        self.revised: dict[tuple[str, str], str] = {}  # (code, day) -> gasInStorage
        self.confirmed: set[tuple[str, str]] = set()  # (code, day) now status C
        self.kinds = facility_kinds()
        self.days = DAYS  # the gas days published so far
        self.no_data: dict[str, set[str]] = {}  # code -> days with status N and "-"
        self.left_out: dict[str, set[str]] = {}  # code -> days without a record
        self.added: dict[str, str] = {}  # fields that every record has besides
        # Called with the number of the page before each page of a series.
        self.before_page: Callable[[int], object] = lambda page: None

    def request(self, platform: str, path: str = "", params: Any = ()) -> Any:
        """This method answers one request like the API would."""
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
            return envelope(rows, query, "Unavailability Reports")
        if platform == "iip":
            return envelope(self.umm, query, "UMM")
        self.before_page(int(query.get("page", "1")))
        return envelope(self._series(platform, query), query, "storage")

    def _series(self, platform: str, query: dict[str, str]) -> list[dict[str, Any]]:
        """This method returns the daily records of the entity a query selects, newest first."""
        code = (
            query.get("facility")
            or query.get("company")
            or query.get("country")
            or query["type"]
        )
        kind = self.kinds.get(query["facility"]) if "facility" in query else None
        build = storage_record if platform == "agsi" else lng_record
        rows = []
        for i, day in enumerate(self.days):
            text = f"{day:%Y-%m-%d}"
            if text in self.left_out.get(code, ()):
                continue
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
            if text in self.no_data.get(code, ()):
                row = without_data(row)
            rows.append(row | self.added)
        return rows[::-1]


def series_queries(fake: FakeGIE) -> list[dict[str, str]]:
    """This function returns the parameters of the time-series requests (not the listing)."""
    return [q for platform, path, q in fake.calls if not path and platform != "iip"]


class FakeResponse:
    """This class is a minimal stand-in for :class:`requests.Response`."""

    def __init__(self, status: int, body: Any = None, text: str = "") -> None:
        """This method sets up the fake."""
        self.status_code = status
        self._body = body
        self.text = text if body is None else json.dumps(body)
        self.reason = "Reason"
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        """This method returns the decoded body, or fails like a non-JSON answer."""
        if self._body is None:
            msg = "not JSON"
            raise ValueError(msg)
        return self._body


class FakeSession:
    """This class answers GETs from a queue of responses (or exceptions) and records the calls."""

    def __init__(self, *responses: FakeResponse | Exception) -> None:
        """This method sets up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """This method returns (or raises) the next queued response."""
        self.calls.append({"url": url, **kwargs})
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class CannedAdapter(BaseAdapter):
    """This class answers every request of a real ``requests.Session`` with one JSON body, after a redirect if one is given."""

    def __init__(self, body: Any, moved_to: str | None = None) -> None:
        """This method sets up the fake."""
        super().__init__()
        self.body = body
        self.moved_to = moved_to
        self.sent: list[requests.PreparedRequest] = []

    def send(self, request: requests.PreparedRequest, *_: Any, **__: Any) -> Any:
        """This method returns the answer; nothing is sent."""
        self.sent.append(request.copy())  # as sent: a redirect changes the original
        answer = requests.Response()
        answer.status_code = 200
        if self.moved_to and not str(request.url).startswith(self.moved_to):
            answer.status_code = 302
            answer.headers["Location"] = self.moved_to
        answer.url = str(request.url)
        answer.request = request
        answer.headers["Content-Type"] = "application/json"
        answer._content = json.dumps(self.body).encode()
        return answer

    def close(self) -> None:
        """This method has nothing to close."""


def session_client(
    session: FakeSession,
    api_key: str | None = FAKE_KEY,
    **kwargs: Any,
) -> GIE:
    """This function builds a client on a fake session (the throttle sleeps instantly)."""
    return GIE(
        api_key=api_key,
        requests_per_second=None,
        session=cast("requests.Session", session),
        **kwargs,
    )


def count_turns(gie: GIE, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """This function records each wait on the client's throttle, without sleeping."""
    turns: list[float] = []
    monkeypatch.setattr(gie._throttle, "wait", lambda: turns.append(1.0))
    return turns


def limited(retry_after: str | None = None) -> FakeResponse:
    """This function returns a 429 'too many requests' answer, with a Retry-After if given."""
    resp = FakeResponse(429, {"message": "Too Many Requests"})
    if retry_after is not None:
        resp.headers["Retry-After"] = retry_after
    return resp
