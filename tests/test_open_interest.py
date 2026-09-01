from __future__ import annotations

import asyncio

import pytest

from smart_signal.open_interest import build_open_interest_url, collect_open_interest_rows, create_open_interest_provider, parse_open_interest_payload


def test_build_open_interest_url_formats_symbol() -> None:
    assert build_open_interest_url("btcusdt") == "https://fapi.binance.com/fapi/v1/openInterest?symbol=BTCUSDT"


def test_parse_open_interest_payload_computes_oi_usdt() -> None:
    snapshot = parse_open_interest_payload(
        {
            "symbol": "BTCUSDT",
            "openInterest": "123.45",
            "time": 1710000000000,
        },
        last_price="68000.10",
    )

    assert snapshot is not None
    assert snapshot.symbol == "BTCUSDT"
    assert snapshot.open_interest == 123.45
    assert snapshot.oi_usdt == 8394612.345
    assert snapshot.time_ms == 1710000000000


def test_create_open_interest_provider_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="unsupported open interest provider"):
        create_open_interest_provider("paid-feed")


def test_collect_open_interest_rows_skips_disabled_provider() -> None:
    rows, failures = asyncio.run(
        collect_open_interest_rows(
            ["BTCUSDT"],
            ts_utc="2026-03-04T12:00:00Z",
            provider_name="disabled",
        )
    )

    assert rows == []
    assert failures == []
