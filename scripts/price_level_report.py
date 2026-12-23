"""回測 Markdown 報告組裝。"""

from statistics import mean

INITIAL_PARAMS = (0.5, 1.0, None, "nearest")

def _params_json(values):
    return {"entry_buffer_atr": values[0], "stop_atr": values[1],
            "max_stop_atr": values[2], "support_mode": values[3]}


def _money_line(stats: dict) -> str:
    return (f"{stats['trades']} 筆（已平倉 {stats['closed_trades']}、期末未平倉 {stats['open_trades']}，"
            f"未平倉股數 {stats['open_quantity']}）；平均淨損益 {stats['average_net_pnl_pct']:.3f}%；"
            f"勝率 {stats['win_rate_pct']:.1f}%；累加最大回撤 {stats['max_drawdown_pct']:.2f} 個百分點；"
            f"單筆最大虧損 {stats['largest_loss_pct']:.3f}%")


def _report_conclusion(data):
    lines = ["# 持股價位公式回測報告", "", "## 結論", ""]
    validation = data["universe"]["validation"]
    if validation["verdict"] == "PASS":
        lines.append(f"- 模擬 A 通過：驗證期可使用「建議買進」字樣。{validation['verdict_reason']}")
    else:
        lines.append(f"- 模擬 A 未通過：只能顯示「支撐／壓力參考」，不可使用「建議買進」。{validation['verdict_reason']}")
    ci = validation.get("bootstrap_95_ci_pct")
    if ci and ci[0] <= 0 <= ci[1]:
        lines.append(f"- 月份群集 bootstrap 95% 區間 {ci[0]:.3f}% 至 {ci[1]:.3f}%，**統計上不確定**。")
    b = data["universe"]["exit_comparison"]
    b_ret = _mean_key(b, "strategy_return_pct")
    b_hold = _mean_key(b, "hold_return_pct")
    b_dd = _mean_key(b, "strategy_max_drawdown_pct")
    h_dd = _mean_key(b, "hold_max_drawdown_pct")
    if sum(item["count"] for item in b.values()) == 0:
        lines.append("- 模擬 B 沒有完整 60 日視窗，無法判定賣出規則，不可使用「建議賣出」。")
    else:
        return_better, dd_better = b_ret > b_hold, b_dd < h_dd
        verdict = "可作為「建議賣出」依據" if return_better and dd_better else "不足以支持「建議賣出」字樣"
        lines.append(f"- 模擬 B：出場規則平均報酬 {b_ret:.3f}%（持有 {b_hold:.3f}%）、"
                     f"最大回撤 {b_dd:.2f}%（持有 {h_dd:.2f}%）；{verdict}。")
    a_avg = validation.get("ok", {}).get("average_net_pnl_pct", 0)
    buy_hold = data["universe"].get("buy_hold", {})
    if buy_hold.get("count", 0):
        hold_avg = buy_hold["average_net_return_pct"]
        lines.append(f"- 買進持有在整段驗證期平均淨報酬 {hold_avg:.3f}%；A 策略每筆平均 {a_avg:.3f}%。"
                     "兩者持有期間不同，百分比不能直接比較；結果未證明 A 優於買進持有。")
    return lines


def _mean_key(groups, key):
    rows = [row[key] for row in groups.values() if row["count"]]
    return mean(rows) if rows else 0.0


def _exit_conclusion(key, row):
    ret = "變好" if row["strategy_return_pct"] > row["hold_return_pct"] else "變差"
    dd = "變好" if row["strategy_max_drawdown_pct"] < row["hold_max_drawdown_pct"] else "變差"
    return f"- 已持有規則 {key}：報酬{ret}、最大回撤{dd}。"


