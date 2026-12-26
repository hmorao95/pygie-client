"""
This module builds the frames the client returns from GIE's answers.

Series and report frames, the tidy shape, unavailability and UMM frames and
the company listing. No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING, Any  # For type hints

import pandas as pd  # For building the DataFrames

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.frames import snake, tidy_frame  # For snake-case names and the tidy shape

from pygie.datasets import DATASETS  # For the UMM dataset spec

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Iterable, Mapping, Sequence  # For argument types

    from pygie.datasets import Dataset  # For the dataset spec type
    from pygie.queries import _Target  # For the query target type


# The columns identifying the entity a time-series row describes.
_ENTITY = ("region", "country", "company", "facility")

# Columns of the time-series frames, before and after the measures.
_LEAD = ("date", *_ENTITY, "name", "facility_type", "status")
_TRAIL = ("info", "updated_at")

# Columns of the tidy shape.
_TIDY = ("date", *_ENTITY, "name", "variable", "value", "unit")

# Source fields dropped from the time series: ``code`` repeats the entity,
# ``url`` is the web path and ``children`` only appears in the tree view.
_DROPPED = frozenset({"code", "url", "children", "gas_day_start", "type"})


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _text(value: object) -> str | None:
    """
    This function renders one cell of a nested list or entity as text.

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
    This function joins a list field (such as ``info``) into one ``; ``-separated cell.

    Args:
        values (Sequence[object]): The list.

    Returns:
        str | None: The joined text, or ``None`` for an empty list.
    """
    texts = [t for t in map(_text, values) if t]
    return "; ".join(texts) or None


def _code(value: object) -> str | None:
    """
    This function returns the identifying code of an entity cell.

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
    This function flattens one API record into snake_case columns.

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
    This function parses text numbers in place; ``"-"`` and other non-numbers become NaN.

    Args:
        frame (pd.DataFrame): The frame, changed in place.
        columns (Iterable[str]): Columns to parse (missing ones are skipped).
    """
    for col in columns:
        if col in frame.columns:
            frame[col] = pd.to_numeric(frame[col], errors="coerce").astype("float64")


def _datetimes(frame: pd.DataFrame, columns: Iterable[str]) -> None:
    """
    This function parses ISO date-time text in place; unreadable values become ``NaT``.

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
    This function casts columns to the ``string`` dtype in place.

    Args:
        frame (pd.DataFrame): The frame, changed in place.
        columns (Iterable[str]): Columns to cast (missing ones are skipped).
    """
    for col in columns:
        if col in frame.columns:
            frame[col] = frame[col].astype("string")


def _series_frame(records: Sequence[Mapping[str, Any]], spec: Dataset) -> pd.DataFrame:
    """
    This function builds the wide frame of a daily time series.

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
    This function flattens the records of one entity, tags them and keeps the asked-for days.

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
    This function melts a wide time series to the tidy long shape.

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
    This function builds the frame of unavailability reports.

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
    This function flattens one urgent market message.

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
    This function builds the frame of urgent market messages.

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
    This function extracts the company records of an ``/api/about?show=listing`` answer.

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
