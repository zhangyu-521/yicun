import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test'
import type {
  GoalAggregation,
  GoalComparator,
  GoalProgress,
  GoalProgressItem,
  GoalStatus,
  GoalView,
  WeeklyReview,
} from '../src/types'

/**
 * 通用目标系统 v1 前端验收（不依赖真实后端）：
 * - localStorage 注入登录会话；聊天、通知、推送配置、回顾、目标接口全部由 page.route mock；
 * - 覆盖：桌面「目标」入口与只读面板（三种类型 / 进度摘要 / active 优先 / 空 / 错 + 重试 / 加载 / 刷新失败保留列表）、
 *   390px 手机菜单入口（回顾之后 + 可选 active 徽标 + 无横向溢出）、goal_card 块（嵌套 props.goal + 扁平 / 数字字符串兜底）、
 *   周报「目标」区块（achieved 叶绿 / 对勾、open 无假进度、无目标不渲染）、面板与回顾 / 通知 / 菜单互斥、退出重置。
 */

const AUTH_KEY = 'yicun.auth-session.v1'
const TOKEN = 'e2e-goals-token'
const ERROR_MESSAGE = '服务器开小差了，请稍后重试。'
const SEEN_AT = '2026-12-24T02:00:00.000Z'

// 生产构建会注册 PWA Service Worker；若它接管页面，后续 fetch 不再经过 page.route。
// 本 spec 全部走 mock，因此阻止 SW 注册。
test.use({ serviceWorkers: 'block' })

// ---------------------------------------------------------------------------
// 夹具
// ---------------------------------------------------------------------------

function emptyProgress(overrides: Partial<GoalProgress> = {}): GoalProgress {
  return {
    current: null,
    target: null,
    unit: null,
    comparator: null,
    achieved: null,
    percent: null,
    periodStart: null,
    periodEnd: null,
    ...overrides,
  }
}

interface MetricGoalInput {
  id: string
  title: string
  description?: string | null
  status?: GoalStatus
  targetOn?: string | null
  current: string
  target: string
  unit: string
  comparator: GoalComparator
  achieved: boolean
  percent: number
  kind?: string
  aggregation?: GoalAggregation
  recurrence?: 'none' | 'weekly' | 'monthly'
}

function makeMetricGoal(input: MetricGoalInput): GoalView {
  return {
    id: input.id,
    title: input.title,
    description: input.description ?? null,
    type: 'metric',
    status: input.status ?? 'active',
    startOn: '2026-12-01',
    targetOn: input.targetOn ?? null,
    recurrence: input.recurrence ?? 'weekly',
    metric: {
      kind: input.kind ?? 'exercise',
      aggregation: input.aggregation ?? 'count',
      unit: input.unit,
      comparator: input.comparator,
      target: input.target,
    },
    milestones: null,
    progress: emptyProgress({
      current: input.current,
      target: input.target,
      unit: input.unit,
      comparator: input.comparator,
      achieved: input.achieved,
      percent: input.percent,
      periodStart: '2026-12-15',
      periodEnd: '2026-12-21',
    }),
    createdAt: '2026-12-01T00:00:00.000Z',
    updatedAt: '2026-12-20T00:00:00.000Z',
    version: 1,
  }
}

interface MilestonesGoalInput {
  id: string
  title: string
  description?: string | null
  status?: GoalStatus
  targetOn?: string | null
  current: string
  target: string
  achieved: boolean
  percent: number
}

function makeMilestonesGoal(input: MilestonesGoalInput): GoalView {
  const total = Math.max(0, Number(input.target))
  const done = Math.min(total, Math.max(0, Number(input.current)))
  const milestones = Array.from({ length: total }, (_, index) => ({
    id: `${input.id}-m${index + 1}`,
    title: `第 ${index + 1} 项`,
    done: index < done,
  }))
  return {
    id: input.id,
    title: input.title,
    description: input.description ?? null,
    type: 'milestones',
    status: input.status ?? 'active',
    startOn: '2026-12-01',
    targetOn: input.targetOn ?? null,
    recurrence: 'none',
    metric: null,
    milestones,
    progress: emptyProgress({
      current: input.current,
      target: input.target,
      unit: '项',
      comparator: 'gte',
      achieved: input.achieved,
      percent: input.percent,
    }),
    createdAt: '2026-12-01T00:00:00.000Z',
    updatedAt: '2026-12-20T00:00:00.000Z',
    version: 1,
  }
}

function makeOpenGoal(input: {
  id: string
  title: string
  description?: string | null
  status?: GoalStatus
  targetOn?: string | null
}): GoalView {
  return {
    id: input.id,
    title: input.title,
    description: input.description ?? null,
    type: 'open',
    status: input.status ?? 'active',
    startOn: '2026-12-01',
    targetOn: input.targetOn ?? null,
    recurrence: 'none',
    metric: null,
    milestones: null,
    progress: emptyProgress(),
    createdAt: '2026-12-01T00:00:00.000Z',
    updatedAt: '2026-12-20T00:00:00.000Z',
    version: 1,
  }
}

const exerciseGoal = makeMetricGoal({
  id: 'goal-exercise',
  title: '每周锻炼 3 次',
  current: '3',
  target: '3',
  unit: '次',
  comparator: 'gte',
  achieved: true,
  percent: 100,
  targetOn: '2026-12-31',
})

const expenseGoal = makeMetricGoal({
  id: 'goal-expense',
  title: '存下 2000 元',
  current: '356.00',
  target: '2000',
  unit: '元',
  comparator: 'gte',
  achieved: false,
  percent: 18,
  targetOn: '2027-01-31',
  kind: 'expense',
  aggregation: 'sum',
  recurrence: 'none',
})

const sleepGoal = makeMetricGoal({
  id: 'goal-sleep',
  title: '每天睡眠不超过 8 小时',
  current: '7.2',
  target: '8',
  unit: '小时',
  comparator: 'lte',
  achieved: true,
  percent: 90,
  targetOn: '2026-12-31',
  kind: 'sleep',
  aggregation: 'average',
})

const milestonesGoal = makeMilestonesGoal({
  id: 'goal-reading',
  title: '读完五本书',
  current: '2',
  target: '5',
  achieved: false,
  percent: 40,
  targetOn: '2027-01-31',
})

const openGoal = makeOpenGoal({
  id: 'goal-open',
  title: '把工作室整理成喜欢的样子',
  description: '把工作台、书架和储物区重新归位，留出一块安静写字的地方。',
  targetOn: '2027-03-01',
})

const pausedGoal = makeMilestonesGoal({
  id: 'goal-paused',
  title: '学完日语初级',
  status: 'paused',
  current: '1',
  target: '4',
  achieved: false,
  percent: 25,
  targetOn: '2027-06-30',
})

const achievedGoal = makeMilestonesGoal({
  id: 'goal-achieved',
  title: '完成季度复盘',
  status: 'achieved',
  current: '3',
  target: '3',
  achieved: true,
  percent: 100,
  targetOn: '2026-12-20',
})

const abandonedGoal = makeOpenGoal({
  id: 'goal-abandoned',
  title: '戒掉熬夜',
  status: 'abandoned',
  description: '先把入睡时间挪到十二点之前。',
})

