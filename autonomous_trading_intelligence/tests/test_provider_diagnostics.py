"""Synthetic endpoint fixtures only; none of these tests establish connectivity."""
import json
import socket
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit
from unittest.mock import MagicMock, patch

import pytest
import websocket

from autonomous_trading.market_data import Candle
from autonomous_trading.providers import MarketDataError
from autonomous_trading.provider_diagnostics import (
    VENUES, _decode_websocket_payload, _direct_http, _probe_websocket, _resolve_cached,
    diagnose_public_providers, parse_rest_candles,
)
from autonomous_trading.provider_registry import ProviderCapabilityRegistry
from autonomous_trading.cli import _provider_diagnostics_verified


def _times(observed):
    minute = observed.replace(second=0, microsecond=0)
    return [int((minute - timedelta(minutes=offset)).timestamp()) for offset in (3, 2, 1)]


def _rest_payload(venue, asset, observed):
    times = _times(observed)
    if venue.name == "binance":
        return [[t * 1000, "100", "103", "99", "101", "10",
                 t * 1000 + 59999] for t in times]
    if venue.name == "bybit":
        return {"retCode": 0, "result": {
            "category": "spot", "symbol": venue.symbols[asset],
            "list": [[str(t * 1000), "100", "103", "99", "101", "10", "1000"]
                     for t in reversed(times)],
        }}
    if venue.name == "kraken":
        pair = {"BTC": "XXBTZUSD", "ETH": "XETHZUSD", "SOL": "SOLUSD"}[asset]
        return {"error": [], "result": {
            pair: [[t, "100", "103", "99", "101", "101", "10", 2] for t in times],
            "last": times[-1],
        }}
    return [[t, "99", "103", "100", "101", "10"] for t in reversed(times)]


def _asset_from_path(venue, path):
    if venue.name in ("binance", "bybit"):
        symbol = parse_qs(urlsplit(path).query)["symbol"][0]
        return next(asset for asset, market in venue.symbols.items() if market == symbol)
    if venue.name == "kraken":
        pair = parse_qs(urlsplit(path).query)["pair"][0]
        return {"XBTUSD": "BTC", "ETHUSD": "ETH", "SOLUSD": "SOL"}[pair]
    product = urlsplit(path).path.rsplit("/", 2)[-2]
    return next(asset for asset, market in venue.symbols.items() if market == product)


@pytest.mark.parametrize("venue", VENUES, ids=lambda item: item.name)
def test_rest_adapters_validate_completed_candles_and_source_symbol(venue):
    now = datetime.now(timezone.utc)
    candles = parse_rest_candles(venue, "BTC", _rest_payload(venue, "BTC", now), now)
    assert len(candles) == 3
    assert candles[-1].timestamp == datetime.fromtimestamp(_times(now)[-1], timezone.utc)
    assert candles[-1].close == 101


def test_rest_parser_rejects_wrong_bybit_market_identity_and_duplicate_rows():
    venue = next(item for item in VENUES if item.name == "bybit")
    now = datetime.now(timezone.utc)
    payload = _rest_payload(venue, "BTC", now)
    payload["result"]["symbol"] = "ETHUSDT"
    with pytest.raises(MarketDataError, match="symbol/category"):
        parse_rest_candles(venue, "BTC", payload, now)

    venue = next(item for item in VENUES if item.name == "binance")
    payload = _rest_payload(venue, "BTC", now)
    payload.append(payload[-1])
    with pytest.raises(MarketDataError, match="duplicate"):
        parse_rest_candles(venue, "BTC", payload, now)


def test_rest_parser_rejects_gap_and_incomplete_latest_candle():
    venue = next(item for item in VENUES if item.name == "binance")
    now = datetime.now(timezone.utc)
    payload = _rest_payload(venue, "BTC", now)
    del payload[1]
    with pytest.raises(MarketDataError, match="gap|Fewer"):
        parse_rest_candles(venue, "BTC", payload, now)
    payload = _rest_payload(venue, "BTC", now)
    current_minute = int(now.replace(second=0, microsecond=0).timestamp())
    payload.append([current_minute * 1000, "100", "103", "99", "101", "10",
                    current_minute * 1000 + 59999])
    assert len(parse_rest_candles(venue, "BTC", payload, now)) == 3


