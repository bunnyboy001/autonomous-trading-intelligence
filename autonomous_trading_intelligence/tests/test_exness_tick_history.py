from io import StringIO
from zipfile import ZipFile

import pytest

from autonomous_trading.exness_tick_history import (
    ExnessTick, parse_exness_tick_csv, parse_exness_tick_zip,
)
from autonomous_trading.providers import MarketDataError


HEADER = "Exness,Symbol,Timestamp,Bid,Ask\n"


def test_parses_exness_standard_symbol_bid_ask_and_spread():
    ticks, report = parse_exness_tick_csv(StringIO(
        HEADER
        + "Exness,XAUUSDm,2026-12-20T10:00:00.100Z,4300.10,4300.25\n"
        + "Exness,XAUUSDm,2026-12-20T10:00:00.250Z,4300.12,4300.27\n"
    ))
    assert len(ticks) == 2
    assert ticks[0] == ExnessTick(
        timestamp=ticks[0].timestamp, bid=4300.10, ask=4300.25
    )
    assert ticks[0].spread == pytest.approx(0.15)
    assert report.symbol == "XAUUSDm"
    assert report.ticks_accepted == 2
    assert report.rejected_rows == 0


def test_rejects_wrong_account_symbol_suffix():
    with pytest.raises(MarketDataError, match="Symbol mismatch"):
        parse_exness_tick_csv(StringIO(
            HEADER + "Exness,XAUUSD,2026-12-20T10:00:00Z,4300,4300.1\n"
        ))


@pytest.mark.parametrize("row", [
    "Exness,XAUUSDm,2026-12-20T10:00:00Z,0,4300.1\n",
    "Exness,XAUUSDm,2026-12-20T10:00:00Z,4300.2,4300.1\n",
    "Exness,XAUUSDm,2026-12-20 10:00:00,4300,4300.1\n",
    "Exness,XAUUSDm,2026-12-20T10:00:00Z,nan,4300.1\n",
])
def test_rejects_invalid_tick_rows(row):
    with pytest.raises(MarketDataError, match="Invalid Exness tick row"):
        parse_exness_tick_csv(StringIO(HEADER + row))


def test_rejects_duplicate_or_out_of_order_ticks():
    with pytest.raises(MarketDataError, match="strictly increasing"):
        parse_exness_tick_csv(StringIO(
            HEADER
            + "Exness,XAUUSDm,2026-12-20T10:00:01Z,4300,4300.1\n"
            + "Exness,XAUUSDm,2026-12-20T10:00:01Z,4300,4300.1\n"
        ))


def test_non_strict_mode_skips_malformed_rows_and_reports_them():
    ticks, report = parse_exness_tick_csv(StringIO(
        HEADER
        + "Exness,XAUUSDm,2026-12-20T10:00:00Z,4300,4300.1\n"
        + "Exness,XAUUSDm,invalid,4300,4300.1\n"
        + "Exness,XAUUSDm,2026-12-20T10:00:02Z,4300.2,4300.3\n"
    ), strict=False)
    assert len(ticks) == 2
    assert report.rows_read == 3
    assert report.rejected_rows == 1


def test_parses_single_csv_from_exness_zip(tmp_path):
    archive = tmp_path / "exness_ticks.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("XAUUSDm.csv", HEADER
            + "Exness,XAUUSDm,2026-12-20T10:00:00Z,4300,4300.1\n")
    ticks, report = parse_exness_tick_zip(archive)
    assert len(ticks) == 1
    assert report.source.endswith("!XAUUSDm.csv")


def test_rejects_zip_with_multiple_csv_files(tmp_path):
    archive = tmp_path / "ambiguous.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("one.csv", HEADER)
        bundle.writestr("two.csv", HEADER)
    with pytest.raises(MarketDataError, match="exactly one CSV"):
        parse_exness_tick_zip(archive)
