import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from autonomous_trading.data_pipeline import download_binance_csv
from autonomous_trading.dataset_quality import assess_dataset, sha256_file
from autonomous_trading.market_data import Candle


class DatasetQualityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "BTCUSDT_1h.csv"
        self.timestamps = [datetime(2025, 1, 1, h, tzinfo=timezone.utc) for h in range(24)]
        with self.path.open("w", encoding="utf-8") as f:
            f.write("timestamp,open,high,low,close,volume\n")
            for i, ts in enumerate(self.timestamps):
                f.write(f"{ts.isoformat()},{100+i},{102+i},{99+i},{101+i},10\n")
        digest = sha256_file(self.path)
        manifest = {
            "manifest_version": 1, "provider": "test public data", "symbol": "BTCUSDT",
            "interval": "1h", "candles_downloaded": 24, "csv_file": self.path.name,
            "sha256": digest, "file_size_bytes": self.path.stat().st_size,
        }
        self.manifest_path = self.path.with_suffix(self.path.suffix + ".manifest.json")
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_valid_dataset_passes_when_minimum_and_freshness_are_met(self):
        now = datetime(2025, 1, 2, 0, 30, tzinfo=timezone.utc)
        result = assess_dataset(self.path, minimum_candles=20, now=now)
        self.assertTrue(result.ready, result.reasons)
        self.assertEqual(result.candles, 24)

    def test_tampered_csv_fails_checksum(self):
        with self.path.open("a", encoding="utf-8") as f:
            f.write("2025-01-02T00:00:00+00:00,100,101,99,100,1\n")
        result = assess_dataset(self.path, minimum_candles=20,
                                now=datetime(2025, 1, 2, 0, 30, tzinfo=timezone.utc))
        self.assertFalse(result.ready)
        self.assertTrue(any("checksum" in reason for reason in result.reasons))

    def test_stale_dataset_fails(self):
        now = datetime(2025, 1, 3, tzinfo=timezone.utc)
        result = assess_dataset(self.path, minimum_candles=20, now=now)
        self.assertFalse(result.ready)
        self.assertTrue(any("stale" in reason for reason in result.reasons))

    def test_missing_manifest_fails_closed(self):
        self.manifest_path.unlink()
        result = assess_dataset(self.path, minimum_candles=20)
        self.assertFalse(result.ready)
        self.assertIn("Dataset provenance manifest is missing.", result.reasons)

    def test_incomplete_latest_candle_is_not_research_ready(self):
        result = assess_dataset(
            self.path, minimum_candles=20,
            now=datetime(2025, 1, 1, 23, 30, tzinfo=timezone.utc),
        )
        self.assertFalse(result.ready)
        self.assertTrue(any("incomplete" in reason for reason in result.reasons))

    def test_inconsistent_requested_count_and_boundaries_fail(self):
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        manifest.update({
            "candles_requested": 25,
            "first_candle_utc": "2025-01-01T01:00:00+00:00",
            "last_candle_utc": "2025-01-01T23:00:00",
        })
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        result = assess_dataset(
            self.path, minimum_candles=20,
            now=datetime(2025, 1, 2, 0, 30, tzinfo=timezone.utc),
        )
        self.assertFalse(result.ready)
        self.assertTrue(any("requested number" in reason for reason in result.reasons))
        self.assertTrue(any("first_candle_utc" in reason for reason in result.reasons))
        self.assertTrue(any("last_candle_utc" in reason for reason in result.reasons))

    def test_non_object_manifest_fails_closed(self):
        self.manifest_path.write_text("[]", encoding="utf-8")
        result = assess_dataset(self.path)
        self.assertFalse(result.ready)
        self.assertIn("Dataset manifest must be a JSON object.", result.reasons)


if __name__ == "__main__":
    unittest.main()
