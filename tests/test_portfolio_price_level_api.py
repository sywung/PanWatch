"""持倉價位 API 的帳戶彙整與單檔降級測試。"""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.modules.portfolio.api import price_levels as api
from src.modules.portfolio import price_level_fetcher as fetcher
from src.platform.persistence.database import Base
from src.platform.persistence.models import Account, Position, Stock


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


def _seed(db):
    first, second = Account(name="虛構帳戶甲"), Account(name="虛構帳戶乙")
    stock = Stock(symbol="2330", name="虛構公司", market="TW", asset_type="stock")
    etf = Stock(symbol="0050", name="虛構 ETF", market="TW", asset_type="etf")
    future = Stock(symbol="TXF", name="虛構期貨", market="TWF", asset_type="future")
    other = Stock(symbol="BOND", name="虛構基金", market="US", asset_type="fund")
    db.add_all([first, second, stock, etf, future, other])
    db.flush()
    db.add_all([
        Position(account_id=first.id, stock_id=stock.id, cost_price=100, quantity=2),
        Position(account_id=second.id, stock_id=stock.id, cost_price=110, quantity=3),
        Position(account_id=first.id, stock_id=etf.id, cost_price=50, quantity=5),
        Position(account_id=first.id, stock_id=future.id, cost_price=20000, quantity=1),
        Position(account_id=first.id, stock_id=other.id, cost_price=10, quantity=4),
    ])
    db.commit()
    return first, second, stock


def test_holdings_merge_accounts_and_exclude_futures_and_non_stock_assets(db):
    first, _, _ = _seed(db)

    rows = api._holdings(db, None)

    assert {(item["stock"]["market"], item["stock"]["symbol"]) for item in rows} == {("TW", "2330"), ("TW", "0050")}
    merged = next(item for item in rows if item["stock"]["symbol"] == "2330")
    assert len(merged["positions"]) == 2
    assert {row["account_id"] for row in merged["positions"]} == {first.id, first.id + 1}


def test_account_filter_and_missing_account_404(db):
    first, second, _ = _seed(db)

    selected = api._holdings(db, second.id)
    assert len(selected) == 1
    assert selected[0]["positions"][0]["account_id"] == second.id
    with pytest.raises(HTTPException) as error:
        api._holdings(db, 9999)
    assert error.value.status_code == 404


def test_empty_account_returns_empty_items(db):
    account = Account(name="空白虛構帳戶")
    db.add(account)
    db.commit()

    result = asyncio.run(api.get_portfolio_price_levels(account.id, db))

    assert result == {"items": []}


def test_fetch_timeout_is_bounded_and_reported(monkeypatch):
    monkeypatch.setattr(fetcher, "FETCH_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(fetcher, "_fetch_bars", lambda stock: (time.sleep(0.08), [], None)[1:])
    item = {"stock": {"symbol": "FAKE", "market": "TW", "name": "虛構標的"}}

    bars, source, error = asyncio.run(fetcher._fetch_one(item))

    assert (bars, source, error) == ([], None, "取得資料逾時")


def test_one_fetch_failure_does_not_change_other_row(monkeypatch):
    async def fake_fetch(item):
        if item["stock"]["symbol"] == "BAD":
            return [], None, "取得資料失敗"
        return [], None, None

    monkeypatch.setattr(fetcher, "_fetch_one", fake_fetch)
    monkeypatch.setattr(fetcher, "build_price_level_row", lambda stock, positions, quote, bars, source, **_: {
        "symbol": stock["symbol"], "status": "ok", "reason": None, "current_price": 50,
    })
    monkeypatch.setattr(fetcher, "_fetch_quotes", lambda items: {})
    rows = asyncio.run(api.fetch_price_level_rows([
        {"stock": {"symbol": "GOOD", "market": "TW"}, "positions": []},
        {"stock": {"symbol": "BAD", "market": "TW"}, "positions": []},
    ]))

    assert rows[0]["status"] == "ok"
    assert rows[1]["status"] == "unavailable"
    assert rows[1]["reason"] == "取得資料失敗"


def test_levels_survive_when_quotes_are_unavailable(monkeypatch):
    def broken(items):
        raise RuntimeError("offline")

    async def fake_bars(item):
        return [{"date": f"2026-{month:02d}-{day:02d}", "open": 100, "high": 104, "low": 96, "close": 101}
                for month in (9, 10, 11) for day in range(1, 29)], "yahoo", None

    monkeypatch.setattr(fetcher, "_fetch_quotes", broken)
    monkeypatch.setattr(fetcher, "_fetch_one", fake_bars)
    row = asyncio.run(fetcher.fetch_price_level_rows([
        {"stock": {"symbol": "FAKEQ", "market": "TW", "name": "虛構標的"}, "positions": []}]))[0]

    assert row["stop"]["value"] is not None
    assert row["stop_state"] == "unknown"
    assert row["status"] != "unavailable" and "現價" in row["reason"]


def test_price_levels_use_gap_filled_daily_bars(monkeypatch):
    """行情層補上的缺日必須進到價位計算，基準日才會是最新交易日。"""
    from types import SimpleNamespace

    from src.platform.marketdata.collectors import kline_collector as collector

    seen = {}

    def klines_with_vendor(symbol, **kwargs):
        seen.update(kwargs)
        bar = SimpleNamespace(date="2026-12-22", open=1, close=1, high=1, low=1, volume=1, source="")
        return [bar], "yahoo"

    monkeypatch.setattr(collector, "get_market_data", lambda: SimpleNamespace(klines_with_vendor=klines_with_vendor))
    bars, source = fetcher._fetch_bars({"market": "TW", "symbol": "GAPTEST"})

    assert "fill_gaps" not in seen
    assert (bars[-1].date, source) == ("2026-12-22", "yahoo")


def test_filled_days_are_reported_even_when_the_first_bar_was_filled(monkeypatch):
    """補上的 K 棒排在最前面時，主要來源仍是多數 K 棒的來源；快取命中時也一樣。"""
    from types import SimpleNamespace

    from marketdata.types import Bar
    from src.platform.marketdata.collectors import kline_collector as collector

    calls = []

    def klines_with_vendor(symbol, **kwargs):
        calls.append(symbol)
        return [Bar(f"2026-{8 + i // 28:02d}-{i % 28 + 1:02d}", 10, 10, 11, 9, 1, source="finmind" if i in (0, 5) else "")
                for i in range(120)], "yahoo"

    monkeypatch.setattr(collector, "_KLINE_CACHE", {})
    monkeypatch.setattr(collector, "get_market_data", lambda: SimpleNamespace(klines_with_vendor=klines_with_vendor))
    monkeypatch.setattr(fetcher, "_fetch_quotes", lambda items: {})
    item = {"stock": {"stock_id": 1, "market": "TW", "symbol": "FILLTEST", "name": "虛構公司"}, "positions": []}

    for _ in range(2):
        row = asyncio.run(fetcher.fetch_price_level_rows([item]))[0]
        assert row["kline_source"] == "yahoo"
        assert row["kline_filled"] == [{"source": "finmind", "days": 2}]
    assert calls == ["FILLTEST"]
