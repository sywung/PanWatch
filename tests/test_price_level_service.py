from datetime import datetime, timezone

from src.modules.portfolio.price_levels import PriceLevelParams
from src.modules.portfolio.price_level_service import (
    FORMULA_VERSION,
    FIXED_PRICE_LEVEL_PARAMS,
    build_price_level_row,
    clear_price_level_cache,
    completed_daily_bars,
    _cached_levels,
)
from src.modules.strategy.backtest.data_adapter import PriceBar
from src.modules.strategy.backtest.price_level_study import _setup_for_day


def _bars(count=90, start="2025-01-01"):
    from datetime import date, timedelta

    day = date.fromisoformat(start)
    rows = []
    for index in range(count):
        close = 50 + (index % 17) * 0.35 + index * 0.04
        target = day
        while target.weekday() >= 5:
            target += timedelta(days=1)
        rows.append(PriceBar(target.isoformat(), close, close + 1, close - 1, close, 1000))
        day = target + timedelta(days=1)
    return rows


def _stock():
    return {
        "symbol": "2330",
        "market": "TW",
        "name": "測試公司",
        "asset_type": "stock",
    }


def test_fixed_formula_parameters_match_selected_backtest_group():
    assert FIXED_PRICE_LEVEL_PARAMS == PriceLevelParams(
        entry_buffer_atr=1.0,
        stop_atr=2.0,
        max_stop_atr=3.0,
        support_mode="low20",
    )
    assert FORMULA_VERSION


def test_live_price_changes_stop_state_but_not_calculated_levels():
    clear_price_level_cache()
    history = _bars()
    base_date = history[-1].date
    base_close = history[-1].close
    quote_high = {"current_price": base_close + 20, "source_timestamp": "2025-05-06T14:00:00+08:00"}
    quote_low = {"current_price": base_close - 20, "source_timestamp": "2025-05-06T14:01:00+08:00"}
    positions = [{"account_id": 1, "account_name": "虛構帳戶", "quantity": 10, "cost_price": 50}]
    first = build_price_level_row(_stock(), positions, quote_high, history, "測試 K 線源", now=datetime(2025, 5, 6, 6, tzinfo=timezone.utc))
    second = build_price_level_row(_stock(), positions, quote_low, history, "測試 K 線源", now=datetime(2025, 5, 6, 6, tzinfo=timezone.utc))

    assert first["as_of_date"] == second["as_of_date"] == base_date
    assert first["stop"] == second["stop"]
    assert first["stop_state"] == "above_stop"
    assert second["stop_state"] == "below_stop"


def test_current_day_bar_is_ignored_until_after_close_buffer():
    history = _bars(50, start="2026-01-01")
    today = "2026-12-23"
    history.append(PriceBar(today, 100, 102, 98, 101, 1000))
    before_close = completed_daily_bars(history, "TW", datetime(2026, 12, 23, 5, 25, tzinfo=timezone.utc))
    after_buffer = completed_daily_bars(history, "TW", datetime(2026, 12, 23, 6, 0, tzinfo=timezone.utc))

    assert all(bar.date != today for bar in before_close)
    assert after_buffer[-1].date == today


def test_service_levels_match_backtest_setup_on_same_completed_day():
    clear_price_level_cache()
    history = _bars()
    setup = _setup_for_day(history, len(history) - 1, "2330", "TW", FIXED_PRICE_LEVEL_PARAMS)
    positions = [{"account_id": 1, "account_name": "虛構帳戶", "quantity": 10, "cost_price": 50}]
    row = build_price_level_row(
        _stock(), positions,
        {"current_price": setup.current_price, "source_timestamp": "2025-05-06T14:00:00+08:00"},
        history, "測試 K 線源", now=datetime(2025, 5, 6, 6, tzinfo=timezone.utc),
    )

    assert row["as_of_date"] == setup.signal_date
    assert row["support"]["upper"] == setup.buy_limit
    assert row["stop"]["value"] == setup.stop_loss
    assert row["pressure1"]["value"] == setup.target1


def test_insufficient_results_are_not_cached_and_can_recover(monkeypatch):
    clear_price_level_cache()
    history = _bars()
    as_of = history[-1].date
    import src.modules.portfolio.price_level_service as service

    original = service.compute_price_levels
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "compute_price_levels", counted)
    failed = _cached_levels("TW", "2330", as_of, [], 50)
    recovered = _cached_levels("TW", "2330", as_of, history, history[-1].close)

    assert failed.status == "insufficient"
    assert recovered.status != "insufficient"
    assert len(calls) == 2


def _rally_bars(last="2026-12-22"):
    """前段盤整、近期急漲：20 日低點遠在 3 ATR 之外。"""
    from datetime import date, timedelta

    end, days = date.fromisoformat(last), []
    while len(days) < 70:
        if end.weekday() < 5:
            days.append(end.isoformat())
        end -= timedelta(days=1)
    closes = [100.0] * 55 + [100 + 4 * step for step in range(1, 15)] + [150.0]
    return [{"date": day, "open": close, "high": close + 1, "low": close - 1, "close": close}
            for day, close in zip(reversed(days), closes, strict=True)]


def _rally_row(symbol, bars):
    from datetime import datetime, timezone

    from src.modules.portfolio.price_level_service import build_price_level_row

    stock = {"stock_id": 1, "symbol": symbol, "market": "TW", "name": "虛構標的"}
    return build_price_level_row(stock, [], {"current_price": 149}, bars, "yahoo",
                                 datetime(2026, 12, 23, 3, tzinfo=timezone.utc))


def test_capped_stop_above_support_is_still_shown():
    row = _rally_row("RALLY", _rally_bars())

    assert row["status"] == "ok"
    assert row["support"]["lower"] <= row["stop"]["value"] < 150
    assert row["support"]["upper"] is None
    assert "停損參考高於支撐" in row["reason"]
    assert row["stop_state"] in {"above_stop", "near_stop"}


def test_missing_recent_bars_are_flagged_as_stale():
    assert "日 K 只到 2026-12-18" in _rally_row("STALE", _rally_bars("2026-12-18"))["reason"]
    assert "日 K 只到" not in (_rally_row("FRESH", _rally_bars())["reason"] or "")


def test_missing_days_inside_the_formula_window_are_flagged():
    from datetime import datetime, timezone

    from src.modules.portfolio.price_level_service import build_price_level_row

    def reason(symbol, dropped, **kwargs):
        bars = [bar for bar in _rally_bars() if bar["date"] not in dropped]
        stock = {"stock_id": 1, "symbol": symbol, "market": "TW", "name": "虛構標的"}
        return build_price_level_row(stock, [], {"current_price": 149}, bars, "yahoo",
                                     datetime(2026, 12, 23, 3, tzinfo=timezone.utc), **kwargs)["reason"] or ""

    assert "日 K 中間缺 12-17、12-18，價位可能不準" in reason("GAP2", {"2026-12-17", "2026-12-18"})
    assert "12-14、12-15、12-16 等 4 天" in reason("GAP4", {f"2026-12-{day}" for day in (14, 15, 16, 17)})
    assert "中間缺" not in reason("NOGAP", set())
    # 已確認停牌或臨時休市的日子不算缺
    assert "中間缺" not in reason("HALT", {"2026-12-17"}, absent={"2026-12-17"})
    # 公式用不到的舊資料缺日不提示
    assert "中間缺" not in reason("OLD", {_rally_bars()[2]["date"]})
