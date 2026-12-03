/** 行情页：一级 tab 全球/大A/期货；大A 下二级 tab 大盘/板块/个股/债券。 */
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { AppShell } from '@/components/AppShell'
import { Tabs } from '@/components/Tabs'
import { api } from '@/lib/api'
import IndexTab from './market/IndexTab'
import SectorTab from './market/SectorTab'
import StocksTab from './market/StocksTab'
import GlobalTab from './market/GlobalTab'
import FuturesTab from './market/FuturesTab'

const MARKETS = [
  { key: 'global', label: '全球' },
  { key: 'a', label: '大A' },
  { key: 'futures', label: '期货' },
]

const A_SUBS = [
  { key: 'index', label: '大盘' },
  { key: 'sectors', label: '板块' },
  { key: 'stocks', label: '个股' },
  { key: 'bonds', label: '债券' },
]

export default function MarketPage() {
  const [params, setParams] = useSearchParams()
  const market = params.get('market') || 'a'
  const sub = params.get('sub') || 'index'
  const [nonce, setNonce] = useState(0)

  const setMarket = (key: string) => {
    const next = new URLSearchParams(params)
    next.set('market', key)
    if (key === 'a') next.set('sub', sub || 'index')
    else next.delete('sub')
    setParams(next, { replace: true })
  }

  const setSub = (key: string) => {
    const next = new URLSearchParams(params)
    next.set('market', 'a')
    next.set('sub', key)
    setParams(next, { replace: true })
  }

  const refresh = () => {
    api.refresh().catch(() => undefined)
    setNonce((n) => n + 1)
  }

  return (
    <AppShell title="行情" subtitle={subtitleFor(market, sub)} onRefresh={refresh}>
      <div className="space-y-5">
        <div className="flex items-center justify-between gap-4">
          <Tabs items={MARKETS} active={market} onChange={setMarket} />
          {market === 'a' ? <Tabs items={A_SUBS} active={sub} onChange={setSub} variant="secondary" /> : null}
        </div>
        {market === 'global' ? <GlobalTab nonce={nonce} /> : null}
        {market === 'futures' ? <FuturesTab nonce={nonce} /> : null}
        {market === 'a' && sub === 'index' ? <IndexTab nonce={nonce} /> : null}
        {market === 'a' && sub === 'sectors' ? <SectorTab nonce={nonce} /> : null}
        {market === 'a' && sub === 'stocks' ? <StocksTab nonce={nonce} /> : null}
        {market === 'a' && sub === 'bonds' ? <BondPlaceholder /> : null}
      </div>
    </AppShell>
  )
}

function subtitleFor(market: string, sub: string): string {
  if (market === 'global') return '全球主要指数 · 腾讯 / 新浪'
  if (market === 'futures') return '期货与大宗商品 · 新浪'
  const map: Record<string, string> = {
    index: 'A股大盘 · 指数与行业强弱',
    sectors: 'A股板块 · 行业热力与涨跌榜',
    stocks: 'A股个股 · 红榜 / 黑榜 / 蓄势',
    bonds: 'A股债券 · 数据源待接入',
  }
  return map[sub] ?? 'A股行情'
}

function BondPlaceholder() {
  return (
    <div className="card flex flex-col items-center justify-center px-6 py-16 text-center">
      <p className="text-body text-ink-2">债券页签尚未接入数据源</p>
      <p className="text-label text-ink-3 mt-2 max-w-md leading-relaxed">
        场外基金持有的债券已在「交易 · 持仓」的基金穿透里按季度披露；
        交易所债券行情需要单独的数据源，接入后再补这一屏。
      </p>
    </div>
  )
}
