"""对象式入口:注入 ConfigProvider(+可选 MetricsSink),对外提供 quotes()/health()。"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

from marketdata.cache import TTLCache
from marketdata.defaults import InMemoryMetricsSink
from marketdata.engine import Engine
from marketdata.gap_fill import fill_missing_days, missing_days
from marketdata.http import record_error
from marketdata.ports import ConfigProvider, MetricsSink, SourceConfig
from marketdata.registry import build_vendors
from marketdata.symbol import Symbol
from marketdata.types import (
    CapitalFlow,
    DividendItem,
    DragonTigerItem,
    EventItem,
    FlashNews,
    Fundamentals,
    HotBoard,
    HotStock,
    MarginItem,
    NewsArticle,
    NorthboundItem,
    Quote,
    Request,
    ShareholderItem,
)
from marketdata.vendors.discovery import DiscoveryVendor
from marketdata.vendors.finmind import fetch_ex_ratios
from marketdata.vendors.news import EastmoneyStockNewsVendor
from marketdata.vendors.base import ShareholdersVendor

# 指数 secid(东财):指数与个股 secid 前缀规则不同,必须显式映射,否则按个股规则会取错标的。
# 美股指数东财K线不支持,未列入 → index_klines 返回空,fail-soft。
INDEX_SECID: dict[str, str] = {
    "000300": "1.000300",   # 沪深300
    "000001": "1.000001",   # 上证指数
    "399001": "0.399001",   # 深证成指
    "399006": "0.399006",   # 创业板指
    "HSI": "100.HSI",       # 恒生指数
}

# 指数的原始腾讯符号(index_klines 的腾讯兜底路径;美股指数东财无 secid,只能走这里,
# 腾讯对美股指数只返最近几根,短但可用)。
INDEX_TENCENT: dict[str, str] = {
    "000001": "sh000001",   # 上证指数
    "399001": "sz399001",   # 深证成指
    "399006": "sz399006",   # 创业板指
    "000300": "sh000300",   # 沪深300
    "HSI": "hkHSI",         # 恒生指数
    "IXIC": "usIXIC",       # 纳斯达克
    "DJI": "usDJI",         # 道琼斯
    "INX": "usINX",         # 标普500
}
# Yahoo 只有加权指数(^TWII);柜买指数没有对应代码(实测 ^TWOII 等均 404),
# 柜买指数仅提供 tw_index_quotes() 的实时报价,不提供日K
INDEX_YAHOO: dict[str, str] = {"TWII": "^TWII"}
_TW_INDEX_ORDER = ("TWII", "TPEX")

logger = logging.getLogger(__name__)
_GAP_CACHE_TTL_S = 3600.0
# 會檢查並補缺日的市場,「今天」依當地時區判斷
_GAP_TIMEZONES = {"TW": "Asia/Taipei", "US": "America/New_York"}
# 幾檔在備援來源也都沒有同一天,就當作日曆沒列到的臨時休市(如颱風)
_CLOSED_DAY_SYMBOLS = 2


class MarketData:
    def __init__(self, config: ConfigProvider, metrics: MetricsSink | None = None,
                 trading_day: Callable[[str, date], bool] | None = None):
        """trading_day(market, day):確定開市才回 True;未提供則不檢查日 K 缺日。"""
        self.config = config
        self._trading_day = trading_day
        # 補缺日用的備援 K 棒:(市場, 代碼) -> (取得時間, 查過的缺日, K 棒)
        self._gap_cache: dict[tuple[str, str], tuple[float, frozenset[str], list]] = {}
        # (市場, 日期) -> 備援來源也確認沒有這天的代碼
        self._absent_days: dict[tuple[str, str], set[str]] = {}
        self._ex_ratio_cache: dict[str, tuple[float, dict[str, float]]] = {}
        self.metrics = metrics or InMemoryMetricsSink()
        self._quote_engine = Engine(
            datatype="quote",
            vendors=build_vendors("quote"),
            config=config,
            metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=5.0),
            default_ttl=5.0,
            fill_missing=True,
        )
        self._kline_engine = Engine(
            datatype="kline",
            vendors=build_vendors("kline"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=0.0), default_ttl=0.0,
        )
        self._capital_flow_engine = Engine(
            datatype="capital_flow",
            vendors=build_vendors("capital_flow"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=0.0), default_ttl=0.0,
        )
        self._events_engine = Engine(
            datatype="events",
            vendors=build_vendors("events"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=0.0), default_ttl=0.0,
        )
        # flash_news(快讯 7×24)是市场级(symbols 恒空),但仍走 Engine 做主备/缓存/健康度,
        # 与 discovery(不进 Engine)的区别是:flash_news 有多源竞争、需要统一 TTL 缓存。
        self._flash_news_engine = Engine(
            datatype="flash_news",
            vendors=build_vendors("flash_news"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=30.0), default_ttl=30.0,
        )
        # discovery(东财热门榜)是市场级、单源、非 symbol 模型,不进 Engine/不进 DataSource
        # taxonomy —— md 直接委托给 DiscoveryVendor。
        self._discovery = DiscoveryVendor()
        # news(新闻资讯)是聚合语义(并发查所有已启用源、结果合并去重),非失败转移
        # (找到一个就停),硬套 Engine 的主备模型是设计错配,故不进 Engine —— 只借 registry
        # 的 build_vendors 复用 vendor 实例,合并/去重/排序/since 过滤逻辑在 news() 里自己做。
        self._news_vendors = build_vendors("news")
        self._fundamentals_engine = Engine(
            datatype="fundamentals",
            vendors=build_vendors("fundamentals"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=300.0), default_ttl=300.0,
        )
        # 龙虎榜/融资融券/股东户数/分红:市场/资金面,均走东财 datacenter 同构接口,
        # 更新频率低(日频/期频),沿用 fundamentals 同款 300s TTL。
        self._dragon_tiger_engine = Engine(
            datatype="dragon_tiger",
            vendors=build_vendors("dragon_tiger"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=300.0), default_ttl=300.0,
        )
        self._margin_engine = Engine(
            datatype="margin",
            vendors=build_vendors("margin"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=300.0), default_ttl=300.0,
        )
        self._shareholders_engine = Engine(
            datatype="shareholders",
            vendors=build_vendors("shareholders"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=300.0), default_ttl=300.0,
        )
        self._dividend_engine = Engine(
            datatype="dividend",
            vendors=build_vendors("dividend"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=300.0), default_ttl=300.0,
        )
        # 北向资金(同花顺 hexin 当日分钟累计净买入):市场级、单源,更新频率为分钟级
        # 但当日累计值短期内变化不大,沿用 flash_news 同款 60s TTL(比 300s 更贴合"盘中递增")。
        self._northbound_engine = Engine(
            datatype="northbound",
            vendors=build_vendors("northbound"),
            config=config, metrics=self.metrics,
            cache=TTLCache(default_ttl_sec=60.0), default_ttl=60.0,
        )

    def klines(self, symbol: str, *, market: str, days: int = 120, min_count: int = 1) -> list:
        """按 priority 主备取日K(不足则试下一个,全不足取最长)。返回 list[Bar]。
        不在包内缓存(cache_ttl_sec=0);宿主自行缓存。"""
        bars, _ = self.klines_with_vendor(symbol, market=market, days=days, min_count=min_count)
        return bars

    def klines_with_vendor(self, symbol: str, *, market: str, days: int = 120, min_count: int = 1) -> tuple[list, str]:
        req = Request(symbols=(symbol,), market=market, timeframe="day", limit=days,
                      extra=(("days", days),))
        resp = self._kline_engine.fetch(req, min_count=min_count, cache_ttl_sec=0)
        bars = resp.data or []
        code = str(market).upper()
        if bars and code in _GAP_TIMEZONES and self._trading_day is not None:
            try:
                bars = self._fill_gaps(symbol, code, bars, days, resp.vendor)
            except Exception as exc:
                logger.warning("[marketdata/kline] %s 補缺日失敗,沿用原資料: %s", symbol, exc)
        return bars, resp.vendor

    def absent_days(self, symbol: str, market: str) -> set[str]:
        """已確認本來就沒有 K 棒的日期:這檔停牌,或多檔都沒有的臨時休市。"""
        code = str(market).upper()
        return {day for (mkt, day), symbols in list(self._absent_days.items())
                if mkt == code and (symbol in symbols or len(symbols) >= _CLOSED_DAY_SYMBOLS)}

    def _fill_gaps(self, symbol: str, market: str, bars: list, days: int, vendor: str) -> list:
        """主來源漏掉的交易日改由其他來源補;補不到就保留原資料並記錄。"""
        today = datetime.now(ZoneInfo(_GAP_TIMEZONES[market])).date()
        gaps = [
            day for day in missing_days(bars, lambda day: self._trading_day(market, day), today)
            if len(self._absent_days.get((market, day), ())) < _CLOSED_DAY_SYMBOLS
        ]
        if not gaps:
            return bars
        previous = self._gap_cache.get((market, symbol))
        reference = self._gap_reference(symbol, market, frozenset(gaps), days, vendor)
        filled, added = fill_missing_days(bars, reference, gaps, today)
        if market == "TW" and {bar.date for bar in reference} & (set(gaps) - set(added)):  # 有資料卻補不了,多半是缺口內除權息
            filled, added = fill_missing_days(bars, reference, gaps, today, self._ex_ratios(symbol, days))
        if self._gap_cache.get((market, symbol)) is not previous:  # 只在重新查來源時記錄,避免洗版
            logger.log(
                logging.INFO if len(added) == len(gaps) else logging.WARNING,
                "[marketdata/kline] %s 來源 %s 缺交易日 %s,已補 %s", symbol, vendor, gaps, added,
            )
        return filled[-days:] if days > 0 else filled

    def _ex_ratios(self, symbol: str, days: int) -> dict[str, float]:
        """除權息比例,沿用 FinMind 日 K 來源的設定;停用或失敗時回空,快取以免反覆打外部。"""
        cached = self._ex_ratio_cache.get(symbol)
        if cached and time.monotonic() - cached[0] < _GAP_CACHE_TTL_S:
            return cached[1]
        source = next((s for s in self.config.sources_for("kline", "TW")
                       if s.enabled and s.vendor == "finmind"), None)
        ratios: dict[str, float] = {}
        if source:
            try:
                ratios = fetch_ex_ratios(Symbol.parse(symbol, "TW"), {**(source.config or {}), "days": days})
            except Exception as exc:
                logger.warning("[marketdata/kline] %s 查除權息失敗: %s", symbol, exc)
        self._ex_ratio_cache[symbol] = (time.monotonic(), ratios)
        return ratios

    def _gap_reference(self, symbol: str, market: str, gaps: frozenset[str], days: int, used: str) -> list:
        """依優先級找含有缺日的來源。已收盤的 K 棒不會變,快取以免盤中反覆打外部。"""
        cached = self._gap_cache.get((market, symbol))
        if cached and gaps <= cached[1] and time.monotonic() - cached[0] < _GAP_CACHE_TTL_S:
            return cached[2]
        best: list = []
        best_hits = 0
        found: set[str] = set()
        absent: set[str] = set()
        for source in sorted(self.config.sources_for("kline", market), key=lambda s: s.priority):
            candidate = self._kline_engine.vendors.get(source.vendor)
            if (not source.enabled or source.vendor == used or candidate is None
                    or (candidate.supports_markets and market not in candidate.supports_markets)):
                continue
            try:
                rows = candidate.fetch([Symbol.parse(symbol, market)], {**(source.config or {}), "days": days})
            except Exception as exc:
                logger.warning("[marketdata/kline] %s 補缺日來源 %s 失敗: %s", symbol, source.vendor, exc)
                continue
            have = {bar.date for bar in rows or []}
            hits = len(gaps & have)
            found |= gaps & have
            if have:  # 前後都有資料、偏偏沒有這天,才算備援來源確認沒有
                absent |= {day for day in gaps - have if min(have) < day < max(have)}
            if hits > best_hits:
                best, best_hits = [replace(row, source=source.vendor) for row in rows], hits
            if hits == len(gaps):
                break
        for day in absent - found:
            self._absent_days.setdefault((market, day), set()).add(symbol)
        self._gap_cache[(market, symbol)] = (time.monotonic(), gaps, best)
        return best

    def intraday_klines(self, symbol: str, *, market: str, interval: str = "30m") -> list:
        """台股优先使用已启用的元大分 K，其余情况走 Yahoo 近 60 天分线数据。"""
        from marketdata.vendors.kline import (
            _YAHOO_CHART_URL,
            _TW_SUFFIX_HINT,
            market_get,
        )
        from marketdata.types import Bar

        market = str(market).upper()
        if market == "CN":
            return []
        if market == "TW":
            from marketdata.vendors.yuanta import YuantaKlineVendor
            from marketdata.vendors.yuantadata import YuantaDataKlineVendor

            intraday_vendors = {
                "yuantadata": YuantaDataKlineVendor,
                "yuanta": YuantaKlineVendor,
            }

            for source in self.config.sources_for("kline", "TW"):
                vendor_class = intraday_vendors.get(source.vendor)
                if not source.enabled or vendor_class is None or not (source.config or {}).get("intraday"):
                    continue
                try:
                    bars = vendor_class().fetch_intraday(symbol, interval, source.config or {})
                    if bars:
                        return bars
                except Exception as exc:
                    logger.warning("[marketdata/intraday] vendor=%s raised: %s", source.vendor, exc)
        suffixes = [""]
        if market == "TW":
            hint = _TW_SUFFIX_HINT.get(symbol)
            suffixes = [hint] if hint else []
            suffixes.extend(x for x in (".TW", ".TWO") if x not in suffixes)
        elif market == "HK":
            suffixes = [f"{int(symbol):04d}.HK" if symbol.isdigit() else f"{symbol}.HK"]
        tz_name = {
            "TW": "Asia/Taipei",
            "HK": "Asia/Hong_Kong",
            "US": "America/New_York",
        }[market]
        for suffix in suffixes:
            ysym = f"{symbol}{suffix}" if market == "TW" else (suffix or symbol)
            payload = market_get(
                _YAHOO_CHART_URL.format(sym=ysym),
                host_key="query2.finance.yahoo.com",
                # Yahoo 的 1 分鐘資料最多只給約 7 天，要 60 天會回 422
                params={"interval": interval, "range": "7d" if interval == "1m" else "60d"},
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
                timeout=10,
                retries=1,
                parse="json",
                log_label="Yahoo 分钟K线",
                symbol=ysym,
            )
            try:
                item = payload["chart"]["result"][0]
                timestamps = item.get("timestamp") or []
                quote = (item.get("indicators", {}).get("quote") or [{}])[0]
                out = []
                for i, stamp in enumerate(timestamps):
                    values = [
                        quote.get(key, [])[i] for key in ("open", "close", "high", "low")
                    ]
                    if any(value is None for value in values):
                        continue
                    local = datetime.fromtimestamp(int(stamp), timezone.utc).astimezone(
                        ZoneInfo(tz_name)
                    )
                    volume = (quote.get("volume") or [0])[i] or 0
                    out.append(Bar(
                        date=local.strftime("%Y-%m-%d %H:%M"), open=float(values[0]),
                        close=float(values[1]), high=float(values[2]), low=float(values[3]),
                        volume=float(volume),
                    ))
                if out:
                    if market == "TW":
                        _TW_SUFFIX_HINT[symbol] = suffix
                    return out
            except (IndexError, KeyError, TypeError, ValueError, OSError):
                continue
        return []

    def quotes(self, symbols: list[str | Symbol], *, market: str | None = None) -> list[Quote]:
        """批量报价。symbols 可跨市场:未显式给 market 时按代码自动识别并分组。"""
        groups: dict[str, list[Symbol]] = {}
        for raw in symbols:
            sym = raw if isinstance(raw, Symbol) else Symbol.parse(raw, market)
            groups.setdefault(sym.market.value, []).append(sym)

        out: list[Quote] = []
        for mkt, syms in groups.items():
            req = Request(symbols=tuple(s.code for s in syms), market=mkt)
            resp = self._quote_engine.fetch(req)
            if resp.ok and resp.data:
                for quote in resp.data:
                    if not quote.source:
                        quote.source = resp.vendor
                out.extend(resp.data)
        return out

    def index_quotes(self, tencent_symbols: list[str]) -> list[dict]:
        """按原始腾讯指数符号(sh000001/hkHSI/usDJI…)取行情,不经 Symbol.parse。

        指数代码可能与个股代码撞号(如 000001 既是平安银行又是上证指数),故走显式符号路径。
        返回 list[dict]。
        """
        from marketdata.vendors.tencent import fetch_raw
        return fetch_raw(list(tencent_symbols)) if tencent_symbols else []

    def tw_index_quotes(self) -> list[dict]:
        """加权与櫃买指数行情:依报价来源(TW)的启用与优先级,在 MIS 与 yuantaData 间逐一补齐。

        没有启用的 twse 来源时仍先打 MIS(维持旧行为)。单一来源失败不影响其他来源。
        """
        from marketdata.vendors import yuantadata

        sources = [s for s in self.config.sources_for("quote", "TW") if s.vendor in ("twse", "yuantadata")]
        if not any(s.vendor == "twse" for s in sources):
            sources = [SourceConfig(vendor="twse"), *sources]
        found: dict[str, dict] = {}
        for src in sources:
            missing = {s for s in _TW_INDEX_ORDER if s not in found}
            if not missing:
                break
            try:
                if src.vendor == "twse":
                    rows = self._tw_index_quotes_mis()
                else:
                    rows = yuantadata.fetch_tw_index_quotes(src.config or {}, missing)
            except Exception as e:
                logger.warning(f"台股指数行情 {src.vendor} 失败: {e}")
                continue
            for row in rows:
                if row.get("symbol") in missing:
                    found.setdefault(row["symbol"], row)
        return [found[s] for s in _TW_INDEX_ORDER if s in found]

    def _tw_index_quotes_mis(self) -> list[dict]:
        """通过 TWSE MIS 取得加权与櫃买指数行情。"""
        from marketdata.vendors import twse
        payload = twse.market_get(
            twse._URL,
            host_key=twse.MIS_HOST,
            params={"ex_ch": "tse_t00.tw|otc_o00.tw", "json": "1", "delay": "0"},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=twse.MIS_TIMEOUT_S, retries=twse.MIS_RETRIES, parse="json",
            log_label="TWSE指数行情",
        )
        rows = payload.get("msgArray") if isinstance(payload, dict) else []
        wanted = {"t00": ("TWII", "加權指數"), "o00": ("TPEX", "櫃買指數")}
        out = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            code = str(row.get("c") or "").lower()
            if code not in wanted:
                continue
            def num(key):
                try:
                    value = row.get(key)
                    return None if value in (None, "", "-") else float(value)
                except (TypeError, ValueError):
                    return None
            previous = num("y")
            current = num("z")
            if current is None:
                current = previous
            if current is None:
                continue
            change = current - previous if previous is not None else 0.0
            out.append({"symbol": wanted[code][0], "name": wanted[code][1],
                        "current_price": current, "change_pct": change / previous * 100 if previous else 0.0,
                        "change_amount": change, "volume": num("v") or 0.0,
                        "turnover": num("t") or num("a") or 0.0})
        return out

    def index_klines(self, code: str, *, market: str, days: int = 120) -> list:
        """指数日K:东财 secid 主源;失败/未映射(如美股指数)走腾讯原始符号兜底;都无 → []。

        腾讯兜底修两类缺口:①东财 push2his 被代理/风控掐时 CN/HK 指数仍有数;
        ②美股指数(IXIC/DJI/INX)东财无 secid,腾讯可出(仅最近几根,短但可用)。返回 list[Bar]。
        """
        c = str(code).strip()
        if market.upper() == "TW" and c.upper() in INDEX_YAHOO:
            from marketdata.vendors.kline import fetch_yahoo_kline_raw
            return fetch_yahoo_kline_raw(INDEX_YAHOO[c.upper()], days)
        secid = INDEX_SECID.get(c) or INDEX_SECID.get(c.upper())
        if secid:
            from marketdata.vendors.kline import fetch_eastmoney_kline
            bars = fetch_eastmoney_kline(secid, days)
            if bars:
                return bars
        tsym = INDEX_TENCENT.get(c) or INDEX_TENCENT.get(c.upper())
        if tsym:
            from marketdata.vendors.kline import fetch_tencent_kline_raw
            return fetch_tencent_kline_raw(tsym, days)
        return []

    def capital_flow(self, symbol: str, *, market: str = "CN") -> CapitalFlow | None:
        """单只股票资金流向。不在包内缓存(cache_ttl_sec=0);宿主自行缓存。"""
        req = Request(symbols=(symbol,), market=market)
        resp = self._capital_flow_engine.fetch(req, cache_ttl_sec=0)
        data = resp.data or []
        return data[0] if data else None

    def events(self, symbols: list[str], *, market: str = "CN", since_days: int = 7) -> list[EventItem]:
        """结构化事件(东财公告)。批量 symbols。不在包内缓存(cache_ttl_sec=0);宿主自行缓存。"""
        items, _ = self.events_with_status(symbols, market=market, since_days=since_days)
        return items

    def events_with_status(self, symbols: list[str], *, market: str = "CN", since_days: int = 7) -> tuple[list[EventItem], bool]:
        req = Request(symbols=tuple(symbols), market=market, since_hours=since_days * 24,
                      extra=(("since_days", since_days),))
        resp = self._events_engine.fetch(req, cache_ttl_sec=0, min_count=0)
        return resp.data or [], resp.ok

    def flash_news(self, *, market: str = "CN", limit: int = 50, keyword: str | None = None) -> list[FlashNews]:
        """快讯(7×24)。市场级,symbols 恒空。不在包内缓存额外一层——用 Engine 默认 30s TTL。"""
        req = Request(symbols=(), market=market, limit=limit)
        resp = self._flash_news_engine.fetch(req)
        data = resp.data or []
        if keyword:
            data = [x for x in data if keyword in (x.title or "") or keyword in (x.content or "")]
        return data

    def news(
        self,
        symbols: list[str],
        *,
        market: str = "CN",
        since_hours: int = 2,
        names: dict[str, str] | None = None,
        now: datetime | None = None,
    ) -> list[NewsArticle]:
        """新闻资讯(个股新闻 + 公告)—— 聚合语义,非失败转移:查询所有已启用源、结果合并去重,
        而非"找到一个就停"(这与 quotes()/klines() 的主备语义不同),故不经 Engine。

        对齐 PanWatch NewsCollector.fetch_all 的聚合语义:
        - 公告源(vendor="eastmoney")用 max(since_hours, 72) 更宽窗口(公告发布频率低,
          窗口太窄容易一条都捞不到);其余源用 since_hours。窗口值会透传进 vendor 的
          config(当前 3 个 vendor 均未读取——真正的 since 过滤在本方法做,vendor 内
          不允许调用无参 datetime.now())。
        - 合并后按 external_id 去重,保留先出现的(即优先级更高的源优先保留)。
        - 按 publish_time 倒序排列。
        - since 过滤需要"当下"锚点:传 now 才过滤(每条按其来源选窗口,规则同上);
          不传 now 则不过滤,原样返回全部合并结果(包内绝不偷偷调 datetime.now())。
        """
        syms = [Symbol.parse(s, market) for s in symbols]
        srcs = sorted(self.config.sources_for("news", market), key=lambda s: s.priority)

        all_articles: list[NewsArticle] = []
        for src in srcs:
            if not src.enabled:
                continue
            vendor = self._news_vendors.get(src.vendor)
            if vendor is None:
                continue
            if vendor.supports_markets and market not in vendor.supports_markets:
                continue

            window = max(since_hours, 72) if src.vendor == "eastmoney" else since_hours
            call_config = {**(src.config or {}), "symbol_names": names or {}, "since_hours": window}

            t0 = time.monotonic()
            try:
                articles = vendor.fetch(syms, call_config) or []
            except Exception as e:
                latency = int((time.monotonic() - t0) * 1000)
                self.metrics.record(vendor=src.vendor, datatype="news", market=market,
                                    ok=False, count=0, latency_ms=latency, error=str(e))
                record_error(f"{src.vendor}: {type(e).__name__}: {e}")
                continue

            latency = int((time.monotonic() - t0) * 1000)
            if articles:
                self.metrics.record(vendor=src.vendor, datatype="news", market=market,
                                    ok=True, count=len(articles), latency_ms=latency)
            else:
                self.metrics.record(vendor=src.vendor, datatype="news", market=market,
                                    ok=False, count=0, latency_ms=latency, error="empty")
            all_articles.extend(articles)

        seen: set[str] = set()
        deduped: list[NewsArticle] = []
        for a in all_articles:
            if a.external_id in seen:
                continue
            seen.add(a.external_id)
            deduped.append(a)

        deduped.sort(key=lambda a: a.publish_time, reverse=True)

        if now is not None:
            def _keep(a: NewsArticle) -> bool:
                w = max(since_hours, 72) if a.source == "eastmoney" else since_hours
                return a.publish_time >= now - timedelta(hours=w)
            deduped = [a for a in deduped if _keep(a)]

        return deduped

    def news_by_keyword(self, keyword: str, *, market: str = "CN") -> list[NewsArticle]:
        """按任意关键词(行业/主题词,如"新能源汽车")搜中文新闻,不限股票代码。
        直接复用东财搜索 vendor 的 fetch_by_keyword,单一源、不经聚合/去重。
        market 目前未使用(该 vendor 只支持中文搜索),保留参数位供未来扩展。
        """
        return EastmoneyStockNewsVendor.fetch_by_keyword(keyword)

    def fundamentals(self, symbols: list[str | Symbol], *, market: str | None = None) -> list[Fundamentals]:
        """批量基本面/财务(按 symbol)。symbols 可跨市场:未显式给 market 时按代码自动识别并分组。
        照 quotes() 范式:按市场分组、每组建 Request、逐组 engine.fetch、合并结果。"""
        groups: dict[str, list[Symbol]] = {}
        for raw in symbols:
            sym = raw if isinstance(raw, Symbol) else Symbol.parse(raw, market)
            groups.setdefault(sym.market.value, []).append(sym)

        out: list[Fundamentals] = []
        for mkt, syms in groups.items():
            req = Request(symbols=tuple(s.code for s in syms), market=mkt)
            resp = self._fundamentals_engine.fetch(req)
            if resp.ok and resp.data:
                out.extend(resp.data)
        return out

    def dragon_tiger(self, *, date: str | None = None, market: str = "CN") -> list[DragonTigerItem]:
        """龙虎榜(市场级,单日快照)。date 未给出时不猜测"今天",直接返回 []。"""
        req = Request(symbols=(), market=market, extra=(("date", date),))
        resp = self._dragon_tiger_engine.fetch(req)
        return resp.data or []

    def margin(self, symbols: list[str | Symbol], *, market: str | None = None) -> list[MarginItem]:
        """批量融资融券(按 symbol,取每只最新一条快照)。照 fundamentals() 分组范式。"""
        groups: dict[str, list[Symbol]] = {}
        for raw in symbols:
            sym = raw if isinstance(raw, Symbol) else Symbol.parse(raw, market)
            groups.setdefault(sym.market.value, []).append(sym)

        out: list[MarginItem] = []
        for mkt, syms in groups.items():
            req = Request(symbols=tuple(s.code for s in syms), market=mkt)
            resp = self._margin_engine.fetch(req)
            if resp.ok and resp.data:
                out.extend(resp.data)
        return out

    def shareholders(self, symbols: list[str | Symbol], *, market: str | None = None) -> list[ShareholderItem]:
        """批量股东户数(按 symbol,取每只最新一期)。照 fundamentals() 分组范式。"""
        groups: dict[str, list[Symbol]] = {}
        for raw in symbols:
            sym = raw if isinstance(raw, Symbol) else Symbol.parse(raw, market)
            groups.setdefault(sym.market.value, []).append(sym)

        out: list[ShareholderItem] = []
        for mkt, syms in groups.items():
            req = Request(symbols=tuple(s.code for s in syms), market=mkt)
            resp = self._shareholders_engine.fetch(req)
            if resp.ok and resp.data:
                out.extend(resp.data)
        return out

    def shareholders_history(
        self, symbol: str | Symbol, *, skip_dates=(), market: str | None = None
    ) -> list[tuple[str, list[dict]]]:
        """依台股股權分散來源優先序，回傳第一個有資料的歷史序列。"""
        sym = symbol if isinstance(symbol, Symbol) else Symbol.parse(symbol, market or "TW")
        if sym.market.value != "TW":
            return []

        sources = sorted(
            self._shareholders_engine.config.sources_for("shareholders", "TW"),
            key=lambda source: source.priority,
        )
        for source in sources:
            if not source.enabled:
                continue
            vendor = self._shareholders_engine.vendors.get(source.vendor)
            history_method = getattr(vendor, "history", None) if vendor is not None else None
            if (
                not callable(history_method)
                or getattr(type(vendor), "history", None) is ShareholdersVendor.history
            ):
                continue
            try:
                history = history_method(sym.code, source.config or {}, skip_dates)
            except Exception as exc:
                logger.warning("[marketdata/shareholders/history] vendor=%s raised: %s", source.vendor, exc)
                continue
            if history:
                return history
        return []

    def dividend(self, symbols: list[str | Symbol], *, market: str | None = None) -> list[DividendItem]:
        """批量分红(按 symbol,返回每只全部历史)。照 fundamentals() 分组范式。"""
        groups: dict[str, list[Symbol]] = {}
        for raw in symbols:
            sym = raw if isinstance(raw, Symbol) else Symbol.parse(raw, market)
            groups.setdefault(sym.market.value, []).append(sym)

        out: list[DividendItem] = []
        for mkt, syms in groups.items():
            req = Request(symbols=tuple(s.code for s in syms), market=mkt)
            resp = self._dividend_engine.fetch(req)
            if resp.ok and resp.data:
                out.extend(resp.data)
        return out

    def northbound(self, *, market: str = "CN") -> list[NorthboundItem]:
        """北向资金(市场级,symbols 恒空)。照 flash_news() 无 symbols 范式。"""
        req = Request(symbols=(), market=market)
        resp = self._northbound_engine.fetch(req)
        return resp.data or []

    def health(self) -> dict[str, dict]:
        """每个 vendor 的内存健康度快照(成功率 / p50 延迟 / 最近错误)。"""
        return self.metrics.snapshot()

    def hot_stocks(self, **kw) -> list[HotStock]:
        """热门/异动股(东财榜单,市场级、不经 Engine)。"""
        return self._discovery.hot_stocks(**kw)

    def hot_boards(self, **kw) -> list[HotBoard]:
        """热门板块(东财榜单,市场级、不经 Engine)。"""
        return self._discovery.hot_boards(**kw)

    def board_stocks(self, **kw) -> list[HotStock]:
        """板块成分股榜单(东财,市场级、不经 Engine)。"""
        return self._discovery.board_stocks(**kw)
