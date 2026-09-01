"""SQLite persistence helpers."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable, Iterator


DEFAULT_DB_PATH = Path("data") / "smart_signal.sqlite3"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS smart_signal_snapshot (
    ts_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    cohort TEXT NOT NULL,
    side TEXT NOT NULL,
    position_qty REAL,
    position_usdt REAL,
    avg_entry_price REAL,
    account_count REAL,
    collection_run_id TEXT,
    collected_at_utc TEXT,
    raw_json TEXT,
    PRIMARY KEY (ts_utc, symbol, cohort, side)
);

CREATE TABLE IF NOT EXISTS futures_price_snapshot (
    ts_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    last_price REAL,
    event_time_ms INTEGER,
    raw_json TEXT,
    PRIMARY KEY (ts_utc, symbol)
);

CREATE TABLE IF NOT EXISTS futures_open_interest_snapshot (
    ts_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    open_interest REAL,
    oi_usdt REAL,
    time_ms INTEGER,
    raw_json TEXT,
    PRIMARY KEY (ts_utc, symbol)
);

CREATE TABLE IF NOT EXISTS collection_run (
    run_id TEXT PRIMARY KEY,
    bucket_ts_utc TEXT NOT NULL,
    started_at_utc TEXT NOT NULL,
    finished_at_utc TEXT,
    status TEXT NOT NULL,
    universe_source TEXT,
    target_symbol_count INTEGER NOT NULL,
    completed_symbol_count INTEGER NOT NULL DEFAULT 0,
    successful_symbol_count INTEGER NOT NULL DEFAULT 0,
    failed_symbol_count INTEGER NOT NULL DEFAULT 0,
    rows_written INTEGER NOT NULL DEFAULT 0,
    error TEXT
);

CREATE TABLE IF NOT EXISTS collection_symbol_result (
    run_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    started_at_utc TEXT,
    finished_at_utc TEXT NOT NULL,
    status TEXT NOT NULL,
    row_count INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    PRIMARY KEY (run_id, symbol),
    FOREIGN KEY (run_id) REFERENCES collection_run(run_id)
);
"""

INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_smart_signal_symbol_ts
    ON smart_signal_snapshot(symbol, ts_utc DESC);
CREATE INDEX IF NOT EXISTS idx_smart_signal_collection_run
    ON smart_signal_snapshot(collection_run_id);
CREATE INDEX IF NOT EXISTS idx_collection_run_bucket
    ON collection_run(bucket_ts_utc DESC);