/** 故意打乱服务端顺序：验证前端仍把 active 稳定排在前，其余保持原有顺序。 */
const mixedGoals = [
  pausedGoal,
  exerciseGoal,
  openGoal,
  achievedGoal,
  expenseGoal,
  milestonesGoal,
  sleepGoal,
  abandonedGoal,
]

const EXPECTED_SORTED_IDS = [
  'goal-exercise',
  'goal-open',
  'goal-expense',
  'goal-reading',
  'goal-sleep',
  'goal-paused',
  'goal-achieved',
  'goal-abandoned',
]

function addDays(date: string, days: number): string {
  const [year, month, day] = date.split('-').map(Number)
  const value = new Date(Date.UTC(year, month - 1, day + days))
  return `${value.getUTCFullYear()}-${String(value.getUTCMonth() + 1).padStart(2, '0')}-${String(value.getUTCDate()).padStart(2, '0')}`
}

function makeWeeklyReview(goals?: GoalProgressItem[]): WeeklyReview {
  return {
    weekStart: '2026-12-14',
    weekEnd: '2026-12-20',
    timezone: 'Asia/Shanghai',
    summary: '这一周你花了 ¥356.00，锻炼了 3 次、共 128 分钟。',
    expense: { total: '356.00', currency: 'CNY', count: 8, previous: { total: '320.00', count: 6 } },
    exercise: { count: 3, minutes: '128', previous: { count: 2, minutes: '100' } },
    sleep: null,
    workLog: null,
    otherKinds: [],
    daily: Array.from({ length: 7 }, (_, index) => ({
      date: addDays('2026-12-14', index),
      records: 1,
      expenseTotal: index === 0 ? '356.00' : '0.00',
    })),
    ...(goals !== undefined ? { goals } : {}),
    seenAt: null,
  }
}

function toProgressItem(goal: GoalView): GoalProgressItem {
  return {
    id: goal.id,
    title: goal.title,
    type: goal.type,
    status: goal.status,
    progress: goal.progress,
    targetOn: goal.targetOn,
  }
}

/** 模拟后端 goal_card 的卡片子集：不含 description / milestones。 */
function cardSubset(goal: GoalView): Record<string, unknown> {
  return {
    id: goal.id,
    title: goal.title,
    type: goal.type,
    status: goal.status,
    startOn: goal.startOn,
    targetOn: goal.targetOn,
    recurrence: goal.recurrence,
    metric: goal.metric,
    progress: goal.progress,
    createdAt: goal.createdAt,
    updatedAt: goal.updatedAt,
    version: goal.version,
  }
}

function makeSession() {
  const now = new Date()
  return {
    token: TOKEN,
    tokenType: 'Bearer',
    expiresAt: new Date(now.getTime() + 60 * 60 * 1000).toISOString(),
    user: {
      id: 'goals-e2e-user',
      username: 'goals_e2e',
      displayName: '目标验收',
      isActive: true,
      createdAt: now.toISOString(),
      updatedAt: now.toISOString(),
    },
  }
}

// ---------------------------------------------------------------------------
// Mock API
// ---------------------------------------------------------------------------

type Route = Parameters<Parameters<Page['route']>[1]>[0]

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({
    status,
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify(body),
  })
}

interface GoalRequestRecord {
  status: string
  method: string
  authorization: string | null
}

interface SetupOptions {
  goals?: GoalView[]
  /** 前 N 次 GET /goals 返回 500（验证错误 + 重试 / 刷新失败）。 */
  failFirst?: number
  /** 让 GET /goals 挂起（验证加载骨架 / 刷新中）。 */
  holdGoals?: Promise<void>
  messages?: Array<Record<string, unknown>>
  weeklyReview?: WeeklyReview | null
  reviews?: WeeklyReview[]
  notifications?: Array<Record<string, unknown>>
}

interface GoalsApiState {
  goals: GoalView[]
  failRemaining: number
  goalRequests: GoalRequestRecord[]
  hold: Promise<void> | null
  messages: Array<Record<string, unknown>>
  notifications: Array<Record<string, unknown>>
  chatRequests: number
  notificationRequests: number
  pushConfigRequests: number
  currentWeeklyReview: WeeklyReview | null
  reviews: WeeklyReview[]
  seenRequests: number
}

async function setupGoalsApp(page: Page, options: SetupOptions = {}): Promise<GoalsApiState> {
  const state: GoalsApiState = {
    goals: options.goals ?? [],
    failRemaining: options.failFirst ?? 0,
    goalRequests: [],
    hold: options.holdGoals ?? null,
    messages: options.messages ?? [],
    notifications: options.notifications ?? [],
    chatRequests: 0,
    notificationRequests: 0,
    pushConfigRequests: 0,
    currentWeeklyReview: options.weeklyReview ?? null,
    reviews: options.reviews ?? [],
    seenRequests: 0,
  }
  let seenAt: string | null = null

  await page.addInitScript(
    ({ authKey, session }) => {
      try {
        localStorage.setItem(authKey, JSON.stringify(session))
      } catch {
        /* about:blank 等环境没有 localStorage；正式导航时会再次执行。 */
      }
    },
    { authKey: AUTH_KEY, session: makeSession() },
  )

  await page.route(/\/api\/v1\/goals(?:\?|$)/, async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    state.goalRequests.push({
      status: url.searchParams.get('status') ?? '',
      method: request.method(),
      authorization: request.headers()['authorization'] ?? null,
    })
    if (state.hold) await state.hold
    if (state.failRemaining > 0) {
      state.failRemaining -= 1
      await fulfillJson(route, 500, { error: { code: 'INTERNAL_ERROR', message: ERROR_MESSAGE } })
      return
    }
    await fulfillJson(route, 200, { data: { goals: state.goals } })
  })

  await page.route(/\/api\/v1\/chat\/messages(?:\?|$)/, async (route) => {
    const request = route.request()
    if (request.method() !== 'GET') {
      await route.continue()
      return
    }
    state.chatRequests += 1
    await fulfillJson(route, 200, { data: { messages: state.messages, hasMore: false, nextCursor: null } })
  })

  await page.route(/\/api\/v1\/notifications\?/, async (route) => {
    state.notificationRequests += 1
    const unread = state.notifications.filter((item) => item.status === 'sent').length
    await fulfillJson(route, 200, { data: { notifications: state.notifications, unreadCount: unread } })
  })
  await page.route(/\/api\/v1\/push\/config$/, async (route) => {
    state.pushConfigRequests += 1
    await fulfillJson(route, 200, { data: { enabled: false, publicKey: null } })
  })
  await page.route(/\/api\/v1\/push\/subscriptions$/, (route) =>
    fulfillJson(route, 200, { data: { subscribed: false, unsubscribed: true } }))

  await page.route(/\/api\/v1\/weekly-reviews\/current$/, async (route) => {
    const snapshot = state.currentWeeklyReview
    await fulfillJson(route, 200, { data: { review: snapshot ? { ...snapshot, seenAt } : null } })
  })
  await page.route(/\/api\/v1\/weekly-reviews\?/, async (route) => {
    await fulfillJson(route, 200, { data: { reviews: state.reviews } })
  })
  await page.route(/\/api\/v1\/weekly-reviews\/[^/]+\/seen$/, async (route) => {
    state.seenRequests += 1
    seenAt = SEEN_AT
    const review = state.currentWeeklyReview
    if (!review) {
      await fulfillJson(route, 404, { error: { code: 'WEEKLY_REVIEW_NOT_FOUND', message: '没有找到这一周的回顾。' } })
      return
    }
    await fulfillJson(route, 200, { data: { review: { ...review, seenAt } } })
  })
  // 周报点评：本 spec 只验证目标区块 / 面板互斥，固定返回成功中文文案，
  // 避免自动请求打到真实后端（即使失败也不影响既有断言）。
  await page.route(/\/api\/v1\/weekly-reviews\/[^/]+\/commentary$/, async (route) => {
    await fulfillJson(route, 200, {
      data: {
        commentary: {
          text: '这一周你记下了自己的节奏。新的一周，继续从容。',
          source: 'llm',
          model: 'mock-llm',
          createdAt: '2026-12-24T02:10:00.000Z',
        },
      },
    })
  })

  await page.goto('/')
  if (usesMobileHeader(page)) await expect(page.getByTestId('mobile-menu-trigger')).toBeVisible()
  else await expect(page.getByTestId('weekly-review-trigger')).toBeVisible()
  await expect(page.getByRole('textbox', { name: '给一寸发消息' })).toBeEnabled()
  return state
}

