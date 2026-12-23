"""持倉支撐、停損與壓力參考 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from src.modules.portfolio.price_level_fetcher import _holdings, fetch_price_level_rows
from src.platform.persistence.database import get_db

router = APIRouter()


@router.get("/portfolio/price-levels")
async def get_portfolio_price_levels(
    account_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """列出支撐、停損與壓力參考；期貨持倉不納入。"""
    items = _holdings(db, account_id)
    rows = await fetch_price_level_rows(items) if items else []
    return {"items": rows}
