"""Synthetic network fixtures: these tests are not live-connectivity evidence."""
import json
import hashlib
import socket
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from autonomous_trading.network_diagnostics import (
    ENDPOINTS, _decode_sample, diagnose_endpoint, run_diagnostics,
)


NOW = datetime(2026, 12, 22, 3, 0, 30, tzinfo=timezone.utc)


def _rows(provider):
    rows = []
    for offset in (2, 1, 0):
        timestamp = int((NOW.replace(second=0) - timedelta(minutes=offset)).timestamp())
        if provider == "binance":
            rows.append([timestamp * 1000, "100", "102", "99", "101", "10",
                         timestamp * 1000 + 59_999])
        elif provider == "bybit":
            rows.append([str(timestamp * 1000), "100", "102", "99", "101", "10", "1000"])
        elif provider == "gate":
            rows.append([str(timestamp), "1000", "101", "102", "99", "100", "10"])
        else:
            rows.append([timestamp, 99, 102, 100, 101, 10])
    if provider == "bybit":
        return {"retCode": 0, "result": {"category": "spot", "symbol": "BTCUSDT",
                                          "list": list(reversed(rows))}}
    return rows


@pytest.mark.parametrize("endpoint", ENDPOINTS, ids=lambda item: item.name)
def test_synthetic_provider_samples_require_complete_fresh_candles(endpoint):
    candles = _decode_sample(endpoint, json.dumps(_rows(endpoint.name)).encode(), NOW)
    assert len(candles) == 2
    assert candles[-1].timestamp == NOW.replace(second=0) - timedelta(minutes=1)
    assert candles[0].volume == 10
    with pytest.raises(ValueError, match="stale"):
        _decode_sample(endpoint, json.dumps(_rows(endpoint.name)).encode(), NOW + timedelta(hours=1))


def test_wrong_bybit_symbol_is_not_connectivity_evidence():
    payload = _rows("bybit")
    payload["result"]["symbol"] = "ETHUSDT"
    with pytest.raises(ValueError, match="symbol"):
        _decode_sample(ENDPOINTS[1], json.dumps(payload).encode(), NOW)


def test_missing_candle_is_rejected():
    rows = _rows("binance")
    del rows[1]
    with pytest.raises(ValueError, match="Fewer than two"):
        _decode_sample(ENDPOINTS[0], json.dumps(rows).encode(), NOW)


def test_dns_failure_does_not_infer_tcp_tls_or_http_results():
    with patch("autonomous_trading.network_diagnostics._resolve",
               side_effect=socket.gaierror("resolver unavailable")):
        result, candles = diagnose_endpoint(ENDPOINTS[0], timeout=1)
    assert result["dns"]["status"] == "failed"
    assert all(result[stage]["status"] == "not_attempted"
               for stage in ("tcp", "tls", "http", "market_data"))
    assert candles == []


def test_tcp_failure_does_not_claim_tls_or_http():
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    with patch("autonomous_trading.network_diagnostics._resolve", return_value=addresses), \
            patch("autonomous_trading.network_diagnostics.socket.socket",
                  side_effect=OSError("connection refused")):
        result, candles = diagnose_endpoint(ENDPOINTS[0], timeout=1)
    assert result["dns"]["status"] == "ok"
    assert result["tcp"]["status"] == "failed"
    assert result["tls"]["status"] == "not_attempted"
    assert result["http"]["status"] == "not_attempted"
    assert candles == []


def test_tls_failure_does_not_claim_http():
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    context = MagicMock()
    context.wrap_socket.side_effect = OSError("certificate verification failed")
    with patch("autonomous_trading.network_diagnostics._resolve", return_value=addresses), \
            patch("autonomous_trading.network_diagnostics.socket.socket"), \
            patch("autonomous_trading.network_diagnostics.ssl.create_default_context",
                  return_value=context):
        result, candles = diagnose_endpoint(ENDPOINTS[0], timeout=1)
    assert result["tcp"]["status"] == "ok"
    assert result["tls"]["status"] == "failed"
    assert result["http"]["status"] == "not_attempted"
    assert candles == []


@pytest.mark.parametrize(("status", "classification"), [
    (403, "access_denied_cause_unknown"),
    (451, "legal_restriction_reported"),
])
def test_http_restrictions_do_not_imply_valid_market_data(status, classification):
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    with patch("autonomous_trading.network_diagnostics._resolve", return_value=addresses), \
            patch("autonomous_trading.network_diagnostics.socket.socket"), \
            patch("autonomous_trading.network_diagnostics.ssl.create_default_context"), \
            patch("autonomous_trading.network_diagnostics._request", return_value=(status, b"")):
        result, candles = diagnose_endpoint(ENDPOINTS[0], timeout=1)
    assert result["tls"]["status"] == "ok"
    assert result["http"]["status_code"] == status
    assert result["http"]["classification"] == classification
    assert result["market_data"]["status"] == "not_attempted"
    assert candles == []


def test_only_validated_synthetic_fixture_is_written_to_temporary_sample_dir(tmp_path):
    candles = _decode_sample(ENDPOINTS[0], json.dumps(_rows("binance")).encode(), NOW)
    fixture_result = {
        "market_data": {"status": "validated", "observed_at_utc": NOW.isoformat()}
    }
    with patch("autonomous_trading.network_diagnostics.ENDPOINTS", (ENDPOINTS[0],)), \
            patch("autonomous_trading.network_diagnostics.diagnose_endpoint",
                  return_value=(fixture_result, candles)):
        report = run_diagnostics(sample_dir=tmp_path)
    data = report["providers"][0]["market_data"]
    sample_path = tmp_path / data["sample_file"].split("/")[-1]
    assert hashlib.sha256(sample_path.read_bytes()).hexdigest() == data["sample_sha256"]
    assert json.loads(sample_path.read_text())["provider"] == "binance"
