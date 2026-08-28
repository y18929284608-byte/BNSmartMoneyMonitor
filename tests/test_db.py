from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from smart_signal.db import fetch_distinct_symbols, fetch_latest_pivot, floor_utc_to_5m, init_db, save_price_snapshot, save_snapshot, save_snapshots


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
    assert row["C_whale_capital_concentration"] == 1
    assert row["SMR_smart_money_ratio"] == 3
    assert row["SMFlow_whale_net_qty_delta"] == 20
    assert row["SMFlow_whale_net_qty_flow_rate"] == 0.2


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