def _report_scope(data):
    lines = ["", "## 資料範圍與排除清單", "",
             "- 來源：YahooKlineVendor 還原權息日 K；最多請求五年，只用決策日前已完成 K 線。",
             f"- Universe 固定清單原始台股 {data['universe_fixed_counts']['TW']} 檔（含 ETF）、美股 {data['universe_fixed_counts']['US']} 檔；先排除持股檔重複代號。",
             f"- 持股組 {data['holdings']['count']} 檔，只套用 universe 選出的參數，不參與選參數或通過判定。",
             f"- Universe 日期：{data['data_range']['universe_start'] or '無資料'} 至 {data['data_range']['universe_end'] or '無資料'}；切點 {data['data_range']['split_date'] or '無法切分'}。",
             f"- 排除清單：{len(data['excluded'])} 檔。"]
    details = [f"  - {item['market']} {item['symbol']}：{item['reason']}" for item in data["excluded"]]
    lines.extend(details or ["  - 無排除項目。"])
    lines += [
             f"- 資料品質明細：results.json 記錄 {len(data['data_quality'])} 檔的起訖日、日 K 根數、零成交量天數與異常跳動。"]
    lines.append("- 上市首五個交易日依 Yahoo 五年查詢起點與首根 K 線推定，該判斷也逐檔記於 results.json。")
    rows = data["data_quality"]
    for market in ("TW", "US"):
        for holding, label in ((False, "Universe"), (True, "持股")):
            group = [row for row in rows if row["market"] == market and row["holding"] == holding]
            if not group:
                continue
            starts = [row["start_date"] for row in group if row["start_date"]]
            ends = [row["end_date"] for row in group if row["end_date"]]
            counts = [row["bar_count"] for row in group]
            zero_days = sum(row["zero_volume_days"] for row in group)
            short = sum(count < 750 for count in counts)
            lines.append(f"  - {market} {label}：{len(group)} 檔，起訖 {min(starts)} 至 {max(ends)}，"
                         f"根數 {min(counts)}–{max(counts)}（合計 {sum(counts):,}），"
                         f"零成交量 {zero_days:,} 天；少於 750 根 {short} 檔。")
    us_moves = [(row["symbol"], move) for row in rows if row["market"] == "US"
                for move in row["large_moves"]]
    lines.append("- 美股單日收盤變動超過 40%（列示、不排除）：" +
                 ("；".join(f"{symbol} {move['date']} {move['change_pct']:+.2f}%"
                           for symbol, move in us_moves) or "無。"))
    lines.append("- Universe 少於 750 根已排除；持股不設根數下限，較短歷史仍保留並逐檔列出根數。")
    return lines


def _report_selection(data):
    lines = ["", "## 訓練期參數選擇", "", "| 標記 | 緩衝 ATR | 停損 ATR | 停損上限 ATR | 支撐模式 | 成交 | 平均淨損益 |",
             "|---|---:|---:|---:|---|---:|---:|"]
    selected = data["selected_params"]
    selected_params = selected.get("params") if selected.get("status") == "selected" else None
    for row in data["universe"]["training_grid"]:
        params = row["params"]
        tags = []
        if params == selected_params:
            tags.append("入選")
        if params == _params_json(INITIAL_PARAMS):
            tags.append("規格初始值")
        lines.append(f"| {'、'.join(tags) or '—'} | {params['entry_buffer_atr']} | {params['stop_atr']} | "
                     f"{params['max_stop_atr'] if params['max_stop_atr'] is not None else '無'} | "
                     f"{params['support_mode']} | {row['trades']} | {row['average_net_pnl_pct']:.3f}% |")
    if selected_params is None:
        lines += ["", "沒有達到訓練期至少 100 筆成交的候選組，驗證期不執行策略參數。"]
    initial = _money_line(data["universe"]["initial_training"])
    lines += ["", f"規格初始值（0.5、1、無、nearest）訓練期 ok：{initial}。"]
    return lines


