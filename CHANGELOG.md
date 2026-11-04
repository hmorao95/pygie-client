# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

### Fixed

- wrapkit is now pinned at v0.2.4 (was v0.2.1). Incremental updates keep
  codes such as `"NA"` as text when they read back the stored CSV (they
  were read as missing, so those rows turned into duplicates), and no
  longer crash when a compared column goes between missing and a value. A
  cache entry left half-written by a crash is re-fetched instead of raising.
  A zero-byte stored CSV now counts as no prior extract.
- wrapkit is now pinned at v0.2.5 (was v0.2.4). Incremental updates match
  a numeric key whether it reads `110` or `110.0` (a key column turns
  float when a fetch has a gap in it), so a revised row replaces the
  stored one instead of being added next to it.
- `update_csv` and `new_observations` on wide storage or LNG extracts now
  treat a change of `status` as a revision. When GIE confirmed an estimate
  (`E` to `C`) without changing its values, the stored row kept the stale
  `E`; now the confirmed row is written. Rows still inside the look-back
  window are corrected on the next run. Tidy extracts have no `status`
  column and are unchanged.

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

[Unreleased]: https://github.com/hmorao95/gie-api/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/hmorao95/gie-api/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/hmorao95/gie-api/releases/tag/v0.1.0
