import { Fragment } from 'react'
import { RefreshCw } from 'lucide-react'
import { type HoldingsPriceLevel } from '@panwatch/api'
import StockPriceAlertPanel from '@panwatch/biz-ui/components/stock-price-alert-panel'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { marketSignTextClass } from '@/lib/market-colors'
import { formatDateTime } from '@/lib/utils'

type Translate = (key: string, options?: Record<string, unknown>) => string
type DetailsToggle = (row: HoldingsPriceLevel) => void

function price(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? '—' : new Intl.NumberFormat(undefined, { maximumFractionDigits: 4 }).format(value)
}

function basisLabel(value: string | null, tr: Translate): string {
  const keys: Record<string, string> = {
    '5 日低點': 'low5', '20 日低點': 'low20', '60 日低點': 'low60',
    '5 日高點': 'high5', '20 日高點': 'high20', '60 日高點': 'high60',
    MA20: 'ma20', MA60: 'ma60', '20 日低點 + 1×ATR': 'low20Atr',
    '20 日低點 − 2×ATR': 'stop20Atr', '基準日收盤價 − 3×ATR（停損上限）': 'stopCap',
    '基準日收盤價 + 2×ATR': 'currentPlusTwoAtr', '壓力一 + 2×ATR': 'pressureOnePlusTwoAtr',
  }
  const key = value ? keys[value] : undefined
  return key ? tr(`formulaBasis.${key}`) : value || ''
}

function level(value: number | null, basis: string | null, unavailable: string, tr: Translate): string {
  if (value == null) return unavailable
  const label = basisLabel(basis, tr)
  return label ? `${price(value)} · ${label}` : price(value)
}

function klineSource(row: HoldingsPriceLevel, tr: Translate): string {
  if (!row.kline_source) return ''
  return [row.kline_source, ...(row.kline_filled ?? []).map(item => tr('klineFilled', item))].join(tr('klineSourceJoin'))
}

// 只有日期的報價時間照原樣顯示，避免被補上不存在的時刻
function quoteTime(value: string | null): string {
  return (value?.includes('T') && formatDateTime(value)) || value || '—'
}

function supportRange(row: HoldingsPriceLevel): string {
  const { lower, upper } = row.support
  return upper == null ? price(lower) : `${price(lower)}–${price(upper)}`
}

function distance(value: number | null): string {
  return value == null || !Number.isFinite(value) ? '—' : `${value.toFixed(1)}%`
}

// 停損狀態是警示，不用漲跌色：台股配色下跌破會變成綠色
function stopStateClass(row: HoldingsPriceLevel): string {
  if (row.stop_state === 'below_stop') return 'font-semibold text-destructive'
  if (row.stop_state === 'near_stop') return 'font-semibold text-amber-700 dark:text-amber-400'
  return 'text-muted-foreground'
}

export function PriceLevelsContent(props: {
  state: 'idle' | 'loading' | 'ready' | 'error'
  rows: HoldingsPriceLevel[]
  tr: Translate
  retry: () => void
  details: Set<string>
  toggleDetails: DetailsToggle
  onAlertChanged?: () => void
}) {
  const { state, rows, tr } = props
  if (state === 'loading') return <p className="py-5 text-center text-sm text-muted-foreground" role="status">{tr('loading')}</p>
  if (state === 'error') return <ErrorState tr={tr} retry={props.retry} />
  if (state !== 'ready') return null
  if (rows.length === 0) return <p className="py-5 text-center text-sm text-muted-foreground">{tr('empty')}</p>
  return <PriceLevelResults {...props} />
}

function ErrorState(props: { tr: Translate; retry: () => void }) {
  return (
    <div className="flex flex-wrap items-center justify-center gap-3 py-5" role="alert">
      <span className="text-sm text-destructive">{props.tr('error')}</span>
      <Button type="button" size="sm" variant="secondary" onClick={props.retry}>
        <RefreshCw className="h-3.5 w-3.5" />{props.tr('retry')}
      </Button>
    </div>
  )
}

function PriceLevelResults(props: {
  rows: HoldingsPriceLevel[]
  tr: Translate
  details: Set<string>
  toggleDetails: DetailsToggle
  onAlertChanged?: () => void
}) {
  return (
    <div className="min-w-0 border-t border-border/50 p-3 sm:p-4">
      <div className="hidden min-[1280px]:block"><DesktopTable {...props} /></div>
      <div className="grid min-w-0 grid-cols-1 gap-3 min-[1280px]:hidden"><PriceLevelCards {...props} /></div>
    </div>
  )
}

