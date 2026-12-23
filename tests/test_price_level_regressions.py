"""第二輪審查回歸測試；資料完全合成，不存取網路。"""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.modules.portfolio import price_levels
from src.modules.portfolio.price_levels import PriceLevelParams, compute_price_levels
from src.modules.strategy.backtest.cost_model import CostConfig, CostModel
from src.modules.strategy.backtest.data_adapter import PriceBar
from src.modules.strategy.backtest import price_level_study as study
from scripts import backtest_price_levels as runner


def make_bars(start="2025-01-01", count=100, close=100.0, volume=1000):
    day = date.fromisoformat(start)
    rows = []
    while len(rows) < count:
        if day.weekday() < 5:
            rows.append(PriceBar(day.isoformat(), close, close + 1, close - 1, close, volume))
        day += timedelta(days=1)
    return rows


def bar(day, open_price=10, high=10.5, low=9, close=10):
    return PriceBar(day, open_price, high, low, close, 1000)


def no_fee_model():
    return CostModel(CostConfig(commission_rate=0, min_commission=0, stamp_duty_rate=0,
                                transfer_fee_rate=0, slippage_bps=0))


def test_holdings_market_colon_and_lettered_tw_symbols(tmp_path):
    path = tmp_path / "holdings.txt"
    path.write_text("TW:1234\nUS:MOCK\n00123A\n00654L\n", encoding="utf-8")
    assert runner.parse_holdings(path) == [
        ("TW", "00123A"), ("TW", "00654L"), ("TW", "1234"), ("US", "MOCK")
    ]


def test_support_distance_is_fixed_half_atr(monkeypatch):
    history = [(str(i), 100, 101, 99, 100) for i in range(61)]
    monkeypatch.setattr(price_levels, "_history_context", lambda *args: (history, 100, 100, 1))
    monkeypatch.setattr(price_levels, "_candidate_levels", lambda *args: (
        [(99.6, "近支撐"), (98, "遠支撐")], [(102, "壓力"), (104, "遠壓力")]
    ))
    outcomes = [compute_price_levels([], 100, "US", "TEST", PriceLevelParams(entry_buffer_atr=x))
                for x in (0.25, 0.5, 1.0)]
    assert [item.support.value for item in outcomes] == [98, 98, 98]


def test_max_stop_basis_names_the_actual_cap(monkeypatch):
    history = [(str(i), 100, 101, 99, 100) for i in range(61)]
    monkeypatch.setattr(price_levels, "_history_context", lambda *args: (history, 100, 100, 1))
    monkeypatch.setattr(price_levels, "_candidate_levels", lambda *args: (
        [(95, "支撐")], [(102, "壓力"), (104, "遠壓力")]
    ))
    result = compute_price_levels([], 100, "US", "TEST",
                                  PriceLevelParams(stop_atr=5, max_stop_atr=2))
    assert result.stop_loss.value == 98
    assert "基準日收盤價 − 2×ATR" in result.stop_loss.basis
    assert "支撐 − 5×ATR" not in result.stop_loss.basis


def test_default_age_accepts_post_lunar_new_year_gap():
    history = make_bars(start="2026-01-01", count=80)
    as_of = "2026-03-02"
    latest = history[-1]
    history[-1] = replace(latest, date="2026-02-19")
    result = compute_price_levels(history, 100, "TW", "1234",
                                  replace(PriceLevelParams(), as_of_date=as_of))
    assert PriceLevelParams().max_data_age_days == 14
    assert result.status != "insufficient" or "過期" not in result.reason


def test_training_isolation_uses_71_future_trading_days_not_exit_date():
    trading_dates = [row.date for row in make_bars(start="2026-01-01", count=100)]
    split = trading_dates[72]
    assert study.has_training_isolation(trading_dates[0], trading_dates, split)
    assert not study.has_training_isolation(trading_dates[1], trading_dates, split)
    assert not hasattr(study, "split_training_validation")


def test_each_status_has_independent_order_and_position_slot(monkeypatch):
    history = make_bars(start="2026-01-01", count=120)
    signal_dates = {history[i].date for i in study._period_end_indices(history, "week")[:4]}
    cycle = {day: state for day, state in zip(sorted(signal_dates), ("ok", "no_add", "poor_rr", "ok"))}

    def setup_for_day(bars, index, symbol, market, params):
        day = bars[index].date
        return study.StudySetup(symbol, market, cycle.get(day, "ok"), day, 10, 9, 8, 12, 1)

    monkeypatch.setattr(study, "_setup_for_day", setup_for_day)
    all_states = study.simulate_symbol_a(history, "TEST", "US", PriceLevelParams(), no_fee_model(), 3000)
    separate = [study.simulate_symbol_a(history, "TEST", "US", PriceLevelParams(), no_fee_model(),
                                        3000, status_filter=state).trades
                for state in ("ok", "no_add", "poor_rr")]
    assert {(t.status, t.signal_date) for t in all_states.trades} == {
        (t.status, t.signal_date) for group in separate for t in group
    }


