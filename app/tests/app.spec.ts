import { expect, test, type Page } from '@playwright/test'

/** 与 Tailwind `sm` 断点一致：视口宽度 <640px 时页头只显示品牌 + 菜单按钮。 */
function usesMobileHeader(page: Page): boolean {
  return (page.viewportSize()?.width ?? 1280) < 640
}

function uniqueUsername() {
  return `e2e_${Date.now().toString(36)}${Math.floor(Math.random() * 1000)}`
}

async function registerThroughUi(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: '登录 / 注册' }).click()
  const dialog = page.locator('[role="dialog"]')
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '去注册' }).click()
  await dialog.getByPlaceholder('希望一寸怎么称呼你').fill('验收用户')
  await dialog.getByPlaceholder('3～32 位字母、数字或下划线').fill(uniqueUsername())
  await dialog.getByPlaceholder('至少 8 位').fill('Test123456')
  await dialog.getByRole('button', { name: '注册并开始记录' }).click()
  await expect(dialog).toBeHidden({ timeout: 15_000 })
  // 桌面（≥640px）页头显示「退出」；手机（<640px）页头只留品牌 + 菜单按钮（退出在菜单里）。
  if (usesMobileHeader(page)) await expect(page.getByTestId('mobile-menu-trigger')).toBeVisible()
  else await expect(page.getByRole('button', { name: '退出' })).toBeVisible()
}

async function send(page: Page, text: string) {
  const box = page.getByRole('textbox', { name: '给一寸发消息' })
  await expect(box).toBeEnabled({ timeout: 30_000 })
  await box.fill(text)
  await box.press('Enter')
}

interface MockReply {
  text?: string
  blocks?: unknown[]
}

function sseResponse(events: Array<{ event: string; data: unknown }>) {
  return events.map(({ event, data }) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('')
}

/** 拦截 POST /api/v1/chat/messages，按顺序返回确定性的 SSE 助手回复；其余请求照常发给本地后端。 */
async function mockChatReplies(page: Page, replies: MockReply[]) {
  let index = 0
  await page.route('**/api/v1/chat/messages', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    const payload = (route.request().postDataJSON() ?? {}) as { content?: string; clientMessageId?: string }
    const reply = replies[Math.min(index, replies.length - 1)] ?? {}
    index += 1
    const now = new Date().toISOString()
    const suffix = payload.clientMessageId || `mock-${index}-${Date.now()}`
    const userId = `mock-user-${suffix}`
    const doneStep = { key: 'understand', label: '理解你的话', status: 'done' }
    const body = sseResponse([
      { event: 'progress', data: { progress: { key: 'message', label: '读取消息', status: 'done' } } },
      { event: 'progress', data: { progress: doneStep } },
      {
        event: 'done',
        data: {
          data: {
            userMessage: {
              id: userId,
              role: 'user',
              content: payload.content ?? '',
              clientMessageId: payload.clientMessageId ?? suffix,
              createdAt: now,
            },
            assistantMessage: {
              id: `mock-assistant-${suffix}`,
              role: 'assistant',
              text: reply.text ?? '',
              status: 'completed',
              replyToMessageId: userId,
              blocks: reply.blocks ?? [],
              createdAt: now,
              trace: [doneStep],
            },
          },
        },
      },
    ])
    await route.fulfill({
      status: 200,
      headers: { 'content-type': 'text/event-stream; charset=utf-8' },
      body,
    })
  })
}

function workLogCard(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'wl-main',
    recordId: 'wl-main',
    kind: 'work_log',
    kindName: '工作日志',
    title: '10月23日工作日志',
    tags: ['对账', '报销'],
    occurredOn: '2026-10-23',
    category: '财务',
    primary: null,
    metrics: [],
    tasks: ['核对北京觅可银行日记账', '开具发票并登记销项', '审核费用报销单'],
    status: 'active',
    version: 3,
    updatedAt: new Date().toISOString(),
    actions: [
      { name: 'edit_record', label: '修改', style: 'default' },
      { name: 'void_record', label: '撤销', style: 'danger' },
    ],
    ...overrides,
  }
}

test('只有一个聊天框：未登录可看示例，不出现旧业务导航', async ({ page }) => {
  await page.goto('/')
  await expect(page).toHaveTitle(/一寸/)
  await expect(page.getByText('把今天的事，说给一寸听。')).toBeVisible()
  await expect(page.getByRole('button', { name: /今天跑步 30 分钟/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /午饭花了 35 元/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /明晚 9 点提醒我记账/ })).toBeVisible()
  await expect(page.getByRole('navigation')).toHaveCount(0)
  await page.getByRole('button', { name: /今天跑步 30 分钟/ }).click()
  await expect(page.locator('[role="dialog"]')).toBeVisible()
  await expect(page.getByText('登录', { exact: true }).last()).toBeVisible()
})

