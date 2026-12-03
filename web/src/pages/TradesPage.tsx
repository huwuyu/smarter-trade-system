/**
 * 交易页（S1 持仓 / S8 交易记录 / S9 批量操作 / S10 分析）。
 * tab 状态走 URL，刷新与前进后退保持原位（与旧版 ?tab= 语义一致）。
 */
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { AppShell } from '@/components/AppShell'
import { Tabs } from '@/components/Tabs'
import { api } from '@/lib/api'
import PositionsTab from './trades/PositionsTab'
import RecordsTab from './trades/RecordsTab'
import BatchTab from './trades/BatchTab'
import AnalysisTab from './trades/AnalysisTab'

const TABS = [
  { key: 'positions', label: '持仓' },
  { key: 'records', label: '交易记录' },
  { key: 'batch', label: '批量操作' },
  { key: 'analysis', label: '分析' },
]

export default function TradesPage() {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') || 'positions'
  const [nonce, setNonce] = useState(0)
  // 副标题由子页面回填：父级再请求一次 /portfolio 会与 PositionsTab 重复打接口。
  const [subtitle, setSubtitle] = useState<string | undefined>(undefined)

  const changeTab = (key: string) => {
    const next = new URLSearchParams(params)
    next.set('tab', key)
    setParams(next, { replace: true })
  }

  const refresh = () => {
    api.refresh().catch(() => undefined)
    setNonce((n) => n + 1)
  }

  return (
    <AppShell title="交易" subtitle={subtitle} onRefresh={refresh}>
      <div className="space-y-6">
        <Tabs items={TABS} active={tab} onChange={changeTab} />
        {tab === 'positions' ? (
          <PositionsTab
            nonce={nonce}
            onSubtitle={setSubtitle}
            onChanged={() => setNonce((n) => n + 1)}
          />
        ) : null}
        {tab === 'records' ? <RecordsTab nonce={nonce} onChanged={() => setNonce((n) => n + 1)} /> : null}
        {tab === 'batch' ? <BatchTab onDone={() => setNonce((n) => n + 1)} /> : null}
        {tab === 'analysis' ? <AnalysisTab /> : null}
      </div>
    </AppShell>
  )
}