function DesktopTable(props: {
  rows: HoldingsPriceLevel[]; tr: Translate; details: Set<string>
  toggleDetails: DetailsToggle; onAlertChanged?: () => void
}) {
  const { rows, tr } = props
  const columns = ['holding', 'current', 'stop', 'support', 'pressure1', 'status', 'baseDate']
  const widths = ['15%', '10%', '13%', '15%', '17%', '13%', '9%']
  return (
    <>
      <table className="w-full table-fixed text-left text-xs">
        <thead className="text-muted-foreground"><tr className="border-b border-border/50">
          {columns.map((column, index) => <th key={column} className="p-2" style={{ width: widths[index] }}>{column === 'pressure1' ? `${tr('pressure1')} / ${tr('pressure2')}` : tr(column)}</th>)}
          <th className="w-[8%] p-2" />
        </tr></thead>
        <tbody>{rows.map(row => {
          const key = `${row.market}:${row.symbol}`
          return <Fragment key={key}>
            <DesktopRow row={row} {...props} />
            {props.details.has(key) && <tr><td colSpan={columns.length + 1} className="px-2 pb-3"><DetailBlock row={row} tr={tr} /></td></tr>}
          </Fragment>
        })}</tbody>
      </table>
    </>
  )
}

function DesktopRow(props: {
  row: HoldingsPriceLevel; tr: Translate; details: Set<string>
  toggleDetails: DetailsToggle; onAlertChanged?: () => void
}) {
  const { row, tr } = props
  const key = `${row.market}:${row.symbol}`
  const opened = props.details.has(key)
  const dangerClass = stopStateClass(row)
  return (
    <tr className="border-b border-border/30 align-top last:border-0">
      <td className="p-2"><button type="button" className="w-full min-w-0 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring" aria-expanded={opened} onClick={() => props.toggleDetails(row)}><span className="block break-words font-medium">{row.name}</span><span className="font-mono text-muted-foreground">{row.market}:{row.symbol}</span></button></td>
      <td className="p-2 font-mono">{price(row.current_price)}<span className="mt-1 block break-all font-sans text-[10px] text-muted-foreground">{quoteTime(row.quote_time)}</span></td>
      <td className="p-2 font-mono">{level(row.stop.value, row.stop.basis, tr('noStop'), tr)}<span className={`mt-1 block font-sans ${dangerClass}`}>{tr(row.stop_state)}{row.distance_to_stop_pct == null ? '' : ` · ${distance(row.distance_to_stop_pct)}`}</span></td>
      <td className="p-2 font-mono">{supportRange(row)}</td>
      <td className="break-words p-2 font-mono">{level(row.pressure1.value, row.pressure1.basis, tr('noStop'), tr)}<br />{level(row.pressure2.value, row.pressure2.basis, tr('noStop'), tr)}</td>
      <td className="p-2"><span className="block break-words">{tr(row.status)}</span>{row.stop_message && <span className={`mt-1 block break-words ${dangerClass}`}>{row.stop_message}</span>}{row.reason && <span className="mt-1 block break-words text-muted-foreground">{row.reason}</span>}</td>
      <td className="p-2 font-mono">{row.as_of_date || '—'}</td>
      <td className="p-2">{row.stop.value != null && <AlertButton row={row} tr={tr} onChanged={props.onAlertChanged} />}</td>
    </tr>
  )
}

function PriceLevelCards(props: {
  rows: HoldingsPriceLevel[]; tr: Translate; details: Set<string>
  toggleDetails: DetailsToggle; onAlertChanged?: () => void
}) {
  return <>{props.rows.map(row => <PriceLevelCard key={`${row.market}:${row.symbol}`} row={row} {...props} />)}</>
}

function PriceLevelCard(props: {
  row: HoldingsPriceLevel; tr: Translate; details: Set<string>
  toggleDetails: DetailsToggle; onAlertChanged?: () => void
}) {
  const { row, tr } = props
  const key = `${row.market}:${row.symbol}`
  const opened = props.details.has(key)
  return (
    <article className="min-w-0 rounded-lg border border-border/50 p-3">
      <div className="flex min-w-0 items-start justify-between gap-2">
        <button type="button" className="min-w-0 flex-1 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring" aria-expanded={opened} onClick={() => props.toggleDetails(row)}><span className="block break-words text-sm font-semibold">{row.name}</span><span className="font-mono text-xs text-muted-foreground">{row.market}:{row.symbol}</span></button>
        {row.stop.value != null && <AlertButton row={row} tr={tr} onChanged={props.onAlertChanged} />}
      </div>
      <CardMetrics row={row} tr={tr} />
      <button type="button" className="mt-3 rounded text-xs font-medium text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring" aria-expanded={opened} onClick={() => props.toggleDetails(row)}>{tr(opened ? 'collapse' : 'accounts')}</button>
      {opened && <DetailBlock row={row} tr={tr} />}
    </article>
  )
}

