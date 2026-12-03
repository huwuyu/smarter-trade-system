/**
 * 技术面诊断面板：上段「本地规则」常驻，下段「AI 诊断」按需生成。
 *
 * 版式对齐 Stitch 稿「个股详情 · AI 技术面诊断全宽面板」，但按使用习惯改为**上下两段**：
 * - 本地规则：进页面即算，结论 + 决策闸门链 + 结构化报告，永远在最上面；
 * - AI 诊断：点按钮才调大模型，结果只出现在本地之下，**闸门链只属于本地**
 *   （闸门是确定性规则，跟模型无关，放到 AI 段里会让人误以为是模型判的）。
 *
 * 本次改版约束（来自使用反馈）：
 * - 闸门链用固定列网格对齐（节点号 / 名称 / 结论三列各自成列），不再让「通过」跟在名字后面漂移；
 * - 右侧报告不再限高内滚，页面整体滚动，一次看全；
 * - 决策条永远带三价：闸门没放行时显示「参考计划」，而不是一排「—」；
 * - 已持仓的标的额外给持仓视角（成本 / 浮盈 / 防守位 / 建议）。
 */
import { useMemo } from 'react'
import { Button, Card, Chip, Notice, Skeleton } from '@/components/ui'
import { classNames, fmtNum, fmtPct, fmtPctPlain } from '@/lib/format'
import { IconDownload, IconRefresh } from '@/components/Icons'

export interface GateNode {
  readonly node: string
  readonly name: string
  readonly passed: boolean
  readonly detail: string
}

export interface PricePlan {
  readonly entry?: number | null
  readonly stop?: number | null
  readonly target?: number | null
  readonly rr?: number | null
  readonly expectancy_R?: number | null
  readonly stop_pct?: number | null
  readonly target_basis?: string
  readonly win_rate_prior?: number | null
  readonly within_rules?: {
    readonly stop_pct_ok?: boolean
    readonly rr_ok?: boolean
    readonly expectancy_ok?: boolean
  }
}

export interface PositionView {
  readonly held: boolean
  readonly quantity: number
  readonly cost: number
  readonly close?: number | null
  readonly pnl_pct?: number | null
  readonly pnl_amount?: number | null
  readonly stop?: number | null
  readonly stop_vs_cost_pct?: number | null
  readonly below_stop?: boolean
  readonly view: string
  readonly view_cn: string
  readonly advice: string
}

export interface AIDecision {
  readonly action?: string
  readonly label?: string
  readonly node?: string
  readonly reasons?: string[]
  readonly trace?: GateNode[]
  readonly direction?: string
  readonly confidence?: number
  readonly entry?: number | null
  readonly stop?: number | null
  readonly target?: number | null
  readonly rr?: number | null
  readonly expectancy_R?: number | null
  readonly stop_pct?: number | null
  readonly plan_kind?: 'executable' | 'reference' | 'none'
  readonly reference?: PricePlan | null
  readonly position?: PositionView | null
}

export interface AIDiagnosisPayload {
  readonly engine: string
  readonly markdown: string
  readonly decision: AIDecision | null
  readonly elapsed?: number | null
  readonly at?: string
  readonly source?: string
  readonly model?: string
  readonly fallbackReason?: string[]
  readonly position?: { quantity: number; cost: number; name?: string } | null
}

export interface AIDiagnosisPanelProps {
  readonly symbol: string
  readonly local: AIDiagnosisPayload | null
  readonly localLoading: boolean
  readonly localError: string | null
  readonly ai: AIDiagnosisPayload | null
  readonly aiLoading: boolean
  readonly aiError: string | null
  readonly onRunAI: () => void
}

function actionTone(action?: string): 'up' | 'down' | 'warn' | 'neutral' {
  if (!action) return 'neutral'
  if (action.startsWith('buy')) return 'up'
  if (action.startsWith('sell') || action.startsWith('exit')) return 'down'
  if (action.includes('wait') || action.includes('block')) return 'warn'
  return 'neutral'
}

const TONE_CLASS = {
  up: 'bg-up-soft text-up border-up-line',
  down: 'bg-down-soft text-down border-down-line',
  warn: 'bg-warn-soft text-warn border-warn-line',
  neutral: 'bg-sunken text-ink-2 border-hairline',
} as const

const CN_NUM = '一二三四五六七八九十'

interface ReportBlock {
  readonly kind: 'item' | 'quote' | 'gap'
  readonly text: string
}

interface ReportSection {
  readonly title: string
  readonly order: string
  readonly blocks: ReportBlock[]
}

