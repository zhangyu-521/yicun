import { expect, test, type APIRequestContext, type Browser, type BrowserContext, type Page } from '@playwright/test'
import type { ActionItem, AppState, AuthSession, Goal, Reflection } from '../src/types'

const WEB_BASE_URL = 'http://127.0.0.1:5173'
const API_BASE_URL = 'http://127.0.0.1:8001'
const AUTH_KEY = 'yicun.auth-session.v1'
const STATE_KEY = 'yicun.app-state.v1'
const SYNC_META_PREFIX = 'yicun.workspace-sync.v1.'
const BACKUP_KEY = 'yicun.workspace-conflict-backup.v1'
const TEST_PASSWORD = 'SyncTest123!'

interface WorkspaceSnapshot {
  version: number
  revision: number
  updatedAt: string | null
  goals: Goal[]
  actions: ActionItem[]
  reflections: Reflection[]
}

function dates() {
  const now = new Date()
  const pad = (value: number) => String(value).padStart(2, '0')
  const key = (date: Date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
  return {
    today: key(now),
    yesterday: key(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)),
    iso: (offsetMinutes = 0) => new Date(now.getTime() - offsetMinutes * 60_000).toISOString(),
  }
}

let accountSequence = 0
async function registerAccount(request: APIRequestContext, label: string): Promise<AuthSession> {
  accountSequence += 1
  const username = `sy${Date.now().toString(36)}${accountSequence}${Math.random().toString(36).slice(2, 5)}`
  const response = await request.post(`${API_BASE_URL}/api/v1/auth/register`, {
    data: { username, password: TEST_PASSWORD, displayName: label },
  })
  expect(response.status(), await response.text()).toBe(201)
  return (await response.json()).data as AuthSession
}

async function getRemote(request: APIRequestContext, token: string): Promise<WorkspaceSnapshot> {
  const response = await request.get(`${API_BASE_URL}/api/v1/workspace`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(response.ok(), await response.text()).toBeTruthy()
  return (await response.json()).data as WorkspaceSnapshot
}

async function putRemote(request: APIRequestContext, token: string, baseRevision: number, workspace: Pick<AppState, 'goals' | 'actions' | 'reflections'>) {
  return request.put(`${API_BASE_URL}/api/v1/workspace`, {
    headers: { Authorization: `Bearer ${token}` },
    data: {
      baseRevision,
      goals: workspace.goals.map((goal) => ({
        id: goal.id,
        title: goal.title,
        why: goal.why,
        progress: goal.progress,
        nextAction: goal.nextAction,
        createdAt: goal.createdAt,
        ...(goal.targetDate ? { targetDate: goal.targetDate } : {}),
      })),
      actions: workspace.actions.map((action) => ({
        id: action.id,
        title: action.title,
        date: action.date,
        completed: action.completed,
        createdAt: action.createdAt,
        isDailyFocus: action.isDailyFocus === true,
        fromGoalNextAction: action.fromGoalNextAction === true,
        ...(action.goalId ? { goalId: action.goalId } : {}),
        ...(action.completed && action.completedAt ? { completedAt: action.completedAt } : {}),
      })),
      reflections: workspace.reflections.map((reflection) => ({
        date: reflection.date,
        win: reflection.win,
        lesson: reflection.lesson,
        nextStep: reflection.nextStep,
      })),
    },
  })
}

async function clearRemoteWorkspace(request: APIRequestContext, session: AuthSession) {
  const current = await getRemote(request, session.token)
  const response = await putRemote(request, session.token, current.revision, { goals: [], actions: [], reflections: [] })
  expect(response.ok(), await response.text()).toBeTruthy()
}

function makeGoal(iso: (offsetMinutes?: number) => string, id = 'g-sync'): Goal {
  return {
    id,
    title: '完成 App 第一阶段',
    why: '让目标、行动和复盘形成闭环。',
    targetDate: '2027-01-31',
    progress: 35,
    createdAt: iso(3000),
    nextAction: '完成注册联调',
  }
}

function makeAction(
  today: string,
  iso: (offsetMinutes?: number) => string,
  id = 'a-sync',
  extra: Partial<ActionItem> = {},
): ActionItem {
  return {
    id,
    title: '地址簿联调',
    date: today,
    goalId: 'g-sync',
    completed: false,
    createdAt: iso(200),
    isDailyFocus: false,
    fromGoalNextAction: false,
    ...extra,
  }
}

async function openApp(browser: Browser, options: {
  state?: AppState
  session?: AuthSession
  viewport?: { width: number; height: number }
}) {
  const context: BrowserContext = await browser.newContext({
    baseURL: WEB_BASE_URL,
    viewport: options.viewport ?? { width: 1440, height: 1000 },
    locale: 'zh-CN',
  })
  await context.addInitScript(({ state, session, stateKey, authKey }) => {
    if (state) localStorage.setItem(stateKey, JSON.stringify(state))
    if (session) localStorage.setItem(authKey, JSON.stringify(session))
  }, { state: options.state ?? null, session: options.session ?? null, stateKey: STATE_KEY, authKey: AUTH_KEY })
  const page = await context.newPage()
  return { context, page }
}

function collectRuntimeErrors(page: Page) {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text())
  })
  return errors
}