def test_verdict_uses_filled_trades_including_open_positions():
    stats = {"trades": 50, "closed_trades": 0, "average_net_pnl_pct": 0.1}
    assert runner._verdict(stats, 0.0)[0] == "PASS"


def test_validation_keeps_open_trades_and_also_reports_closed_only():
    closed = study.StudyTrade("TEST", "US", "ok", "2026-01-01", "2026-01-02", 10,
                              "2026-01-03", 11, 1, 30, 1, 0, "target", 1, 1, 1, 1, True)
    open_trade = replace(closed, exit_date="2026-01-04", net_pnl=10,
                         net_pnl_pct=0.3, exit_reason="open", closed=False)
    summaries = runner._validation_trade_summaries([closed, open_trade])
    assert summaries["all"]["trades"] == 2
    assert summaries["all"]["open_trades"] == 1
    assert summaries["closed_only"]["trades"] == 1


def test_random_control_keeps_open_trades_and_separates_closed_only():
    history = make_bars(start="2026-01-01", count=50, close=20)
    paired = [study.StudyTrade("TEST", "US", "ok", history[2].date, history[3].date,
                               20, history[-1].date, 20, 1, 10, 0.33, 0, "open", 20,
                               2, 1, 2, False) for _ in range(2)]
    result = study.random_entry_control_detailed(
        {("US", "TEST"): history}, paired, {("US", "TEST"): no_fee_model()},
        {"US": 3000}, repetitions=5, seed=7,
        validation_start=history[20].date, validation_end=history[30].date)
    assert result["all"]["minimum_trades"] == 2
    assert result["closed_only"]["minimum_trades"] == 0


def test_random_signal_candidates_cover_validation_range():
    history = make_bars(start="2026-01-01", count=100)
    candidates = study.random_candidate_indices(history, history[20].date, history[80].date)
    assert candidates[0] == 20
    assert candidates[-1] == 80


def test_random_atr_is_computed_on_random_signal_day_and_zero_distance_is_valid():
    history = make_bars(start="2026-01-01", count=30, close=20)
    paired = study.StudyTrade("TEST", "US", "ok", history[5].date, history[21].date,
                              20, history[25].date, 20, 10, 0, 0, 0, "open", 4,
                              999, 0, 0, False)
    result = study._random_trade("TEST", "US", paired, history[20], history[21], history[22:],
                                 no_fee_model(), 3000, 60, history[:21])
    assert result.atr == study.calculate_atr(history[:21], history[20].date)
    assert result.stop_distance_atr == 0
    assert result.target_distance_atr == 0


def test_skip_without_levels_is_counted_separately_from_small_quantity(monkeypatch):
    history = make_bars(start="2026-01-01", count=60)
    monkeypatch.setattr(study, "_setup_for_day", lambda bars, i, s, m, p:
                        study.StudySetup(s, m, "no_support", bars[i].date, 10, None, None, None, 1))
    result = study.simulate_symbol_a(history, "TEST", "US", PriceLevelParams(), no_fee_model(), 1)
    assert result.skipped_no_levels > 0
    assert result.skipped_quantity == 0


def test_short_b_windows_are_excluded_and_missing_support_status_is_counted(monkeypatch):
    history = make_bars(start="2026-01-01", count=40)
    monkeypatch.setattr(study, "_setup_for_day", lambda bars, i, s, m, p:
                        study.StudySetup(s, m, "no_support", bars[i].date, 10, None, None, 12, 1))
    result = study.simulate_symbol_b_detailed(history, "TEST", "US", PriceLevelParams(),
                                              no_fee_model(), 3000)
    assert result.excluded_short_windows > 0
    assert result.status_counts["no_support"] > 0


def test_b_no_support_with_target_exits_only_at_target():
    future = [replace(row, high=13) for row in make_bars("2026-02-02", 60, close=10)]
    result = study.simulate_exit_window("TEST", "US", "no_support", "2026-01-31",
                                        10, future, None, 12, no_fee_model(), 3000)
    assert result.exit_reason == "target"
    assert result.strategy_return_pct > 0


def test_fixed_notional_drawdown_is_additive_and_reports_largest_loss():
    trades = [
        study.StudyTrade("A", "US", "ok", "2026-01-01", "2026-01-02", 10,
                         "2026-01-03", 11, 1, 30, 1, 0, "target", 1, 1, 1, 1, True),
        study.StudyTrade("B", "US", "ok", "2026-01-01", "2026-01-02", 10,
                         "2026-01-04", 8, 1, -60, -2, 0, "stop_loss", 2, 1, 1, 1, True),
    ]
    stats = study.trade_statistics(trades)
    assert stats["max_drawdown_pct"] == 2
    assert stats["largest_loss_pct"] == -2


