import { act, render, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchAPI } from '@panwatch/api'
import InteractiveKline from '@panwatch/biz-ui/components/InteractiveKline'

vi.mock('@panwatch/api', () => ({ fetchAPI: vi.fn() }))

const bar = (date: string, index: number) => ({ date, open: 99, high: 103, low: 97, close: 100 + index, volume: 1000 + index })
const DAILY = Array.from({ length: 60 }, (_, i) => bar(new Date(Date.UTC(2026, 0, 1 + i)).toISOString().slice(0, 10), i))
const INTRADAY = Array.from({ length: 60 }, (_, i) => {
  const minute = 9 * 60 + i * 5
  return bar(`2026-01-01 ${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`, i)
})

/** Permissive stand-in for every chart object the component does not care about. */
const anything: any = new Proxy(function () {}, {
  get: (_target, key) => key === 'then' ? undefined : anything,
  apply: () => anything,
})

type ChartCapture = { crosshair: (param: any) => void; candles: any[]; lineColors: string[] }

function fakeCharts() {
  const charts: ChartCapture[] = []
  const createChart = () => {
    const entry: ChartCapture = { crosshair: () => {}, candles: [], lineColors: [] }
    charts.push(entry)
    const own: Record<string, unknown> = {
      subscribeCrosshairMove: (handler: (param: any) => void) => { entry.crosshair = handler },
      addCandlestickSeries: () => new Proxy({}, {
        get: (_target, key) => key === 'setData' ? (data: any[]) => { entry.candles = data } : anything,
      }),
      addLineSeries: (options: { color: string }) => { entry.lineColors.push(options.color); return anything },
    }
    return new Proxy({}, { get: (_target, key) => own[String(key)] ?? anything })
  }
  return { charts, LW: new Proxy({}, { get: (_target, key) => key === 'createChart' ? createChart : anything }) }
}

/** The DOM rewrites color strings, so compare both sides after the same rewrite. */
function domColor(color: string): string {
  const element = document.createElement('span')
  element.style.color = color
  return element.style.color
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('panwatch.kline.indicators', JSON.stringify({
    ma: true, ma60: true, ma120: true, ma240: true, boll: true, vwap: true,
    macd: true, rsi: true, kd: true, obv: true, dispersion: false,
  }))
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
})

afterEach(() => {
  delete (window as any).LightweightCharts
  vi.unstubAllGlobals()
})

it.each([
  { interval: '1d' as const, klines: DAILY, count: 15 },
  { interval: '5m' as const, klines: INTRADAY, count: 16 },
])('colors the $interval readout text like the matching chart lines', async ({ interval, klines, count }) => {
  vi.mocked(fetchAPI).mockImplementation(async (path: string) => (
    path.startsWith('/chart-drawings') ? [] : { symbol: '2330', market: 'US', days: 500, klines }
  ) as never)
  const { charts, LW } = fakeCharts()
  ;(window as any).LightweightCharts = LW
  const { container } = render(<InteractiveKline symbol="2330" market="US" initialInterval={interval} />)
  const currentBatch = () => charts.slice(charts.findLastIndex(chart => chart.candles.length > 0))
  await waitFor(() => expect(currentBatch()).toHaveLength(5))
  Object.defineProperty(container.querySelector('[data-kline-main]')!, 'clientWidth', { configurable: true, value: 1000 })
  Object.defineProperty(container.querySelector('[data-kline-main]')!, 'clientHeight', { configurable: true, value: 400 })

  const [main, ...panes] = currentBatch()
  act(() => main.crosshair({ point: { x: 300, y: 20 }, time: main.candles[30].time, sourceEvent: {} }))

  const readout = container.querySelector('.pointer-events-none .grid')!
  const colored = [...readout.querySelectorAll<HTMLElement>('[style*="color"]')].map(element => element.style.color)
  // Both sides list MA, BOLL, VWAP, MACD, signal, RSI, K, D, OBV; the first two main lines are volume averages.
  const lines = [...main.lineColors.slice(2), ...panes.flatMap(pane => pane.lineColors)].map(domColor)
  expect(lines).toHaveLength(count)
  expect(colored).toEqual(lines)

  const open = readout.children[0] as HTMLElement
  expect(open.textContent).toContain('99.00')
  expect(open.style.color).toBe('')
})
