import { useEffect, useMemo, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, RefreshCw } from 'lucide-react'
import { portfolioApi, type HoldingsPriceLevel } from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { useTranslation } from 'react-i18next'
import { PriceLevelsContent } from './PriceLevelsPanelContent'

type LoadState = 'idle' | 'loading' | 'ready' | 'error'

function urgency(row: HoldingsPriceLevel): number {
  if (row.stop_state === 'below_stop') return 0
  if (row.stop_state === 'near_stop') return 1
  return row.status === 'unavailable' ? 3 : 2
}

export function sortPriceLevelRows(rows: HoldingsPriceLevel[]): HoldingsPriceLevel[] {
  return [...rows].sort((a, b) => urgency(a) - urgency(b)
    || a.market.localeCompare(b.market) || a.symbol.localeCompare(b.symbol))
}

export function PriceLevelsPanel(props: { onAlertChanged?: () => void }) {
  const { t } = useTranslation('configuration')
  const tr = (key: string, options?: Record<string, unknown>) =>
    (t as unknown as (key: string, options?: Record<string, unknown>) => string)(`stocksPage.priceLevels.${key}`, options)
  const [expanded, setExpanded] = useState(false)
  const [state, setState] = useState<LoadState>('idle')
  const [items, setItems] = useState<HoldingsPriceLevel[]>([])
  const [details, setDetails] = useState<Set<string>>(new Set())
  const requested = useRef(false)
  const rows = useMemo(() => sortPriceLevelRows(items), [items])
  const load = async () => {
    setState('loading')
    try { setItems((await portfolioApi.priceLevels()).items || []); setState('ready') }
    catch { setState('error') }
  }
  useEffect(() => {
    if (expanded && state === 'idle' && !requested.current) {
      requested.current = true
      void load()
    }
  }, [expanded, state])
  const toggleDetails = (row: HoldingsPriceLevel) => setDetails(previous => {
    const next = new Set(previous)
    const key = `${row.market}:${row.symbol}`
    next.has(key) ? next.delete(key) : next.add(key)
    return next
  })

  return (
    <section className="card min-w-0 overflow-hidden" aria-labelledby="price-levels-title">
      <header className="flex min-w-0 flex-col gap-2 p-3 sm:p-4">
        <div className="flex min-w-0 items-center justify-between gap-2">
          <h2 id="price-levels-title" className="min-w-0 break-words text-sm font-semibold sm:text-base">{tr('title')}</h2>
          <div className="flex shrink-0 flex-wrap justify-end gap-2">
          {expanded && state === 'ready' && <Button type="button" variant="ghost" size="sm" onClick={() => void load()}><RefreshCw className="h-4 w-4" />{tr('refresh')}</Button>}
          <Button type="button" variant="secondary" size="sm" className="shrink-0" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
            {expanded ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
            {tr(expanded ? 'collapse' : 'expand')}
          </Button>
          </div>
        </div>
        <p className="break-words text-xs leading-relaxed text-muted-foreground sm:text-sm">{tr('disclosure')}</p>
      </header>
      {expanded && <PriceLevelsContent state={state} rows={rows} tr={tr} retry={() => void load()} details={details} toggleDetails={toggleDetails} onAlertChanged={props.onAlertChanged} />}
    </section>
  )
}