def test_buy_and_hold_return_uses_fixed_market_nominal_amount():
    history = [bar("2026-01-02", 33, 34, 32, 33),
               bar("2026-01-05", 36, 37, 35, 36)]
    result = runner._buy_hold_universe({}, [("TW", "TEST", history)],
                                       "2026-01-02", "2026-01-05")
    model = study.cost_model_for("TW", "TEST")
    quantity = int(100_000 // history[0].open)
    buy = model.fill("buy", history[0].open, quantity)
    sale = model.fill("sell", history[-1].close, quantity)
    expected = (sale.cash_delta + buy.cash_delta) / 100_000 * 100
    assert result["average_net_return_pct"] == round(expected, 6)


def test_cache_persists_failed_fetch_reason_and_reuses_without_network(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    calls = {"n": 0}

    class Vendor:
        def fetch(self, symbols, options):
            calls["n"] += 1
            raise RuntimeError("offline")

    first = runner.fetch_symbol("US", "TEST", cache, Vendor())
    second = runner.fetch_symbol("US", "TEST", cache, Vendor())
    assert calls["n"] == 4
    assert first == second
    assert "offline" in first[1]


def test_refresh_bypasses_failed_cache(tmp_path):
    cache = tmp_path / "cache"
    class Vendor:
        def fetch(self, symbols, options):
            return [type("Bar", (), {"date": "2025-01-02", "open": 10, "high": 11,
                                      "low": 9, "close": 10, "volume": 100})()]
    runner.save_cached_bars(cache / "US_TEST.json", [], "以前抓取失敗")
    bars, source = runner.fetch_symbol("US", "TEST", cache, Vendor(), refresh=True)
    assert len(bars) == 1 and source == "Yahoo"


@pytest.mark.parametrize("dates,period,expected", [
    (["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"], "month", [3]),
    (["2026-12-28", "2026-12-29", "2026-12-30"], "month", []),
    (["2026-12-21", "2026-12-22", "2026-12-23"], "week", []),
])
def test_period_end_requires_next_weekday_to_cross_calendar_period(dates, period, expected):
    bars = [bar(day) for day in dates]
    assert study._period_end_indices(bars, period) == expected


def test_setup_uses_recent_slice_and_matches_full_history(monkeypatch):
    history = make_bars(start="2025-01-01", count=150, close=100)
    full = compute_price_levels(history, history[-1].close, "US", "TEST",
                                replace(PriceLevelParams(), as_of_date=history[-1].date))
    seen = []
    actual = study.compute_price_levels

    def capture(bars, *args, **kwargs):
        seen.append(len(bars))
        return actual(bars, *args, **kwargs)

    monkeypatch.setattr(study, "compute_price_levels", capture)
    setup = study._setup_for_day(history, len(history) - 1, "TEST", "US", PriceLevelParams())
    sliced = compute_price_levels(history[-61:], history[-1].close, "US", "TEST",
                                  replace(PriceLevelParams(), as_of_date=history[-1].date))
    assert seen[0] <= 61
    assert setup.buy_limit == sliced.buy_upper.value
    assert full.buy_upper == sliced.buy_upper


def test_data_quality_flags_tw_and_reports_us_without_exclusion():
    tw = make_bars(start="2025-01-01", count=20)
    tw[8] = replace(tw[8], close=130, high=131)
    us = make_bars(start="2025-01-01", count=20)
    us[8] = replace(us[8], close=150, high=151)
    assert runner.check_data_quality(tw, "TW")["exclude"]
    assert runner.check_data_quality(us, "US")["exclude"] is False


def test_taiwan_first_five_trading_sessions_are_ignored_for_jump_rule():
    history = make_bars(start="2025-01-01", count=10, close=100)
    history[1] = replace(history[1], close=140)
    assert not runner.check_data_quality(history[:5], "TW", ipo_first_five=True)["exclude"]
    assert runner.check_data_quality(history[:5], "TW")["exclude"]


def test_old_five_year_window_is_not_mistaken_for_ipo_sessions():
    today = date.today()
    cutoff = today.replace(year=today.year - 5)
    old = make_bars((cutoff + timedelta(days=10)).isoformat(), 1)
    recent = make_bars((cutoff + timedelta(days=60)).isoformat(), 1)
    assert not runner._history_starts_with_listing(old)
    assert runner._history_starts_with_listing(recent)


def test_short_universe_history_is_excluded_but_short_holding_is_retained():
    short = make_bars(start="2025-01-01", count=749)
    histories = {("TW", "TEST"): short, ("TW", "HELD"): short}
    excluded = []
    kept, quality = runner._filter_universe_by_quality(
        histories, [("TW", "TEST")], [("TW", "HELD")], excluded)
    assert kept == [] and "750" in excluded[0]["reason"]
    assert len(quality) == 2


def test_universe_minimum_count_is_enforced_after_exclusions():
    with pytest.raises(ValueError, match="50.*20"):
        runner.ensure_minimum_universe({"TW": 49, "US": 20})