/** 把 markdown 拆成「节 → 条目」；表格与闸门链重复，跳过。 */
function parseReport(markdown: string): ReportSection[] {
  const sections: ReportSection[] = []
  let current: ReportSection | null = null
  const push = (block: ReportBlock) => {
    if (!current) {
      current = { title: '', order: '', blocks: [] }
      sections.push(current)
    }
    current.blocks.push(block)
  }
  for (const raw of markdown.split('\n')) {
    const line = raw.replace(/\*\*/g, '').trimEnd()
    if (!line.trim()) {
      if (current && current.blocks.length && current.blocks[current.blocks.length - 1].kind !== 'gap') {
        current.blocks.push({ kind: 'gap', text: '' })
      }
      continue
    }
    if (line.trimStart().startsWith('|') || /^[-: ]+\|/.test(line.trim())) continue
    if (line.startsWith('## ')) {
      const heading = line.slice(3).trim()
      const match = heading.match(/^([一二三四五六七八九十]+)、(.+)$/)
      current = { title: match ? match[2] : heading, order: match ? match[1] : '', blocks: [] }
      sections.push(current)
      continue
    }
    const text = line.trimStart()
    if (text.startsWith('> ')) push({ kind: 'quote', text: text.slice(2) })
    else if (text.startsWith('- ')) push({ kind: 'item', text: text.slice(2) })
    else push({ kind: 'item', text })
  }
  return sections.filter((section) => section.blocks.length > 0 || section.title)
}

function sectionNumber(section: ReportSection, index: number): string {
  if (section.order) return section.order
  return CN_NUM[index] ?? String(index + 1)
}

function ReportBody({ markdown }: { readonly markdown: string }) {
  const sections = useMemo(() => parseReport(markdown), [markdown])
  if (sections.length === 0) {
    return <div className="text-label text-ink-3">本次没有返回结构化报告。</div>
  }
  return (
    <div className="xl:columns-2 xl:gap-x-7">
      {sections.map((section, sectionIndex) => (
        <section key={`${section.title}-${sectionIndex}`} className="mb-4 break-inside-avoid">
          <div className="flex items-baseline gap-2 pb-1.5 mb-1.5 border-b border-hairline">
            <span className="font-mono text-[11px] text-ink-3">{sectionNumber(section, sectionIndex)}</span>
            <span className="text-[13px] font-semibold text-ink">{section.title}</span>
          </div>
          <div className="space-y-1">
            {section.blocks.map((block, index) => {
              if (block.kind === 'gap') return <div key={index} className="h-1" />
              if (block.kind === 'quote') {
                return (
                  <div
                    key={index}
                    className="text-[11px] text-warn border-l-2 border-warn-line pl-2 py-0.5 leading-relaxed"
                  >
                    {block.text}
                  </div>
                )
              }
              const [label, ...rest] = block.text.split('：')
              const hasField = rest.length > 0 && label.length <= 8
              return (
                <div key={index} className="flex gap-1.5 text-[11.5px] leading-relaxed text-ink-2">
                  <span className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-hairline-strong" />
                  <span className="min-w-0">
                    {hasField ? (
                      <>
                        <span className="text-ink-3">{label}：</span>
                        <span className="text-ink">{rest.join('：')}</span>
                      </>
                    ) : (
                      <span className="text-ink">{block.text}</span>
                    )}
                  </span>
                </div>
              )
            })}
          </div>
        </section>
      ))}
    </div>
  )
}

function Stat({
  label,
  value,
  hint,
  strong = false,
  tone,
}: {
  readonly label: string
  readonly value: string
  readonly hint?: string
  readonly strong?: boolean
  readonly tone?: 'up' | 'down' | 'warn'
}) {
  return (
    <div className="min-w-0">
      <div className="flex items-baseline gap-1">
        <span className="text-[10px] text-ink-3 nowrap">{label}</span>
        {hint ? <span className="text-[10px] text-ink-3 nowrap">{hint}</span> : null}
      </div>
      <div
        className={classNames(
          'tnum truncate',
          strong ? 'text-[15px] font-semibold' : 'text-[13px] font-medium',
          tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : tone === 'warn' ? 'text-warn' : 'text-ink',
        )}
      >
        {value}
      </div>
    </div>
  )
}

function planNumbers(decision: AIDecision | null): {
  plan: PricePlan | null
  executable: boolean
  entry?: number | null
  stop?: number | null
  target?: number | null
  rr?: number | null
  stopPct?: number | null
} {
  if (!decision) return { plan: null, executable: false }
  const executable = decision.plan_kind === 'executable' || decision.entry != null
  const plan = decision.reference ?? null
  return {
    plan,
    executable,
    entry: executable ? decision.entry ?? plan?.entry : plan?.entry,
    stop: executable ? decision.stop ?? plan?.stop : plan?.stop,
    target: executable ? decision.target ?? plan?.target : plan?.target,
    rr: executable ? decision.rr ?? plan?.rr : plan?.rr,
    stopPct: executable ? decision.stop_pct ?? plan?.stop_pct : plan?.stop_pct,
  }
}

