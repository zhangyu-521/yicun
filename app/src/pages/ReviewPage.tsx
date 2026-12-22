import { useState, type FormEvent } from 'react'
import { BookOpen, Check, Sprout } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { useTodayKey } from '@/hooks/useTodayKey'
import { buildAffirmationDraft, getTodayFacts, type TodayFacts } from '@/lib/closure'
import { formatFullDate, formatShortDate } from '@/lib/date'
import { clearReviewDraft, readReviewDraft, writeReviewDraft } from '@/lib/reviewDrafts'
import { cn } from '@/lib/utils'
import { useApp } from '@/store/AppContext'
import type { Reflection } from '@/types'

const fieldClass = 'min-h-28 rounded-2xl bg-[var(--field)] p-4 text-base leading-7'

function TodayFactsSection({ facts }: { facts: TodayFacts }) {
  return (
    <section
      aria-labelledby="facts-heading"
      data-testid="review-facts"
      className="rounded-3xl border border-[var(--line)] bg-[var(--surface)] p-5 shadow-[var(--shadow-soft)] sm:p-8"
    >
      <div className="flex items-start gap-3">
        <span className="grid size-10 shrink-0 place-items-center rounded-full bg-[var(--nav-active)] text-[var(--primary)]">
          <Sprout className="size-4" aria-hidden="true" />
        </span>
        <h2 id="facts-heading" className="font-display mt-1.5 text-2xl font-semibold">今天的事实</h2>
      </div>

      {facts.isEmpty ? (
        <p className="mt-5 rounded-2xl bg-[var(--nav-hover)] px-4 py-3 text-sm leading-6 text-[var(--muted-foreground)]">今天还没有记录</p>
      ) : (
        <div className="mt-6 grid gap-5">
          <div data-testid="fact-focus">
            <h3 className="text-xs font-semibold tracking-wide text-[var(--muted-foreground)]">关键进展</h3>
            {facts.focus ? (
              <div className="mt-2 flex flex-wrap items-start justify-between gap-3 rounded-2xl bg-[var(--field)] px-4 py-3">
                <div className="flex min-w-0 flex-1 items-start gap-2.5">
                  <span
                    className={cn(
                      'mt-0.5 grid size-6 shrink-0 place-items-center rounded-full',
                      facts.focus.action.completed
                        ? 'bg-[var(--primary)] text-[var(--primary-foreground)]'
                        : 'border border-[var(--line-strong)] text-transparent',
                    )}
                    aria-hidden="true"
                  >
                    {facts.focus.action.completed && <Check className="size-3.5" />}
                  </span>
                  <div className="min-w-0">
                    <p className={cn(
                      'text-[15px] leading-6 font-medium break-words',
                      facts.focus.action.completed && 'text-[var(--muted-foreground)]',
                    )}>
                      {facts.focus.action.title}
                    </p>
                    <p className="mt-0.5 text-xs leading-5 break-words text-[var(--muted-foreground)]">{facts.focus.goalTitle}</p>
                  </div>
                </div>
                <span className={cn(
                  'shrink-0 rounded-full px-3 py-1 text-xs font-medium',
                  facts.focus.action.completed
                    ? 'bg-[var(--nav-active)] text-[var(--primary)]'
                    : 'border border-[var(--line-strong)] text-[var(--muted-foreground)]',
                )}>
                  {facts.focus.action.completed ? '已完成' : '未完成'}
                </span>
              </div>
            ) : (
              <p className="mt-2 text-sm leading-6 text-[var(--muted-foreground)]">还没有关键进展</p>
            )}
          </div>

          <div data-testid="fact-goal-actions">
            <h3 className="text-xs font-semibold tracking-wide text-[var(--muted-foreground)]">已完成目标</h3>
            {facts.completedGoalActions.length > 0 ? (
              <ul className="mt-2 grid gap-2.5">
                {facts.completedGoalActions.map(({ action, goalTitle }) => (
                  <li key={action.id} className="flex items-start gap-2.5">
                    <Check className="mt-1 size-4 shrink-0 text-[var(--primary)]" aria-hidden="true" />
                    <p className="min-w-0 text-[15px] leading-6 break-words">
                      <span className="font-medium">{action.title}</span>
                      <span className="mt-0.5 block text-xs leading-5 break-words text-[var(--muted-foreground)]">{goalTitle}</span>
                    </p>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="mt-2 text-sm leading-6 text-[var(--muted-foreground)]">暂无</p>
            )}
          </div>

          <div data-testid="fact-ordinary">
            <h3 className="text-xs font-semibold tracking-wide text-[var(--muted-foreground)]">普通行动</h3>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
              <span data-testid="fact-ordinary-done" className="rounded-full bg-[var(--nav-active)] px-3.5 py-1.5 font-medium text-[var(--primary)]">已完成 {facts.ordinaryCompleted}</span>
              <span data-testid="fact-ordinary-pending" className="rounded-full border border-[var(--line-strong)] px-3.5 py-1.5 font-medium text-[var(--muted-foreground)]">未完成 {facts.ordinaryPending}</span>
            </div>
          </div>
        </div>
      )}
    </section>
  )
}

function ReviewForm({ today, savedReflection }: { today: string; savedReflection?: Reflection }) {
  const { state, saveReflection } = useApp()
  const pendingDraft = readReviewDraft(today)
  const [win, setWin] = useState(pendingDraft?.win ?? savedReflection?.win ?? '')
  const [lesson, setLesson] = useState(pendingDraft?.lesson ?? savedReflection?.lesson ?? '')
  const [nextStep, setNextStep] = useState(pendingDraft?.nextStep ?? savedReflection?.nextStep ?? '')
  // touched 只表示“用户手动改过肯定字段且尚未保存”。未 touched 且没有已保存复盘时，才展示系统草稿。
  const [touched, setTouched] = useState(pendingDraft?.touched ?? false)
  const [error, setError] = useState('')

  const draft = buildAffirmationDraft(state, today)
  const displayedWin = touched ? win : savedReflection ? savedReflection.win : draft

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    const winValue = displayedWin.trim()
    const lessonValue = lesson.trim()
    const nextValue = nextStep.trim()
    if (!winValue && !lessonValue && !nextValue) {
      setError('至少写一句再保存')
      return
    }
    saveReflection({ win: winValue, lesson: lessonValue, nextStep: nextValue })
    clearReviewDraft(today)
    // 保存后以用户保存下来的内容为准，哪怕肯定字段为空，也不再被草稿覆盖。
    setWin(winValue)
    setLesson(lessonValue)
    setNextStep(nextValue)
    setTouched(false)
    setError('')
    toast.success('已保存')
  }

  return (
    <form onSubmit={handleSubmit} className="min-w-0 rounded-3xl border border-[var(--line)] bg-[var(--surface)] p-5 shadow-[var(--shadow-soft)] sm:p-8">
      <div className="grid gap-7">
        <div className="grid gap-3">
          <div className="flex flex-wrap items-end justify-between gap-x-3 gap-y-1">
            <Label htmlFor="reflection-win" className="font-display text-lg font-semibold">做得不错的地方</Label>
            {!touched && !savedReflection && draft && (
              <span className="rounded-full bg-[var(--nav-active)] px-2.5 py-1 text-[11px] leading-4 font-medium text-[var(--primary)]">草稿</span>
            )}
          </div>
          <Textarea
            id="reflection-win"
            value={displayedWin}
            onChange={(event) => {
              const nextWin = event.target.value
              setTouched(true)
              setWin(nextWin)
              writeReviewDraft({ date: today, win: nextWin, lesson, nextStep, touched: true })
              if (error) setError('')
            }}
            className={fieldClass}
          />
        </div>
        <div className="grid gap-3">
          <Label htmlFor="reflection-lesson" className="font-display text-lg font-semibold">新的发现</Label>
          <Textarea
            id="reflection-lesson"
            value={lesson}
            onChange={(event) => {
              const nextLesson = event.target.value
              setLesson(nextLesson)
              writeReviewDraft({ date: today, win, lesson: nextLesson, nextStep, touched })
              if (error) setError('')
            }}
            className={fieldClass}
          />
        </div>
        <div className="grid gap-3">
          <Label htmlFor="reflection-next" className="font-display text-lg font-semibold">明天一小步</Label>
          <Textarea
            id="reflection-next"
            value={nextStep}
            onChange={(event) => {
              const nextValue = event.target.value
              setNextStep(nextValue)
              writeReviewDraft({ date: today, win, lesson, nextStep: nextValue, touched })
              if (error) setError('')
            }}
            className={fieldClass}
          />
        </div>
      </div>

      {error && <p role="alert" className="mt-5 text-sm text-[var(--danger)]">{error}</p>}
      <div className="mt-7 flex justify-end border-t border-[var(--line)] pt-6">
        <Button type="submit" aria-label="保存今日复盘" className="min-h-11 rounded-full px-6">
          <Check aria-hidden="true" />
          保存
        </Button>
      </div>
    </form>
  )
}

export default function ReviewPage() {
  const { state } = useApp()
  const today = useTodayKey()
  const todaysReflection = state.reflections.find((item) => item.date === today)
  const pastReflections = state.reflections.filter((item) => item.date !== today)
  const facts = getTodayFacts(state, today)

  return (
    <div className="mx-auto w-full max-w-6xl px-5 py-8 sm:px-8 md:py-12 lg:px-12">
      <p className="text-sm font-medium tracking-wide text-[var(--muted-foreground)]">{formatFullDate()}</p>

      <div className="mt-8 grid items-start gap-8 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <div className="grid min-w-0 content-start gap-6">
          <TodayFactsSection facts={facts} />
          <ReviewForm key={today} today={today} savedReflection={todaysReflection} />
        </div>

        <aside className="min-w-0" aria-labelledby="history-heading">
          <div className="flex items-center gap-3 px-1">
            <BookOpen className="size-5 text-[var(--primary)]" aria-hidden="true" />
            <h2 id="history-heading" className="font-display text-xl font-semibold">过往</h2>
          </div>
          {pastReflections.length > 0 ? (
            <div className="mt-5 grid gap-5">
              {pastReflections.map((reflection) => (
                <article key={reflection.date} className="border-l-2 border-[var(--line-strong)] pl-5">
                  <time className="text-sm font-medium text-[var(--primary)]" dateTime={reflection.date}>{formatShortDate(reflection.date)}</time>
                  {reflection.win && <p className="mt-2 text-base leading-7 break-words">{reflection.win}</p>}
                  {reflection.nextStep && <p className="mt-2 text-sm leading-6 break-words text-[var(--muted-foreground)]">→ {reflection.nextStep}</p>}
                </article>
              ))}
            </div>
          ) : (
            <div className="mt-5 rounded-2xl bg-[var(--nav-hover)] p-6">
              <p className="font-display text-lg font-medium text-[var(--muted-foreground)]">暂无记录</p>
            </div>
          )}
        </aside>
      </div>
    </div>
  )
}
