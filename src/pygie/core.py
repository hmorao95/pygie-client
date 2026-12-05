"""
Client and helpers for GIE's transparency platforms: AGSI+, ALSI and IIP.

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
  * caches raw JSON answers on disk and enforces GIE's limit of 60 calls a
    minute (:data:`RATE_LIMIT`), shared by the three platforms.

The module also defines a small :class:`_Cli` facade that `python-fire
<https://github.com/google/python-fire>`_ turns into a command-line interface.

Data source (credit GIE AGSI+ / ALSI / IIP when you use the data):
    https://www.gie.eu/transparency-platform/

Example:
    >>> from pygie import GIE
    >>> gie = GIE()  # reads GIE_API_KEY
    >>> gie.storage(["ES", "FR", "PT"], start="2022")
    >>> gie.lng("ES", level="facility", start="2024-01", tidy=True)
    >>> gie.update_csv("storage_es.csv", "storage", country="ES", level="facility")

Command line:
    gie-api facilities --dataset lng --country ES
    gie-api storage --country "ES;FR" --start 2024 --out storage.csv
    gie-api update-csv lng_es.csv lng --country ES --level facility --tidy
"""

from __future__ import annotations

import os  # Reads the API key from the environment.
import time  # Waits out GIE's 60-second block after a 429.
from collections.abc import Iterable  # Tells one filter value from several.
from dataclasses import dataclass  # Immutable value types.
from pathlib import Path  # Cross-platform paths for the cache and outputs.
from typing import TYPE_CHECKING, Any, Literal, overload

import pandas as pd  # The tabular data type returned throughout.
import requests  # HTTP client for the GIE APIs.

# Shared plumbing of the wrappers (logging, cache, retries, frames, CLI).
from wrapkit.cache import DEFAULT_CACHE_DIR, DiskCache, resolve_cache_dir
from wrapkit.cli import as_text, resolve_out, run, set_parse_fns
from wrapkit.frames import as_polars as _to_polars
from wrapkit.frames import period_end, period_start, snake, tidy_frame
from wrapkit.http import (
    RateLimit,
    RateLimitError,
    RetryPolicy,
    Throttle,
    get_with_retries,
    user_agent,
)
from wrapkit.incremental import read_existing, select_new, upsert
from wrapkit.io import write_frame
from wrapkit.log import RedactFilter, configure_logging, loggable, package_logger

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt
    from collections.abc import Mapping, Sequence

    import polars as pl
    from wrapkit.cache import CacheDir
    from wrapkit.io import FrameFormat

# Only the public surface is exported; helpers and the CLI facade stay private.
__all__ = [
    "BASE_URLS",
    "DATASETS",
    "DEFAULT_CACHE_DIR",
    "GIE",
    "KEY_ENV",
    "RATE_LIMIT",
    "Dataset",
    "RateLimitError",
    "main",
]

# Package name, also the cache directory under ``~/.cache``.
_PACKAGE = "pygie"

# Distribution name, for the polars install hint.
_DIST = "gie-api"

#: Root of each platform's API.
BASE_URLS: dict[str, str] = {
    "agsi": "https://agsi.gie.eu/api",
    "alsi": "https://alsi.gie.eu/api",
    "iip": "https://iip.gie.eu/api",
}

#: Environment variable holding the GIE API key.
KEY_ENV = "GIE_API_KEY"

# Read in this order when no key is passed; GIE_APIKEY is the CRAN gie name.
_KEY_ENVS = (KEY_ENV, "GIE_APIKEY")

# The HTTP header that carries the key (API manual v013, section 6.4).
_KEY_HEADER = "x-key"

# Where a key is obtained (registration is free).
_REGISTER_URL = "https://agsi.gie.eu/account"

# Browser-like User-Agent naming this project.
_USER_AGENT = user_agent("gie-api", "0.1", "https://github.com/hmorao95/gie-api")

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

# The columns identifying the entity a time-series row describes.
_ENTITY = ("region", "country", "company", "facility")

# Columns of the time-series frames, before and after the measures.
_LEAD = ("date", *_ENTITY, "name", "facility_type", "status")
_TRAIL = ("info", "updated_at")

# Source fields dropped from the time series: ``code`` repeats the entity,
# ``url`` is the web path and ``children`` only appears in the tree view.
_DROPPED = frozenset({"code", "url", "children", "gas_day_start", "type"})

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)

# Masks the key in any log record (the HTTP loggers and the package logger)
# and in every error message this module raises: by value once registered, and
# by pattern after ``key=``, ``x-key=``, ``apikey=`` or ``api_key=`` in a URL.
_REDACT = RedactFilter(["key", "x-key", "apikey", "api_key"]).install(_PACKAGE)

# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pygie_cli_handler"


# --------------------------------------------------------------------------- #
# Dataset registry
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Dataset:
    """
    Describe one GIE dataset known by a short key.

    Attributes:
        key (str): Short name used throughout the package (``storage``).
        platform (str): ``agsi``, ``alsi`` or ``iip`` (a key of
            :data:`BASE_URLS`).
        path (str): Path below the platform's API root (``""`` for ``/api``).
        title (str): Human-readable description.
        measures (tuple[tuple[str, str], ...]): ``(column, unit)`` pairs of the
            numeric columns, melted into the tidy shape for the time series.
    """

    key: str
    platform: str
    path: str
    title: str
    measures: tuple[tuple[str, str], ...] = ()

    @property
    def url(self) -> str:
        """
        The endpoint's full URL.

        Returns:
            str: Platform root plus path.
        """
        root = BASE_URLS[self.platform]
        return f"{root}/{self.path}" if self.path else root

    @property
    def units(self) -> dict[str, str]:
        """
        The unit of each measure column.

        Returns:
            dict[str, str]: Column name to unit.
        """
        return dict(self.measures)

    @property
    def is_series(self) -> bool:
        """
        Whether the dataset is a daily time series (tidy, incremental).

        Returns:
            bool: ``True`` for ``storage`` and ``lng``.
        """
        return self.key in {"storage", "lng"}


_TWH = "TWh"
_GWH_D = "GWh/d"
_PCT = "%"
_LNG_M3 = "1000 m3 LNG"