test('登录用户：轻纸笺题注、记录运动多指标、统计直接出卡、撤销二次确认', async ({ page }) => {
  await registerThroughUi(page)
  await send(page, '今天跑步 30 分钟，5 公里，消耗 300 千卡')

  await expect(page.getByRole('button', { name: /撤销/ }).first()).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('.reply-lead').last()).toContainText('已记录')
  await expect(page.getByText('运动', { exact: true }).last()).toBeVisible()
  const card = page.locator('article, [data-block-type="record_card"], div').filter({ hasText: '跑步 30 分钟' }).last()
  await expect(card.getByText('30 分钟', { exact: true })).toBeVisible()
  await expect(card.getByText('5 公里')).toBeVisible()
  await expect(card.getByText('300 千卡')).toBeVisible()
  await expect(card.getByRole('button', { name: '修改' })).toBeVisible()

  await send(page, '这周运动了多久？')
  await expect(page.getByText('查询结果：30 分钟。')).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText('运动 · 时长合计')).toBeVisible()
  await expect(page.getByText('一寸统计')).toBeVisible()

  await expect(page.getByRole('textbox', { name: '给一寸发消息' })).toBeEnabled({ timeout: 30_000 })
  await page.getByRole('button', { name: /撤销/ }).first().click()
  const undoDialog = page.getByTestId('undo-confirm-dialog')
  await expect(undoDialog).toBeVisible()
  await expect(undoDialog).toContainText('撤销这条记录？')
  await expect(undoDialog).toContainText('目前不能恢复')
  await undoDialog.getByRole('button', { name: '保留记录' }).click()
  await expect(undoDialog).toBeHidden()
  await expect(page.getByText('已撤销', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /撤销/ }).first()).toBeVisible()
  await page.getByRole('button', { name: /撤销/ }).first().click()
  await expect(undoDialog).toBeVisible()
  await undoDialog.getByRole('button', { name: '撤销记录', exact: true }).click()
  await expect(undoDialog).toBeHidden({ timeout: 15_000 })
  await expect(page.getByText('已撤销', { exact: true }).last()).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText(/已撤销这条记录/).first()).toBeVisible({ timeout: 15_000 })
})

test('未知 kind 也可保存并渲染通用记录卡，不报错', async ({ page }) => {
  await registerThroughUi(page)
  const errors: string[] = []
  page.on('pageerror', (err) => errors.push(err.message))
  await send(page, '我喝了两杯水')
  await expect(page.getByText('已记录「喝水」。可以在卡片上修改或撤销。')).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('.reply-lead').last()).toContainText('已记录「喝水」')
  await expect(page.getByText('water', { exact: true }).last()).toBeVisible()
  await expect(page.getByRole('button', { name: /修改/ }).last()).toBeVisible()
  await expect(page.getByRole('button', { name: /撤销/ }).last()).toBeVisible()
  expect(errors).toEqual([])
})

test('提醒卡片取消二次确认保留/确认，通知抽屉可查看', async ({ page }) => {
  await registerThroughUi(page)
  await send(page, '明天晚上九点提醒我记账')
  await expect(page.getByRole('button', { name: /取消提醒/ }).first()).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText('记账提醒')).toBeVisible()
  await expect(page.getByText('待提醒').first()).toBeVisible()

  const undoDialog = page.getByTestId('undo-confirm-dialog')
  await page.getByRole('button', { name: /取消提醒/ }).first().click()
  await expect(undoDialog).toBeVisible()
  await expect(undoDialog).toContainText('取消这条提醒？')
  await undoDialog.getByRole('button', { name: '保留提醒' }).click()
  await expect(undoDialog).toBeHidden()
  await expect(page.getByRole('button', { name: /取消提醒/ })).toHaveCount(1)
  await page.getByRole('button', { name: /取消提醒/ }).first().click()
  await expect(undoDialog).toBeVisible()
  await undoDialog.getByRole('button', { name: '取消提醒', exact: true }).click()
  await expect(undoDialog).toBeHidden({ timeout: 15_000 })
  await expect(page.getByRole('button', { name: /取消提醒/ })).toHaveCount(0, { timeout: 15_000 })
  await expect(page.getByText('已取消', { exact: true }).last()).toBeVisible({ timeout: 15_000 })

  await page.getByRole('button', { name: /通知/ }).first().click()
  const sheet = page.locator('[role="dialog"]')
  await expect(sheet).toBeVisible()
  await expect(sheet.getByText('记账提醒')).toBeVisible()
  await expect(sheet.getByText('已取消', { exact: true })).toBeVisible()
})

