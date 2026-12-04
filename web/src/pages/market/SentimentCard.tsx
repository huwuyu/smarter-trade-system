/**
 * 涨停 / 连板复盘（RQ-03）：大盘页复盘卡 + 个股页红榜上方的 3 个汇总数。
 *
 * - 整卡降级：任一涨停池失败时显示「数据暂不可用」，不渲染部分数字；
 * - 涨停为 0 家：空态文案，不渲染 0 值空表；
 * - 脚注必须写明样本范围（ST / 北交所 / 20cm），由后端 scope 字段输出。
 */
import { api } from '@/lib/api'
import { useAsync } from '@/hooks/useAsync'
import { Card, CardHeader, EmptyState, LoadingRows, Skeleton } from '@/components/ui'
import { classNames } from '@/lib/format'
import type { SentimentResponse } from '@/types/api'

const LADDER_KEYS = ['1板', '2板', '3板+'] as const

function fmtRate(value: number | null | undefined): string {
  return value === null || value === undefined ? '—' : `${value.toFixed(1)}%`
}

export function useSentiment(nonce: number) {
  return useAsync(() => api.sentiment(), [nonce])
}

/** 个股页红榜上方的 3 个汇总数（涨停家数 / 最高连板 / 炸板率）。 */
export function SentimentSummary({ nonce }: { readonly nonce: number }) {
  const sentiment = useSentiment(nonce)
  if (sentiment.loading && !sentiment.data) return <Skeleton className="h-[64px]" />

  const data = sentiment.data
  const unavailable = !data || data.status === 'unavailable' || !data.metrics
  const items = [
    { label: '涨停家数', value: unavailable ? '—' : String(data!.metrics!.limit_up) },
    { label: '最高连板', value: unavailable ? '—' : `${data!.metrics!.max_board} 板` },
    { label: '炸板率', value: unavailable ? '—' : fmtRate(data!.metrics!.blast_rate) },
  ]

  return (
    <div className="grid grid-cols-3 gap-3" title={unavailable ? '涨停池数据暂不可用' : data?.scope}>
      {items.map((item) => (
        <div key={item.label} className="rounded-card border border-hairline bg-card px-4 py-3 flex items-baseline justify-between">
          <span className="text-label text-ink-2 nowrap">{item.label}</span>
          <span className="text-kpi-sm tnum text-ink nowrap">{item.value}</span>
        </div>
      ))}
    </div>
  )
}

export default function SentimentCard({ nonce }: { readonly nonce: number }) {
  const sentiment = useSentiment(nonce)

  if (sentiment.loading && !sentiment.data) {
    return <LoadingRows rows={5} />
  }
  if (sentiment.error) {
    return (
      <Card>
        <CardHeader title="涨停 / 连板复盘" subtitle="数据暂不可用" />
      </Card>
    )
  }
  return <SentimentBody data={sentiment.data!} />
}

function SentimentBody({ data }: { readonly data: SentimentResponse }) {
  const subtitle = `${data.trade_date} · ${data.as_of}`

  if (data.status === 'unavailable' || !data.metrics) {
    return (
      <Card>
        <CardHeader title="涨停 / 连板复盘" subtitle={subtitle} />
        <EmptyState title="数据暂不可用" hint={data.reason ? `上游：${data.reason}` : '涨停池接口暂未返回'} />
      </Card>
    )
  }

  if (data.status === 'empty' || data.metrics.limit_up === 0) {
    return (
      <Card>
        <CardHeader title="涨停 / 连板复盘" subtitle={subtitle} />
        <EmptyState title="今日暂无涨停" hint="非交易时段或当日无涨停样本；空值不计为 0 家。" />
      </Card>
    )
  }

  const { metrics } = data
  const maxLadder = Math.max(1, ...LADDER_KEYS.map((key) => metrics.ladder[key]))

  return (
    <Card>
      <CardHeader title="涨停 / 连板复盘" subtitle={subtitle} />
      <div className="grid grid-cols-3 gap-3 mb-4">
        <Metric label="涨停家数" value={String(metrics.limit_up)} />
        <Metric label="最高连板" value={`${metrics.max_board} 板`} />
        <Metric label="炸板率" value={fmtRate(metrics.blast_rate)} hint={`炸板 ${metrics.blast_count} 家`} />
      </div>

      <div className="text-label text-ink-2 mb-2">连板梯队</div>
      <div className="space-y-2">
        {LADDER_KEYS.map((key) => {
          const count = metrics.ladder[key]
          return (
            <div key={key} className="flex items-center gap-3">
              <span className="text-label text-ink-2 w-10 nowrap">{key}</span>
              <div className="flex-1 h-2 rounded-full bg-sunken overflow-hidden">
                <div className="h-full bg-up" style={{ width: `${(count / maxLadder) * 100}%` }} />
              </div>
              <span className={classNames('text-label tnum w-8 text-right nowrap', count ? 'text-ink' : 'text-ink-3')}>
                {count}
              </span>
            </div>
          )
        })}
      </div>

      <p className="text-micro text-ink-3 leading-relaxed mt-4">{data.scope}</p>
    </Card>
  )
}

function Metric({ label, value, hint }: { readonly label: string; readonly value: string; readonly hint?: string }) {
  return (
    <div className="rounded-card border border-hairline bg-subtle px-3 py-2.5 min-w-0">
      <div className="text-micro text-ink-3 nowrap">{label}</div>
      <div className="text-kpi-sm tnum text-ink nowrap mt-1">{value}</div>
      {hint ? <div className="text-micro text-ink-3 tnum nowrap mt-0.5">{hint}</div> : null}
    </div>
  )
}
