"""0.25.0 匯入與 MCP 的台股支援:市場推斷、幣別換算、期貨防呆與模型逾時。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.modules.administration import mcp_market_tools, mcp_read_tools
from src.modules.administration.mcp_market_tools import McpToolError, normalize_instrument
from src.modules.portfolio.position_import import PositionImportError, normalize_import_symbol
from src.modules.research.orchestration.gateway import ResearchModelGateway, ResearchProviderError
from src.platform.ai.reasoning import apply_thinking_kwargs
from src.platform.persistence.models import Account, PaperTradingPosition, Position, Stock
from test_mcp_read_tools import _call, _ok
from test_mcp_server import _create_pat, client_and_session  # noqa: F401
from test_position_import import import_client  # noqa: F401

CODES = [
    ("2330", "TW"), ("0050", "TW"), ("006208", "TW"), ("00631L", "TW"), ("2881A", "TW"),
    ("600519", "CN"), ("000001", "CN"), ("510300", "CN"), ("09988", "HK"), ("AAPL", "US"),
]


@pytest.mark.parametrize(("code", "market"), CODES)
def test_market_inferred_from_code(code, market):
    assert normalize_import_symbol(code) == (code, market)
    assert normalize_instrument(code, None, default_market="TW") == (code, market)


@pytest.mark.parametrize("code", ["00878", "00700"])
def test_tw_etf_and_hk_overlap_must_not_be_guessed(code):
    with pytest.raises(PositionImportError, match="market"):
        normalize_import_symbol(code)
    with pytest.raises(McpToolError, match="market"):
        normalize_instrument(code, None, default_market="TW")
    for market in ("TW", "HK"):
        assert normalize_import_symbol(code, market) == (code, market)
        assert normalize_instrument(code, market) == (code, market)


def test_tw_suffix_alias_and_invalid_code():
    assert normalize_import_symbol("2330.TW") == ("2330", "TW")
    assert normalize_instrument("6488.TWO", None) == ("6488", "TW")
    assert normalize_import_symbol("2330", "台股") == ("2330", "TW")
    assert normalize_instrument("TXF", "台指期") == ("TXF", "TWF")
    with pytest.raises(PositionImportError):
        normalize_import_symbol("AAPL", "TW")
    with pytest.raises(McpToolError):
        normalize_instrument("AAPL", "TW")


def test_csv_import_with_traditional_chinese_headers(import_client):  # noqa: F811
    client, session = import_client
    csv_text = "股票代號,名稱,庫存股數,成本均價,帳戶\n2330,台積電,1000,980,台股\n00878,國泰永續高股息,2000,22,台股"
    body = client.post("/api/positions/import/parse-csv", json={"csv_text": csv_text}).json()
    assert [(i["market"], i["symbol"], i["quantity"], i["cost_price"]) for i in body["items"]] == [("TW", "2330", 1000, 980)]
    assert [e["row"] for e in body["errors"]] == [2]

    applied = client.post("/api/positions/import/apply", json={"positions": body["items"]})
    assert applied.status_code == 200, applied.text
    with session() as db:
        assert (db.query(Stock).one().market, db.query(Position).one().quantity) == ("TW", 1000)


def test_diagnostics_convert_every_market_to_twd(client_and_session, monkeypatch):  # noqa: F811
    client, session = client_and_session
    token = _create_pat(client)
    rates = {"TW": 1.0, "US": 32.0, "HK": 4.0}
    monkeypatch.setattr(mcp_read_tools, "rate_for_market", rates.__getitem__)
    monkeypatch.setattr(mcp_read_tools, "fetch_position_quotes", lambda _s: {("TW", "2330"): 1000.0, ("US", "AAPL"): 200.0})
    with session() as db:
        account = Account(name="主帳戶", available_funds=36000.0, enabled=True)
        tsmc, apple = Stock(symbol="2330", name="台積電", market="TW"), Stock(symbol="AAPL", name="Apple", market="US")
        db.add_all([account, tsmc, apple])
        db.flush()
        db.add_all([
            Position(account_id=account.id, stock_id=tsmc.id, quantity=100, cost_price=900),
            Position(account_id=account.id, stock_id=apple.id, quantity=10, cost_price=200),
            PaperTradingPosition(stock_symbol="00700", stock_name="騰訊", stock_market="HK", quantity=100,
                                 entry_price=380.0, current_price=400.0, unrealized_pnl=2000.0, status="open"),
        ])
        db.commit()
    live = _ok(_call(client, token, "get_portfolio_diagnostics", {"scope": "live"}))
    assert live["currency"] == "TWD"
    assert live["diagnostics"]["total_market_value"] == 100 * 1000 + 10 * 200 * 32
    assert live["total_equity"] == 200000
    paper = _ok(_call(client, token, "get_portfolio_diagnostics", {"scope": "paper"}))
    assert paper["diagnostics"]["total_market_value"] == 160000
    assert paper["diagnostics"]["total_unrealized_pnl"] == 8000


def test_overview_reads_tw_indices_and_hot_stocks(client_and_session, monkeypatch):  # noqa: F811
    client, _ = client_and_session
    token = _create_pat(client)
    tencent_calls = []
    monkeypatch.setattr(mcp_read_tools, "fetch_index_quotes", lambda s: tencent_calls.append(s) or [])
    monkeypatch.setattr(mcp_read_tools, "fetch_tw_index_quotes", lambda: [{"symbol": "TWII", "current_price": 28000.0, "change_pct": 1.0, "change_amount": 280.0}])
    monkeypatch.setattr("src.modules.market.tw_discovery.tw_hot_stocks", lambda mode, limit: [{"symbol": "2330", "market": "TW", "name": "台積電", "price": 1000.0, "change_pct": 1.0, "turnover": 1e9}])
    data = _ok(_call(client, token, "get_market_overview", {"market": "TW"}))
    assert tencent_calls == []
    assert data["discovery_source"] == "live" and data["hot_stocks"][0]["symbol"] == "2330"
    assert {i["symbol"]: i["price"] for i in data["indices"]}["TWII"] == 28000.0

    _ok(_call(client, token, "get_market_overview"))
    assert len(tencent_calls) == 1 and None not in tencent_calls[0]


def test_discovery_awaits_async_collector(monkeypatch):
    """採集器是 async,上游當同步呼叫會永遠失敗退回快照。"""
    from src.platform.marketdata.collectors import discovery_collector

    row = SimpleNamespace(symbol="AAPL", market="US", name="Apple", price=200.0, change_pct=1.0, turnover=1.0)
    monkeypatch.setattr(discovery_collector.EastMoneyDiscoveryCollector, "fetch_hot_stocks", AsyncMock(return_value=[row]))
    assert mcp_read_tools.fetch_discovery_data("US", 5) == ([], [
        {"symbol": "AAPL", "market": "US", "name": "Apple", "price": 200.0, "change_pct": 1.0, "turnover": 1.0}])


def test_tw_capital_flow_reports_institutions_in_shares(client_and_session, monkeypatch):  # noqa: F811
    from marketdata.types import CapitalFlow

    client, _ = client_and_session
    token = _create_pat(client)
    monkeypatch.setattr(mcp_market_tools, "fetch_capital_flow", lambda s, m: CapitalFlow(symbol=s, name="台積電", foreign_net=5000, institutional_net=6000, unit="股"))
    flow = _ok(_call(client, token, "get_capital_flow", {"symbol": "2330"}))["capital_flow"]
    assert flow["foreign_net"] == 5000 and flow["unit"] == "股" and "currency_unit" not in flow


def test_mcp_writes_reject_futures(client_and_session):  # noqa: F811
    client, session = client_and_session
    token = _create_pat(client, scopes=["mcp:read", "mcp:write"])
    with session() as db:
        db.add(Account(name="主帳戶", available_funds=0, enabled=True))
        db.commit()
    row = {"symbol": "TXF", "market": "TWF", "quantity": 1, "cost_price": 28000}
    for name, args in (("upsert_position", {"account_id": 1, **row}), ("add_to_watchlist", row)):
        assert _call(client, token, name, args).json()["result"]["isError"] is True
    preview = _ok(_call(client, token, "import_positions", {"positions": [row]}))
    assert preview["items"] == [] and len(preview["errors"]) == 1
    with session() as db:
        assert db.query(Stock).count() == 0 and db.query(Position).count() == 0


def test_user_extra_body_survives_default_thinking_mode():
    kwargs = {"extra_body": {"enable_thinking": False, "top_k": 5}}
    assert apply_thinking_kwargs(kwargs, None, "default") == kwargs
    assert apply_thinking_kwargs(kwargs, "enable_thinking", "on")["extra_body"] == {"enable_thinking": True, "top_k": 5}


@pytest.mark.parametrize(("configured", "succeeds"), [(None, False), (2, True)])
def test_slow_first_token_respects_model_timeout(monkeypatch, configured, succeeds):
    monkeypatch.setattr("src.modules.research.orchestration.gateway.STREAM_IDLE_TIMEOUT_S", 0.05)

    async def create(**_kwargs):
        async def chunks():
            await asyncio.sleep(0.3)
            yield SimpleNamespace(model="local", usage=None, choices=[SimpleNamespace(
                finish_reason="stop", delta=SimpleNamespace(content="{}", tool_calls=[]))])
        return chunks()

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    client = SimpleNamespace(model="local", base_url="http://local/v1", stream_research=True,
                             request_timeout_seconds=configured, client=SimpleNamespace(with_options=lambda **_: sdk))
    call = ResearchModelGateway(client).complete(role="technical", messages=[], tools=[], schema={},
                                                 max_output_tokens=100, timeout=5, before_attempt=AsyncMock())
    if succeeds:
        assert asyncio.run(call).content == "{}"
    else:
        with pytest.raises(ResearchProviderError):
            asyncio.run(call)
