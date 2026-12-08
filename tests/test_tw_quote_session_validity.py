"""台股报价要带日期/时间,收盘复盘与盘前分析的报价检查才会通过(2026-12-08 收盘复盘全数「资料不可用」)。"""

from datetime import datetime

import marketdata.vendors.twse as tv
from marketdata.symbol import Symbol

from src.modules.research.orchestration.evidence import session_quote_validity
from src.platform.marketdata.models import MarketCode


def _mis_quote(monkeypatch):
    row = {"c": "00403A", "n": "主動統一升級50", "z": "7.9200", "y": "7.8700", "o": "7.72",
           "h": "7.97", "l": "7.70", "v": "113468", "d": "20261208", "t": "13:30:00",
           "tlong": "1796707800000"}
    monkeypatch.setattr(tv, "market_get", lambda url, **kw: {"msgArray": [row]})
    return tv.TwseMisQuoteVendor().fetch([Symbol.parse("00403A", "TW")], {})[0]


def test_twse_close_quote_passes_daily_report_check(monkeypatch):
    quote = _mis_quote(monkeypatch)
    ttl, reason = session_quote_validity("daily_report", MarketCode.TW, quote,
                                         datetime.fromisoformat("2026-12-08T14:00:00+08:00"))
    assert reason is None and ttl is not None


def test_twse_close_quote_passes_next_premarket_check(monkeypatch):
    quote = _mis_quote(monkeypatch)
    ttl, reason = session_quote_validity("premarket_outlook", MarketCode.TW, quote,
                                         datetime.fromisoformat("2026-12-09T08:30:00+08:00"))
    assert reason is None and ttl is not None