function DecisionStrip({ decision }: { readonly decision: AIDecision | null }) {
  const tone = actionTone(decision?.action)
  const { executable, entry, stop, target, rr, stopPct } = planNumbers(decision)
  const position = decision?.position
  const reasons = (decision?.reasons ?? []).filter(Boolean)

  return (
    <div className="mt-3 rounded-[10px] border border-hairline bg-subtle p-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <span className={classNames('px-2.5 py-1 rounded-[6px] border text-[13px] font-semibold', TONE_CLASS[tone])}>
          {decision?.label ?? '—'}
        </span>
        <span className="text-[11px] text-ink-3 font-mono">node {decision?.node ?? '—'}</span>
        <span className="text-label text-ink-2 flex-1 min-w-[200px]">
          {reasons.join('；') || '无附加说明'}
        </span>
        {entry != null ? (
          <span
            className={classNames(
              'px-1.5 py-0.5 rounded border text-[10px]',
              executable
                ? 'border-primary-line bg-primary-soft text-primary'
                : 'border-warn-line bg-warn-soft text-warn',
            )}
          >
            {executable ? '条件单计划' : '参考计划 · 闸门未放行'}
          </span>
        ) : null}
      </div>

      <div className="mt-3 grid grid-cols-3 gap-x-4 gap-y-2 md:grid-cols-6">
        <Stat label="方向" value={decision?.direction ?? '—'} />
        <Stat label="入场" value={entry == null ? '—' : fmtNum(entry, 3)} />
        <Stat label="止损" value={stop == null ? '—' : fmtNum(stop, 3)} hint={stopPct == null ? undefined : `${fmtNum(stopPct, 1)}%`} />
        <Stat label="目标" value={target == null ? '—' : fmtNum(target, 3)} />
        <Stat label="盈亏比" value={rr == null ? '—' : fmtNum(rr, 2)} />
        <Stat label="置信度" value={decision?.confidence == null ? '—' : fmtNum(decision.confidence, 0)} />
      </div>

      {position ? (
        <div className="mt-3 pt-2.5 border-t border-hairline flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ink-2">
          <span className="px-1.5 py-0.5 rounded border border-hairline bg-card text-[10px] text-ink-2">
            本地持仓
          </span>
          <span>
            数量 <span className="tnum text-ink">{fmtNum(position.quantity, 0)}</span>
          </span>
          <span>
            成本 <span className="tnum text-ink">{fmtNum(position.cost, 3)}</span>
          </span>
          <span>
            浮动 <span className={classNames('tnum', (position.pnl_pct ?? 0) >= 0 ? 'text-up' : 'text-down')}>
              {fmtPct(position.pnl_pct, 2)}
            </span>
          </span>
          {position.stop != null ? (
            <span>
              防守位 <span className="tnum text-ink">{fmtNum(position.stop, 3)}</span>
              <span className="text-ink-3">（相对成本 {fmtPctPlain(position.stop_vs_cost_pct, 2)}）</span>
            </span>
          ) : null}
          <span className="px-1.5 py-0.5 rounded border border-hairline bg-card text-[10px] text-ink">
            {position.view_cn}
          </span>
          <span className="text-ink-3">{position.advice}</span>
        </div>
      ) : null}
    </div>
  )
}

