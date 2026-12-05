# gie-api

[![CI](https://github.com/hmorao95/gie-api/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/gie-api/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A small, typed Python wrapper for the APIs of Gas Infrastructure Europe's
[transparency platforms](https://www.gie.eu/transparency-platform/):

- **[AGSI+](https://agsi.gie.eu/)**: daily gas storage inventories (gas in
  storage, injection, withdrawal, working gas volume, fill level, capacities)
  for the EU and non-EU aggregates, each country, storage operator (SSO) and
  facility, from 2011;
- **[ALSI](https://alsi.gie.eu/)**: daily LNG terminal inventories, send-out
  and capacities, by aggregate, country, LNG operator (LSO) and terminal, from
  2012;
- the planned and unplanned **unavailability** reports of both;
- **[IIP](https://iip.gie.eu/)**: the urgent market messages (UMMs) that gas
  infrastructure operators publish on GIE's Inside Information Platform.

The APIs page their answers at 300 rows, send every number as text (`"-"` for
none), identify companies and facilities by EIC codes that only work together
with their country, and limit you to 60 calls a minute. This wrapper handles
that for you:

- Fetches storage and LNG time series for one or several countries,
  companies or facilities, or **for every company or facility of a country**
  (`level="facility"`), **paging and date filtering automatically**, into
  typed `pandas` DataFrames.
- Looks a facility's company and country up in the platform's listing, so a
  facility EIC is enough.
- Reshapes the series to a tidy long shape with units, and returns polars on
  request.
- Exports to CSV/Excel/Parquet/JSON, and keeps a long CSV current with
  incremental upserts (re-fetches a look-back window, appends new gas days,
  overwrites revised and newly confirmed ones).
- Caches raw JSON answers on disk (12 h), enforces GIE's rate limit and
  retries throttled or failed calls.
- Keeps your API key out of logs, error messages and the cache.

## API key

The API is free, but every call needs a personal key. Register at
[agsi.gie.eu](https://agsi.gie.eu/account) or
[alsi.gie.eu](https://alsi.gie.eu/account) (when registering you choose
whether the key covers one platform or all), then put it in the
`GIE_API_KEY` environment variable:

```bash
export GIE_API_KEY=your-key          # bash / zsh
$env:GIE_API_KEY = "your-key"        # PowerShell
```

`GIE_APIKEY` (the name the R package `gie` uses) works too, and so does
`GIE(api_key=...)`. Without a key, calls fail at once with an `Error: No GIE
API key ...` message. The key is sent only in the `x-key` HTTP header; it is
never logged, never part of a cache file and masked (`***`) in any error
message or log line that might quote it. The CLI reads it from the
environment only, never from a flag, so it stays out of your shell history.

## Quickstart

You need [git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/) installed.

```bash
git clone https://github.com/hmorao95/gie-api.git
cd gie-api
uv sync

# The LNG terminals in Spain
uv run gie-api facilities --dataset lng --country ES

# Daily gas storage in Spain, France and Portugal since 2022, saved to outputs/storage.csv
uv run gie-api storage --country "ES;FR;PT" --start 2022 --out storage.csv
```

A bare output filename is written into the repo's `outputs/` folder (its
contents are gitignored). Pass a path with a directory to write elsewhere.

The package is not on PyPI. It depends on
[wrapkit](https://github.com/hmorao95/wrapkit), which is installed from GitHub
by tag, so install it from a clone (as above) or from GitHub.

## Usage from Python

```python
from pygie import GIE

gie = GIE()  # reads GIE_API_KEY

# Who reports what
gie.companies("storage", "ES")  # storage operators in Spain, with their EICs
gie.facilities("lng", ["ES", "FR"])  # LNG terminals, with type and start date

# Storage (AGSI+); dates are inclusive periods (2024, 2024-Q2, 2024-06, a day)
eu = gie.storage(start="2020")  # the EU aggregate
iberia = gie.storage(["ES", "PT", "FR"], start="2021-10", end="2023-03")
by_site = gie.storage("ES", level="facility", start="2022")  # every Spanish facility
one = gie.storage(facility="21W000000000081Y")  # a facility EIC is enough

# LNG (ALSI)
terminals = gie.lng("ES", level="facility", start="2024", tidy=True)
tvb = gie.lng(region="ai", start="2024")  # Spain's virtual balancing tank

# Unavailability reports and urgent market messages
outages = gie.unavailability("lng", "ES", kind="unplanned", start="2024")
umm = gie.umm(start="2025-01", balancing_zone="PVB", direction="exit")

# Export and incremental update
gie.to_parquet("lng_es.parquet", "lng", country="ES", level="facility", tidy=True)
gie.update_csv("storage_es.csv", "storage", country="ES", level="company")
```

Which series a call returns:

| Arguments | Series |
|---|---|
| nothing | the EU aggregate |
| `region="eu"`, `"ne"` (non-EU) or, on ALSI, `"ai"` | an aggregate |
| `country="ES"` or `["ES", "FR"]` | each country |
| `company=EIC` (country looked up if omitted) | that operator in that country |
| `facility=EIC` (company and country looked up if omitted) | that facility (or storage group) |
| `level="company"` / `"facility"` with countries | every company / facility of those countries |
| `level="country"` | every country in the listing |

Each request covers one entity, and up to 300 gas days per page; a long
history of many facilities therefore takes many calls. At GIE's 60 calls a
minute, the default rate (0.9 calls a second) keeps you just under the limit
(see "Request limits" below), and the on-disk cache means
repeating a query costs nothing.

## Datasets

| Key | Platform | Endpoint | What |
|---|---|---|---|
| `storage` | AGSI+ | `/api` | Daily gas storage: `gas_in_storage`, `working_gas_volume` (TWh), `injection`, `withdrawal`, `net_withdrawal`, `injection_capacity`, `withdrawal_capacity` (GWh/d), `full`, `trend` (%), `consumption` (TWh) and `consumption_full` (%) for countries and aggregates, `contracted_capacity` and `available_capacity` (TWh) for companies and facilities, `covered_capacity` (%) |
| `lng` | ALSI | `/api` | Daily LNG: `inventory_lng` (1000 m3 LNG) and `inventory_gwh` (GWh) at the end of the gas day, `send_out` (GWh/d), the declared total maximum inventory `dtmi_lng`/`dtmi_gwh`, the declared total reference send-out `dtrs` (GWh/d), `contracted_capacity`, `available_capacity` (GWh/d), `covered_capacity` (%) |
| `storage_unavailability` | AGSI+ | `/api/unavailability` | Planned and unplanned storage outages: unavailable `volume` (TWh), `injection` and `withdrawal` (GWh/d) |
| `lng_unavailability` | ALSI | `/api/unavailability` | Planned and unplanned terminal outages: unavailable send-out `capacity` (GWh/d) |
| `umm` | IIP | `/api` | Urgent market messages: message and event type, status, period, reporting entity, market participant, asset, balancing zone, direction, unavailable/available/technical capacity with units, reason |

Every daily row also carries `status`: `C` confirmed, `E` estimated, `N` no
data. The data describe the end of each gas day and are published once a day,
at 19:30 CET with a second pass at 23:00 for late reporters; recent days are
often estimated first and confirmed later.

Some things to know about the data (from GIE's API manual):

- A storage "facility" can be a storage group (virtual storage) of several
  sites, whose make-up can change over time.
- Facilities that changed operator or were decommissioned keep their history
  under a separate code, typically starting with `PRIOR`.
- Coverage is fullest since REMIT reporting began (April 2016); some
  operators report no earlier history.
- On ALSI, Spain's individual terminals report physical data, while the
  virtual balancing LNG tank (TVB, the `ai` aggregate) reports commercial
  data, so the two need not add up.
- For the United Kingdom, EU data run until 2020-12-30 and non-EU data start
  on 2020-12-31.

## Request limits

GIE allows 60 API calls a minute
([API documentation, section 7.3](https://www.gie.eu/transparency-platform/GIE_API_documentation_v010.pdf),
read 5 December 2026). It counts calls per IP address, and every page is a
call. A client that goes over gets HTTP 429 for 60 seconds each time; GIE
says repeated breaches can put the account on a permanent blacklist.

The client enforces the limit:

- At least one second between network requests, 0.9 calls a second by
  default. Cache hits do not wait. Every page, retry and listing look-up
  waits its turn.
- AGSI+, ALSI and IIP share one budget, and so do all `GIE` clients and
  threads in one Python process.
- A 429 is retried after the server's `Retry-After` or, without one, after
  60 seconds, never sooner. A `Retry-After` over 120 seconds is not waited
  out: the call raises `RuntimeError` at once.
- There is no daily quota, so `QuotaExhausted` never applies here.

To go slower, pass a lower rate: `GIE(requests_per_second=0.5)`. A faster
rate, such as `requests_per_second=2`, raises `pygie.RateLimitError` when the
client is built, and `None` (or `0`) means the limit's one call a second: the
throttle cannot be turned off. The limit is `pygie.RATE_LIMIT`.

Separate processes (two scripts, or parallel jobs) do not coordinate: each
keeps its own one-call-a-second pace, and together they can exceed GIE's
per-IP limit. Run one at a time from the same machine.

## Cache

Raw JSON answers are cached on disk and reused for `cache_ttl_hours` (12 by
default). `cache_dir` chooses where:

```python
from pygie import DEFAULT_CACHE_DIR, GIE

GIE()  # default: ~/.cache/pygie
GIE(cache_dir=DEFAULT_CACHE_DIR)  # the same, spelled out
GIE(cache_dir="my_cache")  # a directory of your choice
GIE(cache_dir=None)  # no on-disk cache
```

The default directory is resolved when the client is built. Cache file names
and contents never include the key. The CLI always caches in the default
directory.

## Output shapes

### Wide output

`storage` and `lng` return one row per entity and gas day: `date` (the gas
day start, `datetime64[ns]`), `region`, `country`, `company` and `facility`
(the codes that were asked for, `<NA>` above the entity's level), `name`,
`facility_type` (`DSR` depleted field, `ASR` aquifer, `ASF` salt cavern,
`SRC` rock cavern, `GRP` storage group, `FSRU`, `LAND`), `status`, the
measures as floats (`"-"` becomes `NaN`), `info` (links to related GIE news,
`; `-separated) and `updated_at`. Rows are sorted by entity, then date.

### Tidy output

`tidy=True` melts the series into the long shape shared by these wrappers, one
row per gas day, entity and measure:

| Column | Holds |
|---|---|
| `date` | the gas day (`datetime64[ns]`) |
| `region`, `country`, `company`, `facility`, `name` | the entity (text) |
| `variable` | the measure, e.g. `gas_in_storage` or `send_out` |
| `value` | float; rows without a value are dropped |
| `unit` | e.g. `TWh`, `GWh/d`, `%`, `1000 m3 LNG` |

Rows are sorted by the entity and variable, then `date`.

### Polars

With the extra installed (`gie-api[polars]`), `as_polars=True` on `storage`,
`lng`, `unavailability` and `umm` returns a `polars.DataFrame`.

### Incremental updates

`update_csv` writes the full extract on the first run; later runs re-fetch
from `lookback_days` (30 by default) before the last stored gas day, upsert on
the gas day and entity (plus `variable` with `tidy=True`), and leave the file
untouched when nothing changed. It returns only the new/revised rows.
`new_observations(existing, dataset, ...)` returns that delta for a DataFrame
or CSV path without writing anything.

```python
gie.update_csv("lng_es.csv", "lng", country="ES", level="facility", tidy=True)
delta = gie.new_observations("storage_es.csv", "storage", country="ES", start="2026-10")
```

## Command line

Every method of the CLI is a subcommand; run `uv run gie-api --help`.

```bash
uv run gie-api datasets
uv run gie-api companies --dataset storage --country "ES;PT"
uv run gie-api facilities --dataset lng --country ES

uv run gie-api storage --start 2024                       # EU aggregate
uv run gie-api storage --country "ES;FR;PT" --start 2022 --out storage.csv
uv run gie-api storage --country ES --level facility --start 2024 --tidy --out es.parquet
uv run gie-api lng --country ES --level facility --start 2024-01 --out lng_es.xlsx
uv run gie-api lng --region ai --start 2024

uv run gie-api unavailability --dataset lng --country ES --kind unplanned --start 2024
uv run gie-api umm --published 2025-02 --balancing-zone PVB --out umm.json

uv run gie-api update-csv storage_es.csv storage --country ES --level company --start 2016
```

Arguments that take several countries separate them with `;`. `--out` picks
the format from the suffix (`.csv`, `.xlsx`, `.parquet`, `.json`). A failed
command prints a one-line `Error: ...` and exits with code 1.

## Logging

The library logs to the `pygie` logger and stays silent until you attach a
handler. Requests, cache hits, throttle sleeps and each page go out at
`DEBUG`; retries after a 429/5xx answer at `WARNING`; one summary line per
fetch, export or incremental update at `INFO`. The key never appears: it is
not in any URL, and a filter on the package and HTTP loggers masks it should
anything quote it.

```python
import logging

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("pygie").setLevel(logging.INFO)
```

On the command line, two flags work with any command (before or after it):

```bash
# Colored log lines on stderr; stdout keeps only the command's output
uv run gie-api storage --country ES --start 2024 --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run gie-api update-csv es.csv storage --country ES --log-file gie.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the full traceback goes to the log
(visible with `--log-level debug`, always kept in `--log-file`).

## Development

```bash
uv sync
uv run pytest               # network-mocked tests + coverage
uv run pytest -m live       # one smoke test against the real API (needs GIE_API_KEY)
```

The test suite never touches the network. Its fixtures are hand-made from the
response format in GIE's API manual (v013); see the docstring of
`tests/test_pygie.py`.

Full quality gate (mirrors CI):

```bash
uv run ruff check . && uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests   # docstring coverage >= 95%
uv run mypy
uv run ty check
uv run pytest
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

In a clone, `uv sync` uses Python 3.12, set in `.python-version` (uv downloads
it if needed). On Windows, avoid 3.10 and 3.11 in a clone whose path has
non-ASCII characters, such as `C:\Users\João\...`. Those versions read the
editable install's `.pth` file in the ANSI code page, so the path comes out
garbled and `import pygie` fails with `ModuleNotFoundError`. On 3.10, setting
`PYTHONUTF8=1` fixes it. On 3.11 it does not, so move the clone to an
ASCII-only path or set `PYTHONPATH=src`. A regular, non-editable install is not
affected.

## Citation

If you use this wrapper, please cite it (see [CITATION.cff](https://github.com/hmorao95/gie-api/blob/main/CITATION.cff)):

> Morão, H. (2026). *gie-api* (v0.2.0) [Software].
> https://github.com/hmorao95/gie-api

**You must also credit GIE as the source of the data**, which is a condition
of using the API. For example:

> Source: GIE AGSI+ (Aggregated Gas Storage Inventory), https://agsi.gie.eu/
>
> Source: GIE ALSI (Aggregated LNG Storage Inventory), https://alsi.gie.eu/
>
> Source: GIE Inside Information Platform (IIP), https://iip.gie.eu/

## Data and terms

The MIT License covers this code only, not the data. The code is MIT (see
[LICENSE](https://github.com/hmorao95/gie-api/blob/main/LICENSE)).

Data: [Gas Infrastructure Europe (GIE)](https://www.gie.eu/), AGSI+, ALSI and
IIP transparency platforms, reported by the storage, LNG and transmission
system operators under EU REMIT. The API pages of
[AGSI+](https://agsi.gie.eu/account), [ALSI](https://alsi.gie.eu/account) and
[IIP](https://iip.gie.eu/account) (read 5 December 2026) say:

- the data may be used or repackaged in any way;
- naming GIE as the source is mandatory; at minimum a mention of GIE, AGSI,
  ALSI or IIP, as applicable (examples under Citation above);
- without that credit, GIE can deactivate the API key.

The [AGSI+ disclaimer](https://agsi.gie.eu/disclaimer) says the data are
provided free of charge, for information only and without warranty. GIE
publishes no other licence: the platforms' "Terms of Use" link leads to its
privacy policy. Data questions go to transparency@gie.eu, API questions to
api@gie.eu.

This wrapper is an independent project and is not affiliated with or endorsed
by GIE.
