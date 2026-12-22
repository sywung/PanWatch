import { render, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchAPI } from '@panwatch/api'
import InteractiveKline from '@panwatch/biz-ui/components/InteractiveKline'

vi.mock('@panwatch/api', () => ({ fetchAPI: vi.fn() }))

const KLINES = Array.from({ length: 60 }, (_, index) => {
  const minute = 9 * 60 + index * 5
  const hour = Math.floor(minute / 60)
  const remainder = minute % 60
  return {
    date: `2026-01-01 ${String(hour).padStart(2, '0')}:${String(remainder).padStart(2, '0')}`,
    open: 99, high: 103, low: 97, close: 100 + index, volume: 1000 + index,
  }
})

type SeriesCapture = { kind: 'candle' | 'line' | 'histogram'; options: Record<string, unknown> }
type ChartCapture = {
  options: any
  series: SeriesCapture[]
  ranges: Array<{ from: number; to: number }>
}

/** Records chart and series options while allowing unrelated chart methods. */
function fakeCharts() {
  const charts: ChartCapture[] = []
  const anything: any = new Proxy(function () {}, {
    get: (_target, key) => key === 'then' ? undefined : anything,
    apply: () => anything,
  })
  const createChart = (_element: unknown, options: any) => {
    const entry: ChartCapture = { options, series: [], ranges: [] }
    charts.push(entry)
    const timeScale = {
      setVisibleLogicalRange: (range: { from: number; to: number }) => entry.ranges.push(range),
      subscribeVisibleLogicalRangeChange: vi.fn(),
      unsubscribeVisibleLogicalRangeChange: vi.fn(),
      getVisibleLogicalRange: () => null,
    }
    const priceScale = { applyOptions: vi.fn(), width: () => 72 }
    const addSeries = (kind: SeriesCapture['kind']) => (seriesOptions: Record<string, unknown>) => {
      entry.series.push({ kind, options: seriesOptions })
      return new Proxy({ setData: vi.fn(), createPriceLine: vi.fn() }, {
        get: (target, key) => key in target ? (target as any)[key] : anything,
      })
    }
    const own: Record<string, unknown> = {
      timeScale: () => timeScale,
      priceScale: () => priceScale,
      addCandlestickSeries: addSeries('candle'),
      addLineSeries: addSeries('line'),
      addHistogramSeries: addSeries('histogram'),
      subscribeCrosshairMove: vi.fn(),
      unsubscribeCrosshairMove: vi.fn(),
      applyOptions: vi.fn(),
      remove: vi.fn(),
    }
    return new Proxy({}, { get: (_target, key) => own[String(key)] ?? anything })
  }
  const LW = new Proxy({ LineType: { WithSteps: 1 } }, {
    get: (target, key) => key === 'createChart' ? createChart : (target as any)[key] ?? anything,
  })
  return { charts, LW }
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('panwatch.kline.indicators', JSON.stringify({
    ma: true, ma60: true, ma120: true, ma240: true, boll: true, vwap: true,
    macd: true, rsi: true, kd: true, obv: true, dispersion: true,
  }))
  vi.mocked(fetchAPI).mockImplementation(async (path: string) => {
    if (path.startsWith('/chart-drawings')) return [] as never
    if (path.startsWith('/shareholders/dispersion')) {
      return { history: [{ data_date: '2026-01-01', thousand_lot_ratio: 42 }] } as never
    }
    return { symbol: '2330', market: 'TW', days: 500, klines: KLINES } as never
  })
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
})

afterEach(() => {
  delete (window as any).LightweightCharts
  vi.unstubAllGlobals()
})

it('hides main overlay last-value labels and leaves a three-bar gap in every pane', async () => {
  const { charts, LW } = fakeCharts()
  ;(window as any).LightweightCharts = LW
  render(<InteractiveKline symbol="2330" market="TW" initialInterval="5m" />)

  const currentBatch = () => {
    const mainIndex = charts.findLastIndex(chart => chart.series.some(series => series.kind === 'candle'))
    return charts.slice(mainIndex)
  }
  await waitFor(() => expect(currentBatch()).toHaveLength(6))

  const [main, ...panes] = currentBatch()
  const candle = main.series.find(series => series.kind === 'candle')!
  expect(candle.options.lastValueVisible).not.toBe(false)
  expect(candle.options.priceLineVisible).not.toBe(false)

  const overlays = main.series.filter(series => series.kind === 'line' || series.kind === 'histogram')
  expect(overlays).toHaveLength(13)
  for (const series of overlays) {
    expect(series.options.lastValueVisible).toBe(false)
    expect(series.options.priceLineVisible).toBe(false)
  }

  for (const chart of [main, ...panes]) {
    expect(chart.options.timeScale).not.toHaveProperty('fixRightEdge', true)
    expect(chart.options.timeScale.rightOffset).toBe(3)
  }
  expect(main.ranges[0]).toEqual({ from: 0, to: KLINES.length - 1 + 3 })
})