function GateChain({ decision }: { readonly decision: AIDecision | null }) {
  const trace = decision?.trace ?? []
  const passed = trace.filter((node) => node.passed).length
  const tone = actionTone(decision?.action)

  return (
    <div>
      <div className="flex items-baseline justify-between gap-2">
        <div className="text-[13px] font-semibold text-ink">决策闸门链</div>
        <span className="text-[10px] text-ink-3 tnum">
          {passed}/{trace.length} 通过
        </span>
      </div>
      <div className="text-[11px] text-ink-3 mt-0.5">确定性规则逐节点判定，任一节点阻断即终止</div>

      {trace.length === 0 ? <div className="text-[11px] text-ink-3 mt-3">本次没有返回闸门链</div> : null}

      {trace.length > 0 ? (
        <ol className="relative mt-3">
          <span className="absolute left-[4px] top-2 bottom-2 w-px bg-hairline" aria-hidden />
          {trace.map((node, index) => (
            <li
              key={`${node.node}-${index}`}
              className="relative grid grid-cols-[8px_46px_minmax(0,1fr)_34px] items-start gap-x-2 pb-2.5 last:pb-0"
            >
              <span
                className={classNames(
                  'mt-[5px] h-2 w-2 rounded-full border-2',
                  node.passed ? 'bg-card border-primary' : 'bg-card border-up',
                )}
              />
              <span className="font-mono text-[10px] leading-[18px] text-ink-3 truncate" title={node.node}>
                {node.node}
              </span>
              <span
                className={classNames(
                  'text-label leading-[18px]',
                  node.passed ? 'text-ink' : 'text-up font-medium',
                )}
              >
                {node.name}
              </span>
              <span
                className={classNames(
                  'text-[10px] leading-[18px] text-right',
                  node.passed ? 'text-ink-3' : 'text-up',
                )}
              >
                {node.passed ? '通过' : '阻断'}
              </span>
              <div
                className={classNames(
                  'col-start-3 col-span-2 text-[11px] leading-relaxed mt-0.5',
                  node.passed ? 'text-ink-3' : 'text-up/80',
                )}
              >
                {node.detail}
              </div>
            </li>
          ))}
        </ol>
      ) : null}

      <div className="mt-3 rounded-[8px] border border-hairline bg-sunken px-3 py-2">
        <div className="text-[10px] text-ink-3">结论节点</div>
        <div
          className={classNames(
            'text-label font-medium mt-0.5',
            tone === 'warn' ? 'text-warn' : tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : 'text-ink',
          )}
        >
          {decision?.node ?? '—'} · {decision?.label ?? '—'}
        </div>
      </div>
    </div>
  )
}