function CardMetrics(props: { row: HoldingsPriceLevel; tr: Translate }) {
  const { row, tr } = props
  const stateClass = stopStateClass(row)
  return (
    <dl className="mt-3 grid min-w-0 grid-cols-2 gap-x-3 gap-y-2 text-xs">
      <Metric label={tr('current')} value={price(row.current_price)} hint={quoteTime(row.quote_time)} />
      <Metric label={tr('baseDate')} value={row.as_of_date || '—'} hint={klineSource(row, tr) || undefined} />
      <Metric label={tr('stop')} value={level(row.stop.value, row.stop.basis, tr('noStop'), tr)} hint={`${tr(row.stop_state)}${row.distance_to_stop_pct == null ? '' : ` · ${distance(row.distance_to_stop_pct)}`}`} hintClass={stateClass} />
      <Metric label={tr('support')} value={supportRange(row)} hint={basisLabel(row.support.lower_basis, tr) || undefined} />
      <Metric label={tr('pressure1')} value={level(row.pressure1.value, row.pressure1.basis, tr('noStop'), tr)} />
      <Metric label={tr('pressure2')} value={level(row.pressure2.value, row.pressure2.basis, tr('noStop'), tr)} />
      <Metric label={tr('status')} value={tr(row.status)} hint={row.stop_message || row.reason || undefined} hintClass={stateClass} />
    </dl>
  )
}

function Metric(props: { label: string; value: string; hint?: string; hintClass?: string }) {
  return <div className="min-w-0"><dt className="text-[10px] text-muted-foreground">{props.label}</dt><dd className="break-words font-mono leading-snug">{props.value}</dd>{props.hint && <dd className={`mt-0.5 break-words text-[10px] leading-snug ${props.hintClass || 'text-muted-foreground'}`}>{props.hint}</dd>}</div>
}

function DetailBlock(props: { row: HoldingsPriceLevel; tr: Translate }) {
  const { row, tr } = props
  return (
    <div className="mt-3 min-w-0 rounded-md bg-accent/20 p-3 text-xs">
      <p className="break-words"><b>{tr('klineSource')}:</b> {klineSource(row, tr) || '—'} · <b>{tr('quoteTime')}:</b> {quoteTime(row.quote_time)}</p>
      <p className="mt-1 break-words"><b>{tr('support')}:</b> {level(row.support.lower, row.support.lower_basis, tr('noStop'), tr)} {row.support.upper != null && ` – ${level(row.support.upper, row.support.upper_basis, tr('noStop'), tr)}`}</p>
      {row.reason && <p className="mt-1 break-words">{tr('reason')}: {row.reason}</p>}
      <AccountDetails accounts={row.accounts} tr={tr} />
    </div>
  )
}

function AccountDetails(props: { accounts: HoldingsPriceLevel['accounts']; tr: Translate }) {
  const { accounts, tr } = props
  return (
    <><h3 className="mt-3 font-semibold">{tr('accounts')}</h3>{accounts.length === 0 ? <p className="mt-1 text-muted-foreground">—</p> : <ul className="mt-1 space-y-1">{accounts.map(account => <li key={`${account.account_id}-${account.account_name}`} className="flex min-w-0 flex-wrap gap-x-2 break-words"><span>{account.account_name}</span><span>{tr('quantity')}: {account.quantity}</span><span>{tr('cost')}: {price(account.cost_price)}</span><span className={marketSignTextClass(account.pnl_pct)}>{tr('pnl')}: {account.pnl_pct == null ? '—' : `${account.pnl_pct.toFixed(2)}%`}</span></li>)}</ul>}</>
  )
}

function AlertButton(props: { row: HoldingsPriceLevel; tr: Translate; onChanged?: () => void }) {
  const { row, tr } = props
  return <StockPriceAlertPanel mode="preset" presetPrice={row.stop.value || undefined} triggerLabel={tr('setAlert')} formDescription={tr('alertHint')} stockId={row.stock_id} symbol={row.symbol} market={row.market} stockName={row.name} onChanged={props.onChanged} />
}
