import { useId, useMemo, useState, type FormEvent } from 'react'
import { AlertCircle, LoaderCircle, RefreshCw, Save, X } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { cn } from '@/lib/utils'
import { isRecord } from '@/lib/normalize'
import { formatUnit, getViewerTimeZone } from '@/lib/format'
import type { ChatEditorState } from '@/hooks/useChat'
import type { FieldErrors, RecordEditResult, RecordFull, RecordKindInfo, RecordMetricFull } from '@/types'

interface RecordEditDialogProps {
  editor: ChatEditorState
  online: boolean
  onClose: () => void
  onReload: () => void
  onSave: (recordId: string, expectedVersion: number, changes: Record<string, unknown>) => Promise<RecordEditResult>
}

const COMMON_UNITS = ['minute', 'hour', 'CNY', 'km', 'kcal', 'kg', 'page', 'count', 'ml', 'L', 'cup', 'g']
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d$/
const DECIMAL_RE = /^-?\d+(\.\d+)?$/

interface PrimaryConfig {
  key?: string
  label?: string
  unit?: string
  unitOptions: string[]
}

interface MetricConfig {
  key: string
  label?: string
  unit?: string
  unitOptions: string[]
}

interface FieldConfig {
  key: string
  type: string
  label: string
  required: boolean
  options: string[]
}

interface ParsedKindSchema {
  primary?: PrimaryConfig
  metrics: MetricConfig[]
  fields: FieldConfig[]
  categories: string[]
}

function readString(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function readStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const out: string[] = []
  for (const item of value) {
    if (typeof item === 'string' && item.trim()) out.push(item.trim())
    else if (isRecord(item)) {
      const text = readString(item.value) || readString(item.label)
      if (text) out.push(text)
    }
  }
  return out
}

function parseKindSchema(kind: RecordKindInfo | null): ParsedKindSchema {
  const raw = kind?.schemaConfig
  if (!isRecord(raw)) return { metrics: [], fields: [], categories: [] }
  let primary: PrimaryConfig | undefined
  if (isRecord(raw.primary)) {
    primary = {
      ...(readString(raw.primary.key) ? { key: readString(raw.primary.key) } : {}),
      ...(readString(raw.primary.label) ? { label: readString(raw.primary.label) } : {}),
      ...(readString(raw.primary.unit) ? { unit: readString(raw.primary.unit) } : {}),
      unitOptions: readStringArray(raw.primary.unitOptions),
    }
  }
  const metrics: MetricConfig[] = []
  if (Array.isArray(raw.metrics)) {
    for (const item of raw.metrics) {
      if (!isRecord(item)) continue
      const key = readString(item.key)
      if (!key || metrics.some((metric) => metric.key === key)) continue
      metrics.push({
        key,
        ...(readString(item.label) ? { label: readString(item.label) } : {}),
        ...(readString(item.unit) ? { unit: readString(item.unit) } : {}),
        unitOptions: readStringArray(item.unitOptions),
      })
    }
  }
  const fields: FieldConfig[] = []
  if (Array.isArray(raw.fields)) {
    for (const item of raw.fields) {
      if (!isRecord(item)) continue
      const key = readString(item.key)
      if (!key || key === 'note' || fields.some((field) => field.key === key)) continue
      fields.push({
        key,
        type: readString(item.type) || 'text',
        label: readString(item.label) || key,
        required: item.required === true,
        options: readStringArray(item.options ?? item.choices),
      })
    }
  }
  return {
    ...(primary ? { primary } : {}),
    metrics,
    fields,
    categories: readStringArray(raw.categories),
  }
}

function unitsFor(base: string | undefined, options: string[], current?: string | null): string[] {
  const set = new Set<string>()
  if (base) set.add(base)
  for (const option of options) set.add(option)
  if (current) set.add(current)
  if (set.size === 0) COMMON_UNITS.forEach((unit) => set.add(unit))
  return Array.from(set)
}

