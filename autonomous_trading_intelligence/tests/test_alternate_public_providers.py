import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from autonomous_trading.providers import CoinbasePublicData, KrakenPublicData, MarketDataError


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


def _closed_times():
    current_minute = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    return [int((current_minute - timedelta(minutes=offset)).timestamp())
            for offset in (3, 2, 1)]


@pytest.mark.parametrize(("provider_type", "symbol", "expected_host"), [
    (KrakenPublicData, "BTCUSD", "api.kraken.com"),
    (CoinbasePublicData, "BTCUSD", "api.exchange.coinbase.com"),
])
def test_public_usd_adapters_parse_only_closed_candles(provider_type, symbol, expected_host):
    times = _closed_times()
    if provider_type is KrakenPublicData:
        payload = {"error": [], "result": {
            "XXBTZUSD": [[t, "100", "103", "99", "101", "101", "10", 2]
                         for t in times],
            "last": times[-1],
        }}
    else:
        payload = [[t, "99", "103", "100", "101", "10"] for t in reversed(times)]

    with patch("autonomous_trading.providers.urlopen",
               return_value=Response(payload)) as request:
        candles = provider_type().fetch_klines(symbol, "1m", 3)

    assert len(candles) == 3
    assert candles[-1].close == 101
    url = request.call_args.args[0].full_url
    assert expected_host in url
    assert "api_key" not in url.lower()


@pytest.mark.parametrize("provider_type", [KrakenPublicData, CoinbasePublicData])
def test_public_usd_adapters_reject_malformed_or_empty_responses(provider_type):
    provider = provider_type()
    symbol = "BTCUSD"
    payload = ({"error": ["provider error"], "result": {}} if provider_type is KrakenPublicData
               else {"error": "invalid"})
    with patch("autonomous_trading.providers.urlopen", return_value=Response(payload)):
        with pytest.raises(MarketDataError):
            provider.fetch_klines(symbol, "1m", 3)


def test_usd_adapters_reject_unsupported_symbols_and_intervals():
    for provider_type in (KrakenPublicData, CoinbasePublicData):
        provider = provider_type()
        with pytest.raises(ValueError):
            provider.fetch_klines("BTCUSDT", "1m", 3)
        with pytest.raises(ValueError):
            provider.fetch_klines("BTCUSD", "5m", 3)
