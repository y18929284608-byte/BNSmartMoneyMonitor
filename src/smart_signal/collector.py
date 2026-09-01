"""Binance Smart Signal collector entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, AsyncIterator

from playwright.async_api import BrowserContext, Error, Page, Playwright, TimeoutError, async_playwright

from smart_signal.binance_symbols import DEFAULT_STAGE1_SYMBOLS, DEFAULT_SYMBOL_LIST_PATH, SymbolFetchError, SymbolUniverse, get_target_symbols
from smart_signal.db import (
    DEFAULT_DB_PATH,
    create_collection_run,
    fetch_distinct_symbols,
    finish_collection_run,
    floor_utc_to_5m,
    init_db,
    interrupt_running_collection_runs,
    record_collection_symbol_result,
    save_price_snapshots,
    save_snapshots,
)
from smart_signal.logging_utils import DEFAULT_LOG_BACKUP_COUNT, DEFAULT_LOG_DIR, configure_logging, install_exception_logging
from smart_signal.open_interest import (
    DEFAULT_OPEN_INTEREST_PROVIDER,
    DEFAULT_OI_CONCURRENCY,
    DEFAULT_OI_TIMEOUT_S,
    SUPPORTED_OPEN_INTEREST_PROVIDERS,
    persist_open_interest_for_symbols,
)
from smart_signal.parser import ParsedSignal, parse_overview_payload
from smart_signal.price_stream import DEFAULT_PRICE_SNAPSHOT_PATH, load_price_snapshot, price_snapshot_rows


LOGGER = logging.getLogger(__name__)

DEFAULT_PROFILE_DIR = Path("pw-profile")
DEFAULT_TIME_RANGE = "30m"
DEFAULT_SIDE = "BOTH"
DEFAULT_SORT_BY = "TIME"
DEFAULT_SORT_ORDER = "DESC"
DEFAULT_PAGE = 1
DEFAULT_CONCURRENCY = 3
DEFAULT_RETRIES = 2
DEFAULT_RESPONSE_TIMEOUT_S = 20.0
DEFAULT_SYMBOL_TIMEOUT_S = 90.0
DEFAULT_BROWSER_START_TIMEOUT_S = 60.0
DEFAULT_CONTEXT_CLOSE_TIMEOUT_S = 30.0
DEFAULT_NAVIGATION_TIMEOUT_MS = 60_000
DEFAULT_WORKER_BOOTSTRAP_SYMBOL = "BTCUSDT"


@dataclass(slots=True)
class CapturedPayload:
    symbol: str
    cohort: str
    raw_json: str
    parsed: ParsedSignal | None
    error: str | None = None


@dataclass(slots=True)
class SymbolRunResult:
    symbol: str
    captures: list[CapturedPayload] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    retryable: bool = True
    started_at_utc: str | None = None
    collected_at_utc: str | None = None


def build_signal_url(
    symbol: str,
    *,
    time_range: str = DEFAULT_TIME_RANGE,
    side: str = DEFAULT_SIDE,
    sort_by: str = DEFAULT_SORT_BY,
    sort_order: str = DEFAULT_SORT_ORDER,
    page: int = DEFAULT_PAGE,
) -> str:
    return (
        f"https://www.binance.com/zh-CN/smart-money/signal/{symbol.upper()}"
        f"?timeRange={time_range}&side={side}&sortBy={sort_by}&sortOrder={sort_order}&page={page}"
    )


def payload_contains_signal_fields(payload: Any) -> bool:
    if isinstance(payload, dict):
        normalized_keys = {str(key).replace("-", "").replace("_", "").lower() for key in payload}
        if {
            "longtradersqty",
            "shorttradersqty",
            "longwhalesqty",
            "shortwhalesqty",
            "avgentryprice",
            "positionusd",
            "positionusdt",
        } & normalized_keys:
            return True
        return any(payload_contains_signal_fields(value) for value in payload.values())
    if isinstance(payload, list):
        return any(payload_contains_signal_fields(item) for item in payload)
    return False


def payload_to_raw_json(payload: Any, *, metadata: dict[str, Any] | None = None) -> str:
    if metadata:
        return json.dumps({"metadata": metadata, "payload": payload}, ensure_ascii=True, sort_keys=True)
    return json.dumps(payload, ensure_ascii=True, sort_keys=True)


def captures_to_rows(
    ts_utc: str,
    capture: CapturedPayload,
    symbol: str,
    *,
    collection_run_id: str | None = None,
    collected_at_utc: str | None = None,
) -> list[dict[str, Any]]:
    if capture.parsed is None:
        rows = [
            {
                "ts_utc": ts_utc,
                "symbol": symbol,
                "cohort": capture.cohort,
                "side": side,
                "position_qty": None,
                "position_usdt": None,
                "avg_entry_price": None,
                "account_count": None,
                "raw_json": capture.raw_json,
            }
            for side in ("long", "short")
        ]
    else:
        rows = capture.parsed.as_rows(ts_utc=ts_utc, symbol=symbol, cohort=capture.cohort, raw_json=capture.raw_json)

    if collection_run_id is not None or collected_at_utc is not None:
        for row in rows:
            row["collection_run_id"] = collection_run_id
            row["collected_at_utc"] = collected_at_utc
    return rows


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


async def create_context(
    playwright: Playwright,
    profile_dir: Path,
    *,
    headless: bool,
    browser_start_timeout_s: float = DEFAULT_BROWSER_START_TIMEOUT_S,
) -> BrowserContext:
    profile_dir.mkdir(parents=True, exist_ok=True)
    return await asyncio.wait_for(
        playwright.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=headless,
            viewport={"width": 1440, "height": 960},
        ),
        timeout=browser_start_timeout_s,
    )


async def collect_symbol(
    context: BrowserContext,
    symbol: str,
    *,
    response_timeout_s: float = DEFAULT_RESPONSE_TIMEOUT_S,
) -> SymbolRunResult:
    page = await create_worker_page(context, symbol)
    try:
        return await collect_symbol_on_page(page, symbol, response_timeout_s=response_timeout_s)
    finally:
        try:
            await asyncio.wait_for(page.close(), timeout=10)
        except Exception:
            LOGGER.exception("symbol=%s page close timed out or failed", symbol)

async def create_worker_page(context: BrowserContext, bootstrap_symbol: str) -> Page:
    """Create one same-origin page that can serve many overview API requests."""
    page = await context.new_page()
    page.set_default_navigation_timeout(DEFAULT_NAVIGATION_TIMEOUT_MS)
    page.set_default_timeout(DEFAULT_NAVIGATION_TIMEOUT_MS)
    try:
        await page.goto(build_overview_api_url(bootstrap_symbol), wait_until="domcontentloaded")
    except Exception:
        with suppress(Exception):
            await asyncio.wait_for(page.close(), timeout=10)
        raise
    return page


async def collect_symbol_on_page(
    page: Page,
    symbol: str,
    *,
    response_timeout_s: float = DEFAULT_RESPONSE_TIMEOUT_S,
) -> SymbolRunResult:
    """Collect one symbol through a page that already has Binance origin state."""
    result = SymbolRunResult(symbol=symbol)
    try:
        payload = await fetch_overview_payload(page, symbol, timeout_s=response_timeout_s)
    except Exception as exc:
        LOGGER.exception("symbol=%s overview capture failed", symbol)
        for cohort in ("trader", "whale"):
            message = f"{cohort} capture failed: {exc}"
            result.errors.append(message)
            result.captures.append(
                CapturedPayload(
                    symbol=symbol,
                    cohort=cohort,
                    raw_json=payload_to_raw_json(
                        {"symbol": symbol, "cohort": cohort},
                        metadata={"error": message, "url": page.url},
                    ),
                    parsed=None,
                    error=message,
                )
            )
        return result

    if payload.get("success") is True and payload.get("data") is None:
        result.retryable = False
        for cohort in ("trader", "whale"):
            message = f"{cohort} overview data unavailable"
            result.errors.append(message)
            result.captures.append(
                CapturedPayload(
                    symbol=symbol,
                    cohort=cohort,
                    raw_json=payload_to_raw_json(
                        payload,
                        metadata={"url": build_overview_api_url(symbol), "cohort": cohort},
                    ),
                    parsed=None,
                    error=message,
                )
            )
        return result

    for cohort in ("trader", "whale"):
        capture = parse_cohort_payload(payload, symbol=symbol, cohort=cohort)
        result.captures.append(capture)
        if capture.error:
            result.errors.append(f"{cohort} capture failed: {capture.error}")
    return result


async def collect_cohort(
    page: Page,
    symbol: str,
    cohort: str,
    *,
    response_timeout_s: float,
) -> CapturedPayload:
    payload = await fetch_overview_payload(page, symbol, timeout_s=response_timeout_s)
    return parse_cohort_payload(payload, symbol=symbol, cohort=cohort)


def parse_cohort_payload(payload: dict[str, Any], *, symbol: str, cohort: str) -> CapturedPayload:
    raw_json = payload_to_raw_json(
        payload,
        metadata={
            "url": build_overview_api_url(symbol),
            "cohort": cohort,
        },
    )
    parsed = parse_overview_payload(payload, cohort=cohort)
    if parsed is None:
        return CapturedPayload(symbol=symbol, cohort=cohort, raw_json=raw_json, parsed=None, error="overview payload parse failed")
    return CapturedPayload(symbol=symbol, cohort=cohort, raw_json=raw_json, parsed=parsed)


def build_overview_api_url(symbol: str) -> str:
    return f"https://www.binance.com/bapi/futures/v1/public/future/smart-money/signal/overview?symbol={symbol.upper()}"


async def fetch_overview_payload(page: Page, symbol: str, *, timeout_s: float) -> dict[str, Any]:
    script = """
        async ({ url }) => {
            const response = await window.fetch(url, { credentials: 'include' });
            return await response.json();
        }
    """
    payload = await asyncio.wait_for(
        page.evaluate(script, {"url": build_overview_api_url(symbol)}),
        timeout=timeout_s,
    )
    if not isinstance(payload, dict):
        raise RuntimeError("overview response was not a JSON object")
    return payload


async def run_collector_async(args: argparse.Namespace) -> int:
    configure_logging(
        log_level=args.log_level,
        log_dir=args.log_dir,
        log_filename=args.log_filename,
        backup_count=args.log_backup_count,
    )
    install_exception_logging(__name__)

    init_db(args.db_path)
    interrupted_runs = interrupt_running_collection_runs(
        finished_at_utc=utc_now_iso(),
        error="superseded by a new collector process after an unclean exit",
        db_path=args.db_path,
    )
    if interrupted_runs:
        LOGGER.warning("marked %s stale collection runs as interrupted", interrupted_runs)
    ts_utc = floor_utc_to_5m()
    _persist_price_snapshot(ts_utc, args.db_path, args.price_snapshot_path)
    allowlist = [symbol.strip().upper() for symbol in args.symbols.split(",")] if args.symbols else None
    try:
        universe = get_target_symbols(
            stage1_only=args.stage1_only,
            allowlist=allowlist,
            list_path=args.symbol_list_path,
            refresh=args.refresh_symbols,
        )
    except SymbolFetchError:
        if allowlist:
            LOGGER.exception("unable to resolve target symbols and no broader fallback is available")
            return 1
        cached_symbols = fetch_distinct_symbols(args.db_path)
        if args.stage1_only:
            cached_symbols = [symbol for symbol in cached_symbols if symbol in DEFAULT_STAGE1_SYMBOLS]
        if not cached_symbols:
            LOGGER.exception("unable to resolve target symbols from Binance, local cache, or existing database")
            return 1
        LOGGER.warning("falling back to %s symbols discovered from existing SQLite snapshots", len(cached_symbols))
        universe = SymbolUniverse(symbols=sorted(cached_symbols), source_url=f"sqlite:{args.db_path}")
    if not universe.symbols:
        LOGGER.error("no target symbols resolved")
        return 1

    run_id = str(uuid.uuid4())
    create_collection_run(
        run_id=run_id,
        bucket_ts_utc=ts_utc,
        started_at_utc=utc_now_iso(),
        target_symbol_count=len(universe.symbols),
        universe_source=universe.source_url,
        db_path=args.db_path,
    )

    failed_symbols: list[str] = []
    total_rows = 0
    try:
        open_interest_provider = _resolve_open_interest_provider(args)
        if open_interest_provider != "disabled":
            await persist_open_interest_for_symbols(
                universe.symbols,
                ts_utc=ts_utc,
                db_path=args.db_path,
                price_snapshot_path=args.price_snapshot_path,
                provider_name=open_interest_provider,
                concurrency=args.open_interest_concurrency,
                timeout_s=args.open_interest_timeout,
            )

        async with async_playwright() as playwright:
            context = await create_context(
                playwright,
                Path(args.profile_dir),
                headless=args.headless,
                browser_start_timeout_s=args.browser_start_timeout,
            )
            try:
                results = collect_symbols_with_worker_pages(
                    context,
                    universe.symbols,
                    concurrency=args.concurrency,
                    retries=args.retries,
                    response_timeout_s=args.response_timeout,
                    symbol_timeout_s=args.symbol_timeout,
                )
                async for index, result in _enumerate_async(results, start=1):
                    rows: list[dict[str, Any]] = []
                    for capture in result.captures:
                        rows.extend(
                            captures_to_rows(
                                ts_utc,
                                capture,
                                result.symbol,
                                collection_run_id=run_id,
                                collected_at_utc=result.collected_at_utc,
                            )
                        )
                    row_count = save_snapshots(rows, db_path=args.db_path)
                    total_rows += row_count
                    if result.errors:
                        failed_symbols.append(result.symbol)
                    parsed_capture_count = sum(capture.parsed is not None for capture in result.captures)
                    symbol_status = "success" if not result.errors else "partial" if parsed_capture_count else "failed"
                    record_collection_symbol_result(
                        run_id=run_id,
                        symbol=result.symbol,
                        started_at_utc=result.started_at_utc,
                        finished_at_utc=result.collected_at_utc or utc_now_iso(),
                        status=symbol_status,
                        row_count=row_count,
                        error="; ".join(result.errors) or None,
                        db_path=args.db_path,
                    )
                    if index % 25 == 0 or index == len(universe.symbols):
                        LOGGER.info(
                            "collector progress run_id=%s %s/%s symbols completed; rows_written=%s",
                            run_id,
                            index,
                            len(universe.symbols),
                            total_rows,
                        )
            finally:
                try:
                    await asyncio.wait_for(context.close(), timeout=DEFAULT_CONTEXT_CLOSE_TIMEOUT_S)
                except Exception:
                    LOGGER.exception("playwright context close timed out or failed")
    except asyncio.CancelledError:
        finish_collection_run(
            run_id=run_id,
            finished_at_utc=utc_now_iso(),
            status="cancelled",
            error="collector run cancelled",
            db_path=args.db_path,
        )
        raise
    except Exception as exc:
        finish_collection_run(
            run_id=run_id,
            finished_at_utc=utc_now_iso(),
            status="failed",
            error=str(exc),
            db_path=args.db_path,
        )
        raise

    run_status = "partial" if failed_symbols else "completed"
    finish_collection_run(
        run_id=run_id,
        finished_at_utc=utc_now_iso(),
        status=run_status,
        db_path=args.db_path,
    )
    LOGGER.info(
        "collector run_id=%s saved %s snapshot rows for %s symbols into %s with status=%s",
        run_id,
        total_rows,
        len(universe.symbols),
        args.db_path,
        run_status,
    )
    if failed_symbols:
        LOGGER.warning("symbols with capture errors: %s", ",".join(failed_symbols))
    return 0


def _resolve_open_interest_provider(args: argparse.Namespace) -> str:
    if args.open_interest_provider != "disabled":
        return args.open_interest_provider
    if args.with_open_interest:
        return "binance"
    return "disabled"


async def _collect_with_retries(
    context: BrowserContext,
    symbol: str,
    *,
    retries: int,
    semaphore: asyncio.Semaphore,
    response_timeout_s: float,
    symbol_timeout_s: float,
) -> SymbolRunResult:
    async with semaphore:
        started_at_utc = utc_now_iso()
        try:
            result = await asyncio.wait_for(
                _collect_with_retries_inner(
                    context,
                    symbol,
                    retries=retries,
                    response_timeout_s=response_timeout_s,
                ),
                timeout=symbol_timeout_s,
            )
        except asyncio.TimeoutError:
            message = f"symbol collection exceeded {symbol_timeout_s:.0f}s timeout"
            LOGGER.warning("symbol=%s %s", symbol, message)
            result = SymbolRunResult(symbol=symbol, errors=[message])
        result.started_at_utc = started_at_utc
        result.collected_at_utc = utc_now_iso()
        return result


async def _collect_with_retries_inner(
    context: BrowserContext,
    symbol: str,
    *,
    retries: int,
    response_timeout_s: float,
) -> SymbolRunResult:
    last_result: SymbolRunResult | None = None
    for attempt in range(1, retries + 2):
        try:
            result = await collect_symbol(
                context,
                symbol,
                response_timeout_s=response_timeout_s,
            )
            if not result.errors:
                return result
            last_result = result
            LOGGER.warning("symbol=%s completed with errors on attempt %s", symbol, attempt)
            if not result.retryable:
                return result
        except (TimeoutError, Error, asyncio.TimeoutError) as exc:
            LOGGER.warning("symbol=%s attempt=%s failed: %s", symbol, attempt, exc)
            last_result = SymbolRunResult(symbol=symbol, errors=[str(exc)])
        if attempt <= retries:
            await asyncio.sleep(min(2 * attempt, 5))

    return last_result or SymbolRunResult(symbol=symbol, errors=["unknown collector failure"])


async def _collect_with_retries_on_page(
    page: Page,
    symbol: str,
    *,
    retries: int,
    response_timeout_s: float,
    symbol_timeout_s: float,
) -> SymbolRunResult:
    started_at_utc = utc_now_iso()
    try:
        result = await asyncio.wait_for(
            _collect_with_retries_on_page_inner(
                page,
                symbol,
                retries=retries,
                response_timeout_s=response_timeout_s,
            ),
            timeout=symbol_timeout_s,
        )
    except asyncio.TimeoutError:
        message = f"symbol collection exceeded {symbol_timeout_s:.0f}s timeout"
        LOGGER.warning("symbol=%s %s", symbol, message)
        result = SymbolRunResult(symbol=symbol, errors=[message])
    result.started_at_utc = started_at_utc
    result.collected_at_utc = utc_now_iso()
    return result


async def _collect_with_retries_on_page_inner(
    page: Page,
    symbol: str,
    *,
    retries: int,
    response_timeout_s: float,
) -> SymbolRunResult:
    last_result: SymbolRunResult | None = None
    for attempt in range(1, retries + 2):
        result = await collect_symbol_on_page(page, symbol, response_timeout_s=response_timeout_s)
        if not result.errors:
            return result
        last_result = result
        LOGGER.warning("symbol=%s completed with errors on attempt %s", symbol, attempt)
        if not result.retryable:
            return result
        if attempt <= retries:
            await asyncio.sleep(min(2 * attempt, 5))
    return last_result or SymbolRunResult(symbol=symbol, errors=["unknown collector failure"])


async def collect_symbols_with_worker_pages(
    context: BrowserContext,
    symbols: list[str],
    *,
    concurrency: int,
    retries: int,
    response_timeout_s: float,
    symbol_timeout_s: float,
) -> AsyncIterator[SymbolRunResult]:
    """Yield results from a bounded set of reusable Binance-origin pages."""
    if not symbols:
        return

    symbol_queue: asyncio.Queue[str] = asyncio.Queue()
    result_queue: asyncio.Queue[SymbolRunResult] = asyncio.Queue()
    for symbol in symbols:
        symbol_queue.put_nowait(symbol)

    async def worker(worker_id: int) -> None:
        page: Page | None = None
        try:
            while True:
                try:
                    symbol = symbol_queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    if page is None or page.is_closed():
                        page = await create_worker_page(context, DEFAULT_WORKER_BOOTSTRAP_SYMBOL)
                        LOGGER.info("collector worker=%s initialized reusable page", worker_id)
                    result = await _collect_with_retries_on_page(
                        page,
                        symbol,
                        retries=retries,
                        response_timeout_s=response_timeout_s,
                        symbol_timeout_s=symbol_timeout_s,
                    )
                except Exception as exc:
                    LOGGER.exception("collector worker=%s symbol=%s failed", worker_id, symbol)
                    result = SymbolRunResult(
                        symbol=symbol,
                        errors=[str(exc)],
                        started_at_utc=utc_now_iso(),
                        collected_at_utc=utc_now_iso(),
                    )
                    if page is not None:
                        with suppress(Exception):
                            await asyncio.wait_for(page.close(), timeout=10)
                        page = None
                finally:
                    symbol_queue.task_done()
                await result_queue.put(result)
        finally:
            if page is not None:
                with suppress(Exception):
                    await asyncio.wait_for(page.close(), timeout=10)

    worker_count = min(max(1, concurrency), len(symbols))
    workers = [asyncio.create_task(worker(index + 1)) for index in range(worker_count)]
    try:
        for _ in symbols:
            yield await result_queue.get()
    finally:
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


async def _enumerate_async(iterable: AsyncIterator[Any], *, start: int = 0) -> AsyncIterator[tuple[int, Any]]:
    index = start
    async for item in iterable:
        yield index, item
        index += 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect Binance Smart Signal data into SQLite.")
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="SQLite database path.")
    parser.add_argument("--profile-dir", default=str(DEFAULT_PROFILE_DIR), help="Persistent Playwright profile directory.")
    parser.add_argument("--price-snapshot-path", default=str(DEFAULT_PRICE_SNAPSHOT_PATH), help="JSON file path for the latest websocket price snapshot.")
    parser.add_argument("--with-open-interest", action=argparse.BooleanOptionalAction, default=False, help="Collect Binance Futures open interest alongside Smart Signal snapshots.")
    parser.add_argument(
        "--open-interest-provider",
        choices=SUPPORTED_OPEN_INTEREST_PROVIDERS,
        default=DEFAULT_OPEN_INTEREST_PROVIDER,
        help="Open-interest provider. Use binance for experimental Binance fapi REST collection.",
    )
    parser.add_argument("--open-interest-concurrency", type=int, default=DEFAULT_OI_CONCURRENCY, help="Concurrent open-interest REST requests.")
    parser.add_argument("--open-interest-timeout", type=float, default=DEFAULT_OI_TIMEOUT_S, help="Seconds to wait for each open-interest REST request.")
    parser.add_argument("--symbol-list-path", default=str(DEFAULT_SYMBOL_LIST_PATH), help="Static full-market symbol list file.")
    parser.add_argument("--symbols", default="", help="Comma-separated explicit symbol allowlist.")
    parser.add_argument(
        "--refresh-symbols",
        action="store_true",
        help="Force refresh Binance exchangeInfo instead of using the local cache.",
    )
    parser.add_argument(
        "--stage1-only",
        action=argparse.BooleanOptionalAction,
        default=False,
        help=f"Restrict collection to initial validation symbols: {', '.join(DEFAULT_STAGE1_SYMBOLS)}.",
    )
    parser.add_argument("--headless", action=argparse.BooleanOptionalAction, default=True, help="Run browser headless.")
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY, help="Number of symbols to collect concurrently.")
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES, help="Retry count per symbol after the first attempt.")
    parser.add_argument(
        "--response-timeout",
        type=float,
        default=DEFAULT_RESPONSE_TIMEOUT_S,
        help="Seconds to wait for a Smart Signal API response after opening or switching tabs.",
    )
    parser.add_argument(
        "--symbol-timeout",
        type=float,
        default=DEFAULT_SYMBOL_TIMEOUT_S,
        help="Hard timeout in seconds for one symbol including retries around Playwright operations.",
    )
    parser.add_argument(
        "--browser-start-timeout",
        type=float,
        default=DEFAULT_BROWSER_START_TIMEOUT_S,
        help="Hard timeout in seconds for starting the persistent Playwright browser context.",
    )
    parser.add_argument("--log-level", default="INFO", help="Logging level.")
    parser.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR), help="Directory for rotating log files.")
    parser.add_argument("--log-filename", default="collector.log", help="Collector log filename.")
    parser.add_argument("--log-backup-count", type=int, default=DEFAULT_LOG_BACKUP_COUNT, help="Number of rotated log files to keep.")
    return parser.parse_args()


def _persist_price_snapshot(ts_utc: str, db_path: str, snapshot_path: str) -> None:
    try:
        payload = load_price_snapshot(snapshot_path)
    except Exception:
        LOGGER.exception("failed to load websocket price snapshot from %s", snapshot_path)
        return

    rows = price_snapshot_rows(ts_utc, payload)
    if not rows:
        LOGGER.warning("no websocket prices available to persist for ts_utc=%s from %s", ts_utc, snapshot_path)
        return

    count = save_price_snapshots(rows, db_path=db_path)
    LOGGER.info("saved %s price snapshot rows for ts_utc=%s into %s", count, ts_utc, db_path)


def main() -> None:
    try:
        args = parse_args()
        raise SystemExit(asyncio.run(_run_collector_with_signals(args)))
    except KeyboardInterrupt:
        raise
    except Exception:
        LOGGER.exception("collector entrypoint crashed")
        raise


async def _run_collector_with_signals(args: argparse.Namespace) -> int:
    loop = asyncio.get_running_loop()
    collector_task = asyncio.create_task(run_collector_async(args), name="smart-signal-collector")
    installed_sigterm_handler = False
    with suppress(NotImplementedError):
        loop.add_signal_handler(signal.SIGTERM, collector_task.cancel)
        installed_sigterm_handler = True
    try:
        return await collector_task
    except asyncio.CancelledError:
        LOGGER.warning("collector cancelled by shutdown signal")
        return 1
    finally:
        if installed_sigterm_handler:
            loop.remove_signal_handler(signal.SIGTERM)


if __name__ == "__main__":
    main()