test('纯文字 SSE 回复渲染为轻纸笺，粗体和列表安全生效，处理过程可展开', async ({ page }) => {
  await registerThroughUi(page)
  await page.route('**/api/v1/chat/messages', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    const payload = route.request().postDataJSON() as { content?: string; clientMessageId?: string }
    const now = new Date().toISOString()
    const doneStep = { key: 'understand', label: '理解你的话', status: 'done' }
    const sse = [
      { event: 'progress', data: JSON.stringify({ progress: { key: 'message', label: '读取消息', status: 'done' } }) },
      { event: 'progress', data: JSON.stringify({ progress: doneStep }) },
      { event: 'progress', data: JSON.stringify({ progress: { key: 'tool:0:0', label: '查询运动统计', status: 'done' } }) },
      { event: 'progress', data: JSON.stringify({ progress: { key: 'respond', label: '整理回复', status: 'done' } }) },
      {
        event: 'done',
        data: JSON.stringify({
          data: {
            userMessage: {
              id: 'mock-user-note',
              role: 'user',
              content: payload.content ?? '',
              clientMessageId: payload.clientMessageId ?? 'mock-client',
              createdAt: now,
            },
            assistantMessage: {
              id: 'mock-assistant-note',
              role: 'assistant',
              text: '这周运动合计 **20 分钟**。\n\n- 仅统计有效记录\n- 已撤销的不计入',
              status: 'completed',
              replyToMessageId: 'mock-user-note',
              blocks: [],
              createdAt: now,
              trace: [
                { key: 'message', label: '读取消息', status: 'done' },
                doneStep,
                { key: 'tool:0:0', label: '查询运动统计', status: 'done' },
                { key: 'respond', label: '整理回复', status: 'done' },
              ],
            },
          },
        }),
      },
    ].map((item) => `event: ${item.event}\ndata: ${item.data}\n\n`).join('')
    await route.fulfill({
      status: 200,
      headers: { 'content-type': 'text/event-stream; charset=utf-8' },
      body: sse,
    })
  })

  await send(page, '用一句话总结本周运动')
  const note = page.locator('.reply-note').last()
  await expect(note).toBeVisible()
  await expect(note).toContainText('这周运动合计 20 分钟。')
  await expect(note.locator('strong')).toHaveText('20 分钟')
  await expect(note).not.toContainText('**')
  await expect(note.locator('ul')).toContainText('仅统计有效记录')
  await expect(note.locator('li')).toHaveCount(2)

  const trace = page.getByTestId('processing-trace').last()
  await expect(trace).toBeVisible()
  await expect(trace.getByText('已处理 4 步')).toBeVisible()
  await expect(trace.locator('ol')).toBeHidden()
  await trace.locator('summary').click()
  await expect(trace.getByText('已查询运动统计')).toBeVisible()
})

test('手机宽度下聊天框不横向溢出，输入区可见', async ({ browser }) => {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    locale: 'zh-CN',
  })
  const page = await context.newPage()
  await page.goto('/')
  await expect(page.getByRole('textbox', { name: '给一寸发消息' })).toBeVisible()
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(1)
  await expect(page.getByRole('button', { name: /登录/ }).first()).toBeVisible()
  await context.close()
})