function visibleSyncText(page: Page, text: string) {
  // 桌面侧边栏与移动端状态栏同时在 DOM 中，按可见元素断言当前视口的反馈。
  return page.getByText(text).filter({ visible: true }).first()
}

async function readLocalState(page: Page): Promise<AppState> {
  return page.evaluate((key) => JSON.parse(localStorage.getItem(key)!) as AppState, STATE_KEY)
}

async function setSessionInBrowser(page: Page, session: AuthSession) {
  await page.evaluate(({ key, value }) => localStorage.setItem(key, JSON.stringify(value)), { key: AUTH_KEY, value: session })
}

test.beforeEach(() => {
  test.setTimeout(60_000)
})

test('登录后本机闭环首次上传云端，在线改动自动同步，离线先存本机并联网续传', async ({ browser, request }) => {
  const session = await registerAccount(request, '同步上传验收')
  const { today, yesterday, iso } = dates()
  const localState: AppState = {
    version: 3,
    addresses: [],
    goals: [makeGoal(iso)],
    actions: [
      makeAction(today, iso, 'a-sync', { isDailyFocus: true, fromGoalNextAction: true }),
      makeAction(today, iso, 'a-ordinary', { title: '回复物业的消息', goalId: undefined }),
    ],
    reflections: [{ date: yesterday, win: '本机旧复盘', lesson: '先小步验证。', nextStep: '补上同步。', updatedAt: iso(1400) }],
    energy: { date: today, value: 'good' },
  }
  const { context, page } = await openApp(browser, { state: localState, session })
  const errors = collectRuntimeErrors(page)
  try {
    await page.goto('/#/')
    await expect(visibleSyncText(page, '本机与云端已同步')).toBeVisible({ timeout: 15_000 })
    let remote = await getRemote(request, session.token)
    expect(remote.revision).toBeGreaterThanOrEqual(1)
    expect(remote.goals[0].nextAction).toBe('完成注册联调')
    expect(remote.actions).toHaveLength(2)
    expect(remote.reflections[0].win).toBe('本机旧复盘')

    const goal = page.locator('article', { hasText: '完成 App 第一阶段' })
    await page.getByRole('link', { name: '目标', exact: true }).last().click()
    await goal.getByRole('button', { name: '修改' }).click()
    await page.getByRole('textbox', { name: '下一步', exact: true }).fill('写好联调记录')
    await page.getByRole('button', { name: '保存下一步' }).click()
    await expect(visibleSyncText(page, '本机与云端已同步')).toBeVisible()
    await expect.poll(async () => (await getRemote(request, session.token)).goals[0].nextAction).toBe('写好联调记录')
    remote = await getRemote(request, session.token)
    const onlineRevision = remote.revision
    expect(onlineRevision).toBeGreaterThanOrEqual(2)
    expect((await readLocalState(page)).goals[0].nextAction).toBe('写好联调记录')

    await page.goto('/#/')
    await context.setOffline(true)
    await page.getByRole('button', { name: '添加行动' }).click()
    await page.getByLabel('行动内容').fill('离线也要记下的一步')
    await page.getByRole('dialog').getByRole('button', { name: '加入今天' }).click()
    await page.getByRole('button', { name: '完成行动：离线也要记下的一步' }).waitFor()
    await expect(visibleSyncText(page, '已保存在本机，联网后自动同步')).toBeVisible({ timeout: 8_000 })
    let local = await readLocalState(page)
    expect(local.actions.some((action) => action.title === '离线也要记下的一步')).toBe(true)
    expect(local.energy).toEqual({ date: today, value: 'good' })
    expect((await getRemote(request, session.token)).revision).toBe(onlineRevision)
    expect((await getRemote(request, session.token)).actions.some((action) => action.title === '离线也要记下的一步')).toBe(false)

    await context.setOffline(false)
    await expect(visibleSyncText(page, '本机与云端已同步')).toBeVisible({ timeout: 15_000 })
    await expect.poll(async () => (await getRemote(request, session.token)).actions.some((action) => action.title === '离线也要记下的一步')).toBe(true)
    remote = await getRemote(request, session.token)
    expect(remote.revision).toBe(onlineRevision + 1)
    local = await readLocalState(page)
    expect(local.actions.some((action) => action.title === '离线也要记下的一步')).toBe(true)
    expect(local.addresses).toEqual([])
    expect(errors).toEqual([])
  } finally {
    await context.setOffline(false).catch(() => undefined)
    await context.close()
    await clearRemoteWorkspace(request, session).catch(() => undefined)
  }
})

