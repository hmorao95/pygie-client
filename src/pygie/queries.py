"""
This module checks the arguments callers give and builds GIE's query parameters.

Countries and their filters, day bounds, choices and the target of a
request (:class:`_Target`). No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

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


def _day_bounds(
    start: str | dt.date | None, end: str | dt.date | None
) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """
    This function turns inclusive period bounds into the first and last gas day.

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
