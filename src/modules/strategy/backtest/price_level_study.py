"""持股價位公式研究用事件模擬與統計；不修改共用回測引擎。"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from datetime import date, timedelta
from statistics import mean

from src.modules.portfolio.price_levels import (
    PriceLevelParams, PriceLevels, calculate_atr, compute_price_levels,
)
from src.modules.strategy.backtest.cost_model import CostConfig, CostModel, Fill
from src.modules.strategy.backtest.data_adapter import PriceBar

FIXED_NOMINAL = {"TW": 100_000.0, "US": 3_000.0}


@dataclass(frozen=True)
class StudySetup:
    """某個收盤決策日得到的一組回測價位。"""

    symbol: str
    market: str
    status: str
    signal_date: str
    current_price: float
    buy_limit: float | None
    stop_loss: float | None
    target1: float | None
    atr: float | None


@dataclass(frozen=True)
class StudyTrade:
    """已平倉或期末估值的單筆模擬交易。"""

    symbol: str
    market: str
    status: str
    signal_date: str
    entry_date: str
    entry_price: float
    exit_date: str
    exit_price: float
    quantity: int
    net_pnl: float
    net_pnl_pct: float
    fees: float
    exit_reason: str
    holding_days: int
    atr: float | None
    stop_distance_atr: float | None
    target_distance_atr: float | None
    closed: bool


@dataclass(frozen=True)
class SimulationResult:
    """模擬輸出與期末仍有效的委託／部位數量。"""

    trades: tuple[StudyTrade, ...] = ()
    skipped_quantity: int = 0
    skipped_no_levels: int = 0
    valid_orders: int = 0
    valid_orders_by_status: dict[str, int] | None = None
    unfilled_orders: int = 0
    pending_orders: int = 0
    open_positions: int = 0
    consumed_through: str | None = None
    skip_reason: str | None = None


@dataclass(frozen=True)
class ExitComparison:
    """已持有者依價位出場與繼續持有的單窗比較。"""

    symbol: str
    market: str
    status: str
    signal_date: str
    exit_date: str
    exit_reason: str
    strategy_return_pct: float
    hold_return_pct: float
    strategy_max_drawdown_pct: float
    hold_max_drawdown_pct: float
    holding_days: int


@dataclass(frozen=True)
class ExitStudyResult:
    """模擬 B 的比較結果及資料不足、各狀態視窗數。"""

    comparisons: tuple[ExitComparison, ...] = ()
    excluded_short_windows: int = 0
    status_counts: dict[str, int] | None = None


def cost_model_for(market: str, symbol: str) -> CostModel:
    """依市場與 ETF 類別建立任務指定的成本模型。"""
    if str(market).upper() == "TW":
        etf = str(symbol).strip().upper().startswith("00")
        return CostModel(CostConfig(commission_rate=0.001425, min_commission=20,
                                    stamp_duty_rate=0.001 if etf else 0.003,
                                    transfer_fee_rate=0, slippage_bps=5))
    return CostModel(CostConfig(commission_rate=0, min_commission=0, stamp_duty_rate=0,
                                transfer_fee_rate=0, slippage_bps=5))


def setup_from_levels(symbol: str, market: str, signal_date: str, price: float,
                      levels: PriceLevels) -> StudySetup:
    """把價位公式輸出轉成模擬器可使用的決策。"""
    return StudySetup(symbol, market, levels.status, signal_date, float(price),
                      levels.buy_upper.value, levels.stop_loss.value,
                      levels.target1.value, levels.atr)


def _entry_fill(model: CostModel, observed_price: float, limit_price: float,
                quantity: int) -> Fill:
    """買進滑價受限價約束，正常 5bps 成交不得穿越限價。"""
    candidate = model.fill("buy", observed_price, quantity)
    if candidate.fill_price <= limit_price:
        return candidate
    bounded = CostModel(replace(model.cfg, slippage_bps=0))
    return bounded.fill("buy", limit_price, quantity)


def _make_trade(setup: StudySetup, entry_bar: PriceBar, entry: Fill,
                exit_bar: PriceBar, exit_price: float, reason: str, model: CostModel,
                atr: float | None, stop: float | None, target: float | None,
                closed: bool, held: int) -> StudyTrade:
    sale = model.fill("sell", exit_price, entry.quantity)
    net = sale.cash_delta + entry.cash_delta
    nominal = FIXED_NOMINAL[setup.market]
    return StudyTrade(
        setup.symbol, setup.market, setup.status, setup.signal_date, entry_bar.date,
        entry.fill_price, exit_bar.date, float(exit_price), entry.quantity,
        round(net, 4), round(net / nominal * 100, 6),
        round(entry.friction + sale.friction, 4), reason, held, atr,
        (entry.fill_price - stop) / atr if atr and stop is not None else None,
        (target - entry.fill_price) / atr if atr and target is not None else None,
        closed,
    )


def _find_entry(setup, future, model, cash_amount, order_days):
    order_window = future[:max(1, order_days)]
    index = next((i for i, bar in enumerate(order_window) if bar.low <= setup.buy_limit), None)
    if index is None:
        if len(future) < max(1, order_days):
            return SimulationResult(pending_orders=1, consumed_through=future[-1].date,
                                    skip_reason="期末仍有效的限價單")
        return SimulationResult(unfilled_orders=1, consumed_through=order_window[-1].date,
                                skip_reason="十個交易日內未成交")
    bar = order_window[index]
    observed = bar.open if bar.open <= setup.buy_limit else setup.buy_limit
    quantity = int(cash_amount // observed) if observed > 0 else 0
    if quantity < 1:
        return SimulationResult(skipped_quantity=1, consumed_through=bar.date,
                                skip_reason="固定名目金額不足一股")
    fill = _entry_fill(model, observed, setup.buy_limit, quantity)
    if fill.fill_price > setup.buy_limit:
        raise AssertionError("限價買進成交價超過限價")
    return index, bar, fill


def _exit_decision(entry_bar, future, stop_loss, target1, max_hold_days):
    """A、B 與隨機對照共用的停損、目標、到期與估值流程。"""
    pending_stop = stop_loss is not None and entry_bar.close < stop_loss
    for held, bar in enumerate(future, 1):
        if pending_stop:
            return bar, bar.open, "stop_loss", held, True
        target_hit = target1 is not None and (bar.open >= target1 or bar.high >= target1)
        if stop_loss is not None and bar.close < stop_loss:
            pending_stop = True
            continue
        if target_hit:
            price = bar.open if bar.open >= target1 else target1
            return bar, price, "target", held, True
        if held >= max_hold_days:
            return bar, bar.close, "expire", held, True
    if future:
        last = future[-1]
        return last, last.close, "open", len(future), False
    return entry_bar, entry_bar.close, "open", 0, False


def _position_result(setup, future, entry_index, entry_bar, entry, model, max_hold_days):
    after_entry = future[entry_index + 1:]
    exit_bar, exit_price, reason, held, closed = _exit_decision(
        entry_bar, after_entry, setup.stop_loss, setup.target1, max_hold_days)
    trade = _make_trade(setup, entry_bar, entry, exit_bar, exit_price, reason,
                        model, setup.atr, setup.stop_loss, setup.target1, closed, held)
    return SimulationResult((trade,), open_positions=0 if closed else 1,
                            consumed_through=exit_bar.date)


def simulate_setup(setup: StudySetup, bars: list[PriceBar], cost_model: CostModel,
                   cash_amount: float, order_days: int = 10,
                   max_hold_days: int = 60) -> SimulationResult:
    """模擬一筆限價掛單與後續部位，包含隔日停損及期末估值。"""
    future = [bar for bar in sorted(bars, key=lambda item: item.date)
              if bar.date > setup.signal_date]
    if setup.buy_limit is None or setup.stop_loss is None or setup.target1 is None:
        return SimulationResult(skip_reason="沒有完整買進與出場價位")
    if not future:
        return SimulationResult(pending_orders=1, skip_reason="訊號後沒有交易日")
    entry = _find_entry(setup, future, cost_model, cash_amount, order_days)
    if isinstance(entry, SimulationResult):
        return entry
    index, entry_bar, fill = entry
    return _position_result(setup, future, index, entry_bar, fill, cost_model, max_hold_days)


def has_training_isolation(signal_date: str, trading_dates: list[str] | tuple[str, ...],
                           split_date: str, required_days: int = 71) -> bool:
    """依訊號日判斷切點前是否還有掛單、持有與次日停損所需交易日。"""
    remaining = sum(signal_date < day < split_date for day in trading_dates)
    return remaining >= required_days


def cluster_bootstrap_ci(monthly_returns: list[tuple[str, float]], seed: int = 20261222,
                         repetitions: int = 2000) -> tuple[float, float] | None:
    """以訊號月份為群集重抽樣，回傳平均單筆報酬的 95% 區間。"""
    clusters: dict[str, list[float]] = {}
    for month, value in monthly_returns:
        clusters.setdefault(month, []).append(float(value))
    months = sorted(clusters)
    if not months:
        return None
    rng = random.Random(seed)
    estimates = []
    for _ in range(max(1, repetitions)):
        picked = [rng.choice(months) for _ in months]
        values = [value for month in picked for value in clusters[month]]
        estimates.append(mean(values))
    estimates.sort()
    low = estimates[int((len(estimates) - 1) * 0.025)]
    high = estimates[int((len(estimates) - 1) * 0.975)]
    return round(low, 6), round(high, 6)


def _max_drawdown(values: list[float]) -> float:
    peak = values[0] if values else 1.0
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            worst = max(worst, (peak - value) / peak)
    return worst


def _exit_path(future, base_price, stop_loss, target1, max_hold_days):
    entry_bar = PriceBar("signal", base_price, base_price, base_price, base_price, 0)
    exit_bar, exit_price, reason, held, closed = _exit_decision(
        entry_bar, future, stop_loss, target1, max_hold_days)
    exit_index = next((index for index, bar in enumerate(future) if bar.date == exit_bar.date), 0)
    strategy_values = [1.0] + [bar.close / base_price for bar in future[:exit_index]]
    strategy_values.append(exit_price / base_price)
    if not closed and exit_index < len(future) - 1:
        strategy_values.extend([exit_price / base_price] * (len(future) - exit_index - 1))
    hold_values = [1.0] + [bar.close / base_price for bar in future]
    return strategy_values, hold_values, exit_index, exit_price, reason


def _wealth_after_sale(model, price, quantity, base_price):
    return model.fill("sell", price, quantity).cash_delta / (base_price * quantity)


def simulate_exit_window(symbol: str, market: str, status: str, signal_date: str,
                         base_price: float, bars: list[PriceBar], stop_loss: float | None,
                         target1: float | None, cost_model: CostModel,
                         cash_amount: float, max_hold_days: int = 60) -> ExitComparison | None:
    """比較持有 60 日與按收盤停損／盤中目標出場；兩者只扣賣出成本。"""
    future = [bar for bar in sorted(bars, key=lambda item: item.date)
              if bar.date > signal_date][:max_hold_days]
    quantity = int(cash_amount // base_price) if base_price > 0 else 0
    if not future or quantity < 1:
        return None
    strat_values, hold_values, exit_index, exit_price, reason = _exit_path(
        future, base_price, stop_loss, target1, max_hold_days)
    strategy_wealth = _wealth_after_sale(cost_model, exit_price, quantity, base_price)
    hold_wealth = _wealth_after_sale(cost_model, future[-1].close, quantity, base_price)
    strat_values = _cash_curve(strat_values, strategy_wealth, exit_index, len(future))
    hold_values[-1] = hold_wealth
    return ExitComparison(
        symbol, market, status, signal_date, future[exit_index].date, reason,
        round((strategy_wealth - 1) * 100, 6), round((hold_wealth - 1) * 100, 6),
        round(_max_drawdown(strat_values) * 100, 6),
        round(_max_drawdown(hold_values) * 100, 6), exit_index + 1,
    )


def _cash_curve(values, sale_wealth, exit_index, window_length):
    if len(values) < window_length + 1:
        values.append(sale_wealth)
        values.extend([sale_wealth] * max(0, window_length - exit_index - 1))
    else:
        values[-1] = sale_wealth
    return values


def _setup_for_day(bars: list[PriceBar], index: int, symbol: str, market: str,
                   params: PriceLevelParams) -> StudySetup:
    bar = bars[index]
    recent = bars[max(0, index - 60):index + 1]
    levels = compute_price_levels(recent, bar.close, market, symbol,
                                  replace(params, as_of_date=bar.date))
    return setup_from_levels(symbol, market, bar.date, bar.close, levels)


def _period_end_indices(bars: list[PriceBar], period: str) -> list[int]:
    indices = []
    for index, bar in enumerate(bars):
        day = date.fromisoformat(bar.date)
        next_day = day + timedelta(days=1)
        while next_day.weekday() >= 5:
            next_day += timedelta(days=1)
        same_period = _period_key(day, period) == _period_key(next_day, period)
        if not same_period:
            indices.append(index)
    return indices


def _period_key(day: date, period: str) -> tuple[int, int]:
    if period == "month":
        return day.year, day.month
    iso = day.isocalendar()
    return iso.year, iso.week


def simulate_symbol_a(bars: list[PriceBar], symbol: str, market: str,
                      params: PriceLevelParams, cost_model: CostModel,
                      cash_amount: float, start_date: str | None = None,
                      end_date: str | None = None, status_filter: str | None = None,
                      order_days: int = 10, max_hold_days: int = 60,
                      training_split_date: str | None = None) -> SimulationResult:
    """逐週訊號依狀態各自模擬，每個狀態各有一張單或部位名額。"""
    history = sorted(bars, key=lambda item: item.date)
    signal_indices = [index for index in _period_end_indices(history, "week")
                      if (start_date is None or history[index].date >= start_date)
                      and (end_date is None or history[index].date <= end_date)]
    if training_split_date:
        dates = [bar.date for bar in history]
        signal_indices = [index for index in signal_indices
                          if has_training_isolation(history[index].date, dates, training_split_date)]
    setups = {index: _setup_for_day(history, index, symbol, market, params)
              for index in signal_indices}
    skipped_no_levels = sum(setup.buy_limit is None or setup.stop_loss is None or setup.target1 is None
                            for setup in setups.values())
    states = (status_filter,) if status_filter else ("no_add", "poor_rr", "ok")
    parts = [_simulate_symbol_a_state(history, signal_indices, symbol, market, params,
                                      cost_model, cash_amount, state, order_days, max_hold_days, setups)
             for state in states]
    combined = _combine_simulations(parts)
    return replace(combined, skipped_no_levels=combined.skipped_no_levels + skipped_no_levels)


def _simulate_symbol_a_state(history, signal_indices, symbol, market, params,
                             cost_model, cash_amount, status_filter, order_days,
                             max_hold_days, setups):
    trades: list[StudyTrade] = []
    skipped = no_levels = valid_orders = unfilled = pending = open_positions = 0
    consumed = ""
    next_allowed = 0
    for index in signal_indices:
        if index < next_allowed:
            continue
        setup = setups[index]
        if setup.status != status_filter:
            continue
        if setup.buy_limit is None or setup.stop_loss is None or setup.target1 is None:
            no_levels += 1
            continue
        valid_orders += 1
        result = simulate_setup(setup, history[index + 1:], cost_model,
                                cash_amount, order_days, max_hold_days)
        trades.extend(result.trades)
        skipped += result.skipped_quantity
        no_levels += result.skipped_no_levels
        unfilled += result.unfilled_orders
        pending += result.pending_orders
        open_positions += result.open_positions
        if result.consumed_through:
            consumed = max(consumed, result.consumed_through)
            while next_allowed < len(history) and history[next_allowed].date <= result.consumed_through:
                next_allowed += 1
        else:
            next_allowed = index + 1
    return SimulationResult(tuple(trades), skipped, no_levels, valid_orders,
                            {status_filter: valid_orders}, unfilled, pending,
                            open_positions, consumed or None)


def _combine_simulations(parts: list[SimulationResult]) -> SimulationResult:
    return SimulationResult(
        trades=tuple(sorted((trade for item in parts for trade in item.trades),
                            key=lambda trade: (trade.signal_date, trade.status))),
        skipped_quantity=sum(item.skipped_quantity for item in parts),
        skipped_no_levels=sum(item.skipped_no_levels for item in parts),
        valid_orders=sum(item.valid_orders for item in parts),
        valid_orders_by_status={status: sum((item.valid_orders_by_status or {}).get(status, 0)
                                            for item in parts)
                                for status in ("no_add", "poor_rr", "ok")},
        unfilled_orders=sum(item.unfilled_orders for item in parts),
        pending_orders=sum(item.pending_orders for item in parts),
        open_positions=sum(item.open_positions for item in parts),
        consumed_through=max((item.consumed_through or "" for item in parts), default="") or None,
    )


def simulate_symbol_b(bars: list[PriceBar], symbol: str, market: str,
                      params: PriceLevelParams, cost_model: CostModel,
                      cash_amount: float, start_date: str | None = None,
                      end_date: str | None = None, max_hold_days: int = 60) -> tuple[ExitComparison, ...]:
    """逐月建立已持有者視窗，回傳可比較視窗。"""
    return simulate_symbol_b_detailed(bars, symbol, market, params, cost_model,
                                      cash_amount, start_date, end_date,
                                      max_hold_days).comparisons


def simulate_symbol_b_detailed(bars: list[PriceBar], symbol: str, market: str,
                               params: PriceLevelParams, cost_model: CostModel,
                               cash_amount: float, start_date: str | None = None,
                               end_date: str | None = None,
                               max_hold_days: int = 60) -> ExitStudyResult:
    """逐月建立視窗，排除不足 60 根的樣本並統計各公式狀態。"""
    history = sorted(bars, key=lambda item: item.date)
    outcomes = []
    excluded_short = 0
    status_counts: dict[str, int] = {}
    for index in _period_end_indices(history, "month"):
        bar = history[index]
        if (start_date and bar.date < start_date) or (end_date and bar.date > end_date):
            continue
        setup = _setup_for_day(history, index, symbol, market, params)
        if setup.status == "insufficient":
            continue
        status_counts[setup.status] = status_counts.get(setup.status, 0) + 1
        future = [item for item in history[index + 1:]
                  if end_date is None or item.date <= end_date]
        if len(future) < max_hold_days:
            excluded_short += 1
            continue
        if setup.target1 is None:
            continue
        outcome = simulate_exit_window(symbol, market, setup.status, bar.date,
                                       bar.close, future, setup.stop_loss,
                                       setup.target1, cost_model, cash_amount, max_hold_days)
        if outcome:
            outcomes.append(outcome)
    return ExitStudyResult(tuple(outcomes), excluded_short, status_counts)


def _random_trade(symbol: str, market: str, paired: StudyTrade, signal_bar: PriceBar,
                  entry_bar: PriceBar, future: list[PriceBar], model: CostModel,
                  cash_amount: float, max_hold_days: int,
                  atr_bars: list[PriceBar] | None = None) -> StudyTrade | None:
    """以隨機訊號日以前的 ATR 及配對距離，模擬次日開盤進場。"""
    atr = calculate_atr(atr_bars or [], signal_bar.date) or 0
    if atr <= 0 or entry_bar.open <= 0:
        return None
    quantity = int(cash_amount // entry_bar.open)
    if quantity < 1:
        return None
    buy = model.fill("buy", entry_bar.open, quantity)
    stop_distance = (paired.stop_distance_atr if paired.stop_distance_atr is not None else 1.0)
    target_distance = (paired.target_distance_atr if paired.target_distance_atr is not None else 2.0)
    stop = buy.fill_price - stop_distance * atr
    target = buy.fill_price + target_distance * atr
    dummy = StudySetup(symbol, market, paired.status, signal_bar.date,
                       signal_bar.close, entry_bar.open, stop, target, atr)
    tail = [entry_bar, *future]
    exit_bar, exit_price, reason, held, closed = _exit_decision(
        entry_bar, tail[1:], stop, target, max_hold_days)
    trade = _make_trade(dummy, entry_bar, buy, exit_bar, exit_price, reason,
                        model, atr, stop, target, closed, held)
    return replace(trade, signal_date=signal_bar.date)


def random_candidate_indices(history: list[PriceBar], start_date: str,
                             end_date: str) -> list[int]:
    """回傳整段指定驗證期內、且有次日可進場的訊號索引。"""
    return [index for index, bar in enumerate(history[:-1])
            if start_date <= bar.date <= end_date]


def random_entry_control(bars_by_symbol: dict[str, list[PriceBar]],
                         paired_trades: list[StudyTrade],
                         cost_models: dict[tuple[str, str], CostModel],
                         cash_by_market: dict[str, float], repetitions: int = 200,
                         seed: int = 20261222, max_hold_days: int = 60,
                         validation_start: str | None = None,
                         validation_end: str | None = None) -> tuple[float, float, float, int]:
    """回傳納入未平倉估值的隨機對照摘要。"""
    summary = random_entry_control_detailed(
        bars_by_symbol, paired_trades, cost_models, cash_by_market, repetitions,
        seed, max_hold_days, validation_start, validation_end)["all"]
    return (summary["average_net_pnl_pct"], summary["p05_pct"],
            summary["p95_pct"], summary["minimum_trades"])


def random_entry_control_detailed(bars_by_symbol, paired_trades, cost_models,
                                  cash_by_market, repetitions=200, seed=20261222,
                                  max_hold_days=60, validation_start=None,
                                  validation_end=None):
    """同時計算含未平倉及只看已平倉的隨機對照分布。"""
    if not paired_trades:
        empty = _random_summary([], [])
        return {"all": empty, "closed_only": empty}
    rng = random.Random(seed)
    grouped: dict[tuple[str, str], list[StudyTrade]] = {}
    for trade in paired_trades:
        grouped.setdefault((trade.market, trade.symbol), []).append(trade)
    all_returns, all_counts, closed_returns, closed_counts = [], [], [], []
    for _ in range(max(1, repetitions)):
        sample, closed_sample = [], []
        for (market, symbol), trades in sorted(grouped.items()):
            history = bars_by_symbol.get((market, symbol), [])
            start = validation_start or min(trade.signal_date for trade in trades)
            end = validation_end or max(trade.exit_date for trade in trades)
            candidates = random_candidate_indices(history, start, end)
            if not candidates:
                continue
            for paired in trades:
                signal_index = rng.choice(candidates)
                entry_index = signal_index + 1
                model = cost_models[(market, symbol)]
                amount = cash_by_market[market]
                random_trade = _random_trade(symbol, market, paired, history[signal_index],
                                             history[entry_index], history[entry_index + 1:],
                                             model, amount, max_hold_days,
                                             history[:signal_index + 1])
                if random_trade:
                    sample.append(random_trade.net_pnl_pct)
                    if random_trade.closed:
                        closed_sample.append(random_trade.net_pnl_pct)
        all_returns.append(mean(sample) if sample else 0.0)
        all_counts.append(len(sample))
        if closed_sample:
            closed_returns.append(mean(closed_sample))
        closed_counts.append(len(closed_sample))
    return {"all": _random_summary(all_returns, all_counts),
            "closed_only": _random_summary(closed_returns, closed_counts)}


def _random_summary(returns, counts):
    ordered = sorted(returns)
    if not ordered:
        return {"average_net_pnl_pct": 0.0, "p05_pct": 0.0, "p95_pct": 0.0,
                "minimum_trades": min(counts, default=0)}
    low = ordered[int((len(ordered) - 1) * 0.05)]
    high = ordered[int((len(ordered) - 1) * 0.95)]
    return {"average_net_pnl_pct": round(mean(ordered), 6), "p05_pct": round(low, 6),
            "p95_pct": round(high, 6), "minimum_trades": min(counts, default=0)}


def trade_statistics(trades: list[StudyTrade] | tuple[StudyTrade, ...]) -> dict:
    """以固定名目金額的累加淨損益百分點計算回撤與出場比例。"""
    ordered = sorted(trades, key=lambda item: (item.exit_date, item.symbol, item.signal_date))
    returns = [trade.net_pnl_pct for trade in ordered]
    cumulative = peak = worst = 0.0
    for value in returns:
        cumulative += value
        peak = max(peak, cumulative)
        worst = max(worst, peak - cumulative)
    closed = [trade for trade in ordered if trade.closed]
    reason_counts = {reason: sum(item.exit_reason == reason for item in ordered)
                     for reason in ("target", "stop_loss", "expire", "open")}
    count = len(ordered)
    return {
        "trades": count,
        "closed_trades": len(closed),
        "open_trades": count - len(closed),
        "open_quantity": sum(trade.quantity for trade in ordered if not trade.closed),
        "average_net_pnl_pct": round(mean(returns), 6) if returns else 0.0,
        "win_rate_pct": round(sum(value > 0 for value in returns) / count * 100, 6) if returns else 0.0,
        "max_drawdown_pct": round(worst, 6),
        "largest_loss_pct": round(min(returns), 6) if returns else 0.0,
        "exit_reason_counts": reason_counts,
        "exit_reason_pct": {key: round(value / count * 100, 6) if count else 0.0
                            for key, value in reason_counts.items()},
    }


def grouped_statistics(items, key_fields: tuple[str, ...], value_field: str) -> dict:
    """依指定欄位組合彙整資料，不預設市場或狀態分類。"""
    groups: dict[str, list[float]] = {}
    for item in items:
        key = " / ".join(str(getattr(item, field)) for field in key_fields)
        groups.setdefault(key, []).append(float(getattr(item, value_field)))
    return {key: {"count": len(values), "mean": round(mean(values), 6)}
            for key, values in sorted(groups.items())}

