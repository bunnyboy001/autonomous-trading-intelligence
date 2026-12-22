"""Direct, read-only market connectivity diagnostics, separate from feed health."""
from __future__ import annotations

import hashlib
import http.client
import json
import socket
import ssl
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue

from .live_feed import _validate_candles
from .market_data import Candle
from .providers import MarketDataError


@dataclass(frozen=True)
class Endpoint:
    name: str
    host: str
    path: str
    symbol: str
    quote: str


ENDPOINTS = (
    Endpoint("binance", "data-api.binance.vision",
             "/api/v3/klines?symbol=BTCUSDT&interval=1m&limit=3", "BTCUSDT", "USDT"),
    Endpoint("bybit", "api.bybit.com",
             "/v5/market/kline?category=spot&symbol=BTCUSDT&interval=1&limit=3", "BTCUSDT", "USDT"),
    Endpoint("gate", "api.gateio.ws",
             "/api/v4/spot/candlesticks?currency_pair=BTC_USDT&interval=1m&limit=3", "BTC_USDT", "USDT"),
    Endpoint("coinbase", "api.exchange.coinbase.com",
             "/products/BTC-USD/candles?granularity=60", "BTC-USD", "USD"),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve(host: str, timeout: float) -> list[tuple]:
    """Bound DNS wait even when the OS resolver is stalled."""
    result: Queue = Queue(maxsize=1)

    def lookup():
        try:
            result.put((True, socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)))
        except OSError as exc:
            result.put((False, exc))

    threading.Thread(target=lookup, daemon=True).start()
    try:
        success, value = result.get(timeout=timeout)
    except Empty as exc:
        raise TimeoutError("DNS resolution timed out") from exc
    if not success:
        raise value
    return value


def _request(sock, endpoint: Endpoint) -> tuple[int, bytes]:
    request = (
        f"GET {endpoint.path} HTTP/1.1\r\nHost: {endpoint.host}\r\n"
        "User-Agent: AutonomousTradingIntelligence-Diagnostics/1\r\n"
        "Accept: application/json\r\nConnection: close\r\n\r\n"
    )
    sock.sendall(request.encode("ascii"))
    response = http.client.HTTPResponse(sock)
    response.begin()
    body = response.read(1_000_001)
    if len(body) > 1_000_000:
        raise ValueError("HTTP response exceeds diagnostic size limit")
    return response.status, body


def _decode_sample(endpoint: Endpoint, body: bytes, observed: datetime) -> list[Candle]:
    try:
        payload = json.loads(body)
        if endpoint.name == "bybit":
            result = payload["result"]
            if (payload["retCode"] != 0 or result["category"] != "spot"
                    or result["symbol"] != endpoint.symbol):
                raise ValueError("Bybit response does not match requested spot symbol")
            rows = result["list"]
        else:
            rows = payload
        if not isinstance(rows, list) or not rows:
            raise ValueError("Candle response is empty or not an array")
        candles = []
        seen = set()
        for row in rows:
            if not isinstance(row, list) or len(row) < 6:
                raise ValueError("Malformed candle row")
            if endpoint.name in {"binance", "bybit"}:
                timestamp = int(row[0]) / 1000
                o, h, low, close, volume = map(float, row[1:6])
                if endpoint.name == "binance":
                    if len(row) < 7 or int(row[6]) != int(row[0]) + 59_999:
                        raise ValueError("Binance close timestamp does not match one-minute interval")
            elif endpoint.name == "gate":
                if len(row) < 7:
                    raise ValueError("Gate response lacks base-currency volume")
                timestamp = int(row[0])
                o, h, low, close, volume = map(float, (row[5], row[3], row[4], row[2], row[6]))
            else:
                timestamp = int(row[0])
                o, h, low, close, volume = map(float, (row[3], row[2], row[1], row[4], row[5]))
            candle = Candle(datetime.fromtimestamp(timestamp, timezone.utc), o, h, low, close, volume)
            if timestamp % 60 != 0 or timestamp > observed.timestamp():
                raise ValueError("Candle timestamp is misaligned or in the future")
            if candle.timestamp in seen:
                raise ValueError("Duplicate candle timestamp")
            seen.add(candle.timestamp)
            if candle.timestamp.timestamp() + 60 <= observed.timestamp():
                candles.append(candle)
        candles.sort(key=lambda candle: candle.timestamp)
        # A two-bar contiguous sample avoids certifying a lone stale observation.
        candles = candles[-2:]
        if len(candles) < 2:
            raise ValueError("Fewer than two completed candles")
        _validate_candles(candles, 60, observed)
        if (observed - candles[-1].timestamp).total_seconds() > 150:
            raise ValueError("Latest completed candle is stale")
        return candles
    except (KeyError, TypeError, ValueError, OverflowError, OSError, json.JSONDecodeError,
            MarketDataError) as exc:
        raise ValueError(f"Invalid market response: {exc}") from exc


