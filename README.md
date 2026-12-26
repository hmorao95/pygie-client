# pygie-client
*This project is independent and not affiliated with or endorsed by Gas Infrastructure Europe (GIE).*
*It was built to make research data extraction from GIE AGSI+ and ALSI less burdensome and more reproducible: every request is rate-limited and logged.*

[![Tests](https://github.com/hmorao95/pygie-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/pygie-client/actions/workflows/ci.yml)
[![Docs](https://github.com/hmorao95/pygie-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/pygie-client/actions/workflows/docs.yml)
[![PyPI](https://img.shields.io/pypi/v/pygie-client.svg)](https://pypi.org/project/pygie-client/)
[![Downloads](https://static.pepy.tech/badge/pygie-client/month)](https://pepy.tech/projects/pygie-client)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/pygie-client)](https://github.com/hmorao95/pygie-client/releases)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![zizmor](https://img.shields.io/badge/%F0%9F%8C%88-zizmor-white?labelColor=white)](https://zizmor.sh/)
![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)
![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)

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
- Enforces GIE's rate limit and retries throttled or failed calls. Nothing is
  cached on disk: every call asks the API.
- Keeps your API key out of logs and error messages.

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
never logged and masked (`***`) in any error
message or log line that might quote it. The CLI reads it from the
environment only, never from a flag, so it stays out of your shell history.

## Quickstart

Install from PyPI (Python 3.12 or newer):

```bash
uv add pygie-client               # in a uv project
pip install pygie-client          # or with pip
uv add "pygie-client[polars]"     # with polars output
```

Then, in a uv project (after `pip install`, drop the `uv run`):

```bash
# The LNG terminals in Spain
uv run pygie-client facilities --dataset lng --country ES

# Daily gas storage in Spain, France and Portugal since 2022, saved to outputs/storage.csv
uv run pygie-client storage --country "ES;FR;PT" --start 2022 --out storage.csv
```

A bare output filename is written into an `outputs/` folder in the current
directory. Pass a path with a directory to write elsewhere.

## Usage from Python

```python
from pygie import GIE

gie = GIE()  # reads GIE_API_KEY

# Who reports what
gie.companies("storage", "ES")  # storage operators in Spain, with their EICs
gie.facilities("lng", ["ES", "FR"])  # LNG terminals, with type and start date

# Storage (AGSI+); dates are inclusive periods (2024, 2024-Q2, 2024-06, 2024-06-30)
eu = gie.storage(start="2020")  # the EU aggregate
iberia = gie.storage(["ES", "PT", "FR"], start="2021-10", end="2023-03")
by_site = gie.storage("ES", level="facility", start="2022")  # every Spanish facility
one = gie.storage(facility="21W000000000081Y")  # a facility EIC is enough
uk = gie.storage(["GB", "GB*"])  # until 30 December 2020, and since then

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

`facility=` together with `level="company"` or `level="country"` is refused:
leave `level` out for the facility, or give its company or country for the
coarser series.

A day may be written in another way than `2026-11-30` if it has one reading,
such as `30/11/2026`. One with two readings, such as `01/11/2026`, and one
without a year of four digits are refused.

Each request covers one entity, and up to 300 gas days per page; a long
history of many facilities therefore takes many calls. At GIE's 60 calls a
minute, the default rate (0.9 calls a second) keeps you just under the limit
(see "Request limits" below). Nothing is cached, so repeating a query makes
the same calls again: save what you need with `--out`, `to_parquet` or
`update_csv`.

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
- The United Kingdom has two country codes, on AGSI+ and on ALSI: `GB` holds
  the data until 2020-12-30 (EU) and `GB*` those from 2020-12-31 on (non-EU).
  `GB` alone therefore stops in 2020. For both parts ask for
  `country=["GB", "GB*"]`, or `--country "GB;GB*"` on the command line. The
  rows keep the code they were asked for with; the client does not join them.

## Request limits

GIE allows 60 API calls a minute
([API documentation, section 7.3](https://www.gie.eu/transparency-platform/GIE_API_documentation_v010.pdf),
read 5 December 2026). It counts calls per IP address, and every page is a
call. A client that goes over gets HTTP 429 for 60 seconds each time; GIE
says repeated breaches can put the account on a permanent blacklist.

The client enforces the limit:

- At least one second between network requests, 0.9 calls a second by
  default. Every page, retry and listing look-up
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

With the extra installed (`pygie-client[polars]`), `as_polars=True` on `storage`,
`lng`, `unavailability` and `umm` returns a `polars.DataFrame`.

### Incremental updates

`update_csv` writes the full extract on the first run. Later runs re-fetch
each country, company or facility from `lookback_days` (30 by default) before
its own last gas day with a value, upsert on the gas day and entity (plus
`variable` with `tidy=True`), and leave the file untouched when nothing
changed. It returns only the new/revised rows. The update is wrapkit's
`update_frame`, so the file is sorted by entity (and variable), then gas day,
and has the same bytes on every run.

```python
gie.update_csv("lng_es.csv", "lng", country="ES", level="facility", tidy=True)
delta = gie.new_observations("storage_es.csv", "storage", country="ES", start="2026-10")
```

`new_observations(existing, dataset, ...)` returns the delta for a DataFrame
or CSV path without writing anything.

What an update fetches:

- An entity that is new to the file, because you added it to the call or GIE
  to its listing, is fetched from the file's first gas day.
- When a facility changes operator, GIE keeps its history under a separate code.
  Once GIE lists that code, it is new to the file, and its days are added from
  the file's first gas day on, next to the same days stored under the old code.
  A sum over facilities or companies then counts them twice: begin a new file
  after such a change, which GIE announces in its news.
- An operator that was silent for months has the days it delivers late filled
  in. Several calls can keep one file.
- No update goes back further than the file's first gas day. To lengthen a
  file backwards, pass `start` from Python.
- A plant that has closed or never reports costs one request a run, like any
  other. If GIE answers with 300 gas days or more without a value, older days
  are not read. When the file does not hold the plant at all, a warning in
  the log says so and names the way to look further back. A tidy file whose
  plants have all been silent for that long is the exception, because it does
  not show when it was last updated: each takes one more request for every
  300 days since the file's last gas day.
- Days that arrive more than `lookback_days` late, after later days of the
  same entity were stored, are not found, and neither are corrections of days
  that old. Run once with `start` set to the first of them, or with a larger
  `lookback_days`.

Use the same dataset and options on every run. A stored file of the other
shape (tidy against wide) or of the other dataset raises
`wrapkit.incremental.SchemaChangeError` before anything is fetched.

A wide file has one column per field, so an update also raises
`SchemaChangeError` once GIE adds a field to its records or drops one. There
are two ways on:

- Pass `allow_schema_change=True` (`--allow-schema-change` on the command
  line). The file keeps its history; an added field is filled in for the days
  fetched in that run and later, and stays empty before. Later runs do not
  need the option again, unless a field was dropped: then every run needs it.
  A scheduled job can have it from the start, so that it does not stop.
- Delete the file and run the same call again, for the added field on every
  day.

## Command line

Every method of the CLI is a subcommand; run `uv run pygie-client --help`.

```bash
uv run pygie-client datasets
uv run pygie-client companies --dataset storage --country "ES;PT"
uv run pygie-client facilities --dataset lng --country ES

uv run pygie-client storage --start 2024                       # EU aggregate
uv run pygie-client storage --country "ES;FR;PT" --start 2022 --out storage.csv
uv run pygie-client storage --country ES --level facility --start 2024 --tidy --out es.parquet
uv run pygie-client lng --country ES --level facility --start 2024-01 --out lng_es.xlsx
uv run pygie-client lng --region ai --start 2024

uv run pygie-client unavailability --dataset lng --country ES --kind unplanned --start 2024
uv run pygie-client umm --published 2025-02 --balancing-zone PVB --out umm.json

uv run pygie-client update-csv storage_es.csv storage --country ES --level company --start 2016
uv run pygie-client update-csv storage_uk.csv storage --country "GB;GB*"
```

`update-csv` uses `--start` on the first run only, so the same line can run
every day.

Arguments that take several countries separate them with `;`. `--out` picks
the format from the suffix (`.csv`, `.xlsx`, `.parquet`, `.json`). A failed
command prints a one-line `Error: ...` and exits with code 1.

## Logging

The library logs to the `pygie` logger and stays silent until you attach a
handler. Requests, throttle sleeps and each page go out at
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
uv run pygie-client storage --country ES --start 2024 --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run pygie-client update-csv es.csv storage --country ES --log-file gie.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the full traceback goes to the log
(visible with `--log-level debug`, always kept in `--log-file`).

## Layout

<!-- docs-layout-start -->

The package follows the [layout shared by every wrapkit-based
wrapper](https://github.com/hmorao95/wrapkit#wrapper-layout): `client.py` is
the only module that makes HTTP requests and `cli.py` holds the command line
and its entry point `pygie.cli:cli`.

```text
src/pygie/
  __init__.py         Public package interface for `pygie`.
  __main__.py         Run the command-line interface as `python -m pygie`.
  cli.py              Command-line interface for `pygie`, built with
                      python-fire.
  client.py           Client and helpers for GIE's transparency platforms:
                      AGSI+, ALSI and IIP.
  datasets.py         The registry of GIE datasets: what each one is and where
                      it is served.
  exceptions.py       Exception types raised by pygie.
  frames.py           Build the frames the client returns from GIE's answers.
  incremental.py      Work out what an update of a stored CSV has to fetch, and
                      check its columns.
  queries.py          Check the arguments callers give and build GIE's query
                      parameters.
tests/
  conftest.py         Shared pytest fixtures.
  fakes.py            Fakes and hand-made fixtures shared by the tests.
  test_cli.py         Tests for pygie.cli; the network is faked throughout.
  test_client.py      Tests for pygie.client; the network is faked throughout.
  test_datasets.py    Tests for pygie.datasets: the dataset registry.
  test_exceptions.py  Tests for pygie.exceptions.
  test_frames.py      Tests for pygie.frames.
  test_incremental.py Tests for pygie.incremental through update_csv: what an
                      update fetches, and how often.
  test_init.py        Tests for the package interface: exports and versions.
  test_live.py        Live smoke test against the real GIE APIs (run with -m
                      live).
  test_main.py        Tests for python -m pygie.
  test_queries.py     Tests for pygie.queries: argument checks and query
                      parameters.
docs/                 Sphinx site.
```

<!-- docs-layout-end -->

## Development

```bash
uv sync
uv run pytest               # network-mocked tests + coverage
uv run pytest -m live       # one smoke test against the real API (needs GIE_API_KEY)
```

The test suite never touches the network. Its fixtures are hand-made from the
response format in GIE's API manual (v013); see the docstring of
`tests/fakes.py`.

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
it if needed).

## Citation

If you use this wrapper, please cite it (see `CITATION.cff`):

> Morão, H. (2026). *pygie-client* (v0.3.0) [Software].
> https://github.com/hmorao95/pygie-client

**You must also credit GIE as the source of the data**, which is a condition
of using the API. For example:

> Source: GIE AGSI+ (Aggregated Gas Storage Inventory), https://agsi.gie.eu/
>
> Source: GIE ALSI (Aggregated LNG Storage Inventory), https://alsi.gie.eu/
>
> Source: GIE Inside Information Platform (IIP), https://iip.gie.eu/

## Data and terms

The MIT License covers this code only, not the data. The code is MIT (see
`LICENSE`).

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
