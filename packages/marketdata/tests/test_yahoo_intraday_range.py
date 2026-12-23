"""Yahoo 分鐘 K 的查詢範圍：1 分鐘最多只給約 7 天，要 60 天會回 422。"""

import pytest

from marketdata.client import MarketData
from marketdata.defaults import StaticConfigProvider
from marketdata.vendors import kline


@pytest.mark.parametrize(("interval", "expected"), [("1m", "7d"), ("5m", "60d"), ("60m", "60d")])
def test_yahoo_intraday_range_depends_on_interval(interval, expected, monkeypatch):
    seen = []

    def fake_get(url, **kwargs):
        seen.append(kwargs["params"])
        return {}

    monkeypatch.setattr(kline, "market_get", fake_get)

    assert MarketData(config=StaticConfigProvider({})).intraday_klines("TSLA", market="US", interval=interval) == []
    assert seen == [{"interval": interval, "range": expected}]