function displayDataValue(value: unknown): string {
  if (value === undefined || value === null) return ''
  if (Array.isArray(value)) return value.filter((item) => typeof item === 'string' || typeof item === 'number').map(String).join('，')
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

function normalizeTimeInput(value: string): string {
  const trimmed = value.trim()
  if (/^\d{2}:\d{2}:\d{2}$/.test(trimmed)) return trimmed.slice(0, 5)
  return trimmed
}

export function RecordEditDialog({ editor, online, onClose, onReload, onSave }: RecordEditDialogProps) {
  const [saving, setSaving] = useState(false)

  function handleOpenChange(next: boolean) {
    if (!next && !saving) onClose()
  }

  return (
    <Dialog open={editor.open} onOpenChange={handleOpenChange}>
      <DialogContent
        showCloseButton={false}
        className="flex max-h-[min(90dvh,820px)] w-[calc(100vw-1.25rem)] max-w-[600px] flex-col gap-0 overflow-hidden rounded-[26px] border border-[var(--line)] bg-[var(--surface)] p-0 shadow-[var(--shadow-lift)] sm:max-w-[600px]"
      >
        <DialogHeader className="shrink-0 flex-row items-start justify-between gap-3 space-y-0 border-b border-[var(--line-soft)] px-5 pb-4 pt-5 text-left sm:px-6">
          <div className="min-w-0">
            <span className="mb-2 inline-flex items-center gap-1.5 rounded-full bg-[var(--leaf-100)] px-2.5 py-0.5 text-[11px] font-medium leading-5 tracking-[0.08em] text-[var(--leaf-700)]">
              修改记录
            </span>
            <DialogTitle className="font-display break-words text-[22px] font-semibold leading-snug tracking-[0.02em] text-[var(--foreground)]">
              {editor.record?.title || '修改这条记录'}
            </DialogTitle>
            <DialogDescription className="mt-1 text-xs leading-5 text-[var(--ink-500)]">
              {editor.loading
                ? '正在读取这条记录的完整内容…'
                : editor.record
                  ? '保存后会更新聊天里的这一条和所有引用同一记录的卡片，不会新记一笔。'
                  : '读取记录后可在同一个面板里修改。'}
            </DialogDescription>
          </div>
          <button
            type="button"
            onClick={() => { if (!saving) onClose() }}
            disabled={saving}
            aria-label="关闭修改面板"
            className="grid size-11 shrink-0 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:pointer-events-none disabled:opacity-45"
          >
            <X className="size-[19px]" aria-hidden="true" />
          </button>
        </DialogHeader>

        <RecordEditBody
          editor={editor}
          online={online}
          saving={saving}
          setSaving={setSaving}
          onClose={onClose}
          onReload={onReload}
          onSave={onSave}
        />
      </DialogContent>
    </Dialog>
  )
}

function RecordEditBody({
  editor,
  online,
  saving,
  setSaving,
  onClose,
  onReload,
  onSave,
}: {
  editor: ChatEditorState
  online: boolean
  saving: boolean
  setSaving: (value: boolean) => void
  onClose: () => void
  onReload: () => void
  onSave: (recordId: string, expectedVersion: number, changes: Record<string, unknown>) => Promise<RecordEditResult>
}) {
  if (editor.loading) {
    return (
      <div role="status" aria-live="polite" className="grid gap-4 px-5 py-6 sm:px-6">
        <span className="sr-only">正在读取记录详情…</span>
        {[0, 1, 2, 3, 4].map((item) => (
          <div key={item} className="grid gap-2">
            <div className="h-3 w-20 animate-pulse rounded-full bg-[var(--paper-200)] motion-reduce:animate-none" />
            <div className="h-11 w-full animate-pulse rounded-[12px] bg-[var(--paper-100)] motion-reduce:animate-none" />
          </div>
        ))}
      </div>
    )
  }

  if (!editor.record || !editor.recordId) {
    return (
      <div className="px-5 py-7 sm:px-6">
        <div role="alert" className="paper-card flex flex-col items-center gap-2.5 px-5 py-7 text-center">
          <span aria-hidden="true" className="grid size-11 place-items-center rounded-full bg-[var(--danger-soft)] text-[var(--danger)]">
            <AlertCircle className="size-5" />
          </span>
          <p className="font-display text-[18px] font-semibold leading-snug text-[var(--foreground)]">这条记录暂时没有读出来</p>
          <p className="break-words text-xs leading-6 text-[var(--ink-600)]">{editor.error || '请稍后再试一次。'}</p>
          <button
            type="button"
            onClick={onReload}
            className="mt-2 inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full bg-[var(--primary)] px-5 text-sm font-medium text-[var(--primary-foreground)] transition-all hover:bg-[var(--leaf-700)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)]"
          >
            <RefreshCw className="size-3.5" aria-hidden="true" />
            重新读取
          </button>
        </div>
      </div>
    )
  }

  return (
    <RecordEditForm
      key={`${editor.record.id}:${editor.record.version}`}
      record={editor.record}
      kind={editor.kind}
      online={online}
      saving={saving}
      setSaving={setSaving}
      onClose={onClose}
      onSave={onSave}
    />
  )
}

interface MetricFormRow {
  key: string
  label: string
  value: string
  unit: string
  unitOptions: string[]
  configured: boolean
  existing: boolean
}

interface DataFieldFormRow {
  key: string
  label: string
  type: string
  required: boolean
  options: string[]
  value: string
  original: unknown
  hasOriginal: boolean
}

function RecordEditForm({
  record,
  kind,
  online,
  saving,
  setSaving,
  onClose,
  onSave,
}: {
  record: RecordFull
  kind: RecordKindInfo | null
  online: boolean
  saving: boolean
  setSaving: (value: boolean) => void
  onClose: () => void
  onSave: (recordId: string, expectedVersion: number, changes: Record<string, unknown>) => Promise<RecordEditResult>
}) {
  const uid = useId()
  const schema = useMemo(() => parseKindSchema(kind), [kind])
  const [title, setTitle] = useState(record.title)
  const [occurredOn, setOccurredOn] = useState(record.occurredOn)
  const [localTime, setLocalTime] = useState(normalizeTimeInput(record.localTime ?? ''))
  const [category, setCategory] = useState(record.category ?? '')
  const [primaryValue, setPrimaryValue] = useState(record.primaryValue ?? '')
  const [primaryUnit, setPrimaryUnit] = useState(record.primaryUnit ?? '')
  const [metricRows, setMetricRows] = useState<MetricFormRow[]>(() => {
    const rows: MetricFormRow[] = []
    for (const config of schema.metrics) {
      const existing = record.metrics.find((metric) => metric.key === config.key)
      rows.push({
        key: config.key,
        label: config.label || config.key,
        value: existing?.value ?? '',
        unit: existing?.unit || config.unit || '',
        unitOptions: unitsFor(config.unit, config.unitOptions, existing?.unit),
        configured: true,
        existing: Boolean(existing),
      })
    }
    for (const metric of record.metrics) {
      if (rows.some((row) => row.key === metric.key)) continue
      rows.push({
        key: metric.key,
        label: metric.label || metric.key,
        value: metric.value,
        unit: metric.unit,
        unitOptions: unitsFor(metric.unit, [], metric.unit),
        configured: false,
        existing: true,
      })
    }
    return rows
  })
  const [dataFields, setDataFields] = useState<DataFieldFormRow[]>(() => schema.fields.map((field) => ({
    key: field.key,
    label: field.label,
    type: field.type,
    required: field.required,
    options: field.options,
    value: displayDataValue(record.data[field.key]),
    original: record.data[field.key],
    hasOriginal: Object.prototype.hasOwnProperty.call(record.data, field.key),
  })))
  const [note, setNote] = useState(() => {
    if (schema.fields.some((field) => field.key === 'note')) return ''
    return displayDataValue(record.data.note)
  })
  const showGenericNote = !schema.fields.some((field) => field.key === 'note')
  const [generalError, setGeneralError] = useState('')
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({})

  const primaryConfig = schema.primary
  const primaryLabel = primaryConfig?.label || '主数值'
  const primaryUnitOptions = unitsFor(primaryConfig?.unit, primaryConfig?.unitOptions ?? [], record.primaryUnit)
  const categoryListId = `${uid}-categories`
  const primaryUnitsId = `${uid}-primary-units`

  const readOnly = record.status !== 'active'

  function clearFieldError(key: string) {
    setFieldErrors((prev) => {
      if (!prev[key]) return prev
      const next = { ...prev }
      delete next[key]
      return next
    })
  }

  function updateMetric(key: string, patch: Partial<MetricFormRow>) {
    setMetricRows((prev) => prev.map((row) => (row.key === key ? { ...row, ...patch } : row)))
    clearFieldError('metrics')
  }

  function buildChanges(): { changes: Record<string, unknown>; errors: FieldErrors } {
    const errors: FieldErrors = {}
    const changes: Record<string, unknown> = {}

    const nextTitle = title.trim()
    if (!nextTitle) errors.title = '请填写记录标题。'
    else if (nextTitle.length > 200) errors.title = '标题最多 200 个字。'
    else if (nextTitle !== record.title) changes.title = nextTitle

    const nextDate = occurredOn.trim()
    if (!DATE_RE.test(nextDate) || Number.isNaN(Date.parse(`${nextDate}T00:00:00Z`))) {
      errors.occurredOn = '请选择有效的发生日期。'
    } else if (nextDate !== record.occurredOn) {
      changes.occurredOn = nextDate
    }

    const nextTime = normalizeTimeInput(localTime)
    if (nextTime && !TIME_RE.test(nextTime)) errors.localTime = '时间请使用 HH:mm 格式。'
    else {
      const normalizedTime = nextTime || null
      const originalTime = record.localTime || null
      if (normalizedTime !== originalTime) changes.localTime = normalizedTime
    }

    const nextCategory = category.trim()
    if (nextCategory.length > 64) errors.category = '分类最多 64 个字。'
    else {
      const normalizedCategory = nextCategory || null
      const originalCategory = record.category || null
      if (normalizedCategory !== originalCategory) changes.category = normalizedCategory
    }

    const nextValue = primaryValue.trim()
    const nextUnit = primaryUnit.trim()
    if (nextValue && !nextUnit) errors.primaryUnit = '填写主数值时，请同时选择单位。'
    if (!nextValue && nextUnit) errors.primaryValue = '填写单位时，请同时填写主数值。'
    if (nextValue && !DECIMAL_RE.test(nextValue)) errors.primaryValue = '主数值请填写普通十进制数字，例如 40 或 38.50。'
    if (!errors.primaryValue && !errors.primaryUnit) {
      const originalValue = record.primaryValue ?? null
      const originalUnit = record.primaryUnit ?? null
      if (!nextValue && !nextUnit) {
        if (originalValue !== null || originalUnit !== null) {
          changes.primaryValue = null
          changes.primaryUnit = null
        }
      } else if (nextValue && nextUnit) {
        if (nextValue !== (originalValue ?? '') || nextUnit !== (originalUnit ?? '')) {
          changes.primaryValue = nextValue
          changes.primaryUnit = nextUnit
        }
      }
    }

    const nextMetrics: RecordMetricFull[] = []
    for (const row of metricRows) {
      const value = row.value.trim()
      const unit = row.unit.trim()
      if (!value) continue
      if (!unit) {
        errors.metrics = `请为「${row.label}」选择单位，或清空数值以移除这项指标。`
        break
      }
      if (!DECIMAL_RE.test(value)) {
        errors.metrics = `「${row.label}」请填写普通十进制数字。`
        break
      }
      nextMetrics.push({ key: row.key, value, unit })
    }
    if (!errors.metrics) {
      const original = record.metrics.map((metric) => ({ key: metric.key, value: metric.value, unit: metric.unit }))
      const same = original.length === nextMetrics.length && original.every((metric) => {
        const found = nextMetrics.find((item) => item.key === metric.key)
        return found && found.value === metric.value && found.unit === metric.unit
      })
      if (!same) changes.metrics = nextMetrics
    }

    const nextData: Record<string, unknown> = { ...record.data }
    for (const field of dataFields) {
      const raw = field.value.trim()
      const label = field.label
      if (field.required && !raw) {
        errors[`data.${field.key}`] = `请填写${label}。`
        continue
      }
      let value: unknown
      if (field.type === 'string_list') {
        const list = raw ? raw.split(/[,，、\n]/).map((item) => item.trim()).filter(Boolean) : []
        value = list
      } else if (field.type === 'number' || field.type === 'integer' || field.type === 'decimal') {
        if (!raw) value = undefined
        else if (!DECIMAL_RE.test(raw) || (field.type === 'integer' && !/^-?\d+$/.test(raw))) {
          errors[`data.${field.key}`] = `${label}请填写${field.type === 'integer' ? '整数' : '数字'}。`
          continue
        } else value = field.type === 'integer' ? Number(raw) : raw
      } else if (field.type === 'boolean' || field.type === 'switch') {
        value = raw === 'true'
      } else {
        value = raw
      }
      const originalText = displayDataValue(field.original).trim()
      if (value === undefined || value === '' || (Array.isArray(value) && value.length === 0)) {
        if (field.hasOriginal) delete nextData[field.key]
      } else if (raw !== originalText || !field.hasOriginal) {
        nextData[field.key] = value
      }
    }
    if (showGenericNote) {
      const nextNote = note.trim()
      const originalNote = typeof record.data.note === 'string' ? record.data.note : ''
      if (nextNote) {
        if (nextNote !== originalNote || !Object.prototype.hasOwnProperty.call(record.data, 'note')) nextData.note = nextNote
      } else if (Object.prototype.hasOwnProperty.call(record.data, 'note')) {
        delete nextData.note
      }
    }
    if (JSON.stringify(nextData) !== JSON.stringify(record.data)) changes.data = nextData

    return { changes, errors }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    if (!online) {
      setGeneralError('当前没有网络，联网后再保存。')
      return
    }
    const { changes, errors } = buildChanges()
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors)
      setGeneralError('还有几处需要调整，已为你标出。')
      return
    }
    if (Object.keys(changes).length === 0) {
      onClose()
      return
    }
    setSaving(true)
    setGeneralError('')
    setFieldErrors({})
    const result = await onSave(record.id, record.version, changes)
    setSaving(false)
    if (!result.ok) {
      setFieldErrors(result.fieldErrors ?? {})
      setGeneralError(result.error || result.fieldErrors?._form || '保存没有成功，请稍后重试。')
      if (result.fieldErrors?.metrics) {
        // 指标错误可能同时包含字段级与通用信息，保留在表单顶部和指标区。
      }
    }
  }

  const inputClass = 'min-h-11 rounded-[12px] border-[var(--line)] bg-[var(--field)] px-3.5 text-[15px] placeholder:text-[var(--muted-foreground)]/55 focus-visible:ring-[var(--ring)] aria-[invalid=true]:border-[var(--clay-500)]'
  const labelClass = 'text-[13px] font-medium text-[var(--ink-900)]'

  return (
    <form onSubmit={handleSubmit} noValidate aria-busy={saving || undefined} className="flex min-h-0 flex-1 flex-col">
      <div className="chat-scroll min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 py-5 sm:px-6">
        {readOnly ? (
          <div role="alert" className="rounded-[16px] bg-[var(--clay-100)]/60 px-4 py-4 text-sm leading-7 text-[var(--danger)]">
            这条记录已经撤销，不能再修改。如果想纠正，可以重新和我说一笔新的记录。
          </div>
        ) : (
          <div className="grid gap-5">
            {generalError && (
              <div role="alert" className="flex items-start gap-2 rounded-[14px] bg-[var(--danger-soft)] px-3.5 py-2.5 text-[13px] leading-6 text-[var(--danger)]">
                <AlertCircle className="mt-1 size-4 shrink-0" aria-hidden="true" />
                <span className="min-w-0 break-words">{generalError}</span>
              </div>
            )}

            <div className="grid gap-2">
              <Label htmlFor={`${uid}-title`} className={labelClass}>标题</Label>
              <Input
                id={`${uid}-title`}
                value={title}
                onChange={(event) => { setTitle(event.target.value); clearFieldError('title') }}
                maxLength={200}
                disabled={saving}
                aria-invalid={Boolean(fieldErrors.title) || undefined}
                aria-describedby={fieldErrors.title ? `${uid}-title-error` : undefined}
                className={inputClass}
              />
              <FieldError id={`${uid}-title-error`} message={fieldErrors.title} />
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div className="grid min-w-0 gap-2">
                <Label htmlFor={`${uid}-date`} className={labelClass}>发生日期</Label>
                <Input
                  id={`${uid}-date`}
                  type="date"
                  value={occurredOn}
                  onChange={(event) => { setOccurredOn(event.target.value); clearFieldError('occurredOn') }}
                  disabled={saving}
                  aria-invalid={Boolean(fieldErrors.occurredOn) || undefined}
                  aria-describedby={fieldErrors.occurredOn ? `${uid}-date-error` : undefined}
                  className={inputClass}
                />
                <FieldError id={`${uid}-date-error`} message={fieldErrors.occurredOn} />
              </div>
              <div className="grid min-w-0 gap-2">
                <Label htmlFor={`${uid}-time`} className={labelClass}>
                  时刻<span className="ml-1 font-normal text-[var(--ink-500)]">（可选，本地时间）</span>
                </Label>
                <Input
                  id={`${uid}-time`}
                  type="time"
                  value={localTime}
                  onChange={(event) => { setLocalTime(event.target.value); clearFieldError('localTime') }}
                  disabled={saving}
                  aria-invalid={Boolean(fieldErrors.localTime) || undefined}
                  aria-describedby={fieldErrors.localTime ? `${uid}-time-error` : `${uid}-time-hint`}
                  className={inputClass}
                />
                {!fieldErrors.localTime && (
                  <p id={`${uid}-time-hint`} className="text-[11px] leading-5 text-[var(--ink-500)]">
                    留空会清掉具体时刻，只保留日期。当前时区：{getViewerTimeZone()}
                  </p>
                )}
                <FieldError id={`${uid}-time-error`} message={fieldErrors.localTime} />
              </div>
            </div>

            <div className="grid gap-2">
              <Label htmlFor={`${uid}-category`} className={labelClass}>
                分类<span className="ml-1 font-normal text-[var(--ink-500)]">（可选）</span>
              </Label>
              <Input
                id={`${uid}-category`}
                value={category}
                onChange={(event) => { setCategory(event.target.value); clearFieldError('category') }}
                maxLength={64}
                list={schema.categories.length > 0 ? categoryListId : undefined}
                placeholder={schema.categories.length > 0 ? `如 ${schema.categories.slice(0, 2).join('、')}` : '如 零食、有氧'}
                disabled={saving}
                aria-invalid={Boolean(fieldErrors.category) || undefined}
                aria-describedby={fieldErrors.category ? `${uid}-category-error` : undefined}
                className={inputClass}
              />
              {schema.categories.length > 0 && (
                <datalist id={categoryListId}>
                  {schema.categories.map((item) => <option key={item} value={item} />)}
                </datalist>
              )}
              <FieldError id={`${uid}-category-error`} message={fieldErrors.category} />
            </div>

            <fieldset className="grid gap-2.5 rounded-[16px] border border-[var(--line-soft)] bg-[var(--mint-50)]/55 px-3.5 pb-3.5 pt-3">
              <legend className="px-1 text-[13px] font-medium text-[var(--ink-900)]">主数值</legend>
              <p className="text-[11px] leading-5 text-[var(--ink-500)]">
                主数值是统计的唯一来源；不是每个数值都放在这里。两项都留空会清掉主数值。
              </p>
              <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,0.9fr)] gap-3">
                <div className="grid min-w-0 gap-1.5">
                  <Label htmlFor={`${uid}-primary-value`} className="text-xs font-medium text-[var(--ink-600)]">
                    {primaryLabel}数值
                  </Label>
                  <Input
                    id={`${uid}-primary-value`}
                    value={primaryValue}
                    onChange={(event) => { setPrimaryValue(event.target.value); clearFieldError('primaryValue'); clearFieldError('primaryUnit') }}
                    inputMode="decimal"
                    autoComplete="off"
                    placeholder="如 40 或 38.50"
                    disabled={saving}
                    aria-invalid={Boolean(fieldErrors.primaryValue) || undefined}
                    aria-describedby={fieldErrors.primaryValue ? `${uid}-primary-value-error` : undefined}
                    className={cn(inputClass, 'font-numeric')}
                  />
                  <FieldError id={`${uid}-primary-value-error`} message={fieldErrors.primaryValue} />
                </div>
                <div className="grid min-w-0 gap-1.5">
                  <Label htmlFor={`${uid}-primary-unit`} className="text-xs font-medium text-[var(--ink-600)]">单位</Label>
                  <Input
                    id={`${uid}-primary-unit`}
                    value={primaryUnit}
                    onChange={(event) => { setPrimaryUnit(event.target.value); clearFieldError('primaryUnit'); clearFieldError('primaryValue') }}
                    list={primaryUnitsId}
                    autoComplete="off"
                    placeholder="如 minute、CNY"
                    disabled={saving}
                    aria-invalid={Boolean(fieldErrors.primaryUnit) || undefined}
                    aria-describedby={fieldErrors.primaryUnit ? `${uid}-primary-unit-error` : `${uid}-primary-unit-hint`}
                    className={inputClass}
                  />
                  <datalist id={primaryUnitsId}>
                    {primaryUnitOptions.map((unit) => (
                      <option key={unit} value={unit} label={formatUnit(unit) === unit ? unit : `${formatUnit(unit)}（${unit}）`} />
                    ))}
                  </datalist>
                  {!fieldErrors.primaryUnit && primaryUnit && (
                    <p id={`${uid}-primary-unit-hint`} className="text-[11px] leading-5 text-[var(--ink-500)]">
                      展示为「{formatUnit(primaryUnit)}」；请填写后端单位代码。
                    </p>
                  )}
                  <FieldError id={`${uid}-primary-unit-error`} message={fieldErrors.primaryUnit} />
                </div>
              </div>
            </fieldset>

            {metricRows.length > 0 && (
              <fieldset className="grid gap-2.5">
                <legend className="text-[13px] font-medium text-[var(--ink-900)]">补充指标</legend>
                <p className="text-[11px] leading-5 text-[var(--ink-500)]">
                  数值和单位同时填写才会保存；清空数值会移除这项指标。
                </p>
                <div className="grid gap-2.5">
                  {metricRows.map((row) => {
                    const errorId = `${uid}-metric-${row.key}-error`
                    const unitsId = `${uid}-metric-${row.key}-units`
                    return (
                      <div key={row.key} className="rounded-[14px] border border-[var(--line-soft)] bg-[var(--surface)]/65 px-3 pb-3 pt-2.5">
                        <div className="mb-2 flex flex-wrap items-baseline gap-x-2">
                          <span className="text-[13px] font-medium leading-5 text-[var(--ink-900)]">{row.label}</span>
                          {row.label !== row.key && <span className="text-[11px] text-[var(--ink-500)]">{row.key}</span>}
                        </div>
                        <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,0.8fr)] gap-2.5">
                          <Input
                            aria-label={`${row.label}数值`}
                            value={row.value}
                            onChange={(event) => updateMetric(row.key, { value: event.target.value })}
                            inputMode="decimal"
                            autoComplete="off"
                            placeholder="数值"
                            disabled={saving}
                            aria-invalid={Boolean(fieldErrors.metrics) || undefined}
                            aria-describedby={fieldErrors.metrics ? errorId : undefined}
                            className={cn(inputClass, 'font-numeric min-h-11 text-sm')}
                          />
                          <Input
                            aria-label={`${row.label}单位`}
                            value={row.unit}
                            onChange={(event) => updateMetric(row.key, { unit: event.target.value })}
                            list={unitsId}
                            autoComplete="off"
                            placeholder="单位代码"
                            disabled={saving}
                            aria-invalid={Boolean(fieldErrors.metrics) || undefined}
                            aria-describedby={fieldErrors.metrics ? errorId : undefined}
                            className={cn(inputClass, 'min-h-11 text-sm')}
                          />
                          <datalist id={unitsId}>
                            {row.unitOptions.map((unit) => (
                              <option key={unit} value={unit} label={formatUnit(unit) === unit ? unit : `${formatUnit(unit)}（${unit}）`} />
                            ))}
                          </datalist>
                        </div>
                      </div>
                    )
                  })}
                  <FieldError id={`${uid}-metrics-error`} message={fieldErrors.metrics} />
                </div>
              </fieldset>
            )}

            {(dataFields.length > 0 || showGenericNote) && (
              <fieldset className="grid gap-3">
                <legend className="text-[13px] font-medium text-[var(--ink-900)]">明细</legend>
                {dataFields.map((field) => {
                  const fieldId = `${uid}-data-${field.key}`
                  const errorKey = `data.${field.key}`
                  const message = fieldErrors[errorKey]
                  const errorId = `${fieldId}-error`
                  const label = `${field.label}${field.required ? '' : '（可选）'}`
                  if (field.type === 'select' || field.type === 'enum') {
                    return (
                      <div key={field.key} className="grid min-w-0 gap-2">
                        <Label htmlFor={fieldId} className={labelClass}>{label}</Label>
                        <select
                          id={fieldId}
                          value={field.value}
                          onChange={(event) => { setDataFields((prev) => prev.map((item) => item.key === field.key ? { ...item, value: event.target.value } : item)); clearFieldError(errorKey) }}
                          disabled={saving}
                          aria-invalid={Boolean(message) || undefined}
                          aria-describedby={message ? errorId : undefined}
                          className="min-h-11 w-full rounded-[12px] border border-[var(--line)] bg-[var(--field)] px-3.5 text-[15px] text-[var(--ink-900)] outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] aria-[invalid=true]:border-[var(--clay-500)]"
                        >
                          <option value="">不填写</option>
                          {field.options.map((option) => <option key={option} value={option}>{option}</option>)}
                        </select>
                        <FieldError id={errorId} message={message} />
                      </div>
                    )
                  }
                  const isLong = field.type === 'text' || field.type === 'textarea' || field.type === 'note'
                  const isList = field.type === 'string_list'
                  return (
                    <div key={field.key} className="grid min-w-0 gap-2">
                      <Label htmlFor={fieldId} className={labelClass}>{label}</Label>
                      {isLong ? (
                        <textarea
                          id={fieldId}
                          value={field.value}
                          onChange={(event) => { setDataFields((prev) => prev.map((item) => item.key === field.key ? { ...item, value: event.target.value } : item)); clearFieldError(errorKey) }}
                          rows={2}
                          disabled={saving}
                          aria-invalid={Boolean(message) || undefined}
                          aria-describedby={message ? errorId : isList ? `${fieldId}-hint` : undefined}
                          className="min-h-[72px] w-full resize-y rounded-[12px] border border-[var(--line)] bg-[var(--field)] px-3.5 py-2.5 text-[15px] leading-7 text-[var(--ink-900)] outline-none placeholder:text-[var(--muted-foreground)]/55 focus-visible:ring-2 focus-visible:ring-[var(--ring)] aria-[invalid=true]:border-[var(--clay-500)]"
                        />
                      ) : (
                        <Input
                          id={fieldId}
                          value={field.value}
                          onChange={(event) => { setDataFields((prev) => prev.map((item) => item.key === field.key ? { ...item, value: event.target.value } : item)); clearFieldError(errorKey) }}
                          inputMode={isList ? 'text' : field.type === 'number' || field.type === 'integer' || field.type === 'decimal' ? 'decimal' : 'text'}
                          autoComplete="off"
                          disabled={saving}
                          aria-invalid={Boolean(message) || undefined}
                          aria-describedby={message ? errorId : isList ? `${fieldId}-hint` : undefined}
                          className={inputClass}
                        />
                      )}
                      {isList && (
                        <p id={`${fieldId}-hint`} className="text-[11px] leading-5 text-[var(--ink-500)]">
                          多项用顿号或逗号分开，例如：俯卧撑、引体向上。
                        </p>
                      )}
                      <FieldError id={errorId} message={message} />
                    </div>
                  )
                })}
                {showGenericNote && (
                  <div className="grid min-w-0 gap-2">
                    <Label htmlFor={`${uid}-note`} className={labelClass}>备注<span className="ml-1 font-normal text-[var(--ink-500)]">（可选）</span></Label>
                    <textarea
                      id={`${uid}-note`}
                      value={note}
                      onChange={(event) => { setNote(event.target.value); clearFieldError('data') }}
                      rows={2}
                      disabled={saving}
                      placeholder="补充说明，例如商超、同行的人或当时的感受"
                      aria-invalid={Boolean(fieldErrors.data) || undefined}
                      aria-describedby={fieldErrors.data ? `${uid}-note-error` : undefined}
                      className="min-h-[72px] w-full resize-y rounded-[12px] border border-[var(--line)] bg-[var(--field)] px-3.5 py-2.5 text-[15px] leading-7 text-[var(--ink-900)] outline-none placeholder:text-[var(--muted-foreground)]/55 focus-visible:ring-2 focus-visible:ring-[var(--ring)] aria-[invalid=true]:border-[var(--clay-500)]"
                    />
                    <FieldError id={`${uid}-note-error`} message={fieldErrors.data} />
                  </div>
                )}
                {fieldErrors.data && !showGenericNote && <FieldError id={`${uid}-data-error`} message={fieldErrors.data} />}
              </fieldset>
            )}

            {!online && (
              <p role="status" className="rounded-[12px] bg-[var(--warning-soft)] px-3.5 py-2 text-xs leading-5 text-[var(--clay-600)]">
                当前没有网络，联网后再保存修改。
              </p>
            )}
            {kind && (
              <p className="text-[11px] leading-5 text-[var(--ink-500)]">
                种类：{kind.name || kind.code}。保存时会按记录的最新版本校验，不会悄悄覆盖别处的修改。
              </p>
            )}
          </div>
        )}
      </div>

      <footer className="shrink-0 border-t border-[var(--line-soft)] bg-[var(--surface)]/95 px-5 pb-[calc(env(safe-area-inset-bottom,0px)+14px)] pt-3.5 sm:flex sm:items-center sm:justify-end sm:gap-2.5 sm:px-6">
        <div className="grid grid-cols-2 gap-2.5 sm:flex sm:items-center">
          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            className="inline-flex min-h-11 items-center justify-center rounded-full border border-[var(--line)] bg-[var(--surface)] px-5 text-sm font-medium text-[var(--ink-900)] transition-colors hover:bg-[var(--paper-100)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-45"
          >
            取消
          </button>
          <button
            type="submit"
            disabled={saving || !online || readOnly}
            aria-busy={saving || undefined}
            className="inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full bg-[var(--primary)] px-5 text-sm font-medium text-[var(--primary-foreground)] shadow-[0_10px_20px_-14px_oklch(30%_0.07_155/0.8)] transition-all hover:bg-[var(--leaf-700)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-50"
          >
            {saving ? <LoaderCircle className="size-4 animate-spin" aria-hidden="true" /> : <Save className="size-4" aria-hidden="true" />}
            {saving ? '正在保存…' : '保存修改'}
          </button>
        </div>
      </footer>
    </form>
  )
}

function FieldError({ id, message }: { id: string; message?: string }) {
  if (!message) return null
  return (
    <p id={id} role="alert" className="text-xs leading-5 text-[var(--danger)]">
      {message}
    </p>
  )
}
