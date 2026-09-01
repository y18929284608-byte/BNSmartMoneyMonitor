from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from smart_signal.db import (
    create_collection_run,
    fetch_distinct_symbols,
    fetch_collection_run,
    fetch_latest_market_ts,
    fetch_latest_pivot,
    finish_collection_run,
    floor_utc_to_5m,
    init_db,
    interrupt_running_collection_runs,
    record_collection_symbol_result,
    save_open_interest_snapshot,
    save_price_snapshot,
    save_snapshot,
    save_snapshots,
)


def test_floor_utc_to_5m_rounds_down() -> None:
    dt = datetime(2026, 3, 4, 12, 7, 59, tzinfo=UTC)
    assert floor_utc_to_5m(dt) == "2026-03-04T12:05:00Z"


def test_save_snapshot_upserts(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)

    row = {
        "ts_utc": "2026-03-04T12:00:00Z",
        "symbol": "BTCUSDT",
        "cohort": "trader",
        "side": "long",
        "position_qty": 1.5,
        "position_usdt": 1.0,
        "avg_entry_price": 2.0,
        "account_count": 3,
        "raw_json": {"foo": "bar"},
    }
    save_snapshot(row, db_path=db_path)

    row["position_qty"] = 4.5
    row["position_usdt"] = None
    save_snapshot(row, db_path=db_path)

    conn = sqlite3.connect(db_path)
    try:
        result = conn.execute(
            "SELECT position_qty, position_usdt, avg_entry_price, raw_json FROM smart_signal_snapshot"
        ).fetchone()
    finally:
        conn.close()

    assert result == (4.5, None, 2.0, '{"foo":"bar"}')


def test_fetch_latest_pivot_adds_smart_money_indicators(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)
    save_snapshots(
        [
            {
                "ts_utc": "2026-03-04T12:00:00Z",
                "symbol": "BTCUSDT",
                "cohort": "trader",
                "side": "long",
                "position_qty": 80.0,
                "position_usdt": None,
                "avg_entry_price": None,
                "account_count": 8,
                "raw_json": "{}",
            },
            {
                "ts_utc": "2026-03-04T12:00:00Z",
                "symbol": "BTCUSDT",
                "cohort": "trader",
                "side": "short",
                "position_qty": 40.0,
                "position_usdt": None,
                "avg_entry_price": None,
                "account_count": 4,
                "raw_json": "{}",
            },
            {
                "ts_utc": "2026-03-04T12:00:00Z",
                "symbol": "BTCUSDT",
                "cohort": "whale",
                "side": "long",
                "position_qty": 60.0,
                "position_usdt": None,
                "avg_entry_price": None,
                "account_count": 3,
                "raw_json": "{}",
            },
            {
                "ts_utc": "2026-03-04T12:00:00Z",
                "symbol": "BTCUSDT",
                "cohort": "whale",
                "side": "short",
                "position_qty": 20.0,
                "position_usdt": None,
                "avg_entry_price": None,
                "account_count": 2,
                "raw_json": "{}",
            },
            {
                "ts_utc": "2026-03-04T12:05:00Z",
                "symbol": "BTCUSDT",
                "cohort": "trader",
                "side": "long",
                "position_qty": 100.0,
                "position_usdt": None,
                "avg_entry_price": None,
                "account_count": 10,
                "raw_json": "{}",
            },
            {
                "ts_utc": "2026-03-04T12:05:00Z",
                "symbol": "BTCUSDT",
                "cohort": "trader",
                "side": "short",
                "position_qty": 50.0,
                "position_usdt": None,
                "avg_entry_price": None,
                "account_count": 5,
                "raw_json": "{}",
            },
            {
                "ts_utc": "2026-03-04T12:05:00Z",
                "symbol": "BTCUSDT",
                "cohort": "whale",
                "side": "long",
                "position_qty": 90.0,
                "position_usdt": None,
                "avg_entry_price": None,
                "account_count": 6,
                "raw_json": "{}",
            },
            {
                "ts_utc": "2026-03-04T12:05:00Z",
                "symbol": "BTCUSDT",
                "cohort": "whale",
                "side": "short",
                "position_qty": 30.0,
                "position_usdt": None,
                "avg_entry_price": None,
                "account_count": 2,
                "raw_json": "{}",
            },
        ],
        db_path=db_path,
    )

    row = fetch_latest_pivot(db_path=db_path)[0]

    assert row["P_whale_position_long_short_ratio"] == 3
    assert row["A_whale_account_long_short_ratio"] == 3
    assert row["G_market_account_long_short_ratio"] == 2
    assert row["G_trader_account_long_short_ratio"] == 2
    assert row["C_whale_capital_concentration"] == 1
    assert row["C_whale_average_position_ratio"] == 1
    assert row["SMR_smart_money_ratio"] == 3
    assert row["combined_group_long_short_ratio"] == 2.375
    assert row["SMFlow_whale_net_qty_delta"] == 20
    assert row["SMFlow_whale_net_qty_flow_rate"] == 0.2


