"""多市場價格跳動單位與向下取整。"""

from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR


def tick_size(market: str, symbol: str, price: float) -> float:
    """依市場、台股 ETF 類別及價格區間回傳最小跳動單位。"""
    market_code = str(market).upper()
    value = round(float(price), 6)
    if market_code not in {"TW", "TW_ETF"}:
        return 0.01
    is_etf = market_code == "TW_ETF" or str(symbol).strip().upper().startswith("00")
    if is_etf:
        return 0.01 if value < 50 else 0.05
    if value < 10:
        return 0.01
    if value < 50:
        return 0.05
    if value < 100:
        return 0.1
    if value < 500:
        return 0.5
    if value < 1000:
        return 1.0
    return 5.0


def floor_to_tick(price: float, tick: float) -> float:
    """先四捨五入至小數六位，再以十進位安全地向下取整。"""
    rounded = round(float(price), 6)
    step = Decimal(str(float(tick)))
    if step <= 0:
        raise ValueError("跳動單位必須大於零")
    units = (Decimal(str(rounded)) / step).to_integral_value(rounding=ROUND_FLOOR)
    return float(units * step)