function downloadReport(symbol: string, data: AIDiagnosisPayload) {
  const decision = data.decision
  const { executable, entry, stop, target, rr } = planNumbers(decision)
  const header = [
    `# 技术面诊断 · ${symbol}`,
    '',
    `- 引擎：${data.engine}${data.model ? `（${data.model}）` : ''}`,
    `- 生成时间：${data.at ?? new Date().toLocaleString('zh-CN')}`,
    `- 结论：${decision?.label ?? '—'}（node ${decision?.node ?? '—'}）`,
    entry != null
      ? `- ${executable ? '计划' : '参考计划'}：入场 ${fmtNum(entry, 3)}｜止损 ${fmtNum(stop, 3)}｜目标 ${fmtNum(target, 3)}｜RR ${fmtNum(rr, 2)}`
      : '',
    decision?.position
      ? `- 持仓：${fmtNum(decision.position.quantity, 0)} 股｜成本 ${fmtNum(decision.position.cost, 3)}｜浮动 ${fmtPct(decision.position.pnl_pct, 2)}｜建议 ${decision.position.view_cn}`
      : '',
    '',
    '---',
    '',
  ]
    .filter((line) => line !== '')
    .join('\n')
  const blob = new Blob([`${header}\n${data.markdown}`], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `技术面诊断_${symbol}_${new Date().toISOString().slice(0, 10)}.md`
  anchor.click()
  URL.revokeObjectURL(url)
}

/** AI 段的状态说明：Key 没配 / 调用失败降级 / 正常。 */
function engineNotice(data: AIDiagnosisPayload | null): { tone: 'warn' | 'info'; text: string } | null {
  if (!data) return null
  if (data.source === 'local_fallback') {
    const reason = (data.fallbackReason ?? []).join('；')
    return {
      tone: 'warn',
      text: `大模型调用失败，本次已降级为本地规则引擎${reason ? `：${reason}` : '。'}`,
    }
  }
  if (data.source === 'local') {
    return {
      tone: 'info',
      text: '未配置大模型 API Key（或当前引擎为「仅本地规则」），本次仍由本地规则引擎生成；到「设置 → AI 模型」配置后才会真正调用模型。',
    }
  }
  return null
}

export default function AIDiagnosisPanel({
  symbol,
  local,
  localLoading,
  localError,
  ai,
  aiLoading,
  aiError,
  onRunAI,
}: AIDiagnosisPanelProps) {
  const aiNotice = engineNotice(ai)

  return (
    <div className="space-y-4">
      {/* 上段：本地规则诊断，常驻 */}
      <Card>
        <div className="flex items-start justify-between gap-4 pb-3 border-b border-hairline">
          <div>
            <div className="flex items-center gap-2">
              <span className="text-[15px] font-semibold text-ink">技术面诊断</span>
              <Chip tone="neutral">本地规则引擎</Chip>
              {localLoading ? <span className="text-[11px] text-ink-3">计算中…</span> : null}
            </div>
            <div className="text-[11px] text-ink-3 mt-1">阶段一结构诊断 + 阶段二确定性闸门，不调用模型</div>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              icon={<IconDownload size={14} />}
              onClick={() => local && downloadReport(symbol, local)}
              disabled={!local}
            >
              下载报告
            </Button>
          </div>
        </div>

        {localError ? (
          <div className="pt-3">
            <Notice tone="error">{localError}</Notice>
          </div>
        ) : null}

        {localLoading && !local ? (
          <div className="grid grid-cols-12 gap-6 pt-4">
            <div className="col-span-4 space-y-2">
              {Array.from({ length: 6 }).map((_, index) => (
                <Skeleton key={index} className="h-9" />
              ))}
            </div>
            <div className="col-span-8 space-y-2">
              {Array.from({ length: 4 }).map((_, index) => (
                <Skeleton key={index} className="h-16" />
              ))}
            </div>
          </div>
        ) : null}

        {local && !localLoading ? (
          <>
            <DecisionStrip decision={local.decision} />
            <div className="grid grid-cols-12 gap-6 pt-4">
              <div className="col-span-12 lg:col-span-4">
                <GateChain decision={local.decision} />
              </div>
              <div className="col-span-12 border-t border-hairline pt-4 lg:col-span-8 lg:border-t-0 lg:border-l lg:pl-6 lg:pt-0">
                <ReportBody markdown={local.markdown} />
              </div>
            </div>
            <div className="flex items-center justify-between pt-3 mt-4 border-t border-hairline text-[11px] text-ink-3">
              <span>本报告由规则引擎自动生成，仅供学习研究，不构成投资建议</span>
              <span>数据口径：日线前复权 · {local.at ?? ''}</span>
            </div>
          </>
        ) : null}
      </Card>

      {/* 下段：AI 诊断，点按钮才生成；闸门链留在上面那一段 */}
      <Card>
        <div className="flex items-start justify-between gap-4 pb-3 border-b border-hairline">
          <div>
            <div className="flex items-center gap-2">
              <span className="text-[15px] font-semibold text-ink">AI 技术面诊断</span>
              {ai ? (
                <Chip tone={ai.source === 'llm' ? 'primary' : 'neutral'}>
                  {ai.engine}
                  {ai.model ? ` · ${ai.model}` : ''}
                </Chip>
              ) : null}
              {ai?.elapsed ? <span className="text-[11px] text-ink-3">耗时 {fmtNum(ai.elapsed, 1)}s</span> : null}
            </div>
            <div className="text-[11px] text-ink-3 mt-1">
              {ai
                ? `生成于 ${ai.at ?? '—'} · 闸门与三价仍由确定性规则给出，模型只负责诊断`
                : '按需调用大模型：阶段一输出受约束 JSON，阶段二仍由确定性闸门裁决'}
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="secondary" size="sm" icon={<IconRefresh size={14} />} onClick={onRunAI} disabled={aiLoading}>
              {aiLoading ? 'AI 诊断中…' : ai ? '重新生成 AI 诊断' : '基于 AI 的技术面诊断'}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              icon={<IconDownload size={14} />}
              onClick={() => ai && downloadReport(symbol, ai)}
              disabled={!ai}
            >
              下载报告
            </Button>
          </div>
        </div>

        {aiError ? (
          <div className="pt-3">
            <Notice tone="error">{aiError}</Notice>
          </div>
        ) : null}

        {aiNotice && !aiLoading ? (
          <div className="pt-3">
            <Notice tone={aiNotice.tone}>{aiNotice.text}</Notice>
          </div>
        ) : null}

        {aiLoading ? (
          <div className="space-y-2 pt-4">
            {Array.from({ length: 4 }).map((_, index) => (
              <Skeleton key={index} className="h-16" />
            ))}
          </div>
        ) : null}

        {!ai && !aiLoading && !aiError ? (
          <div className="py-8 text-center text-label text-ink-3">
            尚未生成。点右上「基于 AI 的技术面诊断」调用大模型，结果会显示在本段，不会覆盖上方本地结论。
          </div>
        ) : null}

        {ai && !aiLoading ? (
          <>
            <DecisionStrip decision={ai.decision} />
            <div className="pt-4">
              <ReportBody markdown={ai.markdown} />
            </div>
            <div className="flex items-center justify-between pt-3 mt-4 border-t border-hairline text-[11px] text-ink-3">
              <span>本报告由大模型生成，仅供学习研究，不构成投资建议</span>
              <span>闸门链与仓位口径以上方本地诊断为准</span>
            </div>
          </>
        ) : null}
      </Card>
    </div>
  )
}