test('work_log 通用卡只读展示 tasks 明细：净化、保留/撤销后仍保留且不新增消息', async ({ page }) => {
  await registerThroughUi(page)
  const errors: string[] = []
  page.on('pageerror', (err) => errors.push(err.message))

  const longTask = '核对北京觅可银行日记账与回单流水并确认未达账项和手续费入账口径'.repeat(8)
  const expectedLong = `${Array.from(longTask).slice(0, 199).join('')}…`
  const rawTasks: unknown[] = [
    '核对北京觅可银行日记账',
    '  开具发票并登记销项  ',
    '',
    '   ',
    123,
    null,
    { text: '对象项不应展示' },
    '审核费用报销单',
    '<img src=x onerror="window.__xss=1">',
    longTask,
    ...Array.from({ length: 20 }, (_, i) => `跟进事项 ${i + 1}`),
  ]
  const mainProps = workLogCard({ tasks: rawTasks })

  await mockChatReplies(page, [
    {
      text: '已记录「10月23日工作日志」。明细放在这一条工作记录里，不拆成多条；目前不能按事项明细直接统计。',
      blocks: [
        { id: 'wl-main', type: 'record_card', schemaVersion: 1, props: mainProps },
        {
          id: 'wl-empty',
          type: 'record_card',
          schemaVersion: 1,
          props: workLogCard({ id: 'wl-empty', recordId: 'wl-empty', title: '空明细仍显示记录卡', tags: [], tasks: [], version: 1 }),
        },
        {
          id: 'wl-fallback',
          type: 'record_card',
          schemaVersion: 1,
          props: workLogCard({
            id: 'wl-fallback',
            recordId: 'wl-fallback',
            title: '兜底更新仍保留事项',
            tags: [],
            tasks: ['保留事项 A', '  保留事项 B  '],
            version: 5,
          }),
        },
        {
          id: 'wl-malformed',
          type: 'record_card',
          schemaVersion: 1,
          props: workLogCard({ id: 'wl-malformed', recordId: 'wl-malformed', title: '异常明细不影响整卡', tags: [], tasks: { items: ['不应显示'] }, version: 1 }),
        },
      ],
    },
  ])

  const actionCalls: Array<{ action?: string; targetId?: string; expectedVersion?: number }> = []
  await page.route('**/api/v1/assistant-actions', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    const payload = (route.request().postDataJSON() ?? {}) as { action?: string; targetId?: string; expectedVersion?: number }
    actionCalls.push(payload)
    const now = new Date().toISOString()
    const body = payload.targetId === 'wl-main'
      ? {
          data: {
            applied: true,
            message: '已撤销这条记录。',
            card: workLogCard({ id: 'wl-main', recordId: 'wl-main', status: 'voided', version: 4, updatedAt: now, actions: [], tasks: rawTasks }),
          },
        }
      : { data: { applied: true, message: '已撤销这条记录。' } }
    await route.fulfill({
      status: 200,
      headers: { 'content-type': 'application/json; charset=utf-8' },
      body: JSON.stringify(body),
    })
  })

  await send(page, '记一下：今天核对了银行日记账、开了发票、审了报销单')
  const main = page.locator('[data-block-id="wl-main"]')
  await expect(main).toBeVisible()
  await expect(main.getByText('工作日志', { exact: true })).toBeVisible()
  await expect(main.getByRole('heading', { name: '10月23日工作日志' })).toBeVisible()
  await expect(main).toContainText('分类：财务')
  await expect(main).toContainText('标签：对账')
  await expect(main).toContainText('标签：报销')
  await expect(main.getByText('主数值')).toHaveCount(0)
  await expect(main.getByRole('heading', { name: '事项' })).toBeVisible()
  const items = main.locator('ol > li')
  await expect(items).toHaveCount(20)
  await expect(items.nth(0).locator('span').last()).toHaveText('核对北京觅可银行日记账')
  await expect(items.nth(1).locator('span').last()).toHaveText('开具发票并登记销项')
  await expect(items.nth(2).locator('span').last()).toHaveText('审核费用报销单')
  await expect(items.nth(3).locator('span').last()).toHaveText('<img src=x onerror="window.__xss=1">')
  await expect(items.nth(4).locator('span').last()).toHaveText(expectedLong)
  expect(Array.from(expectedLong)).toHaveLength(200)
  await expect(items.nth(19)).toContainText('跟进事项 15')
  await expect(main.getByText('跟进事项 16')).toHaveCount(0)
  await expect(main.getByText('对象项不应展示')).toHaveCount(0)
  await expect(main.locator('img')).toHaveCount(0)
  expect(await page.evaluate(() => (window as unknown as { __xss?: number }).__xss)).toBeUndefined()

  const emptyCard = page.locator('[data-block-id="wl-empty"]')
  await expect(emptyCard.getByRole('heading', { name: '空明细仍显示记录卡' })).toBeVisible()
  await expect(emptyCard.locator('section[aria-label="事项"]')).toHaveCount(0)
  const malformedCard = page.locator('[data-block-id="wl-malformed"]')
  await expect(malformedCard.getByRole('heading', { name: '异常明细不影响整卡' })).toBeVisible()
  await expect(malformedCard.locator('section[aria-label="事项"]')).toHaveCount(0)
  await expect(malformedCard.getByRole('button', { name: /撤销记录：/ })).toBeVisible()

  const timelineBefore = await page.locator('[data-timeline-id]').count()
  const dialog = page.getByTestId('undo-confirm-dialog')
  await main.getByRole('button', { name: /撤销记录：/ }).click()
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('撤销这条记录？')
  await expect(dialog).toContainText('10月23日工作日志')
  await expect(dialog.getByRole('button', { name: '保留记录' })).toBeFocused()
  await dialog.getByRole('button', { name: '保留记录' }).click()
  await expect(dialog).toBeHidden()
  expect(actionCalls).toHaveLength(0)
  await expect(main.getByText('已撤销', { exact: true })).toHaveCount(0)
  await expect(main.getByRole('button', { name: /撤销记录：/ })).toBeVisible()
  await expect(items).toHaveCount(20)

  await main.getByRole('button', { name: /撤销记录：/ }).click()
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '撤销记录', exact: true }).click()
  await expect(dialog).toBeHidden({ timeout: 15_000 })
  await expect(main.getByText('已撤销', { exact: true })).toBeVisible()
  await expect(main.getByRole('button', { name: /撤销记录：/ })).toHaveCount(0)
  await expect(main.getByRole('button', { name: /修改记录：/ })).toHaveCount(0)
  await expect(items).toHaveCount(20)
  await expect(items.nth(4).locator('span').last()).toHaveText(expectedLong)
  expect(actionCalls).toHaveLength(1)
  expect(actionCalls[0]).toMatchObject({ action: 'void_record', targetId: 'wl-main', expectedVersion: 3 })

  const fallback = page.locator('[data-block-id="wl-fallback"]')
  await fallback.getByRole('button', { name: /撤销记录：/ }).click()
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '撤销记录', exact: true }).click()
  await expect(dialog).toBeHidden({ timeout: 15_000 })
  await expect(fallback.getByText('已撤销', { exact: true })).toBeVisible()
  await expect(fallback.getByRole('button', { name: /撤销记录：/ })).toHaveCount(0)
  await expect(fallback.locator('ol > li')).toHaveCount(2)
  await expect(fallback.locator('ol > li').nth(0)).toContainText('保留事项 A')
  await expect(fallback.locator('ol > li').nth(1)).toContainText('保留事项 B')
  expect(actionCalls).toHaveLength(2)
  expect(actionCalls[1]).toMatchObject({ action: 'void_record', targetId: 'wl-fallback', expectedVersion: 5 })
  expect(await page.locator('[data-timeline-id]').count()).toBe(timelineBefore)
  expect(errors).toEqual([])
})