_DATASET_LIST = (
    Dataset(
        "storage",
        "agsi",
        "",
        "AGSI+ daily gas storage inventories (end of gas day)",
        (
            ("gas_in_storage", _TWH),
            ("consumption", _TWH),
            ("consumption_full", _PCT),
            ("injection", _GWH_D),
            ("withdrawal", _GWH_D),
            ("net_withdrawal", _GWH_D),
            ("working_gas_volume", _TWH),
            ("injection_capacity", _GWH_D),
            ("withdrawal_capacity", _GWH_D),
            ("contracted_capacity", _TWH),
            ("available_capacity", _TWH),
            ("covered_capacity", _PCT),
            ("full", _PCT),
            ("trend", _PCT),
        ),
    ),
    Dataset(
        "lng",
        "alsi",
        "",
        "ALSI daily LNG terminal inventories and send-out (end of gas day)",
        (
            ("inventory_lng", _LNG_M3),
            ("inventory_gwh", "GWh"),
            ("send_out", _GWH_D),
            ("dtmi_lng", _LNG_M3),
            ("dtmi_gwh", "GWh"),
            ("dtrs", _GWH_D),
            ("contracted_capacity", _GWH_D),
            ("available_capacity", _GWH_D),
            ("covered_capacity", _PCT),
        ),
    ),
    Dataset(
        "storage_unavailability",
        "agsi",
        "unavailability",
        "AGSI+ planned and unplanned storage unavailability reports",
        (("volume", _TWH), ("injection", _GWH_D), ("withdrawal", _GWH_D)),
    ),
    Dataset(
        "lng_unavailability",
        "alsi",
        "unavailability",
        "ALSI planned and unplanned LNG terminal unavailability reports",
        (("capacity", _GWH_D),),
    ),
    Dataset(
        "umm",
        "iip",
        "",
        "IIP urgent market messages (unavailability and other market information)",
        (
            ("unavailable_capacity", "see unavailable_unit"),
            ("available_capacity", "see available_unit"),
            ("technical_capacity", "see technical_unit"),
        ),
    ),
)

#: The datasets known by short key.
DATASETS: dict[str, Dataset] = {d.key: d for d in _DATASET_LIST}

# Spellings accepted where a platform (storage or LNG) is asked for.
_PLATFORM_ALIASES = {
    "storage": "agsi",
    "agsi": "agsi",
    "gas": "agsi",
    "lng": "alsi",
    "alsi": "alsi",
}


def _known(dataset: str) -> Dataset:
    """
    Return the :class:`Dataset` for a short key.

    Args:
        dataset (str): A key of :data:`DATASETS`.

    Returns:
        Dataset: Its description.

    Raises:
        ValueError: If the key is unknown.
    """
    spec = DATASETS.get(str(dataset).strip().lower())
    if spec is None:
        msg = f"Unknown dataset {dataset!r}: use one of {', '.join(DATASETS)}."
        raise ValueError(msg)
    return spec


def _series_spec(dataset: str) -> Dataset:
    """
    Return the :class:`Dataset` of a daily time series (``storage`` or ``lng``).

    Args:
        dataset (str): ``storage`` or ``lng``.

    Returns:
        Dataset: Its description.

    Raises:
        ValueError: If the dataset is not a time series.
    """
    spec = _known(dataset)
    if not spec.is_series:
        msg = (
            f"Dataset {dataset!r} is not a daily time series; tidy output and "
            "incremental updates need 'storage' or 'lng'."
        )
        raise ValueError(msg)
    return spec


def _platform(dataset: str) -> str:
    """
    Turn ``storage``/``lng`` (or ``agsi``/``alsi``) into the platform key.

    Args:
        dataset (str): The spelling.

    Returns:
        str: ``agsi`` or ``alsi``.

    Raises:
        ValueError: If the spelling names neither platform.
    """
    platform = _PLATFORM_ALIASES.get(str(dataset).strip().lower())
    if platform is None:
        msg = f"Unknown dataset {dataset!r}: use 'storage' (AGSI+) or 'lng' (ALSI)."
        raise ValueError(msg)
    return platform


# --------------------------------------------------------------------------- #
# Parameters
# --------------------------------------------------------------------------- #
def _as_list(values: object) -> list[str]:
    """
    Normalise a filter value to a list of non-empty strings.

    Args:
        values (object): ``None``, a string, a scalar or an iterable of them.

    Returns:
        list[str]: The trimmed values; empty for ``None``.
    """
    if values is None:
        return []
    items = (
        [str(v) for v in values]
        if isinstance(values, Iterable) and not isinstance(values, (str, bytes))
        else [str(values)]
    )
    return [v.strip() for v in items if v.strip()]


def _countries(values: object) -> list[str]:
    """
    Normalise country codes: upper case, duplicates dropped, order kept.

    Args:
        values (object): One code or several (``"ES"``, ``["es", "FR"]``).

    Returns:
        list[str]: The codes.
    """
    return list(dict.fromkeys(v.upper() for v in _as_list(values)))


def _country_filter(values: object) -> list[str]:
    """
    Normalise the country filter of a data call, refusing an empty one.

    ``None`` means no country. A filter given but holding no code (``[]``,
    ``""`` or ``--country ";"``) would otherwise be dropped and widen the
    call to the EU aggregate or to every country.

    Args:
        values (object): One code, several, or ``None``.

    Returns:
        list[str]: The codes (empty for ``None``).

    Raises:
        ValueError: If a country filter is given but empty.
    """
    countries = _countries(values)
    if values is not None and not countries:
        msg = f"country={values!r} holds no country code; pass None for no country filter."
        raise ValueError(msg)
    return countries


def _day_bounds(
    start: str | dt.date | None, end: str | dt.date | None
) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """
    Turn inclusive period bounds into the first and last gas day.

    A bound is a period: ``2024``, ``2024-Q2``, ``2024-06`` or a day. ``start``
    is the period's first day; ``end`` covers its whole period, so
    ``end="2024"`` is 2024-12-31.

    Args:
        start (str | dt.date | None): Inclusive lower bound.
        end (str | dt.date | None): Inclusive upper bound.

    Returns:
        tuple[pd.Timestamp | None, pd.Timestamp | None]: The first and last
        day, both inclusive and at midnight.

    Raises:
        ValueError: If a bound cannot be parsed or ``start`` is after ``end``.
    """
    first = period_start(str(start)).normalize() if start is not None else None
    last = None
    if end is not None:
        text = str(end)
        stop = period_end(text)
        # A year, quarter or month ends the day before the next one starts; a
        # day (or timestamp) parses to itself and is included.
        last = (
            stop - pd.Timedelta(days=1) if stop != period_start(text) else stop
        ).normalize()
    if first is not None and last is not None and first > last:
        msg = f"start ({start}) is after end ({end})."
        raise ValueError(msg)
    return first, last


