import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  DEFAULT_PANE_ORDER,
  klinePageUrl,
  movePaneTo,
  PAGE_PANE_HEIGHTS,
  parseKlineInterval,
  parsePaneHeights,
  parsePaneOrder,
} from '@panwatch/biz-ui/components/interactive-kline-utils'
import { createPaneHeader } from '@panwatch/biz-ui/components/kline-pane-header'

describe('kline pane order', () => {
  it('keeps the stored order, drops unknown keys and appends missing panes', () => {
    expect(parsePaneOrder('["kd","bogus","macd","kd"]')).toEqual(['kd', 'macd', 'rsi', 'obv', 'dispersion'])
  })

  it.each([null, '{bad', '{}', '"kd"'])('falls back to the default order for %s', raw => {
    expect(parsePaneOrder(raw)).toEqual(DEFAULT_PANE_ORDER)
  })

  it('moves a pane to the target position in both directions without mutating', () => {
    const order = [...DEFAULT_PANE_ORDER]
    expect(movePaneTo(order, 'macd', 'kd')).toEqual(['rsi', 'kd', 'macd', 'obv', 'dispersion'])
    expect(movePaneTo(order, 'obv', 'macd')).toEqual(['obv', 'macd', 'rsi', 'kd', 'dispersion'])
    expect(movePaneTo(order, 'main', 'macd')).toEqual(order)
    expect(order).toEqual(DEFAULT_PANE_ORDER)
  })
})

describe('kline page helpers', () => {
  it('builds an encoded url and only accepts known intervals', () => {
    expect(klinePageUrl('2330', 'TW', '1w', '台積電')).toBe(`/kline/TW/2330?interval=1w&name=${encodeURIComponent('台積電')}`)
    expect(parseKlineInterval('1w')).toBe('1w')
    expect(parseKlineInterval('1min')).toBe('1min')
    expect(parseKlineInterval('9d')).toBeUndefined()
    expect(parseKlineInterval(null)).toBeUndefined()
  })

  it('uses the taller page defaults when the page has no stored heights', () => {
    expect(parsePaneHeights(null, PAGE_PANE_HEIGHTS).main).toBe(520)
    expect(parsePaneHeights('{"main":300}', PAGE_PANE_HEIGHTS).main).toBe(300)
  })
})

describe('kline pane header', () => {
  afterEach(() => { document.body.innerHTML = '' })

  const setup = () => {
    const wrap = document.createElement('div')
    document.body.appendChild(wrap)
    const handlers = { onMove: vi.fn(), onDrop: vi.fn(), onClose: vi.fn() }
    const header = createPaneHeader(wrap, {
      paneKey: 'kd', title: 'KD', labels: { drag: 'drag', up: 'up', down: 'down', close: 'close' }, ...handlers,
    })
    wrap.appendChild(header.element)
    const button = (name: string) => wrap.querySelector<HTMLButtonElement>(`[aria-label="${name} KD"]`)!
    return { wrap, header, handlers, button }
  }

  it('moves, closes and disables arrows at the ends', () => {
    const { header, handlers, button } = setup()
    header.setMovable(false, true)
    expect(button('up').disabled).toBe(true)
    button('down').click()
    button('close').click()
    expect(handlers.onMove).toHaveBeenCalledWith(1)
    expect(handlers.onClose).toHaveBeenCalledOnce()
  })

  it('accepts a dropped pane but ignores unrelated drags', () => {
    const { wrap, handlers } = setup()
    const drop = (types: string[]) => {
      const event = new Event('drop', { bubbles: true, cancelable: true })
      Object.assign(event, { dataTransfer: { types, getData: () => 'macd' } })
      wrap.dispatchEvent(event)
    }
    drop(['Files'])
    expect(handlers.onDrop).not.toHaveBeenCalled()
    drop(['application/x-panwatch-kline-pane'])
    expect(handlers.onDrop).toHaveBeenCalledWith('macd')
  })
})