test('work_log 编辑保存后仍保留 tasks 明细，不会把 tasks 当成 data 改动提交', async ({ browser }) => {
  // GET /records/{id} 会被 PWA Service Worker 接管，禁用 SW 才能由 page.route 返回确定性记录详情。
  const context = await browser.newContext({ serviceWorkers: 'block', viewport: { width: 1440, height: 1000 } })
  const page = await context.newPage()
  await registerThroughUi(page)
  const errors: string[] = []
  page.on('pageerror', (err) => errors.push(err.message))

  const tasks = ['核对北京觅可银行日记账', '开具发票并登记销项', '审核费用报销单']
  await mockChatReplies(page, [
    {
      text: '已记录「10月23日工作日志」。',
      blocks: [
        {
          id: 'wl-edit',
          type: 'record_card',
          schemaVersion: 1,
          props: workLogCard({ id: 'wl-edit', recordId: 'wl-edit', title: '10月23日工作日志', tags: ['对账'], version: 2, tasks }),
        },
      ],
    },
  ])

  let currentFull: Record<string, unknown> = {
    id: 'wl-edit',
    kind: 'work_log',
    title: '10月23日工作日志',
    tags: ['对账'],
    occurredOn: '2026-10-23',
    localTime: null,
    category: '财务',
    primaryValue: null,
    primaryUnit: null,
    data: { tasks, note: '原始备注' },
    metrics: [],
    version: 2,
    status: 'active',
    createdAt: '2026-10-23T01:00:00Z',
    updatedAt: '2026-10-23T01:00:00Z',
  }
  const patchBodies: Array<Record<string, unknown>> = []
  await page.route('**/api/v1/records/**', async (route) => {
    if (!route.request().url().endsWith('/api/v1/records/wl-edit')) {
      await route.continue()
      return
    }
    const method = route.request().method()
    if (method === 'GET') {
      await route.fulfill({
        status: 200,
        headers: { 'content-type': 'application/json; charset=utf-8' },
        body: JSON.stringify({ data: { record: currentFull, kind: null } }),
      })
      return
    }
    if (method === 'PATCH') {
      const body = (route.request().postDataJSON() ?? {}) as Record<string, unknown>
      patchBodies.push(body)
      const nextTitle = typeof body.title === 'string' && body.title ? body.title : String(currentFull.title)
      const now = new Date().toISOString()
      currentFull = { ...currentFull, title: nextTitle, version: 3, updatedAt: now }
      const card = workLogCard({
        id: 'wl-edit',
        recordId: 'wl-edit',
        title: nextTitle,
        tags: ['对账'],
        version: 3,
        updatedAt: now,
        tasks,
      })
      await route.fulfill({
        status: 200,
        headers: { 'content-type': 'application/json; charset=utf-8' },
        body: JSON.stringify({ data: { record: currentFull, card } }),
      })
      return
    }
    await route.continue()
  })

  await send(page, '记一下：今天核对了银行日记账、开了发票、审了报销单')
  const card = page.locator('[data-block-id="wl-edit"]')
  await expect(card.getByRole('heading', { name: '10月23日工作日志' })).toBeVisible()
  await expect(card.locator('ol > li')).toHaveCount(3)
  await expect(card.getByText('工作日志', { exact: true })).toBeVisible()

  await card.getByRole('button', { name: /修改记录：/ }).click()
  const dialog = page.locator('[role="dialog"]').filter({ hasText: '修改记录' })
  await expect(dialog).toBeVisible()
  const titleInput = dialog.getByLabel('标题')
  await expect(titleInput).toHaveValue('10月23日工作日志')
  await expect(dialog.getByLabel('分类')).toHaveValue('财务')
  await titleInput.fill('10月23日工作日志（已复核）')
  await dialog.getByRole('button', { name: '保存修改' }).click()
  await expect(dialog).toBeHidden({ timeout: 15_000 })

  await expect(card.getByRole('heading', { name: '10月23日工作日志（已复核）' })).toBeVisible()
  await expect(card.getByText('工作日志', { exact: true })).toBeVisible()
  const items = card.locator('ol > li')
  await expect(items).toHaveCount(3)
  await expect(items.nth(0).locator('span').last()).toHaveText('核对北京觅可银行日记账')
  await expect(items.nth(1).locator('span').last()).toHaveText('开具发票并登记销项')
  await expect(items.nth(2).locator('span').last()).toHaveText('审核费用报销单')
  await expect(card.getByRole('button', { name: /撤销记录：/ })).toBeVisible()
  expect(patchBodies).toHaveLength(1)
  expect(patchBodies[0]).toMatchObject({ expectedVersion: 2, title: '10月23日工作日志（已复核）' })
  expect(patchBodies[0]).not.toHaveProperty('data')
  expect(errors).toEqual([])
  await context.close()
})

