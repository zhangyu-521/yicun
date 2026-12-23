import { useMemo } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { BarChart3, CalendarRange, ChartPie, LineChart as LineChartIcon, Sparkles, TrendingUp } from 'lucide-react'
import { chartBlockSchema, type ChartBlockModel } from '@/lib/blocks'
import {
  asDisplayText,
  formatGeneratedAt,
  formatMeasure,
  formatNumberTick,
  formatPeriod,
  formatUnit,
} from '@/lib/format'
import { CHART_COLORS } from '@/components/blocks/meta'

export function ChartBlock({ props }: { props: unknown }) {
  const parsed = chartBlockSchema.safeParse(props)
  if (!parsed.success) return null
  return <ChartBlockView data={parsed.data} />
}

interface NormalizedPoint {
  label: string
  value: number
  display?: string
}

interface NormalizedSeries {
  name: string
  points: NormalizedPoint[]
}

interface NormalizedChart {
  chartType: 'bar' | 'line' | 'pie'
  typeLabel: string
  title: string
  unitLabel: string
  xLabel?: string
  periodText: string
  generatedText: string
  totalText?: string
  emptyMessage?: string
  series: NormalizedSeries[]
}

function buildChart(data: ChartBlockModel): NormalizedChart {
  const labels = data.labels ?? []
  const mapPoints = (
    points: Array<{ label?: string; value: number; display?: string; displayValue?: string }>,
  ): NormalizedPoint[] => points.map((point, index) => ({
    label: point.label?.trim() || labels[index]?.trim() || `第 ${index + 1} 项`,
    value: point.value,
    ...((point.display ?? point.displayValue ?? '').trim() ? { display: (point.display ?? point.displayValue ?? '').trim() } : {}),
  }))

  let series: NormalizedSeries[] = []
  if (data.series && data.series.length > 0) {
    series = data.series.map((item, index) => ({
      name: item.name?.trim() || (data.series && data.series.length > 1 ? `系列 ${index + 1}` : data.title),
      points: mapPoints(item.points ?? item.data ?? []),
    }))
  } else if (data.data && data.data.length > 0) {
    series = [{ name: data.title, points: mapPoints(data.data) }]
  }
  series = series.filter((item) => item.points.length > 0)

  const totalText = data.total !== undefined ? asDisplayText(data.total) ?? undefined : undefined
  const unitLabel = data.unitLabel?.trim() || formatUnit(data.unit) || formatUnit(data.series?.[0]?.unit)
  return {
    chartType: data.chartType,
    typeLabel: data.chartType === 'bar' ? '柱状图' : data.chartType === 'line' ? '折线图' : '占比图',
    title: data.title,
    unitLabel,
    ...(data.xLabel ? { xLabel: data.xLabel } : {}),
    periodText: formatPeriod(data.period),
    generatedText: formatGeneratedAt(data.generatedAt),
    ...(totalText ? { totalText } : {}),
    ...(data.message?.trim() ? { emptyMessage: data.message.trim() } : {}),
    series,
  }
}