def test_derived_metrics_do_not_treat_missing_positions_as_zero() -> None:
    from smart_signal.db import enrich_pivot_row

    row = enrich_pivot_row(
        {
            "symbol": "BTCUSDT",
            "trader_long_qty": 10.0,
            "trader_short_qty": None,
            "whale_long_qty": 5.0,
            "whale_short_qty": 2.0,
            "trader_long_accounts": 2.0,
            "trader_short_accounts": 1.0,
            "whale_long_accounts": 1.0,
            "whale_short_accounts": 1.0,
        }
    )

    assert row["trader_net_qty"] is None
    assert row["combined_group_long_short_ratio"] is None
    assert row["market_long_short_ratio"] is None


def test_fetch_latest_pivot_prefers_market_snapshot_over_newer_single_symbol_test(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)
    rows = []
    for symbol in ("BTCUSDT", "ETHUSDT"):
        for cohort in ("trader", "whale"):
            for side in ("long", "short"):
                rows.append(
                    {
                        "ts_utc": "2026-03-04T12:00:00Z",
                        "symbol": symbol,
                        "cohort": cohort,
                        "side": side,
                        "position_qty": 10.0,
                        "position_usdt": None,
                        "avg_entry_price": None,
                        "account_count": 1,
                        "raw_json": "{}",
                    }
                )
    for cohort in ("trader", "whale"):
        for side in ("long", "short"):
            rows.append(
                {
                    "ts_utc": "2026-03-04T12:05:00Z",
                    "symbol": "BTCUSDT",
                    "cohort": cohort,
                    "side": side,
                    "position_qty": 99.0,
                    "position_usdt": None,
                    "avg_entry_price": None,
                    "account_count": 1,
                    "raw_json": "{}",
                }
            )
    save_snapshots(rows, db_path=db_path)

    latest_rows = fetch_latest_pivot(db_path=db_path, limit=10)

    assert fetch_latest_market_ts(db_path=db_path) == "2026-03-04T12:00:00Z"
    assert {row["symbol"] for row in latest_rows} == {"BTCUSDT", "ETHUSDT"}
    assert {row["ts_utc"] for row in latest_rows} == {"2026-03-04T12:00:00Z"}


def test_fetch_latest_market_ts_ignores_incremental_rows_from_running_run(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)
    baseline_rows = []
    for symbol in ("BTCUSDT", "ETHUSDT"):
        for cohort in ("trader", "whale"):
            for side in ("long", "short"):
                baseline_rows.append(
                    {
                        "ts_utc": "2026-03-04T12:00:00Z",
                        "symbol": symbol,
                        "cohort": cohort,
                        "side": side,
                        "position_qty": 1.0,
                        "position_usdt": None,
                        "avg_entry_price": None,
                        "account_count": 1,
                        "raw_json": "{}",
                    }
                )
    save_snapshots(baseline_rows, db_path=db_path)
    create_collection_run(
        run_id="running-run",
        bucket_ts_utc="2026-03-04T12:05:00Z",
        started_at_utc="2026-03-04T12:05:01Z",
        target_symbol_count=10,
        universe_source="test",
        db_path=db_path,
    )
    running_rows = []
    for symbol in ("BNBUSDT", "SOLUSDT"):
        for cohort in ("trader", "whale"):
            for side in ("long", "short"):
                running_rows.append(
                    {
                        "ts_utc": "2026-03-04T12:05:00Z",
                        "symbol": symbol,
                        "cohort": cohort,
                        "side": side,
                        "position_qty": 1.0,
                        "position_usdt": None,
                        "avg_entry_price": None,
                        "account_count": 1,
                        "raw_json": "{}",
                        "collection_run_id": "running-run",
                        "collected_at_utc": "2026-03-04T12:05:03Z",
                    }
                )
    save_snapshots(running_rows, db_path=db_path)

    assert fetch_latest_market_ts(db_path=db_path) == "2026-03-04T12:00:00Z"


def test_fetch_distinct_symbols_returns_sorted_unique_values(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)
    save_snapshot(
        {
            "ts_utc": "2026-03-04T12:00:00Z",
            "symbol": "ETHUSDT",
            "cohort": "trader",
            "side": "long",
            "position_qty": 1.0,
            "position_usdt": None,
            "avg_entry_price": 2.0,
            "raw_json": "{}",
        },
        db_path=db_path,
    )
    save_snapshot(
        {
            "ts_utc": "2026-03-04T12:00:00Z",
            "symbol": "BTCUSDT",
            "cohort": "trader",
            "side": "long",
            "position_qty": 1.0,
            "position_usdt": None,
            "avg_entry_price": 2.0,
            "raw_json": "{}",
        },
        db_path=db_path,
    )

    assert fetch_distinct_symbols(db_path) == ["BTCUSDT", "ETHUSDT"]