test('390px 手机宽度下 work_log 长标题/标签/事项不横向溢出，撤销确认面板可用', async ({ browser }) => {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    locale: 'zh-CN',
  })
  const page = await context.newPage()
  await registerThroughUi(page)
  const errors: string[] = []
  page.on('pageerror', (err) => errors.push(err.message))

  const longTitle = '核对北京觅可银行日记账并开具发票、审核费用报销单与付款'.repeat(6)
  const longCategory = '财务与报销对账'.repeat(10)
  const longTag = `long-tag-${'x'.repeat(80)}`.slice(0, 80)
  const longLink = `https://example.com/${'a'.repeat(260)}`
  const expectedLink = `${Array.from(longLink).slice(0, 199).join('')}…`
  await mockChatReplies(page, [
    {
      text: '已记录这条工作日志。明细放在这一条工作记录里，不拆成多条；目前不能按事项明细直接统计。',
      blocks: [
        {
          id: 'wl-mobile',
          type: 'record_card',
          schemaVersion: 1,
          props: workLogCard({
            id: 'wl-mobile',
            recordId: 'wl-mobile',
            title: longTitle,
            category: longCategory,
            tags: [longTag, '报销'],
            tasks: [longLink, '核对北京觅可银行日记账与回单流水并确认未达账项'.repeat(8), '审核费用报销单'],
            version: 1,
          }),
        },
      ],
    },
  ])

  const box = page.getByRole('textbox', { name: '给一寸发消息' })
  await expect(box).toBeEnabled({ timeout: 30_000 })
  await box.fill('记一下：今天核对了银行日记账、开了发票、审了报销单')
  await page.getByRole('button', { name: '发送消息' }).click()

  const card = page.locator('[data-block-id="wl-mobile"] article')
  await expect(card).toBeVisible()
  await expect(card.getByRole('heading', { name: '事项' })).toBeVisible()
  await expect(card.locator('ol > li')).toHaveCount(3)

  const documentOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(documentOverflow).toBeLessThanOrEqual(1)
  const layout = await card.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    const taskRects = Array.from(element.querySelectorAll('ol > li span:last-child')).map((item) => {
      const r = item.getBoundingClientRect()
      return { left: r.left, right: r.right, height: r.height, text: item.textContent ?? '' }
    })
    const category = Array.from(element.querySelectorAll('span')).find((item) => (item.textContent ?? '').includes('分类：'))
    const categoryRect = category?.getBoundingClientRect()
    const offenders = Array.from(element.querySelectorAll('*')).flatMap((item) => {
      const r = item.getBoundingClientRect()
      if (r.right <= rect.right + 1 && r.left >= rect.left - 1 && item.scrollWidth <= item.clientWidth + 1) return []
      return [{
        tag: item.tagName,
        cls: (item.getAttribute('class') ?? '').slice(0, 140),
        text: (item.textContent ?? '').slice(0, 40),
        left: r.left,
        right: r.right,
        width: r.width,
        scrollWidth: item.scrollWidth,
        clientWidth: item.clientWidth,
      }]
    })
    return {
      card: { left: rect.left, right: rect.right, width: rect.width, scrollWidth: element.scrollWidth, clientWidth: element.clientWidth },
      taskRects,
      category: categoryRect ? { left: categoryRect.left, right: categoryRect.right, height: categoryRect.height } : null,
      offenders,
    }
  })
  expect(layout.card.left).toBeGreaterThanOrEqual(0)
  expect(layout.card.right).toBeLessThanOrEqual(391)
  expect(layout.card.scrollWidth - layout.card.clientWidth).toBeLessThanOrEqual(1)
  for (const task of layout.taskRects) {
    expect(task.left).toBeGreaterThanOrEqual(layout.card.left)
    expect(task.right).toBeLessThanOrEqual(layout.card.right + 1)
    expect(task.height).toBeGreaterThan(20)
  }
  expect(layout.taskRects[0].text).toBe(expectedLink)
  expect(layout.taskRects[0].height).toBeGreaterThan(48)
  expect(layout.category).not.toBeNull()
  if (layout.category) {
    expect(layout.category.left).toBeGreaterThanOrEqual(layout.card.left)
    expect(layout.category.right).toBeLessThanOrEqual(layout.card.right + 1)
  }

  await card.getByRole('button', { name: /撤销记录：/ }).click()
  const dialog = page.getByTestId('undo-confirm-dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: '保留记录' })).toBeFocused()
  const dialogBox = await dialog.boundingBox()
  expect(dialogBox).not.toBeNull()
  if (dialogBox) {
    expect(dialogBox.x).toBeGreaterThanOrEqual(0)
    expect(dialogBox.x + dialogBox.width).toBeLessThanOrEqual(391)
    expect(dialogBox.y + dialogBox.height).toBeLessThanOrEqual(845)
  }
  await dialog.getByRole('button', { name: '保留记录' }).click()
  await expect(dialog).toBeHidden()
  await expect(card.getByRole('button', { name: /撤销记录：/ })).toBeVisible()
  await expect(card.locator('ol > li')).toHaveCount(3)
  await expect(box).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1)
  expect(errors).toEqual([])
  await context.close()
})

