import { useId, useState, type FormEvent } from 'react'
import { AlertCircle, BellRing, LoaderCircle, Save, X } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { localPartsInTimeZone } from '@/lib/format'
import type { ReminderBlockModel } from '@/lib/blocks'
import type { ReminderEditChanges } from '@/hooks/useChat'
import type { FieldErrors, RecordEditResult } from '@/types'

interface ReminderEditDialogProps {
  reminder: ReminderBlockModel | null
  online: boolean
  onClose: () => void
  onSubmit: (previous: ReminderBlockModel, changes: ReminderEditChanges) => Promise<RecordEditResult>
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d$/

function initialParts(reminder: ReminderBlockModel): { deliverOn: string; localTime: string } {
  if (reminder.deliverOn && reminder.localTime) return { deliverOn: reminder.deliverOn, localTime: reminder.localTime }
  const local = localPartsInTimeZone(reminder.deliverAt, reminder.timezone)
  if (local) return local
  const match = /^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})/.exec(reminder.displayTime ?? '')
  if (match) return { deliverOn: match[1], localTime: match[2] }
  return { deliverOn: '', localTime: '' }
}

export function ReminderEditDialog({ reminder, online, onClose, onSubmit }: ReminderEditDialogProps) {
  const [saving, setSaving] = useState(false)
  function handleOpenChange(next: boolean) {
    if (!next && !saving) onClose()
  }
  return (
    <Dialog open={Boolean(reminder)} onOpenChange={handleOpenChange}>
      <DialogContent
        showCloseButton={false}
        className="flex max-h-[min(88dvh,680px)] w-[calc(100vw-1.25rem)] max-w-[480px] flex-col gap-0 overflow-hidden rounded-[26px] border border-[var(--line)] bg-[var(--surface)] p-0 shadow-[var(--shadow-lift)] sm:max-w-[480px]"
      >
        {reminder && (
          <ReminderEditForm
            key={`${reminder.notificationId}:${reminder.version ?? 0}:${reminder.deliverAt}`}
            reminder={reminder}
            online={online}
            saving={saving}
            setSaving={setSaving}
            onClose={onClose}
            onSubmit={onSubmit}
          />
        )}
      </DialogContent>
    </Dialog>
  )
}

