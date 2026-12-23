#!/usr/bin/env python3
"""取得 Yahoo 還原權息日 K，執行持股價位階段 0 回測。"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from dataclasses import asdict
from datetime import date, datetime, timedelta
from itertools import product
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "packages" / "marketdata" / "src"))

from marketdata.symbol import Symbol
from marketdata.vendors import kline as kline_module
from marketdata.vendors.kline import YahooKlineVendor
from src.modules.portfolio.price_levels import PriceLevelParams
from src.modules.strategy.backtest.data_adapter import PriceBar
from src.modules.strategy.backtest.price_level_study import (
    StudyTrade,
    cluster_bootstrap_ci,
    cost_model_for,
    grouped_statistics,
    random_entry_control_detailed,
    has_training_isolation,
    simulate_symbol_b_detailed,
    simulate_setup,
    simulate_symbol_a,
    simulate_symbol_b,
    trade_statistics,
)

try:
    from scripts.price_level_report import _report_markdown
except ModuleNotFoundError:
    from price_level_report import _report_markdown


# 固定跨產業樣本：先列足標的，再於執行時排除外部持股檔中的代號。
UNIVERSE = {
    "TW": (
        "2330", "2454", "2308", "2317", "2382", "2303", "2881", "2882", "2884", "2886",
        "2891", "2892", "2885", "2887", "2880", "1301", "1303", "1326", "2002", "2207",
        "2301", "2357", "2379", "2395", "2408", "2409", "2603", "2609", "2615", "2618",
        "2801", "3008", "3034", "3037", "3045", "3231", "3443", "3529", "3653", "3661",
        "3711", "4904", "5880", "5871", "1216", "1101", "9910", "9914", "2912", "1590",
        "5274", "6669", "6770", "8046", "8069", "9917", "9933", "9945", "1476", "1477",
        "0050", "0056", "006208", "00692", "00713", "00757", "00878", "00919", "00679B", "00687B",
    ),
    "US": (
        "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "JPM", "BAC", "XOM",
        "CVX", "JNJ", "PFE", "UNH", "WMT", "COST", "KO", "PG", "CAT", "GE", "AMD",
        "INTC", "CSCO", "ORCL", "CRM", "NFLX", "DIS", "BA", "NKE", "SPY", "QQQ", "IWM",
        "GLD", "TLT",
    ),
}

MARKET_CASH = {"TW": 100_000.0, "US": 3_000.0}
PARAM_GRID = tuple(product((0.25, 0.5, 1.0), (1.0, 1.5, 2.0),
                           (None, 3.0), ("nearest", "low20")))
INITIAL_PARAMS = (0.5, 1.0, None, "nearest")
SEED = 20261222


def parse_holdings(path: Path) -> list[tuple[str, str]]:
    """讀取 repo 外傳入的代號／市場檔，避免把名單放進程式或報告來源。"""
    if path.resolve().is_relative_to(REPO_ROOT):
        raise ValueError("--holdings 必須指向 repo 外部檔案")
    text = path.read_text(encoding="utf-8")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = None
    rows = payload if isinstance(payload, list) else text.splitlines()
    holdings = set()
    for row in rows:
        if isinstance(row, dict):
            symbol = str(row.get("symbol", "")).strip().upper()
            market = str(row.get("market", "")).strip().upper()
        else:
            line = str(row).strip()
            if not line or line.startswith(("#", ";")):
                continue
            fields = [part for part in re.split(r"[,\t;\s]+", line) if part]
            if ":" in line:
                market, symbol = (part.strip().upper() for part in line.split(":", 1))
            elif len(fields) == 1:
                symbol, market = fields[0].upper(), ""
            elif fields[0].upper() in {"TW", "US"}:
                market, symbol = fields[0].upper(), fields[1].upper()
            else:
                symbol, market = fields[0].upper(), fields[1].upper()
        if not symbol:
            continue
        if market not in {"TW", "US"}:
            market = "TW" if re.fullmatch(r"\d{4,6}[A-Z]?", symbol) else "US"
        holdings.add((market, symbol))
    return sorted(holdings)


def _bar_from_dict(item: dict) -> PriceBar:
    return PriceBar(str(item["date"]), float(item["open"]), float(item["high"]),
                    float(item["low"]), float(item["close"]), float(item.get("volume", 0)))


def _bar_to_dict(bar: PriceBar) -> dict:
    return {"date": bar.date, "open": bar.open, "high": bar.high,
            "low": bar.low, "close": bar.close, "volume": bar.volume}


def load_cached_bars(cache_file: Path) -> list[PriceBar] | None:
    """載入已保存的單一來源日 K；快取讀取不呼叫網路。"""
    if not cache_file.is_file():
        return None
    payload = json.loads(cache_file.read_text(encoding="utf-8"))
    return [_bar_from_dict(item) for item in payload.get("bars", [])]


def _cached_failure(cache_file: Path) -> str | None:
    payload = json.loads(cache_file.read_text(encoding="utf-8"))
    return payload.get("failure")


def save_cached_bars(cache_file: Path, bars: list[PriceBar], failure: str | None = None) -> None:
    """以穩定欄位順序寫入可重現快取。"""
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = cache_file.with_suffix(".tmp")
    payload = {"source": "YahooKlineVendor adjusted", "bars": [_bar_to_dict(bar) for bar in bars]}
    if failure:
        payload["failure"] = failure
    temp_file.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    temp_file.replace(cache_file)


def _remove_unfinished_today(bars: list[PriceBar], market: str) -> list[PriceBar]:
    zone = "Asia/Taipei" if market == "TW" else "America/New_York"
    today = datetime.now(ZoneInfo(zone)).date()
    return [bar for bar in bars if bar.date < today.isoformat()]


def check_data_quality(bars: list[PriceBar], market: str,
                       ipo_first_five: bool = False) -> dict:
    """找出疑似還原價斷層；僅能確認上市起始資料時略過台股前五根。"""
    market_code = market.upper()
    threshold = 0.25 if market_code == "TW" else 0.40
    moves = []
    for index in range(1, len(bars)):
        if market_code == "TW" and ipo_first_five and index < 5:
            continue
        previous, current = bars[index - 1], bars[index]
        if previous.close <= 0:
            continue
        change = current.close / previous.close - 1
        if abs(change) > threshold:
            moves.append({"date": current.date, "previous_date": previous.date,
                          "change_pct": round(change * 100, 6)})
    return {"exclude": market_code == "TW" and bool(moves), "large_moves": moves}


def _history_starts_with_listing(bars: list[PriceBar]) -> bool:
    """以五年查詢範圍推定新上市資料；較早的截斷點不視為 IPO。"""
    if not bars:
        return False
    today = datetime.now(ZoneInfo("Asia/Taipei")).date()
    cutoff = today.replace(year=today.year - 5)
    return date.fromisoformat(bars[0].date) > cutoff + timedelta(days=45)


def ensure_minimum_universe(counts: dict[str, int]) -> None:
    """確認品質排除後仍保留任務規定的最少標的數。"""
    if counts.get("TW", 0) < 50 or counts.get("US", 0) < 20:
        raise ValueError(f"資料品質排除後 universe 不足：台股 {counts.get('TW', 0)}/50、美股 {counts.get('US', 0)}/20")


def _throttled_vendor() -> YahooKlineVendor:
    """確保 vendor 內含的 Yahoo 重試／台股後綴探查也至少間隔半秒。"""
    original = kline_module.market_get

    def spaced_request(*args, **kwargs):
        kwargs["min_interval_s"] = max(0.5, float(kwargs.get("min_interval_s", 0)))
        return original(*args, **kwargs)

    kline_module.market_get = spaced_request
    return YahooKlineVendor()


def fetch_symbol(market: str, symbol: str, cache_dir: Path,
                 vendor: YahooKlineVendor, refresh: bool = False) -> tuple[list[PriceBar], str]:
    """只用 YahooKlineVendor 抓取或載入最多五年還原權息日 K。"""
    cache_file = cache_dir / f"{market}_{symbol}.json"
    if not refresh:
        cached = load_cached_bars(cache_file)
        if cached is not None:
            failure = _cached_failure(cache_file)
            return _remove_unfinished_today(cached, market), failure or "cache"
    reason = "Yahoo 無資料"
    for attempt in range(4):
        try:
            result = vendor.fetch([Symbol.parse(symbol, market)], {"days": 1300})
            bars = [PriceBar(item.date, item.open, item.high, item.low, item.close, item.volume)
                    for item in result if item.open > 0 and item.high > 0 and item.low > 0 and item.close > 0]
            bars = _remove_unfinished_today(bars, market)
            bars = sorted({bar.date: bar for bar in bars}.values(), key=lambda bar: bar.date)
            if bars:
                save_cached_bars(cache_file, bars)
                return bars, "Yahoo"
        except Exception as exc:
            reason = f"抓取失敗：{type(exc).__name__}: {exc}"
    save_cached_bars(cache_file, [], reason)
    return [], reason


def _params(values: tuple[float, float, float | None, str]) -> PriceLevelParams:
    return PriceLevelParams(entry_buffer_atr=values[0], stop_atr=values[1],
                            max_stop_atr=values[2], support_mode=values[3])


def _params_json(values: tuple[float, float, float | None, str]) -> dict:
    return {"entry_buffer_atr": values[0], "stop_atr": values[1],
            "max_stop_atr": values[2], "support_mode": values[3]}


def _unique_dates(bars_by_key: dict[tuple[str, str], list[PriceBar]]) -> list[str]:
    return sorted({bar.date for bars in bars_by_key.values() for bar in bars})


def _training_trades(bars_by_key, symbols, params, training_end_date, split_date):
    trades = []
    for market, symbol, bars in symbols:
        result = simulate_symbol_a(bars, symbol, market, params,
                                   cost_model_for(market, symbol), MARKET_CASH[market],
                                   end_date=training_end_date,
                                   status_filter="ok", training_split_date=split_date)
        trades.extend(trade for trade in result.trades if trade.closed)
    return tuple(sorted(trades, key=lambda item: (item.signal_date, item.market, item.symbol)))


def _all_state_a(bars_by_key, symbols, params, start_date=None, end_date=None,
                 training_split_date=None):
    trades, skipped, no_levels, valid_orders = [], 0, 0, 0
    unfilled = pending = open_positions = 0
    order_counts, valid_counts = {}, {}
    for market, symbol, bars in symbols:
        result = simulate_symbol_a(bars, symbol, market, params,
                                   cost_model_for(market, symbol), MARKET_CASH[market],
                                   start_date=start_date, end_date=end_date,
                                   training_split_date=training_split_date)
        trades.extend(result.trades)
        skipped += result.skipped_quantity
        no_levels += result.skipped_no_levels
        valid_orders += result.valid_orders
        unfilled += result.unfilled_orders
        pending += result.pending_orders
        open_positions += result.open_positions
        for status in ("no_add", "poor_rr", "ok"):
            filled = sum(trade.status == status for trade in result.trades)
            order_counts[f"{market}/{status}"] = order_counts.get(f"{market}/{status}", 0) + filled
            valid = (result.valid_orders_by_status or {}).get(status, 0)
            valid_counts[f"{market}/{status}"] = valid_counts.get(f"{market}/{status}", 0) + valid
    return tuple(sorted(trades, key=lambda item: (item.signal_date, item.market, item.symbol))), {
        "skipped_under_one_share": skipped, "skipped_no_levels": no_levels,
        "valid_orders": valid_orders, "filled_orders": len(trades),
        "unfilled_orders": unfilled, "pending_orders": pending,
        "open_positions": open_positions, "filled_orders_by_status_market": order_counts,
        "valid_orders_by_status_market": valid_counts,
    }


def _initial_grid_record(grid_rows):
    return next(row for row in grid_rows if row["params"] == _params_json(INITIAL_PARAMS))


def _month_return_rows(trades):
    return [(trade.signal_date[:7], trade.net_pnl_pct) for trade in trades]


def _by_status_market(trades):
    output = {}
    for market in ("TW", "US"):
        for status in ("no_add", "poor_rr", "ok"):
            subset = [trade for trade in trades if trade.market == market and trade.status == status]
            output[f"{market}/{status}"] = trade_statistics(subset)
    return output


def _validation_trade_summaries(trades):
    """回傳含期末估值與限已平倉的兩種驗證期統計。"""
    return {"all": trade_statistics(trades),
            "closed_only": trade_statistics([trade for trade in trades if trade.closed])}


def _fill_rates(stats, counts):
    output = {}
    filled_by_group = counts["filled_orders_by_status_market"]
    for key, filled in filled_by_group.items():
        valid = counts["valid_orders_by_status_market"].get(key, 0)
        output[key] = {"valid_orders": valid, "filled_orders": filled,
                       "fill_rate_pct": round(filled / valid * 100, 6) if valid else 0.0}
    return output


def _random_payload(summary, repetitions=200, seed=SEED):
    return {**summary, "repetitions": repetitions, "seed": seed}


def _comparison_statistics(comparisons):
    result = {}
    for market in ("TW", "US"):
        for status in ("no_add", "poor_rr", "ok", "no_support", "invalid_levels"):
            group = [item for item in comparisons if item.market == market and item.status == status]
            result[f"{market}/{status}"] = {
                "count": len(group),
                "strategy_return_pct": round(mean([x.strategy_return_pct for x in group]), 6) if group else 0.0,
                "hold_return_pct": round(mean([x.hold_return_pct for x in group]), 6) if group else 0.0,
                "strategy_max_drawdown_pct": round(mean([x.strategy_max_drawdown_pct for x in group]), 6) if group else 0.0,
                "hold_max_drawdown_pct": round(mean([x.hold_max_drawdown_pct for x in group]), 6) if group else 0.0,
            }
    return result


def _buy_hold_universe(bars_by_key, symbols, split_date, last_date):
    rows = []
    for market, symbol, bars in symbols:
        period = [bar for bar in bars if split_date <= bar.date <= last_date]
        if len(period) < 2:
            continue
        amount = MARKET_CASH[market]
        quantity = int(amount // period[0].open)
        if quantity < 1:
            continue
        model = cost_model_for(market, symbol)
        buy = model.fill("buy", period[0].open, quantity)
        sale = model.fill("sell", period[-1].close, quantity)
        returns = (sale.cash_delta + buy.cash_delta) / amount * 100
        rows.append({"market": market, "symbol": symbol, "net_return_pct": round(returns, 6),
                     "start_date": period[0].date, "end_date": period[-1].date})
    values = [row["net_return_pct"] for row in rows]
    return {"count": len(rows), "average_net_return_pct": round(mean(values), 6) if values else 0.0,
            "by_market": {market: round(mean([row["net_return_pct"] for row in rows
                                               if row["market"] == market]), 6)
                          if any(row["market"] == market for row in rows) else 0.0
                          for market in ("TW", "US")}}


def _serialise_trade(trade: StudyTrade, group: str) -> dict:
    row = asdict(trade)
    row["group"] = group
    return row


def _write_trades(path: Path, rows: list[dict]) -> None:
    fields = ["group", "symbol", "market", "status", "signal_date", "entry_date", "entry_price",
              "exit_date", "exit_price", "quantity", "net_pnl", "net_pnl_pct", "fees",
              "exit_reason", "holding_days", "atr", "stop_distance_atr", "target_distance_atr", "closed"]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda row: (row["group"], row["signal_date"], row["market"], row["symbol"])))


def _fetch_histories(symbols, cache_dir, refresh):
    histories, excluded, vendor = {}, [], _throttled_vendor()
    for index, (market, symbol) in enumerate(symbols, 1):
        print(f"{index}/{len(symbols)} {symbol} 抓取中", flush=True)
        try:
            bars, source = fetch_symbol(market, symbol, cache_dir, vendor, refresh)
        except Exception as exc:
            bars, source = [], f"抓取失敗：{type(exc).__name__}"
        print(f"{index}/{len(symbols)} {symbol} {source} {len(bars)} 根", flush=True)
        if bars:
            histories[(market, symbol)] = bars
        else:
            excluded.append({"market": market, "symbol": symbol, "reason": source})
    return histories, excluded


def _split_dates(universe_rows):
    dates = _unique_dates({(market, symbol): bars for market, symbol, bars in universe_rows})
    split_index = int(len(dates) * 0.70)
    split = dates[split_index] if 0 < split_index < len(dates) else None
    train_end = dates[split_index - 1] if split else None
    return dates, train_end, split


def _select_parameters(histories, universe_rows, dates, train_end, split, output_dir):
    grid = []
    if split:
        for values in PARAM_GRID:
            trades = _training_trades(histories, universe_rows, _params(values), train_end, split)
            grid.append({"params": _params_json(values), **trade_statistics(trades)})
    eligible = [row for row in grid if row["trades"] >= 100]
    eligible.sort(key=lambda row: (-row["average_net_pnl_pct"], row["params"]["entry_buffer_atr"],
                                  row["params"]["stop_atr"], row["params"]["max_stop_atr"] is not None,
                                  row["params"]["support_mode"]))
    selected = eligible[0] if eligible else None
    record = _selected_record(selected)
    path = output_dir / "selected_params.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    values = tuple(record["params"].get(key) for key in
                   ("entry_buffer_atr", "stop_atr", "max_stop_atr", "support_mode")) if selected else None
    return grid, record, values


def _selected_record(row):
    keys = ("trades", "closed_trades", "average_net_pnl_pct", "win_rate_pct", "max_drawdown_pct")
    return {"status": "selected" if row else "no_eligible_parameter",
            "params": row["params"] if row else None,
            "selection_rule": "只依訓練期 universe ok 平均每筆淨損益排序，且成交至少 100 筆",
            "training": {key: row[key] for key in keys} if row else None}


def _initial_training(histories, universe_rows, dates, train_end, split):
    params = _params(INITIAL_PARAMS)
    fitted = _training_trades(histories, universe_rows, params, train_end, split) if split else ()
    trades, skips = _all_state_a(histories, universe_rows, params, None, train_end,
                                 training_split_date=split) if split else ((), {})
    return trade_statistics(fitted), trades, skips


def _empty_validation():
    return {"verdict": "FAIL", "verdict_reason": "訓練期沒有至少 100 筆成交的可入選參數",
            "all_statuses": trade_statistics(()), "by_status_market": {},
            "skipped_under_one_share": 0, "skipped_no_levels": 0, "valid_orders": 0,
            "filled_orders": 0, "unfilled_orders": 0, "pending_orders": 0, "fill_rates": {},
            "ok": trade_statistics(()), "ok_closed_only": trade_statistics(()), "ok_by_market": {},
            "random_control": {"average_net_pnl_pct": 0, "p05_pct": 0,
                               "p95_pct": 0, "minimum_trades": 0},
            "random_closed_only": {"average_net_pnl_pct": 0, "p05_pct": 0,
                                   "p95_pct": 0, "minimum_trades": 0},
            "bootstrap_95_ci_pct": None}


def _verdict(ok_stats, random_mean):
    conditions = (ok_stats["average_net_pnl_pct"] > 0,
                  ok_stats["average_net_pnl_pct"] > random_mean,
                  ok_stats["trades"] >= 50)
    labels = ("平均每筆淨損益大於零", "高於隨機進場平均", "成交至少 50 筆")
    failures = ("平均每筆淨損益未大於零", "未高於隨機進場平均", "成交少於 50 筆")
    return "PASS" if all(conditions) else "FAIL", "；".join(
        good if passed else bad for passed, good, bad in zip(conditions, labels, failures))


def _run_validation(histories, universe_rows, selected, split, last_date):
    if not selected or not split or not last_date:
        return (_empty_validation(), (), (),
                {"excluded_short_windows": 0, "status_counts": {}},
                {"count": 0, "average_net_return_pct": 0, "by_market": {"TW": 0, "US": 0}})
    params = _params(selected)
    trades, counts = _all_state_a(histories, universe_rows, params, split, last_date)
    ok = [trade for trade in trades if trade.status == "ok"]
    by_market = {}
    bars_by_key = {(market, symbol): bars for market, symbol, bars in universe_rows}
    models = {(market, symbol): cost_model_for(market, symbol)
              for market, symbol, _ in universe_rows}
    random_all = random_entry_control_detailed(
        bars_by_key, ok, models, MARKET_CASH, 200, SEED, 60, split, last_date)
    for market in ("TW", "US"):
        market_trades = [trade for trade in ok if trade.market == market]
        market_summary = _validation_trade_summaries(market_trades)
        market_random = random_entry_control_detailed(
            bars_by_key, market_trades, models, MARKET_CASH, 200, SEED, 60, split, last_date)
        by_market[market] = {"strategy": market_summary["all"],
                             "strategy_closed_only": market_summary["closed_only"],
                             "random_control": _random_payload(market_random["all"]),
                             "random_closed_only": _random_payload(market_random["closed_only"]),
                             "buy_hold_net_return_pct": 0.0}
    ok_summary = _validation_trade_summaries(ok)
    ok_stats = ok_summary["all"]
    verdict, reason = _verdict(ok_stats, random_all["all"]["average_net_pnl_pct"])
    validation = {"verdict": verdict, "verdict_reason": reason,
                  "all_statuses": trade_statistics(trades), "by_status_market": _by_status_market(trades),
                  **counts, "fill_rates": _fill_rates(ok_stats, counts),
                  "ok": ok_stats, "ok_closed_only": ok_summary["closed_only"],
                  "ok_by_market": by_market,
                  "bootstrap_95_ci_pct": cluster_bootstrap_ci(_month_return_rows(ok), SEED),
                  "random_control": _random_payload(random_all["all"], 200, SEED),
                  "random_closed_only": _random_payload(random_all["closed_only"], 200, SEED)}
    windows, b_summary = _simulate_b_rows(universe_rows, params, split, last_date)
    hold = _buy_hold_universe(histories, universe_rows, split, last_date)
    for market in ("TW", "US"):
        by_market[market]["buy_hold_net_return_pct"] = hold["by_market"].get(market, 0.0)
    validation["ok_by_market"] = by_market
    return validation, trades, windows, b_summary, hold


def _simulate_b_rows(rows, params, start_date=None, end_date=None):
    outcomes, excluded, status_counts = [], 0, {}
    for market, symbol, bars in rows:
        result = simulate_symbol_b_detailed(bars, symbol, market, params,
                                            cost_model_for(market, symbol), MARKET_CASH[market],
                                            start_date, end_date)
        outcomes.extend(result.comparisons)
        excluded += result.excluded_short_windows
        for status, count in (result.status_counts or {}).items():
            key = f"{market}/{status}"
            status_counts[key] = status_counts.get(key, 0) + count
    return tuple(outcomes), {"excluded_short_windows": excluded,
                             "status_counts": status_counts}


def _run_holdings(rows, selected):
    if not selected:
        return (), {}, (), {"excluded_short_windows": 0, "status_counts": {}}
    params = _params(selected)
    trades, skips = _all_state_a({}, rows, params)
    windows, summary = _simulate_b_rows(rows, params)
    return trades, skips, windows, summary


def _results_payload(histories, universe_rows, holdings_rows, excluded, data_quality, dates,
                     split, grid, selected, initial, validation, trades, windows,
                     b_summary, buy_hold, initial_all, initial_skips, holdings):
    start, end = (dates[0], dates[-1]) if dates else (None, None)
    return {
        "method": "price-level-study-phase-0-v1",
        "data_source": "YahooKlineVendor adjusted daily bars", "excluded": excluded,
        "data_quality": data_quality,
        "universe_fixed_counts": {market: len(symbols) for market, symbols in UNIVERSE.items()},
        "data_range": {"universe_start": start, "universe_end": end, "split_date": split,
                       "unique_dates": len(dates), "universe_symbols_loaded": len(universe_rows),
                       "holdings_symbols_loaded": len(holdings_rows)},
        "selected_params": selected, "universe": {
            "training_grid": grid, "initial_training": initial,
            "initial_training_by_status_market": _by_status_market(initial_all),
            "initial_training_skips": initial_skips, "validation": validation,
            "buy_hold": buy_hold, "exit_comparison": _comparison_statistics(windows),
            "exit_summary": b_summary, "exit_windows": [asdict(item) for item in windows]},
        "holdings": _holdings_payload(holdings_rows, holdings),
        "execution": {"grid_combinations": len(PARAM_GRID),
                      "validation_parameter_runs": 1 if selected["status"] == "selected" else 0,
                      "bootstrap_seed": SEED, "bootstrap_repetitions": 2000,
                      "random_seed": SEED, "random_repetitions": 200},
    }


def _holdings_payload(rows, results):
    trades, skips, windows, b_summary = results
    return {"count": len(rows),
            "date_range": {"start": min((bars[0].date for _, _, bars in rows), default=None),
                           "end": max((bars[-1].date for _, _, bars in rows), default=None)},
            "a_all_statuses": trade_statistics(trades), "a_by_status_market": _by_status_market(trades),
            "a_skips": skips, "b_by_status_market": _comparison_statistics(windows),
            "b_summary": b_summary, "b_windows": [asdict(item) for item in windows]}


def _write_outputs(output_dir, results, universe_trades, holding_trades):
    (output_dir / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    rows = [_serialise_trade(trade, "universe_validation") for trade in universe_trades]
    rows.extend(_serialise_trade(trade, "holdings") for trade in holding_trades)
    _write_trades(output_dir / "trades.csv", rows)
    (output_dir / "report.md").write_text(_report_markdown(results), encoding="utf-8")


def _filter_universe_by_quality(histories, universe, holdings, excluded):
    quality_rows, rejected = [], set()
    universe_keys, holding_keys = set(universe), set(holdings)
    for (market, symbol), bars in sorted(histories.items()):
        ipo_first_five = _history_starts_with_listing(bars)
        quality = check_data_quality(bars, market, ipo_first_five)
        quality_rows.append({"market": market, "symbol": symbol,
                             "start_date": bars[0].date, "end_date": bars[-1].date,
                             "bar_count": len(bars),
                             "zero_volume_days": sum(bar.volume == 0 for bar in bars),
                             "large_moves": quality["large_moves"],
                             "ipo_first_five_exempted": ipo_first_five,
                             "holding": (market, symbol) in holding_keys})
        if (market, symbol) not in universe_keys:
            continue
        reason = None
        if len(bars) < 750:
            reason = f"日 K 僅 {len(bars)} 根，少於 750 根"
        elif quality["exclude"]:
            moves = ", ".join(f"{item['date']} {item['change_pct']:+.2f}%"
                               for item in quality["large_moves"])
            reason = f"台股單日收盤變動超過 25%：{moves}"
        if reason:
            rejected.add((market, symbol))
            excluded.append({"market": market, "symbol": symbol, "reason": reason})
    kept = [item for item in universe if item not in rejected]
    return kept, quality_rows


def _write_universe_failure(output_dir, counts, excluded, quality_rows):
    payload = {"status": "stopped_insufficient_universe", "counts": counts,
               "excluded": excluded, "data_quality": quality_rows}
    (output_dir / "results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lines = ["# 持股價位公式回測報告", "", "## 停止原因", "",
             f"排除後台股 {counts.get('TW', 0)} 檔（至少 50）、美股 {counts.get('US', 0)} 檔（至少 20）。",
             "依任務規則停止，未補充標的，亦未計算績效。", "", "## 排除清單", ""]
    lines.extend(f"- {item['market']} {item['symbol']}：{item['reason']}" for item in excluded)
    (output_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(args) -> dict:
    """執行抓取、訓練選參數、單次驗證及報告輸出。"""
    output_dir = args.output.resolve()
    if output_dir.is_relative_to(REPO_ROOT):
        raise ValueError("輸出目錄必須位於 repo 外部")
    output_dir.mkdir(parents=True, exist_ok=True)
    holdings = parse_holdings(args.holdings)
    universe = [(market, symbol) for market, items in UNIVERSE.items()
                for symbol in items if (market, symbol) not in set(holdings)]
    holding_list = list(holdings)
    histories, excluded = _fetch_histories(sorted(set(universe + holding_list)),
                                           output_dir / "cache", args.refresh)
    universe, quality_rows = _filter_universe_by_quality(histories, universe, holding_list, excluded)
    counts = {market: sum(m == market and (m, s) in histories for m, s in universe)
              for market in ("TW", "US")}
    try:
        ensure_minimum_universe(counts)
    except ValueError:
        _write_universe_failure(output_dir, counts, excluded, quality_rows)
        raise
    universe_rows = [(m, s, histories[(m, s)]) for m, s in universe if (m, s) in histories]
    holding_rows = [(m, s, histories[(m, s)]) for m, s in holding_list if (m, s) in histories]
    dates, train_end, split = _split_dates(universe_rows)
    grid, selected, values = _select_parameters(histories, universe_rows, dates, train_end, split, output_dir)
    initial, initial_all, initial_skips = _initial_training(histories, universe_rows, dates, train_end, split)
    validation, trades, windows, b_summary, buy_hold = _run_validation(
        histories, universe_rows, values, split, dates[-1] if dates else None)
    holding_trades, holding_skips, holding_windows, holding_b_summary = _run_holdings(holding_rows, values)
    results = _results_payload(histories, universe_rows, holding_rows, excluded, quality_rows,
                               dates, split, grid, selected, initial, validation, trades, windows,
                               b_summary, buy_hold, initial_all, initial_skips,
                               (holding_trades, holding_skips, holding_windows, holding_b_summary))
    _write_outputs(output_dir, results, trades, holding_trades)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="持股價位公式階段 0 回測")
    parser.add_argument("--holdings", type=Path, required=True, help="repo 外持股代號檔")
    parser.add_argument("--output", type=Path, default=Path.home() / "panwatch-backtest" / "price-levels")
    parser.add_argument("--refresh", action="store_true", help="忽略本機快取並重新抓取 Yahoo 日 K")
    args = parser.parse_args()
    result = run(args)
    print(f"完成：{args.output}；結論 {result['universe']['validation']['verdict']}", flush=True)


if __name__ == "__main__":
    main()
