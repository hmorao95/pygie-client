"""
This module provides the client and helpers for GIE's transparency platforms: AGSI+, ALSI and IIP.

Gas Infrastructure Europe (GIE) runs three REST APIs that share one design
(API manual v013, March 2025):

* **AGSI+** (``https://agsi.gie.eu/api``): daily gas storage inventories, the
  gas in storage, injection, withdrawal, working gas volume and capacities, by
  EU/non-EU aggregate, country, storage operator (SSO) and facility, from 2011;
* **ALSI** (``https://alsi.gie.eu/api``): daily LNG terminal inventories,
  send-out and capacities, by aggregate, country, LNG operator (LSO) and
  terminal, from 2012;
* the planned and unplanned **unavailability** reports of both
  (``/api/unavailability``), and
* **IIP** (``https://iip.gie.eu/api``): the urgent market messages (UMMs) that
  infrastructure operators publish on GIE's Inside Information Platform.

Every call needs a free personal API key, sent in the ``x-key`` header.
Answers are JSON envelopes ``{"last_page", "total", "data": [...]}`` paged at
most 300 rows at a time; every number arrives as text and ``"-"`` marks a
missing value. An invalid or missing key gets HTTP 200 with
``{"error": "access denied", "message": "Invalid or missing API key"}``.

This module hides that behind a small, typed client. :class:`GIE`:

  * reads the key from ``GIE_API_KEY`` (or ``GIE_APIKEY``, the CRAN ``gie``
    package's name), sends it only in the header and masks it in every log
    line and error message,
  * lists the companies and facilities of AGSI+ and ALSI
    (:meth:`~GIE.companies`, :meth:`~GIE.facilities`, from
    ``/api/about?show=listing``),
  * fetches storage (:meth:`~GIE.storage`) and LNG (:meth:`~GIE.lng`) time
    series for one or several countries, companies or facilities, or for every
    company or facility of a country (``level=``), paging and date filtering
    for you,
  * fetches unavailability reports (:meth:`~GIE.unavailability`) and UMMs
    (:meth:`~GIE.umm`),
  * reshapes the time series to the tidy long shape shared with the other
    wrappers (``tidy=True``) and converts to polars (``as_polars=True``),
  * writes CSV/Excel/Parquet/JSON and keeps a long CSV current with
    incremental upserts (:meth:`~GIE.update_csv`),
  * enforces GIE's limit of 60 calls a minute (:data:`RATE_LIMIT`), shared by the three platforms.

The session, the User-Agent, the timeout, the throttle, the retries of
failed calls and the key header come from :class:`wrapkit.client.BaseClient`.

Data source (credit GIE AGSI+ / ALSI / IIP when you use the data):
    https://www.gie.eu/transparency-platform/

Example:
    >>> from pygie import GIE
    >>> gie = GIE()  # reads GIE_API_KEY
    >>> gie.storage(["ES", "FR", "PT"], start="2022")
    >>> gie.lng("ES", level="facility", start="2024-01", tidy=True)
    >>> gie.update_csv("storage_es.csv", "storage", country="ES", level="facility")
"""

from __future__ import annotations  # For postponed evaluation of annotations

import dataclasses  # For giving the 429 retries their own budget
from pathlib import Path  # For the output file paths
from typing import (
    TYPE_CHECKING,  # For imports needed only by the type checker
    Any,  # For options and decoded answers
    Literal,  # For the overloads by output type
    cast,  # For the frame type of an update
    overload,  # For the overloads by output type
    override,  # For marking wrapkit's hooks
)

import pandas as pd  # For the DataFrames the client returns

# Shared plumbing of the wrappers (the client base, logging, frames, CLI).
from wrapkit.client import BaseClient  # For the shared client base
from wrapkit.frames import as_polars as _to_polars  # For the polars conversion
from wrapkit.http import AnswerRetry, RateLimit, RetryPolicy  # For limit and retries
from wrapkit.incremental import (
    read_existing,  # For reading a stored extract
    select_new,  # For picking new and revised rows
    update_frame,  # For updating a stored CSV extract
)
from wrapkit.io import write_frame  # For the CSV/Excel/Parquet/JSON writers
from wrapkit.log import package_logger  # For the package logger

from pygie.datasets import (
    _DATASET_LIST,  # For the dataset listing
    BASE_URLS,  # For the API base URLs
    DATASETS,  # For the dataset specs
    _known,  # For checking a dataset name
    _platform,  # For checking a platform name
    _series_spec,  # For the series spec of a dataset
)
from pygie.frames import (
    _ENTITY,  # For the entity column
    _code,  # For normalising codes
    _datetimes,  # For parsing datetime columns
    _listing_companies,  # For the companies of a listing
    _report_records,  # For the records of a report
    _series_frame,  # For the default series frame
    _strings,  # For text columns
    _to_tidy,  # For the tidy shape
    _umm_frame,  # For the UMM frame
    _unavailability_frame,  # For the unavailability frame
)
from pygie.incremental import (
    _changed_fields,  # For fields added or dropped since a file was written
    _check_shape,  # For refusing a file of another shape
    _held,  # For what a stored file holds
)
from pygie.queries import (
    _choice,  # For checking a choice
    _countries,  # For the country codes
    _country_filter,  # For the country filter
    _date_params,  # For the date parameters
    _day_bounds,  # For the day bounds
    _Target,  # For the query targets
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt  # For date types
    from collections.abc import (
        Callable,  # For the masking argument
        Iterable,  # For the filter values
        Mapping,  # For decoded answers
        Sequence,  # For the query parameters
    )

    import polars as pl  # For the polars return type
    import requests  # For the response type
    from wrapkit.http import RetryEvent  # For the retry event type
    from wrapkit.io import FrameFormat  # For the output format type

    from pygie.datasets import (
        Dataset,  # For the dataset spec type
    )
    from pygie.incremental import _Held  # For what a stored file holds

# Package name.
_PACKAGE = "pygie"

# Distribution name, for the polars install hint.
_DIST = "pygie-client"

#: Environment variable holding the GIE API key.
KEY_ENV = "GIE_API_KEY"

# Read in this order when no key is passed; GIE_APIKEY is the CRAN gie name.
_KEY_ENVS = (KEY_ENV, "GIE_APIKEY")

# The HTTP header that carries the key (API manual v013, section 6.4).
_KEY_HEADER = "x-key"

# Where a key is obtained (registration is free).
_REGISTER_URL = "https://agsi.gie.eu/account"

# Rows per page; the documented maximum of ``size``.
_PAGE_SIZE = 300

# Safety cap on pages per query (300 rows each: far more than any series).
_MAX_PAGES = 500

#: GIE's request limit: 60 calls a minute, counted per IP address across
#: AGSI+, ALSI and IIP. A breach answers 429 for 60 s each time, and repeated
#: breaches can get the account blacklisted.
RATE_LIMIT = RateLimit(
    per_minute=60,
    source=(
        "https://www.gie.eu/transparency-platform/GIE_API_documentation_v010.pdf, "
        "section 7.3 (read 2026-12-05)"
    ),
)

# One throttle key for the three platforms: GIE counts calls per IP address.
_THROTTLE_KEY = "gie.eu"

# Default rate: just below the limit's one call a second.
_REQUESTS_PER_SECOND = 0.9

# How long GIE refuses an IP address after a breach (API manual, section 7.3).
_BLOCK_SECONDS = 60.0

# The aggregates of the ``type`` parameter: Europe, non-EU and (ALSI only)
# "Additional Information", such as Spain's virtual balancing LNG tank.
_REGIONS = ("eu", "ne", "ai")

# The expansions ``level=`` accepts.
_LEVELS = ("country", "company", "facility")

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)

