"""日 K 缺交易日時，用其他來源補上。"""

from datetime import date, timedelta

import pytest

from marketdata import client as client_module
from marketdata.client import MarketData
from marketdata.gap_fill import fill_missing_days, missing_days
from marketdata.ports import SourceConfig
from marketdata.types import Bar

TODAY = date(2026, 12, 23)
HOLIDAY = date(2026, 12, 16)


def is_open(day):
    return day.weekday() < 5 and day != HOLIDAY


def bar(day, close, volume=100.0):
    return Bar(date=day, open=close - 1, close=close, high=close + 1, low=close - 2, volume=volume)


def series(first, last, close=100.0):
    day, out = date.fromisoformat(first), []
    while day <= date.fromisoformat(last):
        if is_open(day):
            out.append(bar(day.isoformat(), close))
        day += timedelta(days=1)
    return out


def without(bars, *days):
    return [item for item in bars if item.date not in days]


FULL = series("2026-12-10", "2026-12-23")


def test_missing_days_skips_weekend_holiday_and_today():
    assert missing_days(without(FULL, "2026-12-21", "2026-12-23"), is_open, TODAY) == ["2026-12-21"]
    assert missing_days(FULL, is_open, TODAY) == []
    assert missing_days([], is_open, TODAY) == []


def test_missing_days_includes_the_tail():
    assert missing_days(series("2026-12-10", "2026-12-18"), is_open, TODAY) == ["2026-12-21", "2026-12-22"]


def test_tail_gap_before_todays_moving_bar_uses_raw_price():
    own = without(FULL, "2026-12-21", "2026-12-22")
    own[-1] = bar("2026-12-23", 88.0)
    reference = [*series("2026-12-10", "2026-12-18"), bar("2026-12-21", 93.15), bar("2026-12-22", 90.45)]
    filled, added = fill_missing_days(own, reference, ["2026-12-21", "2026-12-22"], TODAY)
    assert added == ["2026-12-21", "2026-12-22"]
    assert [(b.date, b.close) for b in filled[-3:]] == [
        ("2026-12-21", 93.15), ("2026-12-22", 90.45), ("2026-12-23", 88.0)]


def test_interior_gap_is_scaled_to_the_adjusted_series():
    own = without([bar(b.date, 50.0) for b in FULL], "2026-12-15")
    filled, added = fill_missing_days(own, FULL, ["2026-12-15"], TODAY)
    patched = next(b for b in filled if b.date == "2026-12-15")
    assert added == ["2026-12-15"]
    assert (patched.open, patched.high, patched.low, patched.close) == pytest.approx((49.5, 50.5, 49.0, 50.0))
    assert patched.volume == 100.0


def test_gap_is_left_alone_when_adjustment_differs_on_each_side():
    own = without([bar(b.date, 97.0 if b.date < "2026-12-15" else 100.0) for b in FULL], "2026-12-15")
    assert fill_missing_days(own, FULL, ["2026-12-15"], TODAY) == (own, [])


def test_tail_gap_is_left_alone_when_latest_price_is_not_raw():
    own = [bar(b.date, 97.0) for b in series("2026-12-10", "2026-12-18")]
    assert fill_missing_days(own, FULL, ["2026-12-21"], TODAY) == (own, [])


# 00713 實例：12-21 除息 1.25 元，Yahoo 漏掉 12-21、12-22
RAW = [*[bar(b.date, 59.1) for b in series("2026-12-10", "2026-12-18")],
       bar("2026-12-21", 58.4), bar("2026-12-22", 58.0), bar("2026-12-23", 57.5)]
ADJUSTED = [*[bar(b.date, 57.85) for b in series("2026-12-10", "2026-12-18")], bar("2026-12-23", 57.5)]
RATIO = 57.85 / 59.1


@pytest.mark.parametrize("today", [TODAY, date(2026, 12, 24)])
@pytest.mark.parametrize("ex_day, expected", [
    ("2026-12-21", (58.4, 58.0)),
    ("2026-12-22", (58.4 * RATIO, 58.0)),
    ("2026-12-23", (58.4 * RATIO, 58.0 * RATIO)),
])
def test_gap_across_ex_dividend_uses_the_published_ratio(ex_day, expected, today):
    gaps = ["2026-12-21", "2026-12-22"]
    filled, added = fill_missing_days(ADJUSTED, RAW, gaps, today, {ex_day: RATIO, "2026-09-21": 0.98})
    assert added == gaps
    assert tuple(b.close for b in filled if b.date in gaps) == pytest.approx(expected)


@pytest.mark.parametrize("ratios", [{}, {"2026-12-21": 0.95}, {"2026-12-18": RATIO}, {"2026-12-24": RATIO}])
def test_gap_is_left_alone_when_ex_dividend_does_not_explain_it(ratios):
    assert fill_missing_days(ADJUSTED, RAW, ["2026-12-21", "2026-12-22"], TODAY, ratios) == (ADJUSTED, [])


class Vendor:
    supports_markets = {"TW"}

    def __init__(self, rows):
        self.rows, self.calls = rows, 0

    def fetch(self, symbols, config):
        self.calls += 1
        if isinstance(self.rows, Exception):
            raise self.rows
        return list(self.rows)


@pytest.fixture
def make(monkeypatch):
    class FixedDatetime(client_module.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 23, 10, 0, tzinfo=tz)

    monkeypatch.setattr(client_module, "datetime", FixedDatetime)

    def build(calendar=lambda market, day: is_open(day), **vendors):
        class Config:
            def sources_for(self, datatype, market):
                return [SourceConfig(vendor=name, priority=i) for i, name in enumerate(vendors)]

        md = MarketData(config=Config(), trading_day=calendar)
        md._kline_engine.vendors = vendors
        return md

    return build