"""

UPSERT_SQL = """
INSERT INTO smart_signal_snapshot (
    ts_utc,
    symbol,
    cohort,
    side,
    position_qty,
    position_usdt,
    avg_entry_price,
    account_count,
    collection_run_id,
    collected_at_utc,
    raw_json
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(ts_utc, symbol, cohort, side) DO UPDATE SET
    position_qty = excluded.position_qty,
    position_usdt = excluded.position_usdt,
    avg_entry_price = excluded.avg_entry_price,
    account_count = excluded.account_count,
    collection_run_id = excluded.collection_run_id,
    collected_at_utc = excluded.collected_at_utc,
    raw_json = excluded.raw_json;
"""

PRICE_UPSERT_SQL = """
INSERT INTO futures_price_snapshot (
    ts_utc,
    symbol,
    last_price,
    event_time_ms,
    raw_json
) VALUES (?, ?, ?, ?, ?)
ON CONFLICT(ts_utc, symbol) DO UPDATE SET
    last_price = excluded.last_price,
    event_time_ms = excluded.event_time_ms,
    raw_json = excluded.raw_json;
"""

OPEN_INTEREST_UPSERT_SQL = """
INSERT INTO futures_open_interest_snapshot (
    ts_utc,
    symbol,
    open_interest,
    oi_usdt,
    time_ms,
    raw_json
) VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT(ts_utc, symbol) DO UPDATE SET
    open_interest = excluded.open_interest,
    oi_usdt = excluded.oi_usdt,
    time_ms = excluded.time_ms,
    raw_json = excluded.raw_json;
"""


@dataclass(slots=True)
class SnapshotRecord:
    ts_utc: str
    symbol: str
    cohort: str
    side: str
    position_qty: float | None
    position_usdt: float | None
    avg_entry_price: float | None
    account_count: float | None
    raw_json: str | None
    collection_run_id: str | None = None
    collected_at_utc: str | None = None

    @classmethod
    def from_mapping(cls, payload: dict) -> "SnapshotRecord":
        """Create a strongly-typed record from a dict-like payload."""
        return cls(
            ts_utc=payload["ts_utc"],
            symbol=payload["symbol"],
            cohort=payload["cohort"],
            side=payload["side"],
            position_qty=payload.get("position_qty"),
            position_usdt=payload.get("position_usdt"),
            avg_entry_price=payload.get("avg_entry_price"),
            account_count=payload.get("account_count"),
            raw_json=payload.get("raw_json"),
            collection_run_id=payload.get("collection_run_id"),
            collected_at_utc=payload.get("collected_at_utc"),
        )

    def as_sql_params(self) -> tuple:
        return (
            self.ts_utc,
            self.symbol,
            self.cohort,
            self.side,
            self.position_qty,
            self.position_usdt,
            self.avg_entry_price,
            self.account_count,
            self.collection_run_id,
            self.collected_at_utc,
            self.raw_json,
        )

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class PriceSnapshotRecord:
    ts_utc: str
    symbol: str
    last_price: float | None
    event_time_ms: int | None
    raw_json: str | None

    @classmethod
    def from_mapping(cls, payload: dict) -> "PriceSnapshotRecord":
        return cls(
            ts_utc=payload["ts_utc"],
            symbol=payload["symbol"],
            last_price=payload.get("last_price"),
            event_time_ms=payload.get("event_time_ms"),
            raw_json=payload.get("raw_json"),
        )

    def as_sql_params(self) -> tuple[str, str, float | None, int | None, str | None]:
        return (
            self.ts_utc,
            self.symbol,
            self.last_price,
            self.event_time_ms,
            self.raw_json,
        )


@dataclass(slots=True)
class OpenInterestSnapshotRecord:
    ts_utc: str
    symbol: str
    open_interest: float | None
    oi_usdt: float | None
    time_ms: int | None
    raw_json: str | None

    @classmethod
    def from_mapping(cls, payload: dict) -> "OpenInterestSnapshotRecord":
        return cls(
            ts_utc=payload["ts_utc"],
            symbol=payload["symbol"],
            open_interest=payload.get("open_interest"),
            oi_usdt=payload.get("oi_usdt"),
            time_ms=payload.get("time_ms"),
            raw_json=payload.get("raw_json"),
        )

    def as_sql_params(self) -> tuple[str, str, float | None, float | None, int | None, str | None]:
        return (
            self.ts_utc,
            self.symbol,
            self.open_interest,
            self.oi_usdt,
            self.time_ms,
            self.raw_json,
        )


def floor_utc_to_5m(dt: datetime | None = None) -> str:
    """Return an ISO8601 UTC timestamp rounded down to the nearest 5 minutes."""
    current = dt or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    else:
        current = current.astimezone(UTC)
    floored = current.replace(minute=(current.minute // 5) * 5, second=0, microsecond=0)
    return floored.isoformat().replace("+00:00", "Z")


def ensure_parent_dir(db_path: str | Path) -> Path:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def connect(db_path: str | Path = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    path = ensure_parent_dir(db_path)
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> None:
    with connect(db_path) as conn:
        _ensure_schema(conn)


def coerce_raw_json(raw_payload: str | dict | list | None) -> str | None:
    if raw_payload is None or isinstance(raw_payload, str):
        return raw_payload
    return json.dumps(raw_payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def save_snapshot(
    record: SnapshotRecord | dict,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> None:
    save_snapshots([record], db_path=db_path)


def save_snapshots(
    records: Iterable[SnapshotRecord | dict],
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    prepared: list[SnapshotRecord] = []
    for record in records:
        snapshot = record if isinstance(record, SnapshotRecord) else SnapshotRecord.from_mapping(record)
        prepared.append(
            SnapshotRecord(
                ts_utc=snapshot.ts_utc,
                symbol=snapshot.symbol,
                cohort=snapshot.cohort,
                side=snapshot.side,
                position_qty=snapshot.position_qty,
                position_usdt=snapshot.position_usdt,
                avg_entry_price=snapshot.avg_entry_price,
                account_count=snapshot.account_count,
                raw_json=coerce_raw_json(snapshot.raw_json),
                collection_run_id=snapshot.collection_run_id,
                collected_at_utc=snapshot.collected_at_utc,
            )
        )

    if not prepared:
        return 0

    with connect(db_path) as conn:
        _ensure_schema(conn)
        conn.executemany(UPSERT_SQL, [record.as_sql_params() for record in prepared])
    return len(prepared)


def fetch_latest_ts(db_path: str | Path = DEFAULT_DB_PATH) -> str | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT MAX(ts_utc) AS ts_utc FROM smart_signal_snapshot").fetchone()
    if row is None:
        return None
    return row["ts_utc"]


def fetch_latest_market_ts(db_path: str | Path = DEFAULT_DB_PATH, *, min_symbol_count: int = 2) -> str | None:
    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT ss.ts_utc
            FROM smart_signal_snapshot AS ss
            LEFT JOIN collection_run AS cr
                ON cr.run_id = ss.collection_run_id
            WHERE ss.collection_run_id IS NULL
                OR cr.status IN ('completed', 'partial')
            GROUP BY ss.ts_utc
            HAVING COUNT(DISTINCT ss.symbol) >= ?
            ORDER BY ss.ts_utc DESC
            LIMIT 1
            """,
            (min_symbol_count,),
        ).fetchone()
    if row is not None:
        return row["ts_utc"]
    return fetch_latest_ts(db_path=db_path)


