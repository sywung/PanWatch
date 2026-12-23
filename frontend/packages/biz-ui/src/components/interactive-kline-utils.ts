/** `1m` is the monthly chart, so one-minute bars are `1min`. */
export type KlineInterval = '1d' | '1w' | '1m' | '1min' | '5m' | '15m' | '30m' | '60m'
export type BusinessDay = { year: number; month: number; day: number }
export type UTCTimestamp = number & { readonly __utcTimestamp: unique symbol }
export type KlineTime = BusinessDay | UTCTimestamp
export type LogicalRange = { from: number; to: number }

export function visibleHighLow(
  klines: { high: number; low: number }[],
  range: { from: number; to: number } | null,
): { high: number; low: number } | null {
  if (!klines.length) return null

  if (range == null) {
    return {
      high: Math.max(...klines.map(kline => kline.high)),
      low: Math.min(...klines.map(kline => kline.low)),
    }
  }

  const { from, to } = range
  if (!Number.isFinite(from) || !Number.isFinite(to) || from > to) return null

  const firstIndex = Math.max(0, Math.ceil(from - 0.5))
  const lastIndex = Math.min(klines.length - 1, Math.floor(to + 0.5))
  if (firstIndex > lastIndex) return null

  let high = -Infinity
  let low = Infinity
  for (let index = firstIndex; index <= lastIndex; index++) {
    high = Math.max(high, klines[index].high)
    low = Math.min(low, klines[index].low)
  }
  return { high, low }
}

type RefreshBar = { date: string; open: number; close: number; high: number; low: number; volume: number }

/** Whether a background refresh brought anything new; only the tail of an intraday series moves. */
export function klinesChanged(previous: RefreshBar[], next: RefreshBar[]): boolean {
  if (previous.length !== next.length) return true
  const a = previous[previous.length - 1]
  const b = next[next.length - 1]
  if (!a || !b) return false
  return a.date !== b.date || a.open !== b.open || a.close !== b.close
    || a.high !== b.high || a.low !== b.low || a.volume !== b.volume
}

/** Same bars on screen after a refresh; a view showing the latest bar follows the new ones. */
export function rangeAfterRefresh(
  previous: { date: string }[],
  next: { date: string }[],
  range: { from: number; to: number },
): { from: number; to: number } {
  const lastIndex = previous.length - 1
  if (lastIndex < 0 || !next.length) return range
  const followsLatest = range.to >= lastIndex
  const anchor = followsLatest ? lastIndex : Math.max(0, Math.round(range.from))
  const nextIndex = followsLatest
    ? next.length - 1
    : next.findIndex(bar => bar.date === previous[anchor].date)
  const shift = nextIndex < 0 ? 0 : nextIndex - anchor
  return { from: range.from + shift, to: range.to + shift }
}

export const MAX_KLINE_DAYS = 5200

export function doubledKlineRequestDays(requestedDays: number, maxDays = MAX_KLINE_DAYS): number {
  return Math.min(maxDays, requestedDays * 2)
}

export function isIntradayInterval(interval: KlineInterval): boolean {
  return interval === '1min' || interval === '5m' || interval === '15m' || interval === '30m' || interval === '60m'
}

export function parseKlineTime(date: string, interval: KlineInterval): KlineTime | null {
  const value = String(date || '').trim()
  const intraday = value.match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})$/)
  if (isIntradayInterval(interval)) {
    if (!intraday) return null
    const [, year, month, day, hour, minute] = intraday
    return (Date.UTC(Number(year), Number(month) - 1, Number(day), Number(hour), Number(minute)) / 1000) as UTCTimestamp
  }

  const daily = value.match(/^(\d{4})-(\d{2})-(\d{2})$/)
  if (!daily) return null
  return { year: Number(daily[1]), month: Number(daily[2]), day: Number(daily[3]) }
}

export function crosshairDateKey(time: unknown, intraday: boolean): string | null {
  if (intraday) {
    if (typeof time !== 'number' || !Number.isFinite(time)) return null
    const date = new Date(time * 1000)
    if (Number.isNaN(date.getTime())) return null
    return date.toISOString().slice(0, 16).replace('T', ' ')
  }
  if (!time || typeof time !== 'object') return null
  const value = time as Partial<BusinessDay>
  const year = Number(value.year)
  const month = Number(value.month)
  const day = Number(value.day)
  if (!Number.isFinite(year) || !Number.isFinite(month) || !Number.isFinite(day)) return null
  return `${year.toString().padStart(4, '0')}-${month.toString().padStart(2, '0')}-${day.toString().padStart(2, '0')}`
}

export function klineRequestUrl(symbol: string, market: string, days: number, interval: KlineInterval): string {
  return `/klines/${encodeURIComponent(symbol)}?market=${encodeURIComponent(market)}&days=${encodeURIComponent(String(days))}&interval=${encodeURIComponent(interval)}`
}

export type ExpansionDecision = {
  added: number
  nextDays: number
  reachedEarliest: boolean
}