function usesMobileHeader(page: Page): boolean {
  return (page.viewportSize()?.width ?? 1280) < 640
}

async function newMobileSession(browser: Browser): Promise<{ context: BrowserContext; page: Page }> {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    locale: 'zh-CN',
  })
  const page = await context.newPage()
  return { context, page }
}

async function openMobileMenu(page: Page) {
  await page.getByTestId('mobile-menu-trigger').click()
  const menu = page.getByTestId('mobile-menu-sheet')
  await expect(menu).toBeVisible()
  return menu
}

// ---------------------------------------------------------------------------
// 1. 桌面入口 + 目标面板
// ---------------------------------------------------------------------------

test('1. 桌面「目标」入口：GET 全部目标，active 优先稳定排序，三种类型 / 进度 / 卡片操作，关闭回焦', async ({ page }) => {
  const api = await setupGoalsApp(page, { goals: mixedGoals })
  const trigger = page.getByTestId('goals-trigger')

  await expect(trigger).toBeVisible()
  await expect(trigger).toHaveAccessibleName('目标')
  await expect(trigger).toHaveAttribute('aria-haspopup', 'dialog')
  await expect(page.getByTestId('weekly-review-trigger')).toBeVisible()
  // 桌面「目标」紧跟在「回顾」之后。
  expect(await page.evaluate(() => {
    const weekly = document.querySelector('[data-testid="weekly-review-trigger"]')
    const goals = document.querySelector('[data-testid="goals-trigger"]')
    return Boolean(weekly && goals && (weekly.compareDocumentPosition(goals) & Node.DOCUMENT_POSITION_FOLLOWING))
  })).toBe(true)

  await trigger.click()
  const sheet = page.getByTestId('goals-sheet')
  await expect(sheet).toBeVisible()
  await expect(page.locator('[role="dialog"]')).toHaveCount(1)
  await expect(sheet.getByRole('heading', { name: '目标' })).toBeVisible()
  await expect(sheet.getByTestId('goals-list')).toBeVisible()
  await expect.poll(() => api.goalRequests.length).toBe(1)
  expect(api.goalRequests[0]).toMatchObject({ status: 'all', method: 'GET', authorization: `Bearer ${TOKEN}` })

  const ids = await sheet.getByTestId('goal-item').evaluateAll((els) => els.map((el) => el.getAttribute('data-goal-id')))
  expect(ids).toEqual(EXPECTED_SORTED_IDS)

  const item = (id: string) => sheet.locator(`[data-testid="goal-item"][data-goal-id="${id}"]`)

  // 量化 · 至少 · 已达成：3 / 3 次 · 已达成 + 叶绿对勾
  const exercise = item('goal-exercise')
  await expect(exercise).toContainText('每周锻炼 3 次')
  await expect(exercise).toContainText('量化')
  await expect(exercise).toContainText('进行中')
  await expect(exercise.getByTestId('goal-comparator')).toHaveText('至少')
  await expect(exercise.getByTestId('goal-summary')).toContainText('3 / 3 次 · 已达成')
  await expect(exercise.getByTestId('goal-summary')).toHaveClass(/leaf-700/)
  await expect(exercise.getByTestId('goal-summary').locator('svg')).toHaveCount(1)
  await expect(exercise.getByTestId('goal-percent')).toHaveText('100%')
  await expect(exercise.getByTestId('goal-progress')).toHaveAttribute('aria-valuenow', '100')
  await expect(exercise.getByTestId('goal-progress')).toHaveAttribute('data-achieved', 'true')
  await expect(exercise.getByTestId('goal-target-date')).toContainText('目标日期')
  await expect(exercise.getByTestId('goal-target-date')).toContainText('2026-12-31')
  await expect(exercise).toHaveAttribute('data-goal-type', 'metric')
  await expect(exercise).toHaveAttribute('data-goal-status', 'active')
  await expect(exercise).toHaveAttribute('data-achieved', 'true')

  // 量化 · 金额：¥356.00 / ¥2000.00
  const expense = item('goal-expense')
  await expect(expense.getByTestId('goal-summary')).toHaveText('¥356.00 / ¥2000.00')
  await expect(expense.getByTestId('goal-summary')).not.toHaveClass(/leaf-700/)
  await expect(expense.getByTestId('goal-summary').locator('svg')).toHaveCount(0)
  await expect(expense.getByTestId('goal-percent')).toHaveText('18%')
  await expect(expense.getByTestId('goal-progress')).toHaveAttribute('aria-valuenow', '18')
  await expect(expense).toHaveAttribute('data-achieved', 'false')
  await expect(expense).not.toContainText('已达成')

  // 量化 · 不超过：lte 达成判定与比较方式
  const sleep = item('goal-sleep')
  await expect(sleep.getByTestId('goal-comparator')).toHaveText('不超过')
  await expect(sleep.getByTestId('goal-summary')).toContainText('7.2 / 8 小时 · 已达成')
  await expect(sleep.getByTestId('goal-percent')).toHaveText('90%')

  // 里程碑：2 / 5 项
  const reading = item('goal-reading')
  await expect(reading).toContainText('里程碑')
  await expect(reading.getByTestId('goal-summary')).toHaveText('2 / 5 项')
  await expect(reading.getByTestId('goal-percent')).toHaveText('40%')
  await expect(reading.getByTestId('goal-progress')).toHaveAttribute('aria-valuenow', '40')
  await expect(reading.getByTestId('goal-comparator')).toHaveCount(0)

  // 方向性：只显示状态与描述，不显示任何假进度
  const open = item('goal-open')
  await expect(open).toContainText('方向性')
  await expect(open).toContainText('进行中')
  await expect(open.getByTestId('goal-description')).toContainText('把工作台、书架和储物区重新归位')
  await expect(open.getByTestId('goal-progress')).toHaveCount(0)
  await expect(open.getByTestId('goal-percent')).toHaveCount(0)
  await expect(open.getByTestId('goal-summary')).toHaveCount(0)
  await expect(open.getByTestId('goal-target-date')).toContainText('2027-03-01')
  await expect(open.getByTestId('goal-comparator')).toHaveCount(0)

  // 非 active 状态：已暂停 / 已达成 / 已放弃
  await expect(item('goal-paused')).toContainText('已暂停')
  await expect(item('goal-achieved')).toContainText('已达成')
  await expect(item('goal-achieved').getByTestId('goal-status').locator('svg')).toHaveCount(1)
  await expect(item('goal-achieved').getByTestId('goal-summary')).toContainText('3 / 3 项 · 已达成')
  await expect(item('goal-abandoned')).toContainText('已放弃')

  // 列表视图：无表单控件；顶部「新建目标」+ 刷新 / 关闭；卡片按状态给出操作。
  // 列表态没有表单 / 文本输入 / 下拉框；里程碑 checkbox 属于卡片操作。
  await expect(sheet.locator('form, input:not([type="checkbox"]), textarea, select, [contenteditable="true"]')).toHaveCount(0)
  await expect(sheet.getByTestId('goals-refresh')).toBeVisible()
  await expect(sheet.getByTestId('goals-close')).toBeVisible()
  const newButton = sheet.getByTestId('goal-new')
  await expect(newButton).toBeVisible()
  await expect(newButton).toHaveText('新建目标')
  // 进行中：编辑 / 暂停 / 标记达成 / 放弃；没有「继续」。
  await expect(exercise.getByTestId('goal-edit-goal-exercise')).toBeVisible()
  await expect(exercise.getByTestId('goal-action-pause-goal-exercise')).toBeVisible()
  await expect(exercise.getByTestId('goal-action-achieve-goal-exercise')).toBeVisible()
  await expect(exercise.getByTestId('goal-action-abandon-goal-exercise')).toBeVisible()
  await expect(exercise.getByTestId('goal-action-resume-goal-exercise')).toHaveCount(0)
  // 已暂停：继续（不再显示暂停）；已达成 / 已放弃：只保留编辑。
  await expect(item('goal-paused').getByTestId('goal-action-resume-goal-paused')).toBeVisible()
  await expect(item('goal-paused').getByTestId('goal-action-pause-goal-paused')).toHaveCount(0)
  await expect(item('goal-achieved').getByTestId('goal-edit-goal-achieved')).toBeVisible()
  await expect(item('goal-achieved').getByTestId('goal-action-pause-goal-achieved')).toHaveCount(0)
  await expect(item('goal-abandoned').getByTestId('goal-edit-goal-abandoned')).toBeVisible()
  await expect(item('goal-abandoned').getByTestId('goal-action-abandon-goal-abandoned')).toHaveCount(0)
  // 里程碑卡内有逐项 checkbox（勾选 / 回滚流程见 goals-edit.spec.ts）。
  await expect(reading.getByTestId('goal-milestones-goal-reading').getByRole('checkbox')).toHaveCount(5)
  await expect(reading.getByTestId('goal-milestone-goal-reading-goal-reading-m1')).toBeChecked()
  await expect(reading.getByTestId('goal-milestone-goal-reading-goal-reading-m3')).not.toBeChecked()
  // 不出现英文 / 解释性小字
  expect(await sheet.innerText()).not.toMatch(/[A-Za-z]/)

  // 刷新：再次 GET status=all，列表保持不变
  await sheet.getByTestId('goals-refresh').click()
  await expect.poll(() => api.goalRequests.length).toBe(2)
  expect(api.goalRequests[1]).toMatchObject({ status: 'all', method: 'GET', authorization: `Bearer ${TOKEN}` })
  await expect(sheet.getByTestId('goals-list')).toBeVisible()
  await expect(sheet.getByTestId('goal-item')).toHaveCount(8)

  // 关闭回焦桌面「目标」入口
  await page.keyboard.press('Escape')
  await expect(sheet).toHaveCount(0)
  await expect(page.locator('[role="dialog"]')).toHaveCount(0)
  await expect(trigger).toBeFocused()
})

