export interface UnsaveReviewDraft {
  date: string
  win: string
  lesson: string
  nextStep: string
  /** 用户是否手动改过肯定字段（尚未保存）。 */
  touched: boolean
}

/**
 * 仅保存在当前页面会话内存里的复盘草稿，用于在“复盘 ↔ 今日”等页面切换时保留未保存输入。
 * 不写入 localStorage：刷新后仍以用户已保存的复盘为准；保存成功后立即清除。
 */
let pendingDraft: UnsaveReviewDraft | null = null

export function readReviewDraft(date: string): UnsaveReviewDraft | null {
  return pendingDraft?.date === date ? pendingDraft : null
}

export function writeReviewDraft(draft: UnsaveReviewDraft) {
  pendingDraft = draft
}

export function clearReviewDraft(date: string) {
  if (!pendingDraft || pendingDraft.date === date) pendingDraft = null
}
