import { Component, type ComponentType, type ReactNode } from 'react'
import type { RawAssistantBlock } from '@/types'
import {
  calendarBlockSchema,
  chartBlockSchema,
  confirmBlockSchema,
  goalCardSchema,
  isBlockType,
  isSupportedVersion,
  recordCardSchema,
  reminderBlockSchema,
  safeTitleOf,
  statCardSchema,
  suggestionChipsSchema,
  type BlockContext,
  type BlockType,
} from '@/lib/blocks'
import { RecordCard } from '@/components/blocks/RecordCard'
import { StatCard } from '@/components/blocks/StatCard'
import { ChartBlock } from '@/components/blocks/ChartBlock'
import { CalendarBlock } from '@/components/blocks/CalendarBlock'
import { ConfirmBlock } from '@/components/blocks/ConfirmBlock'
import { ReminderCard } from '@/components/blocks/ReminderCard'
import { SuggestionChips } from '@/components/blocks/SuggestionChips'
import { GoalCard } from '@/components/blocks/GoalCard'
import { FallbackBlock, type FallbackReason } from '@/components/blocks/FallbackBlock'

interface BlockComponentProps {
  props: unknown
  ctx: BlockContext
}

interface RegistryEntry {
  schema: { safeParse: (input: unknown) => { success: true } | { success: false } }
  Component: ComponentType<BlockComponentProps>
}

/**
 * 前端块注册表：type → 组件 + Zod schema + 动作白名单（见 lib/blocks.ts）。
 * 新增块类型只在这里与后端契约同步注册；未注册类型走 FallbackBlock。
 */
const BLOCK_REGISTRY: Record<BlockType, RegistryEntry> = {
  record_card: { schema: recordCardSchema, Component: RecordCard },
  stat_card: { schema: statCardSchema, Component: StatCard },
  chart: { schema: chartBlockSchema, Component: ChartBlock },
  calendar: { schema: calendarBlockSchema, Component: CalendarBlock },
  confirm: { schema: confirmBlockSchema, Component: ConfirmBlock },
  reminder_card: { schema: reminderBlockSchema, Component: ReminderCard },
  suggestion_chips: { schema: suggestionChipsSchema, Component: SuggestionChips },
  goal_card: { schema: goalCardSchema, Component: GoalCard },
}

interface BoundaryProps {
  block: RawAssistantBlock
  ctx: BlockContext
  children: ReactNode
}

interface BoundaryState {
  failed: boolean
}

/** 单个块的渲染异常不牵连同一条回复和其他消息。 */
class BlockBoundary extends Component<BoundaryProps, BoundaryState> {
  state: BoundaryState = { failed: false }

  static getDerivedStateFromError(): BoundaryState {
    return { failed: true }
  }

  componentDidCatch() {
    // 不打印 props / 用户文本，避免敏感内容进入控制台。
    // 真实的失败已经通过只读降级卡告知用户。
  }

  render() {
    if (this.state.failed) {
      return <FallbackBlock type={this.props.block.type} reason="error" rawTitle={safeTitleOf(this.props.block.props)} />
    }
    return this.props.children
  }
}

function BlockContent({ block, ctx }: { block: RawAssistantBlock; ctx: BlockContext }): ReactNode {
  const type = block.type
  let reason: FallbackReason | null = null
  if (!isBlockType(type)) reason = 'unknown'
  else if (!isSupportedVersion(block)) reason = 'version'
  else if (!BLOCK_REGISTRY[type].schema.safeParse(block.props).success) reason = 'invalid'

  if (reason !== null) {
    return <FallbackBlock type={type} reason={reason} rawTitle={safeTitleOf(block.props)} />
  }

  const entry = BLOCK_REGISTRY[type as BlockType]
  const BlockComponent = entry.Component
  return <BlockComponent props={block.props} ctx={ctx} />
}

interface BlockRendererProps {
  block: RawAssistantBlock
  ctx: BlockContext
}

export function BlockRenderer({ block, ctx }: BlockRendererProps) {
  const boundaryKey = `${block.id}:${block.type}:${block.schemaVersion ?? 1}`
  return (
    <div
      className="min-w-0"
      data-block-id={block.id}
      data-block-type={isBlockType(block.type) ? block.type : 'unknown'}
    >
      <BlockBoundary key={boundaryKey} block={block} ctx={ctx}>
        <BlockContent block={block} ctx={ctx} />
      </BlockBoundary>
    </div>
  )
}
