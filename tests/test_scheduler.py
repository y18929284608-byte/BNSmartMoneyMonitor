from __future__ import annotations

from argparse import Namespace
import asyncio
import threading

import smart_signal.scheduler as scheduler_module
from smart_signal.scheduler import _run_collector_process, build_collector_args, build_collector_command, run_scheduled_loop, seconds_until_next_interval


def test_seconds_until_next_interval_aligns_to_boundary() -> None:
    assert seconds_until_next_interval(300, now_ts=600.0) == 0.0
    assert seconds_until_next_interval(300, now_ts=601.0) == 299.0
    assert seconds_until_next_interval(300, now_ts=899.5) == 0.5


def test_build_collector_args_maps_scheduler_flags() -> None:
    scheduler_args = Namespace(
        db_path="data/test.sqlite3",
        profile_dir="pw-profile",
        price_snapshot_path="data/futures_price_snapshot.json",
        with_open_interest=True,
        open_interest_provider="binance",
        open_interest_concurrency=8,
        open_interest_timeout=10.0,
        symbol_list_path="config/binance_usdt_perpetual_symbols.txt",
        symbols="BTCUSDT",
        refresh_symbols=False,
        stage1_only=True,
        headless=False,
        concurrency=5,
        retries=1,
        response_timeout=12.5,
        symbol_timeout=45.0,
        browser_start_timeout=30.0,
        log_level="DEBUG",
        log_dir="logs",
        log_backup_count=7,
    )

    collector_args = build_collector_args(scheduler_args)

    assert collector_args.db_path == "data/test.sqlite3"
    assert collector_args.profile_dir == "pw-profile"
    assert collector_args.price_snapshot_path == "data/futures_price_snapshot.json"
    assert collector_args.with_open_interest is True
    assert collector_args.open_interest_provider == "binance"
    assert collector_args.open_interest_concurrency == 8
    assert collector_args.open_interest_timeout == 10.0
    assert collector_args.symbol_list_path == "config/binance_usdt_perpetual_symbols.txt"
    assert collector_args.symbols == "BTCUSDT"
    assert collector_args.refresh_symbols is False
    assert collector_args.stage1_only is True
    assert collector_args.headless is False
    assert collector_args.concurrency == 5
    assert collector_args.retries == 1
    assert collector_args.response_timeout == 12.5
    assert collector_args.symbol_timeout == 45.0
    assert collector_args.browser_start_timeout == 30.0
    assert collector_args.log_level == "DEBUG"
    assert collector_args.log_dir == "logs"
    assert collector_args.log_filename == "collector.log"
    assert collector_args.log_backup_count == 7


def test_build_collector_command_preserves_runtime_options() -> None:
    scheduler_args = Namespace(
        db_path="data/test.sqlite3",
        profile_dir="pw-profile",
        price_snapshot_path="data/prices.json",
        with_open_interest=False,
        open_interest_provider="disabled",
        open_interest_concurrency=8,
        open_interest_timeout=10.0,
        symbol_list_path="config/symbols.txt",
        symbols="BTCUSDT,ETHUSDT",
        refresh_symbols=True,
        stage1_only=False,
        headless=True,
        concurrency=3,
        retries=2,
        response_timeout=20.0,
        symbol_timeout=90.0,
        browser_start_timeout=60.0,
        log_level="INFO",
        log_dir="logs",
        log_backup_count=7,
    )

    command = build_collector_command(scheduler_args)

    assert command[1:3] == ["-m", "smart_signal.collector"]
    assert command[command.index("--db-path") + 1] == "data/test.sqlite3"
    assert command[command.index("--symbols") + 1] == "BTCUSDT,ETHUSDT"
    assert "--refresh-symbols" in command
    assert "--no-with-open-interest" in command
    assert "--no-stage1-only" in command
    assert "--headless" in command


def test_run_collector_process_cancels_child_when_stop_is_requested(monkeypatch, tmp_path) -> None:
    child_cancelled = False
    stop_event = threading.Event()

    async def fake_run_process(*args, **kwargs):
        nonlocal child_cancelled
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            child_cancelled = True
            raise

    async def exercise():
        task = asyncio.create_task(
            _run_collector_process(
                ["collector"],
                timeout_s=30,
                cwd=tmp_path,
                stop_event=stop_event,
            )
        )
        await asyncio.sleep(0)
        stop_event.set()
        return await task

    monkeypatch.setattr(scheduler_module, "run_process", fake_run_process)

    assert asyncio.run(exercise()) is None
    assert child_cancelled is True


def test_scheduled_loop_does_not_start_collection_after_stop_during_sleep(monkeypatch) -> None:
    stop_event = threading.Event()

    async def fake_sleep(*args, **kwargs):
        stop_event.set()

    async def unexpected_process(*args, **kwargs):
        raise AssertionError("collector must not start after stop")

    monkeypatch.setattr(scheduler_module, "_sleep_with_stop", fake_sleep)
    monkeypatch.setattr(scheduler_module, "_run_collector_process", unexpected_process)
    args = Namespace(
        with_price_stream=False,
        align_to_interval=True,
        interval_seconds=300,
    )

    assert asyncio.run(run_scheduled_loop(args, stop_event=stop_event)) == 0
