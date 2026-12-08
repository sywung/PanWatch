"""台灣總經:儲存、過期補抓與冷卻、摘要文字、研究注入、TradingAgents 工具攔截。

外部來源一律用替身,測試不碰外網。
"""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import src.platform.persistence.models  # noqa: F401
from marketdata.vendors import tw_macro as vendor
from marketdata.vendors.tw_macro import MacroObservation as Obs
from src.modules.market import tw_macro as svc
from src.platform.persistence.database import Base
from src.platform.persistence.models import TwMacroObservation

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 8)


def _seed() -> list[Obs]:
    obs = [
        Obs(vendor.SERIES_SIGNAL, "2026-09", 41, {"light": "紅"}),
        Obs(vendor.SERIES_SIGNAL, "2026-10", 37, {"light": "黃紅"}),
        Obs(vendor.SERIES_LEADING, "2026-09", 104.16),
        Obs(vendor.SERIES_LEADING, "2026-10", 104.64),
        Obs(vendor.SERIES_EXPORTS, "2025-10", 2400.0),
        Obs(vendor.SERIES_EXPORTS, "2026-10", 3090.54),
    ]
    obs += [Obs(vendor.SERIES_VIX, f"2026-11-{day:02d}", 30.0) for day in range(10, 29)]
    obs.append(Obs(vendor.SERIES_VIX, "2026-12-07", 46.12))
    return obs


@pytest.fixture(autouse=True)
def _reset_cooldown():
    svc._last_attempt.clear()
    yield
    svc._last_attempt.clear()


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def seeded(db):
    svc.store_observations(db, _seed())
    return db


# ---------------------------------------------------------------- migration


def test_migration_is_registered_in_order_and_idempotent(tmp_path):
    from src.platform.persistence.migrations import MIGRATIONS

    assert {m.version: m.name for m in MIGRATIONS}[9005] == "tw_macro_observations"
    assert [m.version for m in MIGRATIONS] == sorted(m.version for m in MIGRATIONS)
    engine = create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    runner = next(m for m in MIGRATIONS if m.version == 9005).runner
    with engine.begin() as conn:
        runner(conn)
        runner(conn)
    assert "tw_macro_observations" in inspect(engine).get_table_names()
    with engine.begin() as conn:
        insert = text("INSERT INTO tw_macro_observations(series, period, value) VALUES ('tw_vix','2026-12-07',1)")
        conn.execute(insert)
        with pytest.raises(Exception):
            conn.execute(insert)


# ---------------------------------------------------------------- store


def test_store_inserts_then_updates_revised_values_only(db):
    assert svc.store_observations(db, _seed()) == len(_seed())
    assert svc.store_observations(db, _seed()) == 0
    # 國發會回溯修正:同一期數值變了要覆寫
    revised = [Obs(vendor.SERIES_LEADING, "2026-09", 104.20), Obs(vendor.SERIES_LEADING, "2026-11", 105.0)]
    assert svc.store_observations(db, revised) == 2
    row = db.query(TwMacroObservation).filter_by(series=vendor.SERIES_LEADING, period="2026-09").one()
    assert row.value == pytest.approx(104.20)


def test_refresh_isolates_source_failures(db, monkeypatch):
    def fake_fetch(source, today):
        if source == "ndc":
            raise RuntimeError("ndc down")
        return [Obs(vendor.SERIES_VIX, "2026-12-07", 46.12)]

    monkeypatch.setattr(svc, "_fetch", fake_fetch)
    assert svc.refresh(db, today=TODAY) == {"ndc": None, "vix": 1}
    assert db.query(TwMacroObservation).count() == 1


# ---------------------------------------------------------------- staleness


def test_stale_sources(seeded):
    assert svc.stale_sources(seeded, today=TODAY) == []
    # VIX 最新 12-07,超過 4 天才算過期
    assert svc.stale_sources(seeded, today=date(2026, 12, 12)) == ["vix"]
    # 國發會最新 2026-10:10/31 起算 58 天後(12/28 以後)才算過期
    assert "ndc" not in svc.stale_sources(seeded, today=date(2026, 12, 28))
    assert "ndc" in svc.stale_sources(seeded, today=date(2026, 12, 29))


def test_empty_db_is_stale(db):
    assert svc.stale_sources(db, today=TODAY) == ["ndc", "vix"]


def test_ensure_fresh_never_fetches_inline(db, monkeypatch):
    """分析流程不能等網路:過期只排入背景補抓,立即返回。"""
    spawned = []
    monkeypatch.setattr(svc, "_fetch", lambda source, today: pytest.fail("不該在呼叫端同步抓取"))
    monkeypatch.setattr(svc, "_spawn_refresh", lambda sources, today: spawned.append(list(sources)))
    assert svc.ensure_fresh(db, today=TODAY) == ["ndc", "vix"]
    assert spawned == [["ndc", "vix"]]


