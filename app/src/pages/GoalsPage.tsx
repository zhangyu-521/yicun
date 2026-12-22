import { useState } from 'react'
import { useNavigate } from 'react-router'
import { CalendarDays, CalendarPlus, Flag, Pencil, Plus, Sprout, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { AddGoalDialog } from '@/components/AddGoalDialog'
import { GoalNextActionDialog } from '@/components/GoalNextActionDialog'
import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/progress'
import { useApp } from '@/store/AppContext'

export default function GoalsPage() {
  const { state, updateGoalProgress, deleteGoal, addGoalNextActionToToday } = useApp()
  const navigate = useNavigate()
  const [editingGoalId, setEditingGoalId] = useState<string | null>(null)
  const editingGoal = state.goals.find((goal) => goal.id === editingGoalId) ?? null

  function handleDelete(id: string, title: string) {
    if (window.confirm(`确定移除目标「${title}」吗？关联的行动会保留，但会取消与这个目标的关联。`)) {
      deleteGoal(id)
    }
  }

  function handleAddToToday(goalId: string) {
    const result = addGoalNextActionToToday(goalId)
    if (result.status === 'added') {
      toast.success('已加入今天', {
        action: { label: '前往今日', onClick: () => navigate('/') },
      })
      return
    }
    if (result.status === 'duplicate') {
      toast.info('已在今天', {
        action: { label: '前往今日', onClick: () => navigate('/') },
      })
      return
    }
    toast.error(result.reason === 'empty' ? '还没有下一步。' : '目标不存在。')
  }

  return (
    <div className="mx-auto w-full max-w-6xl px-5 py-8 sm:px-8 md:py-12 lg:px-12">
      <div className="flex items-center justify-end">
        <AddGoalDialog />
      </div>
      
      <section className="mt-8 grid gap-5 lg:grid-cols-2" aria-label="目标列表">
        {state.goals.map((goal) => {
          const nextAction = goal.nextAction.trim()
          return (
            <article key={goal.id} aria-labelledby={`goal-title-${goal.id}`} className="flex min-w-0 flex-col rounded-3xl border border-[var(--line)] bg-[var(--surface)] p-6 shadow-[var(--shadow-soft)] sm:p-7">
              <div className="flex items-start justify-between gap-4">
                <span className="grid size-11 shrink-0 place-items-center rounded-full bg-[var(--nav-active)] text-[var(--primary)]">
                  <Flag className="size-5" aria-hidden="true" />
                </span>
                <button
                  type="button"
                  onClick={() => handleDelete(goal.id, goal.title)}
                  className="grid size-11 shrink-0 cursor-pointer place-items-center rounded-full text-[var(--muted-foreground)] transition-colors hover:bg-[var(--danger-soft)] hover:text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                  aria-label={`移除目标：${goal.title}`}
                >
                  <Trash2 className="size-4" aria-hidden="true" />
                </button>
              </div>

              <h2 id={`goal-title-${goal.id}`} className="font-display mt-5 text-2xl leading-8 font-semibold break-words">{goal.title}</h2>
              {goal.why && (
                <p className="mt-3 text-[15px] leading-6 break-words text-[var(--muted-foreground)]">{goal.why}</p>
              )}
              {goal.targetDate && (
                <p className="mt-4 flex items-center gap-2 text-sm text-[var(--muted-foreground)]">
                  <CalendarDays className="size-4 shrink-0" aria-hidden="true" />
                  {goal.targetDate}
                </p>
              )}

              <section
                aria-labelledby={`goal-next-heading-${goal.id}`}
                className="mt-6 min-w-0 rounded-2xl border border-[var(--line)] bg-[var(--field)] p-4 sm:p-5"
              >
                <div className="flex items-center gap-2 text-[var(--primary)]">
                  <Sprout className="size-4 shrink-0" aria-hidden="true" />
                  <h3 id={`goal-next-heading-${goal.id}`} className="text-sm font-semibold tracking-wide">下一步</h3>
                </div>
                {nextAction ? (
                  <>
                    <p className="font-display mt-3 text-lg leading-8 font-medium break-words">{nextAction}</p>
                    <div className="mt-4 flex flex-wrap items-center gap-2">
                      <Button type="button" onClick={() => handleAddToToday(goal.id)} className="min-h-11 rounded-full px-5">
                        <CalendarPlus aria-hidden="true" />
                        加入今天
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        onClick={() => setEditingGoalId(goal.id)}
                        className="min-h-11 rounded-full px-4 text-[var(--primary)] hover:bg-[var(--nav-active)] hover:text-[var(--primary)]"
                      >
                        <Pencil aria-hidden="true" />
                        修改
                      </Button>
                    </div>
                  </>
                ) : (
                  <>
                    <p className="mt-3 text-[15px] leading-7 text-[var(--muted-foreground)]">还没有下一步</p>
                    <Button
                      type="button"
                      variant="outline"
                      aria-label="设定下一步"
                      onClick={() => setEditingGoalId(goal.id)}
                      className="mt-3 min-h-11 rounded-full border-[var(--line-strong)] bg-[var(--surface)] px-5 text-[var(--primary)] hover:bg-[var(--nav-active)] hover:text-[var(--primary)]"
                    >
                      <Plus aria-hidden="true" />
                      添加
                    </Button>
                  </>
                )}
              </section>

              <div className="mt-7">
                <div className="flex items-center justify-between gap-4">
                  <label htmlFor={`progress-${goal.id}`} className="text-sm font-medium">进度</label>
                  <output htmlFor={`progress-${goal.id}`} className="font-display text-2xl font-semibold text-[var(--primary)] tabular-nums">{goal.progress}%</output>
                </div>
                <Progress value={goal.progress} className="mt-3 h-1.5 bg-[var(--progress-track)]" />
                <input
                  id={`progress-${goal.id}`}
                  type="range"
                  min="0"
                  max="100"
                  step="5"
                  value={goal.progress}
                  onChange={(event) => updateGoalProgress(goal.id, Number(event.target.value))}
                  className="goal-range mt-3 min-h-11 w-full cursor-pointer"
                  aria-valuetext={`${goal.progress}%`}
                />
              </div>
            </article>
          )
        })}
      </section>

      {state.goals.length === 0 && (
        <section className="mt-8 rounded-3xl border border-dashed border-[var(--line-strong)] px-6 py-16 text-center">
          <Flag className="mx-auto size-7 text-[var(--primary)]" aria-hidden="true" />
          <h2 className="font-display mt-4 text-2xl font-semibold">还没有目标</h2>
        </section>
      )}

      {editingGoal && (
        <GoalNextActionDialog
          key={editingGoal.id}
          goal={editingGoal}
          onClose={() => setEditingGoalId(null)}
        />
      )}
    </div>
  )
}