function ReminderEditForm({
  reminder,
  online,
  saving,
  setSaving,
  onClose,
  onSubmit,
}: {
  reminder: ReminderBlockModel
  online: boolean
  saving: boolean
  setSaving: (value: boolean) => void
  onClose: () => void
  onSubmit: (previous: ReminderBlockModel, changes: ReminderEditChanges) => Promise<RecordEditResult>
}) {
  const uid = useId()
  const initial = initialParts(reminder)
  const [title, setTitle] = useState(reminder.title)
  const [deliverOn, setDeliverOn] = useState(initial.deliverOn)
  const [localTime, setLocalTime] = useState(initial.localTime)
  const [generalError, setGeneralError] = useState('')
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({})

  function clearError(key: string) {
    setFieldErrors((prev) => {
      if (!prev[key]) return prev
      const next = { ...prev }
      delete next[key]
      return next
    })
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    if (!online) {
      setGeneralError('当前没有网络，联网后再修改提醒。')
      return
    }
    const errors: FieldErrors = {}
    const nextTitle = title.trim()
    if (!nextTitle) errors.title = '请填写提醒标题。'
    else if (nextTitle.length > 200) errors.title = '标题最多 200 个字。'
    const nextDate = deliverOn.trim()
    if (!DATE_RE.test(nextDate) || Number.isNaN(Date.parse(`${nextDate}T00:00:00Z`))) errors.deliverOn = '请选择有效的提醒日期。'
    const nextTime = localTime.trim()
    if (!TIME_RE.test(nextTime)) errors.localTime = '请选择有效的提醒时间。'
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors)
      setGeneralError('还有几处需要调整，已为你标出。')
      return
    }
    const changes: ReminderEditChanges = {}
    if (nextTitle !== reminder.title) changes.title = nextTitle
    if (nextDate !== initial.deliverOn || nextTime !== initial.localTime) {
      changes.deliverOn = nextDate
      changes.localTime = nextTime
    }
    if (Object.keys(changes).length === 0) {
      onClose()
      return
    }
    setSaving(true)
    setGeneralError('')
    setFieldErrors({})
    const result = await onSubmit(reminder, changes)
    setSaving(false)
    if (result.ok) {
      onClose()
      return
    }
    setFieldErrors(result.fieldErrors ?? {})
    setGeneralError(result.error || '修改提醒没有成功，请稍后重试。')
  }

  const inputClass = 'min-h-11 rounded-[12px] border-[var(--line)] bg-[var(--field)] px-3.5 text-[15px] focus-visible:ring-[var(--ring)] aria-[invalid=true]:border-[var(--clay-500)]'
  const labelClass = 'text-[13px] font-medium text-[var(--ink-900)]'

  return (
    <form onSubmit={handleSubmit} noValidate aria-busy={saving || undefined} className="flex min-h-0 flex-1 flex-col">
      <DialogHeader className="shrink-0 flex-row items-start justify-between gap-3 space-y-0 border-b border-[var(--line-soft)] px-5 pb-4 pt-5 text-left sm:px-6">
        <div className="min-w-0">
          <span className="mb-2 inline-flex items-center gap-1.5 rounded-full bg-[var(--warning-soft)] px-2.5 py-0.5 text-[11px] font-medium leading-5 tracking-[0.08em] text-[var(--clay-600)]">
            <BellRing className="size-3.5" aria-hidden="true" />
            修改提醒
          </span>
          <DialogTitle className="font-display break-words text-[22px] font-semibold leading-snug tracking-[0.02em] text-[var(--foreground)]">
            {reminder.title}
          </DialogTitle>
          <DialogDescription className="mt-1 text-xs leading-5 text-[var(--ink-500)]">
            只修改这一次提醒的标题和本地时间，不会变成周期提醒。时区：{reminder.timezone}。
          </DialogDescription>
        </div>
        <button
          type="button"
          onClick={() => { if (!saving) onClose() }}
          disabled={saving}
          aria-label="关闭提醒修改面板"
          className="grid size-11 shrink-0 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:pointer-events-none disabled:opacity-45"
        >
          <X className="size-[19px]" aria-hidden="true" />
        </button>
      </DialogHeader>

      <div className="chat-scroll min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 py-5 sm:px-6">
        <div className="grid gap-4">
          {generalError && (
            <div role="alert" className="flex items-start gap-2 rounded-[14px] bg-[var(--danger-soft)] px-3.5 py-2.5 text-[13px] leading-6 text-[var(--danger)]">
              <AlertCircle className="mt-1 size-4 shrink-0" aria-hidden="true" />
              <span className="min-w-0 break-words">{generalError}</span>
            </div>
          )}
          <div className="grid gap-2">
            <Label htmlFor={`${uid}-title`} className={labelClass}>提醒标题</Label>
            <Input
              id={`${uid}-title`}
              value={title}
              onChange={(event) => { setTitle(event.target.value); clearError('title') }}
              maxLength={200}
              disabled={saving}
              aria-invalid={Boolean(fieldErrors.title) || undefined}
              aria-describedby={fieldErrors.title ? `${uid}-title-error` : undefined}
              className={inputClass}
            />
            {fieldErrors.title && <p id={`${uid}-title-error`} role="alert" className="text-xs leading-5 text-[var(--danger)]">{fieldErrors.title}</p>}
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div className="grid min-w-0 gap-2">
              <Label htmlFor={`${uid}-date`} className={labelClass}>提醒日期</Label>
              <Input
                id={`${uid}-date`}
                type="date"
                value={deliverOn}
                onChange={(event) => { setDeliverOn(event.target.value); clearError('deliverOn'); clearError('localTime') }}
                disabled={saving}
                aria-invalid={Boolean(fieldErrors.deliverOn) || undefined}
                aria-describedby={fieldErrors.deliverOn ? `${uid}-date-error` : undefined}
                className={inputClass}
              />
              {fieldErrors.deliverOn && <p id={`${uid}-date-error`} role="alert" className="text-xs leading-5 text-[var(--danger)]">{fieldErrors.deliverOn}</p>}
            </div>
            <div className="grid min-w-0 gap-2">
              <Label htmlFor={`${uid}-time`} className={labelClass}>提醒时间</Label>
              <Input
                id={`${uid}-time`}
                type="time"
                value={localTime}
                onChange={(event) => { setLocalTime(event.target.value); clearError('localTime') }}
                disabled={saving}
                aria-invalid={Boolean(fieldErrors.localTime) || undefined}
                aria-describedby={fieldErrors.localTime ? `${uid}-time-error` : undefined}
                className={inputClass}
              />
              {fieldErrors.localTime && <p id={`${uid}-time-error`} role="alert" className="text-xs leading-5 text-[var(--danger)]">{fieldErrors.localTime}</p>}
            </div>
          </div>
          <p className="rounded-[13px] bg-[var(--paper-100)]/60 px-3.5 py-2.5 text-[11px] leading-5 text-[var(--ink-500)]">
            时间按 {reminder.timezone} 的本地时钟填写。只能改尚未发送的提醒；新时间需要晚于现在。已发送、已取消或已过期的提醒不能再改。
          </p>
          {!online && (
            <p role="status" className="rounded-[12px] bg-[var(--warning-soft)] px-3.5 py-2 text-xs leading-5 text-[var(--clay-600)]">
              当前没有网络，联网后再保存修改。
            </p>
          )}
        </div>
      </div>

      <footer className="shrink-0 border-t border-[var(--line-soft)] px-5 pb-[calc(env(safe-area-inset-bottom,0px)+14px)] pt-3.5 sm:px-6">
        <div className="grid grid-cols-2 gap-2.5 sm:flex sm:justify-end">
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
            disabled={saving || !online}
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
