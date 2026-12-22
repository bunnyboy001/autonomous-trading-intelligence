import json
import socket
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
import websocket

from autonomous_trading.cli import run_cli
from autonomous_trading.live_feed import FeedCycle
from autonomous_trading.websocket_diagnostics import diagnose_websocket


def test_dns_failure_does_not_claim_connection():
    with patch("autonomous_trading.websocket_diagnostics._resolve",
               side_effect=socket.gaierror("offline")):
        result = diagnose_websocket()
    assert result["dns"]["status"] == "failed"
    assert all(result[stage]["status"] == "not_attempted" for stage in (
        "tcp", "tls", "websocket", "subscription", "market_data"
    ))


def test_tcp_failure_does_not_claim_tls_or_subscription():
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    candidate = MagicMock()
    candidate.connect.side_effect = OSError("connection refused")
    with patch("autonomous_trading.websocket_diagnostics._resolve", return_value=addresses), \
         patch("autonomous_trading.websocket_diagnostics.socket.socket", return_value=candidate):
        result = diagnose_websocket()
    assert result["dns"]["status"] == "ok"
    assert result["tcp"]["status"] == "failed"
    assert result["tls"]["status"] == "not_attempted"
    assert result["subscription"]["status"] == "not_attempted"


def test_tls_failure_does_not_claim_websocket_or_subscription():
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    context = MagicMock()
    context.wrap_socket.side_effect = OSError("TLS failure")
    with patch("autonomous_trading.websocket_diagnostics._resolve", return_value=addresses), \
         patch("autonomous_trading.websocket_diagnostics.socket.socket"), \
         patch("autonomous_trading.websocket_diagnostics.ssl.create_default_context",
               return_value=context):
        result = diagnose_websocket()
    assert result["tcp"]["status"] == "ok"
    assert result["tls"]["status"] == "failed"
    assert result["websocket"]["status"] == "not_attempted"
    assert result["subscription"]["status"] == "not_attempted"


def test_synthetic_diagnostic_distinguishes_subscription_and_forming_data():
    now = datetime.now(timezone.utc)
    start = int(now.replace(second=0, microsecond=0).timestamp() * 1000)
    payload = {
        "e": "kline", "E": int(now.timestamp() * 1000), "s": "BTCUSDT",
        "k": {"t": start, "T": start + 59999, "s": "BTCUSDT", "i": "1m",
              "o": "100", "h": "101", "l": "99", "c": "100", "v": "10",
              "x": False},
    }
    connection = MagicMock()
    connection.recv_data.side_effect = [
        (websocket.ABNF.OPCODE_TEXT, '{"result": null, "id": 1}'),
        (websocket.ABNF.OPCODE_TEXT, json.dumps(payload)),
    ]
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    with patch("autonomous_trading.websocket_diagnostics._resolve", return_value=addresses), \
         patch("autonomous_trading.websocket_diagnostics.socket.socket"), \
         patch("autonomous_trading.websocket_diagnostics.ssl.create_default_context"), \
         patch("autonomous_trading.websocket_diagnostics.websocket.create_connection",
               return_value=connection):
        result = diagnose_websocket()
    assert result["subscription"]["status"] == "acknowledged"
    assert result["market_data"]["status"] == "validated_forming"
    connection.close.assert_called_once()


def test_synthetic_subscription_rejection_does_not_claim_market_data():
    connection = MagicMock()
    connection.recv_data.return_value = (
        websocket.ABNF.OPCODE_TEXT, '{"id": 1, "code": 2, "msg": "rejected"}'
    )
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    with patch("autonomous_trading.websocket_diagnostics._resolve", return_value=addresses), \
         patch("autonomous_trading.websocket_diagnostics.socket.socket"), \
         patch("autonomous_trading.websocket_diagnostics.ssl.create_default_context"), \
         patch("autonomous_trading.websocket_diagnostics.websocket.create_connection",
               return_value=connection):
        result = diagnose_websocket()
    assert result["websocket"]["status"] == "connected"
    assert result["subscription"]["status"] == "failed"
    assert result["market_data"]["status"] == "not_attempted"


def test_cli_refuses_to_start_stream_without_reachable_rest_warmup():
    runtime = MagicMock()
    runtime.history_limit = 500
    runtime.collector.collect_once.return_value = [
        FeedCycle("BTCUSDT", 0, 0, None, "2026-12-22T00:00:00+00:00",
                  False, "offline")
    ]
    with patch("autonomous_trading.cli.build_binance_paper_runtime", return_value=runtime), \
         patch("autonomous_trading.cli.BinanceKlineStream") as stream:
        with pytest.raises(SystemExit, match="REST warm-up"):
            run_cli(["paper-websocket", "--symbols", "BTCUSDT"])
    stream.assert_not_called()
    runtime.close.assert_called_once()
