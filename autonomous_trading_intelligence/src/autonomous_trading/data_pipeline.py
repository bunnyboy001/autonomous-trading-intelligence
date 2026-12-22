"""Download, validate and document public crypto OHLCV datasets."""

from __future__ import annotations

import csv
import json
import hashlib
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .market_data import ingest_csv
from .providers import BinancePublicData, BybitPublicData


INTERVAL_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600,
    "8h": 28800, "12h": 43200, "1d": 86400, "3d": 259200,
    "1w": 604800,
}


def _download_provider_csv(
    provider,
    symbol: str,
    interval: str,
    total_candles: int,
    output_path: str | Path,
    interval_seconds: dict[str, int],
    provider_name: str,
    endpoint_class: str,
) -> dict:
    if interval not in interval_seconds:
        raise ValueError(f"Unsupported fixed-duration interval for {provider_name}: {interval}")
    candles = provider.fetch_history(symbol, interval, total_candles)
    if not candles:
        raise RuntimeError("Provider returned no completed candles")
    if len(candles) != total_candles:
        raise RuntimeError(
            f"Incomplete history: requested {total_candles} candles, received {len(candles)}"
        )
    observed = datetime.now(timezone.utc)
    if any(candle.timestamp.tzinfo is None or candle.timestamp.utcoffset() is None
           or (observed - candle.timestamp.astimezone(timezone.utc)).total_seconds()
           < interval_seconds[interval] for candle in candles):
        raise RuntimeError("Provider returned an incomplete, future or timezone-naive candle")

    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = destination.with_suffix(destination.suffix + ".manifest.json")
    temp_csv = None
    temp_manifest = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", newline="", encoding="utf-8", dir=destination.parent,
            prefix=".ati-candles-", suffix=".tmp", delete=False,
        ) as handle:
            temp_csv = Path(handle.name)
            writer = csv.writer(handle)
            writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
            for candle in candles:
                writer.writerow([
                    candle.timestamp.isoformat(), candle.open, candle.high,
                    candle.low, candle.close, candle.volume
                ])
        validation = ingest_csv(temp_csv, expected_interval_seconds=INTERVAL_SECONDS[interval])
        if not validation.report.passed:
            raise RuntimeError(f"Downloaded data failed strict validation: {validation.report}")

        digest = hashlib.sha256(temp_csv.read_bytes()).hexdigest()
        manifest = {
            "manifest_version": 1,
            "provider": provider_name,
            "endpoint_class": endpoint_class,
            "source_documentation": (
                "https://bybit-exchange.github.io/docs/v5/market/kline"
                if provider_name.startswith("Bybit")
                else "https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints"
            ),
            "symbol": symbol.upper(),
            "interval": interval,
            "candles_requested": total_candles,
            "candles_downloaded": len(candles),
            "first_candle_utc": candles[0].timestamp.isoformat(),
            "last_candle_utc": candles[-1].timestamp.isoformat(),
            "downloaded_at_utc": observed.isoformat(),
            "csv_file": destination.name,
            "sha256": digest,
            "file_size_bytes": temp_csv.stat().st_size,
            "quality": {
                "rows_read": validation.report.rows_read,
                "candles_accepted": validation.report.candles_accepted,
                "rejected_rows": validation.report.rejected_rows,
                "gaps_detected": validation.report.gaps_detected,
            },
            "limitations": [
                "Public spot OHLCV only; no order book, trades, funding, options or broker execution.",
                "Only completed candles are retained.",
                "Provider history and symbol availability can change.",
            ],
        }
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=destination.parent,
            prefix=".ati-manifest-", suffix=".tmp", delete=False,
        ) as handle:
            temp_manifest = Path(handle.name)
            json.dump(manifest, handle, indent=2, sort_keys=True)
            handle.write("\n")
        temp_csv.replace(destination)
        temp_manifest.replace(manifest_path)
    finally:
        if temp_csv is not None:
            temp_csv.unlink(missing_ok=True)
        if temp_manifest is not None:
            temp_manifest.unlink(missing_ok=True)
    return {
        "symbol": symbol.upper(),
        "interval": interval,
        "candles_downloaded": len(candles),
        "output_path": str(destination),
        "manifest_path": str(manifest_path),
        "quality_report": validation.report,
    }


def download_binance_csv(
    symbol: str,
    interval: str,
    total_candles: int,
    output_path: str | Path,
) -> dict:
    """Download Binance completed candles with a source manifest and checksum."""
    return _download_provider_csv(
        BinancePublicData(), symbol, interval, total_candles, output_path,
        INTERVAL_SECONDS, "Binance public spot REST API", "public_klines_read_only",
    )


def download_bybit_csv(
    symbol: str,
    interval: str,
    total_candles: int,
    output_path: str | Path,
) -> dict:
    """Download Bybit completed spot candles with a source manifest and checksum."""
    return _download_provider_csv(
        BybitPublicData(), symbol, interval, total_candles, output_path,
        {name: seconds for name, (_, seconds) in BybitPublicData.INTERVALS.items()},
        BybitPublicData.provider_name,
        "public_spot_kline_read_only",
    )
