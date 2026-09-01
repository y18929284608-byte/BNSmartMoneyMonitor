# BNSmartMoneyMonitor Agent Guide

## Mission

Build a reliable experimental data platform for observing Binance Futures Smart
Signal cohorts, prices, and optional open interest. The repository supports data
collection and hypothesis testing. It does not claim that Binance cohort labels
identify real institutions, dealers, profitable traders, or tradeable alpha.

## Non-Goals

- Do not present the dashboard as a trading recommendation system.
- Do not infer long/short direction from open interest alone.
- Do not call a derived metric "all market", "capital concentration", or
  "smart money" unless its source and formula support that claim.
- Do not add paid data providers or credentials to source control.
- Do not push to GitHub unless the user explicitly asks for a push.

## Architecture

- `src/smart_signal/collector.py`: Playwright Smart Signal collection, per-symbol
  retries/timeouts, incremental persistence, and collection-run auditing.
- `src/smart_signal/scheduler.py`: long-running orchestration, dashboard and
  price-stream lifecycle, and isolated collector subprocess execution.
- `src/smart_signal/process_runner.py`: timeout- and cancellation-safe process
  group execution.
- `src/smart_signal/parser.py`: Binance payload normalization and cohort parsing.
- `src/smart_signal/db.py`: SQLite schema, migrations, persistence, queries, and
  derived metrics.
- `src/smart_signal/price_stream.py`: Binance Futures all-market bookTicker
  WebSocket snapshot.
- `src/smart_signal/open_interest.py`: optional provider boundary for OI. The
  Binance provider is experimental and disabled by default.
- `src/smart_signal/web.py` and `frontend/`: local JSON API and dashboard.
- `tests/`: fast unit and local integration tests.

## Key Data Flow

1. The scheduler starts the dashboard and WebSocket price stream.
2. Each collection cycle starts `smart_signal.collector` as a child process.
3. The collector resolves the target universe and creates a `collection_run`.
4. A bounded page pool loads the Binance origin once, then each symbol fetches one overview payload through a reusable worker page.
5. Trader and whale cohorts are parsed from that single payload.
6. Completed symbols are immediately written to `smart_signal_snapshot` and
   `collection_symbol_result`; an interrupted run keeps completed data.
7. The dashboard reads the latest sufficiently broad snapshot and the current
   WebSocket price file.

`ts_utc` is the five-minute bucket assigned at run start. `collected_at_utc` is
the actual per-symbol completion time. Research and cross-source joins must use
the real collection/source timestamps to check alignment.

## Storage

- `smart_signal_snapshot`: parsed cohort/side snapshots and provenance.
- `collection_run`: target count, progress, final status, rows, and errors.
- `collection_symbol_result`: per-symbol timing, status, rows, and errors.
- `futures_price_snapshot`: locally persisted price history.
- `futures_open_interest_snapshot`: optional provider OI snapshots.

SQLite uses WAL, a busy timeout, primary-key upserts, and indexes for symbol
history and collection provenance. Schema changes must remain migration-safe for
existing local databases.

## Commands

Set the source path for direct module execution:

```bash
export PYTHONPATH=src
```

Run all tests:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest -q -p no:cacheprovider
```

Run a targeted smoke collection:

```bash
TMPDIR=$PWD/.tmp .venv/bin/python -m smart_signal.collector \
  --symbols BTCUSDT,ETHUSDT --headless --retries 0
```

Run the full local service:

```bash
TMPDIR=$PWD/.tmp .venv/bin/python -m smart_signal.scheduler --no-align-to-interval
```

Dashboard: `http://127.0.0.1:8765`

## Data And Security Constraints

Never commit or expose:

- `pw-profile/`: persistent Binance session state.
- `data/`: local market data and SQLite files.
- `logs/`, `.tmp/`, or `.venv/`.
- API keys, cookies, authorization headers, or provider response headers that
  contain account information.

Provider keys must come from environment variables or a local secret manager.
Do not echo keys in logs, tests, documentation, commits, or chat responses.

## Metric Rules

