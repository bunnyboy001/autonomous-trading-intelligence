"""Synthetic network fixtures; these tests are not live-connectivity evidence."""
import json
import socket
import ssl
import struct
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from autonomous_trading import connectivity
from autonomous_trading.market_data import Candle
from autonomous_trading.providers import MarketDataError


def test_configured_resolvers_only_and_private_values_are_not_returned(tmp_path):
    config = tmp_path / "resolv.conf"
    config.write_text("nameserver 192.0.2.1\nnameserver 192.0.2.1\n"
                      "nameserver 2001:db8::1\nsearch internal.example\n")
    assert connectivity._configured_nameservers(config) == ["192.0.2.1", "2001:db8::1"]
    assert connectivity._configured_nameservers(tmp_path / "missing") is None


@pytest.mark.parametrize(("rcode", "name"), [(0, "NOERROR"), (3, "NXDOMAIN"), (5, "REFUSED")])
def test_dns_query_reports_actual_response_code(rcode, name):
    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def settimeout(self, _):
            pass

        def connect(self, address):
            assert address == ("192.0.2.1", 53)

        def sendall(self, packet):
            self.identifier = struct.unpack("!H", packet[:2])[0]

        def recv(self, _):
            return struct.pack("!HHHHHH", self.identifier, 0x8180 | rcode, 1, 0, 0, 0)

    with patch("autonomous_trading.connectivity.socket.socket", return_value=FakeSocket()):
        result = connectivity._query_configured_dns("192.0.2.1", "example.com", 1)
    assert result["status"] == "response"
    assert result["rcode"] == name
    assert "192.0.2.1" not in str(result)


def test_dns_timeout_and_invalid_packets_are_distinct():
    with patch("autonomous_trading.connectivity.socket.socket", side_effect=socket.timeout):
        timeout = connectivity._query_configured_dns("192.0.2.1", "example.com", 1)
    assert timeout["classification"] == "dns_timeout"

    class BadResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def settimeout(self, _):
            pass

        def connect(self, _):
            pass

        def sendall(self, _):
            pass

        def recv(self, _):
            return b"bad"

    with patch("autonomous_trading.connectivity.socket.socket", return_value=BadResponse()):
        result = connectivity._query_configured_dns("192.0.2.1", "example.com", 1)
    assert result["classification"] == "invalid_dns_response"


def test_safe_endpoint_omits_raw_exceptions_and_subscription_responses():
    raw = {
        "dns": {"status": "failed", "error": "secret-credential-value"},
        "subscription": {"status": "failed", "response": {"token": "secret-credential-value"}},
    }
    result = connectivity._safe_endpoint(raw, {"host": "example.com"})
    assert "secret-credential-value" not in json.dumps(result)
    assert result["dns"]["classification"] == "dns_failure"
    assert result["tcp"]["status"] == "not_attempted"


def test_tls_configuration_error_is_reported_without_error_details():
    with patch("autonomous_trading.connectivity._configured_nameservers", return_value=[]), \
            patch("autonomous_trading.connectivity.ssl.create_default_context",
                  side_effect=ssl.SSLError("secret-credential-value")):
        environment, _ = connectivity._environment()
    assert environment["tls_context_status"] == "failed"
    assert "secret-credential-value" not in str(environment)


@pytest.mark.parametrize("valid", [True, False])
def test_additional_rest_hosts_require_validated_market_payload(valid):
    observed = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    candles = (Candle(observed, 100, 103, 99, 101, 10),)
    result = {
        "dns": {"status": "ok"}, "tcp": {"status": "ok"},
        "tls": {"status": "ok"}, "http": {"status": "ok", "status_code": 200},
    }
    with patch("autonomous_trading.connectivity._direct_http",
               return_value=(result, b"[]")), \
            patch("autonomous_trading.connectivity.parse_rest_candles",
                  side_effect=None if valid else MarketDataError("invalid"),
                  return_value=candles):
        endpoints = connectivity._additional_rest(1)
    assert {item["host"] for item in endpoints} == {
        "api.binance.com", "api1.binance.com", "api2.binance.com", "api.bytick.com",
    }
    assert all(item["market_data"]["status"] == ("validated" if valid else "invalid")
               for item in endpoints)
    if valid:
        assert all(len(item["market_data"]["payload_sha256"]) == 64 for item in endpoints)