def _date_params(
    first: pd.Timestamp | None, last: pd.Timestamp | None, names: tuple[str, str]
) -> list[tuple[str, str]]:
    """
    Render day bounds as query parameters.

    Args:
        first (pd.Timestamp | None): First day, or ``None``.
        last (pd.Timestamp | None): Last day, or ``None``.
        names (tuple[str, str]): The parameter names, such as ``("from", "to")``.

    Returns:
        list[tuple[str, str]]: The parameters that apply.
    """
    params: list[tuple[str, str]] = []
    if first is not None:
        params.append((names[0], first.strftime("%Y-%m-%d")))
    if last is not None:
        params.append((names[1], last.strftime("%Y-%m-%d")))
    return params


def _choice(value: str | None, allowed: Sequence[str], name: str) -> str | None:
    """
    Check an optional argument against its allowed values (case-insensitive).

    Args:
        value (str | None): The argument.
        allowed (Sequence[str]): Accepted lower-case values.
        name (str): Argument name for the error message.

    Returns:
        str | None: The lower-case value, or ``None``.

    Raises:
        ValueError: If the value is not allowed.
    """
    if value is None:
        return None
    low = str(value).strip().lower()
    if low not in allowed:
        msg = f"{name} must be one of {', '.join(allowed)}, got {value!r}."
        raise ValueError(msg)
    return low


@dataclass(frozen=True)
class _Target:
    """
    One entity whose time series is requested.

    Exactly one of ``region`` and ``country`` is set; ``company`` needs
    ``country`` and ``facility`` needs ``company``, as GIE identifies a company
    by its country and EIC, and a facility by country, company and EIC.

    Attributes:
        region (str | None): ``eu``, ``ne`` or ``ai``.
        country (str | None): Country code.
        company (str | None): Company EIC.
        facility (str | None): Facility EIC.
    """

    region: str | None = None
    country: str | None = None
    company: str | None = None
    facility: str | None = None

    def params(self) -> list[tuple[str, str]]:
        """
        The query parameters selecting this entity.

        Returns:
            list[tuple[str, str]]: ``type`` for an aggregate, otherwise
            ``country`` with ``company`` and ``facility`` when set.
        """
        if self.region:
            return [("type", self.region)]
        pairs = (
            ("country", self.country),
            ("company", self.company),
            ("facility", self.facility),
        )
        return [(k, v) for k, v in pairs if v]

    def label(self) -> str:
        """
        A short name for log lines.

        Returns:
            str: The set fields joined by ``/``.
        """
        parts = (self.region, self.country, self.company, self.facility)
        return "/".join(p for p in parts if p)


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _text(value: object) -> str | None:
    """
    Render one cell of a nested list or entity as text.

    Args:
        value (object): A string, number, mapping or ``None``.

    Returns:
        str | None: The text; a mapping gives its ``url``, ``name`` or
        ``code``, if any.
    """
    if value is None:
        return None
    if isinstance(value, dict):
        for key in ("url", "name", "code", "eic"):
            if value.get(key):
                return str(value[key])
        return str(value)
    return str(value)


def _join(values: Sequence[object]) -> str | None:
    """
    Join a list field (such as ``info``) into one ``; ``-separated cell.

    Args:
        values (Sequence[object]): The list.

    Returns:
        str | None: The joined text, or ``None`` for an empty list.
    """
    texts = [t for t in map(_text, values) if t]
    return "; ".join(texts) or None


def _code(value: object) -> str | None:
    """
    Return the identifying code of an entity cell.

    The API gives an entity either as a plain code or as ``{"code": ...,
    "name": ...}`` / ``{"eic": ..., "name": ...}``.

    Args:
        value (object): The cell.

    Returns:
        str | None: The code or EIC.
    """
    if isinstance(value, dict):
        code = value.get("code") or value.get("eic")
        return str(code) if code else None
    return None if value in {None, ""} else str(value)


def _flatten(row: Mapping[str, Any], *, entities: bool = False) -> dict[str, Any]:
    """
    Flatten one API record into snake_case columns.

    Nested mappings become ``<field>_<subfield>`` columns (``inventory`` gives
    ``inventory_lng`` and ``inventory_gwh``); lists are joined with ``; ``.
    With ``entities``, a mapping holding a ``code`` or ``eic`` (the country,
    company and facility of an unavailability report) becomes the column
    ``<field>`` with that code and ``<field>_name``.

    Args:
        row (Mapping[str, Any]): The record.
        entities (bool): Treat code-bearing mappings as entities.

    Returns:
        dict[str, Any]: The flat record.
    """
    out: dict[str, Any] = {}
    for key, value in row.items():
        name = snake(key)
        if isinstance(value, dict):
            if entities and ("code" in value or "eic" in value):
                out[name] = _code(value)
                out[f"{name}_name"] = value.get("name")
                continue
            for sub, inner in value.items():
                out[f"{name}_{snake(sub)}"] = inner
        elif isinstance(value, list):
            out[name] = _join(value)
        else:
            out[name] = value
    return out


def _numbers(frame: pd.DataFrame, columns: Iterable[str]) -> None:
    """
    Parse text numbers in place; ``"-"`` and other non-numbers become NaN.

    Args:
        frame (pd.DataFrame): The frame, changed in place.
        columns (Iterable[str]): Columns to parse (missing ones are skipped).
    """
    for col in columns:
        if col in frame.columns:
            frame[col] = pd.to_numeric(frame[col], errors="coerce").astype("float64")


def _datetimes(frame: pd.DataFrame, columns: Iterable[str]) -> None:
    """
    Parse ISO date-time text in place; unreadable values become ``NaT``.

    The result is timezone-naive: a timestamp with a UTC offset is converted
    to UTC, a plain one (as AGSI+ and ALSI send) is kept as written.

    Args:
        frame (pd.DataFrame): The frame, changed in place.
        columns (Iterable[str]): Columns to parse (missing ones are skipped).
    """
    for col in columns:
        if col in frame.columns:
            parsed = pd.to_datetime(
                frame[col].astype("string"), errors="coerce", utc=True, format="ISO8601"
            )
            frame[col] = parsed.dt.tz_localize(None).astype("datetime64[ns]")


def _strings(frame: pd.DataFrame, columns: Iterable[str]) -> None:
    """
    Cast columns to the ``string`` dtype in place.

    Args:
        frame (pd.DataFrame): The frame, changed in place.
        columns (Iterable[str]): Columns to cast (missing ones are skipped).
    """
    for col in columns:
        if col in frame.columns:
            frame[col] = frame[col].astype("string")