def test_websocket_candle_formats_and_completion_flags_are_validated():
    now = datetime.now(timezone.utc)
    current_minute = int(now.replace(second=0, microsecond=0).timestamp())
    binance = next(item for item in VENUES if item.name == "binance")
    event = {
        "e": "kline", "E": int(now.timestamp() * 1000), "s": "BTCUSDT",
        "k": {"s": "BTCUSDT", "i": "1m", "t": current_minute * 1000,
              "T": current_minute * 1000 + 59999, "o": "100", "h": "103",
              "l": "99", "c": "101", "v": "10", "x": False},
    }
    kind, candle, complete = _decode_websocket_payload(binance, "BTC", event, now)
    assert (kind, candle.close, complete) == ("validated", 101, False)

    bybit = next(item for item in VENUES if item.name == "bybit")
    event = {"topic": "kline.1.BTCUSDT", "data": [{
        "start": str(current_minute * 1000), "open": "100", "high": "103",
        "low": "99", "close": "101", "volume": "10", "confirm": False,
    }]}
    assert _decode_websocket_payload(bybit, "BTC", event, now)[2] is False
    event["data"][0]["confirm"] = "false"
    with pytest.raises(MarketDataError, match="confirmation"):
        _decode_websocket_payload(bybit, "BTC", event, now)

    kraken = next(item for item in VENUES if item.name == "kraken")
    timestamp = now.replace(second=0, microsecond=0).isoformat().replace("+00:00", "Z")
    event = {"channel": "ohlc", "data": [{
        "symbol": "BTC/USD", "interval": 1, "interval_begin": timestamp,
        "open": "100", "high": "103", "low": "99", "close": "101",
        "volume": "10",
    }]}
    assert _decode_websocket_payload(kraken, "BTC", event, now)[0] == "validated"


def test_websocket_rejects_wrong_symbol_invalid_ohlc_and_stale_data():
    venue = next(item for item in VENUES if item.name == "coinbase")
    now = datetime.now(timezone.utc)
    with pytest.raises(MarketDataError, match="must be an object"):
        _decode_websocket_payload(venue, "BTC", [], now)
    start = int(now.replace(second=0, microsecond=0).timestamp()) // 300 * 300
    payload = {"channel": "candles", "events": [{"candles": [{
        "product_id": "ETH-USD", "start": str(start), "open": "100",
        "high": "103", "low": "99", "close": "101", "volume": "10",
    }]}]}
    assert _decode_websocket_payload(venue, "BTC", payload, now)[0] == "other_symbol"
    payload["events"][0]["candles"][0]["product_id"] = "BTC-USD"
    payload["events"][0]["candles"][0]["low"] = "104"
    with pytest.raises(MarketDataError, match="OHLCV"):
        _decode_websocket_payload(venue, "BTC", payload, now)

    payload["events"][0]["candles"][0]["low"] = "99"
    payload["events"][0]["candles"][0]["start"] = str(start - 900)
    with pytest.raises(MarketDataError, match="stale"):
        _decode_websocket_payload(venue, "BTC", payload, now)


def test_direct_rest_and_websocket_dns_failures_do_not_claim_later_stages():
    venue = VENUES[0]
    with patch("autonomous_trading.provider_diagnostics._resolve",
               side_effect=socket.gaierror("name resolution failed")):
        rest, body = _direct_http(venue.rest_host, "/api/v3/klines", .1)
        stream = _probe_websocket(venue, "BTC", .1)
    assert body is None
    assert rest["dns"]["status"] == "failed"
    assert all(rest[name]["status"] == "not_attempted"
               for name in ("tcp", "tls", "http", "market_data"))
    assert stream["dns"]["status"] == "failed"
    assert all(stream[name]["status"] == "not_attempted"
               for name in ("tcp", "tls", "websocket", "subscription", "market_data"))


def test_implicit_stream_timeout_preserves_validated_forming_event():
    venue = VENUES[0]
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    connection = MagicMock()
    connection.getstatus.return_value = 101
    connection.recv_data.side_effect = [
        (websocket.ABNF.OPCODE_TEXT, b'{}'), websocket.WebSocketTimeoutException("timed out"),
    ]
    candle = Candle(datetime.now(timezone.utc), 100, 103, 99, 101, 10)
    with patch("autonomous_trading.provider_diagnostics._resolve", return_value=addresses), \
            patch("autonomous_trading.provider_diagnostics.socket.socket"), \
            patch("autonomous_trading.provider_diagnostics.ssl.create_default_context"), \
            patch("autonomous_trading.provider_diagnostics.websocket.create_connection",
                  return_value=connection), \
            patch("autonomous_trading.provider_diagnostics._ws_payload_symbol",
                  return_value=("validated", candle, False)):
        result = _probe_websocket(venue, "BTC", 1)
    assert result["websocket"]["status_code"] == 101
    assert result["subscription"]["status"] == "implicit_path_subscription"
    assert result["market_data"]["status"] == "validated"
    assert result["market_data"]["complete"] is False
    assert result["observation_end"]["status"] == "timeout"
    connection.close.assert_called_once()


