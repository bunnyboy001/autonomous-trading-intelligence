"""Direct, read-only endpoint and real-payload diagnostics for public venues."""
from __future__ import annotations

import hashlib
import http.client
import json
from math import isfinite
import socket
import ssl
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from urllib.parse import urlencode

import websocket

from .live_feed import _validate_candles
from .market_data import Candle
from .network_diagnostics import _resolve
from .provider_registry import HealthState, ProviderCapabilityRegistry, classify_failure
from .binance_stream import parse_kline as parse_binance_stream_kline
from .providers import (
    BinancePublicData, BybitPublicData, CoinbasePublicData, KrakenPublicData, MarketDataError,
)


@dataclass(frozen=True)
class Venue:
    name: str
    quote: str
    rest_host: str
    websocket_host: str
    websocket_url: str
    symbols: dict[str, str]
    rest_path: str
    documentation: tuple[str, ...]


VENUES = (
    Venue("binance", "USDT", "data-api.binance.vision", "data-stream.binance.vision",
          "wss://data-stream.binance.vision:443/ws/{symbol_lower}@kline_1m",
          {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT"},
          "/api/v3/klines", ("https://developers.binance.com/en/docs/products/spot/web-socket-streams",
                             "https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints")),
    Venue("bybit", "USDT", "api.bybit.com", "stream.bybit.com",
          "wss://stream.bybit.com/v5/public/spot",
          {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT"},
          "/v5/market/kline", ("https://bybit-exchange.github.io/docs/v5/market/kline",
                               "https://bybit-exchange.github.io/docs/v5/websocket/public/kline")),
    Venue("kraken", "USD", "api.kraken.com", "ws.kraken.com",
          "wss://ws.kraken.com/v2",
          {"BTC": "BTC/USD", "ETH": "ETH/USD", "SOL": "SOL/USD"},
          "/0/public/OHLC", ("https://docs.kraken.com/api/docs/rest-api/get-ohlc-data",
                             "https://docs.kraken.com/api/docs/websocket-v2/ohlc")),
    Venue("coinbase", "USD", "api.exchange.coinbase.com", "advanced-trade-ws.coinbase.com",
          "wss://advanced-trade-ws.coinbase.com",
          {"BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD"},
          "/products/{product}/candles",
          ("https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles",
           "https://docs.cdp.coinbase.com/coinbase-business/advanced-trade-apis/websocket/websocket-channels")),
)


def _rest_path(venue: Venue, asset: str) -> str:
    product = venue.symbols[asset]
    if venue.name == "binance":
        return f"{venue.rest_path}?{urlencode({'symbol': product, 'interval': '1m', 'limit': 5})}"
    if venue.name == "bybit":
        return f"{venue.rest_path}?{urlencode({'category': 'spot', 'symbol': product, 'interval': '1', 'limit': 5})}"
    if venue.name == "kraken":
        pair = {"BTC": "XBTUSD", "ETH": "ETHUSD", "SOL": "SOLUSD"}[asset]
        return f"{venue.rest_path}?{urlencode({'pair': pair, 'interval': 1})}"
    return f"{venue.rest_path.format(product=product)}?{urlencode({'granularity': 60})}"


def parse_rest_candles(venue: Venue, asset: str, payload: object,
                       observed: datetime) -> tuple[Candle, ...]:
    """Decode and validate a venue's actual 1m REST response format."""
    candles = []
    try:
        if venue.name == "binance":
            if not isinstance(payload, list):
                raise ValueError("Binance response must be an array")
            for row in payload:
                if not isinstance(row, list) or len(row) < 7:
                    raise ValueError("Malformed Binance kline")
                start, close = int(row[0]), int(row[6])
                if close != start + 59999:
                    raise ValueError("Binance close timestamp does not match 1m")
                if close < observed.timestamp() * 1000:
                    candles.append(BinancePublicData._to_candle(row))
        elif venue.name == "bybit":
            result = payload["result"]
            if (payload["retCode"] != 0 or result["category"] != "spot"
                    or result["symbol"] != venue.symbols[asset]):
                raise ValueError("Bybit response symbol/category mismatch")
            for row in result["list"]:
                candle = BybitPublicData._to_candle(row)
                if candle.timestamp.timestamp() + 60 <= observed.timestamp():
                    candles.append(candle)
        elif venue.name == "kraken":
            if not isinstance(payload["error"], list) or payload["error"]:
                raise ValueError(f"Kraken API error: {payload['error']}")
            result = payload["result"]
            key = next((key for key in result if key in KrakenPublicData.RESPONSE_PAIRS[
                {"BTC": "BTCUSD", "ETH": "ETHUSD", "SOL": "SOLUSD"}[asset]
            ]), None)
            if key is None:
                raise ValueError("Kraken response pair does not match requested symbol")
            for row in result[key]:
                candle = KrakenPublicData._to_candle(row)
                if candle.timestamp.timestamp() + 60 <= observed.timestamp():
                    candles.append(candle)
        else:
            if not isinstance(payload, list):
                raise ValueError("Coinbase response must be an array")
            for row in payload:
                candle = CoinbasePublicData._to_candle(row)
                if candle.timestamp.timestamp() + 60 <= observed.timestamp():
                    candles.append(candle)
    except (KeyError, TypeError, ValueError, IndexError, StopIteration, OverflowError,
            MarketDataError) as exc:
        raise MarketDataError(f"Invalid {venue.name} REST candles for {asset}: {exc}") from exc
    candles.sort(key=lambda c: c.timestamp)
    if len({c.timestamp for c in candles}) != len(candles):
        raise MarketDataError(f"{venue.name} returned duplicate {asset} candles")
    candles = candles[-3:]
    _validate_candles(candles, 60, observed)
    if len(candles) < 2:
        raise MarketDataError(f"{venue.name} returned fewer than two completed {asset} candles")
    if (observed - candles[-1].timestamp).total_seconds() > 150:
        raise MarketDataError(f"{venue.name} latest {asset} candle is stale")
    return tuple(candles)


def _decode_websocket_payload(venue: Venue, asset: str, payload: object,
                              observed: datetime) -> tuple[str, Candle | None, bool]:
    """Return whether a real stream payload matches the subscription."""
    try:
        if not isinstance(payload, dict):
            raise ValueError("WebSocket event must be an object")
        if venue.name == "binance":
            event = parse_binance_stream_kline(
                payload, (venue.symbols[asset].upper(),), observed
            )
            return "validated", event.candle, event.closed
        if venue.name == "bybit":
            if payload.get("topic") != f"kline.1.{venue.symbols[asset]}":
                return "other_symbol", None, False
            row = payload["data"][0]
            if not isinstance(row["confirm"], bool):
                raise ValueError("Bybit kline confirmation flag is invalid")
            candle = BybitPublicData._to_candle(
                [row["start"], row["open"], row["high"], row["low"], row["close"], row["volume"]]
            )
            _validate_stream_candle(candle, 60, observed, row["confirm"])
            return "validated", candle, row["confirm"]
        if venue.name == "kraken":
            if payload.get("channel") != "ohlc":
                return "control", None, False
            row = next(item for item in payload["data"] if item.get("symbol") == venue.symbols[asset])
            if row["interval"] != 1:
                raise ValueError("Kraken stream interval mismatch")
            timestamp = datetime.fromisoformat(row["interval_begin"].replace("Z", "+00:00"))
            candle = Candle(timestamp, float(row["open"]), float(row["high"]),
                            float(row["low"]), float(row["close"]), float(row["volume"]))
            _validate_stream_candle(candle, 60, observed, False)
            return "validated", candle, False
        if payload.get("channel") != "candles":
            return "control", None, False
        events = payload.get("events", [])
        rows = [c for e in events for c in e.get("candles", [])
                if c.get("product_id") == venue.symbols[asset]]
        if not rows:
            return "other_symbol", None, False
        row = rows[0]
        timestamp = datetime.fromtimestamp(int(row["start"]), timezone.utc)
        candle = Candle(timestamp, float(row["open"]), float(row["high"]),
                        float(row["low"]), float(row["close"]), float(row["volume"]))
        complete = timestamp.timestamp() + 300 <= observed.timestamp()
        _validate_stream_candle(candle, 300, observed, complete)
        return "validated", candle, complete
    except (KeyError, TypeError, ValueError, IndexError, StopIteration, OverflowError) as exc:
        raise MarketDataError(f"Invalid {venue.name} WebSocket payload: {exc}") from exc


def _validate_stream_candle(candle: Candle, seconds: int, observed: datetime,
                            complete: bool) -> None:
    if (observed.tzinfo is None or observed.utcoffset() is None
            or candle.timestamp.tzinfo is None or candle.timestamp.utcoffset() is None):
        raise MarketDataError("Candle and observation timestamps must be timezone-aware")
    timestamp = candle.timestamp.astimezone(timezone.utc)
    age = (observed.astimezone(timezone.utc) - timestamp).total_seconds()
    values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
    if timestamp.timestamp() % seconds or age < -seconds or age > seconds * 2.5:
        raise MarketDataError("WebSocket candle timestamp is misaligned, stale or future-dated")
    if (not all(isfinite(value) for value in values) or min(values[:4]) <= 0
            or candle.volume < 0 or candle.high < max(candle.open, candle.low, candle.close)
            or candle.low > min(candle.open, candle.high, candle.close)):
        raise MarketDataError("WebSocket candle has invalid OHLCV values")
    if complete:
        _validate_candles((candle,), seconds, observed)


def _resolve_cached(host: str, timeout: float,
                    cache: dict[str, tuple[bool, list[tuple] | OSError]]) -> list[tuple]:
    if host not in cache:
        try:
            cache[host] = (True, _resolve(host, timeout))
        except (OSError, TimeoutError) as exc:
            cache[host] = (False, exc)
    resolved, value = cache[host]
    if not resolved:
        if not isinstance(value, OSError):
            raise RuntimeError("DNS cache contains an invalid failure")
        raise value
    if isinstance(value, OSError):
        raise RuntimeError("DNS cache contains an invalid success")
    return value


def _direct_http(host: str, path: str, timeout: float,
                 dns_cache: dict[str, tuple[bool, list[tuple] | OSError]] | None = None) -> tuple[dict, bytes | None]:
    result = {"host": host, "path": path, "dns": {"status": "not_attempted"},
              "tcp": {"status": "not_attempted"}, "tls": {"status": "not_attempted"},
              "http": {"status": "not_attempted"}, "market_data": {"status": "not_attempted"}}
    try:
        addresses = _resolve_cached(host, timeout, dns_cache if dns_cache is not None else {})
        result["dns"] = {"status": "ok", "observed_at_utc": _now(),
                         "addresses": list(dict.fromkeys(a[4][0] for a in addresses))}
    except (OSError, TimeoutError) as exc:
        result["dns"] = {"status": "failed", "observed_at_utc": _now(),
                         "classification": classify_failure("dns", error=exc), "error": str(exc)}
        return result, None
    raw = None
    errors = []
    for family, kind, proto, _, address in addresses[:4]:
        candidate = None
        try:
            candidate = socket.socket(family, kind, proto)
            candidate.settimeout(timeout)
            candidate.connect(address)
            raw = candidate
            result["tcp"] = {"status": "ok", "observed_at_utc": _now(), "address": address[0]}
            break
        except OSError as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            if candidate:
                candidate.close()
    if raw is None:
        error = "; ".join(errors)
        result["tcp"] = {"status": "failed", "observed_at_utc": _now(),
                         "classification": classify_failure("tcp", error=error), "errors": errors}
        return result, None
    try:
        tls = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        result["tls"] = {"status": "ok", "observed_at_utc": _now(),
                         "version": tls.version(), "certificate_verified": True}
    except (OSError, ssl.SSLError) as exc:
        raw.close()
        result["tls"] = {"status": "failed", "observed_at_utc": _now(),
                         "classification": classify_failure("tls", error=exc), "error": str(exc)}
        return result, None
    try:
        request = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                   "User-Agent: AutonomousTradingIntelligence-Diagnostics/1\r\n"
                   "Accept: application/json\r\nConnection: close\r\n\r\n")
        tls.sendall(request.encode("ascii"))
        response = http.client.HTTPResponse(tls)
        response.begin()
        body = response.read(1_000_001)
        if len(body) > 1_000_000:
            raise ValueError("HTTP response exceeded 1 MB diagnostic limit")
        code = response.status
        result["http"] = {"status": "ok" if code == 200 else "failed",
                          "observed_at_utc": _now(), "status_code": code}
        if code != 200:
            result["http"]["classification"] = classify_failure("http", status_code=code)
            return result, body
        return result, body
    except (OSError, http.client.HTTPException, ValueError) as exc:
        result["http"] = {"status": "failed", "observed_at_utc": _now(),
                          "classification": classify_failure("http", error=exc), "error": str(exc)}
        return result, None
    finally:
        tls.close()


def _subscription(venue: Venue, asset: str) -> dict | None:
    product = venue.symbols[asset]
    if venue.name == "binance":
        return None
    if venue.name == "bybit":
        return {"op": "subscribe", "args": [f"kline.1.{product}"]}
    if venue.name == "kraken":
        return {"method": "subscribe", "params": {"channel": "ohlc", "interval": 1,
                                                   "symbol": [product], "snapshot": True}}
    return {"type": "subscribe", "product_ids": [product], "channel": "candles"}


def _ws_payload_symbol(venue: Venue, payload: object, asset: str) -> tuple[str, Candle | None, bool]:
    if isinstance(payload, dict) and venue.name == "bybit" and payload.get("op") == "subscribe":
        return ("ack" if payload.get("success") else "error"), None, False
    if isinstance(payload, dict) and venue.name == "kraken" and payload.get("method") == "subscribe":
        return ("ack" if payload.get("success") else "error"), None, False
    if isinstance(payload, dict) and venue.name == "coinbase" and payload.get("channel") == "subscriptions":
        return "ack", None, False
    return _decode_websocket_payload(venue, asset, payload, datetime.now(timezone.utc))


def _probe_websocket(venue: Venue, asset: str, timeout: float,
                     dns_cache: dict[str, tuple[bool, list[tuple] | OSError]] | None = None) -> dict:
    host = venue.websocket_host
    url = venue.websocket_url.format(symbol_lower=venue.symbols[asset].lower())
    result = {"host": host, "url": url, "dns": {"status": "not_attempted"},
              "tcp": {"status": "not_attempted"}, "tls": {"status": "not_attempted"},
              "websocket": {"status": "not_attempted"},
              "subscription": {"status": "not_attempted"},
              "market_data": {"status": "not_attempted"}}
    try:
        addresses = _resolve_cached(host, timeout, dns_cache if dns_cache is not None else {})
        result["dns"] = {"status": "ok", "observed_at_utc": _now(),
                         "addresses": list(dict.fromkeys(a[4][0] for a in addresses))}
    except (OSError, TimeoutError) as exc:
        result["dns"] = {"status": "failed", "observed_at_utc": _now(),
                         "classification": classify_failure("dns", error=exc), "error": str(exc)}
        return result
    raw = None
    errors = []
    for family, kind, proto, _, address in addresses[:4]:
        candidate = None
        try:
            candidate = socket.socket(family, kind, proto)
            candidate.settimeout(timeout)
            candidate.connect((address[0], 443, *address[2:]))
            raw = candidate
            result["tcp"] = {"status": "ok", "observed_at_utc": _now(), "address": address[0]}
            break
        except OSError as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            if candidate:
                candidate.close()
    if raw is None:
        result["tcp"] = {"status": "failed", "observed_at_utc": _now(),
                         "classification": classify_failure("tcp", error="; ".join(errors)),
                         "errors": errors}
        return result
    try:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as tls:
            result["tls"] = {"status": "ok", "observed_at_utc": _now(),
                             "version": tls.version(), "certificate_verified": True}
    except (OSError, ssl.SSLError) as exc:
        raw.close()
        result["tls"] = {"status": "failed", "observed_at_utc": _now(),
                         "classification": classify_failure("tls", error=exc), "error": str(exc)}
        return result
    connection = None
    try:
        connection = websocket.create_connection(url, timeout=timeout,
                                                 http_no_proxy=[host], enable_multithread=True)
        result["websocket"] = {"status": "connected", "observed_at_utc": _now(),
                               "status_code": connection.getstatus()}
        subscription = _subscription(venue, asset)
        if subscription is None:
            result["subscription"] = {"status": "implicit_path_subscription",
                                      "observed_at_utc": _now()}
        else:
            connection.send(json.dumps(subscription))
            result["subscription"] = {"status": "sent", "observed_at_utc": _now()}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            connection.settimeout(max(.01, deadline - time.monotonic()))
            opcode, data = connection.recv_data(control_frame=True)
            if opcode in (websocket.ABNF.OPCODE_PING, websocket.ABNF.OPCODE_PONG):
                continue
            if opcode != websocket.ABNF.OPCODE_TEXT or len(data) > 65536:
                continue
            payload = json.loads(data)
            kind, candle, closed = _ws_payload_symbol(venue, payload, asset)
            if kind == "ack":
                result["subscription"] = {"status": "acknowledged", "observed_at_utc": _now()}
            elif kind == "error":
                result["subscription"] = {"status": "rejected", "observed_at_utc": _now(),
                                          "classification": "subscription_rejected",
                                          "response": payload}
                break
            elif candle is not None:
                result["market_data"] = {
                    "status": "validated", "observed_at_utc": _now(),
                    "symbol": venue.symbols[asset], "candle_open_utc": candle.timestamp.isoformat(),
                    "complete": closed, "interval": "5m" if venue.name == "coinbase" else "1m",
                    "data_sha256": _candle_digest((candle,)),
                }
                if (result["subscription"]["status"] in ("acknowledged", "implicit_path_subscription")
                        and (closed or venue.name in ("kraken", "coinbase"))):
                    break
    except (OSError, ValueError, TypeError, RuntimeError, http.client.HTTPException,
            websocket.WebSocketException, json.JSONDecodeError) as exc:
        stage = "websocket" if connection is None else (
            "market_data" if result["subscription"]["status"] in (
                "acknowledged", "implicit_path_subscription",
            )
            else "subscription"
        )
        status_code = getattr(exc, "status_code", None)
        if (stage == "market_data" and result["market_data"]["status"] == "validated"
                and isinstance(exc, (TimeoutError, websocket.WebSocketTimeoutException))):
            result["observation_end"] = {
                "status": "timeout", "observed_at_utc": _now(),
                "classification": "market_data_timeout",
            }
        else:
            result[stage] = {"status": "failed", "observed_at_utc": _now(),
                             "classification": classify_failure(stage, error=exc, status_code=status_code),
                             "error": str(exc)}
            if status_code is not None:
                result[stage]["status_code"] = status_code
    finally:
        if connection is not None:
            connection.close()
    if result["subscription"]["status"] == "sent":
        result["subscription"] = {"status": "timeout", "observed_at_utc": _now(),
                                  "classification": "subscription_timeout"}
    return result


def _candle_digest(candles: tuple[Candle, ...]) -> str:
    rows = [(c.timestamp.astimezone(timezone.utc).isoformat(), c.open, c.high, c.low, c.close, c.volume)
            for c in candles]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _failure_reason(result: dict, stages: tuple[str, ...]) -> str:
    for stage in stages:
        item = result.get(stage, {})
        if (item.get("status") == "failed"
                or stage == "subscription" and item.get("status") in ("timeout", "rejected")):
            return item.get("classification", item.get("error", f"{stage} failed"))
    return "validated payload" if result.get("market_data", {}).get("status") == "validated" else (
        result.get("market_data", {}).get("error")
        or result.get("market_data", {}).get("status", "not attempted")
    )


def diagnose_public_providers(timeout: float = 4.0,
                              registry: ProviderCapabilityRegistry | None = None) -> dict:
    if not 0 < timeout <= 30:
        raise ValueError("timeout must be in (0, 30]")
    started_at = _now()
    dns_cache: dict[str, tuple[bool, list[tuple] | OSError]] = {}
    reports = []
    rest_candles: dict[tuple[str, str, str], tuple[Candle, ...]] = {}
    for venue in VENUES:
        if registry is not None:
            registry.register(
                venue.name, venue.quote, venue.symbols.values(), ("1m",),
                f"https://{venue.rest_host}{venue.rest_path}", venue.websocket_url,
            )
        assets = {}
        for asset in ("BTC", "ETH", "SOL"):
            path = _rest_path(venue, asset)
            network, body = _direct_http(venue.rest_host, path, timeout, dns_cache)
            market = {"status": "not_attempted"}
            if network["http"].get("status") == "ok" and body is not None:
                observed = datetime.now(timezone.utc)
                try:
                    candles = parse_rest_candles(venue, asset, json.loads(body), observed)
                    digest = _candle_digest(candles)
                    market = {
                        "status": "validated", "symbol": venue.symbols[asset],
                        "quote_currency": venue.quote, "interval": "1m",
                        "completed_candles": len(candles),
                        "first_open_utc": candles[0].timestamp.isoformat(),
                        "last_open_utc": candles[-1].timestamp.isoformat(),
                        "data_sha256": digest, "payload_sha256": hashlib.sha256(body).hexdigest(),
                        "symbol_verification": "response_and_request" if venue.name == "bybit" else "request_bound",
                        "observed_at_utc": observed.isoformat(),
                    }
                    rest_candles[(venue.name, venue.quote, asset)] = candles
                    if registry is not None:
                        market["sample_sha256"] = registry.record_sample(
                            venue.name, venue.quote, asset, "1m", candles, observed
                        )
                except (ValueError, MarketDataError) as exc:
                    market = {"status": "invalid", "error": str(exc), "observed_at_utc": observed.isoformat()}
            network["market_data"] = market
            assets[asset] = network
            if registry is not None:
                state = HealthState.HEALTHY if market["status"] == "validated" else HealthState.DEGRADED
                registry.record(venue.name, "REST", asset, state,
                                market.get("error") or _failure_reason(
                                    network, ("dns", "tcp", "tls", "http")
                                ),
                                market.get("data_sha256"))
        ws = {
            asset: _probe_websocket(venue, asset, timeout, dns_cache)
            for asset in ("BTC", "ETH", "SOL")
        }
        if registry is not None:
            for asset, result in ws.items():
                data_ok = result["market_data"]["status"] == "validated"
                registry.record(venue.name, "WEBSOCKET", asset,
                                HealthState.HEALTHY if data_ok else
                                HealthState.DISCONNECTED if result["dns"]["status"] == "failed"
                                else HealthState.DEGRADED,
                                result["market_data"].get("error") or _failure_reason(
                                    result, ("dns", "tcp", "tls", "websocket", "subscription")
                                ),
                                result["market_data"].get("data_sha256"))
        reports.append({
            "provider": venue.name, "quote_currency": venue.quote,
            "official_documentation": list(venue.documentation),
            "rest_endpoint": f"https://{venue.rest_host}{venue.rest_path}",
            "rest_by_asset": assets, "websocket_endpoint": venue.websocket_url,
            "websocket_by_asset": ws,
        })
    comparisons = []
    by_market = {}
    for (provider, quote, asset), candles in rest_candles.items():
        by_market.setdefault((quote, asset), []).append((provider, candles))
    for (quote, asset), sources in by_market.items():
        for i, (left_name, left_rows) in enumerate(sources):
            for right_name, right_rows in sources[i + 1:]:
                right_by_time = {c.timestamp: c for c in right_rows}
                overlap = [(c, right_by_time[c.timestamp]) for c in left_rows if c.timestamp in right_by_time]
                deviations = [
                    abs(a - b) / max(abs(a), abs(b))
                    for l, r in overlap
                    for a, b in zip((l.open, l.high, l.low, l.close),
                                    (r.open, r.high, r.low, r.close))
                ]
                comparisons.append({
                    "asset": asset, "quote_currency": quote,
                    "providers": [left_name, right_name], "overlapping_candles": len(overlap),
                    "maximum_ohlc_relative_deviation": max(deviations) if deviations else None,
                    "status": (
                        "no_overlap" if not overlap else
                        "conflict" if max(deviations) > 0.02 else "consistent"
                    ),
                })
    return {
        "report_version": 1, "transport": "direct_no_proxy",
        "started_at_utc": started_at, "completed_at_utc": _now(),
        "provider_reports": reports, "same_quote_comparisons": comparisons,
        "limitations": [
            "No response is classified as geographic restriction solely from DNS failure.",
            "USD and USDT are different quote currencies; they are not compared or automatically mixed.",
            "Coinbase Advanced Trade candle WebSocket supplies 5-minute buckets; REST is 1-minute.",
            "A payload is counted only when received from the direct network probe and validated.",
        ],
    }