def fetch_distinct_symbols(db_path: str | Path = DEFAULT_DB_PATH) -> list[str]:
    with connect(db_path) as conn:
        rows = conn.execute("SELECT DISTINCT symbol FROM smart_signal_snapshot ORDER BY symbol").fetchall()
    return [str(row["symbol"]) for row in rows if row["symbol"]]


def save_price_snapshot(
    record: PriceSnapshotRecord | dict,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> None:
    save_price_snapshots([record], db_path=db_path)


def save_price_snapshots(
    records: Iterable[PriceSnapshotRecord | dict],
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    prepared: list[PriceSnapshotRecord] = []
    for record in records:
        snapshot = record if isinstance(record, PriceSnapshotRecord) else PriceSnapshotRecord.from_mapping(record)
        prepared.append(
            PriceSnapshotRecord(
                ts_utc=snapshot.ts_utc,
                symbol=snapshot.symbol,
                last_price=snapshot.last_price,
                event_time_ms=snapshot.event_time_ms,
                raw_json=coerce_raw_json(snapshot.raw_json),
            )
        )

    if not prepared:
        return 0

    with connect(db_path) as conn:
        _ensure_schema(conn)
        conn.executemany(PRICE_UPSERT_SQL, [record.as_sql_params() for record in prepared])
    return len(prepared)


def save_open_interest_snapshot(
    record: OpenInterestSnapshotRecord | dict,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> None:
    save_open_interest_snapshots([record], db_path=db_path)


def save_open_interest_snapshots(
    records: Iterable[OpenInterestSnapshotRecord | dict],
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    prepared: list[OpenInterestSnapshotRecord] = []
    for record in records:
        snapshot = record if isinstance(record, OpenInterestSnapshotRecord) else OpenInterestSnapshotRecord.from_mapping(record)
        prepared.append(
            OpenInterestSnapshotRecord(
                ts_utc=snapshot.ts_utc,
                symbol=snapshot.symbol,
                open_interest=snapshot.open_interest,
                oi_usdt=snapshot.oi_usdt,
                time_ms=snapshot.time_ms,
                raw_json=coerce_raw_json(snapshot.raw_json),
            )
        )

    if not prepared:
        return 0

    with connect(db_path) as conn:
        _ensure_schema(conn)
        conn.executemany(OPEN_INTEREST_UPSERT_SQL, [record.as_sql_params() for record in prepared])
    return len(prepared)


def create_collection_run(
    *,
    run_id: str,
    bucket_ts_utc: str,
    started_at_utc: str,
    target_symbol_count: int,
    universe_source: str | None,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> None:
    with connect(db_path) as conn:
        _ensure_schema(conn)
        conn.execute(
            """
            INSERT INTO collection_run (
                run_id, bucket_ts_utc, started_at_utc, status,
                universe_source, target_symbol_count
            ) VALUES (?, ?, ?, 'running', ?, ?)
            """,
            (run_id, bucket_ts_utc, started_at_utc, universe_source, target_symbol_count),
        )


def record_collection_symbol_result(
    *,
    run_id: str,
    symbol: str,
    started_at_utc: str | None,
    finished_at_utc: str,
    status: str,
    row_count: int,
    error: str | None,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> None:
    with connect(db_path) as conn:
        _ensure_schema(conn)
        conn.execute(
            """
            INSERT INTO collection_symbol_result (
                run_id, symbol, started_at_utc, finished_at_utc,
                status, row_count, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, symbol) DO UPDATE SET
                started_at_utc = excluded.started_at_utc,
                finished_at_utc = excluded.finished_at_utc,
                status = excluded.status,
                row_count = excluded.row_count,
                error = excluded.error
            """,
            (run_id, symbol.upper(), started_at_utc, finished_at_utc, status, row_count, error),
        )
        conn.execute(
            """
            UPDATE collection_run
            SET completed_symbol_count = (
                    SELECT COUNT(*) FROM collection_symbol_result WHERE run_id = ?
                ),
                successful_symbol_count = (
                    SELECT COUNT(*) FROM collection_symbol_result
                    WHERE run_id = ? AND status = 'success'
                ),
                failed_symbol_count = (
                    SELECT COUNT(*) FROM collection_symbol_result
                    WHERE run_id = ? AND status != 'success'
                ),
                rows_written = (
                    SELECT COALESCE(SUM(row_count), 0) FROM collection_symbol_result WHERE run_id = ?
                )
            WHERE run_id = ?
            """,
            (run_id, run_id, run_id, run_id, run_id),
        )


def finish_collection_run(
    *,
    run_id: str,
    finished_at_utc: str,
    status: str,
    error: str | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> None:
    with connect(db_path) as conn:
        conn.execute(
            """
            UPDATE collection_run
            SET finished_at_utc = ?, status = ?, error = ?
            WHERE run_id = ?
            """,
            (finished_at_utc, status, error, run_id),
        )


def interrupt_running_collection_runs(
    *,
    finished_at_utc: str,
    error: str,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    with connect(db_path) as conn:
        cursor = conn.execute(
            """
            UPDATE collection_run
            SET finished_at_utc = ?, status = 'interrupted', error = ?
            WHERE status = 'running'
            """,
            (finished_at_utc, error),
        )
    return cursor.rowcount


def fetch_collection_run(run_id: str, db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM collection_run WHERE run_id = ?", (run_id,)).fetchone()
    return dict(row) if row is not None else None


def fetch_latest_collection_run(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        if not _table_exists(conn, "collection_run"):
            return None
        row = conn.execute(
            "SELECT * FROM collection_run ORDER BY started_at_utc DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row is not None else None


def fetch_previous_ts(ts_utc: str, db_path: str | Path = DEFAULT_DB_PATH) -> str | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT MAX(ts_utc) AS ts_utc FROM smart_signal_snapshot WHERE ts_utc < ?",
            (ts_utc,),
        ).fetchone()
    if row is None:
        return None
    return row["ts_utc"]


def fetch_snapshots(
    *,
    db_path: str | Path = DEFAULT_DB_PATH,
    ts_utc: str | None = None,
    symbol: str | None = None,
    cohort: str | None = None,
    side: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    where_clauses: list[str] = []
    params: list[Any] = []

    if ts_utc:
        where_clauses.append("ts_utc = ?")
        params.append(ts_utc)
    if symbol:
        where_clauses.append("symbol = ?")
        params.append(symbol.upper())
    if cohort:
        where_clauses.append("cohort = ?")
        params.append(cohort.lower())
    if side:
        where_clauses.append("side = ?")
        params.append(side.lower())

    params.append(limit)

    with connect(db_path) as conn:
        account_count_select = "account_count" if _column_exists(conn, "smart_signal_snapshot", "account_count") else "NULL AS account_count"
        query = f"""
        SELECT ts_utc, symbol, cohort, side, position_qty, position_usdt, avg_entry_price, {account_count_select}, raw_json
        FROM smart_signal_snapshot
        """
        if where_clauses:
            query += " WHERE " + " AND ".join(where_clauses)
        query += " ORDER BY ts_utc DESC, symbol, cohort, side LIMIT ?"
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def fetch_latest_pivot(
    *,
    db_path: str | Path = DEFAULT_DB_PATH,
    symbol: str | None = None,
    limit: int = 100,
    sort_by: str = "symbol",
    sort_order: str = "asc",
    min_position_qty: float | None = None,
) -> list[dict[str, Any]]:
    latest_ts = fetch_latest_market_ts(db_path=db_path)
    if latest_ts is None:
        return []

    previous_ts = fetch_previous_ts(latest_ts, db_path=db_path)
    latest_rows = fetch_pivot_by_ts(db_path=db_path, ts_utc=latest_ts, symbol=symbol, limit=5000)
    previous_rows = fetch_pivot_by_ts(db_path=db_path, ts_utc=previous_ts, symbol=symbol, limit=5000) if previous_ts else []
    previous_by_symbol = {row["symbol"]: row for row in previous_rows}

    enriched = [enrich_pivot_row(row, previous_by_symbol.get(row["symbol"])) for row in latest_rows]
    if min_position_qty is not None:
        enriched = [
            row
            for row in enriched
            if max(
                row.get("trader_long_qty") or 0.0,
                row.get("trader_short_qty") or 0.0,
                row.get("whale_long_qty") or 0.0,
                row.get("whale_short_qty") or 0.0,
            )
            >= min_position_qty
        ]

    reverse = sort_order.lower() == "desc"
    non_null = [row for row in enriched if row.get(sort_by) is not None]
    null_rows = [row for row in enriched if row.get(sort_by) is None]
    non_null.sort(key=lambda row: row.get(sort_by), reverse=reverse)
    return [*non_null, *null_rows][:limit]


def fetch_pivot_by_ts(
    *,
    db_path: str | Path = DEFAULT_DB_PATH,
    ts_utc: str | None,
    symbol: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if ts_utc is None:
        return []

    params: list[Any] = [ts_utc]
    symbol_clause = ""
    if symbol:
        symbol_clause = " AND ss.symbol = ?"
        params.append(symbol.upper())

    params.append(limit)

    with connect(db_path) as conn:
        oi_select, oi_join = _open_interest_query_parts(conn)
        query = f"""
        SELECT
            ss.ts_utc,
            ss.symbol,
            MAX(CASE WHEN cohort = 'trader' AND side = 'long' THEN position_qty END) AS trader_long_qty,
            MAX(CASE WHEN cohort = 'trader' AND side = 'short' THEN position_qty END) AS trader_short_qty,
            MAX(CASE WHEN cohort = 'whale' AND side = 'long' THEN position_qty END) AS whale_long_qty,
            MAX(CASE WHEN cohort = 'whale' AND side = 'short' THEN position_qty END) AS whale_short_qty,
            MAX(CASE WHEN cohort = 'trader' AND side = 'long' THEN account_count END) AS trader_long_accounts,
            MAX(CASE WHEN cohort = 'trader' AND side = 'short' THEN account_count END) AS trader_short_accounts,
            MAX(CASE WHEN cohort = 'whale' AND side = 'long' THEN account_count END) AS whale_long_accounts,
            MAX(CASE WHEN cohort = 'whale' AND side = 'short' THEN account_count END) AS whale_short_accounts,
            MAX(CASE WHEN cohort = 'trader' AND side = 'long' THEN avg_entry_price END) AS trader_long_avg_entry_price,
            MAX(CASE WHEN cohort = 'trader' AND side = 'short' THEN avg_entry_price END) AS trader_short_avg_entry_price,
            MAX(CASE WHEN cohort = 'whale' AND side = 'long' THEN avg_entry_price END) AS whale_long_avg_entry_price,
            MAX(CASE WHEN cohort = 'whale' AND side = 'short' THEN avg_entry_price END) AS whale_short_avg_entry_price,
            {oi_select}
        FROM smart_signal_snapshot AS ss
        {oi_join}
        WHERE ss.ts_utc = ? {symbol_clause}
        GROUP BY ss.ts_utc, ss.symbol
        ORDER BY ss.symbol
        LIMIT ?
        """
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def _open_interest_query_parts(conn: sqlite3.Connection) -> tuple[str, str]:
    if not _table_exists(conn, "futures_open_interest_snapshot"):
        return (
            "NULL AS oi_open_interest, NULL AS oi_usdt, NULL AS oi_time_ms",
            "",
        )
    return (
        "MAX(oi.open_interest) AS oi_open_interest, MAX(oi.oi_usdt) AS oi_usdt, MAX(oi.time_ms) AS oi_time_ms",
        """
        LEFT JOIN futures_open_interest_snapshot AS oi
            ON oi.ts_utc = ss.ts_utc
            AND oi.symbol = ss.symbol
        """,
    )


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
    return row is not None


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    if not _table_exists(conn, table):
        return False
    return column in {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def fetch_symbol_timeseries(
    *,
    db_path: str | Path = DEFAULT_DB_PATH,
    symbol: str,
    limit: int = 120,
) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        oi_select, oi_join = _open_interest_query_parts(conn)
        query = f"""
        SELECT
            ss.ts_utc,
            ss.symbol,
            MAX(CASE WHEN cohort = 'trader' AND side = 'long' THEN position_qty END) AS trader_long_qty,
            MAX(CASE WHEN cohort = 'trader' AND side = 'short' THEN position_qty END) AS trader_short_qty,
            MAX(CASE WHEN cohort = 'whale' AND side = 'long' THEN position_qty END) AS whale_long_qty,
            MAX(CASE WHEN cohort = 'whale' AND side = 'short' THEN position_qty END) AS whale_short_qty,
            MAX(CASE WHEN cohort = 'trader' AND side = 'long' THEN account_count END) AS trader_long_accounts,
            MAX(CASE WHEN cohort = 'trader' AND side = 'short' THEN account_count END) AS trader_short_accounts,
            MAX(CASE WHEN cohort = 'whale' AND side = 'long' THEN account_count END) AS whale_long_accounts,
            MAX(CASE WHEN cohort = 'whale' AND side = 'short' THEN account_count END) AS whale_short_accounts,
            MAX(CASE WHEN cohort = 'trader' AND side = 'long' THEN avg_entry_price END) AS trader_long_avg_entry_price,
            MAX(CASE WHEN cohort = 'trader' AND side = 'short' THEN avg_entry_price END) AS trader_short_avg_entry_price,
            MAX(CASE WHEN cohort = 'whale' AND side = 'long' THEN avg_entry_price END) AS whale_long_avg_entry_price,
            MAX(CASE WHEN cohort = 'whale' AND side = 'short' THEN avg_entry_price END) AS whale_short_avg_entry_price,
            {oi_select}
        FROM smart_signal_snapshot AS ss
        {oi_join}
        WHERE ss.symbol = ?
        GROUP BY ss.ts_utc, ss.symbol
        ORDER BY ss.ts_utc DESC
        LIMIT ?
        """
        rows = conn.execute(query, (symbol.upper(), limit)).fetchall()

    descending = [dict(row) for row in rows]
    descending.reverse()

    enriched: list[dict[str, Any]] = []
    previous: dict[str, Any] | None = None
    for row in descending:
        enriched_row = enrich_pivot_row(row, previous)
        enriched.append(enriched_row)
        previous = row
    return enriched


def enrich_pivot_row(row: dict[str, Any], previous_row: dict[str, Any] | None = None) -> dict[str, Any]:
    trader_long = row.get("trader_long_qty")
    trader_short = row.get("trader_short_qty")
    whale_long = row.get("whale_long_qty")
    whale_short = row.get("whale_short_qty")
    whale_long_accounts = row.get("whale_long_accounts")
    whale_short_accounts = row.get("whale_short_accounts")
    trader_long_accounts = row.get("trader_long_accounts")
    trader_short_accounts = row.get("trader_short_accounts")
    trader_net_qty = _difference_if_complete(trader_long, trader_short)
    whale_net_qty = _difference_if_complete(whale_long, whale_short)

    enriched = dict(row)
    enriched["trader_long_short_ratio"] = _safe_divide(trader_long, trader_short)
    enriched["whale_long_short_ratio"] = _safe_divide(whale_long, whale_short)
    enriched["P_whale_position_long_short_ratio"] = enriched["whale_long_short_ratio"]
    enriched["A_whale_account_long_short_ratio"] = _safe_divide(whale_long_accounts, whale_short_accounts)
    enriched["G_trader_account_long_short_ratio"] = _safe_divide(trader_long_accounts, trader_short_accounts)
    enriched["G_market_account_long_short_ratio"] = enriched["G_trader_account_long_short_ratio"]
    enriched["C_whale_average_position_ratio"] = _safe_divide(
        enriched["P_whale_position_long_short_ratio"],
        enriched["A_whale_account_long_short_ratio"],
    )
    enriched["C_whale_capital_concentration"] = enriched["C_whale_average_position_ratio"]
    enriched["SMR_smart_money_ratio"] = enriched["whale_long_short_ratio"]
    enriched["combined_group_long_short_ratio"] = _safe_divide(
        _sum_if_complete(trader_long, whale_long),
        _sum_if_complete(trader_short, whale_short),
    )
    enriched["market_long_short_ratio"] = enriched["combined_group_long_short_ratio"]
    enriched["trader_net_qty"] = trader_net_qty
    enriched["whale_net_qty"] = whale_net_qty

    for key in (
        "trader_long_qty",
        "trader_short_qty",
        "whale_long_qty",
        "whale_short_qty",
    ):
        previous_value = previous_row.get(key) if previous_row else None
        enriched[f"{key}_change_rate"] = _change_rate(row.get(key), previous_value)

    previous_whale_net_qty = None
    if previous_row:
        previous_whale_net_qty = _difference_if_complete(
            previous_row.get("whale_long_qty"),
            previous_row.get("whale_short_qty"),
        )
    enriched["SMFlow_whale_net_qty_delta"] = _delta(whale_net_qty, previous_whale_net_qty)
    enriched["SMFlow_whale_net_qty_flow_rate"] = _safe_divide(
        enriched["SMFlow_whale_net_qty_delta"],
        _average_total_position(row, previous_row),
    )
    previous_oi = previous_row.get("oi_open_interest") if previous_row else None
    previous_oi_usdt = previous_row.get("oi_usdt") if previous_row else None
    enriched["oi_open_interest_change_rate"] = _change_rate(row.get("oi_open_interest"), previous_oi)
    enriched["oi_usdt_change_rate"] = _change_rate(row.get("oi_usdt"), previous_oi_usdt)

    return enriched


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.executescript(SCHEMA_SQL)
    _ensure_column(conn, "smart_signal_snapshot", "position_qty", "REAL")
    _ensure_column(conn, "smart_signal_snapshot", "account_count", "REAL")
    _ensure_column(conn, "smart_signal_snapshot", "collection_run_id", "TEXT")
    _ensure_column(conn, "smart_signal_snapshot", "collected_at_utc", "TEXT")
    conn.executescript(INDEX_SQL)


def _safe_divide(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator in (None, 0):
        return None
    return numerator / denominator


def _change_rate(current: float | None, previous: float | None) -> float | None:
    if current is None or previous in (None, 0):
        return None
    return (current - previous) / previous


def _delta(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None:
        return None
    return current - previous


def _difference_if_complete(left: float | None, right: float | None) -> float | None:
    if left is None or right is None:
        return None
    return left - right


def _sum_if_complete(*values: float | None) -> float | None:
    if any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)


def _average_total_position(row: dict[str, Any], previous_row: dict[str, Any] | None) -> float | None:
    current_total = _total_position(row)
    previous_total = _total_position(previous_row) if previous_row else None
    if current_total is None and previous_total is None:
        return None
    if current_total is None:
        return previous_total
    if previous_total is None:
        return current_total
    return (current_total + previous_total) / 2


def _total_position(row: dict[str, Any] | None) -> float | None:
    if row is None:
        return None
    values = [row.get(key) for key in ("whale_long_qty", "whale_short_qty")]
    if any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)
