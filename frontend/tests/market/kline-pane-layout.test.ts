import { describe, expect, it } from 'vitest'

import {
  alignedSeriesData,
  clampPaneHeight,
  DEFAULT_PANE_HEIGHTS,
  parsePaneHeights,
} from '@panwatch/biz-ui/components/interactive-kline-utils'

describe('kline pane alignment', () => {
  it('keeps one point per bar, using whitespace where the indicator has no value', () => {
    const times = ['a', 'b', 'c']
    expect(alignedSeriesData(times, [null, 1.5, undefined as unknown as null])).toEqual([
      { time: 'a' },
      { time: 'b', value: 1.5 },
      { time: 'c' },
    ])
  })

  it('applies extra fields only to points with values', () => {
    expect(alignedSeriesData(['a', 'b'], [null, -1], v => ({ color: v < 0 ? 'down' : 'up' }))).toEqual([
      { time: 'a' },
      { time: 'b', value: -1, color: 'down' },
    ])
  })

  it('drops bars without a time', () => {
    expect(alignedSeriesData(['a', null, 'c'], [1, 2, 3])).toEqual([
      { time: 'a', value: 1 },
      { time: 'c', value: 3 },
    ])
  })
})

describe('kline pane heights', () => {
  it('clamps heights to a usable range', () => {
    expect(clampPaneHeight(10)).toBe(60)
    expect(clampPaneHeight(5000)).toBe(900)
    expect(clampPaneHeight(201.6)).toBe(202)
  })

  it('falls back to defaults for missing or invalid stored values', () => {
    expect(parsePaneHeights(null)).toEqual(DEFAULT_PANE_HEIGHTS)
    expect(parsePaneHeights('not json')).toEqual(DEFAULT_PANE_HEIGHTS)
    expect(parsePaneHeights(JSON.stringify({ main: 500, rsi: 'x', macd: 20 }))).toEqual({
      ...DEFAULT_PANE_HEIGHTS,
      main: 500,
      macd: 60,
    })
  })
})
