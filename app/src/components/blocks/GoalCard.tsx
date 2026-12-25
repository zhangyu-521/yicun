import { goalCardSchema, type BlockContext } from '@/lib/blocks'
import { GoalCardView } from '@/components/goals/GoalCardView'

interface GoalCardProps {
  props: unknown
  ctx: BlockContext
}

/**
 * goal_card 块：只读纸感目标卡。props 契约 `{goal: GoalView 卡片子集}`（兼容扁平兜底）。
 * 归一化失败时返回 null，由 BlockRenderer 的 Zod 校验 / 错误边界统一降级为只读提示卡。
 */
export function GoalCard({ props }: GoalCardProps) {
  const parsed = goalCardSchema.safeParse(props)
  if (!parsed.success) return null
  return <GoalCardView goal={parsed.data} />
}