def test_ensure_fresh_respects_cooldown(db, monkeypatch):
    spawned = []
    monkeypatch.setattr(svc, "_spawn_refresh", lambda sources, today: spawned.append(list(sources)))
    svc.ensure_fresh(db, today=TODAY)
    assert svc.ensure_fresh(db, today=TODAY) == []  # 冷卻期內不再排
    for source in list(svc._last_attempt):
        svc._last_attempt[source] -= svc.RETRY_COOLDOWN_SECONDS + 1
    svc.ensure_fresh(db, today=TODAY)
    assert spawned == [["ndc", "vix"], ["ndc", "vix"]]


def test_background_refresh_writes_with_its_own_session(db, monkeypatch):
    import src.platform.persistence.database as database

    monkeypatch.setattr(database, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(svc, "_fetch", lambda source, today: [Obs(vendor.SERIES_VIX, "2026-12-07", 46.12)]
                        if source == "vix" else [])
    svc._refresh_in_new_session(["vix"], TODAY)
    assert db.query(TwMacroObservation).filter_by(series=vendor.SERIES_VIX).count() == 1


def test_store_retries_once_after_integrity_error(db, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    real = svc._store_once
    calls = []

    def flaky(session, observations):
        calls.append(1)
        if len(calls) == 1:
            raise IntegrityError("insert", {}, Exception("UNIQUE constraint failed"))
        return real(session, observations)

    monkeypatch.setattr(svc, "_store_once", flaky)
    assert svc.store_observations(db, [Obs(vendor.SERIES_VIX, "2026-12-07", 46.12)]) == 1
    assert len(calls) == 2


# ---------------------------------------------------------------- summary / line


def test_build_summary(seeded):
    summary = svc.build_summary(seeded)
    assert summary["signal"] == {"period": "2026-10", "score": 37, "light": "黃紅", "prev_score": 41}
    assert summary["leading"]["change"] == pytest.approx(0.48)
    assert summary["exports"]["yoy_pct"] == pytest.approx((3090.54 / 2400 - 1) * 100)
    vix = summary["vix"]
    assert vix["date"] == "2026-12-07" and vix["value"] == 46.12
    assert vix["avg20"] == pytest.approx((30.0 * 19 + 46.12) / 20)


def test_macro_line_languages(seeded):
    summary = svc.build_summary(seeded)
    zh_tw = svc.format_macro_line(summary, "zh-TW")
    assert "景氣對策信號 2026-10 黃紅燈 37 分" in zh_tw
    assert "出口(新台幣計) 30,905 億元" in zh_tw and "年增 +28.8%" in zh_tw
    assert "台指 VIX 2026-12-07 46.12" in zh_tw
    zh_cn = svc.format_macro_line(summary, "zh-CN")
    assert "黄红灯" in zh_cn
    en = svc.format_macro_line(summary, "en-US")
    assert "yellow-red 37" in en and "+28.8% YoY, NT$-based" in en and "Taiwan VIX" in en


def test_macro_line_only_for_taiwan_markets(seeded):
    assert svc.macro_line_for(seeded, "US", "zh-TW") == ""
    assert svc.macro_line_for(seeded, "CN", "zh-TW") == ""
    assert svc.macro_line_for(seeded, "TW", "zh-TW", refresh_if_stale=False)
    assert svc.macro_line_for(seeded, "TWF", "zh-TW", refresh_if_stale=False)


def test_empty_summary_gives_empty_line(db):
    assert svc.format_macro_line(svc.build_summary(db), "zh-TW") == ""


# ---------------------------------------------------------------- TradingAgents tool


@pytest.mark.parametrize("alias", ["tw_business_signal", "TW_VIX", "tw_exports_yoy", "vixtwn"])
def test_tw_aliases_are_recognised(alias):
    assert svc.is_tw_macro_indicator(alias)


@pytest.mark.parametrize("alias", ["cpi", "fed_funds_rate", "DGS10", "", None])
def test_fred_aliases_are_not_intercepted(alias):
    assert not svc.is_tw_macro_indicator(alias)


def test_indicator_report_exports_has_yoy(seeded, monkeypatch):
    monkeypatch.setattr(svc, "ensure_fresh", lambda db, today=None: [])
    report = svc.indicator_report(seeded, "tw_exports", "2026-12-08", 120)
    assert "| 2026-10 | 3,090.5 | +28.8 |" in report
    assert "2025-10" not in report.split("|---|")[-1]  # 視窗外的月份不列


def test_indicator_report_vix_respects_as_of(seeded, monkeypatch):
    monkeypatch.setattr(svc, "ensure_fresh", lambda db, today=None: [])
    report = svc.indicator_report(seeded, "tw_vix", "2026-11-30", 30)
    assert "2026-12-07" not in report  # 不洩漏 as_of 之後的資料
    assert "Latest: 2026-11-28 = 30" in report


@pytest.mark.parametrize("as_of, expected", [
    (date(2026, 11, 27), "2026-09"),   # 11 月資料還沒公布 → 只到 9 月
    (date(2026, 11, 28), "2026-10"),
    (date(2026, 1, 5), "2025-11"),     # 跨年
])
def test_latest_published_month(as_of, expected):
    assert svc.latest_published_month(as_of) == expected


def test_monthly_report_excludes_unpublished_months(seeded, monkeypatch):
    monkeypatch.setattr(svc, "ensure_fresh", lambda db, today=None: [])
    report = svc.indicator_report(seeded, "tw_business_signal", "2026-11-10")
    assert "| 2026-10 |" not in report  # 10 月燈號 11 月下旬才公布
    assert "| 2026-09 | 41 | red |" in report


def test_indicator_report_accepts_string_look_back(seeded, monkeypatch):
    monkeypatch.setattr(svc, "ensure_fresh", lambda db, today=None: [])
    assert "Latest: 2026-12-07" in svc.indicator_report(seeded, "tw_vix", "2026-12-08", "30")


def test_indicator_report_signal_shows_light(seeded, monkeypatch):
    monkeypatch.setattr(svc, "ensure_fresh", lambda db, today=None: [])
    report = svc.indicator_report(seeded, "tw_business_signal", "2026-12-08")
    assert "| 2026-10 | 37 | yellow-red |" in report


def test_ta_context_only_for_taiwan(seeded, monkeypatch):
    monkeypatch.setattr(svc, "ensure_fresh", lambda db, today=None: [])
    assert svc.ta_context_for(seeded, "US") == ""
    context = svc.ta_context_for(seeded, "TW")
    assert context.startswith("[Taiwan Macro]") and "tw_vix" in context and "yellow-red 37" in context


def test_toolkit_adapter_routes_tw_alias_and_leaves_fred(monkeypatch):
    from src.modules.automation.tradingagents import toolkit_adapter as adapter

    served = []
    monkeypatch.setattr(adapter, "_serve_tw_macro",
                        lambda method, args, kwargs: served.append(args[0]) or "TW REPORT")
    monkeypatch.setattr(adapter, "_real_route_to_vendor", lambda method, *a, **k: f"UPSTREAM {a[0]}")
    assert adapter._patched_route_to_vendor("get_macro_indicators", "tw_vix", "2026-12-08", None) == "TW REPORT"
    assert served == ["tw_vix"]
    assert adapter._patched_route_to_vendor("get_macro_indicators", "cpi", "2026-12-08", None) == "UPSTREAM cpi"


# ---------------------------------------------------------------- research evidence


def test_research_macro_extras(monkeypatch):
    from src.modules.research.orchestration import taiwan

    monkeypatch.setattr(taiwan, "read_macro_line", lambda market, language: f"LINE {market}")
    assert asyncio.run(taiwan.macro_extras("TW", "zh-TW")) == {"tw_macro_summary": "LINE TW"}
    assert asyncio.run(taiwan.macro_extras("TWF", "zh-TW")) == {"tw_macro_summary": "LINE TWF"}
    assert asyncio.run(taiwan.macro_extras("US", "zh-TW")) == {}


def test_research_macro_extras_swallows_errors(monkeypatch):
    from src.modules.research.orchestration import taiwan

    def boom(market, language):
        raise RuntimeError("db locked")

    monkeypatch.setattr(taiwan, "read_macro_line", boom)
    assert asyncio.run(taiwan.macro_extras("TW", "zh-TW")) == {}


def test_evidence_injects_macro_into_flow_domain():
    source = (ROOT / "src/modules/research/orchestration/evidence.py").read_text(encoding="utf-8")
    assert 'domains["flow"].update(await taiwan.macro_extras(market_code, language))' in source


# ---------------------------------------------------------------- scheduler


def test_scheduler_registers_macro_job_with_catch_up():
    from src.modules.market.price_alert_scheduler import PriceAlertScheduler

    scheduler = PriceAlertScheduler.__new__(PriceAlertScheduler)
    added = {}

    class FakeScheduler:
        def add_job(self, func, trigger=None, **kwargs):
            added[kwargs["id"]] = (trigger, kwargs)

    scheduler.scheduler = FakeScheduler()
    scheduler.interval_seconds = 60
    scheduler.register_jobs()
    trigger, kwargs = added["tw_macro_daily"]
    assert kwargs["misfire_grace_time"] is None
    assert "hour='7,16'" in str(trigger)