# Names the key may appear under in a URL; masked after ``<name>=`` in every
# log record and, through ``GIE._mask``, in every error message.
_KEY_NAMES = ("key", "x-key", "apikey", "api_key")


# --------------------------------------------------------------------------- #
# Key and errors
# --------------------------------------------------------------------------- #
def _as_int(value: object) -> int:
    """
    This function reads a page count that may arrive as a number, as text or not at all.

    Args:
        value (object): The ``last_page`` field.

    Returns:
        int: The count, ``0`` when missing or not a number.
    """
    try:
        return int(float(str(value)))
    except (ValueError, OverflowError):
        return 0


def _block_wait(resp: requests.Response) -> float | None:
    """
    This function returns how long to wait before retrying a 429, or ``None`` not to retry.

    GIE refuses an IP address for 60 s after a breach of its limit, so a 429
    without ``Retry-After`` waits that long; a numeric ``Retry-After`` is
    honoured in full up to wrapkit's ``max_retry_after``. A longer one, or any
    other status, is not retried.

    Args:
        resp (requests.Response): The answer.

    Returns:
        float | None: Seconds to wait, or ``None``.
    """
    if resp.status_code != 429:  # ruff: ignore[magic-value-comparison] - HTTP 429
        return None
    policy = RetryPolicy()
    header = resp.headers.get("Retry-After")
    if policy.gives_up(429, header):
        return None
    seconds = policy.retry_after(429, header)
    return _BLOCK_SECONDS if seconds is None else seconds


def _error_text(resp: requests.Response, mask: Callable[[str], str] = str) -> str:
    """
    This function extracts a short message from a failed HTTP answer.

    Args:
        resp (requests.Response): The failed answer.
        mask (Callable[[str], str]): Hides the key; applied before the text is
            cut, so that no part of a key is left at the end.

    Returns:
        str: The message.
    """
    try:
        body = resp.json()
    except ValueError:
        return mask(resp.text.strip())[:200] or resp.reason or "no details"
    if isinstance(body, dict) and (body.get("message") or body.get("error")):
        return _payload_error(body, mask)
    return mask(str(body))[:200]


def _http_error(
    resp: requests.Response, label: str, mask: Callable[[str], str] = str
) -> str:
    """
    This function returns the message of the error raised for an HTTP error answer.

    The answer may echo the key, which ``mask`` (``GIE._mask``) hides.

    Args:
        resp (requests.Response): The failed answer.
        label (str): Secret-free name of the request.
        mask (Callable[[str], str]): Hides the key in the answer's text.

    Returns:
        str: ``GIE API error (HTTP <status>) for <label>: <detail>``.
    """
    text = _error_text(resp, mask)
    return f"GIE API error (HTTP {resp.status_code}) for {label}: {text}"