test('聊天内追问：助手只发问时显示轻纸笺，输入保持可用，补充回答后才出工作日志卡', async ({ page }) => {
  await registerThroughUi(page)
  const errors: string[] = []
  page.on('pageerror', (err) => errors.push(err.message))

  await mockChatReplies(page, [
    { text: '核对银行日记账、开票和审核报销单，是今天已经完成了吗？如果已完成，我就记成一条工作日志。', blocks: [] },
    {
      text: '已记录「10月23日工作日志」。明细放在这一条工作记录里，不拆成多条；目前不能按事项明细直接统计。',
      blocks: [
        {
          id: 'wl-followup',
          type: 'record_card',
          schemaVersion: 1,
          props: workLogCard({
            id: 'wl-followup',
            recordId: 'wl-followup',
            title: '10月23日工作日志',
            tasks: ['核对北京觅可银行日记账', '开具发票并登记销项', '审核费用报销单'],
            version: 1,
          }),
        },
      ],
    },
  ])

  await send(page, '记一下：我今天核对了银行日记账、开了发票、审了报销单')
  const question = page.locator('.reply-note').last()
  await expect(question).toBeVisible()
  await expect(question).toContainText('是今天已经完成了吗？')
  await expect(page.locator('.reply-lead')).toHaveCount(0)
  await expect(page.locator('[data-block-id] article')).toHaveCount(0)
  await expect(page.getByRole('button', { name: /撤销记录/ })).toHaveCount(0)

  const box = page.getByRole('textbox', { name: '给一寸发消息' })
  await expect(box).toBeEnabled()
  await box.fill('已经完成了，就记今天')
  await box.press('Enter')

  const card = page.locator('[data-block-id="wl-followup"]')
  await expect(card).toBeVisible()
  await expect(card.getByText('工作日志', { exact: true })).toBeVisible()
  await expect(card.getByRole('button', { name: /撤销记录：/ })).toBeVisible()
  await expect(card.locator('ol > li')).toHaveCount(3)
  await expect(page.locator('.reply-lead').last()).toContainText('已记录「10月23日工作日志」')
  await expect(page.locator('.reply-lead').last()).toContainText('不拆成多条')
  const userBubbles = page.locator('.user-bubble')
  await expect(userBubbles).toHaveCount(2)
  await expect(userBubbles.nth(0)).toHaveText('记一下：我今天核对了银行日记账、开了发票、审了报销单')
  await expect(userBubbles.nth(1)).toHaveText('已经完成了，就记今天')
  await expect(page.locator('[data-timeline-id]')).toHaveCount(4)
  expect(errors).toEqual([])
})

