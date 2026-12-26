"""
This module works out what an update of a stored CSV has to fetch, and checks its columns.

The first gas day to ask for per entity, how far back to read, and whether the
stored columns are those of the call. No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from dataclasses import dataclass  # For the record of what a file holds
from typing import TYPE_CHECKING, Any  # For type hints

import pandas as pd  # For reading the stored CSV

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.incremental import SchemaChangeError  # For refusing other columns

from pygie.datasets import DATASETS  # For the measures of both series
from pygie.frames import (
    _ENTITY,  # For the entity columns
    _LEAD,  # For the columns before the measures
    _TIDY,  # For the columns of the tidy shape
    _TRAIL,  # For the columns after the measures
    _series_frame,  # For reading the values of fetched records
)
from pygie.queries import _Target  # For the entity of a stored row

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Iterable, Mapping, Sequence  # For argument types
    from pathlib import Path  # For the file paths

    from pygie.datasets import Dataset  # For the dataset spec type

# Every column the package writes, in either shape of either series.
_KNOWN = frozenset(
    {
        *_LEAD,
        *_TRAIL,
        *_TIDY,
        *(c for d in DATASETS.values() if d.is_series for c in d.units),
    }
)


@dataclass(frozen=True)
class _Held:
    """
    This class describes what a stored CSV holds of each entity.

    Attributes:
        first (pd.Timestamp): The file's first gas day.
        last (pd.Timestamp): Its last one, over all entities.
        stored (Mapping[_Target, pd.Timestamp]): Last stored day per entity.
        valued (Mapping[_Target, pd.Timestamp]): Last day with a value per
            entity. In the wide shape a day without data has a row too.
        tidy (bool): Whether the file is in the tidy shape, which drops days
            without data.
        lookback (pd.Timedelta): How far to go back before the last day.
    """

    first: pd.Timestamp
    last: pd.Timestamp
    stored: Mapping[_Target, pd.Timestamp]
    valued: Mapping[_Target, pd.Timestamp]
    tidy: bool
    lookback: pd.Timedelta

    def _back(self, last: pd.Timestamp | None) -> pd.Timestamp:
        """
        This method goes back from a day, never to before the file's first one.

        Args:
            last (pd.Timestamp | None): The day.

        Returns:
            pd.Timestamp: ``lookback`` before it; the file's first day for
            ``None``.
        """
        return self.first if last is None else max(self.first, last - self.lookback)

    def start(self, target: _Target) -> pd.Timestamp:
        """
        This method returns the first gas day to ask for.

        Args:
            target (_Target): The entity.

        Returns:
            pd.Timestamp: The look-back before its own last day with a value,
            so that days delivered late are fetched; the file's first day for
            an entity without a value in the file.
        """
        return self._back(self.valued.get(target))

    def suffices(
        self, target: _Target, records: Sequence[Mapping[str, Any]], spec: Dataset
    ) -> bool:
        """
        This method tells whether the newest records make the older ones unnecessary.

        GIE may answer days without data with a record (status ``N``). The
        whole range since the last value would then be read at every update for
        an entity that has closed or never reports. If the newest days hold no
        value that is new to the file, the older ones are left.

        Args:
            target (_Target): The entity.
            records (Sequence[Mapping[str, Any]]): The records read so far,
                the newest of those asked for.
            spec (Dataset): ``storage`` or ``lng``.

        Returns:
            bool: ``True`` if no record has a value after the entity's last one
            in the file, and they reach back over the look-back before the last
            stored day: the file's for a tidy one, where a missing day may
            just be a day without data, and the entity's own for a wide one.
        """
        frame = _series_frame(records, spec)
        last = self.last if self.tidy else self.stored.get(target)
        if frame["date"].min() > self._back(last):
            return False
        valued = frame.loc[frame[list(spec.units)].notna().any(axis=1), "date"]
        known = self.valued.get(target)
        return valued.empty or (known is not None and bool(valued.max() <= known))


def _columns(path: Path) -> list[str]:
    """
    This function returns the columns of a stored CSV.

    Args:
        path (Path): The file.

    Returns:
        list[str]: Its header; empty for a missing or zero-byte file.
    """
    if not path.exists() or not path.stat().st_size:
        return []
    return [str(c) for c in pd.read_csv(path, nrows=0).columns]


def _has_rows(path: Path) -> bool:
    """
    This function tells whether a stored CSV holds any row.

    Args:
        path (Path): The file.

    Returns:
        bool: ``False`` for a missing or zero-byte file, or a header alone.
    """
    return bool(_columns(path)) and not pd.read_csv(path, nrows=1).empty


def _held(path: Path, spec: Dataset, lookback_days: int) -> _Held | None:
    """
    This function reads which days a stored CSV holds of each entity.

    Args:
        path (Path): The file, checked by :func:`_check_shape`.
        spec (Dataset): ``storage`` or ``lng``.
        lookback_days (int): Days fetched again before the last stored one.

    Returns:
        _Held | None: ``None`` for a file that is missing or has no row.
    """
    columns = _columns(path)
    if not columns:
        return None
    tidy = "value" in columns
    measures = ["value"] if tidy else [c for c in spec.units if c in columns]
    rows = pd.read_csv(
        path,
        usecols=["date", *_ENTITY, *measures],
        dtype=str,
        keep_default_na=False,
        na_values=[""],
    ).dropna(subset=["date"])
    if rows.empty:
        return None
    rows["date"] = pd.to_datetime(rows["date"], format="ISO8601")
    return _Held(
        first=rows["date"].min(),
        last=rows["date"].max(),
        stored=_last_days(rows),
        valued=_last_days(rows[rows[measures].notna().any(axis=1)]),
        tidy=tidy,
        lookback=pd.Timedelta(days=lookback_days),
    )


def _last_days(rows: pd.DataFrame) -> dict[_Target, pd.Timestamp]:
    """
    This function returns the last gas day of each entity.

    Args:
        rows (pd.DataFrame): Stored rows, with ``date`` as a time.

    Returns:
        dict[_Target, pd.Timestamp]: The days.
    """
    lasts = rows.groupby(list(_ENTITY), dropna=False)["date"].max().reset_index()
    return {
        _Target(**{c: None if pd.isna(row[c]) else str(row[c]) for c in _ENTITY}): row[
            "date"
        ]
        for row in lasts.to_dict("records")
    }


def _check_shape(path: Path, spec: Dataset, *, tidy: bool) -> None:
    """
    This function refuses a stored CSV of another shape or dataset, before anything is fetched.

    Args:
        path (Path): The file.
        spec (Dataset): ``storage`` or ``lng``.
        tidy (bool): Whether the call asks for the tidy shape.

    Raises:
        SchemaChangeError: If the file has columns that only another shape or
            dataset has, or lacks one that identifies a row.
    """
    columns = _columns(path)
    if not columns:
        return
    own = {*_TIDY} if tidy else {*_LEAD, *spec.units, *_TRAIL}
    keys = ["date", *_ENTITY, *(["variable", "value"] if tidy else [])]
    other = [c for c in columns if c in _KNOWN - own]
    lacking = [c for c in keys if c not in columns]
    if other or lacking:
        parts = [f"has {other}" if other else "", f"lacks {lacking}" if lacking else ""]
        msg = (
            f"{path} does not hold {'tidy' if tidy else 'wide'} {spec.key} data: it "
            f"{' and '.join(p for p in parts if p)}. Use the dataset and the tidy "
            "setting that it was begun with, or another file."
        )
        raise SchemaChangeError(msg)


def _changed_fields(
    path: Path, fresh: Iterable[str], *, allow: bool
) -> tuple[list[str], list[str]]:
    """
    This function finds the fields that GIE has added or dropped since a CSV was written.

    Args:
        path (Path): The file, checked by :func:`_check_shape`.
        fresh (Iterable[str]): The columns of the rows just fetched.
        allow (bool): Whether the caller accepts other columns.

    Returns:
        tuple[list[str], list[str]]: The columns that the file does not have,
        and those that only the file has.

    Raises:
        SchemaChangeError: If the columns differ and ``allow`` is false.
    """
    columns, fetched = _columns(path), list(fresh)
    added = [c for c in fetched if c not in columns] if columns else []
    gone = [c for c in columns if c not in fetched]
    if (added or gone) and not allow:
        parts = [
            f"GIE's answer has {added}, which {path} lacks" if added else "",
            f"{path} has {gone}, which GIE's answer lacks" if gone else "",
        ]
        msg = (
            f"{'; '.join(p for p in parts if p)}. To keep the file, pass "
            "allow_schema_change=True (--allow-schema-change on the command line): "
            "a field is then empty where GIE did not send it. To have an added one "
            "for every day, delete the file and run the same call again."
        )
        raise SchemaChangeError(msg)
    return added, gone
