"""本機模型跑深度分析：關閉思考的設定要送到、一次只跑一檔、逾時後要真的停。"""
from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from langchain_core.runnables import RunnableLambda

from src.modules.automation.base import AnalysisResult, BaseAgent
from src.modules.automation.tradingagents import run_queue
from src.modules.automation.tradingagents.agent import TradingAgentsAgent
from src.modules.automation.tradingagents.observability import aggregate_progress
from src.modules.automation.tradingagents.runtime_support import (
    AnalysisCancelled,
    RunCancellationGuard,
    bounded_tier_clients,
    build_ta_llm_config,
)
from src.platform.ai.ai_client import AIClient
from src.platform.ai.ai_failover import FailoverAIClient

LOCAL_URL = "http://host.containers.internal:9999/v1"
NO_THINKING = {"chat_template_kwargs": {"enable_thinking": False}}


@pytest.fixture(autouse=True)
def _fast_empty_queue(monkeypatch):
    monkeypatch.setattr(run_queue, "POLL_SECONDS", 0.01)
    run_queue.reset()
    yield
    run_queue.reset()


def _tier_llm(extra_body):
    from tradingagents.graph import trading_graph

    config = build_ta_llm_config(SimpleNamespace(base_url=LOCAL_URL, model="qwen"))
    with bounded_tier_clients("key", extra_body):
        return trading_graph.create_tier_client(config, "deep").get_llm()


# ---- 模型額外參數 ----


def test_model_extra_params_reach_the_request_payload():
    payload = _tier_llm(NO_THINKING)._get_request_payload("hi")
    assert payload["extra_body"] == NO_THINKING


@pytest.mark.parametrize("extra_body", [None, {}])
def test_models_without_extra_params_send_nothing_extra(extra_body):
    assert not _tier_llm(extra_body)._get_request_payload("hi").get("extra_body")


def test_failover_client_exposes_the_primary_models_extra_params():
    primary = AIClient(LOCAL_URL, "k", "qwen", extra_body=NO_THINKING)
    backup = AIClient("https://api.example.com/v1", "k", "cloud")
    assert FailoverAIClient([(primary, "a"), (backup, "b")]).extra_body == NO_THINKING


# ---- 排隊 ----


@pytest.mark.parametrize("url,local", [
    (LOCAL_URL, True), ("http://localhost:1234/v1", True), ("http://127.0.0.1:8080", True),
    ("http://192.168.1.5:11434/v1", True), ("http://mac.local:9999/v1", True),
    ("http://[::1]:9999/v1", True), ("https://foo.openai.azure.com/openai", False),
    ("https://8.8.8.8/v1", False), ("", False),
])
def test_only_local_endpoints_are_queued(url, local):
    assert (run_queue.local_queue_key(url) is not None) is local


def test_two_paths_on_one_server_share_a_queue():
    assert run_queue.local_queue_key("http://localhost:9999/v1") == run_queue.local_queue_key("http://LOCALHOST:9999/")


def _context(symbol, base_url=LOCAL_URL):
    return SimpleNamespace(
        ai_client=SimpleNamespace(base_url=base_url), report_language="zh-TW",
        watchlist=[SimpleNamespace(symbol=symbol, name=symbol, asset_type="stock")],
        _trace_id=f"man-tradingagents-{symbol}-1", _force_refresh=True,
    )


def _run_in_threads(contexts):
    """與手動觸發一致：每檔一條執行緒、各自的 event loop。"""
    errors = []

    def runner(context):
        try:
            asyncio.run(TradingAgentsAgent().run(context))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = []
    for context in contexts:
        thread = threading.Thread(target=runner, args=(context,))
        thread.start()
        threads.append(thread)
        time.sleep(0.03)
    for thread in threads:
        thread.join(5)
    return errors


def _record_runs(monkeypatch, fail_on=()):
    active, peak, order, lock = set(), [0], [], threading.Lock()

    async def fake_run(self, context):
        symbol = context.watchlist[0].symbol
        with lock:
            active.add(symbol)
            order.append(symbol)
            peak[0] = max(peak[0], len(active))
        await asyncio.sleep(0.1)
        with lock:
            active.discard(symbol)
        if symbol in fail_on:
            raise RuntimeError("boom")
        return AnalysisResult(agent_name="tradingagents", title="", content="")

    monkeypatch.setattr(BaseAgent, "run", fake_run)
    return peak, order


