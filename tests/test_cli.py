"""This module tests pygie.cli; the network is faked throughout."""

from __future__ import annotations  # For postponed evaluation of annotations

import sys  # For the command-line arguments
from pathlib import Path  # For the temporary output paths
from typing import Any, cast  # For type hints and casts

import fire  # For driving the CLI facade
import pytest  # For fixtures, markers and raises
import requests  # For the session type in casts

from fakes import (
    ES_LNG,  # For the Spanish LNG fixture company code
    FAKE_KEY,  # For the fake key
    FR_B,  # For a French fixture facility code
    FakeGIE,  # For the fake API client
    FakeResponse,  # For canned responses
    FakeSession,  # For the fake session
    series_queries,  # For the series requests made
)
from pygie import GIE, KEY_ENV  # For the client and the key variable
from pygie import cli as cli_module  # For the CLI facade and entry points
from pygie import client as client_module  # For patching the client the CLI builds


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(client: GIE, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """This function returns the CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_module, "GIE", lambda: client)
    return cli_module._Cli


def test_cli_listings(cli: Any, tmp_path: Path) -> None:
    """This function checks that the listing commands print or write tables."""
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
            ES_LNG,
            "--out",
            "f.csv",
        ],
    )
    assert status == f"Wrote 2 rows -> {Path('outputs') / 'f.csv'}"
    assert (tmp_path / "outputs" / "f.csv").exists()


def test_cli_series(cli: Any, fake: FakeGIE, tmp_path: Path) -> None:
    """This function checks that storage and lng take ;-separated countries, EICs as text, and --tidy."""
    text = fire.Fire(
        cli, command=["storage", "--country", "ES;FR", "--start", "2024-01-12"]
    )
    assert "Spain" in text
    assert "France" in text
    status = fire.Fire(
        cli, command=["storage", "--facility", FR_B, "--tidy", "--out", "s.parquet"]
    )
    assert status.startswith("Wrote 131 rows")
    assert series_queries(fake)[-1]["facility"] == FR_B
    fire.Fire(
        cli, command=["lng", "--region", "ai", "--end", "2024", "--out", "tvb.csv"]
    )
    assert series_queries(fake)[-1] == {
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
    """This function checks that ``--country ";"`` is an error, not the EU aggregate or every country."""
    with pytest.raises(ValueError, match="holds no country code"):
        fire.Fire(cli, command=[command, "--country", ";"])
    assert fake.calls == []


def test_cli_unavailability_and_umm(cli: Any, fake: FakeGIE) -> None:
    """This function checks that the report commands pass their filters through."""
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
    """This function checks that update-csv creates, then updates from the look-back."""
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
    assert series_queries(fake)[-1]["from"] == "2024-01-05"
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
    assert series_queries(fake)[-1]["from"] == "2024-01-09"


def test_cli_start_holds_until_the_file_has_rows(cli: Any, fake: FakeGIE) -> None:
    """This function checks that --start is used for a file that has a header only."""
    command = ["update-csv", "es.csv", "storage", "--country", "ES", "--start"]
    fire.Fire(cli, command=[*command, "2025"])
    assert (Path("outputs") / "es.csv").read_text("utf-8").count("\n") == 1
    fire.Fire(cli, command=[*command, "2024-01-05"])
    assert series_queries(fake)[-1]["from"] == "2024-01-05"


def test_cli_goes_on_after_gie_adds_a_field(
    cli: Any, fake: FakeGIE, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """This function checks that the option which the error names works as it is written there."""
    command = ["pygie-client", "update-csv", "es.csv", "storage", "--country", "ES"]
    monkeypatch.setattr(sys, "argv", command)
    cli_module.main()
    fake.added = {"strategicStock": "1.5000"}
    with pytest.raises(SystemExit):
        cli_module.main()
    assert "(--allow-schema-change on the command line)" in capsys.readouterr().err
    for flag in ("--allow-schema-change", "--allow_schema_change=True"):
        fake.added |= {f"field{len(flag)}": "2.0"}
        monkeypatch.setattr(sys, "argv", [*command, flag])
        cli_module.main()
        assert "Wrote 12 new/revised rows" in capsys.readouterr().out
    header = (Path("outputs") / "es.csv").read_text("utf-8").splitlines()[0]
    assert header.endswith("strategic_stock,field21,field26")


@pytest.mark.parametrize(
    ("typed", "first", "last"),
    [
        ("2024.10", "2024-10-01", "2024-10-31"),
        ("2024.06", "2024-06-01", "2024-06-30"),
        ("2024", "2024-01-01", "2024-12-31"),
    ],
)
def test_cli_dates_are_read_as_typed(
    cli: Any, fake: FakeGIE, typed: str, first: str, last: str
) -> None:
    """This function checks that a month such as 2024.10 is not read as the number 2024.1, January."""
    fire.Fire(cli, command=["storage", "--country", "ES", "--end", typed])
    assert series_queries(fake)[-1]["to"] == last
    fire.Fire(
        cli, command=["update-csv", "e.csv", "lng", "--region", "eu", "--start", typed]
    )
    assert series_queries(fake)[-1]["from"] == first
    with pytest.raises(ValueError, match="more than one way"):
        fire.Fire(cli, command=["umm", "--start", "01/11/2026"])


def test_split() -> None:
    """This function checks that multi-value CLI arguments split on semicolons."""
    assert cli_module._split(None) is None
    assert cli_module._split("ES; FR;;") == ["ES", "FR"]


def test_main_error_exit_without_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that with no key the CLI exits 1 with a one-line hint."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["pygie-client", "storage", "--country", "ES"])
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main()
    assert excinfo.value.code == 1
    assert "Error: No GIE API key" in capsys.readouterr().err


def test_main_never_prints_the_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that a rejected key is reported on stderr and in the log file without the key."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    session = FakeSession(
        FakeResponse(
            200,
            {
                "error": "access denied",
                "message": f"Invalid or missing API key {FAKE_KEY}",
            },
        )
    )
    real = client_module.GIE
    monkeypatch.setattr(
        cli_module,
        "GIE",
        lambda: real(
            requests_per_second=None,
            session=cast("requests.Session", session),
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "pygie-client",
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
        cli_module.main()
    captured = capsys.readouterr()
    assert "Error: GIE API error for alsi/api: access denied" in captured.err
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert "Traceback" in log
    for text in (captured.out, captured.err, log):
        assert FAKE_KEY not in text
    # The key in its header, and the client's User-Agent (the fake session
    # sets none of its own).
    headers = dict(session.calls[0]["headers"])
    assert headers.pop("x-key") == FAKE_KEY
    assert "pygie-client/" in headers.pop("User-Agent")
    assert headers == {}


def test_main_runs_and_logs_to_file(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that a successful run logs its summary line to the file."""
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "pygie-client",
            "storage",
            "--country",
            "PT",
            "--log-file",
            "run.log",
            "--log-level",
            "info",
        ],
    )
    cli_module.main()
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert "storage: fetched 12 rows" in log
    assert FAKE_KEY not in log


def test_cli_entry_point_runs_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that cli() runs main(), the console script's entry point."""
    calls: list[str] = []
    monkeypatch.setattr(cli_module, "main", lambda: calls.append("main"))
    cli_module.cli()
    assert calls == ["main"]