test('新设备登录已有账号自动载入云端，退出后回到游客且不泄露账号工作区', async ({ browser, request }) => {
  const session = await registerAccount(request, '同步已有账号')
  const { today, iso } = dates()
  const deviceA = await openApp(browser, {
    session,
    state: {
      version: 3,
      addresses: [],
      goals: [{ ...makeGoal(iso), id: 'cloud-goal', title: '云端已有的目标', nextAction: '云端已有的下一步' }],
      actions: [
        makeAction(today, iso, 'cloud-action', {
          title: '云端已有的行动',
          goalId: 'cloud-goal',
          isDailyFocus: true,
          fromGoalNextAction: true,
        }),
      ],
      reflections: [],
      energy: null,
    },
  })
  const errorsA = collectRuntimeErrors(deviceA.page)
  let deviceB: { context: BrowserContext; page: Page } | null = null
  try {
    await deviceA.page.goto('/#/')
    await expect(visibleSyncText(deviceA.page, '本机与云端已同步')).toBeVisible({ timeout: 15_000 })
    const remote = await getRemote(request, session.token)
    expect(remote.goals[0].title).toBe('云端已有的目标')

    deviceB = await openApp(browser, { session, viewport: { width: 375, height: 812 } })
    const errorsB = collectRuntimeErrors(deviceB.page)
    await deviceB.page.goto('/#/')
    await expect(deviceB.page.getByRole('heading', { name: '今日关键进展' })).toBeVisible()
    await expect(visibleSyncText(deviceB.page, '本机与云端已同步')).toBeVisible({ timeout: 15_000 })
    await expect(deviceB.page.getByRole('button', { name: '完成行动：云端已有的行动' })).toBeVisible()
    await expect(deviceB.page.getByRole('dialog')).toHaveCount(0)
    const adopted = await readLocalState(deviceB.page)
    expect(adopted.goals[0].title).toBe('云端已有的目标')
    expect(adopted.goals[0].nextAction).toBe('云端已有的下一步')
    expect(adopted.actions[0].title).toBe('云端已有的行动')
    const dimensions = await deviceB.page.evaluate(() => ({ page: document.documentElement.scrollWidth, viewport: window.innerWidth }))
    expect(dimensions.page).toBeLessThanOrEqual(dimensions.viewport)

    await deviceB.page.getByRole('button', { name: /账号：同步已有账号/ }).click()
    await deviceB.page.getByRole('button', { name: '退出登录' }).click()
    await expect(deviceB.page.getByRole('button', { name: '完成行动：云端已有的行动' })).toHaveCount(0)
    await expect(visibleSyncText(deviceB.page, '已在此设备本地保存')).toBeVisible()
    const guestState = await readLocalState(deviceB.page)
    expect(guestState.goals.some((goal) => goal.id === 'cloud-goal')).toBe(false)
    expect(guestState.actions.some((action) => action.id === 'cloud-action')).toBe(false)
    expect((await getRemote(request, session.token)).goals[0].title).toBe('云端已有的目标')
    expect(errorsA).toEqual([])
    expect(errorsB).toEqual([])
  } finally {
    await deviceA.context.close()
    if (deviceB) await deviceB.context.close()
    await clearRemoteWorkspace(request, session).catch(() => undefined)
  }
})

