from datetime import datetime, timedelta, timezone

import pytest

from autonomous_trading.live_feed import CandleStore, LiveCandleCollector
from autonomous_trading.market_data import Candle
from autonomous_trading.provider_registry import (
    HealthState, ProviderCapabilityRegistry, ValidatedFailoverProvider,
    classify_failure,
)
from autonomous_trading.providers import MarketDataError


def _candles():
    now = datetime.now(timezone.utc)
    latest = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
    return tuple(
        Candle(latest - timedelta(minutes=offset), 100, 103, 99, 101, 10)
        for offset in (2, 1, 0)
    )


class FakeProvider:
    INTERVALS = {"1m"}
    ROUTER_SYMBOLS = ("BTCUSDT",)
    BASE_URL = "https://provider.invalid"
    WEBSOCKET_URL = "wss://provider.invalid"
    quote_currency = "USDT"
    candle_source_name = "Fake source"

    def __init__(self, name, candles, error=None):
        self.provider_name = name
        self.candles = tuple(candles)
        self.error = error

    def fetch_klines(self, symbol, interval, limit):
        if self.error:
            raise self.error
        return self.candles[-limit:]


def test_health_is_persisted_independently_per_transport_and_symbol(tmp_path):
    registry = ProviderCapabilityRegistry(tmp_path / "providers.sqlite")
    registry.register("venue", "USD", ("BTCUSD", "ETHUSD"), ("1m",),
                      "https://rest.invalid", "wss://stream.invalid")
    registry.record("venue", "REST", "BTCUSD", HealthState.HEALTHY, "validated")
    registry.record("venue", "WEBSOCKET", "BTCUSD", HealthState.DISCONNECTED, "DNS failure")
    registry.record("venue", "REST", "ETHUSD", HealthState.STALE, "old candle")

    assert registry.get("venue", "REST", "BTCUSD").state == HealthState.HEALTHY
    assert registry.get("venue", "WEBSOCKET", "BTCUSD").state == HealthState.DISCONNECTED
    assert registry.get("venue", "REST", "ETHUSD").state == HealthState.STALE
    assert registry.list_capabilities()[0]["symbols"] == ["BTCUSD", "ETHUSD"]


@pytest.mark.parametrize(("stage", "error", "status", "expected"), [
    ("dns", "Temporary failure in name resolution", None, "dns_failure"),
    ("tcp", "timed out", None, "tcp_timeout"),
    ("tls", "certificate verify failed", None, "tls_failure"),
    ("http", "", 429, "rate_limited"),
    ("http", "", 403, "http_access_denied_cause_unknown"),
    ("http", "", 451, "legal_restriction_reported_not_geolocation_verified"),
])
def test_endpoint_failure_classification_does_not_infer_geography(
    stage, error, status, expected
):
    assert classify_failure(stage, error=error, status_code=status) == expected


def test_same_quote_failover_requires_overlap_and_does_not_duplicate_candles(tmp_path):
    candles = _candles()
    store = CandleStore(tmp_path / "feed.sqlite")
    registry = ProviderCapabilityRegistry(store)
    primary = FakeProvider("Primary", candles)
    secondary = FakeProvider("Secondary", candles)
    router = ValidatedFailoverProvider(
        (primary, secondary), store, registry, quote_currency="USDT",
    )
    collector = LiveCandleCollector(store, router)

    first = collector.collect_once(["BTCUSDT"], "1m", 3)[0]
    assert first.healthy and first.inserted == 3

    primary.error = MarketDataError("primary unavailable")
    fallback = collector.collect_once(["BTCUSDT"], "1m", 3)[0]
    assert fallback.healthy and fallback.inserted == 0
    assert fallback.provider == "Secondary"
    assert store.load("BTCUSDT", "1m", 3) == candles
    assert router.provenance_for("BTCUSDT") == "Secondary"


def test_failover_rejects_conflicting_candles_and_no_overlap(tmp_path):
    store = CandleStore(tmp_path / "feed.sqlite")
    registry = ProviderCapabilityRegistry(store)
    old = _candles()
    store.ensure_source("BTCUSDT", "1m", "Router")
    store.upsert("BTCUSDT", "1m", old)
    conflict = tuple(
        Candle(c.timestamp, c.open * 1.5, c.high * 1.5, c.low * 1.5,
               c.close * 1.5, c.volume)
        for c in old
    )
    primary = FakeProvider("Primary", (), MarketDataError("offline"))
    secondary = FakeProvider("Secondary", conflict)
    router = ValidatedFailoverProvider(
        (primary, secondary), store, registry, quote_currency="USDT",
    )
    with pytest.raises(MarketDataError, match="No validated"):
        router.fetch_klines("BTCUSDT", "1m", 3)

    no_history_store = CandleStore(tmp_path / "empty.sqlite")
    no_history_registry = ProviderCapabilityRegistry(no_history_store)
    no_history_router = ValidatedFailoverProvider(
        (primary, FakeProvider("Other", old)), no_history_store,
        no_history_registry, quote_currency="USDT",
    )
    with pytest.raises(MarketDataError, match="overlapping"):
        no_history_router.fetch_klines("BTCUSDT", "1m", 3)


def test_router_rejects_stale_candidate_instead_of_substituting_data(tmp_path):
    latest = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(days=1)
    stale = tuple(
        Candle(latest - timedelta(minutes=offset),
               100, 103, 99, 101, 10)
        for offset in (2, 1, 0)
    )
    store = CandleStore(tmp_path / "feed.sqlite")
    router = ValidatedFailoverProvider(
        (FakeProvider("Stale", stale),), store,
        ProviderCapabilityRegistry(store), quote_currency="USDT",
    )
    with pytest.raises(MarketDataError, match="stale"):
        router.fetch_klines("BTCUSDT", "1m", 3)
    assert store.load("BTCUSDT", "1m") == ()


def test_usd_and_usdt_providers_are_never_mixed(tmp_path):
    store = CandleStore(tmp_path / "feed.sqlite")
    with pytest.raises(ValueError, match="No public providers"):
        ValidatedFailoverProvider(
            (FakeProvider("USDT", _candles()),), store,
            ProviderCapabilityRegistry(store), quote_currency="USD",
        )