def _report_a(data):
    lines = ["", "## 模擬 A：Universe 新買進", "", "### 驗證期入選參數", "",
             "| 市場／狀態 | 交易 | 已平倉 | 未平倉股數 | 平均淨損益 | 勝率 | 最大回撤 |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for key, row in data["universe"]["validation"].get("by_status_market", {}).items():
        lines.append(f"| {key} | {row['trades']} | {row['closed_trades']} | {row['open_quantity']} | {row['average_net_pnl_pct']:.3f}% | {row['win_rate_pct']:.1f}% | {row['max_drawdown_pct']:.2f}% |")
    lines.extend(_ok_market_comparison(data["universe"]["validation"].get("ok_by_market", {})))
    lines.extend(_validation_outcome_table(data["universe"]["validation"]))
    val = data["universe"]["validation"]
    lines.extend(_validation_notes(data, val))
    return lines


def _validation_outcome_table(validation):
    lines = ["", "### 成交率與出場原因：依市場／狀態", "",
             "| 市場／狀態 | 成交／有效掛單 | 成交率 | 先碰目標 | 先碰停損 | 到期 | 未平倉 |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for key, stats in validation.get("by_status_market", {}).items():
        rate = validation.get("fill_rates", {}).get(key, {})
        exits = stats["exit_reason_pct"]
        lines.append(f"| {key} | {rate.get('filled_orders', 0)}/{rate.get('valid_orders', 0)} | "
                     f"{rate.get('fill_rate_pct', 0):.1f}% | {exits['target']:.1f}% | "
                     f"{exits['stop_loss']:.1f}% | {exits['expire']:.1f}% | {exits['open']:.1f}% |")
    return lines


def _ok_market_comparison(groups):
    lines = ["", "### 驗證期 ok：依市場比較", "",
             "| 市場 | 策略含未平倉 | 策略只含已平倉 | 隨機含未平倉 | 隨機只含已平倉 | 買進持有淨報酬 |",
             "|---|---:|---:|---:|---:|---:|"]
    for market in ("TW", "US"):
        row = groups.get(market)
        if not row:
            lines.append(f"| {market} | 無資料 | 無資料 | 無資料 | 無資料 | 無資料 |")
            continue
        random_row = row["random_control"]
        random_closed = row["random_closed_only"]
        lines.append(f"| {market} | {row['strategy']['average_net_pnl_pct']:.3f}% | "
                     f"{row['strategy_closed_only']['average_net_pnl_pct']:.3f}% | "
                     f"{random_row['average_net_pnl_pct']:.3f}% "
                     f"（{random_row['p05_pct']:.3f}% 至 {random_row['p95_pct']:.3f}%） | "
                     f"{random_closed['average_net_pnl_pct']:.3f}% | "
                     f"{row['buy_hold_net_return_pct']:.3f}% |")
    return lines


def _validation_notes(data, val):
    rates = "；".join(f"{key} {row['filled_orders']}/{row['valid_orders']}（{row['fill_rate_pct']:.1f}%）"
                     for key, row in val.get("fill_rates", {}).items())
    ok = val["ok"]
    ok_closed = val["ok_closed_only"]
    exit_pct = ok["exit_reason_pct"]
    random_closed = val["random_closed_only"]
    return ["", f"- 全狀態（僅參考）：{_money_line(val['all_statuses'])}。略過不足一股 {val['skipped_under_one_share']} 次；"
            f"無支撐／無買進價位 {val['skipped_no_levels']} 次；有效掛單 {val['valid_orders']}；"
            f"未成交 {val['unfilled_orders']}；期末有效掛單 {val['pending_orders']}。",
            f"- 成交率（成交數／有效掛單數）：{rates or '無有效掛單'}。",
            f"- ok 策略含未平倉：{_money_line(ok)}；只含已平倉：{_money_line(ok_closed)}。",
            f"- ok 出場比例：先碰目標 {exit_pct['target']:.1f}%、先碰停損 {exit_pct['stop_loss']:.1f}%、"
            f"到期 {exit_pct['expire']:.1f}%、期末未平倉 {exit_pct['open']:.1f}%。",
            f"- 隨機進場（200 次）含未平倉：平均 {val['random_control']['average_net_pnl_pct']:.3f}%，"
            f"5–95 百分位 {val['random_control']['p05_pct']:.3f}% 至 {val['random_control']['p95_pct']:.3f}%；"
            f"只含已平倉平均 {random_closed['average_net_pnl_pct']:.3f}%（最少 {random_closed['minimum_trades']} 筆）。",
            f"- 同期間買進持有平均淨報酬 {data['universe']['buy_hold']['average_net_return_pct']:.3f}%（{data['universe']['buy_hold']['count']} 檔）。"]


def _report_exit_table(title, comparisons):
    lines = ["", title, "", "| 市場／狀態 | 視窗 | 出場規則報酬 | 一直持有報酬 | 出場最大回撤 | 持有最大回撤 |",
             "|---|---:|---:|---:|---:|---:|"]
    for key, row in comparisons.items():
        lines.append(f"| {key} | {row['count']} | {row['strategy_return_pct']:.3f}% | {row['hold_return_pct']:.3f}% | {row['strategy_max_drawdown_pct']:.2f}% | {row['hold_max_drawdown_pct']:.2f}% |")
    return lines


def _report_b_exclusions(summary, title="模擬 B 視窗摘要"):
    lines = ["", f"### {title}", "",
             f"不足 60 個交易日而排除：{summary.get('excluded_short_windows', 0)} 個視窗。",
             "no_support、invalid_levels 有目標價時只依目標一出場；沒有停損價時不模擬停損。",
             "各市場狀態的訊號數（含因視窗不足而排除者）："]
    for key, count in sorted(summary.get("status_counts", {}).items()):
        lines.append(f"- {key}：{count} 個訊號。")
    return lines


def _report_holdings(data):
    lines = ["", "## 持股組（獨立報告，不參與選參數）", "", "### 模擬 A", "",
             "| 市場／狀態 | 交易 | 已平倉 | 未平倉股數 | 平均淨損益 | 最大回撤 |",
             "|---|---:|---:|---:|---:|---:|"]
    for key, row in data["holdings"]["a_by_status_market"].items():
        lines.append(f"| {key} | {row['trades']} | {row['closed_trades']} | {row['open_quantity']} | {row['average_net_pnl_pct']:.3f}% | {row['max_drawdown_pct']:.2f}% |")
    skips = data["holdings"]["a_skips"]
    lines.append(f"持股組略過：不足一股 {skips.get('skipped_under_one_share', 0)} 次、"
                 f"沒有支撐／買進價位 {skips.get('skipped_no_levels', 0)} 次。")
    lines += _report_b_summary_rows(data["holdings"]["b_by_status_market"])
    lines += _report_b_exclusions(data["holdings"]["b_summary"], "持股組模擬 B 視窗摘要")
    return lines


def _report_b_summary_rows(comparisons):
    return _report_exit_table("### 模擬 B：出場規則與一直持有", comparisons)


def _report_limits():
    return ["", "## 成本、成交與限制", "",
            "- 台股 CostModel：手續費雙邊 0.1425%、最低 20 元；個股賣出稅 0.3%、ETF 0.1%；無過戶費。美股手續費與稅為 0。兩市場滑價 5bps。",
            "- 限價買進以低開時開盤價、否則限價為觀察成交價；5bps 買進滑價若超過限價則封頂，限價單不會越過限價。賣出完整套用 5bps。",
            "- 固定名目金額台股 NT$100,000、美股 US$3,000，允許零股；不足一股與無價位略過分開計數。",
            "- 目前存續標的清單有倖存者偏差；還原權息價可能改變歷史價格尺度，實際流動性、成交量及掛單排隊未建模。",
            "- 無資料或欄位無效者列入排除清單，不拼接其他來源；當日 K 一律排除。",
            "- 模擬 A 每筆以固定名目金額為分母，依出場日累加淨損益百分比；回撤是累計曲線從先前高點下降的單筆名目百分點，不複利；另列單筆最大虧損。",
            "- 期末未平倉策略與隨機交易均以最後收盤估值並扣賣出成本；成交門檻按成交筆數計。",
            "- 月份群集 bootstrap 及標的共振、樣本內參數篩選會影響區間解讀。36 組只算訓練期，驗證期只計算一次入選參數。", ""]


def _report_markdown(data):
    sections = [_report_conclusion(data), _report_scope(data), _report_selection(data),
                _report_a(data), _report_exit_table("## 模擬 B：Universe 已持有者出場",
                                                    data["universe"]["exit_comparison"]),
                _report_b_exclusions(data["universe"]["exit_summary"], "Universe 模擬 B 視窗摘要"),
                _report_holdings(data), _report_limits()]
    return "\n".join(line for section in sections for line in section)


