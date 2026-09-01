"""Binance Futures open interest REST snapshots."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from smart_signal.binance_symbols import DEFAULT_STAGE1_SYMBOLS, DEFAULT_SYMBOL_LIST_PATH, SymbolFetchError, SymbolUniverse, get_target_symbols
from smart_signal.db import DEFAULT_DB_PATH, floor_utc_to_5m, save_open_interest_snapshots
from smart_signal.logging_utils import DEFAULT_LOG_BACKUP_COUNT, DEFAULT_LOG_DIR, configure_logging, install_exception_logging
from smart_signal.parser import normalize_number
from smart_signal.price_stream import DEFAULT_PRICE_SNAPSHOT_PATH, load_price_snapshot


LOGGER = logging.getLogger(__name__)

DEFAULT_OPEN_INTEREST_URL = "https://fapi.binance.com/fapi/v1/openInterest"
DEFAULT_OI_CONCURRENCY = 8
DEFAULT_OI_TIMEOUT_S = 10.0
DEFAULT_OPEN_INTEREST_PROVIDER = "disabled"
SUPPORTED_OPEN_INTEREST_PROVIDERS = ("disabled", "binance")


class OpenInterestFetchError(RuntimeError):
    """Raised when Binance open interest data cannot be fetched."""


class OpenInterestProvider(Protocol):
    name: str

    def fetch_snapshot(self, symbol: str, *, timeout_s: float = DEFAULT_OI_TIMEOUT_S) -> dict[str, Any] | None:
        """Return one raw open-interest snapshot, or None when the provider is disabled."""


@dataclass(slots=True)
class OpenInterestSnapshot:
    symbol: str
    open_interest: float | None
    oi_usdt: float | None
    time_ms: int | None
    raw_json: dict[str, Any]

    def as_row(self, ts_utc: str) -> dict[str, Any]:
        return {
            "ts_utc": ts_utc,
            "symbol": self.symbol,
            "open_interest": self.open_interest,
            "oi_usdt": self.oi_usdt,
            "time_ms": self.time_ms,
            "raw_json": self.raw_json,
        }


@dataclass(slots=True)
class DisabledOpenInterestProvider:
    name: str = "disabled"

    def fetch_snapshot(self, symbol: str, *, timeout_s: float = DEFAULT_OI_TIMEOUT_S) -> dict[str, Any] | None:
        return None


@dataclass(slots=True)
class BinanceOpenInterestProvider:
    name: str = "binance"

    def fetch_snapshot(self, symbol: str, *, timeout_s: float = DEFAULT_OI_TIMEOUT_S) -> dict[str, Any]:
        return fetch_binance_open_interest(symbol, timeout_s=timeout_s)


def create_open_interest_provider(name: str = DEFAULT_OPEN_INTEREST_PROVIDER) -> OpenInterestProvider:
    normalized = name.strip().lower()
    if normalized == "disabled":
        return DisabledOpenInterestProvider()
    if normalized == "binance":
        return BinanceOpenInterestProvider()
    raise ValueError(f"unsupported open interest provider: {name}")


def build_open_interest_url(symbol: str) -> str:
    return f"{DEFAULT_OPEN_INTEREST_URL}?{urlencode({'symbol': symbol.upper()})}"


def fetch_binance_open_interest(symbol: str, *, timeout_s: float = DEFAULT_OI_TIMEOUT_S) -> dict[str, Any]:
    request = Request(
        build_open_interest_url(symbol),
        headers={
            "Accept": "application/json",
            "User-Agent": "smart-signal-collector/0.1",
        },
    )
    try:
        with urlopen(request, timeout=timeout_s) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise OpenInterestFetchError(f"failed to fetch open interest for {symbol.upper()}: {exc}") from exc
    if not isinstance(payload, dict):
        raise OpenInterestFetchError(f"open interest response for {symbol.upper()} was not a JSON object")
    return payload


def fetch_open_interest(symbol: str, *, timeout_s: float = DEFAULT_OI_TIMEOUT_S) -> dict[str, Any]:
    return fetch_binance_open_interest(symbol, timeout_s=timeout_s)


def parse_open_interest_payload(payload: dict[str, Any], *, last_price: Any = None) -> OpenInterestSnapshot | None:
    symbol = payload.get("symbol")
    if not isinstance(symbol, str) or not symbol:
        return None

    open_interest = normalize_number(payload.get("openInterest"))
    price = normalize_number(last_price)
    return OpenInterestSnapshot(
        symbol=symbol.upper(),
        open_interest=open_interest,
        oi_usdt=open_interest * price if open_interest is not None and price is not None else None,
        time_ms=payload.get("time") if isinstance(payload.get("time"), int) else None,
        raw_json=payload,
    )


async def collect_open_interest_rows(
    symbols: list[str],
    *,
    ts_utc: str,
    price_snapshot_path: str | Path = DEFAULT_PRICE_SNAPSHOT_PATH,
    provider: OpenInterestProvider | None = None,
    provider_name: str = DEFAULT_OPEN_INTEREST_PROVIDER,
    concurrency: int = DEFAULT_OI_CONCURRENCY,
    timeout_s: float = DEFAULT_OI_TIMEOUT_S,
) -> tuple[list[dict[str, Any]], list[str]]:
    provider = provider or create_open_interest_provider(provider_name)
    if isinstance(provider, DisabledOpenInterestProvider) or provider.name == "disabled":
        LOGGER.info("open interest provider disabled; skipping %s symbols", len(symbols))
        return [], []

    price_snapshot = load_price_snapshot(price_snapshot_path)
    prices = price_snapshot.get("prices") or {}
    semaphore = asyncio.Semaphore(max(1, concurrency))
    rows: list[dict[str, Any]] = []
    failed_symbols: list[str] = []

    async def collect_one(symbol: str) -> None:
        async with semaphore:
            try:
                payload = await asyncio.to_thread(provider.fetch_snapshot, symbol, timeout_s=timeout_s)
                if payload is None:
                    return
                price_row = prices.get(symbol.upper())
                last_price = price_row.get("last_price") if isinstance(price_row, dict) else None
                parsed = parse_open_interest_payload(payload, last_price=last_price)
                if parsed is None:
                    raise OpenInterestFetchError(f"unable to parse open interest for {symbol.upper()}")
                rows.append(parsed.as_row(ts_utc))
            except Exception as exc:
                LOGGER.warning("symbol=%s open interest capture failed: %s", symbol, exc)
                failed_symbols.append(symbol.upper())

    await asyncio.gather(*(collect_one(symbol) for symbol in symbols))
    rows.sort(key=lambda row: row["symbol"])
    failed_symbols.sort()
    return rows, failed_symbols


async def persist_open_interest_for_symbols(
    symbols: list[str],
    *,
    ts_utc: str,
    db_path: str | Path = DEFAULT_DB_PATH,
    price_snapshot_path: str | Path = DEFAULT_PRICE_SNAPSHOT_PATH,
    provider_name: str = DEFAULT_OPEN_INTEREST_PROVIDER,
    concurrency: int = DEFAULT_OI_CONCURRENCY,
    timeout_s: float = DEFAULT_OI_TIMEOUT_S,
) -> int:
    rows, failed_symbols = await collect_open_interest_rows(
        symbols,
        ts_utc=ts_utc,
        price_snapshot_path=price_snapshot_path,
        provider_name=provider_name,
        concurrency=concurrency,
        timeout_s=timeout_s,
    )
    count = save_open_interest_snapshots(rows, db_path=db_path)
    LOGGER.info("saved %s open interest rows for ts_utc=%s into %s", count, ts_utc, db_path)
    if failed_symbols:
        LOGGER.warning("symbols with open interest errors: %s", ",".join(failed_symbols))
    return count


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect Binance Futures open interest into SQLite.")
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="SQLite database path.")
    parser.add_argument(
        "--provider",
        choices=SUPPORTED_OPEN_INTEREST_PROVIDERS,
        default="binance",
        help="Open-interest data provider. Use disabled to exercise the pipeline without external REST calls.",
    )
    parser.add_argument("--price-snapshot-path", default=str(DEFAULT_PRICE_SNAPSHOT_PATH), help="JSON file path for latest websocket prices.")
    parser.add_argument("--symbol-list-path", default=str(DEFAULT_SYMBOL_LIST_PATH), help="Static full-market symbol list file.")
    parser.add_argument("--symbols", default="", help="Comma-separated explicit symbol allowlist.")
    parser.add_argument("--stage1-only", action=argparse.BooleanOptionalAction, default=False, help="Restrict to BTCUSDT and ETHUSDT validation mode.")
    parser.add_argument("--refresh-symbols", action="store_true", help="Force refresh Binance exchangeInfo before collection starts.")
    parser.add_argument("--concurrency", type=int, default=DEFAULT_OI_CONCURRENCY, help="Number of concurrent REST requests.")
    parser.add_argument("--timeout", type=float, default=DEFAULT_OI_TIMEOUT_S, help="Seconds to wait per REST request.")
    parser.add_argument("--log-level", default="INFO", help="Logging level.")
    parser.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR), help="Directory for rotating log files.")
    parser.add_argument("--log-filename", default="open_interest.log", help="Open interest log filename.")
    parser.add_argument("--log-backup-count", type=int, default=DEFAULT_LOG_BACKUP_COUNT, help="Number of rotated log files to keep.")
    return parser.parse_args()


def resolve_symbols(args: argparse.Namespace) -> SymbolUniverse:
    allowlist = [symbol.strip().upper() for symbol in args.symbols.split(",")] if args.symbols else None
    return get_target_symbols(
        stage1_only=args.stage1_only,
        allowlist=allowlist or (DEFAULT_STAGE1_SYMBOLS if args.stage1_only else None),
        list_path=args.symbol_list_path,
        refresh=args.refresh_symbols,
    )


def main() -> None:
    try:
        args = parse_args()
        configure_logging(
            log_level=args.log_level,
            log_dir=args.log_dir,
            log_filename=args.log_filename,
            backup_count=args.log_backup_count,
        )
        install_exception_logging(__name__)
        universe = resolve_symbols(args)
        ts_utc = floor_utc_to_5m()
        asyncio.run(
            persist_open_interest_for_symbols(
                universe.symbols,
                    ts_utc=ts_utc,
                    db_path=args.db_path,
                    price_snapshot_path=args.price_snapshot_path,
                    provider_name=args.provider,
                    concurrency=args.concurrency,
                timeout_s=args.timeout,
            )
        )
        raise SystemExit(0)
    except KeyboardInterrupt:
        raise
    except (OpenInterestFetchError, SymbolFetchError):
        LOGGER.exception("open interest entrypoint crashed")
        raise


if __name__ == "__main__":
    main()