test('聊天内批量确认：确认/取消直接更新同一确认卡与明细，不再弹撤销框也不新增消息', async ({ page }) => {
  await registerThroughUi(page)
  const errors: string[] = []
  page.on('pageerror', (err) => errors.push(err.message))

  const expiresAt = new Date(Date.now() + 5 * 60_000).toISOString()
  const confirmFirst: Record<string, unknown> = {
    confirmId: 'confirm-batch-1',
    title: '撤销这两条记录？',
    summary: '将撤销「10月23日工作日志」和「报销单审核」。撤销后不再计入统计，目前不能恢复。',
    confirmLabel: '确认撤销',
    cancelLabel: '先不撤销',
    expiresAt,
    status: 'pending',
  }
  const confirmSecond: Record<string, unknown> = {
    confirmId: 'confirm-batch-2',
    title: '撤销「测试记录」？',
    summary: '将撤销「测试记录」。撤销后不再计入统计，目前不能恢复。',
    confirmLabel: '确认撤销',
    cancelLabel: '暂不撤销',
    expiresAt,
    status: 'pending',
  }
  const cardA = workLogCard({
    id: 'wl-confirm-a',
    recordId: 'wl-confirm-a',
    title: '10月23日工作日志',
    tags: [],
    tasks: ['核对北京觅可银行日记账', '开具发票并登记销项'],
    version: 2,
  })
  const cardB = workLogCard({
    id: 'wl-confirm-b',
    recordId: 'wl-confirm-b',
    title: '报销单审核',
    tags: [],
    tasks: ['审核费用报销单'],
    version: 1,
  })

  await mockChatReplies(page, [
    {
      text: '撤销后不能恢复。请确认要撤销这两条记录，还是先保留。',
      blocks: [
        { id: 'wl-confirm-a', type: 'record_card', schemaVersion: 1, props: cardA },
        { id: 'wl-confirm-b', type: 'record_card', schemaVersion: 1, props: cardB },
        { id: 'confirm-block-1', type: 'confirm', schemaVersion: 1, props: confirmFirst },
        { id: 'confirm-block-2', type: 'confirm', schemaVersion: 1, props: confirmSecond },
      ],
    },
  ])

  const calls: Array<{ action?: string; confirmId?: string }> = []
  await page.route('**/api/v1/assistant-actions', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    const payload = (route.request().postDataJSON() ?? {}) as { action?: string; confirmId?: string }
    calls.push(payload)
    const now = new Date().toISOString()
    if (payload.confirmId === 'confirm-batch-1') {
      await new Promise((resolve) => setTimeout(resolve, 350))
      const body = {
        data: {
          applied: true,
          action: 'confirm_pending_action',
          confirmId: 'confirm-batch-1',
          confirm: { ...confirmFirst, status: 'executed', message: '已确认并完成。' },
          cards: [
            workLogCard({ ...cardA, status: 'voided', version: 3, updatedAt: now, actions: [] }),
            workLogCard({ ...cardB, status: 'voided', version: 2, updatedAt: now, actions: [] }),
          ],
          message: '已确认并完成。',
        },
      }
      await route.fulfill({
        status: 200,
        headers: { 'content-type': 'application/json; charset=utf-8' },
        body: JSON.stringify(body),
      })
      return
    }
    if (payload.confirmId === 'confirm-batch-2') {
      await new Promise((resolve) => setTimeout(resolve, 200))
      const body = {
        data: {
          applied: true,
          action: 'cancel_pending_action',
          confirmId: 'confirm-batch-2',
          confirm: { ...confirmSecond, status: 'cancelled', message: '已取消，这次没有改动任何记录。' },
          message: '已取消，这次不会改动任何记录。',
        },
      }
      await route.fulfill({
        status: 200,
        headers: { 'content-type': 'application/json; charset=utf-8' },
        body: JSON.stringify(body),
      })
      return
    }
    await route.continue()
  })

  await send(page, '把刚才那两条记录都撤销吧')
  const cardLocA = page.locator('[data-block-id="wl-confirm-a"]')
  const cardLocB = page.locator('[data-block-id="wl-confirm-b"]')
  await expect(cardLocA.getByRole('heading', { name: '10月23日工作日志' })).toBeVisible()
  await expect(cardLocB.getByRole('heading', { name: '报销单审核' })).toBeVisible()
  await expect(cardLocA.locator('ol > li')).toHaveCount(2)
  await expect(cardLocB.locator('ol > li')).toHaveCount(1)

  const first = page.locator('[data-block-id="confirm-block-1"] article')
  const second = page.locator('[data-block-id="confirm-block-2"] article')
  await expect(first).toBeVisible()
  await expect(first).toContainText('需要你确认')
  await expect(first).toContainText('待确认')
  await expect(first).toContainText('撤销这两条记录？')
  await expect(first).toContainText('目前不能恢复')
  await expect(first).toContainText('前确认')
  await expect(second).toBeVisible()

  const timelineBefore = await page.locator('[data-timeline-id]').count()
  const confirmButton = first.getByRole('button', { name: /确认撤销：撤销这两条记录/ })
  const cancelButton = first.getByRole('button', { name: /先不撤销：撤销这两条记录/ })
  await expect(confirmButton).toBeEnabled()
  await expect(cancelButton).toBeEnabled()
  await confirmButton.click()
  await expect(confirmButton).toBeDisabled()
  await expect(confirmButton).toContainText('正在确认')
  await expect(page.getByTestId('undo-confirm-dialog')).toHaveCount(0)

  await expect(first.getByText('已完成', { exact: true }).first()).toBeVisible({ timeout: 15_000 })
  await expect(first).toContainText('已确认并完成')
  await expect(first.getByRole('button', { name: /确认撤销：/ })).toHaveCount(0)
  await expect(first.getByRole('button', { name: /先不撤销：/ })).toHaveCount(0)
  await expect(cardLocA.getByText('已撤销', { exact: true })).toBeVisible()
  await expect(cardLocA.getByRole('button', { name: /撤销记录：/ })).toHaveCount(0)
  await expect(cardLocA.locator('ol > li')).toHaveCount(2)
  await expect(cardLocA.locator('ol > li').nth(0)).toContainText('核对北京觅可银行日记账')
  await expect(cardLocA.locator('ol > li').nth(1)).toContainText('开具发票并登记销项')
  await expect(cardLocB.getByText('已撤销', { exact: true })).toBeVisible()
  await expect(cardLocB.locator('ol > li')).toHaveCount(1)
  await expect(cardLocB.locator('ol > li').nth(0)).toContainText('审核费用报销单')
  expect(calls).toHaveLength(1)
  expect(calls[0]).toMatchObject({ action: 'confirm_pending_action', confirmId: 'confirm-batch-1' })
  await expect(page.locator('[data-timeline-id]')).toHaveCount(timelineBefore)

  const keepButton = second.getByRole('button', { name: /暂不撤销：撤销「测试记录」/ })
  await expect(keepButton).toBeEnabled()
  await keepButton.click()
  await expect(second.getByText('已取消', { exact: true }).first()).toBeVisible({ timeout: 15_000 })
  await expect(second).toContainText('已取消，这次没有改动任何记录')
  await expect(second.getByRole('button', { name: /确认撤销：/ })).toHaveCount(0)
  await expect(second.getByRole('button', { name: /暂不撤销：/ })).toHaveCount(0)
  await expect(cardLocA.getByText('已撤销', { exact: true })).toBeVisible()
  await expect(cardLocA.locator('ol > li')).toHaveCount(2)
  expect(calls).toHaveLength(2)
  expect(calls[1]).toMatchObject({ action: 'cancel_pending_action', confirmId: 'confirm-batch-2' })
  await expect(page.locator('[data-timeline-id]')).toHaveCount(timelineBefore)
  await expect(page.getByTestId('undo-confirm-dialog')).toHaveCount(0)
  expect(errors).toEqual([])
})