// ---------------------------------------------------------------------------
// 2. 手机入口 + 390px 无溢出 + active 徽标 + 退出重置
// ---------------------------------------------------------------------------

test('2. 390px 手机：菜单「目标」在回顾之后；点击关菜单开面板并回焦菜单按钮；active 徽标、无溢出、退出收起', async ({ browser }) => {
  const { context, page } = await newMobileSession(browser)
  const longTitle = '把工作室整理成自己喜欢的样子'.repeat(5)
  const longDescription = '把工作台、书架和储物区重新归位，留出一块安静写字的地方。'.repeat(10)
  const longGoals = [
    makeMetricGoal({
      id: 'goal-long-money',
      title: '存下一笔旅行基金',
      current: '123456.70',
      target: '999999.00',
      unit: '元',
      comparator: 'gte',
      achieved: false,
      percent: 12,
      targetOn: '2027-12-31',
      kind: 'expense',
      aggregation: 'sum',
      recurrence: 'none',
    }),
    makeMetricGoal({
      id: 'goal-long-metric',
      title: '把每周运动时长稳定在一百五十分钟以上并坚持到年底不中断',
      current: '128.50',
      target: '150',
      unit: '分钟',
      comparator: 'gte',
      achieved: false,
      percent: 86,
      targetOn: '2026-12-31',
    }),
    makeMilestonesGoal({
      id: 'goal-long-milestones',
      title: '读完书架上一直想读却没有翻开的那几本书',
      current: '2',
      target: '5',
      achieved: false,
      percent: 40,
      targetOn: '2027-01-31',
    }),
    makeOpenGoal({
      id: 'goal-long-open',
      title: longTitle,
      description: longDescription,
      targetOn: '2027-06-30',
    }),
    makeOpenGoal({
      id: 'goal-long-paused',
      title: '学完日语初级',
      status: 'paused',
      description: '暂停中',
    }),
  ]
  const api = await setupGoalsApp(page, { goals: longGoals })

  // 手机：桌面四件套隐藏，页头只留品牌 + 唯一菜单按钮
  const trigger = page.getByTestId('mobile-menu-trigger')
  await expect(trigger).toBeVisible()
  await expect(page.getByTestId('goals-trigger')).toBeHidden()
  await expect(page.locator('header button:visible')).toHaveCount(1)

  // 菜单顺序：回顾 → 目标 → 通知
  const menu = await openMobileMenu(page)
  await expect(page.locator('[role="dialog"]')).toHaveCount(1)
  const navIds = await menu.locator('nav button').evaluateAll((els) => els.map((el) => el.getAttribute('data-testid')))
  expect(navIds).toEqual(['mobile-menu-weekly', 'mobile-menu-goals', 'mobile-menu-notifications'])
  const goalsEntry = menu.getByTestId('mobile-menu-goals')
  await expect(goalsEntry).toContainText('目标')
  await expect(goalsEntry.locator('svg')).toHaveCount(2)
  await expect(menu.getByTestId('mobile-menu-goals-badge')).toHaveCount(0)

  // 点击「目标」：菜单关闭、面板打开、只发出一次 status=all 请求
  await goalsEntry.click()
  await expect(menu).toHaveCount(0)
  const sheet = page.getByTestId('goals-sheet')
  await expect(sheet).toBeVisible()
  await expect(page.locator('[role="dialog"]')).toHaveCount(1)
  await expect(sheet.getByTestId('goals-list')).toBeVisible()
  await expect.poll(() => api.goalRequests.length).toBe(1)
  expect(api.goalRequests[0]).toMatchObject({ status: 'all', method: 'GET', authorization: `Bearer ${TOKEN}` })
  await expect(sheet.getByTestId('goal-item')).toHaveCount(5)
  expect(await page.evaluate(() => Boolean(document.querySelector('[data-testid="goals-sheet"]')?.contains(document.activeElement)))).toBe(true)

  // 等滑入与卡片入场动画结束再量真实布局
  await page.waitForTimeout(700)
  const layout = await page.evaluate(() => {
    const rect = (el: Element | null) => {
      if (!el) return null
      const r = el.getBoundingClientRect()
      return { left: r.left, right: r.right, width: r.width }
    }
    const sheetEl = document.querySelector('[data-testid="goals-sheet"]')
    const scrollEl = sheetEl ? sheetEl.querySelector('.chat-scroll') : null
    return {
      docOverflow: document.documentElement.scrollWidth - window.innerWidth,
      bodyOverflow: document.body.scrollWidth - window.innerWidth,
      sheet: rect(sheetEl),
      sheetOverflow: sheetEl ? sheetEl.scrollWidth - sheetEl.clientWidth : 0,
      scrollOverflow: scrollEl ? scrollEl.scrollWidth - scrollEl.clientWidth : 0,
      items: Array.from(document.querySelectorAll('[data-testid="goal-item"]')).map(rect),
      bars: Array.from(document.querySelectorAll('[data-testid="goals-sheet"] [data-testid="goal-progress"]')).map(rect),
      buttons: Array.from(document.querySelectorAll('[data-testid="goals-sheet"] button')).map(rect),
    }
  })
  expect(layout.docOverflow).toBeLessThanOrEqual(1)
  expect(layout.bodyOverflow).toBeLessThanOrEqual(1)
  expect(layout.sheet).not.toBeNull()
  expect(layout.sheet!.left).toBeGreaterThanOrEqual(0)
  expect(layout.sheet!.right).toBeLessThanOrEqual(391)
  expect(layout.sheetOverflow).toBeLessThanOrEqual(1)
  expect(layout.scrollOverflow).toBeLessThanOrEqual(1)
  expect(layout.items).toHaveLength(5)
  for (const item of layout.items) {
    expect(item).not.toBeNull()
    expect(item!.left).toBeGreaterThanOrEqual(layout.sheet!.left)
    expect(item!.right).toBeLessThanOrEqual(layout.sheet!.right + 1)
    expect(item!.width).toBeGreaterThan(100)
  }
  expect(layout.bars.length).toBeGreaterThan(0)
  for (const bar of layout.bars) {
    expect(bar).not.toBeNull()
    expect(bar!.left).toBeGreaterThanOrEqual(layout.sheet!.left)
    expect(bar!.right).toBeLessThanOrEqual(layout.sheet!.right + 1)
  }
  // 顶部刷新 / 关闭 / 新建目标 + 5 张卡各 4 个操作（编辑、暂停或继续、标记达成、放弃）。
  expect(layout.buttons).toHaveLength(23)
  for (const button of layout.buttons) {
    expect(button).not.toBeNull()
    expect(button!.left).toBeGreaterThanOrEqual(-1)
    expect(button!.right).toBeLessThanOrEqual(391)
  }
  // 长标题 / 长描述都还在面板里（换行而非截断/溢出）
  await expect(sheet.getByTestId('goal-item').filter({ hasText: longTitle }).first()).toBeVisible()
  await expect(sheet.getByTestId('goal-item').filter({ hasText: '把工作台、书架和储物区重新归位' }).first()).toBeVisible()
  expect(await sheet.innerText()).not.toMatch(/[A-Za-z]/)

  // 关闭 → 回焦手机页头菜单按钮；全程只剩 0 个 dialog
  await sheet.getByTestId('goals-close').click()
  await expect(sheet).toHaveCount(0)
  await expect(page.locator('[role="dialog"]')).toHaveCount(0)
  await expect(trigger).toBeFocused()

  // 重新打开菜单：active 数量徽标已由面板加载回传（4 个 active）
  const menuAgain = await openMobileMenu(page)
  await expect(menuAgain.getByTestId('mobile-menu-goals')).toHaveAttribute('data-active-count', '4')
  const badge = menuAgain.getByTestId('mobile-menu-goals-badge')
  await expect(badge).toHaveText('4')
  await expect(badge).toHaveAttribute('aria-hidden', 'true')
  await page.keyboard.press('Escape')
  await expect(menuAgain).toHaveCount(0)
  await expect(trigger).toBeFocused()

  // 退出登录：面板 / 菜单全部收起，回到未登录态（工作区按 guest 重新挂载，目标状态重置）
  const menuForLogout = await openMobileMenu(page)
  await menuForLogout.getByTestId('mobile-menu-logout').click()
  await expect(menuForLogout).toHaveCount(0)
  await expect(page.getByRole('button', { name: '登录 / 注册' })).toBeVisible({ timeout: 10_000 })
  await expect(page.getByTestId('goals-sheet')).toHaveCount(0)
  await expect(page.getByTestId('mobile-menu-sheet')).toHaveCount(0)
  await expect(page.locator('[role="dialog"]')).toHaveCount(0)
  expect(await page.evaluate((key) => localStorage.getItem(key), AUTH_KEY)).toBeNull()

  await context.close()
})