def test_save_price_snapshot_upserts(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)

    row = {
        "ts_utc": "2026-03-04T12:00:00Z",
        "symbol": "BTCUSDT",
        "last_price": 68000.12,
        "event_time_ms": 1710000000000,
        "raw_json": {"last_price": 68000.12},
    }
    save_price_snapshot(row, db_path=db_path)

    row["last_price"] = 69000.34
    save_price_snapshot(row, db_path=db_path)

    conn = sqlite3.connect(db_path)
    try:
        result = conn.execute(
            "SELECT last_price, event_time_ms, raw_json FROM futures_price_snapshot"
        ).fetchone()
    finally:
        conn.close()

    assert result == (69000.34, 1710000000000, '{"last_price":68000.12}')


def test_save_open_interest_snapshot_upserts(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)

    row = {
        "ts_utc": "2026-03-04T12:00:00Z",
        "symbol": "BTCUSDT",
        "open_interest": 123.45,
        "oi_usdt": 8_394_612.345,
        "time_ms": 1710000000000,
        "raw_json": {"openInterest": "123.45"},
    }
    save_open_interest_snapshot(row, db_path=db_path)

    row["open_interest"] = 234.56
    save_open_interest_snapshot(row, db_path=db_path)

    conn = sqlite3.connect(db_path)
    try:
        result = conn.execute(
            "SELECT open_interest, oi_usdt, time_ms, raw_json FROM futures_open_interest_snapshot"
        ).fetchone()
    finally:
        conn.close()

    assert result == (234.56, 8_394_612.345, 1710000000000, '{"openInterest":"123.45"}')


def test_collection_run_tracks_incremental_symbol_results(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)
    create_collection_run(
        run_id="run-1",
        bucket_ts_utc="2026-03-04T12:00:00Z",
        started_at_utc="2026-03-04T12:00:01Z",
        target_symbol_count=2,
        universe_source="test",
        db_path=db_path,
    )

    record_collection_symbol_result(
        run_id="run-1",
        symbol="BTCUSDT",
        started_at_utc="2026-03-04T12:00:02Z",
        finished_at_utc="2026-03-04T12:00:03Z",
        status="success",
        row_count=4,
        error=None,
        db_path=db_path,
    )
    record_collection_symbol_result(
        run_id="run-1",
        symbol="ETHUSDT",
        started_at_utc="2026-03-04T12:00:03Z",
        finished_at_utc="2026-03-04T12:00:04Z",
        status="failed",
        row_count=0,
        error="timeout",
        db_path=db_path,
    )
    finish_collection_run(
        run_id="run-1",
        finished_at_utc="2026-03-04T12:00:05Z",
        status="partial",
        db_path=db_path,
    )

    run = fetch_collection_run("run-1", db_path=db_path)
    assert run is not None
    assert run["status"] == "partial"
    assert run["completed_symbol_count"] == 2
    assert run["successful_symbol_count"] == 1
    assert run["failed_symbol_count"] == 1
    assert run["rows_written"] == 4


def test_snapshot_can_store_collection_provenance(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)
    save_snapshot(
        {
            "ts_utc": "2026-03-04T12:00:00Z",
            "symbol": "BTCUSDT",
            "cohort": "trader",
            "side": "long",
            "position_qty": 1.0,
            "position_usdt": None,
            "avg_entry_price": None,
            "account_count": None,
            "raw_json": "{}",
            "collection_run_id": "run-1",
            "collected_at_utc": "2026-03-04T12:00:03Z",
        },
        db_path=db_path,
    )

    with sqlite3.connect(db_path) as conn:
        result = conn.execute(
            "SELECT collection_run_id, collected_at_utc FROM smart_signal_snapshot"
        ).fetchone()
    assert result == ("run-1", "2026-03-04T12:00:03Z")


def test_interrupt_running_collection_runs_recovers_stale_status(tmp_path: Path) -> None:
    db_path = tmp_path / "smart_signal.sqlite3"
    init_db(db_path)
    create_collection_run(
        run_id="stale-run",
        bucket_ts_utc="2026-03-04T12:00:00Z",
        started_at_utc="2026-03-04T12:00:01Z",
        target_symbol_count=10,
        universe_source="test",
        db_path=db_path,
    )

    updated = interrupt_running_collection_runs(
        finished_at_utc="2026-03-04T12:30:00Z",
        error="unclean exit",
        db_path=db_path,
    )

    run = fetch_collection_run("stale-run", db_path=db_path)
    assert updated == 1
    assert run is not None
    assert run["status"] == "interrupted"
    assert run["error"] == "unclean exit"