test('首次关联冲突：关闭不改任一边，选择使用云端内容会先备份本机并保留本机旧地址/能量', async ({ browser, request }) => {
  const session = await registerAccount(request, '首次关联云端')
  const { today, iso } = dates()
  const remoteSeedResponse = await putRemote(request, session.token, 0, {
    goals: [{ ...makeGoal(iso), id: 'remote-g', title: '云端目标', nextAction: '云端下一步' }],
    actions: [makeAction(today, iso, 'remote-a', { title: '云端行动', goalId: 'remote-g' })],
    reflections: [],
  })
  expect(remoteSeedResponse.ok(), await remoteSeedResponse.text()).toBeTruthy()
  const before = await getRemote(request, session.token)
  expect(before.revision).toBe(1)

  const localState: AppState = {
    version: 3,
    addresses: [{ id: 'local-address', kind: 'other', name: '本机旧地址', phone: '13800138000', address: '旧地址内容', note: '尚未入云', createdAt: iso(5000), updatedAt: iso(5000) }],
    goals: [{ ...makeGoal(iso), id: 'local-g', title: '本机目标', nextAction: '本机下一步' }],
    actions: [makeAction(today, iso, 'local-a', { title: '我的本机行动', goalId: 'local-g' })],
    reflections: [],
    energy: { date: today, value: 'steady' },
  }
  const { context, page } = await openApp(browser, { state: localState })
  const errors = collectRuntimeErrors(page)
  try {
    await page.goto('/#/')
    await expect(page.getByRole('button', { name: '完成行动：我的本机行动' })).toBeVisible()
    await setSessionInBrowser(page, session)
    await page.reload()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('heading', { name: '这台设备与云端都有内容' })).toBeVisible({ timeout: 15_000 })
    await expect(dialog.getByRole('button', { name: '使用云端内容' })).toBeVisible()
    await expect(dialog.getByRole('button', { name: '用本机内容更新云端' })).toBeVisible()
    expect(await readLocalState(page)).toMatchObject({ goals: [{ id: 'local-g' }], actions: [{ id: 'local-a' }] })
    expect((await getRemote(request, session.token)).revision).toBe(1)

    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await expect(visibleSyncText(page, '本机与云端都有内容，等待你选择')).toBeVisible()
    expect((await readLocalState(page)).goals[0].id).toBe('local-g')
    expect((await getRemote(request, session.token)).goals[0].id).toBe('remote-g')
    const reopen = page.getByRole('button', { name: '处理同步冲突' }).first()
    if (await reopen.count()) await reopen.click()

    await dialog.getByRole('button', { name: '使用云端内容' }).click()
    await expect(dialog).toBeHidden()
    await expect(visibleSyncText(page, '本机与云端已同步')).toBeVisible({ timeout: 15_000 })
    const adopted = await readLocalState(page)
    expect(adopted.goals[0]).toMatchObject({ id: 'remote-g', title: '云端目标', nextAction: '云端下一步' })
    expect(adopted.actions[0]).toMatchObject({ id: 'remote-a', title: '云端行动' })
    expect(adopted.addresses[0].name).toBe('本机旧地址')
    expect(adopted.energy).toEqual({ date: today, value: 'steady' })
    const after = await getRemote(request, session.token)
    expect(after.revision).toBe(1)
    const backupRaw = await page.evaluate((key) => localStorage.getItem(key), BACKUP_KEY)
    expect(backupRaw).toBeTruthy()
    expect(backupRaw).toContain('我的本机行动')
    expect((await page.evaluate((key) => localStorage.getItem(key), `${SYNC_META_PREFIX}${session.user.id}`))).toContain('"dirty":false')
    expect(errors).toEqual([])
  } finally {
    await context.close()
    await clearRemoteWorkspace(request, session).catch(() => undefined)
  }
})