def test_dns_results_are_cached_per_host_during_diagnostic():
    cache = {}
    with patch("autonomous_trading.provider_diagnostics._resolve",
               side_effect=socket.gaierror("name resolution failed")) as resolve:
        for _ in range(2):
            with pytest.raises(socket.gaierror):
                _resolve_cached("market.invalid", .1, cache)
    resolve.assert_called_once_with("market.invalid", .1)


def test_diagnostic_cli_requires_rest_and_websocket_market_payloads():
    rest_asset = {"market_data": {"status": "validated"}}
    websocket_asset = {
        "websocket": {"status": "connected"},
        "subscription": {"status": "acknowledged"},
        "market_data": {"status": "validated"},
    }
    report = {"provider_reports": [{
        "rest_by_asset": {"BTC": rest_asset},
        "websocket_by_asset": {"BTC": websocket_asset},
    }]}
    assert _provider_diagnostics_verified(report)
    report["provider_reports"][0]["websocket_by_asset"]["BTC"]["market_data"]["status"] = "not_attempted"
    assert not _provider_diagnostics_verified(report)


@pytest.mark.parametrize(("coinbase_price", "expected_status"), [
    (101, "consistent"),
    (150, "conflict"),
])
def test_multi_provider_report_compares_same_quote_sources_and_persists_health(
    tmp_path, coinbase_price, expected_status,
):
    now = datetime.now(timezone.utc)
    venues_by_host = {venue.rest_host: venue for venue in VENUES}
    registry = ProviderCapabilityRegistry(tmp_path / "providers.sqlite")

    def fake_http(host, path, timeout, dns_cache=None):
        venue = venues_by_host[host]
        asset = _asset_from_path(venue, path)
        payload = _rest_payload(venue, asset, now)
        if venue.name == "coinbase":
            scale = coinbase_price / 101
            payload = [[row[0], str(float(row[1]) * scale), str(float(row[2]) * scale),
                        str(float(row[3]) * scale), str(float(row[4]) * scale), row[5]]
                       for row in payload]
        return ({
            "host": host, "path": path,
            "dns": {"status": "ok"}, "tcp": {"status": "ok"},
            "tls": {"status": "ok"}, "http": {"status": "ok"},
            "market_data": {"status": "not_attempted"},
        }, json.dumps(payload).encode())

    def fake_ws(venue, asset, timeout, dns_cache=None):
        return {
            "host": venue.websocket_host, "url": venue.websocket_url,
            "dns": {"status": "ok"}, "tcp": {"status": "ok"},
            "tls": {"status": "ok"}, "websocket": {"status": "connected"},
            "subscription": {"status": "acknowledged"},
            "market_data": {"status": "validated", "data_sha256": "synthetic-test-only"},
        }

    with patch("autonomous_trading.provider_diagnostics._direct_http", side_effect=fake_http), \
            patch("autonomous_trading.provider_diagnostics._probe_websocket", side_effect=fake_ws):
        report = diagnose_public_providers(timeout=.1, registry=registry)
    comparisons = {(item["quote_currency"], item["asset"]): item
                   for item in report["same_quote_comparisons"]}
    assert comparisons[("USDT", "BTC")]["overlapping_candles"] == 3
    assert comparisons[("USD", "BTC")]["overlapping_candles"] == 3
    assert comparisons[("USD", "BTC")]["status"] == expected_status
    assert not any(item["quote_currency"] == "USD"
                   and "binance" in item["providers"] for item in report["same_quote_comparisons"])
    assert len(registry.list_health()) == 24
    assert all(item.state.value == "HEALTHY" for item in registry.list_health()), [
        (item.provider, item.transport, item.symbol, item.reason)
        for item in registry.list_health() if item.state.value != "HEALTHY"
    ]


def test_dns_failure_reason_is_persisted_without_claiming_later_stages(tmp_path):
    registry = ProviderCapabilityRegistry(tmp_path / "providers.sqlite")
    with patch("autonomous_trading.provider_diagnostics._resolve",
               side_effect=socket.gaierror("name resolution failed")):
        report = diagnose_public_providers(timeout=.1, registry=registry)
    assert all(
        item.reason == "dns_failure" for item in registry.list_health()
    )
    assert all(
        result["market_data"]["status"] == "not_attempted"
        for venue in report["provider_reports"]
        for result in venue["rest_by_asset"].values()
    )
