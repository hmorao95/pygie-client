"""This module tests pygie.client; the network is faked throughout."""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For JSON bodies and written records
import logging  # For log levels
import math  # For checking NaN values
import sys  # For hiding polars from the import system
from pathlib import Path  # For the temporary output paths
from typing import cast  # For typed fakes
from urllib.parse import quote  # For the form a key has in a URL

import pandas as pd  # For reading back the written files
import polars as pl  # For the polars frame type
import pytest  # For fixtures, monkeypatching and raises
import requests  # For sessions and transport errors
from wrapkit.incremental import SchemaChangeError  # For the column-change error

import pygie  # For the package-level rate limit
from fakes import (
    BCN,  # For the Barcelona fixture terminal code
    CTG,  # For the Cartagena fixture terminal code
    DAYS,  # For the gas days of the fake
    ES,  # For the Spanish fixture company code
    ES_GROUP,  # For a Spanish fixture facility code
    ES_LNG,  # For the Spanish LNG fixture company code
    ES_LNG2,  # For a second Spanish LNG company code
    FAKE_KEY,  # For the fake key
    FR,  # For the French fixture company code
    FR_A,  # For a French fixture facility code
    FR_B,  # For another French facility code
    MUG,  # For the Mugardos fixture terminal code
    PT,  # For the Portuguese fixture company code
    CannedAdapter,  # For answers below a real session
    FakeGIE,  # For the fake API client
    FakeResponse,  # For canned responses
    FakeSession,  # For the fake session
    count_turns,  # For counting the throttle's turns
    limited,  # For a rate-limited answer
    series_queries,  # For the series requests made
    session_client,  # For a client on a fake session
    storage_record,  # For one day of storage data
)
from pygie import GIE, KEY_ENV  # For the client and the key variable
from pygie import client as client_module  # For the module's private helpers


# --------------------------------------------------------------------------- #
# Key handling and redaction
# --------------------------------------------------------------------------- #
def test_key_from_environment_and_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that GIE_API_KEY wins over GIE_APIKEY; an explicit argument wins over both."""
    monkeypatch.setenv("GIE_APIKEY", "cran-style-key-123456")
    assert GIE()._key() == "cran-style-key-123456"
    monkeypatch.setenv(KEY_ENV, f" {FAKE_KEY} ")
    assert GIE()._key() == FAKE_KEY
    assert GIE(api_key="explicit-key-0000")._key() == "explicit-key-0000"
    # An explicit empty key means "no key", whatever the environment says.
    with pytest.raises(ValueError, match="No GIE API key"):
        GIE(api_key="")._key()


def test_missing_key_fails_before_any_request() -> None:
    """This function checks that without a key no request is sent; the message says how to get one."""
    session = FakeSession()
    gie = session_client(session, api_key=None)
    with pytest.raises(
        ValueError,
        match=r"set the GIE_API_KEY environment variable.*agsi\.gie\.eu/account",
    ):
        gie.storage("ES")
    assert session.calls == []


def test_repr_hides_key() -> None:
    """This function checks that the repr says whether a key is set, never what it is."""
    gie = GIE(api_key=FAKE_KEY)
    assert FAKE_KEY not in repr(gie)
    assert repr(gie) == "GIE(api_key=set, timeout=60.0)"
    assert repr(GIE(api_key="", timeout=5)) == "GIE(api_key=unset, timeout=5)"
    assert "pygie-client/" in gie.user_agent
    assert "https://github.com/hmorao95/pygie-client" in gie.user_agent
    assert isinstance(gie.session, requests.Session)
    # The key is sent per request, never stored on the session.
    assert FAKE_KEY not in json.dumps(dict(gie.session.headers))
    gie.close()


def test_callers_session_keeps_its_user_agent() -> None:
    """This function checks that a caller's session that sets a User-Agent keeps it (force_user_agent off)."""
    assert GIE.force_user_agent is False
    session = FakeSession(FakeResponse(200, {"data": []}))
    session.headers["User-Agent"] = "my-app/1.0"
    with session_client(session) as gie:
        gie._request("agsi")
    assert session.calls[0]["headers"] == {"x-key": FAKE_KEY}
    # The caller's session is left open and in place.
    assert gie.session is cast("requests.Session", session)


