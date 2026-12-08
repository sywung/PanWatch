"""台灣總經資料:本機儲存、過期補抓、摘要文字與 TradingAgents 工具輸出。

來源(國發會景氣燈號／出口值、期交所台指 VIX)在 marketdata.vendors.tw_macro。
分析流程只讀本機資料,絕不等網路:資料過期時 ensure_fresh() 只在背景執行緒補抓,
這次分析先用舊資料。同一來源補抓後冷卻一段時間才再試,避免每次分析都打外部網站。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import date, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from marketdata.vendors import tw_macro as vendor
from src.platform.persistence.models import TwMacroObservation

logger = logging.getLogger(__name__)

# 國發會每月下旬公布上個月資料:最新月份的月底過了這麼多天還沒新資料,就該重抓
NDC_STALE_AFTER_DAYS = 58
# VIX 每個交易日都有;週末＋一天假日最多 4 天
VIX_STALE_AFTER_DAYS = 4
# 抓過(不論成敗)之後,同一來源至少隔這麼久才再自動補抓
RETRY_COOLDOWN_SECONDS = 6 * 3600
VIX_AVG_WINDOW = 20
# 國發會每月約 27 日公布上個月的景氣指標(出口值也在同一個檔)
NDC_RELEASE_DAY = 28

TW_MACRO_MARKETS = frozenset({"TW", "TWF"})

_ALIASES = {
    "tw_business_signal": vendor.SERIES_SIGNAL,
    "tw_signal": vendor.SERIES_SIGNAL,
    "tw_leading_index": vendor.SERIES_LEADING,
    "tw_exports": vendor.SERIES_EXPORTS,
    "tw_exports_yoy": vendor.SERIES_EXPORTS,
    "tw_vix": vendor.SERIES_VIX,
    "vixtwn": vendor.SERIES_VIX,
}
_SERIES_TITLES = {
    vendor.SERIES_SIGNAL: "Taiwan business cycle monitoring signal score (NDC; 9-16 blue, 17-22 yellow-blue, "
                          "23-31 green, 32-37 yellow-red, 38-45 red)",
    vendor.SERIES_LEADING: "Taiwan leading indicator, trend-adjusted (NDC; >100 above trend)",
    vendor.SERIES_EXPORTS: "Taiwan customs exports, nominal NT$ billion (NDC/Ministry of Finance); YoY here is "
                           "NT$-based and can differ from the official USD-based YoY by several points",
    vendor.SERIES_VIX: "TAIFEX Taiwan VIX (TXO volatility index), daily close",
}
_LIGHT_CN = {"藍": "蓝", "黃藍": "黄蓝", "綠": "绿", "黃紅": "黄红", "紅": "红"}
_LIGHT_EN = {"藍": "blue", "黃藍": "yellow-blue", "綠": "green", "黃紅": "yellow-red", "紅": "red"}

_last_attempt: dict[str, float] = {}
_attempt_lock = threading.Lock()
# 排程與背景補抓可能同時抓同一來源;每個來源一把鎖,寫入不會互撞
_source_locks = {"ndc": threading.Lock(), "vix": threading.Lock()}


def is_tw_macro_indicator(indicator) -> bool:
    return str(indicator or "").strip().lower() in _ALIASES


# ---------------------------------------------------------------- 儲存與更新

def store_observations(db: Session, observations: list) -> int:
    """寫入或更新觀測值(國發會會回溯修正歷史),回傳新增＋變動的筆數。

    萬一另一個行程同時寫入撞到唯一鍵,回滾後重讀再寫一次。
    """
    if not observations:
        return 0
    try:
        return _store_once(db, observations)
    except IntegrityError:
        db.rollback()
        return _store_once(db, observations)


def _store_once(db: Session, observations: list) -> int:
    latest = {(o.series, o.period): o for o in observations}
    series = {key[0] for key in latest}
    existing = {
        (row.series, row.period): row
        for row in db.query(TwMacroObservation).filter(TwMacroObservation.series.in_(series)).all()
    }
    changed = 0
    for key, obs in latest.items():
        row = existing.get(key)
        extra = obs.extra or None
        if row is None:
            db.add(TwMacroObservation(series=obs.series, period=obs.period, value=obs.value, extra=extra))
            changed += 1
        elif row.value != obs.value or (row.extra or None) != extra:
            row.value, row.extra = obs.value, extra
            changed += 1
    db.commit()
    return changed


def _fetch(source: str, today: date) -> list:
    if source == "ndc":
        return vendor.fetch_ndc_indicators()
    if source == "vix":
        return vendor.fetch_taifex_vix(today)
    raise ValueError(f"unknown tw macro source: {source}")


def refresh(db: Session, sources=("ndc", "vix"), *, today: date | None = None) -> dict[str, int | None]:
    """抓取並保存;單一來源失敗只記警告,結果為 None。"""
    today = today or date.today()
    result: dict[str, int | None] = {}
    for source in sources:
        with _source_locks[source]:
            with _attempt_lock:
                _last_attempt[source] = time.monotonic()
            try:
                result[source] = store_observations(db, _fetch(source, today))
            except Exception as exc:
                db.rollback()
                logger.warning("台灣總經資料抓取失敗 (%s): %s", source, exc)
                result[source] = None
    return result


def _latest_period(db: Session, series: str) -> str | None:
    row = (db.query(TwMacroObservation.period).filter_by(series=series)
           .order_by(TwMacroObservation.period.desc()).first())
    return row[0] if row else None


def _month_end(period: str) -> date:
    year, month = int(period[:4]), int(period[5:7])
    first_next = date(year + (month == 12), month % 12 + 1, 1)
    return first_next - timedelta(days=1)


def stale_sources(db: Session, *, today: date | None = None) -> list[str]:
    today = today or date.today()
    stale = []
    ndc = _latest_period(db, vendor.SERIES_SIGNAL)
    if ndc is None or (today - _month_end(ndc)).days > NDC_STALE_AFTER_DAYS:
        stale.append("ndc")
    vix = _latest_period(db, vendor.SERIES_VIX)
    if vix is None or (today - date.fromisoformat(vix)).days > VIX_STALE_AFTER_DAYS:
        stale.append("vix")
    return stale


def ensure_fresh(db: Session, *, today: date | None = None) -> list[str]:
    """過期就在背景補抓並立即返回(不等網路);冷卻期內不重試。回傳這次排入補抓的來源。"""
    now = time.monotonic()
    due = []
    for source in stale_sources(db, today=today):
        # 檢查與登記放在同一把鎖內,並行的多檔分析只會有一個去抓
        with _attempt_lock:
            last = _last_attempt.get(source)
            if last is not None and now - last < RETRY_COOLDOWN_SECONDS:
                continue
            _last_attempt[source] = now
        due.append(source)
    if due:
        _spawn_refresh(due, today)
    return due


def _spawn_refresh(sources: list[str], today: date | None) -> None:
    threading.Thread(target=_refresh_in_new_session, args=(sources, today),
                     name="tw-macro-refresh", daemon=True).start()


def _refresh_in_new_session(sources: list[str], today: date | None) -> None:
    from src.platform.persistence.database import SessionLocal

    try:
        with SessionLocal() as db:
            result = refresh(db, sources, today=today)
        logger.info("[台灣總經] 背景補抓完成: %s", result)
    except Exception as exc:
        logger.warning("[台灣總經] 背景補抓失敗: %s", exc)


# ---------------------------------------------------------------- 讀取與摘要

def _rows(db: Session, series: str, limit: int, until: str | None = None) -> list[TwMacroObservation]:
    query = db.query(TwMacroObservation).filter_by(series=series)
    if until:
        query = query.filter(TwMacroObservation.period <= until)
    rows = query.order_by(TwMacroObservation.period.desc()).limit(limit).all()
    return list(reversed(rows))


def _year_ago(period: str) -> str:
    return f"{int(period[:4]) - 1:04d}{period[4:]}"


def build_summary(db: Session) -> dict:
    """最新景氣燈號、領先指標、出口年增率與 VIX(含 20 日均)。"""
    summary: dict = {}
    signal = _rows(db, vendor.SERIES_SIGNAL, 2)
    if signal:
        latest = signal[-1]
        summary["signal"] = {
            "period": latest.period, "score": latest.value,
            "light": (latest.extra or {}).get("light", ""),
            "prev_score": signal[-2].value if len(signal) > 1 else None,
        }
    leading = _rows(db, vendor.SERIES_LEADING, 2)
    if leading:
        summary["leading"] = {
            "period": leading[-1].period, "value": leading[-1].value,
            "change": leading[-1].value - leading[-2].value if len(leading) > 1 else None,
        }
    exports = _rows(db, vendor.SERIES_EXPORTS, 1)
    if exports:
        latest = exports[-1]
        base = db.query(TwMacroObservation).filter_by(
            series=vendor.SERIES_EXPORTS, period=_year_ago(latest.period)).first()
        summary["exports"] = {
            "period": latest.period, "value": latest.value,
            "yoy_pct": (latest.value / base.value - 1) * 100 if base and base.value else None,
        }
    vix = _rows(db, vendor.SERIES_VIX, VIX_AVG_WINDOW)
    if vix:
        values = [row.value for row in vix]
        summary["vix"] = {
            "date": vix[-1].period, "value": values[-1],
            "avg20": sum(values) / len(values) if len(values) >= 5 else None,
            "days": len(values),
        }
    return summary


def format_macro_line(summary: dict, language: str) -> str:
    if not summary:
        return ""
    if language == "en-US":
        return _english_line(summary)
    text = _chinese_line(summary)
    from src.platform.language import localize_text

    localized = localize_text(text, language) or text
    # OpenCC 會把「信號」轉成「訊號」;國發會正式名稱是「景氣對策信號」
    return localized.replace("景氣對策訊號", "景氣對策信號")


def _english_line(summary: dict) -> str:
    parts = []
    if s := summary.get("signal"):
        prev = f", prev {s['prev_score']:.0f}" if s["prev_score"] is not None else ""
        parts.append(f"business cycle signal {s['period']}: {_LIGHT_EN.get(s['light'], s['light'])} "
                     f"{s['score']:.0f}{prev}")
    if s := summary.get("leading"):
        change = f" ({s['change']:+.2f} MoM)" if s["change"] is not None else ""
        parts.append(f"leading index (trend-adj) {s['value']:.2f}{change}")
    if s := summary.get("exports"):
        yoy = f"{s['yoy_pct']:+.1f}% YoY" if s["yoy_pct"] is not None else "YoY n/a"
        parts.append(f"exports {s['period']} NT${s['value']:,.0f}bn ({yoy}, NT$-based; official MOF YoY is USD-based)")
    if s := summary.get("vix"):
        avg = f", {VIX_AVG_WINDOW}d avg {s['avg20']:.1f}" if s["avg20"] is not None else ""
        parts.append(f"Taiwan VIX {s['date']}: {s['value']:.2f}{avg}")
    return "Taiwan macro — " + "; ".join(parts)


def _chinese_line(summary: dict) -> str:
    parts = []
    if s := summary.get("signal"):
        prev = f"(前月 {s['prev_score']:.0f})" if s["prev_score"] is not None else ""
        parts.append(f"景气对策信号 {s['period']} {_LIGHT_CN.get(s['light'], s['light'])}灯 {s['score']:.0f} 分{prev}")
    if s := summary.get("leading"):
        change = f"(月变动 {s['change']:+.2f})" if s["change"] is not None else ""
        parts.append(f"领先指标不含趋势 {s['value']:.2f}{change}")
    if s := summary.get("exports"):
        yoy = f"年增 {s['yoy_pct']:+.1f}%" if s["yoy_pct"] is not None else "年增 —"
        # 國發會單位是十億元;換成台灣新聞常用的「億元」
        parts.append(f"{s['period']} 出口(新台币计) {s['value'] * 10:,.0f} 亿元({yoy})")
    if s := summary.get("vix"):
        avg = f"({VIX_AVG_WINDOW} 日均 {s['avg20']:.1f})" if s["avg20"] is not None else ""
        parts.append(f"台指 VIX {s['date']} {s['value']:.2f}{avg}")
    return "台湾总经:" + ";".join(parts)


def macro_line_for(db: Session, market: str, language: str, *, refresh_if_stale: bool = True) -> str:
    """台股／台指期用的一行總經摘要;其他市場回空字串。"""
    if market not in TW_MACRO_MARKETS:
        return ""
    if refresh_if_stale:
        ensure_fresh(db)
    return format_macro_line(build_summary(db), language)


# ---------------------------------------------------------------- TradingAgents 工具

TA_TOOL_HINT = ("For Taiwan macro history call get_macro_indicators with 'tw_business_signal' "
                "(NDC monitoring indicator score and light), 'tw_leading_index', 'tw_exports' "
                "(with YoY %) or 'tw_vix' (TAIFEX VIX). FRED aliases still cover US/global data.")


def ta_context_for(db: Session, market: str) -> str:
    """TradingAgents instrument_context 用的台灣總經段落(英文,模型內部用)。"""
    if market not in TW_MACRO_MARKETS:
        return ""
    ensure_fresh(db)
    line = format_macro_line(build_summary(db), "en-US")
    lines = ["[Taiwan Macro]"]
    if line:
        lines.append(f"- {line}")
    lines.append(f"- {TA_TOOL_HINT}")
    return "\n".join(lines)


def latest_published_month(as_of: date) -> str:
    """國發會約每月 27 日公布上個月;as_of 當天理論上已公布的最新月份(YYYY-MM)。"""
    lag = 1 if as_of.day >= NDC_RELEASE_DAY else 2
    year, month = as_of.year, as_of.month - lag
    while month <= 0:
        year, month = year - 1, month + 12
    return f"{year:04d}-{month:02d}"


def indicator_report(db: Session, indicator: str, as_of: str, look_back_days: int | None = None) -> str:
    """get_macro_indicators 的台灣版:輸出跟上游 FRED 工具類似的 markdown。"""
    alias = str(indicator or "").strip().lower()
    series = _ALIASES.get(alias)
    if series is None:
        raise ValueError(f"unknown Taiwan macro indicator: {indicator}")
    ensure_fresh(db)
    end = date.fromisoformat(as_of[:10])
    try:
        days = int(look_back_days) if look_back_days else 365
    except (TypeError, ValueError):
        days = 365
    start = end - timedelta(days=max(days, 1))
    is_daily = series == vendor.SERIES_VIX
    lower = start.isoformat() if is_daily else start.isoformat()[:7]
    upper = end.isoformat() if is_daily else latest_published_month(end)
    rows = (db.query(TwMacroObservation).filter_by(series=series)
            .filter(TwMacroObservation.period >= lower, TwMacroObservation.period <= upper)
            .order_by(TwMacroObservation.period).all())
    lines = [f"## {_SERIES_TITLES[series]}", f"Window: {lower} to {upper} (as of {as_of[:10]})"]
    if not is_daily:
        lines.append("Note: monthly values are the latest NDC revisions, not point-in-time vintages; "
                     "the window ends at the last month NDC would have published by the as-of date.")
    if not rows:
        lines.append("No observations available in this window.")
        return "\n".join(lines)
    first, last = rows[0], rows[-1]
    lines.append(f"Latest: {last.period} = {last.value:g}; change over window: {last.value - first.value:+.2f}")
    if series == vendor.SERIES_EXPORTS:
        values = {row.period: row.value for row in db.query(TwMacroObservation).filter_by(series=series).all()}
        header = "| Period | NT$ bn | YoY % |\n|---|---|---|"
        table = []
        for row in rows[-24:]:
            base = values.get(_year_ago(row.period))
            yoy = f"{(row.value / base - 1) * 100:+.1f}" if base else "n/a"
            table.append(f"| {row.period} | {row.value:,.1f} | {yoy} |")
        lines += [header, *table]
    else:
        lines.append("| Period | Value |" + (" Light |" if series == vendor.SERIES_SIGNAL else ""))
        lines.append("|---|---|" + ("---|" if series == vendor.SERIES_SIGNAL else ""))
        for row in rows[-40:]:
            light = f" {_LIGHT_EN.get((row.extra or {}).get('light', ''), '')} |" if series == vendor.SERIES_SIGNAL else ""
            lines.append(f"| {row.period} | {row.value:g} |{light}")
    return "\n".join(lines)


def collect(db: Session) -> dict[str, int | None]:
    """排程用:兩個來源都抓一次。"""
    return refresh(db)