test('首次关联冲突：选择用本机内容更新云端后，云端替换为本机快照并可持久化', async ({ browser, request }) => {
  const session = await registerAccount(request, '首次关联本机')
  const { today, iso } = dates()
  const remoteSeed = await putRemote(request, session.token, 0, {
    goals: [{ ...makeGoal(iso), id: 'remote-g', title: '将被替换的云端目标', nextAction: '云端下一步' }],
    actions: [makeAction(today, iso, 'remote-a', { title: '将被替换的云端行动', goalId: 'remote-g' })],
    reflections: [],
  })
  expect(remoteSeed.ok()).toBeTruthy()
  const localState: AppState = {
    version: 3,
    addresses: [],
    goals: [{ ...makeGoal(iso), id: 'local-g', title: '本机要保留的目标', nextAction: '本机下一步' }],
    actions: [makeAction(today, iso, 'local-a', { title: '本机要保留的行动', goalId: 'local-g', isDailyFocus: true, fromGoalNextAction: true })],
    reflections: [],
    energy: null,
  }
  const { context, page } = await openApp(browser, { state: localState })
  const errors = collectRuntimeErrors(page)
  try {
    await page.goto('/#/')
    await setSessionInBrowser(page, session)
    await page.reload()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('heading', { name: '这台设备与云端都有内容' })).toBeVisible({ timeout: 15_000 })
    await dialog.getByRole('button', { name: '用本机内容更新云端' }).click()
    await expect(dialog).toBeHidden()
    await expect(visibleSyncText(page, '本机与云端已同步')).toBeVisible({ timeout: 15_000 })
    await expect.poll(async () => (await getRemote(request, session.token)).goals[0]?.id).toBe('local-g')
    const remote = await getRemote(request, session.token)
    expect(remote.revision).toBe(2)
    expect(remote.goals[0]).toMatchObject({ title: '本机要保留的目标', nextAction: '本机下一步' })
    expect(remote.actions).toHaveLength(1)
    expect(remote.actions[0]).toMatchObject({ id: 'local-a', title: '本机要保留的行动', isDailyFocus: true, fromGoalNextAction: true })
    const local = await readLocalState(page)
    expect(local.goals[0].id).toBe('local-g')
    expect(local.actions[0].id).toBe('local-a')
    await page.reload()
    await expect(visibleSyncText(page, '本机与云端已同步')).toBeVisible()
    expect((await readLocalState(page)).goals[0].id).toBe('local-g')
    expect(errors).toEqual([])
  } finally {
    await context.close()
    await clearRemoteWorkspace(request, session).catch(() => undefined)
  }
})

