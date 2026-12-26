# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.4.0] - 2026-12-26

### Fixed

- `update_csv` left gaps in a file that holds several countries, companies or
  facilities. It went back `lookback_days` from the last gas day of the whole
  file, so an entity that was new to the file, reported again after a longer
  silence, or was updated by another call on the same file never got its
  earlier days. Each entity is now updated from its own last gas day with a
  value, and a new one is fetched from the file's first gas day. An ordinary
  run makes as many requests as before; a plant that has closed or never
  reports costs one request a run.
- `update_csv` no longer goes back further than the file's first gas day. A
  second, identical run used to lengthen a file shorter than the look-back
  backwards. An explicit `start` still does.
- A wide file could not be updated any more once GIE had added a field to its
  records, and the error named an option that `update_csv` did not take. It
  now does: `allow_schema_change=True`, or `--allow-schema-change` on the
  command line. The error names this and the other way on, a new file.
- `storage`, `lng` and the exports held a gas day twice when GIE published a
  day while a series of more than 300 gas days was being read. Each day comes
  once now, and a day that GIE takes out meanwhile makes no other one go
  missing.
- `facility=` with `level="company"` or `level="country"` dropped the facility
  without a message and returned every company or country, or the one also
  named in the call. It now raises `ValueError`; leave out `facility=` to get
  what such a call returned.
- On the command line, `--start 2024.10` and `--end 2024.10` meant January 2024.
  They now mean October, as in Python. `2024.1` is January, as before.
- A day that can be read in two ways, such as `01/11/2026`, was read with the
  month first. It now raises `ValueError`, as does a day without a year of
  four digits (`30/11/26`, `1 Dec`) and the number `2024.1`. A day with one
  reading, such as `30/11/2026`, is read as before.
- `end="today"` could stop at the day before.
- A client that replays a snapshot no longer asks for an API key.
- An error message that quotes an answer masks the API key before it shortens
  the text, and two messages that did not mask it now do. GIE is not known to
  repeat the key in an answer.

### Changed

- When a facility changes operator, GIE keeps its history under a separate code.
  Once GIE lists that code, `update_csv` adds its days since the file's first
  gas day; it used to add the last 30 of the file at most. They stand next to
  the same days stored under the old code, so begin a new file after such a
  change.
- A stored file of the other shape or dataset is refused before anything is
  fetched; it used to be after.
- On the command line, `update-csv` also uses `--start` for a file that holds
  a header but no rows.
- Document that the United Kingdom has two codes: `GB` until 30 December 2020
  and `GB*` since.
- wrapkit 0.11.6 or later is now required (`wrapkit>=0.11.6,<0.12`); before,
  any 0.11 version was accepted. With wrapkit 0.11.0 to 0.11.2 the API key was
  sent on when an answer redirected to another host, and a snapshot recorded
  with `WRAPKIT_SNAPSHOT=record` kept the key if an answer repeated it. Up to
  0.11.5, a key with signs such as `+` or `/` that an answer repeated in
  URL-encoded form was kept in snapshots and shown in error messages; a key of
  letters and digits only was masked there. No redirect of GIE's API to another
  host and no answer that repeats the key is known. Before you share a snapshot
  recorded with an earlier version, search its files for your key.
- `uv.lock` moves wrapkit from 0.11.0 to 0.11.8.

### Files to fetch again

| File | How to recognise it | What to do |
|---|---|---|
| CSV kept with `update_csv` that holds several countries, companies or facilities | The lines of Python below show an entity whose first day is later than that of the file, or with days missing | Run the same call once with `start` set to the file's first day, or, on the command line, with a `--lookback-days` that reaches it, such as 6000 |
| CSV, Excel, Parquet or JSON file with more than 300 gas days of an entity, written with `to_csv`, `to_excel`, `to_parquet`, `to_json` or `--out` | The same entity and `date` (and `variable` in the tidy shape) twice, always beside each other | Drop the second row, or fetch again |
| File made on the command line with a month such as `2024.10` (only October is affected) | It starts or ends in January, not October | Fetch again |
| File made with a day such as `01/11/2026`, day first | It starts or ends on 11 January, not 1 November | Fetch again |
| File made with `facility=` and `level="company"` or `"country"` | It holds every company or country, not the facility | Fetch again without `level` |
| File with `GB` only | The United Kingdom stops on 30 December 2020 | Add `GB*` to the countries; `update_csv` fetches it from the file's first day |

```python
import pandas as pd

entity = ["region", "country", "company", "facility"]
rows = pd.read_csv("storage_es.csv", dtype=str, keep_default_na=False)
rows["date"] = pd.to_datetime(rows["date"])
if "status" in rows:
    rows = rows[rows["status"] != "N"]  # days without data
days = rows.drop_duplicates([*entity, "date"]).groupby(entity)["date"]
gaps = days.agg(["min", "max", "count"])
gaps["missing"] = (gaps["max"] - gaps["min"]).dt.days + 1 - gaps["count"]
print(gaps.to_string())
```

