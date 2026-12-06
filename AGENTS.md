# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`pygie-client` (import package `pygie`) is a small, typed Python wrapper for the
APIs of Gas Infrastructure Europe's transparency platforms: AGSI+ (daily gas
storage inventories), ALSI (daily LNG terminal inventories and send-out), their
unavailability reports and IIP (urgent market messages). It mirrors the design
of [`eia-api`](https://github.com/hmorao95/eia-api): one client class (`GIE`),
typed pandas DataFrames with an opt-in tidy shape and polars output, automatic
paging, CSV/Excel/Parquet/JSON export, incremental CSV updates and a
python-fire CLI.

Layout:

- `src/pygie/`: the package (`core.py` is the whole implementation;
  `__init__.py` re-exports; `__main__.py` enables `python -m`).
- `tests/`: network-mocked pytest suite on hand-made fixtures, plus one test
  marked `live`.
- `docs/`: Sphinx site (the Docs workflow builds it; Pages deploys only once
  the repo is public).
- `outputs/`: default destination for CLI extracts (contents gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
pinned by git tag in `pyproject.toml`: the package logger, secret redaction
(`RedactFilter`), the CLI log handlers and the `main()` runner, retries and the throttle, the
User-Agent, period parsing, snake_case names, the tidy frame and polars
conversion, the incremental helpers (`read_existing`, `select_new`,
`upsert`), the file writer and the Fire helpers. Fix shared bugs there,
release a tag, then bump the pin here.

What stays here: the dataset registry (`DATASETS`: platform, path, measure
units), the key handling (environment variables, the `x-key` header, the
missing-key error), paging over `last_page`, resolving which entities a call
asks for (`_targets`: aggregates, countries, the listing look-ups and the
`level=` expansion), flattening GIE's records (nested arrays, entity blocks,
UMMs), the tidy mapping (`_to_tidy`), GIE's error messages (including the
HTTP 200 "access denied" answer) and the CLI commands.

## Setup

```bash
uv sync
uv run pygie-client --help
```

Every API call needs a free personal key (register at agsi.gie.eu or
alsi.gie.eu), read from the `GIE_API_KEY` environment variable (or
`GIE_APIKEY`). The test suite needs no key and never uses one.

## Quality gate (must pass before every commit)

CI runs exactly these; run them locally first:

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run ty check
uv run pytest                                           # also checks pyproject == CITATION
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

`uv run pytest` also enforces test coverage >= 95% (`fail_under` in
`[tool.coverage.report]`). CI runs the checks and the docs build on
Python 3.12.

`uv run pytest -m live` runs one smoke test against the real API; it is
skipped without `GIE_API_KEY`, and CI does not run it.

Do not weaken the gate to make it pass. Fix the code, or if a rule is genuinely
wrong for a case, add a narrowly-scoped ignore with a comment explaining why.

`.python-version` pins the local environment to Python 3.12, the supported
floor. CI sets `UV_PYTHON` to the same version for the job.

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`;
  `interrogate` and the ruff `D`/`DOC` rules enforce this.
- **Typing**: `mypy --strict` and `ty` must pass; annotate everything.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff `EM`).
- **HTTP**: every request goes through the single `GIE._request` choke point,
  which checks the key, handles retries and GIE's error answers.
  Tests mock that method (the `client` fixture) or put a fake session
  underneath it; never hit the network in the default test run.
- **Secrets**: the API key travels only in the `x-key` header, added per
  request (never to the session's headers). It is never logged, written to a
  file, printed, or part of a URL. Every error message built in
  `_request` passes through `_REDACT.redact`, and `RedactFilter` masks the key
  on the HTTP and package loggers as a safety net. Never add a CLI flag for
  the key.
- **Rate limit**: GIE blocks a key for 60 s after 60 calls in a minute; keep
  the default throttle below one call a second.
- **No cache**: the client keeps no disk cache of API answers (owner
  decision, 2026-12-05: provider terms restrict storing their content), so
  every call asks the API. Do not add one back; exports the user asks for
  (`to_csv`, `update_csv` and the like) are fine. The per-client memo of the
  company listings (`GIE._listings`) stays in memory only.
- **Datasets**: a new measure in `DATASETS` needs a unit; field names are the
  API's camelCase run through `wrapkit.frames.snake`.
- **Imports**: this package never imports fire directly; wrapkit's CLI helpers
  import it lazily.

## Tests

- An autouse fixture removes `GIE_API_KEY`/`GIE_APIKEY` from the environment
  for every test except the live one.
- The fixtures in `tests/test_pygie.py` are hand-made from the manual's
  response format (no key was available to record real answers); keep them
  labelled as such, and replace them with recorded answers (key removed) when
  you have them.
- Feed the fake API (`FakeGIE.request`) by monkeypatching `GIE._request` (the
  `client` fixture), or pass a `FakeSession`.
- CLI tests drive fire directly: `fire.Fire(core._Cli, command=[...])`.
- Add tests for every new behavior; keep coverage healthy.

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, GIE's API terms and
credit line are stated, and nothing that GIE's terms forbid redistributing is
committed or shipped in the package.

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer): move the `[Unreleased]` changelog items under a new
  version; bump the version in `pyproject.toml`, `CITATION.cff`, the README
  citation and `uv.lock` (`uv lock`); commit, push, wait for CI; then
  `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- The package is published to PyPI as `pygie-client`: publishing a GitHub release
  runs `.github/workflows/publish.yml` (uv build + `uv publish` via PyPI
  Trusted Publishing, no token; environment `pypi`), which first checks that
  the tag, `pyproject.toml` and `CITATION.cff` versions agree. It can also be
  run by hand (`workflow_dispatch`).