// ---------------------------------------------------------------------------
// 3. 空状态
// ---------------------------------------------------------------------------

test('3. 空状态「暂无目标」：列表态无表单、有新建入口，SheetTitle / Description 语义正确', async ({ page }) => {
  const api = await setupGoalsApp(page, { goals: [] })
  const trigger = page.getByTestId('goals-trigger')
  await trigger.click()
  const sheet = page.getByTestId('goals-sheet')
  await expect(sheet).toBeVisible()
  await expect(sheet.getByTestId('goals-empty')).toBeVisible()
  await expect(sheet.getByTestId('goals-empty')).toContainText('暂无目标')
  await expect(sheet.getByTestId('goals-list')).toHaveCount(0)
  await expect(sheet.getByTestId('goals-error')).toHaveCount(0)
  await expect(sheet.getByTestId('goals-loading')).toHaveCount(0)
  await expect.poll(() => api.goalRequests.length).toBe(1)
  expect(api.goalRequests[0]).toMatchObject({ status: 'all', method: 'GET', authorization: `Bearer ${TOKEN}` })

  await expect(sheet.locator('form, input, textarea, select')).toHaveCount(0)
  await expect(sheet.locator('button')).toHaveCount(3)
  await expect(sheet.getByTestId('goal-new')).toBeVisible()
  expect(await sheet.innerText()).not.toMatch(/[A-Za-z]/)

  // Radix 语义：标题为「目标」，描述仅屏幕阅读器可见
  const labelledBy = await sheet.getAttribute('aria-labelledby')
  const describedBy = await sheet.getAttribute('aria-describedby')
  expect(labelledBy).toBeTruthy()
  expect(describedBy).toBeTruthy()
  await expect(page.locator(`[id="${labelledBy}"]`)).toHaveText('目标')
  await expect(page.locator(`[id="${describedBy}"]`)).toHaveText('全部目标与进度')
  await expect(page.locator(`[id="${describedBy}"]`)).toHaveClass(/sr-only/)

  await page.keyboard.press('Escape')
  await expect(sheet).toHaveCount(0)
  await expect(trigger).toBeFocused()
})

