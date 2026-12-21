import { useEffect } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import InteractiveKline from '@panwatch/biz-ui/components/InteractiveKline'
import KlineAttribution from '@panwatch/biz-ui/components/kline-attribution'
import { parseKlineInterval } from '@panwatch/biz-ui/components/interactive-kline-utils'

/** K 線獨立頁面：不受彈窗大小限制，圖高另外記住。 */
export default function KlinePage() {
  const { t } = useTranslation('bizUi')
  const { market = '', symbol = '' } = useParams()
  const [searchParams] = useSearchParams()
  const name = searchParams.get('name')
  const heading = name ? `${name}（${symbol}）` : symbol

  useEffect(() => {
    const previous = document.title
    document.title = `${heading} · PanWatch`
    return () => { document.title = previous }
  }, [heading])

  return (
    <section aria-labelledby="kline-page-title">
      <h1 id="kline-page-title" className="mb-3 text-[18px] font-bold text-foreground">
        {t('klineModal.title', { symbol: heading })}
      </h1>
      <InteractiveKline
        fullPage
        symbol={symbol}
        market={market.toUpperCase()}
        initialInterval={parseKlineInterval(searchParams.get('interval'))}
      />
      <KlineAttribution />
    </section>
  )
}
