import { act, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchAPI } from '@panwatch/api'
import InteractiveKline from '@panwatch/biz-ui/components/InteractiveKline'
import { klinesChanged, rangeAfterRefresh } from '@panwatch/biz-ui/components/interactive-kline-utils'

vi.mock('@panwatch/api', () => ({ fetchAPI: vi.fn() }))

const bars = (count: number, start = 0) => Array.from({ length: count }, (_, i) => {
  const minute = 9 * 60 + (start + i) * 5
  return {
    date: `2026-01-05 ${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`,
    open: 99, high: 103, low: 97, close: 100, volume: 1000,
  }
})

describe('klinesChanged', () => {
  it('detects a new bar and a moving last bar, and ignores identical data', () => {
    const previous = bars(3)
    expect(klinesChanged(previous, bars(3))).toBe(false)
    expect(klinesChanged(previous, bars(4))).toBe(true)
    expect(klinesChanged(previous, [...previous.slice(0, 2), { ...previous[2], close: 101 }])).toBe(true)
  })
})

describe('rangeAfterRefresh', () => {
  it('follows new bars when the latest bar is on screen', () => {
    expect(rangeAfterRefresh(bars(50), bars(52), { from: 20, to: 52 })).toEqual({ from: 22, to: 54 })
  })
  it('stays on the same bars when scrolled back, even if old bars dropped off the front', () => {
    expect(rangeAfterRefresh(bars(50), bars(52), { from: 10, to: 30 })).toEqual({ from: 10, to: 30 })
    expect(rangeAfterRefresh(bars(50), bars(50, 4), { from: 10, to: 30 })).toEqual({ from: 6, to: 26 })
  })
})

/** Permissive stand-in for every chart object the component does not care about. */
const anything: any = new Proxy(function () {}, {
  get: (_target, key) => key === 'then' ? undefined : anything,
  apply: () => anything,
})

describe('intraday auto refresh', () => {
  const candleSets: any[][] = []
  let current = bars(50)
  let view = { from: 10, to: 30 }
  const ranges: Array<{ from: number; to: number }> = []

  beforeEach(() => {
    vi.useFakeTimers()
    localStorage.clear()
    localStorage.setItem('panwatch.kline.indicators', JSON.stringify({ macd: false, rsi: false, kd: false, obv: false, dispersion: false }))
    candleSets.length = 0
    ranges.length = 0
    current = bars(50)
    vi.mocked(fetchAPI).mockReset()
    vi.mocked(fetchAPI).mockImplementation(async (path: string) => (
      path.startsWith('/chart-drawings') ? [] : { symbol: 'AAPL', market: 'US', days: 500, klines: current }
    ) as never)
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
    const timeScale = new Proxy({}, {
      get: (_target, key) => key === 'setVisibleLogicalRange' ? (range: any) => { ranges.push(range) }
        : key === 'getVisibleLogicalRange' ? () => view : anything,
    })
    const chart = new Proxy({}, {
      get: (_target, key) => key === 'timeScale' ? () => timeScale
        : key === 'addCandlestickSeries' ? () => new Proxy({}, {
          get: (_t, k) => k === 'setData' ? (data: any[]) => { candleSets.push(data) } : anything,
        }) : anything,
    })
    ;(window as any).LightweightCharts = new Proxy({}, { get: (_target, key) => key === 'createChart' ? () => chart : anything })
  })

  afterEach(() => {
    vi.useRealTimers()
    delete (window as any).LightweightCharts
    vi.unstubAllGlobals()
  })

  const klineCalls = () => vi.mocked(fetchAPI).mock.calls.filter(([path]) => String(path).startsWith('/klines')).length
  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

  it('redraws only when bars changed and keeps a scrolled-back view', async () => {
    render(<InteractiveKline symbol="AAPL" market="US" initialInterval="5m" />)
    await advance(0)
    const drawn = candleSets.length
    expect(drawn).toBeGreaterThan(0)

    await advance(60_000)
    expect(candleSets).toHaveLength(drawn)

    current = bars(51)
    await advance(60_000)
    expect(candleSets).toHaveLength(drawn + 1)
    expect(candleSets.at(-1)).toHaveLength(51)
    expect(ranges.at(-1)).toEqual(view)
  })

  it('does not redraw while the pointer is held down', async () => {
    render(<InteractiveKline symbol="AAPL" market="US" initialInterval="5m" />)
    await advance(0)
    const drawn = candleSets.length
    current = bars(51)
    window.dispatchEvent(new Event('pointerdown'))
    await advance(60_000)
    expect(candleSets).toHaveLength(drawn)
    window.dispatchEvent(new Event('pointerup'))
    await advance(60_000)
    expect(candleSets).toHaveLength(drawn + 1)
  })

  it('leaves daily charts alone', async () => {
    current = bars(50).map((bar, i) => ({ ...bar, date: new Date(Date.UTC(2026, 0, 1 + i)).toISOString().slice(0, 10) }))
    render(<InteractiveKline symbol="AAPL" market="US" initialInterval="1d" />)
    await advance(0)
    const calls = klineCalls()
    await advance(180_000)
    expect(klineCalls()).toBe(calls)
  })
})
