"""Portable, read-only public market connectivity diagnostics."""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .network_diagnostics import ENDPOINTS, diagnose_endpoint
from .provider_diagnostics import (
    VENUES, _candle_digest, _direct_http, _rest_path, diagnose_public_providers,
    parse_rest_candles,
)
from .provider_registry import classify_failure
from .providers import BinancePublicData, BybitPublicData, MarketDataError
from .websocket_diagnostics import diagnose_websocket


CONTROLS = ("www.github.com", "www.python.org", "example.com")
DNS_HOSTS = (
    "data-api.binance.vision", "data-stream.binance.vision", "api.bybit.com",
    "api.kraken.com", "api.exchange.coinbase.com", *CONTROLS,
)
STAGES = ("dns", "tcp", "tls", "http", "websocket", "subscription", "market_data")
SAFE_STAGE_FIELDS = {
    "status", "classification", "observed_at_utc", "status_code", "version",
    "certificate_verified", "symbol", "interval", "completed_candles",
    "first_open_utc", "last_open_utc", "latest_open_utc", "candle_open_utc",
    "complete", "data_sha256", "payload_sha256", "symbol_verification",
}
DNS_RCODES = {
    0: "NOERROR", 1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN",
    4: "NOTIMP", 5: "REFUSED",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _configured_nameservers(path: Path = Path("/etc/resolv.conf")) -> list[str] | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    servers = []
    for line in lines:
        words = line.split("#", 1)[0].split()
        if len(words) >= 2 and words[0] == "nameserver":
            try:
                address = str(ipaddress.ip_address(words[1]))
            except ValueError:
                continue
            if address not in servers:
                servers.append(address)
    return servers


def _query_configured_dns(server: str, host: str, timeout: float) -> dict:
    """Query an already configured resolver; never try alternate DNS servers."""
    identifier = int.from_bytes(os.urandom(2), "big")
    labels = b"".join(bytes((len(part),)) + part.encode("ascii") for part in host.split(".")) + b"\0"
    query = struct.pack("!HHHHHH", identifier, 0x0100, 1, 0, 0, 0) + labels + struct.pack("!HH", 1, 1)
    result = {"observed_at_utc": _now(), "query_type": "A"}
    try:
        family = socket.AF_INET6 if ipaddress.ip_address(server).version == 6 else socket.AF_INET
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.connect((server, 53))
            sock.sendall(query)
            packet = sock.recv(4096)
        if len(packet) < 12:
            raise ValueError("short DNS response")
        response_id, flags, questions, answers, _, _ = struct.unpack("!HHHHHH", packet[:12])
        if response_id != identifier or not flags & 0x8000 or questions != 1:
            raise ValueError("invalid DNS response header")
        code = flags & 15
        result.update(status="response", rcode=DNS_RCODES.get(code, f"RCODE_{code}"),
                      answer_records=answers, truncated=bool(flags & 0x0200))
    except TimeoutError:
        result.update(status="failed", classification="dns_timeout")
    except OSError:
        result.update(status="failed", classification="dns_transport_failure")
    except (ValueError, UnicodeError, struct.error):
        result.update(status="failed", classification="invalid_dns_response")
    return result


def _environment() -> tuple[dict, list[str] | None]:
    servers = _configured_nameservers()
    try:
        context = ssl.create_default_context()
        tls = {
            "tls_context_status": "ok",
            "tls_certificate_verification": context.verify_mode == ssl.CERT_REQUIRED,
            "tls_hostname_check": context.check_hostname,
            "ca_certificates_loaded": len(context.get_ca_certs()),
        }
    except (OSError, ssl.SSLError):
        tls = {"tls_context_status": "failed", "classification": "tls_configuration_failure"}
    proxy_names = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")
    return ({
        "python_version": ".".join(str(item) for item in sys.version_info[:3]),
        "openssl_version": ssl.OPENSSL_VERSION,
        **tls,
        "standard_proxy_variables_present": {
            name: bool(os.environ.get(name) or os.environ.get(name.lower())) for name in proxy_names
        },
        "nonstandard_proxy_variables_present": any(
            "proxy" in name.lower() and name.upper() not in proxy_names and bool(value)
            for name, value in os.environ.items()
        ),
        "tls_ca_override_variables_present": any(
            bool(os.environ.get(name)) for name in (
                "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
            )
        ),
        "configured_nameserver_count": None if servers is None else len(servers),
        "direct_connections_use_proxy": False,
        "network_policy": "not observable from this diagnostic",
    }, servers)


def _safe_stage(name: str, stage: dict) -> dict:
    safe = {key: value for key, value in stage.items() if key in SAFE_STAGE_FIELDS}
    for key in ("addresses", "address"):
        if key in stage:
            values = stage[key] if key == "addresses" else [stage[key]]
            valid = []
            for value in values:
                try:
                    valid.append(str(ipaddress.ip_address(value)))
                except ValueError:
                    continue
            safe[key] = valid if key == "addresses" else (valid[0] if valid else None)
    if safe.get("status") in ("failed", "invalid") and not safe.get("classification"):
        safe["classification"] = (
            "invalid_market_data" if safe["status"] == "invalid"
            else classify_failure(name, error=stage.get("error"), status_code=stage.get("status_code"))
        )
    return safe


def _safe_endpoint(result: dict, identity: dict) -> dict:
    safe = {**identity, **{
        stage: _safe_stage(stage, result.get(stage, {"status": "not_attempted"}))
        for stage in STAGES
    }}
    if "observation_end" in result:
        safe["observation_end"] = _safe_stage("market_data", result["observation_end"])
    return safe


def _additional_rest(timeout: float) -> list[dict]:
    results = []
    cache = {}
    for venue, provider in ((VENUES[0], BinancePublicData), (VENUES[1], BybitPublicData)):
        for url in provider.BASE_URLS:
            host = urlsplit(url).hostname
            if host == venue.rest_host:
                continue
            result, body = _direct_http(host, _rest_path(venue, "BTC"), timeout, cache)
            if result["http"]["status"] == "ok" and body is not None:
                observed = datetime.now(timezone.utc)
                try:
                    candles = parse_rest_candles(venue, "BTC", json.loads(body), observed)
                    result["market_data"] = {
                        "status": "validated", "observed_at_utc": observed.isoformat(),
                        "symbol": venue.symbols["BTC"], "interval": "1m",
                        "completed_candles": len(candles),
                        "last_open_utc": candles[-1].timestamp.isoformat(),
                        "data_sha256": _candle_digest(candles),
                        "payload_sha256": hashlib.sha256(body).hexdigest(),
                    }
                except (ValueError, MarketDataError):
                    result["market_data"] = {"status": "invalid", "observed_at_utc": _now()}
            results.append(_safe_endpoint(result, {
                "provider": venue.name, "transport": "REST", "host": host,
                "asset": "BTC", "path": _rest_path(venue, "BTC"),
            }))
    return results


def run_connectivity(timeout: float = 4.0) -> dict:
    if not 0 < timeout <= 30:
        raise ValueError("timeout must be in (0, 30]")
    started = _now()
    environment, servers = _environment()
    dns = []
    for index, server in enumerate((servers or [])[:3], start=1):
        for host in DNS_HOSTS:
            dns.append({"resolver_index": index, "host": host,
                        **_query_configured_dns(server, host, timeout)})
    providers = diagnose_public_providers(timeout)
    endpoints = []
    for venue in providers["provider_reports"]:
        for asset, result in venue["rest_by_asset"].items():
            endpoints.append(_safe_endpoint(result, {
                "provider": venue["provider"], "transport": "REST", "host": result["host"],
                "asset": asset, "path": result["path"],
            }))
        for asset, result in venue["websocket_by_asset"].items():
            endpoints.append(_safe_endpoint(result, {
                "provider": venue["provider"], "transport": "WebSocket", "host": result["host"],
                "asset": asset, "url": result["url"],
            }))
    endpoints.extend(_additional_rest(timeout))
    gate = next(endpoint for endpoint in ENDPOINTS if endpoint.name == "gate")
    result, _ = diagnose_endpoint(gate, timeout)
    endpoints.append(_safe_endpoint(result, {
        "provider": "gate", "transport": "REST", "host": result["host"],
        "asset": "BTC", "path": result["path"],
    }))
    ws = diagnose_websocket(timeout)
    endpoints.append(_safe_endpoint(ws, {
        "provider": "binance", "transport": "WebSocket", "host": ws["host"],
        "port": ws["port"], "asset": "BTC", "url": ws["url"],
    }))
    controls = []
    for host in CONTROLS:
        result, _ = _direct_http(host, "/", timeout)
        if "status_code" in result.get("http", {}):
            result["http"]["status"] = "response"
            if result["http"]["status_code"] < 400:
                result["http"].pop("classification", None)
        controls.append(_safe_endpoint(result, {"host": host, "transport": "HTTPS"}))
    return {
        "report_version": 1, "started_at_utc": started, "completed_at_utc": _now(),
        "environment": environment, "configured_resolver_a_queries": dns,
        "resolver_limitations": (
            "Only up to three resolvers already configured in /etc/resolv.conf are queried. "
            "Independent external resolvers are not queried; policy and ownership are unknown."
        ),
        "endpoints": endpoints, "control_endpoints": controls,
        "same_quote_comparisons": providers["same_quote_comparisons"],
        "limitations": [
            "DNS refusal does not establish who controls the resolver or imply geographic restriction.",
            "Direct probes do not test a proxy. No account, order or trading endpoint is used.",
            "Validated forming candles are not completed candles or forward paper decisions.",
        ],
    }


def _readable(report: dict) -> str:
    lines = [
        f"Public market connectivity ({report['started_at_utc']} to {report['completed_at_utc']})",
        "Direct connections; no credentials; resolver addresses and error text are redacted.",
    ]
    for result in report["endpoints"]:
        parts = []
        for stage in STAGES:
            item = result[stage]
            suffix = f"/{item['classification']}" if item.get("classification") else ""
            if "status_code" in item:
                suffix += f"/{item['status_code']}"
            if stage == "market_data" and item.get("status") == "validated":
                suffix += "/completed" if item.get("complete") is True else (
                    "/forming" if item.get("complete") is False else ""
                )
            parts.append(f"{stage}={item['status']}{suffix}")
        lines.append(f"{result['provider']} {result['asset']} {result['transport']} "
                     f"{result['host']}: " + " ".join(parts))
    for result in report["control_endpoints"]:
        lines.append(f"control {result['host']}: " + " ".join(
            f"{stage}={result[stage]['status']}"
            + (f"/{result[stage]['status_code']}" if "status_code" in result[stage] else "")
            for stage in ("dns", "tcp", "tls", "http")
        ))
    for result in report["configured_resolver_a_queries"]:
        lines.append(f"configured DNS #{result['resolver_index']} {result['host']} A: "
                     f"{result.get('rcode', result.get('classification', result['status']))}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=4, help="per-stage timeout in seconds (0, 30]")
    parser.add_argument("--json", metavar="PATH", required=True,
                        help="write JSON to PATH, or - for stdout; readable report uses stderr")
    args = parser.parse_args(argv)
    if not 0 < args.timeout <= 30:
        parser.error("--timeout must be in (0, 30]")
    report = run_connectivity(args.timeout)
    encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.json == "-":
        print(encoded, end="")
        print(_readable(report), file=sys.stderr)
    else:
        with Path(args.json).open("x", encoding="utf-8") as handle:
            handle.write(encoded)
        print(_readable(report))
    market_endpoints = report["endpoints"]
    return 0 if market_endpoints and all(
        result["market_data"]["status"] in ("validated", "validated_completed")
        and (result["transport"] != "WebSocket" or (
            result["websocket"]["status"] == "connected"
            and result["subscription"]["status"] in ("acknowledged", "implicit_path_subscription")
        ))
        for result in market_endpoints
    ) else 2


if __name__ == "__main__":
    raise SystemExit(main())
