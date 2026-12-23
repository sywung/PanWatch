"""持股價位參考服務：完成 K 線篩選、固定公式與持倉資料組合。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from datetime import date, datetime, timedelta, timezone
from threading import RLock

from src.modules.portfolio.price_levels import (
    PriceLevelParams,
    PriceLevels,
    compute_price_levels,
)
from src.platform.marketdata.models import MARKETS, MarketCode
from src.platform.scheduling.trading_calendar import (
    calendar_known,
    is_trading_day,
    market_status,
    trading_sessions,
)

FIXED_PRICE_LEVEL_PARAMS = PriceLevelParams(
    entry_buffer_atr=1.0,
    stop_atr=2.0,
    max_stop_atr=3.0,
    support_mode="low20",
)
FORMULA_VERSION = "price-levels-v1-entry1-stop2-cap3-low20"
PRICE_LEVEL_CACHE_TTL_SECONDS = 900
_CACHE: dict[tuple[str, str, str, str], tuple[datetime, PriceLevels]] = {}
_CACHE_LOCK = RLock()


def clear_price_level_cache() -> None:
    """清空價位快取，供測試隔離使用。"""
    with _CACHE_LOCK:
        _CACHE.clear()


FORMULA_BARS = 60  # 公式最多看最近 60 根
MAX_SHOWN_DAYS = 3


def completed_daily_bars(bars, market: str, now: datetime | None = None) -> list:
    """依市場時區排除今天尚未完成的日 K，並保留原始來源序列。"""
    code = MarketCode(str(market).upper())
    definition = MARKETS[code]
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    local_now = current.astimezone(definition.get_tz())
    local_today = local_now.date()
    sessions = [session for session in trading_sessions(code, local_today) if not session.crosses_midnight]
    if not sessions and not calendar_known(code, local_today) and local_today.weekday() < 5:
        sessions = [session for session in definition.sessions if not session.crosses_midnight]
    today_is_complete = False
    if sessions:
        close_boundary = datetime.combine(local_today, sessions[-1].end, definition.get_tz())
        today_is_complete = local_now >= close_boundary + timedelta(minutes=15)
    selected = []
    for bar in bars or ():
        raw_date = bar.get("date") if isinstance(bar, dict) else getattr(bar, "date", None)
        try:
            bar_date = date.fromisoformat(str(raw_date)[:10])
        except (TypeError, ValueError):
            continue
        if bar_date < local_today or (bar_date == local_today and today_is_complete):
            selected.append(bar)
    return sorted(selected, key=lambda item: _bar_date(item))


def _bar_date(bar) -> str:
    raw = bar.get("date") if isinstance(bar, dict) else getattr(bar, "date")
    return str(raw)[:10]


def stop_state(current_price: float | None, stop: float | None) -> str:
    """依即時現價回傳停損距離狀態；沒有可比較價格時回傳 unknown。"""
    if current_price is None or stop is None or current_price <= 0:
        return "unknown"
    if current_price < stop:
        return "below_stop"
    if current_price <= stop * 1.03:
        return "near_stop"
    return "above_stop"


def _cached_levels(market: str, symbol: str, as_of: str, bars, close: float) -> PriceLevels:
    key = (market, symbol, as_of, FORMULA_VERSION)
    now = datetime.now(timezone.utc)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and cached[0] > now:
            return cached[1]
    levels = compute_price_levels(
        bars,
        close,
        market,
        symbol,
        PriceLevelParams(
            **{
                **FIXED_PRICE_LEVEL_PARAMS.__dict__,
                "as_of_date": as_of,
            }
        ),
    )
    if levels.status not in {"insufficient", "invalid_levels"} or _stop_above_support(levels):
        with _CACHE_LOCK:
            _CACHE[key] = (now + timedelta(seconds=PRICE_LEVEL_CACHE_TTL_SECONDS), levels)
    return levels


def _level(value: float | None, basis: str | None) -> dict:
    return {"value": value, "basis": basis}


def _stop_above_support(levels: PriceLevels) -> bool:
    """股價離 20 日低點很遠時，停損上限會高過支撐；停損與壓力仍然有效。"""
    values = [levels.support.value, levels.stop_loss.value, levels.target1.value, levels.target2.value]
    if levels.status != "invalid_levels" or any(value is None for value in values):
        return False
    support, stop, pressure1, pressure2 = values
    return support <= stop < levels.current_price < pressure1 < pressure2


def _is_downtrend(levels: PriceLevels) -> bool:
    if levels.ma20 is None or levels.ma60 is None:
        return False
    return levels.current_price < levels.ma60 and levels.ma20 < levels.ma60


def _external_status(levels: PriceLevels) -> tuple[str, str | None]:
    if levels.status == "no_support":
        return "no_support", levels.reason
    if _stop_above_support(levels):
        return ("downtrend" if _is_downtrend(levels) else "ok"), "股價離 20 日低點較遠，停損參考高於支撐"
    if levels.status == "invalid_levels":
        return "unavailable", "價位取整後順序不符，無法計算"
    if levels.status == "insufficient":
        return "unavailable", levels.reason
    if levels.status == "no_add":
        return "downtrend", None
    return "ok", None


def _unavailable_row(stock: dict, positions: list[dict], quote: dict | None,
                     reason: str, source: str | None = None,
                     as_of_date: str | None = None) -> dict:
    current = _float_or_none((quote or {}).get("current_price"))
    return {
        "stock_id": stock.get("stock_id"),
        "symbol": stock["symbol"], "market": stock["market"], "name": stock["name"],
        "current_price": current,
        "quote_time": (quote or {}).get("source_timestamp") or (quote or {}).get("timestamp") or (quote or {}).get("quote_date"),
        "as_of_date": as_of_date, "kline_source": source, "formula_version": FORMULA_VERSION,
        "support": _level(None, None),
        "stop": _level(None, None), "pressure1": _level(None, None),
        "pressure2": _level(None, None), "distance_to_stop_pct": None,
        "status": "unavailable", "reason": reason, "stop_state": "unknown",
        "stop_message": None, "accounts": _account_rows(positions, current),
    }


def _float_or_none(value) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result > 0 else None


def _account_rows(positions: list[dict], current: float | None) -> list[dict]:
    result = []
    for item in positions:
        cost = _float_or_none(item.get("cost_price"))
        pnl_pct = ((current - cost) / cost * 100) if current and cost else None
        result.append({
            "account_id": item["account_id"],
            "account_name": item["account_name"],
            "quantity": float(item["quantity"]),
            "cost_price": float(item["cost_price"]),
            "pnl_pct": pnl_pct,
        })
    return result


def filled_days(bars, source: str | None) -> list[dict]:
    """主要來源缺漏、改由其他來源補上的天數。"""
    counts = Counter(name for bar in bars if (name := getattr(bar, "source", "")) and name != source)
    return [{"source": name, "days": days} for name, days in counts.most_common()]


def _missing_trading_days(start: str, end: date, code: MarketCode, have: set[str], absent: Collection[str]) -> list[str]:
    """start 之後、end 之前應該開市卻沒有 K 棒的日期；absent 是已確認停牌或休市的日子。"""
    day, missing = date.fromisoformat(start) + timedelta(days=1), []
    while day < end:
        text = day.isoformat()
        if text not in have and text not in absent and is_trading_day(code, day):
            missing.append(text)
        day += timedelta(days=1)
    return missing


def _data_gap_reason(completed: list, market: str, now: datetime | None, absent: Collection[str]) -> str | None:
    """公式用到的日 K 中間缺日，或基準日之後還有交易日，都要提醒。"""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    code = MarketCode(market)
    today = current.astimezone(MARKETS[code].get_tz()).date()
    dates = [_bar_date(bar) for bar in completed[-FORMULA_BARS:]]
    as_of, reasons = dates[-1], []
    inner = _missing_trading_days(dates[0], date.fromisoformat(as_of), code, set(dates), absent)
    if inner:
        shown = "、".join(day[5:] for day in inner[:MAX_SHOWN_DAYS])
        more = f" 等 {len(inner)} 天" if len(inner) > MAX_SHOWN_DAYS else ""
        reasons.append(f"日 K 中間缺 {shown}{more}，價位可能不準")
    if _missing_trading_days(as_of, today, code, set(), absent):
        reasons.append(f"日 K 只到 {as_of}，缺較新的交易日，價位可能過時")
    return "；".join(reasons) or None


def build_price_level_row(stock: dict, positions: list[dict], quote: dict | None,
                          bars, source: str | None, now: datetime | None = None,
                          absent: Collection[str] = ()) -> dict:
    """計算單一股票的價位參考並附上各帳戶成本損益。"""
    current_price = _float_or_none((quote or {}).get("current_price"))
    completed = completed_daily_bars(bars, stock["market"], now)
    if not completed:
        return _unavailable_row(stock, positions, quote, "沒有已完成日 K", source)
    as_of = _bar_date(completed[-1])
    close = _float_or_none(completed[-1].get("close") if isinstance(completed[-1], dict)
                           else getattr(completed[-1], "close", None))
    if close is None:
        return _unavailable_row(stock, positions, quote, "基準日收盤價無效", source)
    levels = _cached_levels(stock["market"], stock["symbol"], as_of, completed, close)
    status, reason = _external_status(levels)
    if status == "unavailable":
        return _unavailable_row(stock, positions, quote, reason or "價位資料不足", source, as_of)
    reason = "；".join(filter(None, [reason, _data_gap_reason(completed, stock["market"], now, absent)])) or None
    capped = _stop_above_support(levels)
    stop = levels.stop_loss.value
    state = stop_state(current_price, stop)
    distance = ((current_price - stop) / current_price * 100
                if current_price and stop is not None else None)
    try:
        intraday = market_status(MarketCode(stock["market"]), now) == "trading"
    except Exception:
        intraday = False
    stop_message = None
    if state == "below_stop":
        stop_message = "盤中低於停損參考，以收盤為準" if intraday else "現價低於停損參考"
    elif state == "near_stop":
        stop_message = "現價接近停損參考"
    return {
        "stock_id": stock.get("stock_id"),
        "symbol": stock["symbol"], "market": stock["market"], "name": stock["name"],
        "current_price": current_price,
        "quote_time": (quote or {}).get("source_timestamp") or (quote or {}).get("timestamp") or (quote or {}).get("quote_date"),
        "as_of_date": as_of, "kline_source": source, "formula_version": FORMULA_VERSION,
        "support": {
            "lower": levels.support.value if capped else levels.buy_lower.value, "upper": levels.buy_upper.value,
            "lower_basis": levels.support.basis if capped else levels.buy_lower.basis, "upper_basis": levels.buy_upper.basis,
        },
        "stop": _level(stop, levels.stop_loss.basis),
        "pressure1": _level(levels.target1.value, levels.target1.basis),
        "pressure2": _level(levels.target2.value, levels.target2.basis),
        "distance_to_stop_pct": distance, "status": status, "reason": reason,
        "stop_state": state, "stop_message": stop_message,
        "accounts": _account_rows(positions, current_price),
    }