Read `docs/metrics.md` before changing formulas, API fields, labels, rankings, or
research features. In particular:

- P is the Binance whale-group position quantity long/short ratio.
- A is the Binance whale-group account-count long/short ratio.
- G is the Binance trader-group account-count long/short ratio, not all-market.
- C is a relative average-position ratio, not capital concentration.
- SMR is currently an alias of P and has no independent information.
- The trader-plus-whale ratio is an experimental combined-group metric; the
  groups may overlap.
- Missing required inputs produce `null`. Never silently replace them with zero.
- OI has no direction. Delta OI is between adjacent stored snapshots unless an
  explicit time window has been validated.

Legacy API field aliases may remain for compatibility, but new code and UI text
must use the semantically accurate canonical fields.

## Coding Principles

- Preserve existing user changes in the dirty worktree.
- Keep collector, scheduler, storage, provider, and presentation concerns
  separate.
- Prefer explicit dataclasses and structured SQL/JSON handling.
- Keep network work bounded by concurrency, retries, and hard timeouts.
- A collector timeout must terminate its whole process group.
- Persist completed symbols incrementally; never reintroduce end-of-run-only
  persistence.
- Preserve raw-source traceability and run/symbol provenance.
- Treat partial data as partial. Do not create valid-looking ratios from missing
  cohorts or sides.
- Add dependencies only when the standard library or existing stack is not
  adequate.

## Before Modifying

1. Inspect `git status` and preserve unrelated edits.
2. Read the target module, its tests, `README.md`, and relevant docs.
3. Check the latest `collection_run`, database coverage, and service logs for
   runtime changes.
4. Define whether a change affects source semantics, bucket time, actual source
   time, API compatibility, or historical data.
5. Add or update tests before restarting the persistent service.

## Common Traps

- A running scheduler process does not prove the collector is producing data.
- A newer single-symbol smoke bucket must not replace the latest broad-market
  dashboard snapshot.
- Full-market collection can exceed its nominal five-minute interval.
- Killing Playwright without its process group can leave Chromium processes.
- `ts_utc` values can have large gaps; adjacent rows are not automatically five
  minutes apart.
- Binance `trader` and `whale` groups may overlap.
- Raw contract quantities are not directly comparable across every symbol.
- `position_usdt` requires a correctly aligned price and must not be fabricated.

## Current State

Implemented:

- Full static USDT perpetual universe and targeted allowlists.
- Playwright Smart Signal collection with one overview request per symbol.
- Incremental per-symbol persistence and auditable collection runs.
- Isolated collector process with graceful timeout termination.
- WebSocket price snapshots and SQLite price history.
- Optional, disabled-by-default Binance OI provider boundary.
- Local dashboard, query CLI, launchd/systemd templates, and automated tests.

Known limitations:

- Smart Signal is an undocumented/unstable Binance page-internal source.
- Full-market throughput and long-duration continuity still require observation.
- OI production data is not yet continuously available.
- There is no validated profitable strategy or walk-forward research result.
- Historical data before collection-run auditing has no per-symbol actual time.

## Priorities

1. Prove repeated full-market runs complete or degrade gracefully with measurable
   coverage and latency.
2. Expose collection-run status and data freshness clearly in the dashboard.
3. Add integration and fault-injection coverage for service recovery.
4. Decide whether to normalize/deduplicate raw payload storage as data grows.
5. Integrate a stable OI provider only after cost and reliability are justified.
6. Build leakage-safe event studies and walk-forward validation before adding
   strategy scoring or alerts.

## Definition Of Done

A change is done only when:

- Relevant unit and integration tests pass.
- `git diff --check` passes.
- Schema changes work on both a new and the existing SQLite database.
- Network changes have bounded timeout, retry, and cancellation behavior.
- Partial failures are observable and completed data is retained.
- Metric names and claims match `docs/metrics.md`.
- Runtime/service changes are smoke-tested locally and logs are inspected.
- Documentation and agent constraints are updated when behavior changes.
- No sensitive or runtime files are staged.
- Nothing is pushed unless the user explicitly requested a push.
