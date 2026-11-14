# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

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

[Unreleased]: https://github.com/hmorao95/gie-api/compare/v0.1.2...HEAD
[0.1.2]: https://github.com/hmorao95/gie-api/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/hmorao95/gie-api/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/hmorao95/gie-api/releases/tag/v0.1.0
