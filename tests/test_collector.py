from __future__ import annotations

import asyncio

import smart_signal.collector as collector_module
from smart_signal.collector import (
    CapturedPayload,
    _collect_with_retries,
    build_overview_api_url,
    captures_to_rows,
    collect_symbol,
    collect_symbols_with_worker_pages,
    payload_contains_signal_fields,
)


def test_payload_contains_signal_fields_detects_nested_signal_shape() -> None:
    payload = {"data": {"rows": [{"avgEntryPrice": "100", "positionUSDT": "2.1M"}]}}
    assert payload_contains_signal_fields(payload) is True


def test_payload_contains_signal_fields_rejects_unrelated_payload() -> None:
    assert payload_contains_signal_fields({"foo": {"bar": 1}}) is False


def test_captures_to_rows_creates_null_rows_for_failed_parse() -> None:
    capture = CapturedPayload(symbol="BTCUSDT", cohort="trader", raw_json='{"error":"x"}', parsed=None, error="x")
    rows = captures_to_rows("2026-03-04T12:00:00Z", capture, "BTCUSDT")
    assert rows == [
        {
            "ts_utc": "2026-03-04T12:00:00Z",
            "symbol": "BTCUSDT",
            "cohort": "trader",
            "side": "long",
            "position_qty": None,
            "position_usdt": None,
            "avg_entry_price": None,
            "account_count": None,
            "raw_json": '{"error":"x"}',
        },
        {
            "ts_utc": "2026-03-04T12:00:00Z",
            "symbol": "BTCUSDT",
            "cohort": "trader",
            "side": "short",
            "position_qty": None,
            "position_usdt": None,
            "avg_entry_price": None,
            "account_count": None,
            "raw_json": '{"error":"x"}',
        },
    ]


def test_payload_contains_signal_fields_detects_overview_shape() -> None:
    payload = {"data": {"longTradersQty": 1, "shortWhalesQty": 2}}
    assert payload_contains_signal_fields(payload) is True


def test_build_overview_api_url_formats_symbol() -> None:
    assert build_overview_api_url("btcusdt") == (
        "https://www.binance.com/bapi/futures/v1/public/future/smart-money/signal/overview?symbol=BTCUSDT"
    )


def test_collect_with_retries_returns_error_after_symbol_timeout(monkeypatch) -> None:
    async def _hang(*args, **kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr(collector_module, "collect_symbol", _hang)

    result = asyncio.run(
        _collect_with_retries(
            object(),
            "BTCUSDT",
            retries=0,
            semaphore=asyncio.Semaphore(1),
            response_timeout_s=1.0,
            symbol_timeout_s=0.01,
        )
    )

    assert result.symbol == "BTCUSDT"
    assert result.errors
    assert result.started_at_utc is not None
    assert result.collected_at_utc is not None


def test_captures_to_rows_adds_collection_provenance_when_requested() -> None:
    capture = CapturedPayload(symbol="BTCUSDT", cohort="trader", raw_json="{}", parsed=None, error="x")
    rows = captures_to_rows(
        "2026-03-04T12:00:00Z",
        capture,
        "BTCUSDT",
        collection_run_id="run-1",
        collected_at_utc="2026-03-04T12:00:03Z",
    )

    assert {row["collection_run_id"] for row in rows} == {"run-1"}
    assert {row["collected_at_utc"] for row in rows} == {"2026-03-04T12:00:03Z"}


def test_collect_symbol_fetches_overview_once_for_both_cohorts(monkeypatch) -> None:
    calls = 0

    class FakePage:
        url = "https://www.binance.com/test"

        def set_default_navigation_timeout(self, value):
            return None

        def set_default_timeout(self, value):
            return None

        async def goto(self, *args, **kwargs):
            return None

        async def close(self):
            return None

    class FakeContext:
        async def new_page(self):
            return FakePage()

    async def fake_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        return {
            "data": {
                "longTradersQty": 10,
                "shortTradersQty": 5,
                "longWhalesQty": 4,
                "shortWhalesQty": 2,
            }
        }

    monkeypatch.setattr(collector_module, "fetch_overview_payload", fake_fetch)

    result = asyncio.run(collect_symbol(FakeContext(), "BTCUSDT"))

    assert calls == 1
    assert [capture.cohort for capture in result.captures] == ["trader", "whale"]
    assert result.errors == []


def test_worker_pages_are_reused_across_symbols(monkeypatch) -> None:
    pages = []
    fetched_symbols = []

    class FakePage:
        url = "https://www.binance.com/test"

        def __init__(self):
            self.goto_calls = 0
            self.goto_urls = []
            self.closed = False

        def set_default_navigation_timeout(self, value):
            return None

        def set_default_timeout(self, value):
            return None

        async def goto(self, url, **kwargs):
            self.goto_calls += 1
            self.goto_urls.append(url)

        def is_closed(self):
            return self.closed

        async def close(self):
            self.closed = True

    class FakeContext:
        async def new_page(self):
            page = FakePage()
            pages.append(page)
            return page

    async def fake_fetch(page, symbol, **kwargs):
        fetched_symbols.append(symbol)
        await asyncio.sleep(0)
        return {
            "data": {
                "longTradersQty": 10,
                "shortTradersQty": 5,
                "longWhalesQty": 4,
                "shortWhalesQty": 2,
            }
        }

    async def collect_results():
        return [
            result
            async for result in collector_module.collect_symbols_with_worker_pages(
                FakeContext(),
                ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"],
                concurrency=2,
                retries=0,
                response_timeout_s=1,
                symbol_timeout_s=2,
            )
        ]

    monkeypatch.setattr(collector_module, "fetch_overview_payload", fake_fetch)
    results = asyncio.run(collect_results())

    assert len(pages) == 2
    assert [page.goto_calls for page in pages] == [1, 1]
    assert all("/overview?symbol=BTCUSDT" in page.goto_urls[0] for page in pages)
    assert sorted(fetched_symbols) == sorted(result.symbol for result in results)
    assert all(not result.errors for result in results)
    assert all(page.closed for page in pages)


def test_worker_page_bootstrap_failure_returns_all_symbols() -> None:
    class FakePage:
        url = "about:blank"

        def set_default_navigation_timeout(self, value):
            return None

        def set_default_timeout(self, value):
            return None

        async def goto(self, *args, **kwargs):
            raise RuntimeError("bootstrap unavailable")

        async def close(self):
            return None

    class FakeContext:
        async def new_page(self):
            return FakePage()

    async def collect_results():
        return [
            result
            async for result in collect_symbols_with_worker_pages(
                FakeContext(),
                ["BTCUSDT", "ETHUSDT", "SOLUSDT"],
                concurrency=2,
                retries=0,
                response_timeout_s=1,
                symbol_timeout_s=2,
            )
        ]

    results = asyncio.run(collect_results())

    assert sorted(result.symbol for result in results) == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert all("bootstrap unavailable" in result.errors for result in results)


def test_successful_null_payload_is_not_retried(monkeypatch) -> None:
    calls = 0

    class FakePage:
        url = "https://www.binance.com/test"

    async def fake_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        return {"code": "000000", "success": True, "data": None}

    monkeypatch.setattr(collector_module, "fetch_overview_payload", fake_fetch)
    result = asyncio.run(
        collector_module._collect_with_retries_on_page_inner(
            FakePage(),
            "EMPTYUSDT",
            retries=2,
            response_timeout_s=1,
        )
    )

    assert calls == 1
    assert result.retryable is False
    assert result.errors == ["trader overview data unavailable", "whale overview data unavailable"]
