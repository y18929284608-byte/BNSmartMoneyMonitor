# SmartMoney

Binance Futures Smart Money data collector, local dashboard, and SQLite query toolkit.

This project captures Binance Smart Signal market-structure data for `USDT` perpetual contracts and stores it in SQLite for later quant research, signal detection, and monitoring.

## What It Collects

For each symbol and 5-minute bucket:

- `trader` long / short `qty`
- `whale` long / short `qty`
- long / short `avg_entry_price`
- raw response payload for traceability

Current storage table:

- `smart_signal_snapshot`

## Current Architecture

- `collector`: Playwright-based Smart Signal collector with per-symbol incremental persistence and run auditing
- `scheduler`: long-running orchestrator that executes each collector cycle in an isolated child process
- `process_runner`: process-group timeout and cancellation cleanup
- `web`: local dashboard and JSON API
- `query`: SQLite query CLI
- `price_stream`: Binance Futures all-market bookTicker websocket snapshot writer
- `open_interest`: Binance Futures open-interest REST snapshot collector

Notes:

- Smart Money data itself is still collected from Binance page/internal endpoints.
- A bounded pool of Binance-origin Playwright pages is initialized once per run and reused across symbols. One overview response is fetched per symbol and parsed into the Binance `trader` and `whale` groups.
- Binance may return `success: true, data: null` for listed contracts without Smart Money coverage. These symbols are persisted as unavailable, audited as unsuccessful, and are not retried.
- `ts_utc` is the run-start bucket; `collected_at_utc` records the actual per-symbol completion time.
- Market price data is maintained through Binance Futures WebSocket, not repeated REST polling.
- Futures open interest uses a provider boundary and is disabled by default because paid third-party feeds are not yet part of this experimental project and Binance `fapi` REST access may be region/rate-limit restricted. The experimental Binance provider can be enabled with `--open-interest-provider binance` after verifying connectivity.
- Default full-market symbol resolution uses the committed static list in `config/binance_usdt_perpetual_symbols.txt`.

## Repository Layout

```text
src/smart_signal/      application code
frontend/              dashboard frontend
tests/                 automated tests
config/                static runtime configuration
deploy/                launchd/systemd templates
docs/                  setup and operational docs
```

## Requirements

- Python `3.11+`
- Playwright Chromium
- SQLite

Python dependencies:

- `playwright`
- `websockets`
- `pytest` for development

## Quick Start

### 1. Create and activate a virtualenv

```bash
python3.11 -m venv .venv
source .venv/bin/activate
```

### 2. Install dependencies

```bash
pip install -r requirements-dev.txt
playwright install chromium
```

### 3. Bootstrap Binance login

This creates a persistent Playwright profile under `pw-profile/`.

```bash
PYTHONPATH=src python -m smart_signal.bootstrap_login
```

Log in manually in the browser window, then return to the terminal.

### 4. Run one collection pass

```bash
TMPDIR=$PWD/.tmp PYTHONPATH=src python -m smart_signal.collector --headless
```

Optional open-interest collection:

```bash
TMPDIR=$PWD/.tmp PYTHONPATH=src python -m smart_signal.collector --headless --with-open-interest
```

Equivalent provider form:

```bash
TMPDIR=$PWD/.tmp PYTHONPATH=src python -m smart_signal.collector --headless --open-interest-provider binance
```

### 5. Run the local dashboard

```bash
PYTHONPATH=src python -m smart_signal.web --host 127.0.0.1 --port 8765
```

Open:

- `http://127.0.0.1:8765`

### 6. Run the full scheduler

```bash
TMPDIR=$PWD/.tmp PYTHONPATH=src python -m smart_signal.scheduler
```

Enable open-interest collection in the scheduler only after `fapi.binance.com` is reachable:

```bash
TMPDIR=$PWD/.tmp PYTHONPATH=src python -m smart_signal.scheduler --open-interest-provider binance
```

This runs:

- the 5-minute collector loop
- the local dashboard
- the Binance Futures bookTicker websocket stream

## Query Examples

Latest snapshot:

```bash
PYTHONPATH=src python -m smart_signal.query latest --limit 20
```

Single symbol history:

```bash
PYTHONPATH=src python -m smart_signal.query history BTCUSDT --limit 20
```

Raw rows:

```bash
PYTHONPATH=src python -m smart_signal.query snapshots --symbol BTCUSDT --limit 20
```

## Dashboard Features

- latest full-market snapshot table
- live collection-run progress and failed-symbol count
- single-symbol history panels
- qty time-series chart
- WS latest price display
- Smart Money indicators from collected payloads:
  - `P`: Binance whale-group position quantity long/short ratio
  - `A`: Binance whale-group account-count long/short ratio
  - `G`: Binance trader-group account-count long/short ratio; not an all-market ratio
  - `C`: whale-group relative average-position ratio (`P / A`); not capital concentration
  - `SMR`: compatibility alias of `P`, not an independent factor
  - `SMFlow`: whale-group net-position change between stored snapshots; not cash flow
  - combined-group ratio: experimental trader-plus-whale quantity ratio; the groups may overlap
- Binance Futures open-interest metrics:
  - `OI`: contract open interest from Binance Futures
  - `OI USDT`: OI multiplied by latest local WebSocket price when available
  - `Delta OI`: OI change rate between stored buckets
- filtering and sorting
- auto refresh

Not yet collected:

- market cap (`MC`)
- market-cap-normalized open interest (`OI_MC`) and directional OI spread (`SM_OI` spread)
- funding-rate metrics such as `F8`

These require additional external data sources and should be added as open-interest/market-data providers outside the Smart Signal collector.

## Service Deployment

Template files are included for:

- macOS `launchd`
- Linux `systemd`

See:

- `docs/service.md`
- `docs/deployment-plan.md` for long-running cloud collection, backup, monitoring, and research validation

## Tests

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 pytest -q -p no:cacheprovider
```

## Security Notes

Do not commit or publish:

- `pw-profile/`
- `data/`
- `logs/`
- `.venv/`
- `.tmp/`

These are already ignored by `.gitignore`, but avoid manually uploading them as well.

`pw-profile/` contains persistent Binance login state and should be treated as sensitive.

## Status

Implemented and verified locally:

- full-market collection using a static `USDT` perpetual symbol list
- SQLite persistence
- dashboard and JSON API
- websocket market-price snapshot service using Binance Futures bookTicker
- long-running scheduler
- auditable `collection_run` and per-symbol results
- incremental persistence that retains completed symbols after a timeout
- graceful process-group termination for Playwright collector timeouts

The project remains an experimental observation and research system. Smart Signal
cohort definitions are controlled by Binance, full-market cadence depends on the
external page endpoint, and no profitable strategy has been validated.

See `docs/metrics.md` for the exact semantic limits of every derived field and
`AGENTS.md` for repository-wide coding-agent constraints.

## License

No license file is included yet. Add one before public distribution if needed.