export function decideKlineExpansion(
  requestedDays: number,
  oldCount: number,
  newCount: number,
  maxDays = MAX_KLINE_DAYS,
): ExpansionDecision {
  const added = Math.max(0, newCount - oldCount)
  const reachedEarliest = added === 0 || requestedDays >= maxDays
  return {
    added,
    nextDays: reachedEarliest ? Math.min(maxDays, requestedDays) : doubledKlineRequestDays(requestedDays, maxDays),
    reachedEarliest,
  }
}

export function shiftLogicalRange(range: LogicalRange, added: number): LogicalRange {
  return { from: range.from + added, to: range.to + added }
}

export type PaneKey = 'main' | 'macd' | 'rsi' | 'kd' | 'obv' | 'dispersion'
export type SubPaneKey = Exclude<PaneKey, 'main'>
export type PaneHeights = Record<PaneKey, number>

export const PANE_HEIGHT_STORAGE_KEY = 'panwatch.kline.paneHeights'
export const MIN_PANE_HEIGHT = 60
export const MAX_PANE_HEIGHT = 900
export const DEFAULT_PANE_HEIGHTS: PaneHeights = {
  main: 380,
  macd: 150,
  rsi: 110,
  kd: 110,
  obv: 110,
  dispersion: 110,
}

/** The standalone page has room for a taller main chart and remembers its own heights. */
export const PAGE_PANE_HEIGHT_STORAGE_KEY = 'panwatch.kline.page.paneHeights'
export const PAGE_PANE_HEIGHTS: PaneHeights = { ...DEFAULT_PANE_HEIGHTS, main: 520 }

export const PANE_ORDER_STORAGE_KEY = 'panwatch.kline.paneOrder'
export const DEFAULT_PANE_ORDER: readonly SubPaneKey[] = ['macd', 'rsi', 'kd', 'obv', 'dispersion']

/** Stored order first, then any pane it does not mention (e.g. added in a later version). */
export function parsePaneOrder(raw: string | null): SubPaneKey[] {
  let parsed: unknown = null
  try {
    parsed = raw ? JSON.parse(raw) : null
  } catch {
    // Fall through to the default order.
  }
  const stored = Array.isArray(parsed) ? parsed : []
  const known = stored.filter((key): key is SubPaneKey => DEFAULT_PANE_ORDER.includes(key))
  return Array.from(new Set([...known, ...DEFAULT_PANE_ORDER]))
}

/** Put `key` in the place of `target`, shifting the panes between them. */
export function movePaneTo(order: readonly SubPaneKey[], key: string, target: SubPaneKey): SubPaneKey[] {
  const from = order.findIndex(item => item === key)
  const to = order.indexOf(target)
  if (from < 0 || to < 0 || from === to) return [...order]
  const next = order.filter(item => item !== key)
  next.splice(to, 0, order[from])
  return next
}

const KLINE_INTERVALS: readonly KlineInterval[] = ['1d', '1w', '1m', '1min', '5m', '15m', '30m', '60m']

export function parseKlineInterval(value: string | null): KlineInterval | undefined {
  return KLINE_INTERVALS.find(interval => interval === value)
}

export function klinePageUrl(symbol: string, market: string, interval: KlineInterval, name?: string): string {
  const params = new URLSearchParams({ interval, ...(name ? { name } : {}) })
  return `/kline/${encodeURIComponent(market)}/${encodeURIComponent(symbol)}?${params}`
}

export function clampPaneHeight(height: number): number {
  return Math.min(MAX_PANE_HEIGHT, Math.max(MIN_PANE_HEIGHT, Math.round(height)))
}

export function parsePaneHeights(raw: string | null, defaults: PaneHeights = DEFAULT_PANE_HEIGHTS): PaneHeights {
  if (!raw) return { ...defaults }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return { ...defaults }
  }
  if (!parsed || typeof parsed !== 'object') return { ...defaults }
  const stored = parsed as Record<string, unknown>
  const entries = (Object.keys(defaults) as PaneKey[]).map(key => {
    const value = stored[key]
    return [key, typeof value === 'number' && Number.isFinite(value) ? clampPaneHeight(value) : defaults[key]]
  })
  return Object.fromEntries(entries) as PaneHeights
}

/**
 * One point per bar so every indicator chart shares the main chart's logical indices;
 * bars without a value become whitespace points instead of being dropped.
 */
export function alignedSeriesData<T, X extends object = object>(
  times: Array<T | null>,
  values: Array<number | null>,
  extra?: (value: number) => X,
): Array<{ time: T } | ({ time: T; value: number } & X)> {
  const out: Array<{ time: T } | ({ time: T; value: number } & X)> = []
  times.forEach((time, i) => {
    if (time == null) return
    const value = values[i]
    if (value == null || !Number.isFinite(value)) {
      out.push({ time })
      return
    }
    out.push({ time, value, ...(extra ? extra(value) : ({} as X)) })
  })
  return out
}