// ---------------------------------------------------------------------------
// 4. 错误 + 重试
// ---------------------------------------------------------------------------

test('4. 接口失败：面板内错误 + 重试，不阻塞聊天；重试成功后恢复列表', async ({ page }) => {
  const api = await setupGoalsApp(page, { goals: [exerciseGoal], failFirst: 1 })
  const trigger = page.getByTestId('goals-trigger')
  await trigger.click()
  const sheet = page.getByTestId('goals-sheet')
  const errorBox = sheet.getByTestId('goals-error')

  await expect(errorBox).toBeVisible()
  await expect(errorBox).toHaveAttribute('role', 'alert')
  await expect(errorBox).toContainText(ERROR_MESSAGE)
  await expect(sheet.getByTestId('goals-list')).toHaveCount(0)
  await expect(sheet.getByTestId('goals-empty')).toHaveCount(0)
  await expect.poll(() => api.goalRequests.length).toBe(1)

  // 聊天不受影响：输入框仍在且可用（Radix 模态会把面板外内容移出无障碍树，这里按 DOM 定位），也没有被登出
  await expect(page.locator('textarea[aria-label="给一寸发消息"]')).toBeEnabled()
  await expect(page.getByTestId('goals-sheet')).toBeVisible()
  await expect(page.locator('[role="dialog"]')).toHaveCount(1)

  await sheet.getByTestId('goals-retry').click()
  await expect(sheet.getByTestId('goals-list')).toBeVisible()
  await expect(sheet.getByTestId('goals-error')).toHaveCount(0)
  await expect(sheet.getByTestId('goal-item')).toHaveCount(1)
  await expect(sheet.getByTestId('goal-item')).toContainText('每周锻炼 3 次')
  await expect.poll(() => api.goalRequests.length).toBe(2)
  expect(api.goalRequests[1]).toMatchObject({ status: 'all', method: 'GET', authorization: `Bearer ${TOKEN}` })

  await page.keyboard.press('Escape')
  await expect(sheet).toHaveCount(0)
  await expect(trigger).toBeFocused()
  // 关闭面板后聊天输入恢复正常可达
  await expect(page.getByRole('textbox', { name: '给一寸发消息' })).toBeEnabled()
})

// ---------------------------------------------------------------------------
// 5. 加载骨架 + 刷新失败保留旧列表
// ---------------------------------------------------------------------------

test('5. 加载骨架 → 列表；刷新失败保留旧列表并可重试恢复', async ({ page }) => {
  let releaseHold!: () => void
  const holdGoals = new Promise<void>((resolve) => {
    releaseHold = resolve
  })
  const api = await setupGoalsApp(page, { goals: [exerciseGoal, milestonesGoal], holdGoals })
  await page.getByTestId('goals-trigger').click()
  const sheet = page.getByTestId('goals-sheet')

  // 首次加载：骨架（无空状态闪烁）
  await expect(sheet.getByTestId('goals-loading')).toBeVisible()
  await expect(sheet.getByTestId('goals-loading')).toHaveAttribute('role', 'status')
  await expect(sheet.getByTestId('goals-list')).toHaveCount(0)
  await expect(sheet.getByTestId('goals-empty')).toHaveCount(0)
  await expect(sheet.getByTestId('goals-error')).toHaveCount(0)
  await expect(sheet.locator('button')).toHaveCount(3)

  releaseHold()
  await expect(sheet.getByTestId('goals-list')).toBeVisible()
  await expect(sheet.getByTestId('goals-loading')).toHaveCount(0)
  await expect(sheet.getByTestId('goal-item')).toHaveCount(2)
  await expect.poll(() => api.goalRequests.length).toBe(1)

  // 刷新失败：保留已加载列表 + 顶部错误条 + 重试
  api.failRemaining = 1
  await sheet.getByTestId('goals-refresh').click()
  const refreshError = sheet.getByTestId('goals-refresh-error')
  await expect(refreshError).toBeVisible()
  await expect(refreshError).toHaveAttribute('role', 'alert')
  await expect(refreshError).toContainText(ERROR_MESSAGE)
  await expect(sheet.getByTestId('goals-list')).toBeVisible()
  await expect(sheet.getByTestId('goal-item')).toHaveCount(2)
  await expect.poll(() => api.goalRequests.length).toBe(2)

  // 错误条内重试：成功后错误条消失、列表仍在
  await sheet.getByTestId('goals-retry').click()
  await expect(sheet.getByTestId('goals-refresh-error')).toHaveCount(0)
  await expect(sheet.getByTestId('goals-list')).toBeVisible()
  await expect(sheet.getByTestId('goal-item')).toHaveCount(2)
  await expect.poll(() => api.goalRequests.length).toBe(3)

  await page.keyboard.press('Escape')
  await expect(sheet).toHaveCount(0)
})

// ---------------------------------------------------------------------------
// 6. goal_card 块
// ---------------------------------------------------------------------------

