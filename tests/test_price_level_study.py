from src.modules.strategy.backtest.cost_model import CostConfig, CostModel
from src.modules.strategy.backtest.data_adapter import PriceBar
from src.modules.strategy.backtest.price_level_study import (
    StudySetup,
    cluster_bootstrap_ci,
    has_training_isolation,
    simulate_setup,
)


def bar(day, open_price, high, low, close):
    return PriceBar(day, open_price, high, low, close, 10000)


def setup(**overrides):
    values = dict(symbol="TEST", market="US", status="ok", signal_date="2026-01-01",
                  current_price=10, buy_limit=9, stop_loss=8, target1=12, atr=1)
    values.update(overrides)
    return StudySetup(**values)


def no_fee_model():
    return CostModel(CostConfig(commission_rate=0, min_commission=0, stamp_duty_rate=0,
                                transfer_fee_rate=0, slippage_bps=0))


def test_unfilled_limit_order_expires_without_trade():
    bars = [bar("2026-01-02", 10, 10.5, 9.5, 10) for _ in range(10)]
    result = simulate_setup(setup(), bars, no_fee_model(), 3000)
    assert result.trades == () and result.unfilled_orders == 1


def test_gap_below_limit_fills_at_open_and_never_worse_than_limit():
    result = simulate_setup(setup(), [bar("2026-01-02", 8.8, 9.2, 8.7, 9)],
                            CostModel(CostConfig(commission_rate=0, min_commission=0,
                                                 stamp_duty_rate=0, transfer_fee_rate=0,
                                                 slippage_bps=5)), 3000)
    trade = result.trades[0]
    assert trade.entry_price <= 9 and trade.entry_price >= 8.8
    assert trade.closed is False


def test_close_stop_is_sold_at_next_open():
    bars = [bar("2026-01-02", 9, 9.5, 8.5, 9),
            bar("2026-01-05", 8.8, 9, 7.5, 7.9),
            bar("2026-01-06", 7.4, 8, 7.2, 7.8)]
    trade = simulate_setup(setup(), bars, no_fee_model(), 3000).trades[0]
    assert trade.exit_date == "2026-01-06" and trade.exit_price == 7.4
    assert trade.exit_reason == "stop_loss"


def test_intraday_stop_break_but_close_recovers_does_not_exit():
    bars = [bar("2026-01-02", 9, 9.5, 8.5, 9),
            bar("2026-01-05", 9, 9.2, 7.5, 8.5),
            bar("2026-01-06", 9, 9.3, 8.5, 9)]
    trade = simulate_setup(setup(), bars, no_fee_model(), 3000).trades[0]
    assert trade.exit_date == "2026-01-06" and trade.exit_reason == "open"


def test_same_day_target_and_close_stop_uses_stop_next_day():
    bars = [bar("2026-01-02", 9, 9.5, 8.5, 9),
            bar("2026-01-05", 9, 12.5, 7.5, 7.9),
            bar("2026-01-06", 7.2, 8, 7, 7.5)]
    trade = simulate_setup(setup(), bars, no_fee_model(), 3000).trades[0]
    assert trade.exit_reason == "stop_loss" and trade.exit_date == "2026-01-06"


def test_target_and_max_holding_expiry():
    targeted = simulate_setup(setup(), [bar("2026-01-02", 9, 9.5, 8.5, 9),
                                        bar("2026-01-05", 12.5, 13, 12, 12.8)],
                              no_fee_model(), 3000).trades[0]
    assert targeted.exit_price == 12.5 and targeted.exit_reason == "target"
    expired = simulate_setup(setup(), [bar(f"2026-02-{day:02d}", 9, 9.5, 8.5, 9)
                                       for day in range(1, 62)], no_fee_model(), 3000,
                             max_hold_days=60).trades[0]
    assert expired.exit_reason == "expire" and expired.holding_days == 60


def test_end_of_data_open_trade_is_retained_and_valued():
    result = simulate_setup(setup(), [bar("2026-01-02", 9, 9.5, 8.5, 9)],
                            no_fee_model(), 3000)
    assert result.open_positions == 1
    assert result.trades[0].closed is False
    assert result.trades[0].exit_price == 9


def test_training_signals_crossing_cut_are_isolated():
    dates = [f"2026-01-{day:02d}" for day in range(1, 32)]
    assert has_training_isolation("2026-01-01", dates, "2026-01-30", required_days=20)
    assert not has_training_isolation("2026-01-10", dates, "2026-01-30", required_days=20)


def test_cluster_bootstrap_is_reproducible():
    sample = [("2026-01", 2.0), ("2026-01", -1.0), ("2026-02", 3.0), ("2026-03", -2.0)]
    assert cluster_bootstrap_ci(sample, seed=42) == cluster_bootstrap_ci(sample, seed=42)


def test_taiwan_stock_and_etf_cost_configs():
    from src.modules.strategy.backtest.price_level_study import cost_model_for

    stock = cost_model_for("TW", "2330")
    etf = cost_model_for("TW", "0050")
    assert stock.cfg.commission_rate == etf.cfg.commission_rate == 0.001425
    assert stock.cfg.min_commission == etf.cfg.min_commission == 20
    assert stock.cfg.stamp_duty_rate == 0.003 and etf.cfg.stamp_duty_rate == 0.001
    assert stock.cfg.slippage_bps == etf.cfg.slippage_bps == 5