def _series_frame(records: Sequence[Mapping[str, Any]], spec: Dataset) -> pd.DataFrame:
    """
    Build the wide frame of a daily time series.

    Columns: ``date`` (the gas day start), the entity (``region``,
    ``country``, ``company``, ``facility``), ``name``, ``facility_type``,
    ``status`` (``C`` confirmed, ``E`` estimated, ``N`` no data), the
    dataset's measures as floats, then ``info`` (linked news) and
    ``updated_at``. Fields GIE adds later are kept after these.

    Args:
        records (Sequence[Mapping[str, Any]]): Flattened records, annotated
            with the entity.
        spec (Dataset): ``storage`` or ``lng``.

    Returns:
        pd.DataFrame: One row per entity and gas day, sorted by entity, then
        date.
    """
    measures = [c for c, _ in spec.measures]
    known = [*_LEAD, *measures, *_TRAIL]
    frame = pd.DataFrame(list(records))
    extra = [c for c in frame.columns if c not in known and c not in _DROPPED]
    frame = frame.reindex(columns=[*known, *extra])
    _datetimes(frame, ["date", "updated_at"])
    _strings(frame, [*_ENTITY, "name", "facility_type", "status", "info"])
    _numbers(frame, measures)
    return frame.sort_values([*_ENTITY, "date"], kind="stable").reset_index(drop=True)