test('多设备并发：云端更新后本机离线改动遇到 409，选择用本机内容覆盖前云端不被静默改动', async ({ browser, request }) => {
  const session = await registerAccount(request, '多设备同步账号')
  const { today, iso } = dates()
  const initial: AppState = {
    version: 3,
    addresses: [],
    goals: [{ ...makeGoal(iso), id: 'g-shared', title: '多设备共同目标', nextAction: '起点下一步' }],
    actions: [makeAction(today, iso, 'a-shared', { title: '起点行动', goalId: 'g-shared', isDailyFocus: true, fromGoalNextAction: true })],
    reflections: [],
    energy: null,
  }
  const deviceA = await openApp(browser, { state: initial, session })
  const deviceB = await openApp(browser, { session })
  const errorsA = collectRuntimeErrors(deviceA.page)
  const errorsB = collectRuntimeErrors(deviceB.page)
  try {
    await deviceA.page.goto('/#/')
    await expect(visibleSyncText(deviceA.page, '本机与云端已同步')).toBeVisible({ timeout: 15_000 })
    await expect.poll(async () => (await getRemote(request, session.token)).revision).toBe(1)

    await deviceB.page.goto('/#/')
    await expect(visibleSyncText(deviceB.page, '本机与云端已同步')).toBeVisible({ timeout: 15_000 })
    await deviceB.page.getByRole('link', { name: '目标', exact: true }).last().click()
    const goalB = deviceB.page.locator('article', { hasText: '多设备共同目标' })
    await goalB.getByRole('button', { name: '修改' }).click()
    await deviceB.page.getByRole('textbox', { name: '下一步', exact: true }).fill('B 设备写的新下一步')
    await deviceB.page.getByRole('button', { name: '保存下一步' }).click()
    await expect.poll(async () => (await getRemote(request, session.token)).goals[0].nextAction).toBe('B 设备写的新下一步')
    const remoteAfterB = await getRemote(request, session.token)
    expect(remoteAfterB.revision).toBe(2)

    await deviceA.context.setOffline(true)
    await deviceA.page.getByRole('link', { name: '今日', exact: true }).last().click()
    await deviceA.page.getByRole('button', { name: '添加行动' }).click()
    await deviceA.page.getByLabel('行动内容').fill('A 设备离线新增的一步')
    await deviceA.page.getByRole('dialog').getByRole('button', { name: '加入今天' }).click()
    await deviceA.page.getByRole('button', { name: '完成行动：A 设备离线新增的一步' }).waitFor()
    await expect(visibleSyncText(deviceA.page, '已保存在本机，联网后自动同步')).toBeVisible({ timeout: 8_000 })
    expect((await readLocalState(deviceA.page)).actions.some((action) => action.title === 'A 设备离线新增的一步')).toBe(true)
    expect((await readLocalState(deviceA.page)).goals[0].nextAction).toBe('起点下一步')
    expect((await getRemote(request, session.token)).revision).toBe(2)

    await deviceA.context.setOffline(false)
    const dialog = deviceA.page.getByRole('dialog')
    await expect(dialog.getByRole('heading', { name: '云端有比这台设备更新的内容' })).toBeVisible({ timeout: 15_000 })
    const stillRemote = await getRemote(request, session.token)
    expect(stillRemote.revision).toBe(2)
    expect(stillRemote.goals[0].nextAction).toBe('B 设备写的新下一步')
    expect(stillRemote.actions.some((action) => action.title === 'A 设备离线新增的一步')).toBe(false)
    const localDuringConflict = await readLocalState(deviceA.page)
    expect(localDuringConflict.goals[0].nextAction).toBe('起点下一步')
    expect(localDuringConflict.actions.some((action) => action.title === 'A 设备离线新增的一步')).toBe(true)

    await dialog.getByRole('button', { name: '用本机内容更新云端' }).click()
    await expect(dialog).toBeHidden()
    await expect(visibleSyncText(deviceA.page, '本机与云端已同步')).toBeVisible({ timeout: 15_000 })
    await expect.poll(async () => (await getRemote(request, session.token)).revision).toBe(3)
    const overwritten = await getRemote(request, session.token)
    expect(overwritten.goals[0].nextAction).toBe('起点下一步')
    expect(overwritten.actions.some((action) => action.title === 'A 设备离线新增的一步')).toBe(true)
    expect(overwritten.actions).toHaveLength(2)
    expect(errorsA).toEqual([])
    expect(errorsB).toEqual([])
  } finally {
    await deviceA.context.setOffline(false).catch(() => undefined)
    await deviceA.context.close()
    await deviceB.context.close()
    await clearRemoteWorkspace(request, session).catch(() => undefined)
  }
})