function ChartBlockView({ data }: { data: ChartBlockModel }) {
  const chart = useMemo(() => buildChart(data), [data])
  const Icon = chart.chartType === 'bar' ? BarChart3 : chart.chartType === 'line' ? LineChartIcon : ChartPie
  const allPoints = chart.series.flatMap((item) => item.points)
  const hasData = allPoints.length > 0
  const piePoints = chart.series[0]?.points ?? []
  const hasNegativePie = chart.chartType === 'pie' && piePoints.some((point) => point.value < 0)
  const pieAllZero = chart.chartType === 'pie' && piePoints.length > 0 && piePoints.every((point) => point.value === 0)
  const empty = !hasData || hasNegativePie || pieAllZero

  const ariaSummary = hasData && !empty
    ? `${chart.title}，${chart.typeLabel}。${chart.series.map((item) => `${item.name}：${item.points.map((point) => `${point.label} ${point.display ?? formatMeasure({ value: point.value, unit: chart.unitLabel })}`).join('，')}`).join('；')}`
    : `${chart.title}，暂无可以绘制的数据。`

  return (
    <section aria-label={ariaSummary} className="msg-rise paper-card min-w-0 overflow-hidden px-4 pb-4 pt-4 sm:px-5 sm:pb-5 sm:pt-5">
      <div className="flex items-start gap-3">
        <span aria-hidden="true" className="grid size-10 shrink-0 place-items-center rounded-[13px] bg-[var(--leaf-100)] text-[var(--leaf-700)]">
          <Icon className="size-[18px]" />
        </span>
        <div className="min-w-0 flex-1 pt-0.5">
          <h3 className="font-display break-words text-[18px] font-semibold leading-snug tracking-[0.01em] text-[var(--foreground)] sm:text-[19px]">
            {chart.title}
          </h3>
          <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs leading-5 text-[var(--ink-500)]">
            <span>{chart.typeLabel}</span>
            {chart.unitLabel && (
              <>
                <span aria-hidden="true" className="size-1 rounded-full bg-[var(--line-strong)]" />
                <span>单位：{chart.unitLabel}</span>
              </>
            )}
            {chart.totalText && chart.chartType !== 'pie' && (
              <>
                <span aria-hidden="true" className="size-1 rounded-full bg-[var(--line-strong)]" />
                <span className="text-[var(--leaf-700)]">合计 {chart.totalText}{chart.unitLabel && !chart.totalText.includes(chart.unitLabel) ? ` ${chart.unitLabel}` : ''}</span>
              </>
            )}
          </div>
        </div>
      </div>

      {empty ? (
        <div className="mt-4 flex min-h-[148px] flex-col items-center justify-center gap-2 rounded-[16px] border border-dashed border-[var(--line-strong)] bg-[var(--paper-100)]/35 px-5 py-7 text-center">
          <TrendingUp className="size-5 text-[var(--leaf-700)]/70" aria-hidden="true" />
          <p className="text-sm font-medium leading-6 text-[var(--ink-900)]">
            {!hasData
              ? (chart.emptyMessage || '暂时没有可以绘制的数据。')
              : hasNegativePie
                ? '当前数据含有负数，无法用饼图展示占比。'
                : '各项数值都为 0，暂时画不出占比。'}
          </p>
          <p className="max-w-[26rem] text-xs leading-5 text-[var(--ink-500)]">
            {!hasData
              ? '先记下一笔，或者换一个时间范围再问我一次。'
              : '可以改为柱状图或折线图来查看这些数值。'}
          </p>
        </div>
      ) : chart.chartType === 'pie' ? (
        <PieView points={piePoints} unitLabel={chart.unitLabel} totalText={chart.totalText} title={chart.title} />
      ) : (
        <CartesianView chart={chart} />
      )}

      {(chart.periodText || chart.generatedText) && (
        <div className="mt-3.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t border-[var(--line-soft)] pt-3 text-[11px] leading-5 text-[var(--ink-500)]">
          {chart.periodText && (
            <span className="inline-flex items-center gap-1.5">
              <CalendarRange className="size-3.5 shrink-0" aria-hidden="true" />
              <span>统计区间：{chart.periodText}</span>
            </span>
          )}
          {chart.generatedText && (
            <span className="inline-flex items-center gap-1.5">
              <Sparkles className="size-3.5 shrink-0" aria-hidden="true" />
              <span>数据生成于 {chart.generatedText}</span>
            </span>
          )}
        </div>
      )}
    </section>
  )
}

