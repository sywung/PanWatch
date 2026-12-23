"""價位參考資料讀取與限流抓取流程。"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from sqlalchemy.orm import Session

from src.modules.portfolio.api import accounts
from src.modules.portfolio.price_level_service import build_price_level_row, filled_days
from src.platform.marketdata.collectors.kline_collector import KlineCollector, kline_source
from src.platform.marketdata.marketdata_client import get_market_data
from src.platform.marketdata.models import ALL_MARKETS, MarketCode
from src.platform.persistence.models import Account, Position, Stock
from src.web.errors import api_error

logger = logging.getLogger(__name__)
FETCH_TIMEOUT_SECONDS = 30
KLINE_DAYS = 120
_FETCH_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="price-levels")


def _holdings(db: Session, account_id: int | None) -> list[dict]:
    """讀取股票與 ETF 持倉並合併相同市場代號。"""
    if account_id is not None and db.query(Account.id).filter(Account.id == account_id).first() is None:
        raise api_error(404, "account_not_found", "帳戶不存在")
    query = db.query(Position, Stock, Account).join(Stock, Position.stock_id == Stock.id).join(
        Account, Position.account_id == Account.id
    )
    query = query.filter(Account.id == account_id) if account_id is not None else query.filter(Account.enabled.is_(True))
    grouped: dict[tuple[str, str], dict] = {}
    ordered = query.order_by(Account.id, Position.sort_order, Position.id).all()
    for position, stock, account in ordered:
        market = str(stock.market or "").upper()
        asset = str(getattr(stock, "asset_type", "stock") or "stock").lower()
        if market not in ALL_MARKETS or asset not in {"stock", "etf"}:
            continue
        key = market, str(stock.symbol)
        row = grouped.setdefault(key, {"stock": {"stock_id": stock.id, "symbol": stock.symbol,
            "market": market, "name": stock.name, "asset_type": asset}, "positions": []})
        row["positions"].append({"account_id": account.id, "account_name": account.name,
                                 "quantity": position.quantity, "cost_price": position.cost_price})
    return list(grouped.values())


def _fetch_quotes(items: list[dict]) -> dict:
    """沿用持倉報價路徑，一次批次取得全部現價。"""
    stocks = [SimpleNamespace(market=item["stock"]["market"], symbol=item["stock"]["symbol"]) for item in items]
    return accounts._fetch_quotes_for_stocks(stocks)


def _fetch_bars(stock: dict) -> tuple[list, str | None]:
    """取得日 K；公式最多只看最近 60 根，不必抓多年資料。"""
    with kline_source("portfolio_price_levels"):
        bars, source = KlineCollector(MarketCode(stock["market"])).get_klines_with_source(
            stock["symbol"], days=KLINE_DAYS)
    return bars, source or None


async def _run_bounded(function, argument):
    """在共用執行緒池執行並限時；逾時的工作留在池內自行結束。"""
    future = asyncio.get_running_loop().run_in_executor(_FETCH_POOL, function, argument)
    return await asyncio.wait_for(asyncio.shield(future), timeout=FETCH_TIMEOUT_SECONDS)


async def _fetch_one(item: dict) -> tuple[list, str | None, str | None]:
    try:
        return *await _run_bounded(_fetch_bars, item["stock"]), None
    except asyncio.TimeoutError:
        return [], None, "取得資料逾時"
    except Exception as exc:  # 單檔錯誤不影響其餘持倉
        logger.warning("持股價位資料取得失敗 %s:%s：%s", item["stock"]["market"], item["stock"]["symbol"], exc)
        return [], None, "取得資料失敗"


async def _quotes_or_empty(items: list[dict]) -> dict:
    try:
        return await _run_bounded(_fetch_quotes, items)
    except Exception as exc:  # 沒有現價仍可顯示以收盤價算出的價位
        logger.warning("持股現價取得失敗：%s", exc or type(exc).__name__)
        return {}


async def fetch_price_level_rows(items: list[dict]) -> list[dict]:
    """平行取得持倉資料，並以單檔為單位降級處理錯誤。"""
    quotes, *fetched = await asyncio.gather(_quotes_or_empty(items), *(_fetch_one(item) for item in items))
    rows = []
    for item, (bars, source, error) in zip(items, fetched, strict=True):
        stock = item["stock"]
        quote = quotes.get((stock["market"], stock["symbol"]))
        row = {**build_price_level_row(stock, item["positions"], quote, bars, source,
                                       absent=get_market_data().absent_days(stock["symbol"], stock["market"])),
               "kline_filled": filled_days(bars, source)}
        if error:
            row = {**row, "status": "unavailable", "reason": error}
        elif row["current_price"] is None and row["status"] != "unavailable":
            row = {**row, "reason": "暫時取不到現價，無法判斷是否跌破"}
        rows.append(row)
    return rows