def diagnose_endpoint(endpoint: Endpoint, timeout: float = 5.0) -> tuple[dict, list[Candle]]:
    """Probe DNS, TCP, certificate-verified TLS, HTTP and market data in order."""
    result = {
        "provider": endpoint.name, "host": endpoint.host, "path": endpoint.path,
        "symbol": endpoint.symbol, "quote_currency": endpoint.quote, "interval": "1m",
        "started_at_utc": _utc_now(), "dns": {"status": "not_attempted"},
        "tcp": {"status": "not_attempted"}, "tls": {"status": "not_attempted"},
        "http": {"status": "not_attempted"}, "market_data": {"status": "not_attempted"},
    }
    try:
        addresses = _resolve(endpoint.host, timeout)
        if not addresses:
            raise OSError("DNS returned no addresses")
        result["dns"] = {
            "status": "ok", "observed_at_utc": _utc_now(),
            "addresses": list(dict.fromkeys(item[4][0] for item in addresses)),
        }
    except (OSError, TimeoutError) as exc:
        result["dns"] = {"status": "failed", "observed_at_utc": _utc_now(),
                         "error": f"{type(exc).__name__}: {exc}"}
        return result, []

    raw_socket = None
    errors = []
    for family, socktype, proto, _, address in addresses[:4]:
        candidate = None
        try:
            candidate = socket.socket(family, socktype, proto)
            candidate.settimeout(timeout)
            candidate.connect(address)
            raw_socket = candidate
            result["tcp"] = {"status": "ok", "observed_at_utc": _utc_now(),
                             "address": address[0]}
            break
        except OSError as exc:
            errors.append(f"{address[0]}: {type(exc).__name__}: {exc}")
            if candidate is not None:
                candidate.close()
    if raw_socket is None:
        result["tcp"] = {"status": "failed", "observed_at_utc": _utc_now(), "errors": errors}
        return result, []

    try:
        tls_socket = ssl.create_default_context().wrap_socket(raw_socket, server_hostname=endpoint.host)
        result["tls"] = {"status": "ok", "observed_at_utc": _utc_now(),
                         "version": tls_socket.version(), "certificate_verified": True}
    except (OSError, ssl.SSLError) as exc:
        raw_socket.close()
        result["tls"] = {"status": "failed", "observed_at_utc": _utc_now(),
                         "error": f"{type(exc).__name__}: {exc}"}
        return result, []

    try:
        with tls_socket:
            status, body = _request(tls_socket, endpoint)
        result["http"] = {"status": "ok" if status == 200 else "failed",
                          "observed_at_utc": _utc_now(), "status_code": status}
        if status != 200:
            # HTTP status alone does not establish a geographic restriction.
            result["http"]["classification"] = (
                "legal_restriction_reported" if status == 451 else
                "access_denied_cause_unknown" if status == 403 else "http_error"
            )
            return result, []
    except (OSError, http.client.HTTPException, ValueError) as exc:
        result["http"] = {"status": "failed", "observed_at_utc": _utc_now(),
                          "error": f"{type(exc).__name__}: {exc}"}
        return result, []

    observed = datetime.now(timezone.utc)
    try:
        candles = _decode_sample(endpoint, body, observed)
        result["market_data"] = {
            "status": "validated", "observed_at_utc": observed.isoformat(),
            "completed_candles": len(candles), "latest_open_utc": candles[-1].timestamp.isoformat(),
            "symbol_verification": "response_and_request" if endpoint.name == "bybit" else "request_only",
        }
        return result, candles
    except ValueError as exc:
        result["market_data"] = {"status": "invalid", "observed_at_utc": observed.isoformat(),
                                 "error": str(exc)}
        return result, []


def run_diagnostics(timeout: float = 5.0, sample_dir: Path | None = None) -> dict:
    if not 0 < timeout <= 30:
        raise ValueError("timeout must be in (0, 30] seconds")
    results = []
    for endpoint in ENDPOINTS:
        result, candles = diagnose_endpoint(endpoint, timeout)
        if result["market_data"]["status"] == "validated" and candles and sample_dir is not None:
            sample_dir.mkdir(parents=True, exist_ok=True)
            sample = {
                "source": endpoint.host, "endpoint": endpoint.path, "provider": endpoint.name,
                "symbol": endpoint.symbol, "quote_currency": endpoint.quote, "interval": "1m",
                "observed_at_utc": result["market_data"]["observed_at_utc"],
                "candles": [{**asdict(c), "timestamp": c.timestamp.isoformat()} for c in candles],
            }
            encoded = (json.dumps(sample, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
            digest = hashlib.sha256(encoded).hexdigest()
            path = sample_dir / f"{endpoint.name}-{digest[:16]}.json"
            with path.open("xb") as handle:
                handle.write(encoded)
            result["market_data"]["sample_file"] = str(path)
            result["market_data"]["sample_sha256"] = digest
        results.append(result)
    return {"report_version": 1, "transport": "direct_no_proxy",
            "completed_at_utc": _utc_now(), "providers": results}