function CartesianView({ chart }: { chart: NormalizedChart }) {
  const rows = useMemo(() => {
    const labels: string[] = []
    for (const item of chart.series) {
      for (const point of item.points) {
        if (!labels.includes(point.label)) labels.push(point.label)
      }
    }
    return labels.map((label) => {
      const row: Record<string, string | number | null> = { label }
      chart.series.forEach((item, index) => {
        const point = item.points.find((entry) => entry.label === label)
        row[`s${index}`] = point ? point.value : null
      })
      return row
    })
  }, [chart.series])

  const displayLookup = useMemo(() => {
    const lookup = new Map<string, string>()
    chart.series.forEach((item, index) => {
      for (const point of item.points) {
        lookup.set(`s${index}::${point.label}`, formatMeasure({ value: point.value, unit: chart.unitLabel, ...(point.display ? { display: point.display } : {}) }))
      }
    })
    return lookup
  }, [chart.series, chart.unitLabel])

  const multi = chart.series.length > 1
  const categoryCount = rows.length
  const tickFormatter = (value: unknown) => {
    const text = String(value ?? '')
    return text.length > 6 ? `${text.slice(0, 5)}…` : text
  }

  return (
    <>
      <div className="mt-3 w-full min-w-0">
        <div className="h-[228px] w-full min-w-0 sm:h-[244px]" aria-hidden="true">
          <ResponsiveContainer width="100%" height="100%" debounce={60}>
            {chart.chartType === 'bar' ? (
              <BarChart data={rows} margin={{ top: 10, right: 4, left: -20, bottom: 0 }} barCategoryGap="24%" accessibilityLayer>
                <CartesianGrid vertical={false} stroke="var(--line-soft)" strokeDasharray="3 6" />
                <XAxis
                  dataKey="label"
                  tickLine={false}
                  axisLine={{ stroke: 'var(--line)' }}
                  tickMargin={8}
                  tick={{ fill: 'var(--ink-600)', fontSize: 11 }}
                  interval={categoryCount > 7 ? 'preserveStartEnd' : 0}
                  tickFormatter={tickFormatter}
                  minTickGap={8}
                />
                <YAxis
                  tickLine={false}
                  axisLine={false}
                  tickMargin={4}
                  width={44}
                  tick={{ fill: 'var(--ink-500)', fontSize: 10.5 }}
                  tickFormatter={(value: unknown) => formatNumberTick(Number(value))}
                  allowDecimals
                />
                <Tooltip
                  cursor={{ fill: 'oklch(92% 0.035 140 / 0.45)' }}
                  wrapperStyle={{ outline: 'none', zIndex: 5 }}
                  content={<ChartTooltip lookups={displayLookup} unitLabel={chart.unitLabel} />}
                />
                {chart.series.map((item, index) => (
                  <Bar
                    key={`${item.name}-${index}`}
                    dataKey={`s${index}`}
                    name={item.name}
                    fill={CHART_COLORS[index % CHART_COLORS.length]}
                    radius={[6, 6, 2, 2]}
                    maxBarSize={38}
                    isAnimationActive={false}
                  />
                ))}
              </BarChart>
            ) : (
              <LineChart data={rows} margin={{ top: 10, right: 8, left: -20, bottom: 0 }} accessibilityLayer>
                <CartesianGrid vertical={false} stroke="var(--line-soft)" strokeDasharray="3 6" />
                <XAxis
                  dataKey="label"
                  tickLine={false}
                  axisLine={{ stroke: 'var(--line)' }}
                  tickMargin={8}
                  tick={{ fill: 'var(--ink-600)', fontSize: 11 }}
                  interval={categoryCount > 7 ? 'preserveStartEnd' : 0}
                  tickFormatter={tickFormatter}
                  minTickGap={8}
                />
                <YAxis
                  tickLine={false}
                  axisLine={false}
                  tickMargin={4}
                  width={44}
                  tick={{ fill: 'var(--ink-500)', fontSize: 10.5 }}
                  tickFormatter={(value: unknown) => formatNumberTick(Number(value))}
                  allowDecimals
                />
                <Tooltip
                  cursor={{ stroke: 'var(--line-strong)', strokeDasharray: '4 4' }}
                  wrapperStyle={{ outline: 'none', zIndex: 5 }}
                  content={<ChartTooltip lookups={displayLookup} unitLabel={chart.unitLabel} />}
                />
                {chart.series.map((item, index) => (
                  <Line
                    key={`${item.name}-${index}`}
                    type="monotone"
                    dataKey={`s${index}`}
                    name={item.name}
                    stroke={CHART_COLORS[index % CHART_COLORS.length]}
                    strokeWidth={2.4}
                    dot={{ r: 2.6, strokeWidth: 1.4, fill: 'var(--surface)' }}
                    activeDot={{ r: 5, strokeWidth: 2, fill: 'var(--surface)' }}
                    connectNulls
                    isAnimationActive={false}
                  />
                ))}
              </LineChart>
            )}
          </ResponsiveContainer>
        </div>
      </div>

      {multi && (
        <ul className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs leading-5 text-[var(--ink-600)]" aria-label="图例">
          {chart.series.map((item, index) => (
            <li key={`${item.name}-${index}`} className="inline-flex min-w-0 items-center gap-1.5">
              <span aria-hidden="true" className="size-2.5 shrink-0 rounded-[3px]" style={{ background: CHART_COLORS[index % CHART_COLORS.length] }} />
              <span className="break-words">{item.name}</span>
            </li>
          ))}
        </ul>
      )}

      {/* 读屏 / 键盘可读的数据表，同时满足不依赖悬停也能读到服务端格式化的值。 */}
      <table className="sr-only">
        <caption>{chart.title} 数据明细{chart.xLabel ? `（${chart.xLabel}）` : ''}</caption>
        <thead>
          <tr>
            <th scope="col">{chart.xLabel || '项目'}</th>
            {chart.series.map((item, index) => <th key={`${item.name}-${index}`} scope="col">{item.name}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={String(row.label)}>
              <th scope="row">{String(row.label)}</th>
              {chart.series.map((item, index) => (
                <td key={`${item.name}-${index}`}>
                  {displayLookup.get(`s${index}::${String(row.label)}`) ?? '—'}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </>
  )
}

interface TooltipEntry {
  name?: string | number
  value?: number | string
  color?: string
  dataKey?: string | number
}

function ChartTooltip({
  active,
  payload,
  label,
  lookups,
  unitLabel,
}: {
  active?: boolean
  payload?: TooltipEntry[]
  label?: string | number
  lookups: Map<string, string>
  unitLabel: string
}) {
  if (!active || !payload || payload.length === 0) return null
  const key = String(label ?? '')
  return (
    <div className="max-w-[220px] rounded-[14px] border border-[var(--line)] bg-[var(--surface-raised)] px-3.5 py-2.5 shadow-[var(--shadow-soft)]">
      {key && <p className="break-words text-xs font-medium leading-5 text-[var(--ink-900)]">{key}</p>}
      <ul className="mt-1 grid gap-1">
        {payload.map((entry, index) => {
          const dataKey = String(entry.dataKey ?? index)
          const text = lookups.get(`${dataKey}::${key}`)
            ?? formatMeasure({ value: entry.value === undefined ? '' : String(entry.value), unit: unitLabel })
          return (
            <li key={`${dataKey}-${index}`} className="flex items-start gap-2 text-xs leading-5">
              <span aria-hidden="true" className="mt-1.5 size-2 shrink-0 rounded-full" style={{ background: entry.color ?? CHART_COLORS[index % CHART_COLORS.length] }} />
              <span className="min-w-0 flex-1 break-words text-[var(--ink-600)]">{String(entry.name ?? '')}</span>
              <span className="font-numeric shrink-0 font-medium text-[var(--ink-900)]">{text}</span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

function PieView({
  points,
  unitLabel,
  totalText,
  title,
}: {
  points: NormalizedPoint[]
  unitLabel: string
  totalText?: string
  title: string
}) {
  const sum = points.reduce((total, point) => total + point.value, 0)
  let slices = points
  if (slices.length > 8) {
    const kept = slices.slice(0, 7)
    const rest = slices.slice(7)
    const restSum = rest.reduce((total, point) => total + point.value, 0)
    slices = [...kept, { label: '其他', value: restSum, display: `${formatNumberTick(restSum)}${unitLabel ? ` ${unitLabel}` : ''}` }]
  }
  const centerValue = totalText ?? formatNumberTick(sum)
  const centerUnit = unitLabel && !centerValue.includes(unitLabel) ? unitLabel : ''
  const formatPercent = (value: number) => {
    if (sum <= 0) return '0%'
    const percent = (value / sum) * 100
    return `${Number.isInteger(percent) ? percent : percent.toFixed(1)}%`
  }

  return (
    <>
      <div className="mt-3 flex w-full min-w-0 flex-col items-center gap-4 sm:flex-row sm:items-center sm:gap-5">
        <div className="relative h-[196px] w-[196px] shrink-0" aria-hidden="true">
          <ResponsiveContainer width="100%" height="100%" debounce={60}>
            <PieChart margin={{ top: 2, right: 2, left: 2, bottom: 2 }}>
              <Pie
                data={slices}
                dataKey="value"
                nameKey="label"
                cx="50%"
                cy="50%"
                innerRadius={58}
                outerRadius={84}
                paddingAngle={slices.length > 1 ? 2 : 0}
                stroke="var(--surface)"
                strokeWidth={2}
                isAnimationActive={false}
              >
                {slices.map((slice, index) => (
                  <Cell key={`${slice.label}-${index}`} fill={CHART_COLORS[index % CHART_COLORS.length]} />
                ))}
              </Pie>
              <Tooltip
                wrapperStyle={{ outline: 'none', zIndex: 5 }}
                content={<PieTooltip unitLabel={unitLabel} sum={sum} />}
              />
            </PieChart>
          </ResponsiveContainer>
          <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center px-10 text-center">
            <span className="font-numeric font-display max-w-full break-words text-[22px] font-semibold leading-tight text-[var(--ink-900)]">
              {centerValue}
            </span>
            <span className="mt-0.5 text-[10.5px] leading-4 tracking-[0.08em] text-[var(--ink-500)]">
              合计{centerUnit ? ` · ${centerUnit}` : ''}
            </span>
          </div>
        </div>

        <ul className="grid w-full min-w-0 flex-1 gap-1.5" aria-label={`${title} 分类明细`}>
          {slices.map((slice, index) => (
            <li key={`${slice.label}-${index}`} className="flex min-w-0 items-start gap-2 rounded-[10px] px-1.5 py-1 text-xs leading-5">
              <span aria-hidden="true" className="mt-1.5 size-2.5 shrink-0 rounded-[3px]" style={{ background: CHART_COLORS[index % CHART_COLORS.length] }} />
              <span className="min-w-0 flex-1 break-words text-[var(--ink-600)]">
                {slice.label}
                {slice.label === '其他' && <span className="ml-1 text-[var(--ink-500)]">（合并 {points.length - 7} 类）</span>}
              </span>
              <span className="font-numeric shrink-0 text-right font-medium text-[var(--ink-900)]">
                {formatMeasure({ value: slice.value, unit: unitLabel, ...(slice.display ? { display: slice.display } : {}) })}
                <span className="ml-1.5 inline-block min-w-[2.6rem] text-[var(--ink-500)]">{formatPercent(slice.value)}</span>
              </span>
            </li>
          ))}
        </ul>
      </div>

      <div className="sr-only">
        <p>{title} 数据明细</p>
        <ul>
        {slices.map((slice, index) => (
          <li key={`${slice.label}-${index}`}>
            {slice.label}：{formatMeasure({ value: slice.value, unit: unitLabel, ...(slice.display ? { display: slice.display } : {}) })}，占 {formatPercent(slice.value)}
          </li>
        ))}
        </ul>
      </div>
    </>
  )
}

interface PieTooltipEntry {
  name?: string | number
  value?: number | string
  payload?: { label?: string; value?: number; display?: string }
}

function PieTooltip({
  active,
  payload,
  unitLabel,
  sum,
}: {
  active?: boolean
  payload?: PieTooltipEntry[]
  unitLabel: string
  sum: number
}) {
  if (!active || !payload || payload.length === 0) return null
  return (
    <div className="max-w-[220px] rounded-[14px] border border-[var(--line)] bg-[var(--surface-raised)] px-3.5 py-2.5 shadow-[var(--shadow-soft)]">
      {payload.map((entry, index) => {
        const label = entry.payload?.label ?? String(entry.name ?? '')
        const value = entry.payload?.value ?? Number(entry.value ?? 0)
        const display = entry.payload?.display || formatMeasure({ value, unit: unitLabel })
        const percent = sum > 0 ? (value / sum) * 100 : 0
        return (
          <div key={`${label}-${index}`} className="text-xs leading-5">
            <p className="break-words font-medium text-[var(--ink-900)]">{label}</p>
            <p className="font-numeric mt-0.5 text-[var(--ink-600)]">
              {display} · {Number.isInteger(percent) ? percent : percent.toFixed(1)}%
            </p>
          </div>
        )
      })}
    </div>
  )
}
