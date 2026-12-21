"""助手的 get_tw_macro 工具:讀本機台灣總經資料,回答台指 VIX／景氣燈號。不碰外網。"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
from pan_agent import ModelMessage, ReadOnlyToolPolicy, RunRequest, ToolExposure
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import src.modules.assistant.tools as assistant_tools
from marketdata.vendors import tw_macro as vendor
from marketdata.vendors.tw_macro import MacroObservation as Obs
from src.modules.assistant.prompt import ASSISTANT_SYSTEM_PROMPT
from src.modules.assistant.result_builder import _freshness
from src.modules.assistant.tool_descriptors import PANWATCH_TOOL_DESCRIPTORS, localized_tool_descriptors
from src.modules.market import tw_macro as svc
from src.platform.persistence.database import Base

TOOL = "get_tw_macro"


@pytest.fixture
def spawned(monkeypatch):
    """攔下背景補抓,只記錄要抓哪些來源。"""
    calls: list[list[str]] = []
    monkeypatch.setattr(svc, "_spawn_refresh", lambda sources, today: calls.append(sources))
    svc._last_attempt.clear()
    yield calls
    svc._last_attempt.clear()


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


def _request() -> RunRequest:
    return RunRequest(run_id="tw-macro-test", messages=[ModelMessage(role="user", content="台灣的 vix")])


def _run(db):
    registry = assistant_tools.build_panwatch_tool_registry(db)
    return asyncio.run(registry.execute(TOOL, _request(), {}))


def _seed_vix(db, latest: date):
    svc.store_observations(db, [
        Obs(vendor.SERIES_VIX, (latest - timedelta(days=offset)).isoformat(), 30.0 + offset) for offset in range(6)
    ])


def _seed_ndc(db, latest: date):
    svc.store_observations(db, [
        Obs(vendor.SERIES_SIGNAL, latest.strftime("%Y-%m"), 37, {"light": "黃紅"}),
        Obs(vendor.SERIES_EXPORTS, latest.strftime("%Y-%m"), 3090.54),
    ])


def test_tool_is_read_only_and_directly_visible_to_the_model(db):
    registry = assistant_tools.build_panwatch_tool_registry(db)
    visible = {tool.name for tool in registry.model_tools(_request(), ReadOnlyToolPolicy())}
    assert TOOL in visible
    assert registry.get(TOOL).spec.exposure is ToolExposure.DIRECT


def test_returns_latest_vix_average_and_business_signal(db, spawned):
    today = date.today()
    _seed_vix(db, today)
    _seed_ndc(db, today)

    result = _run(db)

    assert result.ok is True
    assert result.data["available"] is True
    assert result.data["vix"]["date"] == today.isoformat()
    assert result.data["vix"]["value"] == 30.0
    assert result.data["vix"]["avg20"] == pytest.approx(32.5)
    assert result.data["signal"]["score"] == 37
    assert result.data["stale_sources"] == []
    assert "台指 VIX" in result.summary and "30.00" in result.summary and "黄红灯 37" in result.summary
    assert result.sources[0].as_of == today.isoformat()
    assert spawned == []


def test_stale_vix_is_disclosed_and_refreshed_in_background(db, spawned):
    today = date.today()
    _seed_vix(db, today - timedelta(days=30))
    _seed_ndc(db, today)

    result = _run(db)

    assert result.ok is True
    assert result.data["stale_sources"] == ["vix"]
    assert "台指 VIX 数据已过期" in result.summary
    assert spawned == [["vix"]]


def test_missing_data_does_not_abort_the_run(db, spawned):
    """工具回 failure 會讓整個助手任務中止;沒資料時要能讓模型說明缺口。"""
    result = _run(db)

    assert result.ok is True
    assert result.data["available"] is False
    assert "暂无" in result.summary
    assert result.sources[0].as_of is None
    assert spawned == [["ndc", "vix"]]


def test_descriptor_covers_user_wording_and_has_english_presentation():
    descriptor = next(d for d in PANWATCH_TOOL_DESCRIPTORS if d.tool_name == TOOL)
    assert {"VIX", "波動率", "恐慌指數", "景氣燈號"} <= set(descriptor.keywords)
    english = next(d for d in localized_tool_descriptors("en-US") if d.tool_name == TOOL)
    assert english.title == "Get Taiwan macro data"


def test_prompt_routes_taiwan_vix_to_the_tool():
    assert TOOL in ASSISTANT_SYSTEM_PROMPT


@pytest.mark.parametrize(("age_days", "expected"), [(0, "fresh"), (4, "fresh"), (6, "delayed"), (11, "stale")])
def test_weekend_gap_does_not_mark_vix_as_stale(age_days, expected):
    data_time = datetime.now(UTC) - timedelta(days=age_days)
    assert _freshness(TOOL, data_time, date_only=True) == expected
