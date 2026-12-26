"""
This module checks the arguments callers give and builds GIE's query parameters.

Countries and their filters, day bounds, choices and the target of a
request (:class:`_Target`). No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For recognising dates that can be read in two ways
from collections.abc import Iterable  # For telling one filter value from several
from dataclasses import dataclass  # For the immutable query target
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For the day bound timestamps

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.frames import period_end, period_start  # For the period bounds of a day

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt  # For date types
    from collections.abc import Sequence  # For the choices type

# A day in figures with the year last. pandas reads the month first when it can:
# 01/11/2026 is 11 January to it, and 30/11/2026 is 30 November.
# Text may stand before it (Sun 01/11/2026) and blanks between the figures.
_YEAR_LAST = re.compile(r"(?<![\d/.-])(\d{1,2})[\s/.-]+(\d{1,2})[\s/.-]+(\d{4})(?!\d)")
_MONTHS = 12


# --------------------------------------------------------------------------- #
# Parameters
# --------------------------------------------------------------------------- #
def _as_list(values: object) -> list[str]:
    """
    This function normalises a filter value to a list of non-empty strings.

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
    This function normalises country codes: upper case, duplicates dropped, order kept.

    Args:
        values (object): One code or several (``"ES"``, ``["es", "FR"]``).

    Returns:
        list[str]: The codes.
    """
    return list(dict.fromkeys(v.upper() for v in _as_list(values)))


def _country_filter(values: object) -> list[str]:
    """
    This function normalises the country filter of a data call, refusing an empty one.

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


def _unclear(text: str) -> bool:
    """
    This function tells whether a date can be read in more than one way.

    Args:
        text (str): The date as given.

    Returns:
        bool: ``True`` when day and month could change places (``01/11/2026``,
        but not ``30/11/2026`` or ``11/11/2026``) and when no year of four
        digits is given (``01/11/26``, ``1 Dec``).
    """
    if day := _YEAR_LAST.search(text):
        first, second = int(day[1]), int(day[2])
        return first != second and max(first, second) <= _MONTHS
    return bool(re.search(r"\d", text)) and not re.search(r"\d{4}", text)


def _iso_day(day: re.Match[str]) -> str:
    """
    This function writes a day with its year last in ISO form.

    Args:
        day (re.Match[str]): The day as :data:`_YEAR_LAST` finds it, with one
            reading (see :func:`_unclear`).

    Returns:
        str: ``2026-11-30`` for ``30/11/2026`` and for ``11/30/2026``.
    """
    first, second = int(day[1]), int(day[2])
    if first > _MONTHS:
        first, second = second, first
    return f"{day[3]}-{first:02d}-{second:02d}"


def _bound_text(value: object, name: str) -> str:
    """
    This function returns a date bound as text, refusing one that can be misread.

    A number with decimals is refused too: ``2024.10`` is the number 2024.1,
    which would be January. A day with its year last is put in ISO form here,
    so that nothing else has to find out which figure is the month.

    Args:
        value (object): The bound: text, a date or a whole number (``2024``).
        name (str): ``start`` or ``end``, for the message.

    Returns:
        str: The text.

    Raises:
        ValueError: If the bound has more than one reading.
    """
    text = str(value).strip()
    if text != "nan" and (isinstance(value, float) or _unclear(text)):
        msg = (
            f"{name}={value!r} can be read in more than one way: write a day as "
            "2026-11-01 and a month as 2026-11, as text."
        )
        raise ValueError(msg)
    return _YEAR_LAST.sub(_iso_day, text)


def _day_bounds(
    start: str | dt.date | None, end: str | dt.date | None
) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """
    This function turns inclusive period bounds into the first and last gas day.

    A bound is a period: ``2024``, ``2024-Q2``, ``2024-06`` or a day. ``start``
    is the period's first day; ``end`` covers its whole period, so
    ``end="2024"`` is 2024-12-31. A day with one reading only may be written in
    another way (``30/11/2026``); one with two (``01/11/2026``) is refused.

    Args:
        start (str | dt.date | None): Inclusive lower bound.
        end (str | dt.date | None): Inclusive upper bound.

    Returns:
        tuple[pd.Timestamp | None, pd.Timestamp | None]: The first and last
        day, both inclusive and at midnight.

    Raises:
        ValueError: If a bound cannot be parsed or has more than one reading, or
            ``start`` is after ``end``.
    """
    first = (
        period_start(_bound_text(start, "start")).normalize()
        if start is not None
        else None
    )
    last = None
    if end is not None:
        text = _bound_text(end, "end")
        # A year, quarter or month ends the day before the next one starts; a
        # day (or timestamp) parses to itself and is included. Whole days are
        # compared, since "today" is read from the clock twice.
        last = period_end(text).normalize()
        if last > period_start(text).normalize():
            last -= pd.Timedelta(days=1)
    if first is not None and last is not None and first > last:
        msg = f"start ({start}) is after end ({end})."
        raise ValueError(msg)
    return first, last


def _date_params(
    first: pd.Timestamp | None, last: pd.Timestamp | None, names: tuple[str, str]
) -> list[tuple[str, str]]:
    """
    This function renders day bounds as query parameters.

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
    This function checks an optional argument against its allowed values (case-insensitive).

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
    This class describes one entity whose time series is requested.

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
        This method returns the query parameters selecting this entity.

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
        This method returns a short name for log lines.

        Returns:
            str: The set fields joined by ``/``.
        """
        parts = (self.region, self.country, self.company, self.facility)
        return "/".join(p for p in parts if p)