def test_request_log_line(caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that each request is logged at DEBUG with its label and query, never the key."""
    session = FakeSession(FakeResponse(200, {"data": []}))
    gie = session_client(session)
    with caplog.at_level(logging.DEBUG, logger="pygie"):
        gie._request("alsi", "about", [("show", "listing")])
    assert "GET alsi/api/about show=listing" in caplog.text
    assert FAKE_KEY not in caplog.text


def test_key_is_redacted_from_logs(caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that a registered key is masked in URLs, headers and messages of every HTTP logger."""
    gie = GIE(api_key=FAKE_KEY)  # registers the key with the filter
    lines = [
        (
            "urllib3.connectionpool",
            '%s://%s:%s "GET %s HTTP/1.1" 200 120',
            ("https", "agsi.gie.eu", 443, f"/api?country=ES&key={FAKE_KEY}"),
        ),
        (
            "urllib3.connectionpool",
            "send: headers %s",
            ({"x-key": FAKE_KEY, "User-Agent": "ua"},),
        ),
        (
            "httpx",
            "HTTP Request: GET %s",
            (f"https://alsi.gie.eu/api?x-key={FAKE_KEY}",),
        ),
        ("pygie", "leak %s", (FAKE_KEY,)),
    ]
    for name, fmt, args in lines:
        with caplog.at_level(logging.DEBUG, logger=name):
            logging.getLogger(name).debug(fmt, *args)
    assert FAKE_KEY not in caplog.text
    assert "key=***" in caplog.text
    assert "'x-key': '***'" in caplog.text
    assert "leak ***" in caplog.text
    # In the client's error messages too, and an unregistered key is still
    # masked after "key=" in a URL.
    assert gie._mask(f"x-key={FAKE_KEY} {FAKE_KEY}") == "x-key=*** ***"
    assert gie._mask("https://agsi.gie.eu/api?key=other123&page=1") == (
        "https://agsi.gie.eu/api?key=***&page=1"
    )


def test_request_sends_key_header_and_always_asks_the_api() -> None:
    """This function checks that the key goes in the x-key header only; a repeat asks the API again."""
    payload = {"last_page": 1, "total": 1, "data": [{"name": "EU"}]}
    session = FakeSession(FakeResponse(200, payload), FakeResponse(200, payload))
    gie = session_client(session)
    params = [("type", "eu"), ("page", "1")]
    assert gie._request("agsi", "", params) == payload
    call = session.calls[0]
    assert call["url"] == "https://agsi.gie.eu/api"
    assert call["params"] == params
    assert call["headers"] == {"x-key": FAKE_KEY, "User-Agent": gie.user_agent}
    assert call["timeout"] == pytest.approx(60.0)
    assert all(FAKE_KEY not in str(v) for k, v in params)
    assert gie._request("agsi", "", params) == payload
    assert len(session.calls) == 2


def test_error_payload_with_status_200() -> None:
    """This function checks that GIE's HTTP 200 'access denied' answer is an error, not data."""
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
    gie = session_client(session)
    with pytest.raises(
        RuntimeError,
        match=r"GIE API error for agsi/api: access denied: Invalid or missing API key \(check GIE_API_KEY",
    ):
        gie._request("agsi", "", [("country", "ES")])
    with pytest.raises(RuntimeError, match="agsi/api/about"):
        gie._request("agsi", "about", [("show", "listing")])


def test_errors_never_quote_the_key() -> None:
    """This function checks that an answer or exception that echoes the key is reported with it masked."""
    refused = FakeResponse(403)
    refused.reason = f"Forbidden for {FAKE_KEY}"
    session = FakeSession(
        FakeResponse(200, {"error": "denied", "message": f"bad key {FAKE_KEY}"}),
        FakeResponse(403, {"message": f"forbidden for {FAKE_KEY}"}),
        FakeResponse(404, None, f"<html>no {FAKE_KEY}</html>"),
        FakeResponse(200, None, f"oops {FAKE_KEY}"),
        requests.ConnectionError(f"refused, headers={{'x-key': '{FAKE_KEY}'}}"),
        refused,
    )
    gie = session_client(session, max_retries=0)
    messages = []
    for _ in range(6):
        with pytest.raises(RuntimeError) as excinfo:
            gie._request("alsi", "", [("country", "ES")])
        messages.append(str(excinfo.value))
        assert excinfo.value.__cause__ is None
        assert excinfo.value.__suppress_context__ or excinfo.value.__context__ is None
    assert all(FAKE_KEY not in m for m in messages)
    assert "HTTP 403" in messages[1]
    assert "HTTP 404" in messages[2]
    assert "other than JSON" in messages[3]
    assert "request to alsi/api failed" in messages[4]
    assert "Forbidden for" in messages[5]


def test_errors_never_quote_part_of_the_key() -> None:
    """This function checks that the key is masked before an answer is cut, in every message that quotes one."""
    text = "x" * 285 + FAKE_KEY
    page = "x" * 190 + FAKE_KEY
    session = FakeSession(
        FakeResponse(200, {"error": text}),
        FakeResponse(403, None, page),
        FakeResponse(403, [page]),
        FakeResponse(200, None, page),
        FakeResponse(200, [page]),
        FakeResponse(200, page),
    )
    gie = session_client(session, max_retries=0)
    for number in range(6):
        with pytest.raises(RuntimeError) as excinfo:
            gie.storage("ES") if number < 5 else gie.companies()
        assert FAKE_KEY[:6] not in str(excinfo.value)
    assert not session.responses


def test_errors_never_quote_the_key_url_encoded() -> None:
    """This function checks that a key with signs is masked in the form it has in a URL too."""
    key = "ab+cd/ef=gh"
    for echoed in (quote(key, safe=""), quote(key, safe="").lower()):
        gie = session_client(
            FakeSession(FakeResponse(200, {"error": f"denied: {echoed}"})), key
        )
        with pytest.raises(RuntimeError, match="denied") as excinfo:
            gie.storage("ES")
        assert echoed not in str(excinfo.value)


def test_the_key_does_not_follow_a_redirect() -> None:
    """This function checks that the key stays with GIE when an answer points to another host."""
    elsewhere = "https://elsewhere.example/api"
    adapter = CannedAdapter({"last_page": 1, "data": []}, moved_to=elsewhere)
    with GIE(FAKE_KEY) as gie:
        gie.session.mount("https://", adapter)
        assert gie.storage("ES").empty
    first, second = adapter.sent
    assert first.headers["x-key"] == FAKE_KEY
    assert str(second.url).startswith(elsewhere)
    assert FAKE_KEY not in str(second.headers)


def test_snapshot_replays_without_a_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a recorded answer can be replayed without a key, which the snapshot does not hold."""
    body = {"last_page": 1, "data": [storage_record("ES", DAYS[0], 0, None)]}
    monkeypatch.setenv("WRAPKIT_SNAPSHOT_DIR", str(tmp_path / "answers"))
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "record")
    with caplog.at_level(logging.DEBUG, logger="pygie"), GIE(FAKE_KEY) as gie:
        gie.session.mount("https://", CannedAdapter(body))
        recorded = gie.storage("ES", start="2024")
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "replay")
    replayed = GIE().storage("ES", start="2024")
    pd.testing.assert_frame_equal(replayed, recorded)
    assert len(replayed) == 1
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files
    assert not [p for p in files if FAKE_KEY.encode() in p.read_bytes()]
    assert FAKE_KEY not in caplog.text
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "record")
    with pytest.raises(ValueError, match="No GIE API key"):
        GIE().storage("ES", start="2024")


def test_http_error_shapes() -> None:
    """This function checks that HTTP errors give a short message whatever the body."""
    session = FakeSession(
        FakeResponse(500, None, ""),
        FakeResponse(400, ["odd"]),
        FakeResponse(400, {"error": "bad request"}),
    )
    gie = session_client(session, max_retries=0)
    with pytest.raises(RuntimeError, match=r"HTTP 500\) for iip/api: Reason"):
        gie._request("iip")
    with pytest.raises(RuntimeError, match=r"\['odd'\]"):
        gie._request("iip")
    with pytest.raises(RuntimeError, match=r"bad request$"):
        gie._request("iip")


def test_retries_on_rate_limit(
    monkeypatch: pytest.MonkeyPatch, wrapkit_sleeps: list[float]
) -> None:
    """This function checks that a 429 with Retry-After is waited out in full and retried through the throttle."""
    sleeps = wrapkit_sleeps
    session = FakeSession(limited("90"), FakeResponse(200, {"data": []}))
    gie = session_client(session, max_retries=2)
    turns = count_turns(gie, monkeypatch)
    assert gie._request("agsi") == {"data": []}
    assert sleeps == [90.0]
    assert len(turns) == 2


def test_rate_limit_without_retry_after_waits_out_the_block(
    monkeypatch: pytest.MonkeyPatch, wrapkit_sleeps: list[float]
) -> None:
    """This function checks that a bare 429 waits GIE's 60-second block, not a short back-off."""
    sleeps = wrapkit_sleeps
    session = FakeSession(limited(), limited(), FakeResponse(200, {"data": []}))
    gie = session_client(session, max_retries=2)
    turns = count_turns(gie, monkeypatch)
    assert gie._request("alsi") == {"data": []}
    assert sleeps == [60.0, 60.0]
    assert len(turns) == 3


def test_rate_limit_not_retried_past_the_budget(
    monkeypatch: pytest.MonkeyPatch, wrapkit_sleeps: list[float]
) -> None:
    """This function checks that retries end at max_retries, or at once for a Retry-After over 120 s."""
    sleeps = wrapkit_sleeps
    session = FakeSession(limited(), limited(), limited("600"))
    gie = session_client(session, max_retries=1)
    turns = count_turns(gie, monkeypatch)
    with pytest.raises(RuntimeError, match=r"HTTP 429"):
        gie._request("iip")
    assert sleeps == [60.0]
    with pytest.raises(RuntimeError, match=r"HTTP 429"):
        gie._request("iip")
    assert sleeps == [60.0]
    assert session.responses == []
    assert len(turns) == 3


def test_rate_limit_retry_starts_the_request_afresh(
    monkeypatch: pytest.MonkeyPatch,
    wrapkit_sleeps: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """This function checks that after a 429 the 5xx retries, their back-off and the numbering start over."""
    session = FakeSession(
        FakeResponse(503),
        FakeResponse(503),
        limited(),
        FakeResponse(503),
        FakeResponse(503),
        FakeResponse(200, {"data": []}),
    )
    gie = session_client(session, max_retries=2)
    turns = count_turns(gie, monkeypatch)
    with caplog.at_level(logging.DEBUG, logger="pygie"):
        assert gie._request("iip") == {"data": []}
    assert wrapkit_sleeps == [1.0, 2.0, 60.0, 1.0, 2.0]
    assert len(turns) == len(session.calls) == 6
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert warnings == [
        "Retrying GET iip/api in 1.0s (attempt 2/3): HTTP 503",
        "Retrying GET iip/api in 2.0s (attempt 3/3): HTTP 503",
        "GIE answered iip/api with 429 (rate limit); retrying in 60s (attempt 2/3)",
        "Retrying GET iip/api in 1.0s (attempt 2/3): HTTP 503",
        "Retrying GET iip/api in 2.0s (attempt 3/3): HTTP 503",
    ]
    # The request line is logged again after the 429 only.
    lines = [r.getMessage() for r in caplog.records if r.levelname == "DEBUG"]
    assert [line for line in lines if line.startswith("GET ")] == [
        "GET iip/api ",
        "GET iip/api ",
    ]


def test_rate_limit_retries_have_their_own_budget(
    monkeypatch: pytest.MonkeyPatch, wrapkit_sleeps: list[float]
) -> None:
    """This function checks that dropped connections around a 429 each get the whole budget; 429s their own."""
    session = FakeSession(
        requests.ConnectionError("down"),
        limited("5"),
        requests.ConnectionError("down"),
        limited("5"),
        FakeResponse(200, {"data": []}),
    )
    gie = session_client(session, max_retries=2)
    assert gie._request("agsi") == {"data": []}
    assert wrapkit_sleeps == [1.0, 5.0, 1.0, 5.0]
    # A third 429 is one too many for max_retries=2.
    session = FakeSession(limited("5"), limited("5"), limited("5"), limited("5"))
    gie = session_client(session, max_retries=2)
    with pytest.raises(RuntimeError, match=r"GIE API error \(HTTP 429\) for agsi/api"):
        gie._request("agsi")
    assert len(session.calls) == 3


def test_failed_request_is_a_runtime_error_without_its_cause(
    wrapkit_sleeps: list[float],
) -> None:
    """This function checks that a dropped connection, once retried, is a key-free RuntimeError with no cause."""
    session = FakeSession(
        *[requests.ConnectionError(f"refused for key={FAKE_KEY}")] * 2
    )
    gie = session_client(session, max_retries=1)
    with pytest.raises(RuntimeError) as excinfo:
        gie._request("alsi", "about")
    assert str(excinfo.value) == (
        "GIE request to alsi/api/about failed: refused for key=***"
    )
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__context__ is None
    assert wrapkit_sleeps == [1.0]


def test_server_errors_retry_through_the_throttle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that a 5xx retry waits on the throttle again."""
    session = FakeSession(FakeResponse(503), FakeResponse(200, {"data": []}))
    gie = GIE(
        api_key=FAKE_KEY,
        session=cast("requests.Session", session),
        max_retries=1,
    )
    turns = count_turns(gie, monkeypatch)
    assert gie._request("agsi") == {"data": []}
    assert len(turns) == 2
    assert len(session.calls) == 2


def test_repeated_requests_each_wait_on_the_throttle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that a repeated request goes to the API again and waits its turn."""
    session = FakeSession(
        FakeResponse(200, {"data": []}), FakeResponse(200, {"data": []})
    )
    gie = session_client(session)
    turns = count_turns(gie, monkeypatch)
    gie._request("agsi")
    gie._request("agsi")
    assert len(turns) == len(session.calls) == 2


def test_every_page_waits_on_the_throttle(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that paging sends one throttled request per page."""
    session = FakeSession(
        FakeResponse(200, {"last_page": 2, "data": [{"a": "1"}]}),
        FakeResponse(200, {"last_page": 2, "data": [{"a": "2"}]}),
    )
    gie = session_client(session)
    turns = count_turns(gie, monkeypatch)
    assert gie._pages("agsi", "", []) == [{"a": "1"}, {"a": "2"}]
    assert len(turns) == 2


def test_rate_limit_is_gies_published_limit() -> None:
    """This function checks that RATE_LIMIT states 60 calls a minute and where GIE says so."""
    assert pygie.RATE_LIMIT.per_minute == 60
    assert pygie.RATE_LIMIT.interval == pytest.approx(1.0)
    assert "GIE_API_documentation" in pygie.RATE_LIMIT.source
    assert "2026-12-05" in pygie.RATE_LIMIT.source


def test_default_throttle_stays_under_sixty_a_minute() -> None:
    """This function checks that the default rate (0.9 a second) is slower than the limit."""
    gie = GIE(api_key=FAKE_KEY)
    assert gie._throttle.interval == pytest.approx(1 / 0.9)
    assert gie._throttle.limit is pygie.RATE_LIMIT


@pytest.mark.parametrize("rate", [None, 0])
def test_throttle_cannot_be_turned_off(rate: float | None) -> None:
    """This function checks that None or 0 means the limit's own rate: one call a second."""
    gie = GIE(api_key=FAKE_KEY, requests_per_second=rate)
    assert gie._throttle.interval == pytest.approx(1.0)


def test_slower_rate_allowed_faster_rate_rejected() -> None:
    """This function checks that a slower rate is kept; one above 60 a minute raises RateLimitError."""
    slow = GIE(api_key=FAKE_KEY, requests_per_second=0.5)
    assert slow._throttle.interval == pytest.approx(2.0)
    with pytest.raises(pygie.RateLimitError, match=r"every 1 s"):
        GIE(api_key=FAKE_KEY, requests_per_second=2)


def test_platforms_and_clients_share_one_budget() -> None:
    """This function checks that GIE counts calls per IP, so every client shares one throttle history."""
    one = GIE(api_key=FAKE_KEY)
    two = GIE(api_key="another-key-123456", requests_per_second=0.5)
    assert one._throttle._state is two._throttle._state


# --------------------------------------------------------------------------- #
# Paging
# --------------------------------------------------------------------------- #
def test_pages_follow_last_page(
    client: GIE, fake: FakeGIE, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that every page up to last_page is fetched, with size and page set."""
    monkeypatch.setattr(client_module, "_PAGE_SIZE", 5)
    rows = client._pages("agsi", "", [("country", "ES")])
    assert len(rows) == 12
    assert [q["page"] for _, _, q in fake.calls] == ["1", "2", "3"]
    assert {q["size"] for _, _, q in fake.calls} == {"5"}


def test_pages_reject_bad_envelope_and_cap(
    client: GIE, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a payload without a data list is an error; runaway paging stops."""
    monkeypatch.setattr(
        GIE, "_request", lambda self, *a, **k: ["not", "an", "envelope"]
    )
    with pytest.raises(RuntimeError, match="Unexpected answer from agsi/api/"):
        client._pages("agsi", "", [])
    monkeypatch.setattr(
        GIE, "_request", lambda self, *a, **k: {"last_page": 10**6, "data": [{"x": 1}]}
    )
    monkeypatch.setattr(client_module, "_MAX_PAGES", 3)
    with caplog.at_level(logging.WARNING, logger="pygie"):
        assert len(client._pages("agsi", "", [])) == 3
    assert "Stopped after 3 pages" in caplog.text


def test_a_day_published_while_paging_comes_once(
    client: GIE, fake: FakeGIE, tmp_path: Path
) -> None:
    """This function checks that a new gas day, which moves every row down a page, repeats no day and loses none."""
    days = pd.date_range("2022-01-01", periods=901)

    def publish(page: int) -> None:
        fake.days = days[:-1] if page == 1 else days

    fake.before_page = publish
    path = client.to_csv(tmp_path / "es.csv", "storage", country="ES")
    # All days but the new one, which was not there when its page was read.
    assert list(pd.read_csv(path)["date"]) == [f"{d:%Y-%m-%d}" for d in days[:-1]]
    tidy = client.lng("ES", tidy=True)
    assert list(tidy.loc[tidy["variable"] == "send_out", "date"]) == list(days[:-1])
    assert [q["page"] for q in series_queries(fake)] == ["1", "2", "3", "4"] * 2


@pytest.mark.parametrize(
    ("length", "page", "asked"),
    [(901, 2, "1213"), (901, 4, "12343"), (900, 3, "1232")],
)
def test_a_day_taken_out_while_paging_loses_no_other(
    client: GIE, fake: FakeGIE, length: int, page: int, asked: str
) -> None:
    """This function checks that a day that moves up to a page already read is fetched from there."""
    days = pd.date_range("2022-01-01", periods=length)
    fake.days = days

    def take_out(number: int) -> None:
        if number == page:
            fake.left_out["ES"] = {f"{days[-1]:%Y-%m-%d}"}

    fake.before_page = take_out
    assert list(client.storage("ES")["date"]) == list(days)
    # The page before the one that begins too late is read again.
    assert "".join(q["page"] for q in series_queries(fake)) == asked


def test_missing_days_inside_a_page_cost_no_request(client: GIE, fake: FakeGIE) -> None:
    """This function checks that days GIE does not have are no reason to read a page again."""
    fake.days = pd.date_range("2022-01-01", periods=900)
    fake.left_out["ES"] = {"2022-03-01", "2022-03-02", "2023-11-05"}
    assert len(client.storage("ES")) == 897
    assert len(fake.calls) == 3


# --------------------------------------------------------------------------- #
# Listings
# --------------------------------------------------------------------------- #
def test_companies(client: GIE, fake: FakeGIE) -> None:
    """This function checks that companies are listed per platform, filtered by country, fetched once."""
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
    assert table.set_index("company").loc[FR, "facilities"] == 2
    assert list(client.companies("lng", "es")["name"]) == [
        "Enagas Transporte",
        "Reganosa",
    ]
    client.companies("storage", ["PT"])
    assert [p for p, path, _ in fake.calls if path == "about"] == ["agsi", "alsi"]


def test_facilities(client: GIE) -> None:
    """This function checks that facilities carry their company, type and operating dates."""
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
    lng = client.facilities("lng", "ES", ES_LNG)
    assert list(lng["facility"]) == [BCN, CTG]
    assert set(lng["type"]) == {"LAND"}


# --------------------------------------------------------------------------- #
# Time series
# --------------------------------------------------------------------------- #
def test_storage_country_frame(client: GIE, fake: FakeGIE) -> None:
    """This function checks that a country series is typed, sorted by day and complete."""
    frame = client.storage("es", start="2024-01-01", end="2024-01-12")
    assert series_queries(fake) == [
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
    """This function checks that no entity is the EU aggregate; several countries are fetched one by one."""
    eu = client.storage()
    assert set(eu["region"]) == {"eu"}
    assert set(eu["name"]) == {"EU"}
    assert series_queries(fake)[0] == {"type": "eu", "page": "1", "size": "300"}
    ne = client.storage(region="NE", end="2024-01-03")
    assert len(ne) == 3
    frame = client.storage(["ES", "FR", "PT"], start="2024-01-10")
    assert list(frame.drop_duplicates("country")["country"]) == ["ES", "FR", "PT"]
    assert len(frame) == 9


@pytest.mark.parametrize("country", [[], "", [" ", ""]])
def test_empty_country_filter_is_refused(
    client: GIE, fake: FakeGIE, country: str | list[str]
) -> None:
    """This function checks that a country filter given but empty raises instead of widening the call."""
    with pytest.raises(ValueError, match="holds no country code"):
        client.storage(country=country, start="2024-01-01")
    with pytest.raises(ValueError, match="holds no country code"):
        client.lng(country=country, level="company")
    with pytest.raises(ValueError, match="holds no country code"):
        client.unavailability("storage", country=country)
    assert fake.calls == []


def test_storage_company_and_facility_lookup(client: GIE, fake: FakeGIE) -> None:
    """This function checks that a company or facility gets its country (and company) from the listing."""
    company = client.storage(company=FR, start="2024-01-12")
    assert series_queries(fake)[-1]["country"] == "FR"
    assert list(company["company"]) == [FR]
    facility = client.storage(facility=FR_B, start="2024-01-12")
    assert series_queries(fake)[-1] == {
        "country": "FR",
        "company": FR,
        "facility": FR_B,
        "from": "2024-01-12",
        "page": "1",
        "size": "300",
    }
    assert list(facility["facility_type"]) == ["ASF"]
    assert list(facility["name"]) == ["Manosque"]
    assert facility["contracted_capacity"].iloc[0] == pytest.approx(33.0)
    # With country and company given, no lookup is needed.
    calls = len(fake.calls)
    client.storage("ES", ES, ES_GROUP, start="2024-01-12")
    assert len(fake.calls) == calls + 1


def test_storage_levels(client: GIE, fake: FakeGIE) -> None:
    """This function checks that level= expands to every company, facility or country of the listing."""
    facilities = client.storage("FR", level="facility", start="2024-01-11")
    assert sorted(set(facilities["facility"])) == [FR_A, FR_B]
    assert len(facilities) == 4
    companies = client.storage(["ES", "PT"], level="company", end="2024-01-01")
    assert list(companies["company"]) == [ES, PT]
    countries = client.storage(level="country", start="2024-01-12")
    assert list(countries["country"]) == ["ES", "FR", "PT"]
    one = client.storage(
        "FR", company=FR, facility=FR_A, level="facility", start="2024-01-12"
    )
    assert list(one["facility"]) == [FR_A]
    same = client.storage(company=FR, level="company", start="2024-01-12")
    assert list(same["company"]) == [FR]


def test_storage_argument_errors(client: GIE) -> None:
    """This function checks that contradictory or unknown entities fail before fetching data."""
    with pytest.raises(ValueError, match="region selects an aggregate"):
        client.storage("ES", region="eu")
    with pytest.raises(ValueError, match="level must be one of"):
        client.storage("ES", level="terminal")
    with pytest.raises(ValueError, match="single country"):
        client.storage(["ES", "FR"], company=ES)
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


@pytest.mark.parametrize("level", ["company", "country"])
def test_facility_with_a_coarser_level_is_refused(
    client: GIE, fake: FakeGIE, level: str
) -> None:
    """This function checks that facility= is not dropped with level= company or country, which gave every one of them."""
    with pytest.raises(ValueError, match=f"level='{level}' .* leave level out"):
        client.storage(facility=FR_B, level=level)
    with pytest.raises(ValueError, match="facility selects one facility"):
        client.lng("ES", ES_LNG, BCN, level=level)
    assert fake.calls == []
    # The two ways out that the message names.
    assert set(client.storage(facility=FR_B)["facility"]) == {FR_B}
    assert set(client.storage("FR", FR)["company"]) == {FR}


def test_dates_are_also_filtered_locally(client: GIE, fake: FakeGIE) -> None:
    """This function checks that the client keeps only the asked days even if the API ignores from/to."""
    fake.ignore_dates = True
    frame = client.storage("ES", start="2024-01-03", end="2024-01-04")
    assert [f"{d:%d}" for d in frame["date"]] == ["03", "04"]


def test_series_skip_records_without_a_day(
    client: GIE, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that a record without a readable gas day is dropped; an empty answer gives the columns."""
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
    """This function checks that ALSI arrays become inventory_lng/gwh and dtmi_lng/gwh columns."""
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
    """This function checks that a field GIE adds later is kept after the known columns."""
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
    """This function checks that tidy=True gives the shared long shape with units."""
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
    lng = client.lng("ES", ES_LNG, BCN, end="2024-01-01", tidy=True)
    assert (
        dict(zip(lng["variable"], lng["unit"], strict=False))["inventory_lng"]
        == "1000 m3 LNG"
    )


def test_polars_output(client: GIE) -> None:
    """This function checks that as_polars=True returns polars for every fetcher."""
    frame = client.storage("ES", as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.height == 12
    tidy = client.lng("ES", ES_LNG, BCN, tidy=True, as_polars=True)
    assert tidy.columns[-3:] == ["variable", "value", "unit"]
    assert isinstance(client.unavailability(as_polars=True), pl.DataFrame)
    assert isinstance(client.umm(as_polars=True), pl.DataFrame)


def test_polars_missing_gives_hint(
    client: GIE, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that without polars the error names the extra to install."""
    monkeypatch.setitem(sys.modules, "polars", None)
    with pytest.raises(ImportError, match=r"pygie-client\[polars\]"):
        client.storage("ES", as_polars=True)


# --------------------------------------------------------------------------- #
# Unavailability and UMMs
# --------------------------------------------------------------------------- #
def test_storage_unavailability(client: GIE, fake: FakeGIE) -> None:
    """This function checks that storage reports are flattened, typed and sorted by start."""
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
    """This function checks that LNG reports carry the unavailable send-out capacity."""
    frame = client.unavailability("lng", "ES", ES_LNG2, MUG, kind="unplanned")
    assert fake.calls[-1][2] == {
        "country": "ES",
        "company": ES_LNG2,
        "facility": MUG,
        "type": "Unplanned",
        "page": "1",
        "size": "300",
    }
    assert frame["capacity"].iloc[0] == pytest.approx(120.0)
    both = client.unavailability("storage", ["ES", "FR"])
    assert sorted(both["country"]) == ["ES", "FR"]
    with pytest.raises(ValueError, match="company needs one country"):
        client.unavailability(company=FR)
    with pytest.raises(ValueError, match="company needs one country"):
        client.unavailability(country="FR", facility=FR_B)
    with pytest.raises(ValueError, match="kind must be one of"):
        client.unavailability(kind="maybe")


def test_umm(client: GIE, fake: FakeGIE) -> None:
    """This function checks that UMMs are flattened, filtered by the documented parameters and sorted."""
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
    client.umm(asset="Manosque", market_participant=FR)
    assert fake.calls[-1][2] == {
        "marketParticipant": FR,
        "asset": "Manosque",
        "page": "1",
        "size": "300",
    }


# --------------------------------------------------------------------------- #
# Generic access and writers
# --------------------------------------------------------------------------- #
def test_get_data_dispatches(client: GIE) -> None:
    """This function checks that get_data reaches every dataset by key, always as pandas."""
    assert len(client.get_data("storage", country="ES", as_polars=True)) == 12
    assert len(client.get_data("lng", country="ES", company=ES_LNG, facility=BCN)) == 12
    assert len(client.get_data("storage_unavailability")) == 2
    assert len(client.get_data("lng_unavailability")) == 1
    assert len(client.get_data("umm")) == 2
    with pytest.raises(ValueError, match="Unknown dataset"):
        client.get_data("news")


def test_writers(client: GIE, tmp_path: Path) -> None:
    """This function checks that every writer fetches and writes one format."""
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
    """This function checks that only new and revised rows come back."""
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
    """This function checks that first run writes, unchanged runs leave the file, later runs upsert."""
    path = tmp_path / "storage.csv"
    created = client.update_csv(path, "storage", country=["ES", "FR"], end="2024-01-10")
    assert len(created) == 20
    before = path.read_text("utf-8")
    # The look-back of 30 days stops at the file's first day.
    assert client.update_csv(
        path, "storage", country=["ES", "FR"], end="2024-01-10"
    ).empty
    assert path.read_text("utf-8") == before
    assert series_queries(fake)[-1]["from"] == "2024-01-01"
    # A revision and two new days are upserted; history is kept.
    fake.revised["FR", "2024-01-09"] = "35.0000"
    changed = client.update_csv(path, "storage", lookback_days=2, country=["ES", "FR"])
    assert series_queries(fake)[-1]["from"] == "2024-01-08"
    assert len(changed) == 5
    stored = pd.read_csv(path)
    assert len(stored) == 24
    assert list(stored["country"]) == ["ES"] * 12 + ["FR"] * 12
    assert 35.0 in set(stored["gas_in_storage"])


def test_update_csv_status_confirmation(
    client: GIE, fake: FakeGIE, tmp_path: Path
) -> None:
    """This function checks that an estimate confirmed with unchanged values (E -> C) is a revision."""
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
    """This function checks that tidy files are upserted per variable; an explicit start wins."""
    path = tmp_path / "lng.csv"
    client.update_csv(
        path,
        "lng",
        country="ES",
        company=ES_LNG,
        facility=BCN,
        start="2024-01-11",
        tidy=True,
    )
    assert series_queries(fake)[-1]["from"] == "2024-01-11"
    changed = client.update_csv(
        path,
        "lng",
        country="ES",
        company=ES_LNG,
        facility=BCN,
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


def test_update_csv_refuses_another_shape(client: GIE, tmp_path: Path) -> None:
    """This function checks that a tidy run on a wide extract raises instead of mixing rows."""
    path = tmp_path / "storage.csv"
    client.update_csv(path, "storage", country="ES")
    written = path.read_bytes()
    with pytest.raises(SchemaChangeError):
        client.update_csv(path, "storage", country="ES", tidy=True)
    assert path.read_bytes() == written