test('6. goal_card：嵌套 {goal} 与扁平 / 数字字符串兜底；纸感卡只读、无英文、390px 不溢出、非法卡降级', async ({ browser }) => {
  const { context, page } = await newMobileSession(browser)
  const cardExercise = makeMetricGoal({
    id: 'goal-card-exercise',
    title: '每周锻炼 3 次',
    current: '3',
    target: '3',
    unit: '次',
    comparator: 'gte',
    achieved: true,
    percent: 100,
    targetOn: '2026-12-31',
  })
  // 扁平 props + 数字 / 字符串混用：验证防御性归一化（current 数字、percent 字符串）
  const flatMilestones = {
    id: 'goal-card-flat',
    title: '读完五本书',
    type: 'milestones',
    status: 'active',
    targetOn: '2027-01-31',
    progress: { current: 2, target: '5', unit: '项', comparator: 'gte', achieved: false, percent: '40' },
  }
  const longTitle = '把工作室整理成自己喜欢的样子'.repeat(5)
  const longDescription = '把工作台、书架和储物区重新归位，留出一块安静写字的地方。'.repeat(10)
  const flatOpen = {
    id: 'goal-card-open',
    title: longTitle,
    description: longDescription,
    type: 'open',
    status: 'active',
    targetOn: '2027-03-01',
    progress: null,
  }
  const messages = [
    {
      id: 'assistant-goal-card-1',
      role: 'assistant',
      text: '目标记下了。',
      status: 'completed',
      createdAt: '2026-12-25T00:00:00.000Z',
      blocks: [
        { id: 'block-goal-card-1', type: 'goal_card', schemaVersion: 1, props: { goal: cardSubset(cardExercise) } },
      ],
    },
    {
      id: 'assistant-goal-card-2',
      role: 'assistant',
      text: '里程碑也记下了。',
      status: 'completed',
      createdAt: '2026-12-25T00:01:00.000Z',
      blocks: [{ id: 'block-goal-card-2', type: 'goal_card', schemaVersion: 1, props: flatMilestones }],
    },
    {
      id: 'assistant-goal-card-3',
      role: 'assistant',
      text: '方向性目标也记下了。',
      status: 'completed',
      createdAt: '2026-12-25T00:02:00.000Z',
      blocks: [
        { id: 'block-goal-card-3', type: 'goal_card', schemaVersion: 1, props: flatOpen },
        { id: 'block-goal-card-4', type: 'goal_card', schemaVersion: 1, props: { goal: { id: 'broken' } } },
      ],
    },
  ]
  await setupGoalsApp(page, { messages })
  const cards = page.getByTestId('goal-card')
  await expect(cards).toHaveCount(3)

  // 嵌套 props.goal（后端真实契约）：标题 / 类型 / 状态 / 摘要 / 进度 / 目标日期
  const nested = page.locator('[data-testid="goal-card"][data-goal-id="goal-card-exercise"]')
  await expect(nested).toBeVisible()
  await expect(nested).toContainText('每周锻炼 3 次')
  await expect(nested).toContainText('量化')
  await expect(nested).toContainText('进行中')
  await expect(nested.getByTestId('goal-comparator')).toHaveText('至少')
  await expect(nested.getByTestId('goal-summary')).toContainText('3 / 3 次 · 已达成')
  await expect(nested.getByTestId('goal-summary')).toHaveClass(/leaf-700/)
  await expect(nested.getByTestId('goal-summary').locator('svg')).toHaveCount(1)
  await expect(nested.getByTestId('goal-percent')).toHaveText('100%')
  await expect(nested.getByTestId('goal-progress')).toHaveAttribute('aria-valuenow', '100')
  await expect(nested.getByTestId('goal-progress')).toHaveAttribute('role', 'progressbar')
  await expect(nested.getByTestId('goal-target-date')).toContainText('目标日期')
  await expect(nested.getByTestId('goal-target-date')).toContainText('2026-12-31')
  await expect(nested).toHaveAttribute('data-goal-type', 'metric')
  await expect(nested).toHaveAttribute('data-achieved', 'true')
  await expect(nested.locator('button, input, textarea, select, form')).toHaveCount(0)
  expect(await nested.innerText()).not.toMatch(/[A-Za-z]/)
  // 卡片子集不含 description / milestones，卡片不依赖它们
  await expect(nested.getByTestId('goal-description')).toHaveCount(0)

  // 扁平 props + 数字 / 字符串兜底
  const flat = page.locator('[data-testid="goal-card"][data-goal-id="goal-card-flat"]')
  await expect(flat).toBeVisible()
  await expect(flat).toContainText('读完五本书')
  await expect(flat).toContainText('里程碑')
  await expect(flat.getByTestId('goal-summary')).toHaveText('2 / 5 项')
  await expect(flat.getByTestId('goal-percent')).toHaveText('40%')
  await expect(flat.getByTestId('goal-progress')).toHaveAttribute('aria-valuenow', '40')
  await expect(flat).toHaveAttribute('data-achieved', 'false')
  await expect(flat.getByTestId('goal-comparator')).toHaveCount(0)

  // 方向性卡片：有描述、无进度条；长标题 / 长描述在 390px 内换行
  const openCard = page.locator('[data-testid="goal-card"][data-goal-id="goal-card-open"]')
  await expect(openCard).toBeVisible()
  await expect(openCard).toContainText('方向性')
  await expect(openCard).toContainText('进行中')
  await expect(openCard.getByTestId('goal-description')).toContainText('把工作台、书架和储物区重新归位')
  await expect(openCard.getByTestId('goal-progress')).toHaveCount(0)
  await expect(openCard.getByTestId('goal-percent')).toHaveCount(0)
  await expect(openCard.getByTestId('goal-summary')).toHaveCount(0)
  await expect(openCard.getByTestId('goal-target-date')).toContainText('2027-03-01')
  await expect(openCard).toHaveAttribute('data-goal-type', 'open')
  await expect(openCard).toHaveAttribute('data-achieved', 'false')
  expect(await openCard.innerText()).not.toMatch(/[A-Za-z]/)

  // 非法 goal_card（缺少标题）降级为只读提示卡，不影响同条回复的其它块
  const fallback = page.locator('[data-block-fallback="invalid"]')
  await expect(fallback).toBeVisible()
  await expect(fallback).toContainText('这张目标卡片暂时无法显示')
  await expect(page.locator('[data-block-type="goal_card"]')).toHaveCount(4)

  // 390px：文档、消息与三张目标卡都不横向溢出
  await page.waitForTimeout(600)
  const layout = await page.evaluate(() => {
    const rect = (el: Element | null) => {
      if (!el) return null
      const r = el.getBoundingClientRect()
      return { left: r.left, right: r.right, width: r.width }
    }
    return {
      docOverflow: document.documentElement.scrollWidth - window.innerWidth,
      bodyOverflow: document.body.scrollWidth - window.innerWidth,
      cards: Array.from(document.querySelectorAll('[data-testid="goal-card"]')).map(rect),
      blocks: Array.from(document.querySelectorAll('[data-block-type="goal_card"]')).map(rect),
    }
  })
  expect(layout.docOverflow).toBeLessThanOrEqual(1)
  expect(layout.bodyOverflow).toBeLessThanOrEqual(1)
  expect(layout.cards).toHaveLength(3)
  for (const card of layout.cards) {
    expect(card).not.toBeNull()
    expect(card!.left).toBeGreaterThanOrEqual(0)
    expect(card!.right).toBeLessThanOrEqual(390)
    expect(card!.width).toBeGreaterThan(100)
  }
  for (const block of layout.blocks) {
    expect(block).not.toBeNull()
    expect(block!.left).toBeGreaterThanOrEqual(0)
    expect(block!.right).toBeLessThanOrEqual(391)
  }

  await context.close()
})

// ---------------------------------------------------------------------------
// 7. 周报目标区块
// ---------------------------------------------------------------------------

