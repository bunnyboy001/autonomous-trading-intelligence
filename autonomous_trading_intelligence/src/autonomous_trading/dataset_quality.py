"""Dataset provenance and research-readiness checks for downloaded OHLCV files."""
from __future__ import annotations

import hashlib
from math import isfinite
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .market_data import ingest_csv

_INTERVAL_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600,
    "8h": 28800, "12h": 43200, "1d": 86400, "3d": 259200,
    "1w": 604800,
}


@dataclass(frozen=True)
class DatasetReadiness:
    ready: bool
    path: str
    symbol: str | None
    interval: str | None
    candles: int
    sha256: str | None
    reasons: tuple[str, ...]


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def assess_dataset(
    csv_path: str | Path,
    *,
    minimum_candles: int = 200,
    maximum_age_intervals: float = 2.5,
    now: datetime | None = None,
) -> DatasetReadiness:
    """Verify manifest provenance, checksum, OHLCV quality and data freshness.

    This is a research-readiness gate, not a guarantee that a dataset is
    representative or suitable for live execution.
    """
    path = Path(csv_path)
    reasons: list[str] = []
    if (minimum_candles < 1 or not isfinite(maximum_age_intervals)
            or maximum_age_intervals <= 0):
        raise ValueError("Readiness thresholds must be positive")
    if not path.is_file():
        return DatasetReadiness(False, str(path), None, None, 0, None,
                                ("CSV dataset file is missing.",))
    manifest_path = path.with_suffix(path.suffix + ".manifest.json")
    if not manifest_path.is_file():
        return DatasetReadiness(False, str(path), None, None, 0, None,
                                ("Dataset provenance manifest is missing.",))
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DatasetReadiness(False, str(path), None, None, 0, None,
                                ("Dataset manifest is unreadable or invalid JSON.",))
    if not isinstance(manifest, dict):
        return DatasetReadiness(False, str(path), None, None, 0, None,
                                ("Dataset manifest must be a JSON object.",))

    symbol = manifest.get("symbol")
    interval = manifest.get("interval")
    expected_hash = manifest.get("sha256")
    actual_hash = sha256_file(path)
    if not isinstance(expected_hash, str) or expected_hash != actual_hash:
        reasons.append("CSV checksum does not match the provenance manifest.")
    if manifest.get("manifest_version") != 1:
        reasons.append("Unsupported or missing manifest version.")
    if manifest.get("file_size_bytes") != path.stat().st_size:
        reasons.append("CSV file size does not match the provenance manifest.")
    if manifest.get("csv_file") != path.name:
        reasons.append("Manifest CSV filename does not match the selected file.")
    if not isinstance(symbol, str) or not symbol:
        reasons.append("Manifest symbol is missing.")
    if not isinstance(interval, str) or interval not in _INTERVAL_SECONDS:
        reasons.append("Manifest interval is unsupported for freshness validation.")
        interval_seconds = None
        interval = None
    else:
        interval_seconds = _INTERVAL_SECONDS[interval]

    try:
        result = ingest_csv(path, expected_interval_seconds=interval_seconds)
    except (OSError, ValueError) as exc:
        reasons.append(f"CSV validation failed: {exc}")
        return DatasetReadiness(False, str(path), symbol, interval, 0,
                                actual_hash, tuple(reasons))

    report = result.report
    if report.rejected_rows or report.duplicate_timestamps or report.out_of_order_rows:
        reasons.append("Dataset contains rejected, duplicate or out-of-order rows.")
    if report.gaps_detected:
        reasons.append(f"Dataset contains {report.gaps_detected} missing interval(s).")
    if len(result.candles) < minimum_candles:
        reasons.append(f"Dataset has {len(result.candles)} candles; {minimum_candles} required.")
    manifest_count = manifest.get("candles_downloaded")
    if manifest_count != len(result.candles):
        reasons.append("Manifest candle count does not match validated CSV rows.")
    if ("candles_requested" in manifest
            and manifest["candles_requested"] != len(result.candles)):
        reasons.append("Dataset does not contain the requested number of candles.")

    if result.candles:
        for field, candle in (("first_candle_utc", result.candles[0]),
                              ("last_candle_utc", result.candles[-1])):
            if field not in manifest:
                continue
            try:
                timestamp = datetime.fromisoformat(manifest[field].replace("Z", "+00:00"))
                if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                    raise ValueError("timezone is required")
            except (TypeError, ValueError, AttributeError):
                reasons.append(f"Manifest {field} is invalid or timezone-naive.")
                continue
            if timestamp.astimezone(timezone.utc) != candle.timestamp:
                reasons.append(f"Manifest {field} does not match the CSV.")

    if result.candles and interval_seconds is not None:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        age = (current.astimezone(timezone.utc) - result.candles[-1].timestamp).total_seconds()
        if age < 0:
            reasons.append("Dataset contains a candle timestamp in the future.")
        elif age < interval_seconds:
            reasons.append("Dataset contains an incomplete latest candle.")
        elif age > interval_seconds * maximum_age_intervals:
            reasons.append("Latest candle is stale for the declared interval.")

    return DatasetReadiness(not reasons, str(path), symbol, interval,
                            len(result.candles), actual_hash, tuple(reasons))
