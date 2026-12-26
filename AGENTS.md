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

- `src/pygie/`: the package.
  - `__init__.py`: re-exports the public API and holds `__version__`.
  - `__main__.py`: only enables `python -m pygie` (runs `cli.cli`).
  - `cli.py`: the Fire CLI (`_Cli`, `main()`) and the console-script entry
    point `cli()`.
  - `client.py`: `GIE` (a wrapkit `BaseClient`), the only module that makes
    HTTP requests (`_request`, the key, the 429 block, error answers), with
    `KEY_ENV` and `RATE_LIMIT`.
  - `exceptions.py`: wrapkit's `RateLimitError`, re-exported.
  - `datasets.py`: the dataset registry (`Dataset`, `DATASETS`, `BASE_URLS`).
  - `queries.py`: the argument checks, countries, day bounds and the target
    of a request (`_Target`).
  - `frames.py`: series, report, unavailability and UMM frames, the tidy
    shape and the company listing.
  - `incremental.py`: what a stored CSV holds of each entity (`_Held`), from
    which gas day an update asks for it, when it may stop paging, and the
    checks of the stored columns.
- `tests/`: network-mocked pytest suite on hand-made fixtures, one
  `test_<module>.py` per module, plus `test_live.py` (one test marked
  `live`). `fakes.py` holds the fake API and the fixtures; `conftest.py` the
  shared fixtures.
- `docs/`: Sphinx site (the Docs workflow builds it; Pages deploys only once
  the repo is public).
- `outputs/`: default destination for CLI extracts (contents gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
pinned by git tag in `pyproject.toml`: the package logger, secret redaction
(`RedactFilter`), the client base class (`wrapkit.client.BaseClient`: the
session and its closing, the User-Agent, the timeout, the throttle, the
retries of 429 and 5xx answers and dropped connections, the key header and the
request log line, configured by class attributes such as `rate_limit`,
`retry_policy`, `key_env`, `key_header` and `force_user_agent`), the CLI log
handlers and the `main()` runner, period parsing, snake_case names, the tidy frame and polars
conversion, the incremental helpers (`read_existing`, `select_new`,
`update_frame`), the file writer and the Fire helpers. Fix shared bugs there,
release a tag, then bump the pin here.

What stays here: the dataset registry (`DATASETS`: platform, path, measure
units), the key handling (environment variables, the `x-key` header, the
missing-key error), paging over `last_page`, resolving which entities a call
asks for (`_targets`: aggregates, countries, the listing look-ups and the
`level=` expansion), the look-back per entity (`_Held`; wrapkit's
`update_frame` then merges and writes), flattening GIE's records (nested
arrays, entity blocks, UMMs), the tidy mapping (`_to_tidy`), GIE's error
messages (including the HTTP 200 "access denied" answer) and the CLI commands.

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

`uvx pre-commit run --all-files` runs the hooks in `.pre-commit-config.yaml`
(install them once with `uvx pre-commit install`). Besides ruff, codespell,
mypy and ty, they check `pyproject.toml` (validate-pyproject), that `uv.lock`
matches it (uv-lock), and the workflows (zizmor, actionlint,
check-github-workflows). mypy and ty run through `uv run` at the locked
versions; every other hook is pinned to a commit SHA. Update them with
`uvx pre-commit autoupdate --freeze`, then set ruff and codespell back to the
versions in `uv.lock` if it moved them past those.

