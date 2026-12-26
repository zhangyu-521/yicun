import { useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react'
import { AlertCircle, LoaderCircle, Plus, RefreshCw, Save, Trash2 } from 'lucide-react'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { cn } from '@/lib/utils'
import { readableError } from '@/lib/errors'
import {
  GOAL_AGGREGATION_LABELS,
  GOAL_COMPARATOR_LABELS,
  GOAL_RECURRENCE_LABELS,
  GOAL_STATUS_LABELS,
  GOAL_TYPE_LABELS,
  goalDefaultUnit,
  goalFieldLabel,
  goalUnitLabel,
  goalUnitSuggestions,
  localTodayDate,
  mergeGoalKindOptions,
} from '@/lib/goals'
import type {
  FieldErrors,
  GoalAggregation,
  GoalComparator,
  GoalCreatePayload,
  GoalFormSubmission,
  GoalKindOption,
  GoalMetricConfig,
  GoalMilestoneInput,
  GoalRecurrence,
  GoalRefreshResult,
  GoalStatus,
  GoalSubmitResult,
  GoalType,
  GoalUpdatePayload,
  GoalView,
} from '@/types'

interface GoalFormProps {
  mode: 'create' | 'edit'
  /** 编辑时的目标快照（字段初值与差异比较基准）；新建时为 null。 */
  goal: GoalView | null
  /** 编辑时当前应携带的 expectedVersion（冲突刷新后会更新）；新建时为 null。 */
  expectedVersion: number | null
  /** 来自 GET /record-kinds 或回退的常见种类；请求返回后可能更新。 */
  kindOptions: GoalKindOption[]
  saving: boolean
  onSavingChange: (saving: boolean) => void
  onSubmit: (submission: GoalFormSubmission) => Promise<GoalSubmitResult>
  /** 409 后刷新：拉最新列表与目标版本，编辑模式下返回最新 version 供自动重试。 */
  onRefreshConflict: () => Promise<GoalRefreshResult>
  /** 取消 / 返回 / 无修改：关闭表单，不保存。 */
  onCancel: () => void
}

const MAX_TITLE = 200
const MAX_DESCRIPTION = 2000
const MAX_MILESTONES = 50
const MAX_MILESTONE_TITLE = 200
const MAX_UNIT = 32
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const DECIMAL_RE = /^\d+(?:\.\d+)?$/
const TYPE_OPTIONS: readonly GoalType[] = ['metric', 'milestones', 'open']
const AGGREGATIONS: readonly GoalAggregation[] = ['count', 'sum', 'average']
const COMPARATORS: readonly GoalComparator[] = ['gte', 'lte']
const RECURRENCES: readonly GoalRecurrence[] = ['none', 'weekly', 'monthly']
const STATUS_OPTIONS: readonly GoalStatus[] = ['active', 'paused', 'achieved', 'abandoned']

interface MilestoneRow {
  key: string
  /** 已有里程碑保留原 id；新增项为 null（PATCH 时不带 id，由后端生成）。 */
  id: string | null
  title: string
  done: boolean
}

interface FormSnapshot {
  title: string
  description: string
  startOn: string
  targetOn: string
  status: GoalStatus
  recurrence: GoalRecurrence
  metric: GoalMetricConfig
  milestones: Array<{ id: string | null; title: string; done: boolean }>
}

function isValidDate(value: string): boolean {
  if (!DATE_RE.test(value)) return false
  const date = new Date(`${value}T00:00:00Z`)
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value
}

function initialMilestoneRows(goal: GoalView | null): MilestoneRow[] {
  if (goal?.type === 'milestones' && goal.milestones && goal.milestones.length > 0) {
    return goal.milestones.map((milestone) => ({
      key: `existing-${milestone.id}`,
      id: milestone.id,
      title: milestone.title,
      done: milestone.done,
    }))
  }
  return [{ key: 'new-1', id: null, title: '', done: false }]
}

/**
 * 目标编辑表单（GoalsSheet 内部视图，不单独开第二个 Dialog）。
 *
 * - 新建：POST /api/v1/goals；编辑：仅提交改动字段 + expectedVersion 的 PATCH，绝不发送 type；
 * - 里程碑 / 量化配置整体提交；已有里程碑保留 id 与 done，新增项不带 id；
 * - 后端 400 VALIDATION_ERROR：顶部显示 message，并列出 fields；字段错误同时标在对应输入旁；
 * - 后端 409 GOAL_VERSION_CONFLICT：提示刷新并重试，点击后拉最新版本并自动重试一次；
 * - 提交中禁用全部字段与按钮；取消 / 返回不保存。
 */
export function GoalForm({
  mode,
  goal,
  expectedVersion,
  kindOptions,
  saving,
  onSavingChange,
  onSubmit,
  onRefreshConflict,
  onCancel,
}: GoalFormProps) {
  const uid = useId()
  const isEdit = mode === 'edit' && goal !== null

  const titleId = `${uid}-title`
  const descriptionId = `${uid}-description`
  const startId = `${uid}-start`
  const targetOnId = `${uid}-target-on`
  const statusId = `${uid}-status`
  const kindId = `${uid}-kind`
  const aggregationId = `${uid}-aggregation`
  const comparatorId = `${uid}-comparator`
  const metricTargetId = `${uid}-metric-target`
  const unitId = `${uid}-unit`
  const recurrenceId = `${uid}-recurrence`
  const typeLabelId = `${uid}-type-label`

  const initialOptions = useMemo(
    () => mergeGoalKindOptions(kindOptions, goal?.metric?.kind ?? null),
    [kindOptions, goal],
  )
  const initialKind = goal?.metric?.kind
    ?? initialOptions.find((option) => option.code === 'exercise')?.code
    ?? initialOptions[0]?.code
    ?? 'exercise'
  const initialKindOption = initialOptions.find((option) => option.code === initialKind)
  const initialAggregation: GoalAggregation = goal?.metric?.aggregation ?? 'count'
  const initialComparator: GoalComparator = goal?.metric?.comparator ?? 'gte'
  const initialRecurrence: GoalRecurrence = goal?.recurrence ?? 'none'
  const initialUnit = goal?.metric ? goalUnitLabel(goal.metric.unit) : goalDefaultUnit(initialKindOption, initialAggregation)
  const initialStartOn = goal?.startOn || localTodayDate()
  const initialTargetOn = goal?.targetOn ?? ''

  const [type, setType] = useState<GoalType>(goal?.type ?? 'metric')
  const [title, setTitle] = useState(goal?.title ?? '')
  const [description, setDescription] = useState(goal?.description ?? '')
  const [startOn, setStartOn] = useState(initialStartOn)
  const [targetOn, setTargetOn] = useState(initialTargetOn)
  const [status, setStatus] = useState<GoalStatus>(goal?.status ?? 'active')
  const [kind, setKind] = useState(initialKind)
  const [aggregation, setAggregation] = useState<GoalAggregation>(initialAggregation)
  const [comparator, setComparator] = useState<GoalComparator>(initialComparator)
  const [metricTarget, setMetricTarget] = useState(goal?.metric?.target ?? '')
  const [unit, setUnit] = useState(initialUnit)
  const [recurrence, setRecurrence] = useState<GoalRecurrence>(initialRecurrence)
  const [milestoneRows, setMilestoneRows] = useState<MilestoneRow[]>(() => initialMilestoneRows(goal))
  const milestoneCounterRef = useRef(initialMilestoneRows(goal).length + 1)

  // 首次渲染时的字段值：编辑时作为差异比较基准，之后不随输入变化（避免保存时把未改字段一起提交）。
  const [snapshot] = useState<FormSnapshot>(() => ({
    title: title.trim(),
    description: description.trim(),
    startOn: startOn.trim(),
    targetOn: targetOn.trim(),
    status,
    recurrence,
    metric: {
      kind,
      aggregation,
      comparator,
      target: metricTarget.trim(),
      unit: unit.trim(),
    },
    milestones: milestoneRows.map((row) => ({ id: row.id, title: row.title.trim(), done: row.done })),
  }))

  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({})
  const [serverFields, setServerFields] = useState<FieldErrors>({})
  const [generalError, setGeneralError] = useState('')
  const [conflict, setConflict] = useState(false)
  const [statusMessage, setStatusMessage] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const [focusMilestone, setFocusMilestone] = useState<number | null>(null)
  const submittingRef = useRef(false)
  const mountedRef = useRef(true)
  const scrollRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  useEffect(() => {
    if (focusMilestone === null) return
    const timer = window.setTimeout(() => {
      document.getElementById(`${uid}-milestone-${focusMilestone}`)?.focus()
      setFocusMilestone(null)
    }, 0)
    return () => window.clearTimeout(timer)
  }, [focusMilestone, uid])

  const options = useMemo(() => mergeGoalKindOptions(kindOptions, kind), [kindOptions, kind])
  const selectedKind = options.find((option) => option.code === kind)
  const unitSuggestions = useMemo(
    () => goalUnitSuggestions(selectedKind, aggregation),
    [selectedKind, aggregation],
  )

  const titleError = fieldErrors.title
  const descriptionError = fieldErrors.description
  const startOnError = fieldErrors.startOn
  const targetOnError = fieldErrors.targetOn
  const statusError = fieldErrors.status
  const kindError = fieldErrors['metric.kind']
  const aggregationError = fieldErrors['metric.aggregation']
  const comparatorError = fieldErrors['metric.comparator']
  const metricTargetError = fieldErrors['metric.target']
  const unitError = fieldErrors['metric.unit']
  const metricGroupError = fieldErrors.metric
  const recurrenceError = fieldErrors.recurrence
  const milestoneRowErrorKeys = new Set(milestoneRows.map((_, index) => `milestones.${index}.title`))
  const milestonesError = fieldErrors.milestones
    ?? fieldErrors['milestones.title']
    ?? Object.entries(fieldErrors).find(([key]) => key.startsWith('milestones') && !milestoneRowErrorKeys.has(key))?.[1]
  const serverEntries = Object.entries(serverFields)

  function removeErrorKeys(predicate: (key: string) => boolean) {
    setFieldErrors((prev) => {
      let changed = false
      const next: FieldErrors = {}
      for (const [key, value] of Object.entries(prev)) {
        if (predicate(key)) {
          changed = true
          continue
        }
        next[key] = value
      }
      return changed ? next : prev
    })
    setServerFields((prev) => {
      let changed = false
      const next: FieldErrors = {}
      for (const [key, value] of Object.entries(prev)) {
        if (predicate(key)) {
          changed = true
          continue
        }
        next[key] = value
      }
      return changed ? next : prev
    })
  }

  function clearFieldError(...keys: string[]) {
    removeErrorKeys((key) => keys.includes(key))
  }

  function clearMilestoneErrors() {
    removeErrorKeys((key) => key.startsWith('milestones'))
  }

  function scrollToTop() {
    if (scrollRef.current) scrollRef.current.scrollTop = 0
  }

  function handleTypeChange(nextType: GoalType) {
    if (nextType === type) return
    setType(nextType)
    setFieldErrors({})
    setServerFields({})
    setGeneralError('')
    setConflict(false)
    setStatusMessage('')
    scrollToTop()
  }

  function handleKindChange(nextCode: string) {
    setKind(nextCode)
    setStatusMessage('')
    const nextOption = options.find((option) => option.code === nextCode)
      ?? mergeGoalKindOptions(kindOptions, nextCode).find((option) => option.code === nextCode)
    const nextDefault = goalDefaultUnit(nextOption, aggregation)
    if (nextDefault) setUnit(nextDefault)
    clearFieldError('metric.kind', 'metric.unit')
  }

  function handleAggregationChange(nextAggregation: GoalAggregation) {
    setAggregation(nextAggregation)
    setStatusMessage('')
    const previousDefault = goalDefaultUnit(selectedKind, aggregation)
    const nextDefault = goalDefaultUnit(selectedKind, nextAggregation)
    if (nextDefault && (!unit.trim() || unit === previousDefault)) setUnit(nextDefault)
    clearFieldError('metric.aggregation', 'metric.unit')
  }

  function addMilestone() {
    if (milestoneRows.length >= MAX_MILESTONES) return
    const nextIndex = milestoneRows.length
    const key = `new-${milestoneCounterRef.current}`
    milestoneCounterRef.current += 1
    setMilestoneRows((prev) => (prev.length >= MAX_MILESTONES ? prev : [...prev, { key, id: null, title: '', done: false }]))
    setFocusMilestone(nextIndex)
    clearMilestoneErrors()
    setStatusMessage('')
  }

  function removeMilestone(index: number) {
    if (milestoneRows.length <= 1) return
    setMilestoneRows((prev) => (prev.length <= 1 ? prev : prev.filter((_, itemIndex) => itemIndex !== index)))
    clearMilestoneErrors()
    setStatusMessage('')
    setFocusMilestone(Math.max(0, Math.min(index, milestoneRows.length - 2)))
  }

  function updateMilestone(index: number, value: string) {
    setMilestoneRows((prev) => prev.map((row, itemIndex) => (itemIndex === index ? { ...row, title: value } : row)))
    clearMilestoneErrors()
    setStatusMessage('')
  }

  function buildSubmission(expectedVersionOverride?: number): { submission: GoalFormSubmission | null; errors: FieldErrors } {
    const errors: FieldErrors = {}
    const nextTitle = title.trim()
    if (!nextTitle) errors.title = '请填写目标标题。'
    else if (Array.from(nextTitle).length > MAX_TITLE) errors.title = `标题最多 ${MAX_TITLE} 个字。`
    const nextDescription = description.trim()
    if (Array.from(nextDescription).length > MAX_DESCRIPTION) errors.description = `描述最多 ${MAX_DESCRIPTION} 个字。`
    const nextStartOn = startOn.trim()
    const startValid = isValidDate(nextStartOn)
    if (!startValid) errors.startOn = '请选择有效的开始日期。'
    const nextTargetOn = targetOn.trim()
    if (nextTargetOn && !isValidDate(nextTargetOn)) errors.targetOn = '请选择有效的目标日期。'
    else if (nextTargetOn && startValid && nextTargetOn < nextStartOn) errors.targetOn = '目标日期不能早于开始日期。'

    let metricPayload: GoalMetricConfig | null = null
    if (type === 'metric') {
      if (!kind) errors['metric.kind'] = '请选择记录种类。'
      const nextTarget = metricTarget.trim()
      if (!nextTarget) errors['metric.target'] = '请填写目标值。'
      else if (!DECIMAL_RE.test(nextTarget)) errors['metric.target'] = '目标值请填写不小于 0 的数字。'
      const nextUnit = unit.trim()
      if (!nextUnit) errors['metric.unit'] = '请填写单位。'
      else if (Array.from(nextUnit).length > MAX_UNIT) errors['metric.unit'] = `单位最多 ${MAX_UNIT} 个字。`
      if (kind && nextTarget && DECIMAL_RE.test(nextTarget) && nextUnit && Array.from(nextUnit).length <= MAX_UNIT) {
        metricPayload = { kind, aggregation, comparator, target: nextTarget, unit: nextUnit }
      }
    }

    let milestonePayload: GoalMilestoneInput[] | null = null
    if (type === 'milestones') {
      if (milestoneRows.length < 1) errors.milestones = '请至少填写一个里程碑。'
      else if (milestoneRows.length > MAX_MILESTONES) errors.milestones = `里程碑最多 ${MAX_MILESTONES} 项。`
      milestoneRows.forEach((row, index) => {
        const text = row.title.trim()
        if (!text) errors[`milestones.${index}.title`] = '请填写里程碑标题。'
        else if (Array.from(text).length > MAX_MILESTONE_TITLE) errors[`milestones.${index}.title`] = `里程碑标题最多 ${MAX_MILESTONE_TITLE} 个字。`
      })
      if (!errors.milestones && !Object.keys(errors).some((key) => key.startsWith('milestones.'))) {
        milestonePayload = milestoneRows.map((row) => (row.id
          ? { id: row.id, title: row.title.trim(), done: row.done }
          : { title: row.title.trim(), done: row.done }))
      }
    }

    if (Object.keys(errors).length > 0) return { submission: null, errors }

    if (mode === 'create') {
      const payload: GoalCreatePayload = {
        title: nextTitle,
        type,
        description: nextDescription || null,
        startOn: nextStartOn,
        targetOn: nextTargetOn || null,
      }
      if (type === 'metric' && metricPayload) {
        payload.recurrence = recurrence
        payload.metric = metricPayload
      }
      if (type === 'milestones' && milestonePayload) payload.milestones = milestonePayload
      return { submission: { mode: 'create', payload }, errors }
    }

    if (!goal) return { submission: null, errors: { request: '目标信息缺失，请重新打开编辑。' } }
    const update: GoalUpdatePayload = {
      expectedVersion: expectedVersionOverride ?? expectedVersion ?? goal.version,
    }
    if (nextTitle !== snapshot.title) update.title = nextTitle
    if (nextDescription !== snapshot.description) update.description = nextDescription || null
    if (nextStartOn !== snapshot.startOn) update.startOn = nextStartOn
    if (nextTargetOn !== snapshot.targetOn) update.targetOn = nextTargetOn || null
    if (status !== snapshot.status) update.status = status
    if (type === 'metric') {
      if (recurrence !== snapshot.recurrence) update.recurrence = recurrence
      if (metricPayload && (
        metricPayload.kind !== snapshot.metric.kind
        || metricPayload.aggregation !== snapshot.metric.aggregation
        || metricPayload.comparator !== snapshot.metric.comparator
        || metricPayload.target !== snapshot.metric.target
        || metricPayload.unit !== snapshot.metric.unit
      )) {
        update.metric = metricPayload
      }
    }
    if (type === 'milestones' && milestonePayload) {
      const before = snapshot.milestones
      const changed = milestonePayload.length !== before.length || milestonePayload.some((item, index) => {
        const old = before[index]
        return !old || old.id !== (item.id ?? null) || old.title !== item.title || old.done !== item.done
      })
      if (changed) update.milestones = milestonePayload
    }
    if (Object.keys(update).length <= 1) return { submission: null, errors }
    return { submission: { mode: 'edit', goalId: goal.id, payload: update }, errors }
  }

  async function submit(submission: GoalFormSubmission) {
    if (submittingRef.current) return
    submittingRef.current = true
    onSavingChange(true)
    setGeneralError('')
    setFieldErrors({})
    setServerFields({})
    setConflict(false)
    setStatusMessage('')
    let result: GoalSubmitResult = { ok: false, error: isEdit ? '保存修改没有成功，请稍后重试。' : '新建目标没有成功，请稍后重试。' }
    try {
      result = await onSubmit(submission)
    } catch (error) {
      result = { ok: false, error: readableError(error, isEdit ? '保存修改没有成功，请稍后重试。' : '新建目标没有成功，请稍后重试。') }
    } finally {
      submittingRef.current = false
      onSavingChange(false)
    }
    if (!mountedRef.current || result.ok) return
    const nextFieldErrors = result.fieldErrors ?? {}
    setFieldErrors(nextFieldErrors)
    setServerFields(nextFieldErrors)
    setGeneralError(result.error || (isEdit ? '保存修改没有成功，请稍后重试。' : '新建目标没有成功，请稍后重试。'))
    setConflict(result.conflict === true)
    scrollToTop()
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving || refreshing || submittingRef.current) return
    const { submission, errors } = buildSubmission()
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors)
      setServerFields({})
      setGeneralError('还有几处需要调整，已为你标出。')
      setConflict(false)
      setStatusMessage('')
      scrollToTop()
      return
    }
    if (!submission) {
      onCancel()
      return
    }
    await submit(submission)
  }

  async function handleRefreshRetry() {
    if (saving || refreshing || submittingRef.current) return
    setRefreshing(true)
    setStatusMessage('')
    let result: GoalRefreshResult
    try {
      result = await onRefreshConflict()
    } catch (error) {
      result = { ok: false, message: readableError(error, '刷新没有成功，请稍后重试。') }
    }
    if (!mountedRef.current) return
    if (!result.ok) {
      setRefreshing(false)
      setGeneralError(result.message || '刷新没有成功，请稍后重试。')
      return
    }
    if (mode === 'edit' && goal && result.version !== undefined) {
      const { submission, errors } = buildSubmission(result.version)
      setRefreshing(false)
      if (!submission) {
        setGeneralError('')
        setConflict(false)
        setFieldErrors(errors)
        setServerFields({})
        if (Object.keys(errors).length > 0) setGeneralError('还有几处需要调整，已为你标出。')
        else setStatusMessage('已刷新，请再次保存。')
        return
      }
      await submit(submission)
      return
    }
    setRefreshing(false)
    setGeneralError('')
    setConflict(false)
    setFieldErrors({})
    setServerFields({})
    setStatusMessage('已刷新，请再次保存。')
    window.setTimeout(() => {
      if (mountedRef.current) document.getElementById(titleId)?.focus()
    }, 0)
  }

  const inputClass = 'min-h-11 rounded-[12px] border-[var(--line)] bg-[var(--field)] px-3.5 text-[15px] placeholder:text-[var(--muted-foreground)]/55 focus-visible:ring-[var(--ring)] aria-[invalid=true]:border-[var(--clay-500)]'
  const dateInputClass = 'min-h-11 rounded-[12px] border-[var(--line)] bg-[var(--field)] px-2.5 text-[14px] focus-visible:ring-[var(--ring)] aria-[invalid=true]:border-[var(--clay-500)]'
  const selectClass = 'min-h-11 w-full min-w-0 rounded-[12px] border border-[var(--line)] bg-[var(--field)] px-3 text-[15px] text-[var(--ink-900)] outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:pointer-events-none disabled:opacity-60 aria-[invalid=true]:border-[var(--clay-500)]'
  const labelClass = 'text-[13px] font-medium text-[var(--ink-900)]'
  const textareaClass = 'min-h-[84px] w-full min-w-0 resize-y rounded-[12px] border border-[var(--line)] bg-[var(--field)] px-3.5 py-2.5 text-[15px] leading-7 text-[var(--ink-900)] outline-none placeholder:text-[var(--muted-foreground)]/55 focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:pointer-events-none disabled:opacity-60 aria-[invalid=true]:border-[var(--clay-500)]'
  const fieldsetClass = 'm-0 grid min-w-0 gap-3 rounded-[16px] border border-[var(--line-soft)] bg-[var(--mint-50)]/55 px-3.5 pb-3.5 pt-3'
  const secondaryButton = 'inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full border border-[var(--line)] bg-[var(--surface)] px-5 text-sm font-medium text-[var(--ink-900)] transition-colors hover:bg-[var(--paper-100)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)] disabled:pointer-events-none disabled:opacity-45'
  const primaryButton = 'inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full bg-[var(--primary)] px-5 text-sm font-medium text-[var(--primary-foreground)] shadow-[0_10px_20px_-14px_oklch(30%_0.07_155/0.8)] transition-all hover:bg-[var(--leaf-700)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)] disabled:pointer-events-none disabled:opacity-50'

  return (
    <form
      data-testid="goal-form"
      onSubmit={handleSubmit}
      noValidate
      aria-busy={saving || refreshing || undefined}
      className="flex min-h-0 min-w-0 flex-1 flex-col"
    >
      <div
        ref={scrollRef}
        className="chat-scroll min-h-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-contain px-4 pb-6 pt-4 sm:px-7 sm:pt-5"
      >
        <div className="grid min-w-0 gap-4">
          {generalError && (
            <div
              role="alert"
              data-testid="goal-form-error"
              className="flex min-w-0 items-start gap-2 rounded-[14px] bg-[var(--danger-soft)] px-3.5 py-2.5 text-[13px] leading-6 text-[var(--danger)]"
            >
              <AlertCircle className="mt-1 size-4 shrink-0" aria-hidden="true" />
              <div className="grid min-w-0 flex-1 gap-1.5">
                <p className="min-w-0 break-words [overflow-wrap:anywhere]">{generalError}</p>
                {serverEntries.length > 0 && (
                  <ul
                    data-testid="goal-form-error-fields"
                    className="grid min-w-0 gap-0.5 text-[12px] leading-5 [overflow-wrap:anywhere]"
                  >
                    {serverEntries.map(([key, message]) => (
                      <li key={key} className="min-w-0 break-words">
                        {goalFieldLabel(key)}：{message}
                      </li>
                    ))}
                  </ul>
                )}
                {conflict && (
                  <button
                    type="button"
                    data-testid="goal-form-refresh"
                    onClick={() => { void handleRefreshRetry() }}
                    disabled={refreshing || saving}
                    className="mt-1 inline-flex min-h-10 w-fit items-center justify-center gap-1.5 rounded-full bg-[var(--surface)] px-3.5 text-[12px] font-medium text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)] disabled:pointer-events-none disabled:opacity-50"
                  >
                    <RefreshCw className={cn('size-3.5', refreshing && 'animate-spin motion-reduce:animate-none')} aria-hidden="true" />
                    {refreshing ? '正在刷新…' : '刷新并重试'}
                  </button>
                )}
              </div>
            </div>
          )}
          {statusMessage && (
            <p
              role="status"
              data-testid="goal-form-status"
              className="rounded-[13px] bg-[var(--leaf-100)] px-3.5 py-2.5 text-[12px] leading-5 text-[var(--leaf-700)]"
            >
              {statusMessage}
            </p>
          )}

          <fieldset disabled={saving} className="m-0 grid min-w-0 gap-4 border-0 p-0">
            <legend className="sr-only">目标信息</legend>

            <div className="grid min-w-0 gap-2">
              <Label htmlFor={titleId} className={labelClass}>标题</Label>
              <Input
                id={titleId}
                data-testid="goal-form-title"
                value={title}
                onChange={(event) => {
                  setTitle(event.target.value)
                  clearFieldError('title')
                  setStatusMessage('')
                }}
                maxLength={MAX_TITLE}
                autoComplete="off"
                autoFocus
                disabled={saving}
                aria-invalid={Boolean(titleError) || undefined}
                aria-describedby={titleError ? `${titleId}-error` : undefined}
                className={inputClass}
              />
              <FieldError id={`${titleId}-error`} testId="goal-form-error-title" message={titleError} />
            </div>

            <div className="grid min-w-0 gap-2">
              <Label htmlFor={descriptionId} className={labelClass}>描述（可选）</Label>
              <textarea
                id={descriptionId}
                data-testid="goal-form-description"
                value={description}
                onChange={(event) => {
                  setDescription(event.target.value)
                  clearFieldError('description')
                  setStatusMessage('')
                }}
                rows={3}
                maxLength={MAX_DESCRIPTION}
                disabled={saving}
                aria-invalid={Boolean(descriptionError) || undefined}
                aria-describedby={descriptionError ? `${descriptionId}-error` : undefined}
                className={textareaClass}
              />
              <FieldError id={`${descriptionId}-error`} testId="goal-form-error-description" message={descriptionError} />
            </div>

            <div className="grid min-w-0 gap-2">
              <span id={typeLabelId} className={labelClass}>类型</span>
              {isEdit ? (
                <p
                  data-testid="goal-form-type-readonly"
                  aria-labelledby={typeLabelId}
                  className="flex min-h-11 items-center rounded-[12px] border border-[var(--line-soft)] bg-[var(--paper-100)]/50 px-3.5 text-[15px] text-[var(--ink-900)]"
                >
                  {GOAL_TYPE_LABELS[type]}
                </p>
              ) : (
                <div role="radiogroup" aria-labelledby={typeLabelId} className="grid min-w-0 grid-cols-3 gap-2">
                  {TYPE_OPTIONS.map((option) => (
                    <label key={option} className="relative block min-w-0 cursor-pointer">
                      <input
                        type="radio"
                        name={`${uid}-type`}
                        value={option}
                        checked={type === option}
                        onChange={() => handleTypeChange(option)}
                        data-testid={`goal-form-type-${option}`}
                        disabled={saving}
                        className="peer sr-only"
                      />
                      <span className="flex min-h-11 items-center justify-center rounded-full border border-[var(--line)] bg-[var(--surface)] px-2 text-center text-[13px] font-medium text-[var(--ink-900)] transition-colors hover:bg-[var(--paper-100)] peer-checked:border-[var(--leaf-700)] peer-checked:bg-[var(--leaf-700)] peer-checked:text-[var(--paper-50)] peer-focus-visible:ring-2 peer-focus-visible:ring-[var(--ring)] peer-focus-visible:ring-offset-2 peer-focus-visible:ring-offset-[var(--weekly-paper)] peer-disabled:pointer-events-none peer-disabled:opacity-55">
                        {GOAL_TYPE_LABELS[option]}
                      </span>
                    </label>
                  ))}
                </div>
              )}
            </div>

            <div className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="grid min-w-0 content-start gap-2">
                <Label htmlFor={startId} className={labelClass}>开始日期</Label>
                <Input
                  id={startId}
                  type="date"
                  data-testid="goal-form-start-on"
                  value={startOn}
                  onChange={(event) => {
                    setStartOn(event.target.value)
                    clearFieldError('startOn', 'targetOn')
                    setStatusMessage('')
                  }}
                  disabled={saving}
                  aria-invalid={Boolean(startOnError) || undefined}
                  aria-describedby={startOnError ? `${startId}-error` : undefined}
                  className={dateInputClass}
                />
                <FieldError id={`${startId}-error`} testId="goal-form-error-start-on" message={startOnError} />
              </div>
              <div className="grid min-w-0 content-start gap-2">
                <Label htmlFor={targetOnId} className={labelClass}>目标日期（可选）</Label>
                <Input
                  id={targetOnId}
                  type="date"
                  data-testid="goal-form-target-on"
                  value={targetOn}
                  onChange={(event) => {
                    setTargetOn(event.target.value)
                    clearFieldError('targetOn')
                    setStatusMessage('')
                  }}
                  disabled={saving}
                  aria-invalid={Boolean(targetOnError) || undefined}
                  aria-describedby={targetOnError ? `${targetOnId}-error` : undefined}
                  className={dateInputClass}
                />
                <FieldError id={`${targetOnId}-error`} testId="goal-form-error-target-on" message={targetOnError} />
              </div>
            </div>

            {isEdit && (
              <div className="grid min-w-0 gap-2">
                <Label htmlFor={statusId} className={labelClass}>状态</Label>
                <select
                  id={statusId}
                  data-testid="goal-form-status"
                  value={status}
                  onChange={(event) => {
                    setStatus(event.target.value as GoalStatus)
                    clearFieldError('status')
                    setStatusMessage('')
                  }}
                  disabled={saving}
                  aria-invalid={Boolean(statusError) || undefined}
                  aria-describedby={statusError ? `${statusId}-error` : undefined}
                  className={selectClass}
                >
                  {STATUS_OPTIONS.map((option) => (
                    <option key={option} value={option}>{GOAL_STATUS_LABELS[option]}</option>
                  ))}
                </select>
                <FieldError id={`${statusId}-error`} testId="goal-form-error-status" message={statusError} />
              </div>
            )}

            {type === 'metric' && (
              <fieldset className={fieldsetClass}>
                <legend className="px-1 text-[13px] font-medium text-[var(--ink-900)]">量化目标</legend>
                {metricGroupError && (
                  <p role="alert" data-testid="goal-form-error-metric" className="break-words text-xs leading-5 text-[var(--danger)] [overflow-wrap:anywhere]">
                    {metricGroupError}
                  </p>
                )}
                <div className="grid min-w-0 gap-2">
                  <Label htmlFor={kindId} className={labelClass}>记录种类</Label>
                  <select
                    id={kindId}
                    data-testid="goal-form-kind"
                    value={kind}
                    onChange={(event) => handleKindChange(event.target.value)}
                    disabled={saving}
                    aria-invalid={Boolean(kindError) || undefined}
                    aria-describedby={kindError ? `${kindId}-error` : undefined}
                    className={selectClass}
                  >
                    {options.map((option) => (
                      <option key={option.code} value={option.code}>{option.name}</option>
                    ))}
                  </select>
                  <FieldError id={`${kindId}-error`} testId="goal-form-error-metric-kind" message={kindError} />
                </div>
                <div className="grid min-w-0 grid-cols-2 gap-3">
                  <div className="grid min-w-0 content-start gap-2">
                    <Label htmlFor={aggregationId} className={labelClass}>统计方式</Label>
                    <select
                      id={aggregationId}
                      data-testid="goal-form-aggregation"
                      value={aggregation}
                      onChange={(event) => handleAggregationChange(event.target.value as GoalAggregation)}
                      disabled={saving}
                      aria-invalid={Boolean(aggregationError) || undefined}
                      aria-describedby={aggregationError ? `${aggregationId}-error` : undefined}
                      className={selectClass}
                    >
                      {AGGREGATIONS.map((option) => (
                        <option key={option} value={option}>{GOAL_AGGREGATION_LABELS[option]}</option>
                      ))}
                    </select>
                    <FieldError id={`${aggregationId}-error`} testId="goal-form-error-metric-aggregation" message={aggregationError} />
                  </div>
                  <div className="grid min-w-0 content-start gap-2">
                    <Label htmlFor={comparatorId} className={labelClass}>比较方式</Label>
                    <select
                      id={comparatorId}
                      data-testid="goal-form-comparator"
                      value={comparator}
                      onChange={(event) => {
                        setComparator(event.target.value as GoalComparator)
                        clearFieldError('metric.comparator')
                        setStatusMessage('')
                      }}
                      disabled={saving}
                      aria-invalid={Boolean(comparatorError) || undefined}
                      aria-describedby={comparatorError ? `${comparatorId}-error` : undefined}
                      className={selectClass}
                    >
                      {COMPARATORS.map((option) => (
                        <option key={option} value={option}>{GOAL_COMPARATOR_LABELS[option]}</option>
                      ))}
                    </select>
                    <FieldError id={`${comparatorId}-error`} testId="goal-form-error-metric-comparator" message={comparatorError} />
                  </div>
                </div>
                <div className="grid min-w-0 grid-cols-2 gap-3">
                  <div className="grid min-w-0 content-start gap-2">
                    <Label htmlFor={metricTargetId} className={labelClass}>目标值</Label>
                    <Input
                      id={metricTargetId}
                      data-testid="goal-form-target"
                      value={metricTarget}
                      onChange={(event) => {
                        setMetricTarget(event.target.value)
                        clearFieldError('metric.target')
                        setStatusMessage('')
                      }}
                      inputMode="decimal"
                      autoComplete="off"
                      disabled={saving}
                      aria-invalid={Boolean(metricTargetError) || undefined}
                      aria-describedby={metricTargetError ? `${metricTargetId}-error` : undefined}
                      className={cn(inputClass, 'font-numeric')}
                    />
                    <FieldError id={`${metricTargetId}-error`} testId="goal-form-error-metric-target" message={metricTargetError} />
                  </div>
                  <div className="grid min-w-0 content-start gap-2">
                    <Label htmlFor={unitId} className={labelClass}>单位</Label>
                    <Input
                      id={unitId}
                      data-testid="goal-form-unit"
                      value={unit}
                      onChange={(event) => {
                        setUnit(event.target.value)
                        clearFieldError('metric.unit')
                        setStatusMessage('')
                      }}
                      autoComplete="off"
                      disabled={saving}
                      aria-invalid={Boolean(unitError) || undefined}
                      aria-describedby={unitError ? `${unitId}-error` : undefined}
                      className={inputClass}
                    />
                    <FieldError id={`${unitId}-error`} testId="goal-form-error-metric-unit" message={unitError} />
                  </div>
                </div>
                {unitSuggestions.length > 0 && (
                  <div className="flex min-w-0 flex-wrap items-center gap-1.5" aria-label="单位建议">
                    <span className="text-[12px] text-[var(--ink-500)]">单位建议</span>
                    {unitSuggestions.map((suggestion, index) => (
                      <button
                        key={suggestion}
                        type="button"
                        data-testid={`goal-form-unit-suggestion-${index}`}
                        onClick={() => {
                          setUnit(suggestion)
                          clearFieldError('metric.unit')
                          setStatusMessage('')
                        }}
                        disabled={saving}
                        aria-pressed={unit.trim() === suggestion}
                        className={cn(
                          'min-h-8 rounded-full border px-2.5 text-[12px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)] disabled:pointer-events-none disabled:opacity-45',
                          unit.trim() === suggestion
                            ? 'border-[var(--leaf-700)] bg-[var(--leaf-700)] text-[var(--paper-50)]'
                            : 'border-[var(--line)] bg-[var(--surface)] text-[var(--ink-700)] hover:bg-[var(--paper-100)]',
                        )}
                      >
                        {suggestion}
                      </button>
                    ))}
                  </div>
                )}
                <div className="grid min-w-0 gap-2">
                  <Label htmlFor={recurrenceId} className={labelClass}>周期</Label>
                  <select
                    id={recurrenceId}
                    data-testid="goal-form-recurrence"
                    value={recurrence}
                    onChange={(event) => {
                      setRecurrence(event.target.value as GoalRecurrence)
                      clearFieldError('recurrence')
                      setStatusMessage('')
                    }}
                    disabled={saving}
                    aria-invalid={Boolean(recurrenceError) || undefined}
                    aria-describedby={recurrenceError ? `${recurrenceId}-error` : undefined}
                    className={selectClass}
                  >
                    {RECURRENCES.map((option) => (
                      <option key={option} value={option}>{GOAL_RECURRENCE_LABELS[option]}</option>
                    ))}
                  </select>
                  <FieldError id={`${recurrenceId}-error`} testId="goal-form-error-recurrence" message={recurrenceError} />
                </div>
              </fieldset>
            )}

            {type === 'milestones' && (
              <fieldset className={fieldsetClass}>
                <legend className="px-1 text-[13px] font-medium text-[var(--ink-900)]">里程碑</legend>
                <div className="grid min-w-0 gap-2">
                  {milestoneRows.map((row, index) => {
                    const rowError = fieldErrors[`milestones.${index}.title`]
                    const inputId = `${uid}-milestone-${index}`
                    return (
                      <div key={row.key} className="grid min-w-0 gap-1.5">
                        <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-1.5">
                          <Input
                            id={inputId}
                            data-testid={`goal-form-milestone-${index}`}
                            value={row.title}
                            onChange={(event) => updateMilestone(index, event.target.value)}
                            maxLength={MAX_MILESTONE_TITLE}
                            autoComplete="off"
                            placeholder="写下这一项"
                            aria-label={`第 ${index + 1} 项里程碑`}
                            disabled={saving}
                            aria-invalid={Boolean(rowError) || undefined}
                            aria-describedby={rowError ? `${inputId}-error` : undefined}
                            className={inputClass}
                          />
                          <button
                            type="button"
                            data-testid={`goal-form-remove-milestone-${index}`}
                            onClick={() => removeMilestone(index)}
                            disabled={saving || milestoneRows.length <= 1}
                            aria-label={`删除第 ${index + 1} 项里程碑`}
                            title="删除这一项"
                            className="grid size-11 shrink-0 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--paper-100)] hover:text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:pointer-events-none disabled:opacity-35"
                          >
                            <Trash2 className="size-4" aria-hidden="true" />
                          </button>
                        </div>
                        <FieldError id={`${inputId}-error`} testId={`goal-form-error-milestone-${index}`} message={rowError} />
                      </div>
                    )
                  })}
                  <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                    <button
                      type="button"
                      data-testid="goal-form-add-milestone"
                      onClick={addMilestone}
                      disabled={saving || milestoneRows.length >= MAX_MILESTONES}
                      className="inline-flex min-h-10 items-center justify-center gap-1.5 rounded-full border border-[var(--line)] bg-[var(--surface)] px-3.5 text-[13px] font-medium text-[var(--leaf-700)] transition-colors hover:bg-[var(--leaf-100)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)] disabled:pointer-events-none disabled:opacity-45"
                    >
                      <Plus className="size-3.5" aria-hidden="true" />
                      添加一项
                    </button>
                    <span className="font-numeric text-[12px] text-[var(--ink-500)]" aria-hidden="true">
                      {milestoneRows.length} / {MAX_MILESTONES}
                    </span>
                  </div>
                  <FieldError id={`${uid}-milestones-error`} testId="goal-form-error-milestones" message={milestonesError} />
                </div>
              </fieldset>
            )}
          </fieldset>
        </div>
      </div>

      <footer className="shrink-0 border-t border-[var(--line-soft)] bg-[var(--weekly-paper)]/95 px-4 pb-[calc(env(safe-area-inset-bottom,0px)+14px)] pt-3.5 sm:px-7">
        <div className="grid grid-cols-2 gap-2.5 sm:flex sm:items-center sm:justify-end">
          <button
            type="button"
            data-testid="goal-form-cancel"
            onClick={onCancel}
            disabled={saving || refreshing}
            className={secondaryButton}
          >
            取消
          </button>
          <button
            type="submit"
            data-testid="goal-form-submit"
            disabled={saving || refreshing}
            aria-busy={saving || undefined}
            className={primaryButton}
          >
            {saving
              ? <LoaderCircle className="size-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />
              : isEdit
                ? <Save className="size-4" aria-hidden="true" />
                : <Plus className="size-4" aria-hidden="true" />}
            {saving ? '正在保存…' : isEdit ? '保存修改' : '新建目标'}
          </button>
        </div>
      </footer>
    </form>
  )
}

function FieldError({ id, testId, message }: { id: string; testId: string; message?: string }) {
  if (!message) return null
  return (
    <p
      id={id}
      data-testid={testId}
      role="alert"
      className="min-w-0 break-words text-xs leading-5 text-[var(--danger)] [overflow-wrap:anywhere]"
    >
      {message}
    </p>
  )
}
