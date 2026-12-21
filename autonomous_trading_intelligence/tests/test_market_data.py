import tempfile
import unittest
from pathlib import Path

from autonomous_trading.market_data import ingest_csv, resample_ohlcv, Candle
from datetime import datetime, timedelta, timezone


class MarketDataTests(unittest.TestCase):
    def write_csv(self, content):
        temp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8")
        temp.write(content)
        temp.close()
        self.addCleanup(lambda: Path(temp.name).unlink(missing_ok=True))
        return temp.name

    def test_ingests_valid_timezone_aware_candles(self):
        path = self.write_csv(
            "timestamp,open,high,low,close,volume\n"
            "2026-01-01T00:00:00Z,100,105,99,103,12\n"
            "2026-01-01T01:00:00+00:00,103,108,101,106,15\n"
        )
        result = ingest_csv(path, expected_interval_seconds=3600)
        self.assertEqual(len(result.candles), 2)
        self.assertTrue(result.report.passed)
        self.assertEqual(result.report.gaps_detected, 0)

    def test_rejects_invalid_ohlc_and_negative_volume(self):
        path = self.write_csv(
            "timestamp,open,high,low,close,volume\n"
            "2026-01-01T00:00:00Z,100,90,95,98,10\n"
            "2026-01-01T01:00:00Z,100,110,90,105,-1\n"
        )
        result = ingest_csv(path)
        self.assertEqual(result.report.rejected_rows, 2)
        self.assertEqual(result.report.invalid_ohlc_rows, 1)
        self.assertEqual(result.report.invalid_volume_rows, 1)

    def test_detects_duplicate_and_out_of_order_rows(self):
        path = self.write_csv(
            "timestamp,open,high,low,close,volume\n"
            "2026-01-01T01:00:00Z,100,105,99,103,12\n"
            "2026-01-01T01:00:00Z,103,108,101,106,15\n"
            "2026-01-01T00:00:00Z,103,108,101,106,15\n"
        )
        result = ingest_csv(path)
        self.assertEqual(result.report.duplicate_timestamps, 1)
        self.assertEqual(result.report.out_of_order_rows, 1)
        self.assertFalse(result.report.passed)

    def test_detects_missing_candle_gap(self):
        path = self.write_csv(
            "timestamp,open,high,low,close,volume\n"
            "2026-01-01T00:00:00Z,100,105,99,103,12\n"
            "2026-01-01T03:00:00Z,103,108,101,106,15\n"
        )
        result = ingest_csv(path, expected_interval_seconds=3600)
        self.assertEqual(result.report.gaps_detected, 2)
        self.assertFalse(result.report.passed)

    def test_rejects_misaligned_or_too_close_timestamps(self):
        path = self.write_csv(
            "timestamp,open,high,low,close,volume\n"
            "2026-01-01T00:00:00Z,100,105,99,103,12\n"
            "2026-01-01T00:30:00Z,100,105,99,103,12\n"
            "2026-01-01T01:00:00.500Z,100,105,99,103,12\n"
        )
        result = ingest_csv(path, expected_interval_seconds=3600)
        self.assertEqual(result.report.rejected_rows, 2)
        self.assertFalse(result.report.passed)
        self.assertTrue(all("interval-aligned" in error for error in result.report.errors))

    def test_weekly_timestamps_use_monday_utc(self):
        path = self.write_csv(
            "timestamp,open,high,low,close,volume\n"
            "2026-01-05T00:00:00Z,100,105,99,103,12\n"
            "2026-01-12T00:00:00Z,100,105,99,103,12\n"
        )
        self.assertTrue(ingest_csv(path, expected_interval_seconds=604800).report.passed)

    def test_missing_timestamp_is_reported_not_crashed(self):
        path = self.write_csv("timestamp,open,high,low,close,volume\n\n,,,,,\n")
        result = ingest_csv(path, expected_interval_seconds=3600)
        self.assertEqual(result.report.rejected_rows, 1)

    def test_resamples_complete_one_minute_bars(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = [
            Candle(start + timedelta(minutes=i), 100 + i, 102 + i,
                   99 + i, 101 + i, 2.0)
            for i in range(5)
        ]
        result = resample_ohlcv(rows, "1m", "5m")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].open, 100)
        self.assertEqual(result[0].close, 105)
        self.assertEqual(result[0].high, 106)
        self.assertEqual(result[0].low, 99)
        self.assertEqual(result[0].volume, 10)

    def test_resampler_drops_incomplete_bucket(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = [
            Candle(start + timedelta(minutes=i), 100, 102, 99, 101, 1)
            for i in range(4)
        ]
        self.assertEqual(resample_ohlcv(rows, "1m", "5m"), ())

    def test_resampler_rejects_non_aligned_source(self):
        start = datetime(2026, 1, 1, 0, 0, 30, tzinfo=timezone.utc)
        rows = [Candle(start, 100, 102, 99, 101, 1)]
        with self.assertRaises(ValueError):
            resample_ohlcv(rows, "1m", "5m")

    def test_rejects_timezone_naive_timestamp(self):
        path = self.write_csv(
            "timestamp,open,high,low,close,volume\n"
            "2026-01-01T00:00:00,100,105,99,103,12\n"
        )
        result = ingest_csv(path)
        self.assertEqual(result.report.rejected_rows, 1)


if __name__ == "__main__":
    unittest.main()
