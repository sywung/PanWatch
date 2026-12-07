export type KlineInterval = '1d' | '1w' | '1m' | '5m' | '15m' | '30m' | '60m'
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

export const MAX_KLINE_DAYS = 5200

export function doubledKlineRequestDays(requestedDays: number, maxDays = MAX_KLINE_DAYS): number {
  return Math.min(maxDays, requestedDays * 2)
}

export function isIntradayInterval(interval: KlineInterval): boolean {
  return interval === '5m' || interval === '15m' || interval === '30m' || interval === '60m'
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

export function clampPaneHeight(height: number): number {
  return Math.min(MAX_PANE_HEIGHT, Math.max(MIN_PANE_HEIGHT, Math.round(height)))
}

export function parsePaneHeights(raw: string | null): PaneHeights {
  if (!raw) return { ...DEFAULT_PANE_HEIGHTS }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return { ...DEFAULT_PANE_HEIGHTS }
  }
  if (!parsed || typeof parsed !== 'object') return { ...DEFAULT_PANE_HEIGHTS }
  const stored = parsed as Record<string, unknown>
  const entries = (Object.keys(DEFAULT_PANE_HEIGHTS) as PaneKey[]).map(key => {
    const value = stored[key]
    return [key, typeof value === 'number' && Number.isFinite(value) ? clampPaneHeight(value) : DEFAULT_PANE_HEIGHTS[key]]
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
