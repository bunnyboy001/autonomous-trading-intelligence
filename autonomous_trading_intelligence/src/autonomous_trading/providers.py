"""Public market-data adapters. No API keys or trading endpoints are used."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from math import isfinite
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .market_data import Candle


class MarketDataError(RuntimeError):
    """Raised when a public market-data request fails or returns invalid data."""


class BinancePublicData:
    """Fetch public spot OHLCV candles from Binance REST API.

    This adapter is read-only and calls only /api/v3/klines. It has no
    account, order, withdrawal, or private API functionality.
    """

    # Binance documents both hosts for public market-data requests.
    BASE_URLS = ("https://data-api.binance.vision", "https://api.binance.com",
                 "https://api1.binance.com", "https://api2.binance.com")
    provider_name = "Binance public spot REST API"
    quote_currency = "USDT"
    ROUTER_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    WEBSOCKET_URL = "wss://data-stream.binance.vision:443/ws/{symbol_lower}@kline_1m"
    INTERVALS = {
        "1m", "3m", "5m", "15m", "30m",
        "1h", "2h", "4h", "6h", "8h", "12h",
        "1d", "3d", "1w", "1M",
    }

    def __init__(
        self,
        timeout_seconds: float = 10.0,
        pause_seconds: float = 0.15,
        max_attempts_per_host: int = 2,
        retry_backoff_seconds: float = 0.25,
        max_retry_delay_seconds: float = 2.0,
    ):
        if (not all(isfinite(value) for value in (
                    timeout_seconds, pause_seconds, retry_backoff_seconds,
                    max_retry_delay_seconds))
                or timeout_seconds <= 0 or pause_seconds < 0
                or not isinstance(max_attempts_per_host, int) or max_attempts_per_host < 1
                or retry_backoff_seconds < 0 or max_retry_delay_seconds < 0):
            raise ValueError("Invalid HTTP retry configuration")
        self.timeout_seconds = timeout_seconds
        self.pause_seconds = pause_seconds
        self.max_attempts_per_host = max_attempts_per_host
        self.retry_backoff_seconds = retry_backoff_seconds
        self.max_retry_delay_seconds = max_retry_delay_seconds

    def _retry_delay(self, attempt: int, retry_after: str | None = None) -> float:
        if retry_after is not None:
            try:
                delay = float(retry_after)
            except ValueError:
                delay = self.retry_backoff_seconds * (2 ** attempt)
        else:
            delay = self.retry_backoff_seconds * (2 ** attempt)
        return min(max(delay, 0.0), self.max_retry_delay_seconds)

    def _request_payload(self, endpoint: str, params: dict):
        failures = []
        for base_url in self.BASE_URLS:
            url = base_url + endpoint + ("?" + urlencode(params) if params else "")
            request = Request(
                url,
                headers={"User-Agent": "AutonomousTradingIntelligence/0.3"}
            )
            for attempt in range(self.max_attempts_per_host):
                try:
                    with urlopen(request, timeout=self.timeout_seconds) as response:
                        return json.loads(response.read().decode("utf-8"))
                except HTTPError as exc:
                    failures.append(f"{base_url}: HTTP {exc.code}: {exc.reason}")
                    if exc.code < 500 and exc.code not in {408, 425, 429}:
                        break
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                    failures.append(f"{base_url}: {exc}")
                    retry_after = None
                if attempt + 1 < self.max_attempts_per_host:
                    time.sleep(self._retry_delay(attempt, retry_after))
        raise MarketDataError("All public Binance market-data hosts failed: " + " | ".join(failures))

    def _request(self, params: dict) -> list:
        payload = self._request_payload("/api/v3/klines", params)
        if not isinstance(payload, list):
            raise MarketDataError("Unexpected kline response shape")
        return payload

    def fetch_last_price(self, symbol: str) -> float:
        """Fetch the current public spot ticker price (no authentication)."""
        if not symbol or not symbol.isalnum():
            raise ValueError("Use a valid Binance spot symbol such as BTCUSDT")
        payload = self._request_payload("/api/v3/ticker/price", {"symbol": symbol.upper()})
        try:
            if payload["symbol"] != symbol.upper():
                raise MarketDataError("Ticker response does not match the requested symbol")
            price = float(payload["price"])
        except (TypeError, KeyError, ValueError) as exc:
            raise MarketDataError("Malformed ticker-price response") from exc
        if not (price > 0 and price < float("inf")):
            raise MarketDataError("Ticker price must be positive and finite")
        return price

    def fetch_instrument_spec(self, symbol: str, fee_rate: float = 0.001,
                              slippage_rate: float = 0.0005):
        """Resolve current Binance spot lot/tick filters for paper sizing.

        Fee and slippage values are explicit conservative research assumptions,
        not account-specific exchange commission quotes.
        """
        from .portfolio_risk import InstrumentSpec
        if not symbol or not symbol.isalnum():
            raise ValueError("Use a valid Binance spot symbol such as BTCUSDT")
        payload = self._request_payload("/api/v3/exchangeInfo", {"symbol": symbol.upper()})
        try:
            row = next(item for item in payload["symbols"] if item["symbol"] == symbol.upper())
            if row.get("status") != "TRADING":
                raise MarketDataError(f"{symbol} is not currently in TRADING status")
            filters = {item["filterType"]: item for item in row["filters"]}
            lot = filters["LOT_SIZE"]
            price = filters["PRICE_FILTER"]
            spec = InstrumentSpec(
                symbol=symbol.upper(), point_value=1.0,
                tick_size=float(price["tickSize"]),
                quantity_step=float(lot["stepSize"]),
                minimum_quantity=float(lot["minQty"]),
                maximum_quantity=float(lot["maxQty"]),
                fee_rate=fee_rate, slippage_rate=slippage_rate,
            )
        except (KeyError, StopIteration, TypeError, ValueError) as exc:
            if isinstance(exc, MarketDataError):
                raise
            raise MarketDataError(f"Unable to resolve spot instrument filters for {symbol}") from exc
        return spec

    @staticmethod
    def _to_candle(row: list) -> Candle:
        if not isinstance(row, list) or len(row) < 6:
            raise MarketDataError("Malformed kline row")
        try:
            timestamp = datetime.fromtimestamp(int(row[0]) / 1000, tz=timezone.utc)
            candle = Candle(
                timestamp=timestamp,
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                volume=float(row[5]),
            )
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            raise MarketDataError("Invalid kline values") from exc
        if not all(isfinite(value) for value in (
            candle.open, candle.high, candle.low, candle.close, candle.volume
        )):
            raise MarketDataError("Non-finite OHLCV value returned by provider")
        if min(candle.open, candle.high, candle.low, candle.close) <= 0:
            raise MarketDataError("Non-positive price returned by provider")
        if candle.high < max(candle.open, candle.close, candle.low):
            raise MarketDataError("Invalid OHLC relationship returned by provider")
        if candle.low > min(candle.open, candle.close, candle.high):
            raise MarketDataError("Invalid OHLC relationship returned by provider")
        if candle.volume < 0:
            raise MarketDataError("Negative volume returned by provider")
        return candle

    def fetch_klines(
        self,
        symbol: str,
        interval: str = "1h",
        limit: int = 500,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> tuple[Candle, ...]:
        if not symbol or not symbol.isalnum():
            raise ValueError("Use a valid Binance spot symbol such as BTCUSDT")
        if interval not in self.INTERVALS:
            raise ValueError(f"Unsupported interval: {interval}")
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")

        params = {"symbol": symbol.upper(), "interval": interval, "limit": limit}
        if start_time_ms is not None:
            params["startTime"] = int(start_time_ms)
        if end_time_ms is not None:
            params["endTime"] = int(end_time_ms)

        rows = self._request(params)
        # Binance includes the currently forming kline. It is not a completed
        # observation and must not enter signals/backtests. Real Binance rows
        # include close-time milliseconds at index 6.
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        closed_rows = []
        for row in rows:
            if not isinstance(row, list) or len(row) <= 6:
                raise MarketDataError("Kline is missing its close timestamp")
            try:
                open_time_ms, close_time_ms = int(row[0]), int(row[6])
            except (TypeError, ValueError) as exc:
                raise MarketDataError("Malformed kline timestamp") from exc
            if close_time_ms < open_time_ms:
                raise MarketDataError("Kline closes before it opens")
            if interval == "1m" and close_time_ms != open_time_ms + 59_999:
                raise MarketDataError("Kline close time does not match the one-minute interval")
            if close_time_ms >= now_ms:
                continue
            closed_rows.append(row)
        candles = tuple(self._to_candle(row) for row in closed_rows)
        timestamps = [c.timestamp for c in candles]
        if timestamps != sorted(timestamps) or len(set(timestamps)) != len(timestamps):
            raise MarketDataError("Provider returned duplicate or unordered candles")
        return candles

    def fetch_history(
        self,
        symbol: str,
        interval: str = "1h",
        total_candles: int = 2000,
    ) -> tuple[Candle, ...]:
        """Fetch the most recent completed candles using backward pagination.

        Binance returns the latest page when no time bound is supplied. Older
        pages must therefore be requested with endTime before the first candle
        already collected. This method is capped at 10,000 candles.
        """
        if not 1 <= total_candles <= 10_000:
            raise ValueError("total_candles must be between 1 and 10000")
        # The newest response commonly includes the still-forming candle.
        page_size = min(1000, total_candles + 1)
        newest = list(self.fetch_klines(symbol, interval, page_size))
        if not newest:
            return ()
        collected = newest
        while len(collected) < total_candles:
            remaining = min(1000, total_candles - len(collected))
            oldest_open_ms = int(collected[0].timestamp.timestamp() * 1000)
            older = self.fetch_klines(
                symbol=symbol, interval=interval, limit=remaining,
                end_time_ms=oldest_open_ms - 1,
            )
            if not older:
                break
            older = [c for c in older if c.timestamp < collected[0].timestamp]
            if not older:
                break
            collected = older + collected
            if self.pause_seconds:
                time.sleep(self.pause_seconds)
            if len(older) < remaining:
                break
        return tuple(collected[-total_candles:])


class BybitPublicData:
    """Fetch read-only public Bybit spot candles, ticker and market filters."""

    BASE_URLS = ("https://api.bybit.com", "https://api.bytick.com")
    INTERVALS = {
        "1m": ("1", 60), "3m": ("3", 180), "5m": ("5", 300),
        "15m": ("15", 900), "30m": ("30", 1800), "1h": ("60", 3600),
        "2h": ("120", 7200), "4h": ("240", 14400), "6h": ("360", 21600),
        "12h": ("720", 43200), "1d": ("D", 86400), "1w": ("W", 604800),
    }
    provider_name = "Bybit public spot REST API"
    quote_currency = "USDT"
    ROUTER_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    WEBSOCKET_URL = "wss://stream.bybit.com/v5/public/spot"

    def __init__(
        self,
        timeout_seconds: float = 10.0,
        max_attempts_per_host: int = 2,
        retry_backoff_seconds: float = 0.25,
        max_retry_delay_seconds: float = 2.0,
    ):
        values = (timeout_seconds, retry_backoff_seconds, max_retry_delay_seconds)
        if (not all(isfinite(value) for value in values) or timeout_seconds <= 0
                or retry_backoff_seconds < 0 or max_retry_delay_seconds < 0
                or not isinstance(max_attempts_per_host, int) or max_attempts_per_host < 1):
            raise ValueError("Invalid HTTP retry configuration")
        self.timeout_seconds = timeout_seconds
        self.max_attempts_per_host = max_attempts_per_host
        self.retry_backoff_seconds = retry_backoff_seconds
        self.max_retry_delay_seconds = max_retry_delay_seconds

    def _request_payload(self, endpoint: str, params: dict):
        failures = []
        for base_url in self.BASE_URLS:
            request = Request(
                base_url + endpoint + ("?" + urlencode(params) if params else ""),
                headers={"User-Agent": "AutonomousTradingIntelligence/0.4"},
            )
            for attempt in range(self.max_attempts_per_host):
                try:
                    with urlopen(request, timeout=self.timeout_seconds) as response:
                        payload = json.loads(response.read().decode("utf-8"))
                    if not isinstance(payload, dict) or payload.get("retCode") != 0:
                        raise MarketDataError(
                            f"Bybit public API returned an unsuccessful response: "
                            f"{payload.get('retCode') if isinstance(payload, dict) else 'invalid payload'}"
                        )
                    return payload
                except HTTPError as exc:
                    failures.append(f"{base_url}: HTTP {exc.code}: {exc.reason}")
                    if exc.code < 500 and exc.code not in {408, 425, 429}:
                        break
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                    failures.append(f"{base_url}: {exc}")
                    retry_after = None
                except MarketDataError:
                    raise
                if attempt + 1 < self.max_attempts_per_host:
                    try:
                        delay = float(retry_after) if retry_after is not None else (
                            self.retry_backoff_seconds * (2 ** attempt)
                        )
                    except ValueError:
                        delay = self.retry_backoff_seconds * (2 ** attempt)
                    time.sleep(min(max(delay, 0.0), self.max_retry_delay_seconds))
        raise MarketDataError("All public Bybit market-data hosts failed: " + " | ".join(failures))

    @staticmethod
    def _symbol(symbol: str) -> str:
        if not symbol or not symbol.isalnum():
            raise ValueError("Use a valid Bybit spot symbol such as BTCUSDT")
        return symbol.upper()

    @staticmethod
    def _to_candle(row: list) -> Candle:
        if not isinstance(row, list) or len(row) < 6:
            raise MarketDataError("Malformed Bybit kline row")
        try:
            candle = Candle(
                datetime.fromtimestamp(int(row[0]) / 1000, tz=timezone.utc),
                float(row[1]), float(row[2]), float(row[3]),
                float(row[4]), float(row[5]),
            )
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            raise MarketDataError("Invalid Bybit kline values") from exc
        values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
        if (not all(isfinite(value) for value in values) or min(values[:4]) <= 0
                or candle.volume < 0
                or candle.high < max(candle.open, candle.close, candle.low)
                or candle.low > min(candle.open, candle.close, candle.high)):
            raise MarketDataError("Invalid Bybit OHLCV values")
        return candle

    def fetch_klines(
        self,
        symbol: str,
        interval: str = "1h",
        limit: int = 500,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> tuple[Candle, ...]:
        if interval not in self.INTERVALS:
            raise ValueError(f"Unsupported Bybit interval: {interval}")
        if not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        params = {
            "category": "spot",
            "symbol": self._symbol(symbol),
            "interval": self.INTERVALS[interval][0],
            "limit": limit,
        }
        if start_time_ms is not None:
            params["start"] = int(start_time_ms)
        if end_time_ms is not None:
            params["end"] = int(end_time_ms)
        payload = self._request_payload("/v5/market/kline", params)
        try:
            result = payload["result"]
            if result["category"] != "spot" or result["symbol"] != params["symbol"]:
                raise MarketDataError("Bybit candle response does not match requested spot symbol")
            rows = result["list"]
        except (KeyError, TypeError) as exc:
            raise MarketDataError("Unexpected Bybit kline response shape") from exc
        if not isinstance(rows, list):
            raise MarketDataError("Bybit kline list must be an array")
        interval_ms = self.INTERVALS[interval][1] * 1000
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        candles = []
        for row in rows:
            candle = self._to_candle(row)
            open_ms = int(candle.timestamp.timestamp() * 1000)
            if open_ms + interval_ms <= now_ms:
                candles.append(candle)
        candles.sort(key=lambda candle: candle.timestamp)
        timestamps = [candle.timestamp for candle in candles]
        if len(set(timestamps)) != len(timestamps):
            raise MarketDataError("Bybit returned duplicate candles")
        return tuple(candles)

    def fetch_history(
        self,
        symbol: str,
        interval: str = "1h",
        total_candles: int = 2000,
    ) -> tuple[Candle, ...]:
        if not 1 <= total_candles <= 10_000:
            raise ValueError("total_candles must be between 1 and 10000")
        collected = list(self.fetch_klines(symbol, interval, min(1000, total_candles + 1)))
        while collected and len(collected) < total_candles:
            remaining = min(1000, total_candles - len(collected))
            oldest_ms = int(collected[0].timestamp.timestamp() * 1000)
            older = self.fetch_klines(
                symbol, interval, remaining, end_time_ms=oldest_ms - 1
            )
            older = [candle for candle in older if candle.timestamp < collected[0].timestamp]
            if not older:
                break
            collected = older + collected
            if len(older) < remaining:
                break
        return tuple(collected[-total_candles:])

    def fetch_last_price(self, symbol: str) -> float:
        payload = self._request_payload(
            "/v5/market/tickers", {"category": "spot", "symbol": self._symbol(symbol)}
        )
        try:
            result = payload["result"]
            if result["category"] != "spot":
                raise MarketDataError("Bybit ticker category is not spot")
            rows = result["list"]
            row = next(item for item in rows if item["symbol"] == symbol.upper())
            price = float(row["lastPrice"])
        except (KeyError, StopIteration, TypeError, ValueError) as exc:
            raise MarketDataError("Malformed Bybit spot ticker response") from exc
        if not isfinite(price) or price <= 0:
            raise MarketDataError("Bybit ticker price must be positive and finite")
        return price

    def fetch_instrument_spec(
        self, symbol: str, fee_rate: float = 0.001, slippage_rate: float = 0.0005
    ):
        from .portfolio_risk import InstrumentSpec
        normalized = self._symbol(symbol)
        payload = self._request_payload(
            "/v5/market/instruments-info",
            {"category": "spot", "symbol": normalized},
        )
        try:
            if payload["result"]["category"] != "spot":
                raise MarketDataError("Bybit instrument category is not spot")
            row = next(
                item for item in payload["result"]["list"]
                if item["symbol"] == normalized
            )
            if row.get("status") != "Trading":
                raise MarketDataError(f"{normalized} is not currently trading")
            lot = row["lotSizeFilter"]
            step = float(lot["basePrecision"])
            minimum_notional = float(lot["minOrderAmt"])
            if not isfinite(minimum_notional) or minimum_notional <= 0:
                raise MarketDataError("Bybit spot minimum order amount must be positive")
            spec = InstrumentSpec(
                symbol=normalized,
                point_value=1.0,
                tick_size=float(row["priceFilter"]["tickSize"]),
                quantity_step=step,
                minimum_quantity=max(step, float(lot["minOrderQty"])),
                maximum_quantity=float(lot["maxMarketOrderQty"]),
                fee_rate=fee_rate,
                slippage_rate=slippage_rate,
                minimum_notional=minimum_notional,
            )
        except (KeyError, StopIteration, TypeError, ValueError) as exc:
            if isinstance(exc, MarketDataError):
                raise
            raise MarketDataError(
                f"Unable to resolve Bybit spot instrument filters for {normalized}"
            ) from exc
        return spec


class KrakenPublicData:
    """Public Kraken spot OHLC data; product codes are quote-specific."""

    BASE_URL = "https://api.kraken.com"
    provider_name = "Kraken public spot REST API"
    quote_currency = "USD"
    ROUTER_SYMBOLS = ("BTCUSD", "ETHUSD", "SOLUSD")
    WEBSOCKET_URL = "wss://ws.kraken.com/v2"
    candle_source_name = "Kraken public spot USD"
    INTERVALS = {"1m"}
    PAIRS = {"BTCUSD": "XBTUSD", "ETHUSD": "ETHUSD", "SOLUSD": "SOLUSD"}
    RESPONSE_PAIRS = {
        "BTCUSD": {"XXBTZUSD", "XBTUSD"},
        "ETHUSD": {"XETHZUSD", "ETHUSD"},
        "SOLUSD": {"SOLUSD"},
    }

    def __init__(self, timeout_seconds: float = 10.0):
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _to_candle(row: list) -> Candle:
        if not isinstance(row, list) or len(row) < 8:
            raise MarketDataError("Malformed Kraken OHLC row")
        try:
            candle = Candle(
                datetime.fromtimestamp(int(row[0]), timezone.utc),
                float(row[1]), float(row[2]), float(row[3]),
                float(row[4]), float(row[6]),
            )
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            raise MarketDataError("Invalid Kraken OHLC values") from exc
        values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
        if (not all(isfinite(x) for x in values) or min(values[:4]) <= 0
                or candle.volume < 0
                or candle.high < max(candle.open, candle.low, candle.close)
                or candle.low > min(candle.open, candle.high, candle.close)):
            raise MarketDataError("Invalid Kraken OHLCV values")
        return candle

    def fetch_klines(
        self, symbol: str, interval: str = "1m", limit: int = 3,
        start_time_ms: int | None = None, end_time_ms: int | None = None,
    ) -> tuple[Candle, ...]:
        if interval != "1m" or symbol not in self.PAIRS or not 1 <= limit <= 720:
            raise ValueError("Kraken supports BTCUSD/ETHUSD/SOLUSD 1m candles, up to 720")
        query = urlencode({"pair": self.PAIRS[symbol], "interval": 1})
        request = Request(self.BASE_URL + "/0/public/OHLC?" + query,
                          headers={"User-Agent": "AutonomousTradingIntelligence/1"})
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise MarketDataError(f"Kraken public OHLC request failed: {exc}") from exc
        try:
            if not isinstance(payload["error"], list) or payload["error"]:
                raise MarketDataError(f"Kraken API error: {payload['error']}")
            result = payload["result"]
            pair_key = next(
                (key for key in result if key in self.RESPONSE_PAIRS[symbol]), None,
            )
            if pair_key is None:
                raise MarketDataError("Kraken response pair does not match requested symbol")
            candles = tuple(self._to_candle(row) for row in result[pair_key])
        except (KeyError, StopIteration, TypeError) as exc:
            raise MarketDataError("Malformed Kraken OHLC response") from exc
        observed = datetime.now(timezone.utc)
        candles = tuple(c for c in candles if (observed - c.timestamp).total_seconds() >= 60)
        if start_time_ms is not None:
            candles = tuple(c for c in candles if c.timestamp.timestamp() * 1000 >= start_time_ms)
        if end_time_ms is not None:
            candles = tuple(c for c in candles if c.timestamp.timestamp() * 1000 <= end_time_ms)
        candles = candles[-limit:]
        if not candles:
            raise MarketDataError("Kraken returned no completed candles")
        return candles


class CoinbasePublicData:
    """Public Coinbase Exchange 1-minute candles keyed by USD products."""

    BASE_URL = "https://api.exchange.coinbase.com"
    provider_name = "Coinbase Exchange public REST API"
    quote_currency = "USD"
    ROUTER_SYMBOLS = ("BTCUSD", "ETHUSD", "SOLUSD")
    WEBSOCKET_URL = "wss://advanced-trade-ws.coinbase.com"
    candle_source_name = "Coinbase public spot USD"
    INTERVALS = {"1m"}
    PRODUCTS = {"BTCUSD": "BTC-USD", "ETHUSD": "ETH-USD", "SOLUSD": "SOL-USD"}

    def __init__(self, timeout_seconds: float = 10.0):
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _to_candle(row: list) -> Candle:
        if not isinstance(row, list) or len(row) < 6:
            raise MarketDataError("Malformed Coinbase candle row")
        try:
            candle = Candle(datetime.fromtimestamp(int(row[0]), timezone.utc),
                            float(row[3]), float(row[2]), float(row[1]),
                            float(row[4]), float(row[5]))
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            raise MarketDataError("Invalid Coinbase candle values") from exc
        values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
        if (not all(isfinite(x) for x in values) or min(values[:4]) <= 0
                or candle.volume < 0
                or candle.high < max(candle.open, candle.low, candle.close)
                or candle.low > min(candle.open, candle.high, candle.close)):
            raise MarketDataError("Invalid Coinbase OHLCV values")
        return candle

    def fetch_klines(
        self, symbol: str, interval: str = "1m", limit: int = 3,
        start_time_ms: int | None = None, end_time_ms: int | None = None,
    ) -> tuple[Candle, ...]:
        if interval != "1m" or symbol not in self.PRODUCTS or not 1 <= limit <= 300:
            raise ValueError("Coinbase supports BTCUSD/ETHUSD/SOLUSD 1m candles, up to 300")
        now = datetime.now(timezone.utc)
        end = end_time_ms / 1000 if end_time_ms is not None else int(now.timestamp())
        start = start_time_ms / 1000 if start_time_ms is not None else end - max(limit + 1, 3) * 60
        query = urlencode({
            "granularity": 60,
            "start": datetime.fromtimestamp(start, timezone.utc).isoformat(),
            "end": datetime.fromtimestamp(end, timezone.utc).isoformat(),
        })
        url = f"{self.BASE_URL}/products/{self.PRODUCTS[symbol]}/candles?{query}"
        request = Request(url, headers={"User-Agent": "AutonomousTradingIntelligence/1",
                                        "Accept": "application/json"})
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise MarketDataError(f"Coinbase public candles request failed: {exc}") from exc
        if not isinstance(payload, list):
            raise MarketDataError("Malformed Coinbase candles response")
        candles = tuple(sorted((self._to_candle(row) for row in payload),
                               key=lambda candle: candle.timestamp))
        observed = datetime.now(timezone.utc)
        candles = tuple(c for c in candles if (observed - c.timestamp).total_seconds() >= 60)
        if len(candles) > limit:
            candles = candles[-limit:]
        if not candles:
            raise MarketDataError("Coinbase returned no completed candles")
        return candles

