"""持股價位公式：只讀輸入日 K，輸出可稽核價位與依據。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from src.modules.portfolio.tick_size import floor_to_tick, tick_size

SUPPORT_MIN_DISTANCE_ATR = 0.5


@dataclass(frozen=True)
class PriceLevelParams:
    """價位公式參數；日期欄位讓資料新鮮度判斷保持可重現。"""

    entry_buffer_atr: float = 0.5
    stop_atr: float = 1.0
    max_stop_atr: float | None = None
    support_mode: str = "nearest"
    as_of_date: str | None = None
    max_data_age_days: int = 14

    def __post_init__(self) -> None:
        if self.entry_buffer_atr < 0 or self.stop_atr <= 0:
            raise ValueError("ATR 倍數必須為非負值，停損倍數必須大於零")
        if self.max_stop_atr is not None and self.max_stop_atr <= 0:
            raise ValueError("停損上限倍數必須大於零")
        if self.support_mode not in {"nearest", "low20"}:
            raise ValueError("support_mode 必須是 nearest 或 low20")


@dataclass(frozen=True)
class PriceLevel:
    """單一價格與公式依據。"""

    value: float | None
    basis: str | None


@dataclass(frozen=True)
class PriceLevels:
    """公式輸出；每個價格均保留來源依據。"""

    symbol: str
    market: str
    current_price: float
    buy_lower: PriceLevel
    buy_upper: PriceLevel
    stop_loss: PriceLevel
    target1: PriceLevel
    target2: PriceLevel
    support: PriceLevel
    atr: float | None
    ma20: float | None
    ma60: float | None
    risk_reward: float | None
    status: str
    reason: str
    stop_too_far: bool


def _bar_value(bar, field: str) -> float:
    if isinstance(bar, dict):
        return float(bar[field])
    return float(getattr(bar, field))


def _bar_date(bar) -> str:
    value = bar.get("date") if isinstance(bar, dict) else getattr(bar, "date")
    return str(value)[:10]


def _normalise_bars(bars, as_of_date: str | None) -> list[tuple[str, float, float, float, float]]:
    out = []
    for bar in bars or ():
        try:
            day = _bar_date(bar)
            if as_of_date and day >= as_of_date:
                continue
            item = (day, _bar_value(bar, "open"), _bar_value(bar, "high"),
                    _bar_value(bar, "low"), _bar_value(bar, "close"))
            if min(item[1:]) > 0 and item[2] >= item[3]:
                out.append(item)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda item: item[0])


def _atr(bars: list[tuple[str, float, float, float, float]], period: int = 14) -> float | None:
    if len(bars) < period + 1:
        return None
    true_ranges = []
    for index in range(1, len(bars)):
        _, _, high, low, _ = bars[index]
        previous_close = bars[index - 1][4]
        true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    return sum(true_ranges[-period:]) / period


def calculate_atr(bars, as_of_date: str | None = None, period: int = 14) -> float | None:
    """以同一個 14 日真實波幅算法計算指定日期以前的 ATR。"""
    return _atr(_normalise_bars(bars, as_of_date), period)


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _price(value: float | None, basis: str | None, market: str, symbol: str) -> PriceLevel:
    if value is None:
        return PriceLevel(None, None)
    return PriceLevel(floor_to_tick(value, tick_size(market, symbol, value)), basis)


def _empty_result(symbol, market, price, reason: str, atr=None, ma20=None, ma60=None) -> PriceLevels:
    empty = PriceLevel(None, None)
    return PriceLevels(symbol, market, float(price), empty, empty, empty, empty, empty,
                       empty, atr, ma20, ma60, None, "insufficient", reason, False)


def _candidate_levels(bars, ma20, ma60):
    lows, highs = [], []
    for period in (5, 20, 60):
        if len(bars) >= period:
            window = bars[-period:]
            lows.append((min(item[3] for item in window), f"{period} 日低點"))
            highs.append((max(item[2] for item in window), f"{period} 日高點"))
    if ma20 is not None:
        lows.append((ma20, "MA20"))
        highs.append((ma20, "MA20"))
    if ma60 is not None:
        lows.append((ma60, "MA60"))
        highs.append((ma60, "MA60"))
    return lows, highs


def _history_context(bars, current, market, symbol, params):
    history = _normalise_bars(bars, params.as_of_date)
    if len(history) < 21:
        return _empty_result(symbol, market, current, "已完成日 K 不足 21 根")
    ma20 = _mean([item[4] for item in history[-20:]])
    ma60 = _mean([item[4] for item in history[-60:]]) if len(history) >= 60 else None
    atr = _atr(history)
    if params.as_of_date:
        try:
            age = (date.fromisoformat(params.as_of_date) - date.fromisoformat(history[-1][0])).days
        except ValueError:
            return _empty_result(symbol, market, current, "計算日期格式錯誤", atr, ma20, ma60)
        if age > params.max_data_age_days:
            return _empty_result(symbol, market, current, "日 K 資料過期", atr, ma20, ma60)
    if atr is None or atr <= 0:
        return _empty_result(symbol, market, current, "ATR 資料不足或無效", atr, ma20, ma60)
    return history, ma20, ma60, atr


def _select_support(lows, history, current, distance, mode):
    supports = [(value, basis) for value, basis in lows if value <= current - distance]
    if mode == "low20":
        supports = [(min(item[3] for item in history[-20:]), "20 日低點")]
        supports = [(value, basis) for value, basis in supports if value <= current - distance]
    return max(supports, key=lambda item: item[0]) if supports else None


def _target_levels(highs, current, atr, distance, market, symbol):
    pressures = [(value, basis) for value, basis in highs if value >= current + distance]
    first = min(pressures, key=lambda item: item[0]) if pressures else (current + 2 * atr, "基準日收盤價 + 2×ATR")
    second_options = [(value, basis) for value, basis in pressures if value >= first[0] + atr]
    second = min(second_options, key=lambda item: item[0]) if second_options else (first[0] + 2 * atr, "壓力一 + 2×ATR")
    return (_price(first[0], first[1], market, symbol),
            _price(second[0], second[1], market, symbol))


def _no_support_result(symbol, market, current, target1, target2, atr, ma20, ma60):
    empty = PriceLevel(None, None)
    return PriceLevels(symbol, market, current, empty, empty, empty, target1, target2,
                       empty, atr, ma20, ma60, None, "no_support",
                       "找不到低於現價的有效支撐，請人工檢視", False)


def _supported_result(symbol, market, current, price, support, target1, target2,
                      atr, ma20, ma60, params):
    distance = params.entry_buffer_atr * atr
    support_level = _price(support[0], support[1], market, symbol)
    lower = _price(support[0], support[1], market, symbol)
    upper = _price(min(support[0] + distance, price),
                   f"{support[1]} + {params.entry_buffer_atr:g}×ATR", market, symbol)
    raw_stop = support[0] - params.stop_atr * atr
    stop_basis = f"{support[1]} − {params.stop_atr:g}×ATR"
    if params.max_stop_atr is not None:
        capped_stop = price - params.max_stop_atr * atr
        if capped_stop > raw_stop:
            raw_stop = capped_stop
            stop_basis = f"基準日收盤價 − {params.max_stop_atr:g}×ATR（停損上限）"
    stop = _price(raw_stop, stop_basis, market, symbol)
    risk = upper.value - stop.value if upper.value is not None and stop.value is not None else 0
    reward = target1.value - upper.value if target1.value is not None and upper.value is not None else 0
    rr = reward / risk if risk > 0 else None
    valid = _levels_valid(stop, lower, upper, current, target1, target2)
    if not valid:
        empty = PriceLevel(None, None)
        return PriceLevels(symbol, market, current, empty, empty, stop, target1, target2,
                           support_level, atr, ma20, ma60, rr, "invalid_levels",
                           "向下取整後無法滿足價位順序", False)
    return _valid_result(symbol, market, current, lower, upper, stop, target1,
                         target2, support_level, atr, ma20, ma60, rr)


def _levels_valid(stop, lower, upper, current, target1, target2):
    values = [stop.value, lower.value, upper.value, target1.value, target2.value]
    return (all(value is not None for value in values)
            and stop.value < lower.value <= upper.value <= current
            and current < target1.value < target2.value)


def _valid_result(symbol, market, current, lower, upper, stop, target1,
                  target2, support, atr, ma20, ma60, rr):
    too_far = (current - stop.value) / current > 0.15 if current else False
    bearish = ma20 is not None and ma60 is not None and current < ma60 and ma20 < ma60
    status = "no_add" if bearish else "poor_rr" if rr is not None and rr < 1.5 else "ok"
    reason = {"no_add": "空頭排列，不建議加碼", "poor_rr": "風險報酬比低於 1.5", "ok": "符合公式條件"}[status]
    if too_far:
        reason += "；停損距現價超過 15%"
    return PriceLevels(symbol, market, current, lower, upper, stop, target1, target2,
                       support, atr, ma20, ma60, rr, status, reason, too_far)


def compute_price_levels(bars, price: float, market: str, symbol: str,
                         params: PriceLevelParams) -> PriceLevels:
    """計算支撐、壓力與停損參考；不存取資料庫或網路。"""
    market_code = str(market).upper()
    current = floor_to_tick(float(price), tick_size(market_code, symbol, price))
    context = _history_context(bars, current, market_code, symbol, params)
    if isinstance(context, PriceLevels):
        return context
    history, ma20, ma60, atr = context
    lows, highs = _candidate_levels(history, ma20, ma60)
    distance = SUPPORT_MIN_DISTANCE_ATR * atr
    support = _select_support(lows, history, current, distance, params.support_mode)
    target1, target2 = _target_levels(highs, current, atr, distance, market_code, symbol)
    if support is None:
        return _no_support_result(symbol, market_code, current, target1, target2,
                                  atr, ma20, ma60)
    return _supported_result(symbol, market_code, current, price, support, target1,
                              target2, atr, ma20, ma60, params)

