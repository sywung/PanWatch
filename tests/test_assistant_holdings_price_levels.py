"""持股價位唯讀助手工具的登記、篩選與輸出長度測試。"""

from __future__ import annotations

import asyncio
import json

import pytest
from pan_agent import ModelMessage, ReadOnlyToolPolicy, RunRequest, ToolExposure
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import src.modules.assistant.tools as assistant_tools
from src.modules.assistant.context_tools import PRICE_LEVEL_DISCLOSURE, _compact_price_level
from src.modules.assistant.prompt import ASSISTANT_SYSTEM_PROMPT
from src.modules.assistant.result_builder import _holding_price_level_facts
from src.modules.assistant.tool_descriptors import PANWATCH_TOOL_DESCRIPTORS, localized_tool_descriptors
from src.modules.portfolio import price_level_fetcher
from src.platform.persistence.database import Base
from src.platform.persistence.models import Account, Position, Stock

TOOL = "get_holdings_price_levels"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    account = Account(name="虛構投資帳戶")
    session.add(account)
    session.flush()
    for index in range(30):
        stock = Stock(symbol=f"{index + 1000:04d}", name=f"虛構公司{index}", market="TW", asset_type="stock")
        session.add(stock)
        session.flush()
        session.add(Position(account_id=account.id, stock_id=stock.id, cost_price=50, quantity=index + 1))
    session.commit()
    yield session
    session.close()
    engine.dispose()


def _request():
    return RunRequest(run_id="holding-price-levels", messages=[ModelMessage(role="user", content="看一下持股停損參考")])


def _fake_row(item, index):
    urgent = index == 0
    return {
        "stock_id": item["stock"]["stock_id"], "symbol": item["stock"]["symbol"],
        "market": item["stock"]["market"], "name": item["stock"]["name"],
        "current_price": 50.0, "quote_time": "2026-12-23T10:00:00+08:00",
        "as_of_date": "2026-12-22", "kline_source": "yahoo",
        "support": {"lower": 45.0, "upper": 47.0, "lower_basis": "20 日低點", "upper_basis": "20 日低點 + 1×ATR"},
        "stop": {"value": 42.0, "basis": "20 日低點 − 2×ATR"},
        "pressure1": {"value": 55.0, "basis": "5 日高點"},
        "pressure2": {"value": 60.0, "basis": "20 日高點"},
        "distance_to_stop_pct": 16.0, "status": "ok", "reason": None,
        "stop_state": "below_stop" if urgent else "above_stop",
        "stop_message": "盤中低於停損參考，以收盤為準" if urgent else None,
        "accounts": [{"account_id": 1, "account_name": "虛構投資帳戶", "quantity": index + 1, "cost_price": 50.0, "pnl_pct": 0.0}],
    }


def _run(db, arguments=None):
    registry = assistant_tools.build_panwatch_tool_registry(db)
    return asyncio.run(registry.execute(TOOL, _request(), arguments or {}))


def test_tool_is_read_only_direct_and_registered_in_descriptors(db):
    registry = assistant_tools.build_panwatch_tool_registry(db)
    visible = {tool.name for tool in registry.model_tools(_request(), ReadOnlyToolPolicy())}
    assert TOOL in visible
    assert registry.get(TOOL).spec.exposure is ToolExposure.DIRECT
    descriptor = next(row for row in PANWATCH_TOOL_DESCRIPTORS if row.tool_name == TOOL)
    assert {"持股", "停損", "壓力"} <= set(descriptor.keywords)
    assert next(row for row in localized_tool_descriptors("en-US") if row.tool_name == TOOL).title == "Get holding price references"


def test_optional_symbols_only_select_existing_holdings(db, monkeypatch):
    async def fake_fetch(items):
        return [_fake_row(item, int(item["stock"]["symbol"]) - 1000) for item in items]

    monkeypatch.setattr(price_level_fetcher, "fetch_price_level_rows", fake_fetch)
    filtered = _run(db, {"symbols": ["1002", "NON_HELD"]})
    missing = _run(db, {"symbols": ["NON_HELD"]})

    assert filtered.ok
    assert [row["symbol"] for row in filtered.data["items"]] == ["1002"]
    assert missing.data["items"] == []


def test_thirty_holdings_stay_bounded_and_urgent_items_come_first(db, monkeypatch):
    async def fake_fetch(items):
        return [_fake_row(item, int(item["stock"]["symbol"]) - 1000) for item in items]

    monkeypatch.setattr(price_level_fetcher, "fetch_price_level_rows", fake_fetch)
    result = _run(db)
    encoded = json.dumps(result.data["items"], ensure_ascii=False, separators=(",", ":"))

    assert result.ok
    assert len(encoded) <= 14000
    assert result.data["returned"] == 30 and result.data["truncated"] is False
    assert result.data["items"][0]["stop_state"] == "below_stop"
    assert result.data["count"] == 30


def test_disclosure_and_prompt_avoid_disallowed_price_phrases(db):
    banned = ("建議買進", "建議賣出", "目標價", "買進區間")
    assert all(word not in PRICE_LEVEL_DISCLOSURE for word in banned)
    assert all(word not in ASSISTANT_SYSTEM_PROMPT for word in banned)
    assert PRICE_LEVEL_DISCLOSURE in ASSISTANT_SYSTEM_PROMPT
    assert "get_holdings_price_levels" in ASSISTANT_SYSTEM_PROMPT


def test_result_builder_includes_base_date_and_level_basis():
    text = _holding_price_level_facts({"items": [_compact_price_level(_fake_row({"stock": {"stock_id": 1, "symbol": "2330", "market": "TW", "name": "虛構公司"}}, 0))]}, "zh-TW")
    assert "2026-12-22" in text
    assert "20 日低點" in text
    assert "成本 50" in text