A late first day or a missing one is not always a fault: GIE has no data for
every day of every operator. A second run with `start` changes nothing then.

## [0.3.0] - 2026-12-20

### Changed

- `update_csv` runs on wrapkit's shared update, `update_frame`, instead of
  chaining `read_existing`, `select_new` and `upsert` itself. What it adds,
  keeps and returns is unchanged, and the first run goes through the same
  sort as later runs (entity, plus variable in the tidy shape, then gas day),
  the order the fetched rows already come in. A stored file with other
  columns (the tidy shape against the wide one, for example) now raises
  `wrapkit.incremental.SchemaChangeError` instead of being merged into a
  mixed file.
- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".
- Require wrapkit 0.11 (`wrapkit>=0.11,<0.12`). `GIE` subclasses `BaseClient`,
  so every answer is now recorded with its time and hashes and the client can
  record and replay snapshots. Files it writes through
  `wrapkit.io.write_frame` are now the same bytes on every run and operating
  system (CSV with `\n` line endings).
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- `GIE` is built on wrapkit's `BaseClient` (`wrapkit.client`), which now
  provides the session handling, the User-Agent, the timeout, the throttle,
  the retries of 5xx answers and dropped connections, and the `x-key`
  header. The constructor, methods, return values, errors (a missing key is
  still a `ValueError` at the first call, a failed request a
  `RuntimeError`), the rate limit, the 429 handling and the CLI are
  unchanged. Small differences:
  - `repr()` also shows the timeout (`GIE(api_key=set, timeout=60.0)`);
  - the client can be closed (`close()`, or a `with` block), which closes a
    session it created; `session` is now a read-only property, and the
    client has `user_agent`, `retries` and `base_url` attributes;
  - the User-Agent is sent with each request rather than set on the
    client's own session, and carries the installed version (it said
    `pygie-client/0.1`); a caller's session that sets a User-Agent of its
    own still keeps it, but one left with requests' default now sends the
    client's;
  - the DEBUG request line (`GET <platform>/api/<path> <query>`) is logged
    again before each retry of a 429, not only once.
- The retries of a 429 (GIE's 60-second block) are now wrapkit's too: they
  happen inside `BaseClient._send`, through wrapkit 0.9's answer retries,
  rather than in a loop of the client's own around it. They keep their own
  budget of `max_retries`, and each still starts the request afresh, with
  the whole `max_retries` for 5xx answers and dropped connections again;
  the waits, the WARNING lines, the errors and their messages are
  unchanged, and the DEBUG request line is still logged again before a
  429's retry only (wrapkit 0.9's `announce_retry_kinds`). One small
  difference: when a 429's `Retry-After` is shorter than the throttle's
  interval, the throttle's DEBUG line (`Throttling: sleeping ...`) now
  comes before the request line of the retry rather than after it. Error
  messages are masked by the client's own redaction filter (`_mask`), so
  the module no longer has one of its own.

### Added

- `pygie.RATE_LIMIT`: GIE's limit of 60 calls a minute and where it is
  stated (API documentation, section 7.3). `pygie.RateLimitError` is
  re-exported from wrapkit. The README has a "Request limits" section.

### Changed

- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`), whose `write_frame`
  refuses Excel output to a `.xls` name instead of writing an `.xlsx`
  workbook under it.
- Renamed to `pygie-client` (was `gie-api`): the PyPI distribution and the repository (and the console command, where it carried the old name). The import package is unchanged.
- Published to PyPI as `pygie-client`; wrapkit now comes from PyPI
  (`wrapkit>=0.4,<0.5`).
- **Breaking:** Python 3.12 is now the minimum supported version (3.10
  reached end of life in October 2026); 3.10 and 3.11 users keep the last
  release that supports them.
- Lock refreshed; soupsieve 4.x (security fixes).
- README: the licence section is now "Data and terms". It says the MIT
  License covers the code only, not the data, and gives the provider's
  terms (read 5 December 2026), the credit wording and the restrictions
  that matter.
- The client now enforces GIE's limit. `requests_per_second=None` (or `0`)
  no longer turns the throttle off: it means the limit's one call a second.
  A rate above it raises `RateLimitError` when the client is built. The
  default stays 0.9 calls a second.
- All clients in a process, and the AGSI+, ALSI and IIP platforms, now share
  one request budget, since GIE counts calls per IP address.
- A 429 without `Retry-After` is now retried after 60 seconds, GIE's block
  time, instead of after a 1-second back-off that would hit the block again.
  A 429 with `Retry-After` waits that long (up to 120 seconds; a longer one
  is not retried).
- wrapkit is now pinned at
  [v0.3.1](https://github.com/hmorao95/wrapkit/releases/tag/v0.3.1) (was
  v0.2.9), for its enforced rate limits (`RateLimit`, a throttle shared by
  key) and a `Retry-After` honoured in full.
- Pre-commit hooks are pinned to commit SHAs and also check `pyproject.toml`,
  the lockfile and the GitHub workflows (validate-pyproject, uv-lock, zizmor,
  actionlint, check-github-workflows).
- `CLAUDE.md` now only points to `AGENTS.md`, which gains guidance on writing
  for human readers and on code review. An `.editorconfig` and a
  pull-request template are added.
- Code moved to the standard wrapper layout: `core.py` is split into
  `cli.py` (the Fire CLI and `main`, plus a new `cli` entry point),
  `client.py` (`GIE`, `KEY_ENV`, `RATE_LIMIT`), `exceptions.py`
  (`RateLimitError`), `datasets.py` (`Dataset`, `DATASETS`, `BASE_URLS`),
  `queries.py` and `frames.py`; `__version__` is defined in
  `pygie/__init__.py`. The `pygie-client` console script now targets
  `pygie.cli:cli`. Public imports from `pygie` are unchanged.
- CI also runs the tests on Python 3.13 (a `test` job on 3.12 and 3.13), so
  every Python version the classifiers claim is tested.

### Removed

- **Breaking:** the on-disk cache of raw answers is gone. `GIE` no longer
  takes `cache_dir` or `cache_ttl_hours`, has no `cache_dir` attribute (its
  `repr` shows only whether a key is set), and `DEFAULT_CACHE_DIR` is no
  longer exported. Every call now goes to the API; a repeated call makes its
  requests again, still paced by GIE's limit of 60 calls a minute (wrapkit's
  `Throttle`). Provider terms restrict storing their content, so the wrapper
  keeps no copy of it on disk. Keep what you need with `to_csv`,
  `to_parquet`, `update_csv` or the CLI's `--out`. The old cache folder,
  `~/.cache/pygie`, is no longer read and can be deleted by hand. The
  in-memory memo of the company listings, per client, stays.

### Fixed

- A cached answer whose file time is ahead of the clock is now fetched again
  instead of being served as fresh (wrapkit v0.2.10).

### Security

- `GIE.to_excel` and the CLI's `--out` with an `.xlsx` file store text that
  starts with `=`, in a cell or a column header, as text rather than as a
  live formula, so a value such as `=HYPERLINK(...)` in the API's data
  cannot run when the workbook is opened. The sheet name (`data`) and the
  columns are unchanged. wrapkit is now required at `>=0.5,<0.6` (was
  `>=0.4,<0.5`); its `write_frame` carries the fix.
- With wrapkit 0.5, the API key is also masked in records from the package's
  child loggers, and an unexpected error in the `pygie-client` command (one
  that is not an API, network or argument error) prints its traceback with
  the API key masked instead of reaching Python's own handler; it exits 1 as
  before.
- GitHub Actions are pinned to commit SHAs, checkouts no longer keep the
  token, workflows default to read-only permissions (write access only in
  the job that needs it), and Dependabot waits seven days before proposing
  a new release.

## [0.2.0] - 2026-11-18

### Changed

- A source column whose name has accents or umlauts now gets them spelled out
  in its snake_case name (`Região` becomes `regiao`, was `regi_o`; `Größe`
  becomes `groesse`, was `gr_e`), so such a column is renamed.

### Fixed

- `storage` and `lng` with a country filter that holds no code
  (`country=[]`, `country=""`, or `--country ";"` on the command line)
  silently returned the EU aggregate (or, with `level=`, every country).
  They now raise `ValueError`; leave `country` out (`None`) for the
  aggregate.
- `unavailability` with such an empty country filter fetched the reports of
  every country. It now raises `ValueError` too.
- On Windows, a clone whose path has non-ASCII characters (such as
  `C:\Users\João\...`) left `pygie` unimportable when `uv sync` built the
  environment on Python 3.10 or 3.11, which read the editable install's `.pth`
  file in the ANSI code page. The development environment now defaults to
  Python 3.12 (`.python-version`), which reads it as UTF-8. CI still runs the
  checks on 3.10. The README gives workarounds for 3.10 and 3.11.

### Security

- wrapkit is now pinned at
  [v0.2.9](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.9) (was
  v0.2.6), which brings these fixes:
  - The key masking now also covers the `urllib3.connection`,
    `urllib3.poolmanager` and `httpcore` loggers. urllib3 logs the full
    request URL there at WARNING when a response's headers fail to parse.
    The GIE key travels only in the `x-key` header, never in a URL, so these
    records did not hold it; this widens the safety net.
  - Cache entries are written through a temp file created exclusively under a
    random name, owner-only on POSIX. Another account that can write the
    cache directory can no longer redirect the write to another file. An
    entry that is not a regular file is ignored.
  - The CLI's one-line error message is masked by wrapkit too. pygie already
    masked the key in its error messages, so this is a second layer; the
    output is unchanged.
  - Also from v0.2.7 and v0.2.8:
    - Month bounds written `2024-6`, `06/2024`, `Jun 2024` or `2024.06` now
      cover the whole month; as an `end` they used to stop at the month's first
      day.
    - The SDMX month spelling `2024-M06` now means June 2024. It was read as 1
      January 2024, so an `end` bound kept only that day.
    - With `--log-file`, the traceback of a failed command now has the same
      secrets masked as the log lines. pygie's errors are already masked and
      the key is never in a URL, so this too is a safety net.
    - A failed TLS certificate check now fails at once. It used to be retried
      four times, about 15 s of waiting, before the same error.
    - A cache lifetime of 0 now always refetches. An entry written a moment
      earlier could still be served when its file time was a hair ahead of the
      clock.
    - `--out ./data.csv` now writes to the current directory, as a path with a
      folder should; it used to land in `outputs/data.csv`.

## [0.1.2] - 2026-11-04

### Fixed

- `update_csv` and `new_observations` on wide storage or LNG extracts now
  treat a change of `status` as a revision. When GIE confirmed an estimate
  (`E` to `C`) without changing its values, the stored row kept the stale
  `E`; now the confirmed row is written. Rows still inside the look-back
  window are corrected on the next run. Tidy extracts have no `status`
  column and are unchanged.
- wrapkit is now pinned at v0.2.6 (was v0.2.1), which brings these fixes:
  - Codes such as `"NA"` (Namibia) stay text when the stored CSV is read back;
    they used to turn blank, so those rows were re-added as duplicates.
  - Stored numbers read back exactly, so on pandas before 3.1 unchanged values
    no longer count as revisions and rewrite the file on every run.
  - A zero-byte stored CSV counts as no prior extract.
  - Comparing a column that goes between missing and a value no longer crashes
    the update.
  - A numeric key matches whether it reads `110` or `110.0`, so a revised row
    replaces the stored one instead of being added next to it.
  - A cache entry left half-written by a crash is fetched again instead of
    raising.

## [0.1.1] - 2026-11-03

### Changed

- `.gitignore` now also ignores LaTeX build files (`*.aux`, `*.log`,
  `*.synctex.gz`, `*.fdb_latexmk` and the like) and Jupyter checkpoints
  (`.ipynb_checkpoints/`). No change to the package.

## [0.1.0] - 2026-11-03

### Added

- `GIE` client for the APIs of GIE's transparency platforms (manual v013):
  `datasets`, `companies`, `facilities`, `storage` (AGSI+), `lng` (ALSI),
  `unavailability` (AGSI+ and ALSI), `umm` (IIP), `get_data`, the
  `to_csv`/`to_excel`/`to_parquet`/`to_json` writers, `new_observations` and
  `update_csv`.
- Daily storage and LNG series for the EU/non-EU/additional-information
  aggregates, one or several countries, a company or a facility, or every
  company or facility of a country (`level=`); a facility's company and
  country are looked up in the platform listing when omitted.
- Automatic paging (300 rows a page), inclusive period bounds (`2024`,
  `2024-Q2`, `2024-06`, a day) with a client-side check on the gas day,
  numbers parsed from text (`"-"` as missing), ALSI inventory and DTMI arrays
  flattened to `*_lng` / `*_gwh` columns.
- Tidy long output (`tidy=True`) with units, and polars output
  (`as_polars=True`, `polars` extra).
- Incremental CSV updates that re-fetch a look-back window and upsert on gas
  day and entity.
- API key read from `GIE_API_KEY` (or `GIE_APIKEY`) or passed explicitly,
  sent only in the `x-key` header, masked in logs and error messages, never
  cached; GIE's HTTP 200 "access denied" answer is raised as an error.
- On-disk JSON cache (12 h), a client-side throttle below GIE's 60 calls a
  minute, retries with back-off that honour `Retry-After`.
- python-fire CLI (`gie-api`) with one command per dataset, `--out` to
  CSV/Excel/Parquet/JSON, `--log-level` and `--log-file`.
- Shared plumbing from [wrapkit](https://github.com/hmorao95/wrapkit) v0.2.1
  (logging and redaction, cache, retries and throttle, tidy and polars
  helpers, incremental upserts, writers, the CLI runner).
- Network-mocked test suite on hand-made fixtures, one opt-in live test,
  Sphinx docs.

[Unreleased]: https://github.com/hmorao95/pygie-client/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/hmorao95/pygie-client/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hmorao95/pygie-client/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hmorao95/pygie-client/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/hmorao95/pygie-client/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/hmorao95/pygie-client/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/hmorao95/pygie-client/releases/tag/v0.1.0
