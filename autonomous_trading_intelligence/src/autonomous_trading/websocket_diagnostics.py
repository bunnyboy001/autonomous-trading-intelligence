"""Direct, read-only diagnostics for the actual Binance kline WebSocket."""
from __future__ import annotations

import json
import socket
import ssl
import time
from datetime import datetime, timezone

import websocket

from .binance_stream import HOST, URL, parse_kline
from .network_diagnostics import _resolve
from .providers import MarketDataError


def diagnose_websocket(timeout: float = 5.0) -> dict:
    if not 0 < timeout <= 30:
        raise ValueError("timeout must be in (0, 30] seconds")
    now = lambda: datetime.now(timezone.utc).isoformat()
    result = {
        "host": HOST, "port": 9443, "url": URL, "transport": "direct_no_proxy",
        "started_at_utc": now(),
        **{stage: {"status": "not_attempted"} for stage in (
            "dns", "tcp", "tls", "websocket", "subscription", "market_data"
        )},
    }
    try:
        addresses = _resolve(HOST, timeout)
        if not addresses:
            raise OSError("DNS returned no addresses")
        result["dns"] = {"status": "ok", "observed_at_utc": now(),
                         "addresses": list(dict.fromkeys(a[4][0] for a in addresses))}
    except (OSError, TimeoutError) as exc:
        result["dns"] = {"status": "failed", "observed_at_utc": now(),
                         "error": f"{type(exc).__name__}: {exc}"}
        return result
    raw = None
    errors = []
    for family, kind, protocol, _, address in addresses[:4]:
        candidate = None
        try:
            candidate = socket.socket(family, kind, protocol)
            candidate.settimeout(timeout)
            candidate.connect((address[0], 9443, *address[2:]))
            raw = candidate
            result["tcp"] = {"status": "ok", "observed_at_utc": now(), "address": address[0]}
            break
        except OSError as exc:
            errors.append(f"{address[0]}: {type(exc).__name__}: {exc}")
            if candidate is not None:
                candidate.close()
    if raw is None:
        result["tcp"] = {"status": "failed", "observed_at_utc": now(), "errors": errors}
        return result
    try:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=HOST) as tls:
            result["tls"] = {"status": "ok", "observed_at_utc": now(),
                             "version": tls.version(), "certificate_verified": True}
    except (OSError, ssl.SSLError) as exc:
        raw.close()
        result["tls"] = {"status": "failed", "observed_at_utc": now(),
                         "error": f"{type(exc).__name__}: {exc}"}
        return result

    connection = None
    try:
        connection = websocket.create_connection(
            URL, timeout=timeout, http_no_proxy=[HOST], enable_multithread=True
        )
        result["websocket"] = {"status": "connected", "observed_at_utc": now()}
        connection.send(json.dumps({
            "method": "SUBSCRIBE", "params": ["btcusdt@kline_1m"], "id": 1,
        }))
        result["subscription"] = {"status": "awaiting_acknowledgement", "observed_at_utc": now()}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            connection.settimeout(max(0.01, deadline - time.monotonic()))
            opcode, data = connection.recv_data(control_frame=True)
            if opcode in (websocket.ABNF.OPCODE_PING, websocket.ABNF.OPCODE_PONG):
                continue
            if opcode != websocket.ABNF.OPCODE_TEXT or len(data) > 65536:
                raise MarketDataError("Unexpected WebSocket frame")
            payload = json.loads(data)
            if isinstance(payload, dict) and payload.get("id") == 1:
                if payload.get("result", object()) is not None:
                    raise MarketDataError("Subscription rejected")
                result["subscription"] = {"status": "acknowledged", "observed_at_utc": now()}
            else:
                event = parse_kline(payload, ("BTCUSDT",), datetime.now(timezone.utc))
                result["market_data"] = {
                    "status": "validated_completed" if event.closed else "validated_forming",
                    "observed_at_utc": now(), "symbol": event.symbol,
                    "candle_open_utc": event.candle.timestamp.isoformat(),
                }
            if (result["subscription"]["status"] == "acknowledged"
                    and result["market_data"]["status"] != "not_attempted"):
                break
    except (OSError, ValueError, TypeError, RuntimeError, websocket.WebSocketException) as exc:
        stage = "websocket" if connection is None else (
            "market_data" if result["subscription"]["status"] == "acknowledged" else "subscription"
        )
        result[stage] = {"status": "failed", "observed_at_utc": now(),
                         "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if connection is not None:
            connection.close()
    if result["subscription"]["status"] == "awaiting_acknowledgement":
        result["subscription"] = {"status": "failed", "observed_at_utc": now(),
                                  "error": "Acknowledgement not received before deadline"}
    return result
