"""台灣總經資料:國發會景氣指標(含海關出口值)與期交所台指 VIX。

- 國發會「景氣指標及燈號」(data.gov.tw 資料集 6099)是一個 ZIP,內含多個 CSV。
  下載網址每次上傳都會換,所以先查 data.gov.tw 的資料集 API 取得當前網址。
- 期交所只公開「前 3 個月每日收盤」的 VIX 文字檔(Big5、Tab 分隔),每月一個檔。

本模組只負責抓取與解析,回傳純資料;儲存與格式化在 PanWatch 主程式。
"""

from __future__ import annotations

import csv
import io
import logging
import math
import zipfile
from dataclasses import dataclass, field
from datetime import date

from marketdata.http import market_get

logger = logging.getLogger(__name__)

NDC_DATASET_API = "https://data.gov.tw/api/v2/rest/dataset/6099"
VIX_URL = "https://www.taifex.com.tw/file/taifex/Dailydownload/vix/log2data/{ym}new.txt"

SERIES_SIGNAL = "tw_business_signal"      # 景氣對策信號綜合分數(extra.light = 燈號)
SERIES_LEADING = "tw_leading_index"       # 領先指標不含趨勢指數
SERIES_EXPORTS = "tw_exports"             # 海關出口值(新臺幣十億元)
SERIES_VIX = "tw_vix"                     # 臺指選擇權波動率指數(日收盤)

_SIGNAL_FILE = "景氣指標與燈號.csv"
_COINCIDENT_FILE = "同時指標構成項目.csv"


@dataclass(frozen=True)
class MacroObservation:
    series: str
    period: str          # 月資料 YYYY-MM,日資料 YYYY-MM-DD
    value: float
    extra: dict = field(default_factory=dict)


def _number(text) -> float | None:
    try:
        value = float(str(text).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _month(text: str) -> str | None:
    raw = str(text).strip()
    if len(raw) == 6 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:]}"
    return None


def _zip_member_name(info: zipfile.ZipInfo) -> str:
    # 國發會的 ZIP 沒設 UTF-8 旗標,檔名被當成 cp437 解碼
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return info.filename


def _read_zip_csvs(content: bytes) -> dict[str, list[dict]]:
    tables: dict[str, list[dict]] = {}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for info in archive.infolist():
            name = _zip_member_name(info)
            if not name.endswith(".csv") or name.startswith("schema") or name == "manifest.csv":
                continue
            text = archive.read(info).decode("utf-8-sig", errors="replace")
            tables[name] = list(csv.DictReader(io.StringIO(text)))
    return tables


def parse_ndc_zip(content: bytes) -> list[MacroObservation]:
    """解析國發會 ZIP:燈號分數、領先指標(不含趨勢)、海關出口值。"""
    tables = _read_zip_csvs(content)
    observations: list[MacroObservation] = []
    for row in tables.get(_SIGNAL_FILE, []):
        period = _month(row.get("Date", ""))
        if not period:
            continue
        score = _number(row.get("景氣對策信號綜合分數"))
        light = str(row.get("景氣對策信號") or "").strip()
        if score is not None:
            observations.append(MacroObservation(SERIES_SIGNAL, period, score, {"light": light} if light else {}))
        leading = _number(row.get("領先指標不含趨勢指數"))
        if leading is not None:
            observations.append(MacroObservation(SERIES_LEADING, period, leading))
    for row in tables.get(_COINCIDENT_FILE, []):
        period = _month(row.get("Date", ""))
        exports = _number(row.get("海關出口值(十億元)"))
        if period and exports is not None:
            observations.append(MacroObservation(SERIES_EXPORTS, period, exports))
    if not observations:
        raise ValueError(f"國發會 ZIP 內找不到預期的 CSV(有:{sorted(tables)})")
    return observations


def parse_vix_text(text: str) -> list[MacroObservation]:
    """解析期交所 VIX 日收盤檔:交易日期<TAB>時間<TAB>指數<TAB>收盤前 1 分鐘平均。"""
    observations = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or not (len(parts[0]) == 8 and parts[0].isdigit()):
            continue
        value = _number(parts[2])
        if value is None or value <= 0:
            continue
        raw = parts[0]
        observations.append(MacroObservation(SERIES_VIX, f"{raw[:4]}-{raw[4:6]}-{raw[6:]}", value))
    return observations


def ndc_download_url() -> str:
    payload = market_get(NDC_DATASET_API, host_key="data.gov.tw", parse="json", timeout=20.0,
                         log_label="ndc-dataset-api")
    try:
        for item in payload["result"]["distribution"]:
            url = item.get("resourceDownloadUrl") or ""
            if url and str(item.get("resourceFormat", "")).upper() == "ZIP":
                return url
    except (KeyError, TypeError):
        pass
    raise RuntimeError("data.gov.tw 資料集 6099 沒有可用的 ZIP 下載網址")


def fetch_ndc_indicators() -> list[MacroObservation]:
    content = market_get(ndc_download_url(), host_key="ws.ndc.gov.tw", parse="content",
                         timeout=30.0, total_timeout=60.0, log_label="ndc-indicators")
    if not content:
        raise RuntimeError("國發會景氣指標 ZIP 下載失敗")
    return parse_ndc_zip(content)


def _recent_months(today: date, count: int) -> list[str]:
    months = []
    year, month = today.year, today.month
    for _ in range(count):
        months.append(f"{year:04d}{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return months


def fetch_taifex_vix(today: date | None = None, months: int = 4) -> list[MacroObservation]:
    """抓最近幾個月的 VIX 日收盤;期交所只保留當月與前 3 個月,更早的月份會 302。"""
    observations: list[MacroObservation] = []
    for ym in _recent_months(today or date.today(), months):
        content = market_get(VIX_URL.format(ym=ym), host_key="www.taifex.com.tw", parse="content",
                             timeout=20.0, raise_for_status=False, log_label="taifex-vix")
        if not content:
            continue
        observations.extend(parse_vix_text(content.decode("big5", errors="replace")))
    if not observations:
        raise RuntimeError("期交所 VIX 檔案都抓不到")
    return observations
