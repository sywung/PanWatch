import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchAPI } from '@panwatch/api'
import InteractiveKline from '@panwatch/biz-ui/components/InteractiveKline'

vi.mock('@panwatch/api', () => ({ fetchAPI: vi.fn() }))

const KLINES = Array.from({ length: 60 }, (_, index) => ({
  date: new Date(Date.UTC(2026, 0, 1 + index)).toISOString().slice(0, 10),
  open: 99, high: 103, low: 97, close: 100 + index, volume: 1000,
}))

/** Permissive stand-in for every chart object the component does not care about. */
const anything: any = new Proxy(function () {}, {
  get: (_target, key) => key === 'then' ? undefined : anything,
  apply: () => anything,
})

function fakeCharts() {
  const charts: Array<{ crosshair: (param: any) => void; set: ReturnType<typeof vi.fn>; clear: ReturnType<typeof vi.fn> }> = []
  const createChart = () => {
    const entry = { crosshair: (_param: any) => {}, set: vi.fn(), clear: vi.fn() }
    charts.push(entry)
    const own: Record<string, unknown> = {
      subscribeCrosshairMove: (handler: (param: any) => void) => { entry.crosshair = handler },
      setCrosshairPosition: entry.set,
      clearCrosshairPosition: entry.clear,
    }
    return new Proxy({}, { get: (_target, key) => own[String(key)] ?? anything })
  }
  return { charts, LW: new Proxy({}, { get: (_target, key) => key === 'createChart' ? createChart : anything }) }
}

beforeEach(() => {
  localStorage.clear()
  vi.mocked(fetchAPI).mockImplementation(async path => (
    path.startsWith('/chart-drawings') ? [] : { symbol: '2330', market: 'TW', days: 500, klines: KLINES }
  ) as never)
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
})

afterEach(() => {
  delete (window as any).LightweightCharts
  vi.unstubAllGlobals()
})

it('drives the main chart and its readout from a lower pane, and clears them on leave', async () => {
  const { charts, LW } = fakeCharts()
  ;(window as any).LightweightCharts = LW
  const { container } = render(<InteractiveKline symbol="2330" market="TW" />)
  await waitFor(() => expect(charts.length).toBeGreaterThan(1))
  Object.defineProperty(container.querySelector('[data-kline-main]')!, 'clientWidth', { configurable: true, value: 1000 })
  const [main, pane] = charts
  const time = { year: 2026, month: 1, day: 31 }

  act(() => pane.crosshair({ point: { x: 300, y: 20 }, time, sourceEvent: {} }))
  expect(main.set).toHaveBeenCalledWith(130, time, expect.anything())
  expect(pane.set).not.toHaveBeenCalled()
  expect(container.textContent).toContain('2026-01-31')

  // The main chart echoing the synced position must not take over.
  act(() => main.crosshair({ point: { x: 300, y: 20 }, time: { year: 2026, month: 1, day: 5 } }))
  expect(pane.set).not.toHaveBeenCalled()
  expect(container.textContent).toContain('2026-01-31')

  act(() => pane.crosshair({}))
  expect(main.clear).toHaveBeenCalled()
  expect(container.textContent).not.toContain('2026-01-31')
})

it('hides the readout when switched off, keeps panes in sync, and remembers the choice', async () => {
  const { charts, LW } = fakeCharts()
  ;(window as any).LightweightCharts = LW
  const first = render(<InteractiveKline symbol="2330" market="TW" />)
  await waitFor(() => expect(charts.length).toBeGreaterThan(1))
  Object.defineProperty(first.container.querySelector('[data-kline-main]')!, 'clientWidth', { configurable: true, value: 1000 })
  const [main, pane] = charts
  const chartCount = charts.length
  const time = { year: 2026, month: 1, day: 31 }
  const toggle = () => screen.getByRole('button', { name: /^(数值框|數值框|Value box)$/ })

  act(() => pane.crosshair({ point: { x: 300, y: 20 }, time, sourceEvent: {} }))
  expect(first.container.textContent).toContain('2026-01-31')
  expect(toggle().getAttribute('aria-pressed')).toBe('true')

  fireEvent.click(toggle())
  expect(first.container.textContent).not.toContain('2026-01-31')
  main.set.mockClear()
  act(() => pane.crosshair({ point: { x: 300, y: 20 }, time, sourceEvent: {} }))
  expect(main.set).toHaveBeenCalledWith(130, time, expect.anything())
  expect(first.container.textContent).not.toContain('2026-01-31')
  expect(charts).toHaveLength(chartCount)

  first.unmount()
  render(<InteractiveKline symbol="2330" market="TW" />)
  expect(toggle().getAttribute('aria-pressed')).toBe('false')
  fireEvent.click(toggle())
  expect(toggle().getAttribute('aria-pressed')).toBe('true')
})
