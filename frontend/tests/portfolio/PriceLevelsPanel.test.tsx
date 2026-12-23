import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fetchAPI, portfolioApi, stocksApi, type HoldingsPriceLevel } from '@panwatch/api'
import { PriceLevelsPanel, sortPriceLevelRows } from '@/components/portfolio/PriceLevelsPanel'
import StockPriceAlertPanel from '@panwatch/biz-ui/components/stock-price-alert-panel'

vi.mock('@panwatch/api', async importOriginal => {
  const actual = await importOriginal<typeof import('@panwatch/api')>()
  return {
    ...actual,
    fetchAPI: vi.fn(),
    portfolioApi: { ...actual.portfolioApi, priceLevels: vi.fn() },
    stocksApi: { ...actual.stocksApi, list: vi.fn() },
  }
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

const row = (overrides: Partial<HoldingsPriceLevel> = {}): HoldingsPriceLevel => ({
  stock_id: 1, symbol: '2330', market: 'TW', name: '虛構公司', current_price: 100,
  quote_time: '2026-12-23T10:00:00+08:00', as_of_date: '2026-12-22',
  kline_source: 'yahoo', formula_version: 'test',
  support: { lower: 90, upper: 94, lower_basis: '20 日低點', upper_basis: '20 日低點 + 1×ATR' },
  stop: { value: 85, basis: '20 日低點 − 2×ATR' },
  pressure1: { value: 110, basis: '5 日高點' }, pressure2: { value: 120, basis: '20 日高點' },
  distance_to_stop_pct: 15, status: 'ok', reason: null, stop_state: 'above_stop',
  stop_message: null,
  accounts: [{ account_id: 1, account_name: '虛構帳戶', quantity: 10, cost_price: 80, pnl_pct: 25 }],
  ...overrides,
})

describe('PriceLevelsPanel', () => {
  it('waits until expanded before fetching, then renders and expands account details', async () => {
    vi.mocked(portfolioApi.priceLevels).mockResolvedValue({ items: [row()] })
    const user = userEvent.setup()
    render(<PriceLevelsPanel />)

    expect(portfolioApi.priceLevels).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: '展开价位参考' }))
    expect((await screen.findAllByText('虛構公司')).length).toBeGreaterThan(0)
    expect(portfolioApi.priceLevels).toHaveBeenCalledTimes(1)
    expect(document.body.textContent).not.toContain('2026-12-23T10:00:00')
    await user.click(screen.getByRole('button', { name: '账户成本与损益' }))
    expect((await screen.findAllByText('虛構帳戶')).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/成本: 80/).length).toBeGreaterThan(0)
  })

  it('shows empty, loading, whole-request error with retry, and per-symbol failure states', async () => {
    let resolve!: (value: { items: HoldingsPriceLevel[] }) => void
    vi.mocked(portfolioApi.priceLevels).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const user = userEvent.setup()
    const view = render(<PriceLevelsPanel />)
    await user.click(screen.getByRole('button', { name: '展开价位参考' }))
    expect(screen.getByRole('status').textContent).toContain('正在获取持仓价位参考')
    resolve({ items: [] })
    expect((await screen.findAllByText('目前没有股票或 ETF 持仓。')).length).toBe(1)

    view.unmount()
    vi.mocked(portfolioApi.priceLevels).mockRejectedValueOnce(new Error('offline'))
    vi.mocked(portfolioApi.priceLevels).mockResolvedValueOnce({
      items: [row({ status: 'unavailable', reason: '日 K 不足', stop: { value: null, basis: null }, stop_state: 'unknown' })],
    })
    render(<PriceLevelsPanel />)
    await user.click(screen.getByRole('button', { name: '展开价位参考' }))
    expect((await screen.findByRole('alert')).textContent).toContain('价位参考加载失败')
    await user.click(screen.getByRole('button', { name: '重试' }))
    expect((await screen.findAllByText('日 K 不足')).length).toBeGreaterThan(0)
    expect(screen.getAllByText('无法计算').length).toBeGreaterThan(0)
  })

  it('names the backup source and how many days it filled', async () => {
    vi.mocked(portfolioApi.priceLevels).mockResolvedValue({ items: [row({ kline_filled: [{ source: 'finmind', days: 2 }] })] })
    const user = userEvent.setup()
    render(<PriceLevelsPanel />)
    await user.click(screen.getByRole('button', { name: '展开价位参考' }))
    expect((await screen.findAllByText(/yahoo＋finmind 补 2 天/)).length).toBeGreaterThan(0)
  })

  it('sorts broken, near, normal, then unavailable rows in urgency order', () => {
    const ordered = sortPriceLevelRows([
      row({ symbol: 'MISS', status: 'unavailable', stop_state: 'unknown' }),
      row({ symbol: 'NORMAL', stop_state: 'above_stop' }),
      row({ symbol: 'NEAR', stop_state: 'near_stop' }),
      row({ symbol: 'BROKEN', stop_state: 'below_stop' }),
    ])
    expect(ordered.map(item => item.symbol)).toEqual(['BROKEN', 'NEAR', 'NORMAL', 'MISS'])
  })
})

it('prefills a stop alert and waits for explicit confirmation before creating it', async () => {
  vi.mocked(stocksApi.list).mockResolvedValue([{ id: 7, symbol: '2330', name: '虛構公司', market: 'TW' }] as never)
  vi.mocked(fetchAPI).mockImplementation(async path => path === '/channels' ? [] : [])
  const user = userEvent.setup()
  render(<StockPriceAlertPanel mode="preset" presetPrice={85} stockId={7} symbol="2330" market="TW" stockName="虛構公司" triggerLabel="設提醒" />)

  await user.click(screen.getByRole('button', { name: '設提醒' }))
  const dialog = await screen.findByRole('dialog', { name: '新建提醒规则' })
  expect(within(dialog).getAllByRole('spinbutton').map(input => (input as HTMLInputElement).value)).toContain('85')
  expect(fetchAPI).not.toHaveBeenCalledWith('/price-alerts', expect.objectContaining({ method: 'POST' }))

  await user.click(within(dialog).getByRole('button', { name: '保存规则' }))
  await waitFor(() => expect(fetchAPI).toHaveBeenCalledWith('/price-alerts', expect.objectContaining({ method: 'POST' })))
  const payload = JSON.parse(String(vi.mocked(fetchAPI).mock.calls.find(([path, options]) => path === '/price-alerts' && options?.method === 'POST')?.[1]?.body))
  expect(payload.condition_group.items).toEqual([{ type: 'price', op: '<=', value: 85 }])
  expect(payload.expire_at).toBeTruthy()
})
