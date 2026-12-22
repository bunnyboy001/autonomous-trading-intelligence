import unittest
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from autonomous_trading.providers import BinancePublicData, BybitPublicData, MarketDataError
from autonomous_trading.data_pipeline import download_binance_csv, download_bybit_csv


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.provider = BinancePublicData(pause_seconds=0)

    def test_parses_kline_row(self):
        row = [1767225600000, "100", "105", "99", "103", "12"]
        candle = self.provider._to_candle(row)
        self.assertEqual(candle.timestamp, datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(candle.close, 103)

    def test_rejects_invalid_kline(self):
        row = [1767225600000, "100", "90", "95", "98", "10"]
        with self.assertRaises(MarketDataError):
            self.provider._to_candle(row)

    def test_validates_interval_and_limit(self):
        with self.assertRaises(ValueError):
            self.provider.fetch_klines("BTCUSDT", "7m", 10)
        with self.assertRaises(ValueError):
            self.provider.fetch_klines("BTCUSDT", "1h", 2000)

    def test_fetch_klines_uses_read_only_public_endpoint(self):
        fake = [[1767225600000, "100", "105", "99", "103", "12", 1767229199999]]
        with patch.object(self.provider, "_request", return_value=fake) as request:
            candles = self.provider.fetch_klines("BTCUSDT", "1h", 1)
        self.assertEqual(len(candles), 1)
        params = request.call_args.args[0]
        self.assertEqual(params["symbol"], "BTCUSDT")
        self.assertEqual(params["interval"], "1h")

    def test_rejects_nonfinite_and_invalid_low(self):
        for row in (
            [1767225600000, "nan", "105", "99", "103", "12"],
            [1767225600000, "100", "105", "101", "103", "12"],
            [1767225600000, "100", "105", "99", "103", "inf"],
        ):
            with self.subTest(row=row), self.assertRaises(MarketDataError):
                self.provider._to_candle(row)

    def test_rejects_missing_or_invalid_close_time(self):
        rows = (
            [1767225600000, "100", "105", "99", "103", "12"],
            [1767225600000, "100", "105", "99", "103", "12", 1767225599999],
        )
        for row in rows:
            with self.subTest(row=row), patch.object(self.provider, "_request", return_value=[row]):
                with self.assertRaises(MarketDataError):
                    self.provider.fetch_klines("BTCUSDT", "1h", 1)

    def test_fetch_klines_excludes_forming_candle(self):
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        start = (now_ms // 60_000) * 60_000
        closed = [start - 60_000, "100", "105", "99", "103", "12", start - 1]
        forming = [start, "103", "108", "101", "106", "15", start + 59_999]
        with patch.object(self.provider, "_request", return_value=[closed, forming]):
            candles = self.provider.fetch_klines("BTCUSDT", "1m", 2)
        self.assertEqual(len(candles), 1)
        self.assertEqual(candles[0].close, 103)

    def test_one_minute_close_time_must_match_interval(self):
        row = [1767225600000, "100", "105", "99", "103", "12", 1767225601000]
        with patch.object(self.provider, "_request", return_value=[row]):
            with self.assertRaisesRegex(MarketDataError, "one-minute interval"):
                self.provider.fetch_klines("BTCUSDT", "1m", 1)

    def test_download_writes_manifest_and_validated_csv(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import json
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = tuple(
            __import__("autonomous_trading.market_data", fromlist=["Candle"]).Candle(
                start.replace(hour=i), 100, 105, 99, 103, 12
            )
            for i in range(3)
        )
        with TemporaryDirectory() as directory:
            target = Path(directory) / "BTCUSDT_1h.csv"
            with patch("autonomous_trading.data_pipeline.BinancePublicData.fetch_history",
                       return_value=rows):
                result = download_binance_csv("BTCUSDT", "1h", 3, target)
            manifest_path = Path(result["manifest_path"])
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["candles_downloaded"], 3)
            self.assertEqual(manifest["candles_requested"], 3)
            self.assertTrue(target.exists())
            self.assertEqual(manifest["quality"]["gaps_detected"], 0)

    def test_download_rejects_short_history_without_overwriting_existing_data(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from autonomous_trading.market_data import Candle

        rows = (Candle(datetime(2026, 1, 1, tzinfo=timezone.utc), 100, 105, 99, 103, 12),)
        with TemporaryDirectory() as directory:
            target = Path(directory) / "history.csv"
            manifest = target.with_suffix(".csv.manifest.json")
            target.write_text("existing csv", encoding="utf-8")
            manifest.write_text("existing manifest", encoding="utf-8")
            with patch("autonomous_trading.data_pipeline.BinancePublicData.fetch_history",
                       return_value=rows):
                with self.assertRaisesRegex(RuntimeError, "Incomplete history"):
                    download_binance_csv("BTCUSDT", "1h", 2, target)
            self.assertEqual(target.read_text(encoding="utf-8"), "existing csv")
            self.assertEqual(manifest.read_text(encoding="utf-8"), "existing manifest")

    def test_download_invalid_history_preserves_prior_files(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from autonomous_trading.market_data import Candle

        rows = (
            Candle(datetime(2026, 1, 1, 0, 30, tzinfo=timezone.utc), 100, 105, 99, 103, 12),
            Candle(datetime(2026, 1, 1, 1, 30, tzinfo=timezone.utc), 100, 105, 99, 103, 12),
        )
        with TemporaryDirectory() as directory:
            target = Path(directory) / "history.csv"
            manifest = target.with_suffix(".csv.manifest.json")
            target.write_text("existing csv", encoding="utf-8")
            manifest.write_text("existing manifest", encoding="utf-8")
            with patch("autonomous_trading.data_pipeline.BinancePublicData.fetch_history",
                       return_value=rows):
                with self.assertRaisesRegex(RuntimeError, "strict validation"):
                    download_binance_csv("BTCUSDT", "1h", 2, target)
            self.assertEqual(target.read_text(encoding="utf-8"), "existing csv")
            self.assertEqual(manifest.read_text(encoding="utf-8"), "existing manifest")
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()),
                             ["history.csv", "history.csv.manifest.json"])

    def test_download_rejects_incomplete_current_candle(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from autonomous_trading.market_data import Candle

        rows = (Candle(datetime.now(timezone.utc), 100, 105, 99, 103, 12),)
        with TemporaryDirectory() as directory:
            target = Path(directory) / "history.csv"
            with patch("autonomous_trading.data_pipeline.BinancePublicData.fetch_history",
                       return_value=rows):
                with self.assertRaisesRegex(RuntimeError, "incomplete, future"):
                    download_binance_csv("BTCUSDT", "1h", 1, target)
            self.assertFalse(target.exists())

    def test_fetch_history_paginates_backwards_from_latest_page(self):
        from autonomous_trading.market_data import Candle
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        newest_page = tuple(
            Candle(start.replace(hour=0) + __import__("datetime").timedelta(hours=i + 1000),
                   100, 105, 99, 103, 12)
            for i in range(1000)
        )
        older_page = (Candle(start + __import__("datetime").timedelta(hours=999),
                             100, 105, 99, 103, 12),)
        with patch.object(self.provider, "fetch_klines", side_effect=[newest_page, older_page]) as fetch:
            candles = self.provider.fetch_history("BTCUSDT", "1h", 1001)
        self.assertEqual(len(candles), 1001)
        self.assertLess(candles[0].timestamp, candles[-1].timestamp)
        self.assertEqual(fetch.call_args.kwargs["end_time_ms"],
                         int(newest_page[0].timestamp.timestamp() * 1000) - 1)

    def test_fetch_history_rejects_more_than_ten_thousand(self):
        with self.assertRaises(ValueError):
            self.provider.fetch_history("BTCUSDT", "1h", 10001)

    def test_fetch_history_requests_extra_row_for_forming_candle(self):
        from autonomous_trading.market_data import Candle
        candle = Candle(datetime(2026, 1, 1, tzinfo=timezone.utc), 100, 105, 99, 103, 12)
        with patch.object(self.provider, "fetch_klines", return_value=(candle,)) as fetch:
            self.assertEqual(self.provider.fetch_history("BTCUSDT", "1h", 1), (candle,))
        self.assertEqual(fetch.call_args.args[2], 2)

    def test_fetch_last_price_parses_public_ticker(self):
        with patch.object(self.provider, "_request_payload", return_value={"symbol": "BTCUSDT", "price": "65000.5"}):
            self.assertEqual(self.provider.fetch_last_price("BTCUSDT"), 65000.5)

    def test_fetch_instrument_spec_uses_exchange_filters_and_explicit_cost_assumptions(self):
        payload = {"symbols": [{"symbol": "BTCUSDT", "status": "TRADING", "filters": [
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            {"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001", "maxQty": "9000"},
        ]}]}
        with patch.object(self.provider, "_request_payload", return_value=payload):
            spec = self.provider.fetch_instrument_spec("BTCUSDT", fee_rate=0.001, slippage_rate=0.0005)
        self.assertEqual(spec.tick_size, 0.01)
        self.assertEqual(spec.quantity_step, 0.00001)
        self.assertEqual(spec.fee_rate, 0.001)
        self.assertEqual(spec.slippage_rate, 0.0005)

    def test_request_retries_transient_network_failure_with_bounded_attempts(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return b'{"ok": true}'

        provider = BinancePublicData(
            pause_seconds=0, max_attempts_per_host=2,
            retry_backoff_seconds=0, max_retry_delay_seconds=0,
        )
        provider.BASE_URLS = ("https://one.example",)
        with patch("autonomous_trading.providers.urlopen",
                   side_effect=[URLError("temporary"), Response()]) as request, \
                patch("autonomous_trading.providers.time.sleep") as sleep:
            self.assertEqual(provider._request_payload("/test", {}), {"ok": True})
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(0)

    def test_request_falls_back_to_another_public_host(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return b'{"price": "1"}'

        provider = BinancePublicData(pause_seconds=0, max_attempts_per_host=1)
        provider.BASE_URLS = ("https://one.example", "https://two.example")
        with patch("autonomous_trading.providers.urlopen",
                   side_effect=[URLError("unavailable"), Response()]) as request:
            self.assertEqual(
                provider._request_payload("/ticker", {"symbol": "BTCUSDT"}),
                {"price": "1"},
            )
        self.assertEqual(request.call_count, 2)

    def test_request_does_not_retry_permanent_client_errors(self):
        provider = BinancePublicData(pause_seconds=0, max_attempts_per_host=3)
        provider.BASE_URLS = ("https://one.example",)
        error = HTTPError("https://one.example/test", 400, "bad request", None, None)
        with patch("autonomous_trading.providers.urlopen", side_effect=error) as request:
            with self.assertRaisesRegex(MarketDataError, "HTTP 400"):
                provider._request_payload("/test", {})
        self.assertEqual(request.call_count, 1)

    def test_rate_limit_retry_after_is_capped(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return b'{"ok": true}'

        provider = BinancePublicData(
            pause_seconds=0, max_attempts_per_host=2,
            max_retry_delay_seconds=1.5,
        )
        provider.BASE_URLS = ("https://one.example",)
        rate_limited = HTTPError(
            "https://one.example/test", 429, "rate limited", None, None
        )
        rate_limited.headers = {"Retry-After": "30"}
        with patch("autonomous_trading.providers.urlopen",
                   side_effect=[rate_limited, Response()]), \
                patch("autonomous_trading.providers.time.sleep") as sleep:
            self.assertEqual(provider._request_payload("/test", {}), {"ok": True})
        sleep.assert_called_once_with(1.5)

    def test_bybit_kline_parses_reverse_order_and_excludes_forming_candle(self):
        provider = BybitPublicData()
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        current_hour_ms = now_ms // 3_600_000 * 3_600_000
        older = current_hour_ms - 3_600_000
        rows = [
            [str(current_hour_ms), "102", "104", "101", "103", "12", "1236"],
            [str(older), "100", "103", "99", "102", "10", "1020"],
        ]
        with patch.object(provider, "_request_payload", return_value={
            "retCode": 0, "result": {"category": "spot", "symbol": "BTCUSDT", "list": rows},
        }) as request:
            candles = provider.fetch_klines("BTCUSDT", "1h", 2)
        self.assertEqual(len(candles), 1)
        self.assertEqual(candles[0].open, 100)
        self.assertEqual(candles[0].timestamp.timestamp() * 1000, older)
        params = request.call_args.args[1]
        self.assertEqual(params["category"], "spot")
        self.assertEqual(params["interval"], "60")

    def test_bybit_kline_rejects_bad_schema_and_unsupported_interval(self):
        provider = BybitPublicData()
        with patch.object(provider, "_request_payload", return_value={
            "retCode": 0, "result": {"category": "spot", "symbol": "BTCUSDT", "list": "not-a-list"},
        }):
            with self.assertRaisesRegex(MarketDataError, "must be an array"):
                provider.fetch_klines("BTCUSDT", "1h", 5)
        with self.assertRaisesRegex(ValueError, "Unsupported Bybit interval"):
            provider.fetch_klines("BTCUSDT", "3d", 5)

    def test_bybit_public_ticker_and_spot_filters_are_validated(self):
        provider = BybitPublicData()
        with patch.object(provider, "_request_payload", return_value={
            "retCode": 0, "result": {"category": "spot", "list": [
                {"symbol": "BTCUSDT", "lastPrice": "65000.5"}
            ]},
        }):
            self.assertEqual(provider.fetch_last_price("BTCUSDT"), 65000.5)
        instrument_payload = {"retCode": 0, "result": {"category": "spot", "list": [{
            "symbol": "BTCUSDT", "status": "Trading",
            "priceFilter": {"tickSize": "0.01"},
            "lotSizeFilter": {
                "basePrecision": "0.00001", "minOrderQty": "0.00001",
                "maxMarketOrderQty": "9000", "minOrderAmt": "5",
            },
        }]}}
        with patch.object(provider, "_request_payload", return_value=instrument_payload):
            spec = provider.fetch_instrument_spec(
                "BTCUSDT", fee_rate=0.001, slippage_rate=0.0005
            )
        self.assertEqual(spec.tick_size, 0.01)
        self.assertEqual(spec.quantity_step, 0.00001)
        self.assertEqual(spec.fee_rate, 0.001)
        self.assertEqual(spec.slippage_rate, 0.0005)
        self.assertEqual(spec.minimum_notional, 5)

    def test_bybit_spot_filters_fail_closed_when_notional_is_missing(self):
        provider = BybitPublicData()
        payload = {"result": {"category": "spot", "list": [{
            "symbol": "BTCUSDT", "status": "Trading",
            "priceFilter": {"tickSize": "0.01"},
            "lotSizeFilter": {
                "basePrecision": "0.00001", "minOrderQty": "0.00001",
                "maxMarketOrderQty": "9000",
            },
        }]}}
        with patch.object(provider, "_request_payload", return_value=payload):
            with self.assertRaisesRegex(MarketDataError, "instrument filters"):
                provider.fetch_instrument_spec("BTCUSDT")

    def test_ticker_and_candle_responses_must_match_requested_symbol(self):
        with patch.object(self.provider, "_request_payload", return_value={
            "symbol": "ETHUSDT", "price": "100",
        }):
            with self.assertRaisesRegex(MarketDataError, "requested symbol"):
                self.provider.fetch_last_price("BTCUSDT")
        provider = BybitPublicData()
        with patch.object(provider, "_request_payload", return_value={
            "result": {"category": "spot", "symbol": "ETHUSDT", "list": []},
        }):
            with self.assertRaisesRegex(MarketDataError, "requested spot symbol"):
                provider.fetch_klines("BTCUSDT")

    def test_bybit_history_paginates_before_oldest_timestamp(self):
        from datetime import timedelta
        from autonomous_trading.market_data import Candle
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        newest = tuple(
            Candle(start + timedelta(hours=1000 + i), 100, 105, 99, 103, 12)
            for i in range(1000)
        )
        older = (Candle(start + timedelta(hours=999), 100, 105, 99, 103, 12),)
        provider = BybitPublicData()
        with patch.object(provider, "fetch_klines", side_effect=[newest, older]) as fetch:
            result = provider.fetch_history("BTCUSDT", "1h", 1001)
        self.assertEqual(len(result), 1001)
        self.assertLess(result[0].timestamp, result[-1].timestamp)
        self.assertEqual(
            fetch.call_args.kwargs["end_time_ms"],
            int(newest[0].timestamp.timestamp() * 1000) - 1,
        )

    def test_bybit_download_manifest_identifies_source_and_checksum(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from datetime import timedelta
        import hashlib
        import json
        from autonomous_trading.market_data import Candle

        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = tuple(
            Candle(start + timedelta(hours=i), 100, 105, 99, 103, 12)
            for i in range(3)
        )
        with TemporaryDirectory() as directory:
            target = Path(directory) / "BTCUSDT_1h.csv"
            with patch.object(BybitPublicData, "fetch_history", return_value=rows):
                result = download_bybit_csv("BTCUSDT", "1h", 3, target)
            manifest = json.loads(Path(result["manifest_path"]).read_text(encoding="utf-8"))
            self.assertEqual(manifest["provider"], "Bybit public spot REST API")
            self.assertIn("bybit", manifest["source_documentation"])
            self.assertEqual(
                manifest["sha256"],
                hashlib.sha256(target.read_bytes()).hexdigest(),
            )


if __name__ == "__main__":
    unittest.main()
