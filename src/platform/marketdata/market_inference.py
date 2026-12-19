"""由證券代碼形狀推斷市場，供持倉匯入與 MCP 共用。"""

import re

from src.platform.marketdata.models import MARKETS, MarketCode

# 台股別名(大寫比對;含簡繁寫法)
TW_MARKET_ALIASES = {
    "TW": "TW", "TWSE": "TW", "TPEX": "TW", "TWO": "TW",
    "台股": "TW", "臺股": "TW", "台湾": "TW", "台灣": "TW", "臺灣": "TW",
    "上市": "TW", "上柜": "TW", "上櫃": "TW", "兴柜": "TW", "興櫃": "TW",
}
TW_SUFFIX_MARKET = {"TW": "TW", "TWO": "TW"}

_TW_PATTERN = re.compile(MARKETS[MarketCode.TW].symbol_pattern)
# 4 碼個股/ETF、帶字母的 ETF/特別股(00631L、2881A)、6 碼 ETF(006208;A 股沒有 004~009 開頭)
_TW_ONLY = re.compile(r"^(\d{4}[A-Z]?|00\d{3}[A-Z]|00[4-9]\d{3})$")
# 00400~00999:台股 ETF 與港股代碼重疊(00700 是富邦恒生國企,也是騰訊)
_TW_OR_HK = re.compile(r"^00[4-9]\d{2}$")
_US = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


class AmbiguousMarketError(ValueError):
    """代碼同時符合多個市場，必須由使用者指定。"""


def is_tw_symbol(code: str) -> bool:
    return bool(_TW_PATTERN.fullmatch(code))


def infer_market(code: str) -> str | None:
    """依代碼形狀推斷市場；無法判斷回傳 None，台股與港股重疊則拋錯，不自行猜測。"""
    if _TW_ONLY.fullmatch(code):
        return "TW"
    if _TW_OR_HK.fullmatch(code):
        raise AmbiguousMarketError(f"代码 {code} 可能是台股 ETF 或港股，请指定 market（TW 或 HK）")
    if re.fullmatch(r"\d{6}", code):
        return "CN"
    if re.fullmatch(r"\d{1,5}", code):
        return "HK"
    return "US" if _US.fullmatch(code) else None
