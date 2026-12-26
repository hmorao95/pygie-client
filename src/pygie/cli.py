"""
This module provides the command-line interface for :mod:`pygie`, built with python-fire.

The ``pygie-client`` console script and ``python -m pygie`` both run
:func:`cli`, which calls :func:`main`; each method of :class:`_Cli` is a
subcommand. The key is read from ``GIE_API_KEY``.

Command line:
    pygie-client facilities --dataset lng --country ES
    pygie-client storage --country "ES;FR" --start 2024 --out storage.csv
    pygie-client update-csv lng_es.csv lng --country ES --level facility --tidy
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For rewrapping redirected output as UTF-8
import sys  # For the standard streams
from pathlib import Path  # For the update_csv output path
from typing import TYPE_CHECKING, Any  # For type hints

import requests  # For catching request errors to report them cleanly

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.cli import (
    as_text,  # For the parser that keeps arguments as text
    resolve_out,  # For routing bare output filenames into outputs/
    run,  # For running Fire with clean error reporting
    set_parse_fns,  # For attaching the parsers to the commands
)
from wrapkit.io import write_frame  # For writing a result to a file
from wrapkit.log import configure_logging  # For the CLI's console and log-file handlers

from pygie.client import GIE, _log  # For the default client and its logger
from pygie.incremental import _has_rows  # For telling a first run

if TYPE_CHECKING:
    import pandas as pd  # For the DataFrame type

# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pygie_cli_handler"


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy", "allow_schema_change")

# CLI arguments kept as typed: python-fire would read an EIC such as
# ``21X-BE-A-A0A0A-Y`` as an expression, ``ES,FR`` as a tuple and the month
# ``2024.10`` as the number 2024.1. Several values are separated by ``;``.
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
    "start",
    "end",
)


def _split(value: str | None) -> list[str] | None:
    """
    This function splits a CLI multi-value argument on ``;``.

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
    This class is the command-line facade over :class:`GIE`, exposed through python-fire.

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
        This method sets up CLI logging and a default :class:`GIE` client.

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
        This method renders a frame as text, or writes it to ``out``.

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
        This method lists the datasets this package knows by name.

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
        This method lists the storage (SSO) or LNG (LSO) operators.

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
        This method lists the storage facilities or LNG terminals.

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
        This method fetches the daily AGSI+ gas storage series.

        Args:
            country (str | None): Country codes, separated by ``;``. ``GB`` ends
                on 30 December 2020 and ``GB*`` begins the day after.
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
        This method fetches the daily ALSI LNG terminal series.

        Args:
            country (str | None): Country codes, separated by ``;``. ``GB`` ends
                on 30 December 2020 and ``GB*`` begins the day after.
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
        This method fetches planned and unplanned storage or LNG unavailability reports.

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
        This method fetches urgent market messages from the IIP.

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
        allow_schema_change: bool = False,
    ) -> str:
        """
        This method incrementally updates a long CSV and reports the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            dataset (str): ``storage`` or ``lng``.
            country (str | None): Country codes, separated by ``;``. Since 31
                December 2020 the United Kingdom is ``GB*``.
            company (str | None): Company EIC.
            facility (str | None): Facility EIC.
            region (str | None): Aggregate instead (``eu``, ``ne``, ``ai``).
            level (str | None): ``country``, ``company`` or ``facility``.
            start (str | None): First gas day on the initial run; not used once
                the file has rows.
            lookback_days (int): Days re-fetched before the last stored day of
                each country, company or facility; no further back than the
                file's first day.
            tidy (bool): Keep the CSV in the tidy long shape.
            allow_schema_change (bool): Go on when GIE has added or dropped a
                field since the wide file was written.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = resolve_out(path)
        kwargs: dict[str, Any] = {
            "allow_schema_change": allow_schema_change,
            "country": _split(country),
            "company": company,
            "facility": facility,
            "region": region,
            "level": level,
            "tidy": tidy,
        }
        if start and not _has_rows(Path(path)):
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
    This function runs the Fire-generated command-line interface.

    An expected error (missing key, bad argument or date, API error) prints a
    concise ``Error: ...`` message on stderr, with the key masked, and exits
    with code 1 (a :class:`SystemExit`); the traceback goes to the log.
    """
    run(
        _Cli,
        name="pygie-client",
        logger=_log,
        expected=(ValueError, RuntimeError, requests.RequestException),
        bool_flags=_BOOL_FLAGS,
    )


def _utf8_pipes() -> None:
    """
    This function writes UTF-8 to stdout and stderr when they are pipes or files.

    On Windows, Python writes to a pipe or a file in the ANSI code page
    (cp1252), so text outside it piped to another program or redirected to a
    file arrives garbled. An interactive console is left alone: Python already
    writes Unicode to it. The original streams are changed, as colorama
    (imported with colorlog) wraps ``sys.stdout`` on Windows and writes through
    to them.
    """
    for stream in (sys.__stdout__, sys.__stderr__):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")


def cli() -> None:
    """
    This function runs the ``pygie-client`` console script (and ``python -m pygie``).

    The console-script wrapper passes the entry point's return value to
    ``sys.exit``; this returns ``None``, so a successful command exits 0
    after Fire has printed its output. Piped output is UTF-8.
    """
    _utf8_pipes()
    main()
