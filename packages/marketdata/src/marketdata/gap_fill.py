"""補上日 K 中間或尾端缺少的交易日。

Yahoo 偶爾會漏掉個別股票的某幾天（2026-12-21、22 多檔台股 ETF），不報錯也不留空值，
均線與 MACD 會因此算錯。這裡用交易日曆找出缺日，再從另一個來源取那幾天。

兩個來源的還原權息方式可能不同，所以用缺口兩側同一天的收盤價比值換算後才補；
兩側比值不一致代表缺口內可能有除權息，寧可不補。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import date, timedelta

from marketdata.types import Bar

# 兩側比值容許的相對誤差；台股 ETF 單次配息通常在 0.5% 以上
FACTOR_TOLERANCE = 0.002


def missing_days(bars: list[Bar], is_open: Callable[[date], bool], today: date) -> list[str]:
    """第一根之後、今天之前，應該開市卻沒有 K 棒的日期。"""
    if not bars:
        return []
    have = {bar.date for bar in bars}
    day = date.fromisoformat(min(have)) + timedelta(days=1)
    out = []
    while day < today:
        if day.isoformat() not in have and is_open(day):
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def _factor(day: str, own: dict[str, Bar], reference: dict[str, Bar]) -> float | None:
    mine, other = own.get(day), reference.get(day)
    if mine is None or other is None or mine.close <= 0 or other.close <= 0:
        return None
    return mine.close / other.close


def _gap_factor(day: str, own: dict[str, Bar], reference: dict[str, Bar], today: str) -> float | None:
    before = max((d for d in own if d < day), default=None)
    # 今天的 K 棒還在變動，兩個來源的時間點不同，不能拿來比
    after = min((d for d in own if day < d < today), default=None)
    left = _factor(before, own, reference) if before else None
    if left is None:
        return None
    if after is None:
        # 缺口在尾端：最近的還原價應等於原始價，否則無法確認比例
        return 1.0 if abs(left - 1) <= FACTOR_TOLERANCE else None
    right = _factor(after, own, reference)
    if right is None or abs(left / right - 1) > FACTOR_TOLERANCE:
        return None
    return right


def fill_missing_days(
    bars: list[Bar], reference: Iterable[Bar], days: Iterable[str], today: date,
) -> tuple[list[Bar], list[str]]:
    """回傳（補好的 K 棒, 實際補上的日期）；不修改傳入的資料。"""
    own = {bar.date: bar for bar in bars}
    other = {bar.date: bar for bar in reference}
    added = []
    for day in days:
        source = other.get(day)
        factor = _gap_factor(day, own, other, today.isoformat()) if source and day not in own else None
        if factor is None:
            continue
        added.append(replace(
            source, open=source.open * factor, close=source.close * factor,
            high=source.high * factor, low=source.low * factor,
        ))
    if not added:
        return list(bars), []
    return sorted([*bars, *added], key=lambda bar: bar.date), [bar.date for bar in added]