def _report_records(
    rows: Iterable[Mapping[str, Any]],
    target: _Target,
    first: pd.Timestamp | None,
    last: pd.Timestamp | None,
) -> list[dict[str, Any]]:
    """
    Flatten the records of one entity, tag them and keep the asked-for days.

    The days are also filtered here, as a safety net should the API ever
    ignore ``from`` or ``to``.

    Args:
        rows (Iterable[Mapping[str, Any]]): The ``data`` records.
        target (_Target): The entity they describe.
        first (pd.Timestamp | None): First day kept.
        last (pd.Timestamp | None): Last day kept.

    Returns:
        list[dict[str, Any]]: Flat records with ``date``, the entity and
        ``facility_type``.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        flat = _flatten(row)
        day = pd.to_datetime(str(row.get("gasDayStart") or ""), errors="coerce")
        if pd.isna(day):
            continue
        if (first is not None and day < first) or (last is not None and day > last):
            continue
        flat.update(
            date=day,
            region=target.region,
            country=target.country,
            company=target.company,
            facility=target.facility,
            facility_type=row.get("type") if target.facility else None,
        )
        out.append(flat)
    return out


def _to_tidy(frame: pd.DataFrame, spec: Dataset) -> pd.DataFrame:
    """
    Melt a wide time series to the tidy long shape.

    One row per gas day, entity and measure: ``date``, ``region``,
    ``country``, ``company``, ``facility``, ``name``, ``variable`` (the
    measure's column name), ``value`` (float64) and ``unit``. Rows without a
    value are dropped.

    Args:
        frame (pd.DataFrame): The wide frame of ``spec``.
        spec (Dataset): ``storage`` or ``lng``.

    Returns:
        pd.DataFrame: The tidy frame.
    """
    ids = ["date", *_ENTITY, "name"]
    measures = [c for c, _ in spec.measures]
    long = (
        frame[[*ids, *measures]]
        .melt(id_vars=ids, value_vars=measures, var_name="variable")
        .dropna(subset=["value"])
    )
    long["unit"] = long["variable"].map(spec.units)
    return tidy_frame(long, [*_ENTITY, "name", "variable"])


def _unavailability_frame(
    records: Sequence[Mapping[str, Any]], spec: Dataset
) -> pd.DataFrame:
    """
    Build the frame of unavailability reports.

    Args:
        records (Sequence[Mapping[str, Any]]): The ``data`` records.
        spec (Dataset): ``storage_unavailability`` or ``lng_unavailability``.

    Returns:
        pd.DataFrame: One row per report: ``published``, ``country``,
        ``country_name``, ``company``, ``company_name``, ``facility``,
        ``facility_name``, ``start``, ``end``, ``type`` (planned or
        unplanned), ``end_flag`` (estimated or confirmed), the unavailable
        volumes or capacity, ``description``; sorted by ``start``.
    """
    measures = [c for c, _ in spec.measures]
    lead = [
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
    known = [*lead, *measures, "description"]
    frame = pd.DataFrame([_flatten(r, entities=True) for r in records])
    extra = [c for c in frame.columns if c not in known]
    frame = frame.reindex(columns=[*known, *extra])
    _datetimes(frame, ["published", "start", "end"])
    _strings(frame, [c for c in lead if c not in {"published", "start", "end"}])
    _numbers(frame, measures)
    return frame.sort_values(["start", "published"], kind="stable").reset_index(
        drop=True
    )


# IIP fields left out: the base64 XML report, the earlier versions of a
# message and the pre-joined "...String" copies of the nested fields.
_UMM_SKIPPED = frozenset({"rss", "prev"})

# Leading columns of the UMM frame.
_UMM_LEAD = (
    "message_id",
    "message_type",
    "report_type",
    "unavailability_type",
    "status",
    "submitted",
    "published",
    "start",
    "end",
    "duration",
    "reporting_entity_name",
    "reporting_entity_code",
    "reporting_entity_type",
    "market_participant_name",
    "market_participant_code",
    "asset_name",
    "asset_code",
    "direction",
    "balancing_zone_name",
    "balancing_zone_code",
    "unavailable_capacity",
    "unavailable_unit",
    "available_capacity",
    "available_unit",
    "technical_capacity",
    "technical_unit",
    "unavailability_reason",
    "remarks",
)


def _flatten_umm(row: Mapping[str, Any]) -> dict[str, Any]:
    """
    Flatten one urgent market message.

    The ``message`` block is merged without a prefix (``message_id``,
    ``message_type``, ``report_type``, ``unavailability_type``); other nested
    blocks get their field name as prefix (``asset_name``,
    ``unavailable_capacity``). ``from`` and ``to`` become ``start`` and
    ``end``.

    Args:
        row (Mapping[str, Any]): The record.

    Returns:
        dict[str, Any]: The flat record.
    """
    out: dict[str, Any] = {}
    for key, value in row.items():
        if key in _UMM_SKIPPED or key.endswith("String"):
            continue
        name = {"from": "start", "to": "end"}.get(key, snake(key))
        if isinstance(value, dict):
            prefix = "" if key == "message" else f"{name}_"
            for sub, inner in value.items():
                out[f"{prefix}{snake(sub)}"] = inner
        elif isinstance(value, list):
            out[name] = _join(value)
        else:
            out[name] = value
    return out


def _umm_frame(records: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """
    Build the frame of urgent market messages.

    Args:
        records (Sequence[Mapping[str, Any]]): The ``data`` records.

    Returns:
        pd.DataFrame: One row per message version, sorted by ``published``.
    """
    frame = pd.DataFrame([_flatten_umm(r) for r in records])
    extra = [c for c in frame.columns if c not in _UMM_LEAD]
    frame = frame.reindex(columns=[*_UMM_LEAD, *extra])
    _datetimes(frame, ["submitted", "published", "start", "end"])
    _numbers(frame, [c for c, _ in DATASETS["umm"].measures])
    return frame.sort_values(["published", "message_id"], kind="stable").reset_index(
        drop=True
    )


# --------------------------------------------------------------------------- #
# Listing
# --------------------------------------------------------------------------- #
def _listing_companies(payload: object) -> list[dict[str, Any]]:
    """
    Extract the company records of an ``/api/about?show=listing`` answer.

    The listing groups companies by operator type (``{"SSO": [...]}`` on
    AGSI+, ``{"LSO": [...]}`` on ALSI); a bare list is accepted too.

    Args:
        payload (object): The decoded answer.

    Returns:
        list[dict[str, Any]]: The company records.

    Raises:
        RuntimeError: If the answer has neither shape.
    """
    if isinstance(payload, list):
        groups: list[Any] = [payload]
    elif isinstance(payload, dict):
        groups = [v for v in payload.values() if isinstance(v, list)]
    else:
        msg = f"Unexpected listing answer: {str(payload)[:200]}"
        raise RuntimeError(msg)  # ruff: ignore[type-check-without-type-error] - a bad payload, not a bad argument
    return [c for group in groups for c in group if isinstance(c, dict)]


# --------------------------------------------------------------------------- #
# Key and errors
# --------------------------------------------------------------------------- #
def _env_key() -> str | None:
    """
    Read the API key from the environment.

    Returns:
        str | None: ``GIE_API_KEY``, else ``GIE_APIKEY``, trimmed; ``None``
        when neither is set.
    """
    for name in _KEY_ENVS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


def _as_int(value: object) -> int:
    """
    Read a page count that may arrive as a number, as text or not at all.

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
    Return how long to wait before retrying a 429, or ``None`` not to retry.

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


def _error_text(resp: requests.Response) -> str:
    """
    Extract a short message from a failed HTTP answer.

    Args:
        resp (requests.Response): The failed answer.

    Returns:
        str: The message.
    """
    try:
        body = resp.json()
    except ValueError:
        return resp.text.strip()[:200] or resp.reason or "no details"
    if isinstance(body, dict) and (body.get("message") or body.get("error")):
        return _payload_error(body)
    return str(body)[:200]


def _payload_error(payload: Mapping[str, Any]) -> str:
    """
    Describe the error of an API answer.

    GIE reports a bad key with HTTP 200 and ``{"error": "access denied",
    "message": "Invalid or missing API key"}``.

    Args:
        payload (Mapping[str, Any]): The decoded answer.

    Returns:
        str: ``<error>: <message>``, with a hint when the key is the problem.
    """
    parts = [str(payload[k]) for k in ("error", "message") if payload.get(k)]
    text = ": ".join(dict.fromkeys(parts))[:300]
    if "key" in text.lower():
        text += f" (check {KEY_ENV}; register for a free key at {_REGISTER_URL})"
    return text


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class GIE:
    """
    Client for GIE's AGSI+ (gas storage), ALSI (LNG) and IIP (UMM) APIs.

    One instance lists the companies and facilities of each platform and pulls
    time series, unavailability reports and urgent market messages into
    DataFrames, paging for you. The key, retries, throttling and on-disk
    caching are handled internally.

    Args:
        api_key (str | None): Your GIE API key (free, from registration at
            agsi.gie.eu or alsi.gie.eu). Defaults to the ``GIE_API_KEY``
            environment variable, then ``GIE_APIKEY``; an explicit ``""``
            means no key. It is sent only in the ``x-key`` header, never
            logged, never part of a cache file and masked in error messages.
            Calls raise :class:`ValueError` when no key is set.
        cache_dir (str | Path | None): Directory for cached JSON answers.
            Defaults to :data:`DEFAULT_CACHE_DIR`, i.e. ``~/.cache/pygie``
            (resolved when the client is built). ``None`` (or ``""``) disables
            on-disk caching.
        cache_ttl_hours (float): How long a cached answer stays fresh. GIE
            publishes once a day (19:30 CET, with a second pass at 23:00), so
            the 12-hour default rarely serves stale data.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Client-side rate for network
            requests (cache hits never wait). GIE allows 60 calls a minute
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
            used as passed (the key is added per request, not to the session).
    """

    def __init__(
        self,
        api_key: str | None = None,
        cache_dir: CacheDir = DEFAULT_CACHE_DIR,
        cache_ttl_hours: float = 12.0,
        timeout: float = 60.0,
        requests_per_second: float | None = _REQUESTS_PER_SECOND,
        max_retries: int = 4,
        session: requests.Session | None = None,
    ) -> None:
        """
        Initialise the client; performs no network access.

        Args:
            api_key (str | None): API key; ``GIE_API_KEY`` (then
                ``GIE_APIKEY``) when ``None``.
            cache_dir (str | Path | None): Where to cache answers; omit it (or
                pass :data:`DEFAULT_CACHE_DIR`) for the default, ``None`` to
                disable disk caching.
            cache_ttl_hours (float): Freshness window for cached answers.
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Network-request rate; at
                most :data:`RATE_LIMIT`, ``None`` for the limit's rate. A
                faster rate makes wrapkit's throttle raise
                :class:`RateLimitError`.
            max_retries (int): Retries for 429/5xx answers and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        key = api_key.strip() if api_key is not None else _env_key()
        self._api_key = key or None
        # The key travels in a header only; should any log line or error
        # message ever quote it, it is masked.
        _REDACT.register(self._api_key)
        self.cache_dir = resolve_cache_dir(cache_dir, _PACKAGE)
        self._cache = DiskCache(self.cache_dir, cache_ttl_hours * 3600.0, logger=_log)
        self.timeout = timeout
        # 429s are handled in _request (GIE blocks for 60 s, which wrapkit's
        # back-off would not wait out); wrapkit retries the 5xx answers.
        self._max_retries = max_retries
        self._policy = RetryPolicy(
            max_retries=max_retries, statuses=frozenset({500, 502, 503, 504})
        )
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = _USER_AGENT
        self.session = session
        self._throttle = Throttle(
            requests_per_second, _log, limit=RATE_LIMIT, key=_THROTTLE_KEY
        )
        # Per-process memo of the company listings, by platform.
        self._listings: dict[str, list[dict[str, Any]]] = {}

    def __repr__(self) -> str:
        """
        Describe the client without revealing the key.

        Returns:
            str: ``GIE(cache_dir=..., api_key=set|unset)``.
        """
        key = "set" if self._api_key else "unset"
        return f"GIE(cache_dir={self.cache_dir!r}, api_key={key})"

    # ------------------------------------------------------------------ #
    # HTTP + cache
    # ------------------------------------------------------------------ #
    def _key(self) -> str:
        """
        Return the API key, or explain how to set one.

        Returns:
            str: The key.

        Raises:
            ValueError: If no key is configured.
        """
        if not self._api_key:
            msg = (
                f"No GIE API key: pass api_key=... or set the {KEY_ENV} "
                f"environment variable. Register for a free key at {_REGISTER_URL}."
            )
            raise ValueError(msg)
        return self._api_key

    def _request(
        self, platform: str, path: str = "", params: Sequence[tuple[str, str]] = ()
    ) -> Any:  # ruff: ignore[any-type] - decoded JSON of any shape
        """
        Perform one GET against a platform's API and return the decoded JSON.

        Serves a fresh cached answer when one exists; otherwise calls the API
        with the key in the ``x-key`` header (retrying 429/5xx answers and
        dropped connections, every attempt through the throttle), turns an error into a short, key-free message
        and caches the answer.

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
        key = self._key()
        url = f"{BASE_URLS[platform]}/{path}" if path else BASE_URLS[platform]
        label = f"{platform}/api/{path}".rstrip("/")
        hit, payload = self._cache.get(url, params)
        if hit:
            return payload
        _log.debug("GET %s %s", label, loggable(params, ()))
        for attempt in range(1, self._max_retries + 2):
            try:
                resp = get_with_retries(
                    self.session,
                    url,
                    policy=self._policy,
                    throttle=self._throttle,
                    logger=_log,
                    label=label,
                    params=list(params),
                    headers={_KEY_HEADER: key},
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                # The context is dropped: the redacted text is all that leaves.
                msg = _REDACT.redact(f"GIE request to {label} failed: {exc}")
                raise RuntimeError(msg) from None
            wait = _block_wait(resp)
            if wait is None or attempt > self._max_retries:
                break
            _log.warning(
                "GIE answered %s with 429 (rate limit); retrying in %.0fs "
                "(attempt %d/%d)",
                label,
                wait,
                attempt + 1,
                self._max_retries + 1,
            )
            time.sleep(wait)
        if resp.status_code >= 400:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            msg = _REDACT.redact(
                f"GIE API error (HTTP {resp.status_code}) for {label}: {_error_text(resp)}"
            )
            raise RuntimeError(msg)
        try:
            payload = resp.json()
        except ValueError:
            msg = _REDACT.redact(
                f"GIE API answered {label} with something other than JSON: "
                f"{resp.text.strip()[:200]}"
            )
            raise RuntimeError(msg) from None
        if isinstance(payload, dict) and payload.get("error"):
            msg = _REDACT.redact(
                f"GIE API error for {label}: {_payload_error(payload)}"
            )
            raise RuntimeError(msg)
        self._cache.put(url, params, payload)
        return payload

    def _pages(
        self, platform: str, path: str, params: Sequence[tuple[str, str]]
    ) -> list[dict[str, Any]]:
        """
        Fetch every page of a query and return the ``data`` records.

        Args:
            platform (str): ``agsi``, ``alsi`` or ``iip``.
            path (str): Path below the API root.
            params (Sequence[tuple[str, str]]): Query parameters without
                ``page`` and ``size``.

        Returns:
            list[dict[str, Any]]: The records of all pages, in API order.

        Raises:
            RuntimeError: If an answer is not a data envelope.
        """
        records: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            payload = self._request(
                platform,
                path,
                [*params, ("page", str(page)), ("size", str(_PAGE_SIZE))],
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, list):
                msg = f"Unexpected answer from {platform}/api/{path}: {str(payload)[:200]}"
                raise RuntimeError(msg)  # ruff: ignore[type-check-without-type-error] - a bad payload, not a bad argument
            records.extend(r for r in data if isinstance(r, dict))
            last = _as_int(payload.get("last_page"))
            _log.debug(
                "%s/api/%s: page %d of %d (%d records so far)",
                platform,
                path,
                page,
                last,
                len(records),
            )
            if page >= last or not data:
                return records
        _log.warning("Stopped after %d pages of %s/api/%s", _MAX_PAGES, platform, path)
        return records

    # ------------------------------------------------------------------ #
    # Reference listings
    # ------------------------------------------------------------------ #
    @staticmethod
    def datasets() -> pd.DataFrame:
        """
        List the datasets this package knows by name.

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
        Return a platform's company listing, fetched once per client.

        Args:
            platform (str): ``agsi`` or ``alsi``.

        Returns:
            list[dict[str, Any]]: The company records, facilities nested.
        """
        if platform not in self._listings:
            payload = self._request(platform, "about", [("show", "listing")])
            self._listings[platform] = _listing_companies(payload)
        return self._listings[platform]

    def companies(
        self, dataset: str = "storage", country: str | Iterable[str] | None = None
    ) -> pd.DataFrame:
        """
        List the storage (SSO) or LNG (LSO) operators reporting to GIE.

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
        List the storage facilities (AGSI+) or LNG terminals (ALSI).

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
        Work out which entities a time-series call asks for.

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
        Complete a company or facility with its country (and company).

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
            for _, r in table.iterrows()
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
        Expand to every country, company or facility of the listing.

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
            for _, row in keys.iterrows()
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
    def _series(
        self,
        key: str,
        country: str | Iterable[str] | None,
        company: str | None,
        facility: str | None,
        start: str | dt.date | None,
        end: str | dt.date | None,
        *,
        region: str | None,
        level: str | None,
        tidy: bool,
        as_polars: bool,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch the daily time series of one or several entities.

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

        Returns:
            pd.DataFrame | pl.DataFrame: The series.
        """
        spec = DATASETS[key]
        first, last = _day_bounds(start, end)
        dates = _date_params(first, last, ("from", "to"))
        records: list[dict[str, Any]] = []
        for target in self._targets(
            spec.platform, region, country, company, facility, level
        ):
            rows = self._pages(spec.platform, "", [*target.params(), *dates])
            records.extend(_report_records(rows, target, first, last))
            _log.debug("%s %s: %d records", key, target.label(), len(rows))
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
        Daily gas storage inventories from AGSI+ (end of each gas day).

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
        country. A ``country`` given but empty (``[]``) is an error, not the
        EU aggregate.

        Both date bounds are inclusive periods: ``2024``, ``2024-Q2``,
        ``2024-06`` or a day; no ``start`` means from the first report
        (2011 at the earliest). Paging is handled for you.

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
        Daily LNG terminal inventories and send-out from ALSI.

        LNG in the tanks at the end of the gas day (``inventory_lng`` in
        1000 m3 of LNG, ``inventory_gwh`` in GWh), send-out (GWh/d), the
        declared total maximum inventory (``dtmi_*``) and reference send-out
        (``dtrs``), and contracted, available and covered capacity, with the
        ``status`` flag.

        The entity is chosen as in :meth:`storage`; ALSI also has the ``ai``
        ("additional information") aggregate, which holds Spain's virtual
        balancing LNG tank (TVB): commercial data, whereas the individual
        Spanish terminals report physical data, so the two need not add up.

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
        Planned and unplanned unavailability reports of storage or LNG.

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
        Urgent market messages from GIE's Inside Information Platform (IIP).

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
        Fetch any dataset of :data:`DATASETS` by key, as pandas.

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
        Fetch with :meth:`get_data` and write the result.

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
        Fetch with :meth:`get_data` and write a CSV.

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
        Fetch with :meth:`get_data` and write an Excel workbook (sheet ``data``).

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
        Fetch with :meth:`get_data` and write a Parquet file.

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
        Fetch with :meth:`get_data` and write JSON records (ISO dates).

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
        Return the identifying and the compared columns of an extract.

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
        Fetch only the rows missing from an already-extracted time series.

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
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Incrementally update a long CSV of storage or LNG series.

        On the first run the full extract is written. Later runs re-fetch only
        from ``lookback_days`` before the last stored gas day (operators turn
        estimates into confirmed values and correct recent days), then upsert
        on gas day and entity: new rows are appended and changed values
        overwrite stale ones; stored history is kept.

        Args:
            path (str | Path): CSV to create or update in place.
            dataset (str): ``storage`` or ``lng``.
            lookback_days (int): Days re-fetched before the last stored day.
            **kwargs (Any): Further :meth:`get_data` arguments (``country``,
                ``company``, ``facility``, ``region``, ``level``, ``tidy``).
                An explicit ``start`` overrides the look-back.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when the file
            was already up to date.
        """
        path = Path(path)
        spec = _series_spec(dataset)
        tidy = bool(kwargs.get("tidy"))
        keys, values = self._key_value(spec, tidy=tidy)
        options = dict(kwargs)
        if "start" not in options and path.exists() and path.stat().st_size:
            dates = pd.read_csv(path, usecols=["date"], dtype=str)["date"].dropna()
            if not dates.empty:
                last = pd.to_datetime(dates, format="ISO8601").max()
                options["start"] = (last - pd.Timedelta(days=lookback_days)).date()
        fresh = self.get_data(spec.key, **options)
        prior = read_existing(path, fresh, _numeric(values))
        if prior.empty:
            write_frame(fresh, path, "csv")
            _log.info("Created %s with %d rows", path, len(fresh))
            return fresh
        delta = select_new(fresh, prior, keys, values)
        if delta.empty:
            _log.info("%s is already up to date", path)
            return delta
        # Both shapes sort by entity (and variable) first, then by gas day.
        combined = upsert(prior, fresh, keys, [*keys[1:], "date"])
        write_frame(combined, path, "csv")
        _log.info(
            "Upserted %d new/revised rows into %s (%d rows total)",
            len(delta),
            path,
            len(combined),
        )
        return delta


def _platform_name(platform: str) -> str:
    """
    Return the dataset spelling of a platform key.

    Args:
        platform (str): ``agsi`` or ``alsi``.

    Returns:
        str: ``storage`` or ``lng``.
    """
    return "lng" if platform == "alsi" else "storage"


def _where(country: str | None, company: str | None) -> str:
    """
    Describe the restriction of a failed listing lookup.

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
    Return the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: All of them except the text ``unit`` and ``status``.
    """
    return [c for c in values if c not in {"unit", "status"}]


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy",)

# CLI arguments kept as typed: python-fire would read an EIC such as
# ``21X-BE-A-A0A0A-Y`` as an expression and ``ES,FR`` as a tuple. Several
# values are separated by ``;``.
_RAW_TEXT_ARGS = (
    "dataset",
    "country",
    "company",
    "facility",
    "region",
    "level",
    "kind",
    "end_flag",
    "reporting_entity",
    "reporting_entity_type",
    "market_participant",
    "asset",
    "balancing_zone",
    "direction",
    "status",
    "message",
    "report_type",
    "published",
)


def _split(value: str | None) -> list[str] | None:
    """
    Split a CLI multi-value argument on ``;``.

    Args:
        value (str | None): The raw argument.

    Returns:
        list[str] | None: The trimmed values, or ``None`` when not given.
    """
    if value is None:
        return None
    return [v.strip() for v in str(value).split(";") if v.strip()]


class _Cli:
    """
    Command-line facade over :class:`GIE`, exposed through python-fire.

    Each method becomes a subcommand. Tables are returned as text; with
    ``--out`` the result is written instead (the suffix picks CSV, Excel,
    Parquet or JSON) and a bare filename goes into ``outputs/``. Several
    countries are separated by ``;``.

    The constructor's parameters become global flags, accepted with any
    command: ``--log-level`` and ``--log-file``. The API key is read from the
    ``GIE_API_KEY`` environment variable, never from a flag, so it stays out
    of the shell history.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        Set up CLI logging and a default :class:`GIE` client.

        Tests replace ``_gie`` with a client fed by a fake API.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default, quiet) or ``ERROR``. Log lines go to
                stderr, so command output on stdout stays clean.
            log_file (str | None): Append a full DEBUG log with timestamps to
                this file. A bare filename is written into ``outputs/``.
        """
        configure_logging(
            _log,
            log_level,
            resolve_out(log_file) if log_file else None,
            flag=_CLI_HANDLER_FLAG,
        )
        self._gie = GIE()

    @staticmethod
    def _show(frame: pd.DataFrame, out: str | None) -> str:
        """
        Render a frame as text, or write it to ``out``.

        Args:
            frame (pd.DataFrame): The result.
            out (str | None): Destination; the suffix picks the format.

        Returns:
            str: The table, or a status line naming the file written.
        """
        if out:
            written = write_frame(frame, resolve_out(out))
            _log.info("Wrote %d rows to %s", len(frame), written)
            return f"Wrote {len(frame):,} rows -> {written}"
        return frame.to_string(index=False)

    def datasets(self) -> str:
        """
        List the datasets this package knows by name.

        Returns:
            str: The table rendered as text.
        """
        return self._gie.datasets().to_string(index=False)

    def companies(
        self,
        dataset: str = "storage",
        country: str | None = None,
        out: str | None = None,
    ) -> str:
        """
        List the storage (SSO) or LNG (LSO) operators.

        Args:
            dataset (str): ``storage`` or ``lng``.
            country (str | None): Country codes, separated by ``;``.
            out (str | None): Write here instead of printing.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        return self._show(self._gie.companies(dataset, _split(country)), out)

    def facilities(
        self,
        dataset: str = "storage",
        country: str | None = None,
        company: str | None = None,
        out: str | None = None,
    ) -> str:
        """
        List the storage facilities or LNG terminals.

        Args:
            dataset (str): ``storage`` or ``lng``.
            country (str | None): Country codes, separated by ``;``.
            company (str | None): Company EIC.
            out (str | None): Write here instead of printing.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        return self._show(self._gie.facilities(dataset, _split(country), company), out)

    def storage(
        self,
        country: str | None = None,
        company: str | None = None,
        facility: str | None = None,
        start: str | None = None,
        end: str | None = None,
        region: str | None = None,
        level: str | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Daily AGSI+ gas storage series.

        Args:
            country (str | None): Country codes, separated by ``;``.
            company (str | None): Company EIC.
            facility (str | None): Facility EIC.
            start (str | None): First gas day (a period).
            end (str | None): Last gas day (a period).
            region (str | None): ``eu`` or ``ne`` aggregate instead.
            level (str | None): ``country``, ``company`` or ``facility``.
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        frame = self._gie.storage(
            _split(country),
            company,
            facility,
            as_text(start),
            as_text(end),
            region=region,
            level=level,
            tidy=tidy,
        )
        return self._show(frame, out)

    def lng(
        self,
        country: str | None = None,
        company: str | None = None,
        facility: str | None = None,
        start: str | None = None,
        end: str | None = None,
        region: str | None = None,
        level: str | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Daily ALSI LNG terminal series.

        Args:
            country (str | None): Country codes, separated by ``;``.
            company (str | None): Company EIC.
            facility (str | None): Terminal EIC.
            start (str | None): First gas day (a period).
            end (str | None): Last gas day (a period).
            region (str | None): ``eu``, ``ne`` or ``ai`` aggregate instead.
            level (str | None): ``country``, ``company`` or ``facility``.
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        frame = self._gie.lng(
            _split(country),
            company,
            facility,
            as_text(start),
            as_text(end),
            region=region,
            level=level,
            tidy=tidy,
        )
        return self._show(frame, out)

    def unavailability(
        self,
        dataset: str = "storage",
        country: str | None = None,
        company: str | None = None,
        facility: str | None = None,
        start: str | None = None,
        end: str | None = None,
        kind: str | None = None,
        end_flag: str | None = None,
        out: str | None = None,
    ) -> str:
        """
        Planned and unplanned storage or LNG unavailability reports.

        Args:
            dataset (str): ``storage`` or ``lng``.
            country (str | None): Country codes, separated by ``;``.
            company (str | None): Company EIC.
            facility (str | None): Facility EIC.
            start (str | None): Start filter (a period).
            end (str | None): End filter (a period).
            kind (str | None): ``planned`` or ``unplanned``.
            end_flag (str | None): ``confirmed`` or ``estimate``.
            out (str | None): Write here instead of printing.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        frame = self._gie.unavailability(
            dataset,
            _split(country),
            company,
            facility,
            as_text(start),
            as_text(end),
            kind=kind,
            end_flag=end_flag,
        )
        return self._show(frame, out)

    def umm(
        self,
        start: str | None = None,
        end: str | None = None,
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
        out: str | None = None,
    ) -> str:
        """
        Urgent market messages from the IIP.

        Args:
            start (str | None): UMMs from this day.
            end (str | None): UMMs to this day.
            reporting_entity (str | None): Reporting entity name or EIC.
            reporting_entity_type (str | None): ``SSO``, ``LSO`` or ``TSO``.
            market_participant (str | None): Market participant name or EIC.
            asset (str | None): Asset name or EIC.
            balancing_zone (str | None): Balancing zone name or code.
            direction (str | None): ``entry`` or ``exit``.
            status (str | None): ``active``, ``inactive`` or ``dismissed``.
            message (str | None): Message id, event or unavailability type.
            report_type (str | None): ``gas`` or ``other``.
            published (str | None): Publication date, possibly partial.
            out (str | None): Write here instead of printing.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        frame = self._gie.umm(
            as_text(start),
            as_text(end),
            reporting_entity=reporting_entity,
            reporting_entity_type=reporting_entity_type,
            market_participant=market_participant,
            asset=asset,
            balancing_zone=balancing_zone,
            direction=direction,
            status=status,
            message=message,
            report_type=report_type,
            published=as_text(published),
        )
        return self._show(frame, out)

    def update_csv(
        self,
        path: str,
        dataset: str,
        country: str | None = None,
        company: str | None = None,
        facility: str | None = None,
        region: str | None = None,
        level: str | None = None,
        start: str | None = None,
        lookback_days: int = 30,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Incrementally update a long CSV and report the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            dataset (str): ``storage`` or ``lng``.
            country (str | None): Country codes, separated by ``;``.
            company (str | None): Company EIC.
            facility (str | None): Facility EIC.
            region (str | None): Aggregate instead (``eu``, ``ne``, ``ai``).
            level (str | None): ``country``, ``company`` or ``facility``.
            start (str | None): First gas day on the initial run.
            lookback_days (int): Days re-fetched before the last stored day.
            tidy (bool): Keep the CSV in the tidy long shape.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = resolve_out(path)
        kwargs: dict[str, Any] = {
            "country": _split(country),
            "company": company,
            "facility": facility,
            "region": region,
            "level": level,
            "tidy": tidy,
        }
        if start and not Path(path).exists():
            kwargs["start"] = as_text(start)
        changed = self._gie.update_csv(
            path, dataset, lookback_days=lookback_days, **kwargs
        )
        return f"Wrote {len(changed):,} new/revised rows -> {path}"


# Fire stores parse functions on the methods themselves; registering them here
# means fire.Fire(_Cli, ...) behaves the same in tests as through main().
set_parse_fns(_Cli, dict.fromkeys(_RAW_TEXT_ARGS, str))


def main() -> None:
    """
    Run the Fire-generated command-line interface.

    An expected error (missing key, bad argument or date, API error) prints a
    concise ``Error: ...`` message on stderr, with the key masked, and exits
    with code 1 (a :class:`SystemExit`); the traceback goes to the log.
    """
    run(
        _Cli,
        name="gie-api",
        logger=_log,
        expected=(ValueError, RuntimeError, requests.RequestException),
        bool_flags=_BOOL_FLAGS,
    )


if __name__ == "__main__":
    main()