`.python-version` pins the local environment to Python 3.12, the supported
floor. CI sets `UV_PYTHON` to the same version for the job.

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`;
  `interrogate` and the ruff `D`/`DOC` rules enforce this.
- **Typing**: `mypy --strict` and `ty` must pass; annotate everything.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff `EM`).
- **HTTP**: every request goes through the single `GIE._request` choke point,
  which checks the key, sends the request with `BaseClient._send` and
  handles GIE's error payloads. Behaviour specific to GIE lives in
  documented `BaseClient` hooks: `_retry_answer` (wait out GIE's 60-second
  block after a 429, then start the request afresh with
  `AnswerRetry(wait, restart=True)`), `_retry_policy` (those retries get a
  budget of their own, `answer_retries`, of `max_retries`), `_on_retry` (the
  429's own WARNING line; `announce_retry_kinds = frozenset({"answer"})`
  logs the request line again before it), `_transport_error` (a key-free
  `RuntimeError` for a failed request), `_check` (a short, key-free
  `RuntimeError` for an error answer) and `_decode_json` (an answer that is
  not JSON); never override other private `BaseClient` methods.
  `force_user_agent` is off: a caller's session that sets a User-Agent keeps
  it. Tests mock that method (the `client` fixture) or put a fake session
  underneath it; never hit the network in the default test run.
- **Secrets**: the API key travels only in the `x-key` header, added per
  request (never to the session's headers). It is never logged, written to a
  file, printed, or part of a URL. Every error message built in
  `_request` and the hooks passes through `self._mask`, and `BaseClient`
  (through `key_params`) installs the same `RedactFilter` on the HTTP and
  package loggers as a safety net. Never add a CLI flag for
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

- `tests/conftest.py`'s autouse `instant_throttle` uses the `wrapkit.testing`
  fixtures `wrapkit_fresh_throttles` and `wrapkit_sleeps` (fresh throttle
  history, instant sleeps); `cli_logger_fixture` removes the CLI's log
  handlers after each test.
- An autouse fixture removes `GIE_API_KEY`/`GIE_APIKEY` from the environment
  for every test except the live one.
- The fixtures in `tests/fakes.py` are hand-made from the manual's
  response format (no key was available to record real answers); keep them
  labelled as such, and replace them with recorded answers (key removed) when
  you have them.
- Feed the fake API (`FakeGIE.request`) by monkeypatching `GIE._request` (the
  `client` fixture), or pass a `FakeSession`.
- CLI tests drive fire directly: `fire.Fire(cli._Cli, command=[...])`.
- Add tests for every new behavior; keep coverage healthy.

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, GIE's API terms and
credit line are stated, and nothing that GIE's terms forbid redistributing is
committed or shipped in the package.

## Writing for human readers

- Code comments, docstrings, docs, changelog entries, commit messages and PR
  descriptions are read later by someone who was not in the session that
  wrote them. Write for that person.
- Describe the final code and what you verified, not what you tried. Start
  with the behaviour a user sees, or the problem being fixed, then the
  implementation. Name functions, files and parameters as they are spelled
  in the code.
- Leave out rejected approaches, intermediate edits, the tools and local
  commands you used, branch or draft status and the history of the session,
  unless the reader needs them to understand the change.
- A PR description says what changed and why. It does not list the checks CI
  runs; it does mention what a reviewer cannot see from CI, such as a run
  against the live service or a decision about the source's data terms.
- Keep existing comments that are still useful; change them only when the
  change makes them wrong.
- Before you finish, reread each text you changed as a reader who has none of
  the session's context.

## Code review

- Review thoroughly: report bugs, regressions, missing or weak tests, unclear
  code, needless complexity and anything that departs from this guide.
- Number the findings and order them from most to least severe. Give the file
  and line for each, and say whether it blocks the merge.
- Review the change itself: leave pre-existing problems in code it does not
  touch out of the review, and do not hold human authors to rules meant only
  for agents (committing as the repo owner, for example).

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer): move the `[Unreleased]` changelog items under a new
  version; bump the version in `pyproject.toml`, `__version__` in
  `src/pygie/__init__.py`, `CITATION.cff`, the README citation and
  `uv.lock` (`uv lock`); commit, push, wait for CI; then
  `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- The package is published to PyPI as `pygie-client`: publishing a GitHub release
  runs `.github/workflows/publish.yml` (uv build + `uv publish` via PyPI
  Trusted Publishing, no token; environment `pypi`), which first checks that
  the tag, `pyproject.toml`, `__version__` and `CITATION.cff` versions agree. It can also be
  run by hand (`workflow_dispatch`).
