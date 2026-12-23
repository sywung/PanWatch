from dataclasses import replace

import pytest

from src.modules.portfolio.price_levels import PriceLevelParams, compute_price_levels
from src.modules.portfolio.tick_size import floor_to_tick, tick_size
from src.modules.strategy.backtest.data_adapter import PriceBar


def bars(count=80, direction=1):
    out = []
    for index in range(count):
        close = 120 - index * 0.55 if direction < 0 else 40 + index * 0.55
        out.append(PriceBar(f"2025-{(index // 28) + 1:02d}-{(index % 28) + 1:02d}",
                            close, close + 1, close - 1, close, 1000))
    return out


def test_tick_size_taiwan_equity_all_price_tiers():
    assert [tick_size("TW", "2330", value) for value in (9, 10, 49, 50, 99, 100, 499, 500, 999, 1000)] == [
        0.01, 0.05, 0.05, 0.1, 0.1, 0.5, 0.5, 1.0, 1.0, 5.0
    ]


def test_tick_size_etf_and_us():
    assert tick_size("TW", "0050", 49.99) == 0.01
    assert tick_size("TW", "0050", 50) == 0.05
    assert tick_size("US", "AAPL", 1000) == 0.01


def test_round_before_floor_avoids_binary_float_loss():
    assert floor_to_tick(7.789999961853027, 0.01) == 7.79


@pytest.mark.parametrize("count,expected", [(20, "insufficient"), (21, None), (60, None), (61, None)])
def test_minimum_history_boundaries(count, expected):
    result = compute_price_levels(bars(count), 95, "TW", "2330", PriceLevelParams())
    assert (result.status == "insufficient") is (expected == "insufficient")


def test_status_no_support_when_price_is_below_all_supports():
    result = compute_price_levels(bars(), 1, "TW", "2330", PriceLevelParams())
    assert result.status == "no_support"
    assert result.buy_lower.value is None and result.buy_upper.value is None
    assert result.stop_loss.value is None


def test_status_no_add_for_bearish_ma_order():
    history = bars(direction=-1)
    result = compute_price_levels(history, 83, "TW", "2330", PriceLevelParams())
    assert result.status == "no_add"
    assert result.ma20 < result.ma60


def test_status_poor_rr_and_ok():
    history = bars()
    poor = compute_price_levels(history, 84, "TW", "2330", PriceLevelParams(entry_buffer_atr=1))
    good = compute_price_levels(history, 84, "TW", "2330", PriceLevelParams(entry_buffer_atr=0.25))
    assert poor.status == "poor_rr"
    assert good.status == "ok"


def test_rounded_levels_preserve_required_order_or_remove_buy_zone():
    for market, symbol, history, price in [
        ("TW", "2330", bars(), 84), ("TW", "0050", bars(), 84), ("US", "AAPL", bars(), 84)
    ]:
        result = compute_price_levels(history, price, market, symbol, PriceLevelParams())
        if result.buy_lower.value is not None:
            assert result.stop_loss.value < result.buy_lower.value <= result.buy_upper.value
            assert result.buy_upper.value <= result.current_price < result.target1.value < result.target2.value
        else:
            assert result.reason


def test_truncating_future_bars_does_not_change_asof_result():
    history = bars(100)
    as_of = history[69].date
    params = replace(PriceLevelParams(), as_of_date=as_of)
    full = compute_price_levels(history, history[69].close + 3, "TW", "2330", params)
    truncated = compute_price_levels(history[:70], history[69].close + 3, "TW", "2330", params)
    assert full == truncated


def test_stale_data_is_insufficient_and_has_reason():
    params = replace(PriceLevelParams(), as_of_date="2026-12-22")
    result = compute_price_levels(bars(70), 90, "US", "AAPL", params)
    assert result.status == "insufficient"
    assert "過期" in result.reason