def _report():
    return {
        "started_at_utc": "start", "completed_at_utc": "end",
        "endpoints": [connectivity._safe_endpoint({
            "dns": {"status": "failed", "error": "No address associated with hostname"}
        }, {"provider": "binance", "transport": "REST", "asset": "BTC", "host": "example.com"})],
        "control_endpoints": [], "configured_resolver_a_queries": [],
    }


def test_cli_separates_json_and_readable_output_and_reports_failure(capsys):
    with patch("autonomous_trading.connectivity.run_connectivity", return_value=_report()):
        assert connectivity.main(["--timeout", "1", "--json", "-"]) == 2
    output = capsys.readouterr()
    assert json.loads(output.out)["endpoints"][0]["dns"]["classification"] == "dns_failure"
    assert "binance BTC REST" in output.err
    assert "tcp=not_attempted" in output.err


def test_cli_rejects_a_websocket_payload_without_handshake(capsys):
    report = _report()
    endpoint = report["endpoints"][0]
    endpoint["transport"] = "WebSocket"
    endpoint["market_data"] = {"status": "validated", "complete": False}
    endpoint["websocket"] = {"status": "not_attempted"}
    endpoint["subscription"] = {"status": "not_attempted"}
    with patch("autonomous_trading.connectivity.run_connectivity", return_value=report):
        assert connectivity.main(["--json", "-"]) == 2
    capsys.readouterr()


def test_cli_does_not_overwrite_existing_report(tmp_path):
    path = tmp_path / "report.json"
    path.write_text("keep")
    with patch("autonomous_trading.connectivity.run_connectivity", return_value=_report()):
        with pytest.raises(FileExistsError):
            connectivity.main(["--json", str(path)])
    assert path.read_text() == "keep"


def test_all_configured_resolvers_are_probed_without_external_alternatives():
    providers = {"provider_reports": [], "same_quote_comparisons": []}
    gate = {"provider": "gate", "host": "api.gateio.ws", "path": "/"}
    ws = {"host": "stream.binance.com", "port": 9443, "url": "wss://stream.binance.com:9443/ws"}
    control = {"dns": {"status": "ok"}, "http": {
        "status": "failed", "status_code": 301, "classification": "http_failure",
    }}
    calls = []

    def query(server, host, timeout):
        calls.append((server, host))
        return {"status": "response", "rcode": "REFUSED", "observed_at_utc": "now"}

    with patch("autonomous_trading.connectivity._environment",
               return_value=({"configured_nameserver_count": 1}, ["192.0.2.1"])), \
            patch("autonomous_trading.connectivity._query_configured_dns", side_effect=query), \
            patch("autonomous_trading.connectivity.diagnose_public_providers", return_value=providers), \
            patch("autonomous_trading.connectivity._additional_rest", return_value=[]), \
            patch("autonomous_trading.connectivity.diagnose_endpoint", return_value=(gate, [])), \
            patch("autonomous_trading.connectivity.diagnose_websocket", return_value=ws), \
            patch("autonomous_trading.connectivity._direct_http", return_value=(control, None)):
        report = connectivity.run_connectivity(1)
    assert len(calls) == len(connectivity.DNS_HOSTS)
    assert {server for server, _ in calls} == {"192.0.2.1"}
    assert "192.0.2.1" not in json.dumps(report)
    assert {item["host"] for item in report["control_endpoints"]} == set(connectivity.CONTROLS)
    assert all(item["http"]["status"] == "response" and item["http"]["status_code"] == 301
               for item in report["control_endpoints"])
    assert all("classification" not in item["http"] for item in report["control_endpoints"])