def test_client_fills_from_next_source_and_reuses_it(make):
    main, spare = Vendor(without(FULL, "2026-12-21")), Vendor(FULL)
    md = make(main=main, spare=spare)
    for _ in range(3):
        bars, vendor = md.klines_with_vendor("0050", market="TW", days=250)
        assert [b.date for b in bars] == [b.date for b in FULL] and vendor == "main"
        assert {b.date: b.source for b in bars if b.source} == {"2026-12-21": "spare"}
    assert (main.calls, spare.calls) == (3, 1)


def test_client_asks_for_ex_dividends_only_when_needed(make, monkeypatch):
    calls = []

    def fetch(symbol, config):
        calls.append(symbol.code)
        return {"2026-12-21": RATIO}

    monkeypatch.setattr(client_module, "fetch_ex_ratios", fetch)
    make(main=Vendor(without(FULL, "2026-12-21")), finmind=Vendor(FULL)).klines("0050", market="TW", days=250)
    assert calls == []
    md = make(main=Vendor(ADJUSTED), finmind=Vendor(RAW))
    for _ in range(2):
        bars = md.klines("00713", market="TW", days=250)
        assert [(b.date, b.close, b.source) for b in bars[-3:-1]] == [
            ("2026-12-21", 58.4, "finmind"), ("2026-12-22", 58.0, "finmind")]
    assert calls == ["00713"]
    assert make(main=Vendor(ADJUSTED), other=Vendor(RAW)).klines("00713", market="TW", days=250) == ADJUSTED
    assert calls == ["00713"]


def test_failed_ex_dividend_lookup_keeps_the_other_filled_days(make, monkeypatch):
    def fail(symbol, config):
        raise RuntimeError("quota")

    monkeypatch.setattr(client_module, "fetch_ex_ratios", fail)
    md = make(main=Vendor(without(ADJUSTED, "2026-12-15")), finmind=Vendor(RAW))
    bars = md.klines("00713", market="TW", days=250)
    assert [b.date for b in bars if b.source] == ["2026-12-15"]


def test_client_keeps_requested_length(make):
    md = make(main=Vendor(without(FULL, "2026-12-21")[-5:]), spare=Vendor(FULL))
    bars = md.klines("0050", market="TW", days=5)
    assert [b.date for b in bars] == [b.date for b in FULL][-5:]


def test_complete_data_never_asks_another_source(make):
    spare = Vendor(FULL)
    assert make(main=Vendor(FULL), spare=spare).klines("0050", market="TW", days=250) == FULL
    assert spare.calls == 0


def test_client_keeps_original_when_no_source_can_help(make):
    partial = without(FULL, "2026-12-21")
    broken, empty = Vendor(RuntimeError("down")), Vendor([])
    md = make(main=Vendor(partial), broken=broken, empty=empty)
    assert md.klines("0050", market="TW", days=250) == partial
    assert md.klines("0050", market="TW", days=250) == partial
    assert (broken.calls, empty.calls) == (1, 1)


def test_no_check_without_calendar(make):
    partial, spare = without(FULL, "2026-12-21"), Vendor(FULL)
    assert make(calendar=None, main=Vendor(partial), spare=spare).klines("0050", market="TW", days=250) == partial
    assert spare.calls == 0


def test_day_absent_everywhere_is_treated_as_market_closure(make):
    closed = without(FULL, "2026-12-15")
    spare = Vendor(closed)
    md = make(main=Vendor(closed), spare=spare)
    for symbol in ("0050", "2330", "2454", "2317"):
        assert md.klines(symbol, market="TW", days=250) == closed
    assert spare.calls == 2


def test_empty_backup_does_not_mark_a_day_as_closed(make):
    partial, spare = without(FULL, "2026-12-21"), Vendor([])
    md = make(main=Vendor(partial), spare=spare)
    for symbol in ("0050", "2330", "2454"):
        md.klines(symbol, market="TW", days=250)
    spare.rows = FULL
    assert md.klines("2317", market="TW", days=250) == FULL


def test_us_gap_is_filled_and_kept_apart_from_taiwan(make):
    partial = without(FULL, "2026-12-22")
    main, spare = Vendor(partial), Vendor(FULL)
    main.supports_markets = spare.supports_markets = {"US", "TW"}
    md = make(main=main, spare=spare)
    bars = md.klines("TSLA", market="US", days=250)
    assert [(b.date, b.source) for b in bars if b.source] == [("2026-12-22", "spare")]
    md.klines("TSLA", market="TW", days=250)
    assert spare.calls == 2


def test_other_markets_are_not_checked(make):
    partial, spare = without(FULL, "2026-12-21"), Vendor(FULL)
    main = Vendor(partial)
    main.supports_markets = spare.supports_markets = {"HK"}
    assert make(main=main, spare=spare).klines("00700", market="HK", days=250) == partial
    assert spare.calls == 0


def test_absent_days_cover_halted_symbol_and_market_closure(make):
    closed = without(FULL, "2026-12-15")
    md = make(main=Vendor(closed), spare=Vendor(closed))
    md.klines("0050", market="TW", days=250)
    assert md.absent_days("0050", "TW") == {"2026-12-15"}
    assert md.absent_days("2330", "TW") == set()
    md.klines("2454", market="TW", days=250)
    assert md.absent_days("2330", "TW") == {"2026-12-15"}
    assert md.absent_days("2330", "US") == set()