def _payload_error(payload: Mapping[str, Any], mask: Callable[[str], str] = str) -> str:
    """
    This function describes the error of an API answer.

    GIE reports a bad key with HTTP 200 and ``{"error": "access denied",
    "message": "Invalid or missing API key"}``.

    Args:
        payload (Mapping[str, Any]): The decoded answer.
        mask (Callable[[str], str]): Hides the key in the answer's text.

    Returns:
        str: ``<error>: <message>``, with a hint when the key is the problem.
    """
    parts = [str(payload[k]) for k in ("error", "message") if payload.get(k)]
    text = mask(": ".join(dict.fromkeys(parts)))[:300]
    if "key" in text.lower():
        text += f" (check {KEY_ENV}; register for a free key at {_REGISTER_URL})"
    return text


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class GIE(BaseClient):
    """
    This class is a client for GIE's AGSI+ (gas storage), ALSI (LNG) and IIP (UMM) APIs.

    One instance lists the companies and facilities of each platform and pulls
    time series, unavailability reports and urgent market messages into
    DataFrames, paging for you. The key, retries and throttling are handled
    internally (the session is closed by ``close()`` or a ``with`` block when
    the client created it); nothing is cached on disk, so every call asks the
    API.

    Args:
        api_key (str | None): Your GIE API key (free, from registration at
            agsi.gie.eu or alsi.gie.eu). Defaults to the ``GIE_API_KEY``
            environment variable, then ``GIE_APIKEY``; an explicit ``""``
            means no key. It is sent only in the ``x-key`` header, never
            logged and masked in error messages.
            Calls raise :class:`ValueError` when no key is set.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Client-side rate for network
            requests. GIE allows 60 calls a minute
            (:data:`RATE_LIMIT`) and blocks the IP address for 60 s after a
            breach; the 0.9/s default stays below. A slower rate is allowed;
            ``None`` (or ``0``) means the limit's one call a second and
            cannot turn the throttle off. Every client in the process shares
            one budget for AGSI+, ALSI and IIP.
        max_retries (int): Retries after a 429/5xx answer or a dropped
            connection. A 429 is retried after the server's ``Retry-After``
            or, without one, after GIE's 60-second block; 5xx answers and
            dropped connections back off exponentially.
        session (requests.Session | None): Optional pre-configured session,
            used as passed (the key is added per request, not to the session;
            a User-Agent it sets is kept).
    """

    distribution = _DIST
    project_url = "https://github.com/hmorao95/pygie-client"
    default_timeout = 60.0
    rate_limit = RATE_LIMIT
    # One budget for AGSI+, ALSI and IIP: GIE counts calls per IP address.
    throttle_key = _THROTTLE_KEY
    # wrapkit retries the 5xx answers and dropped connections by these rules;
    # a 429 is retried by _retry_answer (GIE blocks for 60 s), with a budget of
    # its own (_retry_policy), and each such retry starts the request afresh.
    retry_policy = RetryPolicy(statuses=frozenset({500, 502, 503, 504}))
    logger = _log
    error_class = RuntimeError
    key_env = _KEY_ENVS
    # The key travels in this header only; it is also masked after any of
    # _KEY_NAMES in a URL, in every log record.
    key_header = _KEY_HEADER
    key_params = _KEY_NAMES
    # A caller's session keeps a User-Agent of its own, as it always has; the
    # client's is sent otherwise.
    force_user_agent = False
    # The request line is logged again before each retry of a 429 (which
    # starts the request afresh), not before a retry of a 5xx or a dropped
    # connection.
    announce_retry_kinds = frozenset({"answer"})

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 60.0,
        requests_per_second: float | None = _REQUESTS_PER_SECOND,
        max_retries: int = 4,
        session: requests.Session | None = None,
    ) -> None:
        """
        This method initialises the client; performs no network access.

        Args:
            api_key (str | None): API key; ``GIE_API_KEY`` (then
                ``GIE_APIKEY``) when ``None``.
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Network-request rate; at
                most :data:`RATE_LIMIT`, ``None`` for the limit's rate. A
                faster rate makes wrapkit's throttle raise
                :class:`RateLimitError`.
            max_retries (int): Retries for 429/5xx answers and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        super().__init__(
            api_key=api_key,
            timeout=timeout,
            requests_per_second=requests_per_second,
            max_retries=max_retries,
            session=session,
        )
        # Per-process memo of the company listings, by platform.
        self._listings: dict[str, list[dict[str, Any]]] = {}

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _key(self) -> str:
        """
        This method returns the API key, or explains how to set one.

        A client that replays a snapshot sends no request and needs no key.

        Returns:
            str: The key.

        Raises:
            ValueError: If no key is configured.
        """
        if self._api_key is None and not self._replaying:
            msg = (
                f"No GIE API key: pass api_key=... or set the {KEY_ENV} "
                f"environment variable. Register for a free key at {_REGISTER_URL}."
            )
            raise ValueError(msg)
        return self._require_key()

    @override
    def _retry_policy(self) -> RetryPolicy:
        """
        This method gives the retries of a 429 a budget of ``max_retries`` of their own.

        A 429 is retried up to ``max_retries`` times per request whatever the
        5xx answers and dropped connections before it used up, and each of
        those retries starts the request afresh (:meth:`_retry_answer`), with
        the whole of ``max_retries`` for the 5xx answers and dropped
        connections again.

        Returns:
            RetryPolicy: ``retry_policy`` with the ``max_retries`` option,
            and as many retries of a 429.
        """
        policy = super()._retry_policy()
        return dataclasses.replace(policy, answer_retries=policy.max_retries)

    @override
    def _retry_answer(
        self, resp: requests.Response, attempt: int
    ) -> AnswerRetry | None:
        """
        This method waits out GIE's block after a 429, then sends the request afresh.

        Args:
            resp (requests.Response): The answer.
            attempt (int): The attempt that got it, starting at 1.

        Returns:
            AnswerRetry | None: For a 429, the server's ``Retry-After`` or
            GIE's 60-second block, with the request started afresh after
            it; ``None`` for any other answer, or a ``Retry-After`` too long
            to wait out (the 429 is then raised by :meth:`_check`).
        """
        del attempt  # every 429 waits the same, however many came before
        wait = _block_wait(resp)
        return None if wait is None else AnswerRetry(wait, restart=True)

    @override
    def _on_retry(self, event: RetryEvent) -> None:
        """
        This method logs a retry at WARNING; a 429 gets a line of its own.

        Args:
            event (RetryEvent): The retry.
        """
        if event.kind != "answer":
            super()._on_retry(event)
            return
        self.logger.warning(
            "GIE answered %s with 429 (rate limit); retrying in %.0fs (attempt %d/%d)",
            event.label,
            event.wait,
            event.attempt,
            event.attempts,
        )

    @override
    def _transport_error(self, exc: BaseException, label: str) -> BaseException:
        """
        This method turns a failed request into a short, key-free ``RuntimeError``.

        Args:
            exc (BaseException): The error ``requests`` raised, once the
                retries are used up.
            label (str): Secret-free name of the request.

        Returns:
            BaseException: A ``RuntimeError`` naming the request, with the
            key masked; :meth:`_send` raises it without a cause.
        """
        return RuntimeError(self._mask(f"GIE request to {label} failed: {exc}"))

    @override
    def _check(self, resp: requests.Response, label: str) -> None:
        """
        This method turns an HTTP error answer into a short, key-free ``RuntimeError``.

        A 429 reaches it only once its retries are used up, or with a
        ``Retry-After`` too long to wait out.

        Args:
            resp (requests.Response): The answer.
            label (str): Secret-free name of the request.

        Raises:
            RuntimeError: If the API answers with an HTTP error.
        """
        if resp.status_code >= 400:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            raise RuntimeError(self._mask(_http_error(resp, label, self._mask)))

    @override
    def _decode_json(self, resp: requests.Response, label: str) -> Any:
        """
        This method decodes a JSON answer.

        Args:
            resp (requests.Response): The answer.
            label (str): Secret-free name of the request.

        Returns:
            Any: The decoded JSON.

        Raises:
            RuntimeError: If the answer is not JSON.
        """
        try:
            return resp.json()
        except ValueError:
            msg = (
                f"GIE API answered {label} with something other than JSON: "
                f"{self._mask(resp.text.strip())[:200]}"
            )
            raise RuntimeError(msg) from None

    def _request(
        self, platform: str, path: str = "", params: Sequence[tuple[str, str]] = ()
    ) -> Any:  # ruff: ignore[any-type] - decoded JSON of any shape
        """
        This method performs one GET against a platform's API and returns the decoded JSON.

        Calls the API through :meth:`~wrapkit.client.BaseClient._send` with
        the key in the ``x-key`` header (retrying 5xx answers and dropped
        connections, and a 429 after GIE's block, every attempt through the
        throttle), and turns an error into a short, key-free message.

        Args:
            platform (str): ``agsi``, ``alsi`` or ``iip``.
            path (str): Path below the API root, e.g. ``"about"``.
            params (Sequence[tuple[str, str]]): Query parameters (never the
                key).

        Returns:
            Any: The decoded JSON.

        Raises:
            RuntimeError: If the request fails, the API answers with an HTTP
                error or an error payload (such as a rejected key), or the
                answer is not JSON.
        """
        self._key()
        url = f"{BASE_URLS[platform]}/{path}" if path else BASE_URLS[platform]
        label = f"{platform}/api/{path}".rstrip("/")
        resp = self._send("GET", url, params=list(params), label=label)
        payload = self._decode_json(resp, label)
        if isinstance(payload, dict) and payload.get("error"):
            msg = f"GIE API error for {label}: {_payload_error(payload, self._mask)}"
            raise RuntimeError(msg)
        return payload

    def _page(
        self, platform: str, path: str, params: Sequence[tuple[str, str]], page: int
    ) -> tuple[list[dict[str, Any]], int]:
        """
        This method fetches one page of a query.

        Args:
            platform (str): ``agsi``, ``alsi`` or ``iip``.
            path (str): Path below the API root.
            params (Sequence[tuple[str, str]]): Query parameters without
                ``page`` and ``size``.
            page (int): The page, from 1.

        Returns:
            tuple[list[dict[str, Any]], int]: The page's ``data`` records and
            the number of the last page.

        Raises:
            RuntimeError: If the answer is not a data envelope.
        """
        payload = self._request(
            platform,
            path,
            [*params, ("page", str(page)), ("size", str(_PAGE_SIZE))],
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            text = self._mask(str(payload))[:200]
            msg = f"Unexpected answer from {platform}/api/{path}: {text}"
            raise RuntimeError(msg)  # ruff: ignore[type-check-without-type-error] - a bad payload, not a bad argument
        records = [r for r in data if isinstance(r, dict)]
        last = _as_int(payload.get("last_page"))
        _log.debug(
            "%s/api/%s: page %d of %d (%d records)",
            platform,
            path,
            page,
            last,
            len(records),
        )
        return records, last

    def _pages(
        self, platform: str, path: str, params: Sequence[tuple[str, str]]
    ) -> list[dict[str, Any]]:
        """
        This method fetches every page of a query and returns the ``data`` records.

        Args:
            platform (str): ``agsi``, ``alsi`` or ``iip``.
            path (str): Path below the API root.
            params (Sequence[tuple[str, str]]): Query parameters without
                ``page`` and ``size``.

        Returns:
            list[dict[str, Any]]: The records of all pages, in API order.
        """
        records: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            rows, last = self._page(platform, path, params, page)
            records.extend(rows)
            if page >= last or not rows:
                return records
        _log.warning("Stopped after %d pages of %s/api/%s", _MAX_PAGES, platform, path)
        return records

    # ------------------------------------------------------------------ #
    # Reference listings
    # ------------------------------------------------------------------ #
    @staticmethod
    def datasets() -> pd.DataFrame:
        """
        This method lists the datasets this package knows by name.

        Returns:
            pd.DataFrame: Columns ``[key, platform, endpoint, title, units]``.
        """
        rows = [
            {
                "key": d.key,
                "platform": d.platform.upper(),
                "endpoint": d.url,
                "title": d.title,
                "units": "; ".join(dict.fromkeys(d.units.values())),
            }
            for d in _DATASET_LIST
        ]
        return pd.DataFrame(rows)

    def _listing(self, platform: str) -> list[dict[str, Any]]:
        """
        This method returns a platform's company listing, fetched once per client.

        Args:
            platform (str): ``agsi`` or ``alsi``.

        Returns:
            list[dict[str, Any]]: The company records, facilities nested.
        """
        if platform not in self._listings:
            payload = self._request(platform, "about", [("show", "listing")])
            if isinstance(payload, str):
                payload = self._mask(payload)  # quoted in the error it causes
            self._listings[platform] = _listing_companies(payload)
        return self._listings[platform]

    def companies(
        self, dataset: str = "storage", country: str | Iterable[str] | None = None
    ) -> pd.DataFrame:
        """
        This method lists the storage (SSO) or LNG (LSO) operators reporting to GIE.

        Args:
            dataset (str): ``storage`` (AGSI+) or ``lng`` (ALSI).
            country (str | Iterable[str] | None): Keep these country codes.

        Returns:
            pd.DataFrame: Columns ``[country, company, name, short_name, type,
            facilities]``: the company EIC, its names, operator type and number
            of facilities; sorted by country and name.
        """
        wanted = set(_countries(country))
        rows = [
            {
                "country": _code(c.get("country")),
                "company": c.get("eic"),
                "name": c.get("name"),
                "short_name": c.get("short_name"),
                "type": c.get("type"),
                "facilities": len(c.get("facilities") or []),
            }
            for c in self._listing(_platform(dataset))
        ]
        frame = pd.DataFrame(
            rows,
            columns=["country", "company", "name", "short_name", "type", "facilities"],
        )
        if wanted:
            frame = frame[frame["country"].str.upper().isin(wanted)]
        _strings(frame, ["country", "company", "name", "short_name", "type"])
        return frame.sort_values(["country", "name"]).reset_index(drop=True)

    def facilities(
        self,
        dataset: str = "storage",
        country: str | Iterable[str] | None = None,
        company: str | None = None,
    ) -> pd.DataFrame:
        """
        This method lists the storage facilities (AGSI+) or LNG terminals (ALSI).

        On AGSI+ a "facility" can also be a storage group (a virtual storage
        made of several facilities). Facilities that changed operator or were
        decommissioned keep their history under a separate code, typically
        starting with ``PRIOR``.

        Args:
            dataset (str): ``storage`` (AGSI+) or ``lng`` (ALSI).
            country (str | Iterable[str] | None): Keep these country codes.
            company (str | None): Keep this company EIC.

        Returns:
            pd.DataFrame: Columns ``[country, company, company_name, facility,
            name, type, operational_start_date, operational_end_date]``
            (``facility`` is the EIC; ``type`` such as ``DSR`` depleted field,
            ``ASR`` aquifer, ``ASF`` salt cavern, ``GRP`` storage group,
            ``FSRU`` or ``LAND``); sorted by country, company name and name.
        """
        wanted = set(_countries(country))
        rows = [
            {
                "country": _code(f.get("country")) or _code(c.get("country")),
                "company": _code(f.get("company")) or c.get("eic"),
                "company_name": c.get("name"),
                "facility": f.get("eic"),
                "name": f.get("name"),
                "type": f.get("type"),
                "operational_start_date": f.get("operational_start_date"),
                "operational_end_date": f.get("operational_end_date"),
            }
            for c in self._listing(_platform(dataset))
            for f in c.get("facilities") or []
            if isinstance(f, dict)
        ]
        columns = [
            "country",
            "company",
            "company_name",
            "facility",
            "name",
            "type",
            "operational_start_date",
            "operational_end_date",
        ]
        frame = pd.DataFrame(rows, columns=columns)
        if wanted:
            frame = frame[frame["country"].str.upper().isin(wanted)]
        if company:
            frame = frame[frame["company"] == company.strip()]
        frame = frame.copy()
        _strings(frame, columns[:6])
        _datetimes(frame, columns[6:])
        return frame.sort_values(["country", "company_name", "name"]).reset_index(
            drop=True
        )

    # ------------------------------------------------------------------ #
    # Targets
    # ------------------------------------------------------------------ #
    def _targets(
        self,
        platform: str,
        region: str | None,
        country: str | Iterable[str] | None,
        company: str | None,
        facility: str | None,
        level: str | None,
    ) -> list[_Target]:
        """
        This method works out which entities a time-series call asks for.

        Args:
            platform (str): ``agsi`` or ``alsi``.
            region (str | None): ``eu``, ``ne`` or ``ai``.
            country (str | Iterable[str] | None): Country code(s).
            company (str | None): Company EIC.
            facility (str | None): Facility EIC.
            level (str | None): ``country``, ``company`` or ``facility`` to
                expand to every such entity of the listing.

        Returns:
            list[_Target]: The entities, at least one.

        Raises:
            ValueError: If the arguments contradict each other or the country
                filter is given but empty.
        """
        aggregate = _choice(region, _REGIONS, "region")
        depth = _choice(level, _LEVELS, "level")
        countries = _country_filter(country)
        company = company.strip() if company else None
        facility = facility.strip() if facility else None
        if aggregate is not None:
            if countries or company or facility or depth:
                msg = "region selects an aggregate; drop country, company, facility and level."
                raise ValueError(msg)
            return [_Target(region=aggregate)]
        if facility and depth in {"country", "company"}:
            msg = (
                f"facility selects one facility, but level='{depth}' asks for every "
                f"{depth}: leave level out for that facility, or give its "
                f"{depth} instead of facility."
            )
            raise ValueError(msg)
        if depth is not None:
            return self._expand(platform, depth, countries, company, facility)
        if facility or company:
            return self._resolve(platform, countries, company, facility)
        return [_Target(country=c) for c in countries] or [_Target(region="eu")]

    def _resolve(
        self,
        platform: str,
        countries: list[str],
        company: str | None,
        facility: str | None,
    ) -> list[_Target]:
        """
        This method completes a company or facility with its country (and company).

        GIE identifies a company by country and EIC, and a facility by
        country, company and EIC; whatever the caller left out is looked up in
        the listing.

        Args:
            platform (str): ``agsi`` or ``alsi``.
            countries (list[str]): Country codes given (at most one is used).
            company (str | None): Company EIC.
            facility (str | None): Facility EIC.

        Returns:
            list[_Target]: The matching entities.

        Raises:
            ValueError: If several countries are given, or the listing has no
                match.
        """
        if len(countries) > 1:
            msg = "company and facility take a single country."
            raise ValueError(msg)
        country = countries[0] if countries else None
        if country and company:
            return [_Target(country=country, company=company, facility=facility)]
        if facility:
            table = self.facilities(_platform_name(platform), country, company)
            table = table[table["facility"] == facility]
        else:
            table = self.companies(_platform_name(platform))
            table = table[table["company"] == company]
        targets = [
            _Target(
                country=str(r["country"]),
                company=str(r["company"]),
                facility=facility,
            )
            for r in table.to_dict("records")
        ]
        if not targets:
            what = f"facility {facility}" if facility else f"company {company}"
            msg = f"No {what} in the {platform.upper()} listing{_where(country, company if facility else None)}."
            raise ValueError(msg)
        return targets

    def _expand(
        self,
        platform: str,
        level: str,
        countries: list[str],
        company: str | None,
        facility: str | None,
    ) -> list[_Target]:
        """
        This method expands to every country, company or facility of the listing.

        Args:
            platform (str): ``agsi`` or ``alsi``.
            level (str): ``country``, ``company`` or ``facility``.
            countries (list[str]): Restrict to these countries (all if empty).
            company (str | None): Restrict to this company.
            facility (str | None): Restrict to this facility.

        Returns:
            list[_Target]: The entities, in listing order.

        Raises:
            ValueError: If the listing has no match.
        """
        name = _platform_name(platform)
        if level == "facility":
            table = self.facilities(name, countries or None, company)
            if facility:
                table = table[table["facility"] == facility]
            keys = table[["country", "company", "facility"]]
        else:
            table = self.companies(name, countries or None)
            if company:
                table = table[table["company"] == company]
            keys = table[["country", "company"] if level == "company" else ["country"]]
        keys = keys.dropna().drop_duplicates().astype(str)
        targets = [
            _Target(
                country=row["country"],
                company=row.get("company"),
                facility=row.get("facility"),
            )
            for row in keys.to_dict("records")
        ]
        if not targets:
            msg = (
                f"No {level} in the {platform.upper()} listing"
                f"{_where(','.join(countries) or None, company)}."
            )
            raise ValueError(msg)
        return targets

    # ------------------------------------------------------------------ #
    # Time series
    # ------------------------------------------------------------------ #
    def _days(
        self,
        spec: Dataset,
        target: _Target,
        first: pd.Timestamp | None,
        last: pd.Timestamp | None,
        held: _Held | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """
        This method fetches the daily records of one entity, each gas day once.

        GIE numbers the pages from the newest day on. A day published while
        the pages are read moves every row down, so the last day of a page
        comes again on the next one: the record read first is kept. A day
        taken out moves the rows up, and one of them would be missed: a page
        that does not begin where the one before ended has that one read again.

        For an update, older pages are read only if the newer ones hold a value
        that is new to the file (:meth:`_Held.suffices`).

        Args:
            spec (Dataset): ``storage`` or ``lng``.
            target (_Target): The entity.
            first (pd.Timestamp | None): First gas day.
            last (pd.Timestamp | None): Last gas day.
            held (_Held | None): What the file to update holds.

        Returns:
            tuple[list[dict[str, Any]], bool]: The records, as
            :func:`_report_records` gives them, and whether every page was
            read.
        """
        params = [*target.params(), *_date_params(first, last, ("from", "to"))]
        records: dict[pd.Timestamp, dict[str, Any]] = {}
        before: list[pd.Timestamp] = []
        for page in range(1, _MAX_PAGES + 1):
            rows, pages = self._page(spec.platform, "", params, page)
            found = _report_records(rows, target, first, last)
            days = [r["date"] for r in found]
            if before and (not rows or _days_between(before, days)):
                again, _ = self._page(spec.platform, "", params, page - 1)
                found += _report_records(again, target, first, last)
            for record in found:
                records.setdefault(record["date"], record)
            if page >= pages or not rows:
                break
            newest_first = bool(days) and days[0] >= days[-1]
            if (
                held is not None
                and newest_first
                and held.suffices(target, [*records.values()], spec)
            ):
                return list(records.values()), False
            before = days
        return list(records.values()), True

    def _series(
        self,
        key: str,
        country: str | Iterable[str] | None = None,
        company: str | None = None,
        facility: str | None = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        region: str | None = None,
        level: str | None = None,
        tidy: bool = False,
        as_polars: bool = False,
        held: _Held | None = None,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches the daily time series of one or several entities.

        Args:
            key (str): ``storage`` or ``lng``.
            country (str | Iterable[str] | None): Country code(s).
            company (str | None): Company EIC.
            facility (str | None): Facility EIC.
            start (str | dt.date | None): First gas day (a period).
            end (str | dt.date | None): Last gas day (a period).
            region (str | None): ``eu``, ``ne`` or ``ai`` aggregate.
            level (str | None): Expand to every ``country``, ``company`` or
                ``facility``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return polars.
            held (_Held | None): What the file to update holds; each entity
                then has a ``start`` of its own.

        Returns:
            pd.DataFrame | pl.DataFrame: The series.
        """
        spec = DATASETS[key]
        first, last = _day_bounds(start, end)
        records: list[dict[str, Any]] = []
        unread: list[str] = []
        for target in self._targets(
            spec.platform, region, country, company, facility, level
        ):
            if held is not None:
                first, last = _day_bounds(held.start(target).date(), end)
            rows, complete = self._days(spec, target, first, last, held)
            records.extend(rows)
            _log.debug("%s %s: %d records", key, target.label(), len(rows))
            if held is not None and not complete and target not in held.stored:
                unread.append(target.label())
        if held is not None and unread:
            _log.warning(
                "%s: no value on the newest %d gas days for %s, which the file does "
                "not hold; older days were not read. If there may be some, run once "
                "with start='%s', or with --lookback-days %d on the command line.",
                key,
                _PAGE_SIZE,
                ", ".join(unread),
                f"{held.first:%Y-%m-%d}",
                (held.last - held.first).days,
            )
        frame = _series_frame(records, spec)
        _log.info("%s: fetched %d rows", key, len(frame))
        if tidy:
            frame = _to_tidy(frame, spec)
        return _to_polars(frame, _DIST) if as_polars else frame

    @overload
    def storage(
        self,
        country: str | Iterable[str] | None = ...,
        company: str | None = ...,
        facility: str | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        region: str | None = ...,
        level: str | None = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def storage(
        self,
        country: str | Iterable[str] | None = ...,
        company: str | None = ...,
        facility: str | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        region: str | None = ...,
        level: str | None = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def storage(
        self,
        country: str | Iterable[str] | None = None,
        company: str | None = None,
        facility: str | None = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        region: str | None = None,
        level: str | None = None,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches daily gas storage inventories from AGSI+ (end of each gas day).

        Gas in storage and working gas volume (TWh), injection and withdrawal
        (GWh/d), the technical capacities, the fill level (``full``, % of
        working gas volume), ``trend`` and, for countries and aggregates,
        ``consumption`` and ``consumption_full``. Each row also says whether
        it is confirmed (``status`` ``C``), estimated (``E``) or missing
        (``N``).

        Which series: nothing given is the EU aggregate; ``region`` an
        aggregate (``eu``, ``ne`` non-EU); ``country`` one or several countries;
        ``company`` (with its country) an operator; ``facility`` (with its
        company and country) a storage facility or group. A missing country or
        company is looked up in :meth:`facilities`. ``level="company"`` or
        ``level="facility"`` fetches every company or facility of the given
        countries (all countries when none), ``level="country"`` every
        country. ``facility`` with ``level="company"`` or ``level="country"``
        is an error. A ``country`` given but empty (``[]``) is one too, not
        the EU aggregate.

        The United Kingdom has two codes: ``GB`` holds the data up to 30
        December 2020 (EU) and ``GB*`` those from 31 December 2020 (non-EU).
        Ask for ``["GB", "GB*"]`` to get both.

        Both date bounds are inclusive periods: ``2024``, ``2024-Q2``,
        ``2024-06`` or a day; no ``start`` means from the first report
        (2011 at the earliest). A day that can be read in two ways
        (``01/11/2026``) is refused. Paging is handled for you.

        Args:
            country (str | Iterable[str] | None): Country code(s), e.g.
                ``"ES"`` or ``["ES", "FR", "PT"]``.
            company (str | None): Company EIC.
            facility (str | None): Facility EIC.
            start (str | dt.date | None): First gas day.
            end (str | dt.date | None): Last gas day.
            region (str | None): ``eu`` or ``ne`` aggregate instead.
            level (str | None): ``country``, ``company`` or ``facility``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return polars.

        Returns:
            pd.DataFrame | pl.DataFrame: One row per entity and gas day
            (``date``), or one per measure with ``tidy=True``.
        """
        return self._series(
            "storage",
            country,
            company,
            facility,
            start,
            end,
            region=region,
            level=level,
            tidy=tidy,
            as_polars=as_polars,
        )

    @overload
    def lng(
        self,
        country: str | Iterable[str] | None = ...,
        company: str | None = ...,
        facility: str | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        region: str | None = ...,
        level: str | None = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def lng(
        self,
        country: str | Iterable[str] | None = ...,
        company: str | None = ...,
        facility: str | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        region: str | None = ...,
        level: str | None = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def lng(
        self,
        country: str | Iterable[str] | None = None,
        company: str | None = None,
        facility: str | None = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        region: str | None = None,
        level: str | None = None,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches daily LNG terminal inventories and send-out from ALSI.

        LNG in the tanks at the end of the gas day (``inventory_lng`` in
        1000 m3 of LNG, ``inventory_gwh`` in GWh), send-out (GWh/d), the
        declared total maximum inventory (``dtmi_*``) and reference send-out
        (``dtrs``), and contracted, available and covered capacity, with the
        ``status`` flag.

        The entity is chosen as in :meth:`storage`; ALSI also has the ``ai``
        ("additional information") aggregate, which holds Spain's virtual
        balancing LNG tank (TVB): commercial data, whereas the individual
        Spanish terminals report physical data, so the two need not add up.
        The United Kingdom is ``GB`` up to 30 December 2020 and ``GB*`` from
        the day after, as in :meth:`storage`.

        Args:
            country (str | Iterable[str] | None): Country code(s).
            company (str | None): Company (LSO) EIC.
            facility (str | None): Terminal EIC.
            start (str | dt.date | None): First gas day.
            end (str | dt.date | None): Last gas day.
            region (str | None): ``eu``, ``ne`` or ``ai`` aggregate instead.
            level (str | None): ``country``, ``company`` or ``facility``.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return polars.

        Returns:
            pd.DataFrame | pl.DataFrame: One row per entity and gas day, or one
            per measure with ``tidy=True``.
        """
        return self._series(
            "lng",
            country,
            company,
            facility,
            start,
            end,
            region=region,
            level=level,
            tidy=tidy,
            as_polars=as_polars,
        )

    # ------------------------------------------------------------------ #
    # Unavailability and UMMs
    # ------------------------------------------------------------------ #
    @overload
    def unavailability(
        self,
        dataset: str = ...,
        country: str | Iterable[str] | None = ...,
        company: str | None = ...,
        facility: str | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        kind: str | None = ...,
        end_flag: str | None = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def unavailability(
        self,
        dataset: str = ...,
        country: str | Iterable[str] | None = ...,
        company: str | None = ...,
        facility: str | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        kind: str | None = ...,
        end_flag: str | None = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def unavailability(
        self,
        dataset: str = "storage",
        country: str | Iterable[str] | None = None,
        company: str | None = None,
        facility: str | None = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        kind: str | None = None,
        end_flag: str | None = None,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches planned and unplanned unavailability reports of storage or LNG.

        Each report gives the affected facility, its start and end, whether it
        is planned and whether the end is estimated or confirmed, and the
        unavailable volume and injection/withdrawal capacity (storage, TWh and
        GWh/d) or send-out capacity (LNG, GWh/d).

        ``start`` and ``end`` go to the API's ``start``/``end`` filters on the
        unavailability period, as inclusive days.

        Args:
            dataset (str): ``storage`` (AGSI+) or ``lng`` (ALSI).
            country (str | Iterable[str] | None): Country code(s); all when
                ``None``.
            company (str | None): Company EIC (needs ``country``).
            facility (str | None): Facility EIC (needs ``company``).
            start (str | dt.date | None): Start filter (a period).
            end (str | dt.date | None): End filter (a period).
            kind (str | None): ``planned`` or ``unplanned``; both when ``None``.
            end_flag (str | None): ``confirmed`` or ``estimate``.
            as_polars (bool): Return polars.

        Returns:
            pd.DataFrame | pl.DataFrame: One row per report, sorted by start.

        Raises:
            ValueError: If ``company`` or ``facility`` lack the codes above
                them, or the country filter is given but empty.
        """
        platform = _platform(dataset)
        spec = DATASETS[f"{_platform_name(platform)}_unavailability"]
        countries = _country_filter(country)
        if (company and len(countries) != 1) or (facility and not company):
            msg = "company needs one country, and facility needs company and country."
            raise ValueError(msg)
        first, last = _day_bounds(start, end)
        params = _date_params(first, last, ("start", "end"))
        if kind_value := _choice(kind, ("planned", "unplanned"), "kind"):
            params.append(("type", kind_value.capitalize()))
        if flag := _choice(end_flag, ("confirmed", "estimate"), "end_flag"):
            params.append(("end_flag", flag))
        targets = [
            _Target(country=c, company=company, facility=facility) for c in countries
        ] or [_Target()]
        records: list[dict[str, Any]] = []
        for target in targets:
            records.extend(
                self._pages(platform, spec.path, [*target.params(), *params])
            )
        frame = _unavailability_frame(records, spec)
        _log.info("%s: fetched %d reports", spec.key, len(frame))
        return _to_polars(frame, _DIST) if as_polars else frame

    @overload
    def umm(
        self,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        reporting_entity: str | None = ...,
        reporting_entity_type: str | None = ...,
        market_participant: str | None = ...,
        asset: str | None = ...,
        balancing_zone: str | None = ...,
        direction: str | None = ...,
        status: str | None = ...,
        message: str | None = ...,
        report_type: str | None = ...,
        published: str | None = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def umm(
        self,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        reporting_entity: str | None = ...,
        reporting_entity_type: str | None = ...,
        market_participant: str | None = ...,
        asset: str | None = ...,
        balancing_zone: str | None = ...,
        direction: str | None = ...,
        status: str | None = ...,
        message: str | None = ...,
        report_type: str | None = ...,
        published: str | None = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def umm(
        self,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        reporting_entity: str | None = None,
        reporting_entity_type: str | None = None,
        market_participant: str | None = None,
        asset: str | None = None,
        balancing_zone: str | None = None,
        direction: str | None = None,
        status: str | None = None,
        message: str | None = None,
        report_type: str | None = None,
        published: str | None = None,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches urgent market messages from GIE's Inside Information Platform (IIP).

        UMMs disclose inside information under REMIT: unavailability of
        storage, LNG, transmission, production and other gas assets (planned
        or unplanned), and other market information. Each row is one message
        version with its reporting entity, affected asset, balancing zone,
        direction, unavailable/available/technical capacity (with units) and
        reason. The earlier versions (``prev``) and the base64 XML report are
        left out.

        Text filters match a (partial) name or EIC, as the API does. With no
        filters the API returns every message, which can be many pages.

        Args:
            start (str | dt.date | None): UMMs from this day (``from``).
            end (str | dt.date | None): UMMs to this day (``to``).
            reporting_entity (str | None): Reporting entity name or EIC.
            reporting_entity_type (str | None): ``SSO``, ``LSO`` or ``TSO``.
            market_participant (str | None): Market participant name or EIC.
            asset (str | None): Asset name or EIC.
            balancing_zone (str | None): Balancing zone name or code.
            direction (str | None): ``entry`` or ``exit``.
            status (str | None): ``active``, ``inactive`` or ``dismissed``.
            message (str | None): Message id, event type, report type or
                unavailability type (``planned``/``unplanned``).
            report_type (str | None): ``gas`` or ``other``.
            published (str | None): Publication date, possibly partial
                (``2025``, ``2025-02``, ``2025-02-25``).
            as_polars (bool): Return polars.

        Returns:
            pd.DataFrame | pl.DataFrame: One row per message, sorted by
            publication time.
        """
        first, last = _day_bounds(start, end)
        filters = {
            "reportingEntity": reporting_entity,
            "reportingEntityType": reporting_entity_type,
            "marketParticipant": market_participant,
            "asset": asset,
            "balancingZone": balancing_zone,
            "direction": direction,
            "status": status,
            "message": message,
            "message_reportType": report_type,
            "published": published,
        }
        params = _date_params(first, last, ("from", "to"))
        params += [(k, str(v).strip()) for k, v in filters.items() if v]
        frame = _umm_frame(self._pages("iip", "", params))
        _log.info("umm: fetched %d messages", len(frame))
        return _to_polars(frame, _DIST) if as_polars else frame

    # ------------------------------------------------------------------ #
    # Generic access and export
    # ------------------------------------------------------------------ #
    def get_data(self, dataset: str, **kwargs: Any) -> pd.DataFrame:
        """
        This method fetches any dataset of :data:`DATASETS` by key, as pandas.

        A dispatcher behind the writers and the incremental helpers:
        ``storage`` and ``lng`` call :meth:`storage` and :meth:`lng`,
        ``storage_unavailability`` and ``lng_unavailability``
        :meth:`unavailability`, ``umm`` :meth:`umm`.

        Args:
            dataset (str): A key of :data:`DATASETS`.
            **kwargs (Any): Arguments of that method (``as_polars`` is
                ignored).

        Returns:
            pd.DataFrame: The rows.
        """
        spec = _known(dataset)
        options = {k: v for k, v in kwargs.items() if k != "as_polars"}
        frame: pd.DataFrame
        if spec.key == "storage":
            frame = self.storage(**options)
        elif spec.key == "lng":
            frame = self.lng(**options)
        elif spec.key == "umm":
            frame = self.umm(**options)
        else:
            frame = self.unavailability(_platform_name(spec.platform), **options)
        return frame

    def _write(
        self,
        path: str | Path,
        fmt: FrameFormat,
        dataset: str,
        kwargs: Mapping[str, Any],
    ) -> Path:
        """
        This method fetches with :meth:`get_data` and writes the result.

        Args:
            path (str | Path): Destination.
            fmt (FrameFormat): Output format.
            dataset (str): The dataset.
            kwargs (Mapping[str, Any]): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        frame = self.get_data(dataset, **kwargs)
        written = write_frame(frame, path, fmt)
        _log.info("Wrote %d rows to %s", len(frame), written)
        return written

    def to_csv(self, path: str | Path, dataset: str, **kwargs: Any) -> Path:
        """
        This method fetches with :meth:`get_data` and writes a CSV.

        Args:
            path (str | Path): Destination ``.csv`` path.
            dataset (str): A key of :data:`DATASETS`.
            **kwargs (Any): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "csv", dataset, kwargs)

    def to_excel(self, path: str | Path, dataset: str, **kwargs: Any) -> Path:
        """
        This method fetches with :meth:`get_data` and writes an Excel workbook (sheet ``data``).

        Args:
            path (str | Path): Destination ``.xlsx`` path.
            dataset (str): A key of :data:`DATASETS`.
            **kwargs (Any): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "excel", dataset, kwargs)

    def to_parquet(self, path: str | Path, dataset: str, **kwargs: Any) -> Path:
        """
        This method fetches with :meth:`get_data` and writes a Parquet file.

        Args:
            path (str | Path): Destination ``.parquet`` path.
            dataset (str): A key of :data:`DATASETS`.
            **kwargs (Any): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "parquet", dataset, kwargs)

    def to_json(self, path: str | Path, dataset: str, **kwargs: Any) -> Path:
        """
        This method fetches with :meth:`get_data` and writes JSON records (ISO dates).

        Args:
            path (str | Path): Destination ``.json`` path.
            dataset (str): A key of :data:`DATASETS`.
            **kwargs (Any): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "json", dataset, kwargs)

    # ------------------------------------------------------------------ #
    # Incremental update
    # ------------------------------------------------------------------ #
    @staticmethod
    def _key_value(spec: Dataset, *, tidy: bool) -> tuple[list[str], list[str]]:
        """
        This method returns the identifying and the compared columns of an extract.

        The wide shape also compares ``status``, so an estimate that GIE
        confirms (``E`` to ``C``) with unchanged values counts as a revision.
        The tidy shape has no ``status`` column.

        Args:
            spec (Dataset): ``storage`` or ``lng``.
            tidy (bool): Whether the extract is in the tidy shape.

        Returns:
            tuple[list[str], list[str]]: Key columns and value columns.
        """
        if tidy:
            return ["date", *_ENTITY, "variable"], ["value", "unit"]
        return ["date", *_ENTITY], ["status", *(c for c, _ in spec.measures)]

    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        dataset: str,
        *,
        include_revisions: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        This method fetches only the rows missing from an already-extracted time series.

        The file-free building block behind :meth:`update_csv`: it fetches with
        :meth:`get_data` and returns the rows whose key (gas day and entity,
        plus ``variable`` in the tidy shape) is not in ``existing``, plus, with
        ``include_revisions``, rows whose values have since been revised.
        Pass ``start`` to limit the fetch.

        Args:
            existing (pd.DataFrame | str | Path): The prior extract, or a path
                to its CSV (a missing file counts as empty).
            dataset (str): ``storage`` or ``lng``.
            include_revisions (bool): Also return revised rows.
            **kwargs (Any): Further :meth:`get_data` arguments (``country``,
                ``level``, ``start``, ``tidy``, ...).

        Returns:
            pd.DataFrame: The new (and revised) rows.
        """
        spec = _series_spec(dataset)
        keys, values = self._key_value(spec, tidy=bool(kwargs.get("tidy")))
        fresh = self.get_data(spec.key, **kwargs)
        prior = read_existing(existing, fresh, _numeric(values))
        new = select_new(
            fresh, prior, keys, values, include_revisions=include_revisions
        )
        _log.info(
            "%s: %d new/revised rows versus the existing extract", spec.key, len(new)
        )
        return new

    def update_csv(
        self,
        path: str | Path,
        dataset: str,
        lookback_days: int = 30,
        *,
        allow_schema_change: bool = False,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        This method incrementally updates a long CSV of storage or LNG series.

        On the first run the full extract is written. Later runs re-fetch each
        country, company or facility from ``lookback_days`` before its own last
        gas day with a value (operators turn estimates into confirmed values
        and correct recent days), then upsert on gas day and entity: new rows
        are appended and changed values overwrite stale ones; stored history
        is kept. So several calls can keep one file, and an operator that was
        silent for months has the days it delivers late filled in. An entity
        that is new to the file, added to the call or to GIE's listing, is
        fetched from the file's first gas day. So is the code to which GIE
        moves the history of a facility that changes operator: the file then
        holds those days under the old code and the new one. No update goes
        back further than the file's first gas day without an explicit
        ``start``.

        A plant that has closed or never reports costs one request a run, as
        any other. If GIE answers with 300 days or more without a value, older
        days are not read; a warning in the log names the plants that a tidy
        file does not hold. (If all plants of a tidy file have been silent for
        that long, each takes one more request for every 300 days since the
        file's last day.) Not found are days delivered more than
        ``lookback_days`` late after later ones were stored: run once with
        ``start`` to fill them.

        The update is wrapkit's ``update_frame``: the file is sorted by entity
        (and variable), then gas day, and has the same bytes on every run. Use
        the same dataset and options on every run: a stored file of the other
        shape or dataset raises ``wrapkit.incremental.SchemaChangeError``, and
        so does a wide file once GIE has added a field to its records, unless
        ``allow_schema_change`` is true.

        ``GB`` ends on 30 December 2020; the later data of the United Kingdom
        have the code ``GB*`` (see :meth:`storage`).

        Args:
            path (str | Path): CSV to create or update in place.
            dataset (str): ``storage`` or ``lng``.
            lookback_days (int): Days re-fetched before the last stored day.
            allow_schema_change (bool): Go on when GIE's records and the wide
                file differ in a field. An added one is stored for the days
                fetched now and is empty before; one that is gone is empty in
                new and corrected rows.
            **kwargs (Any): Further :meth:`get_data` arguments (``country``,
                ``company``, ``facility``, ``region``, ``level``, ``tidy``).
                An explicit ``start`` overrides the look-back, for every
                entity.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when the file
            was already up to date.
        """
        path = Path(path)
        spec = _series_spec(dataset)
        tidy = bool(kwargs.get("tidy"))
        keys, values = self._key_value(spec, tidy=tidy)
        _check_shape(path, spec, tidy=tidy)
        held = None if "start" in kwargs else _held(path, spec, lookback_days)
        if held is None:
            fresh = self.get_data(spec.key, **kwargs)
        else:
            options: dict[str, Any] = {**kwargs, "as_polars": False}
            fresh = cast("pd.DataFrame", self._series(spec.key, held=held, **options))
        numbers = _numeric(values)
        if not fresh.empty:
            added, gone = _changed_fields(
                path, fresh.columns, allow=allow_schema_change
            )
            if gone:
                # Fetched rows replace stored ones whole: leave out those that did
                # not change, which would lose what only the file has.
                prior = read_existing(path, fresh, numbers)
                fresh = select_new(fresh, prior, keys, values)
            # A field new to the file counts as a change in the rows fetched.
            values += added
        # Both shapes sort by entity (and variable) first, then by gas day.
        result = update_frame(
            path,
            fresh,
            keys,
            [*keys[1:], "date"],
            value_cols=values,
            number_cols=numbers,
            allow_schema_change=True,  # checked above
        )
        if result.created:
            _log.info("Created %s with %d rows", path, result.rows)
        elif not result.written:
            _log.info("%s is already up to date", path)
        else:
            _log.info(
                "Upserted %d new/revised rows into %s (%d rows total)",
                len(result.changes),
                path,
                result.rows,
            )
        return result.changes


def _days_between(page: Sequence[pd.Timestamp], other: Sequence[pd.Timestamp]) -> bool:
    """
    This function tells whether days are left out between two pages.

    Args:
        page (Sequence[pd.Timestamp]): The gas days of a page.
        other (Sequence[pd.Timestamp]): Those of the next one.

    Returns:
        bool: ``True`` if both hold days and more than one day lies between
        them, in either order.
    """
    if not page or not other:
        return False
    gap = max(min(page) - max(other), min(other) - max(page))
    return bool(gap > pd.Timedelta(days=1))


def _platform_name(platform: str) -> str:
    """
    This function returns the dataset spelling of a platform key.

    Args:
        platform (str): ``agsi`` or ``alsi``.

    Returns:
        str: ``storage`` or ``lng``.
    """
    return "lng" if platform == "alsi" else "storage"


def _where(country: str | None, company: str | None) -> str:
    """
    This function describes the restriction of a failed listing lookup.

    Args:
        country (str | None): Country code(s).
        company (str | None): Company EIC.

    Returns:
        str: ``" for country ES, company X"``, or ``""``.
    """
    parts = [
        f"country {country}" if country else "",
        f"company {company}" if company else "",
    ]
    text = ", ".join(p for p in parts if p)
    return f" for {text}" if text else ""


def _numeric(values: Sequence[str]) -> list[str]:
    """
    This function returns the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: All of them except the text ``unit`` and ``status``.
    """
    return [c for c in values if c not in {"unit", "status"}]