test('7. 周报「目标」区块：标题 + 进度摘要、achieved 叶绿 / 对勾、open 无假进度、位于七日足迹之前，无目标不渲染', async ({ page }) => {
  const reviewGoals = [exerciseGoal, expenseGoal, milestonesGoal, openGoal].map(toProgressItem)
  const api = await setupGoalsApp(page, { weeklyReview: makeWeeklyReview(reviewGoals) })
  const trigger = page.getByTestId('weekly-review-trigger')
  await expect(trigger).toBeVisible()
  await trigger.click()
  const sheet = page.getByTestId('weekly-review-sheet')
  await expect(sheet).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()

  const goalsSection = sheet.getByTestId('weekly-review-goals')
  await expect(goalsSection).toBeVisible()
  await expect(goalsSection.getByRole('heading', { name: '目标' })).toBeVisible()
  await expect(goalsSection.getByTestId('weekly-goal-item')).toHaveCount(4)

  const ids = await goalsSection.getByTestId('weekly-goal-item').evaluateAll((els) => els.map((el) => el.getAttribute('data-goal-id')))
  expect(ids).toEqual(['goal-exercise', 'goal-expense', 'goal-reading', 'goal-open'])

  const item = (id: string) => goalsSection.locator(`[data-testid="weekly-goal-item"][data-goal-id="${id}"]`)

  // 已达成：叶绿 + 对勾 + 摘要后缀
  const exercise = item('goal-exercise')
  await expect(exercise).toContainText('每周锻炼 3 次')
  await expect(exercise.getByTestId('weekly-goal-summary')).toContainText('3 / 3 次 · 已达成')
  await expect(exercise.getByTestId('weekly-goal-summary')).toHaveClass(/leaf-700/)
  await expect(exercise.getByTestId('weekly-goal-summary').locator('svg')).toHaveCount(1)
  await expect(exercise).toHaveAttribute('data-achieved', 'true')
  await expect(exercise.getByTestId('goal-progress')).toHaveAttribute('aria-valuenow', '100')
  await expect(exercise.getByTestId('weekly-goal-percent')).toHaveText('100%')

  // 金额：¥356.00 / ¥2000.00
  const expense = item('goal-expense')
  await expect(expense.getByTestId('weekly-goal-summary')).toHaveText('¥356.00 / ¥2000.00')
  await expect(expense.getByTestId('weekly-goal-summary')).not.toHaveClass(/leaf-700/)
  await expect(expense.getByTestId('weekly-goal-summary').locator('svg')).toHaveCount(0)
  await expect(expense).toHaveAttribute('data-achieved', 'false')
  await expect(expense).not.toContainText('已达成')
  await expect(expense.getByTestId('weekly-goal-percent')).toHaveText('18%')
  await expect(expense.getByTestId('goal-progress')).toHaveAttribute('aria-valuenow', '18')

  // 里程碑：2 / 5 项
  const reading = item('goal-reading')
  await expect(reading).toContainText('里程碑')
  await expect(reading.getByTestId('weekly-goal-summary')).toHaveText('2 / 5 项')
  await expect(reading.getByTestId('weekly-goal-percent')).toHaveText('40%')
  await expect(reading).toContainText('2027-01-31')

  // 方向性：只显示状态，不显示假进度
  const open = item('goal-open')
  await expect(open).toContainText('方向性')
  await expect(open.getByTestId('weekly-goal-status')).toHaveText('进行中')
  await expect(open.getByTestId('weekly-goal-summary')).toHaveCount(0)
  await expect(open.getByTestId('weekly-goal-percent')).toHaveCount(0)
  await expect(open.getByTestId('goal-progress')).toHaveCount(0)
  await expect(open).toHaveAttribute('data-achieved', 'false')

  // 放置顺序：主统计 → 目标 → 七日足迹；既有回顾内容不受影响
  expect(await page.evaluate(() => {
    const goals = document.querySelector('[data-testid="weekly-review-goals"]')
    const footprint = document.querySelector('#weekly-footprint-heading')
    return Boolean(goals && footprint && (goals.compareDocumentPosition(footprint) & Node.DOCUMENT_POSITION_FOLLOWING))
  })).toBe(true)
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')
  await expect(sheet.getByTestId('weekly-review-exercise')).toContainText('128')
  await expect(sheet.getByRole('list', { name: '七日足迹：周一至周日每日记录条数与支出' }).getByRole('listitem')).toHaveCount(7)
  expect(await goalsSection.innerText()).not.toMatch(/[A-Za-z]/)

  // 无目标（goals: []）：不渲染目标区块，其余回顾照常
  await page.keyboard.press('Escape')
  await expect(sheet).toHaveCount(0)
  api.currentWeeklyReview = makeWeeklyReview([])
  await trigger.click()
  await expect(sheet).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(sheet.getByTestId('weekly-review-goals')).toHaveCount(0)
  await expect(sheet.getByTestId('weekly-review-expense')).toHaveText('¥356.00')

  await page.keyboard.press('Escape')
  await expect(sheet).toHaveCount(0)
})

// ---------------------------------------------------------------------------
// 8. 与回顾 / 通知互斥
// ---------------------------------------------------------------------------

test('8. 目标面板与回顾 / 通知互斥：同一时刻只有一个 dialog，切换后旧面板关闭', async ({ page }) => {
  const api = await setupGoalsApp(page, {
    goals: [exerciseGoal],
    weeklyReview: makeWeeklyReview([]),
  })
  const goalsTrigger = page.getByTestId('goals-trigger')
  await expect(goalsTrigger).toBeVisible()

  // 打开目标面板
  await goalsTrigger.click()
  const goalsSheet = page.getByTestId('goals-sheet')
  await expect(goalsSheet).toBeVisible()
  await expect(goalsSheet.getByTestId('goals-list')).toBeVisible()
  await expect(page.locator('[role="dialog"]')).toHaveCount(1)

  // 在目标面板打开时触发「回顾」：回顾打开、目标关闭，仍只有一个 dialog
  await page.getByTestId('weekly-review-trigger').evaluate((el) => (el as HTMLElement).click())
  const weeklySheet = page.getByTestId('weekly-review-sheet')
  await expect(weeklySheet).toBeVisible()
  await expect(weeklySheet.getByTestId('weekly-review-detail')).toBeVisible()
  await expect(goalsSheet).toHaveCount(0)
  await expect(page.locator('[role="dialog"]')).toHaveCount(1)
  await page.keyboard.press('Escape')
  await expect(weeklySheet).toHaveCount(0)
  await expect(page.locator('[role="dialog"]')).toHaveCount(0)

  // 再打开目标面板；在目标面板打开时触发「通知」：通知打开、目标关闭，仍只有一个 dialog
  await goalsTrigger.click()
  await expect(goalsSheet).toBeVisible()
  await expect(page.locator('[role="dialog"]')).toHaveCount(1)
  // Radix 模态会把页头移出无障碍树：用 DOM 属性定位通知铃铛（真实用户此时被遮罩挡住，这里验证状态互斥）。
  await page.locator('button[aria-label^="通知，"]').evaluate((el) => (el as HTMLElement).click())
  const notificationSheet = page.locator('[role="dialog"]').filter({ has: page.getByTestId('browser-push-section') })
  await expect(notificationSheet).toBeVisible()
  await expect(goalsSheet).toHaveCount(0)
  await expect(page.locator('[role="dialog"]')).toHaveCount(1)
  await expect.poll(() => api.notificationRequests).toBeGreaterThanOrEqual(1)
  await notificationSheet.getByRole('button', { name: '关闭通知' }).click()
  await expect(page.locator('[role="dialog"]')).toHaveCount(0)
  await expect(goalsSheet).toHaveCount(0)
})