def test_local_runs_go_one_at_a_time_in_submission_order(monkeypatch):
    peak, order = _record_runs(monkeypatch, fail_on={"A"})
    errors = _run_in_threads([_context(s) for s in "ABC"])
    assert (peak[0], order) == (1, ["A", "B", "C"])
    assert [str(e) for e in errors] == ["boom"]


def test_cloud_runs_stay_parallel(monkeypatch):
    peak, _ = _record_runs(monkeypatch)
    _run_in_threads([_context(s, "https://api.example.com/v1") for s in "ABC"])
    assert peak[0] == 3


def test_cached_report_does_not_wait_in_the_queue(monkeypatch):
    _, order = _record_runs(monkeypatch)
    monkeypatch.setattr(TradingAgentsAgent, "_try_cache_hit", lambda *a: object())

    async def scenario():
        blocker = run_queue.LocalRunSlot(LOCAL_URL, "blocker")
        await blocker.acquire()
        context = _context("A")
        context._force_refresh = False
        await asyncio.wait_for(TradingAgentsAgent().run(context), 1)

    asyncio.run(scenario())
    assert order == ["A"]


def test_cancelled_waiter_leaves_the_queue():
    async def scenario():
        first, second, third = (run_queue.LocalRunSlot(LOCAL_URL, t) for t in "123")
        await first.acquire()
        waiting = asyncio.create_task(second.acquire())
        await asyncio.sleep(0.03)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        assert not run_queue.is_tracked("2")
        first.release()
        await asyncio.wait_for(third.acquire(), 1)

    asyncio.run(scenario())


def test_queue_position_is_shown_as_the_current_operation():
    def entry(action, **tags):
        return {"timestamp": "t", "tags": {"stage": "queue", "action": action, **tags}}

    waiting = aggregate_progress([entry("queue_wait", ahead=2), entry("queue_wait", ahead=1)])
    assert waiting["active_operation"]["kind"] == "queue"
    assert "1" in waiting["active_operation"]["name"] and "2" not in waiting["active_operation"]["name"]
    done = aggregate_progress([entry("queue_wait", ahead=1), entry("queue_end")])
    assert done["active_operation"] is None


def test_long_queued_run_is_not_reported_stale():
    from src.modules.automation.agent_runs import is_run_expired

    old = datetime.now(timezone.utc) - timedelta(hours=3)
    assert is_run_expired("trace-q", old)

    async def scenario():
        slot = run_queue.LocalRunSlot(LOCAL_URL, "trace-q")
        await slot.acquire()
        assert not is_run_expired("trace-q", old)
        slot.release()

    asyncio.run(scenario())
    assert is_run_expired("trace-q", old)


# ---- 逾時後停止 ----


def test_cancel_guard_stops_the_next_step_of_a_running_graph():
    cancel, calls = threading.Event(), []

    def step(value):
        calls.append(value)
        cancel.set()
        return value + 1

    chain = RunnableLambda(step) | RunnableLambda(step)
    with pytest.raises(AnalysisCancelled):
        chain.invoke(1, config={"callbacks": [RunCancellationGuard(cancel)]})
    assert calls == [1]


def test_cancel_guard_blocks_new_model_calls():
    cancel = threading.Event()
    llm = _tier_llm(None).model_copy(update={"callbacks": [RunCancellationGuard(cancel)]})
    llm.root_client = MagicMock()
    cancel.set()
    with pytest.raises(AnalysisCancelled):
        llm.invoke("hi")


def test_timeout_keeps_the_slot_until_the_worker_really_stops():
    stopped = threading.Event()

    def worker(cancel_event):
        cancel_event.wait(2)
        time.sleep(0.15)  # 正在進行的那一次模型呼叫
        stopped.set()

    async def scenario():
        slot = run_queue.LocalRunSlot(LOCAL_URL, "t1")
        await slot.acquire()
        cancel = threading.Event()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(run_queue.run_in_worker(slot, worker, cancel), 0.05)
        cancel.set()
        slot.release()
        assert not stopped.is_set()
        await asyncio.wait_for(run_queue.LocalRunSlot(LOCAL_URL, "t2").acquire(), 2)
        assert stopped.is_set()

    asyncio.run(scenario())
