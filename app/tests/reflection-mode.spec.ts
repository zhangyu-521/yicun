import { expect, test, type Page } from '@playwright/test'

/**
 * 感想模式前端验收（不依赖真实后端）：
 * - localStorage 注入登录会话；聊天、通知、推送配置、回顾接口全部由 page.route mock；
 * - 覆盖：默认聊天 / 选感想后 aria-pressed 与 placeholder / 发送 body mode / 用户消息 + 助手确认 + 感想卡片
 *   （标题、正文、纯文本换行、HTML 不生效）/ 发送后模式保持 / 切回聊天 / 失败重试同 clientMessageId 与同 mode /
 *   编辑与撤销后正文仍在 / 390px 模式选择器与长正文卡片不横向溢出。
 */

const AUTH_KEY = 'yicun.auth-session.v1'
const TOKEN = 'e2e-reflection-token'
const CHAT_PLACEHOLDER = '说点什么，比如「今天跑步 30 分钟，5 公里」'
const REFLECTION_PLACEHOLDER = '写下此刻的想法…'

// 生产构建会注册 PWA Service Worker；若它接管页面，后续 fetch 不再经过 page.route。
// 本 spec 全部走 mock，因此阻止 SW 注册。
test.use({ serviceWorkers: 'block' })

interface ChatRequestBody {
  content?: string
  clientMessageId?: string
  mode?: string
}

interface ReflectionApi {
  /** 按顺序记录每一次 POST /api/v1/chat/messages 的 body。 */
  requests: ChatRequestBody[]
  /** 剩余需要模拟失败的次数。 */
  failRemaining: number
}

interface SetupOptions {
  /** 让前 N 次 POST 返回 500，用来验证失败重试。 */
  failFirst?: number
  /** 让 POST 挂起直到 resolve，用来断言发送中的状态与约束。 */
  hold?: Promise<void>
}

function makeSession() {
  const now = new Date()
  return {
    token: TOKEN,
    tokenType: 'Bearer',
    expiresAt: new Date(now.getTime() + 60 * 60 * 1000).toISOString(),
    user: {
      id: 'reflection-e2e-user',
      username: 'reflection_e2e',
      displayName: '感想验收',
      isActive: true,
      createdAt: now.toISOString(),
      updatedAt: now.toISOString(),
    },
  }
}

function sseResponse(events: Array<{ event: string; data: unknown }>) {
  return events.map(({ event, data }) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('')
}

/** 与后端确定性标题规则对齐：首个非空行，最多 200 字符。 */
function firstLineTitle(content: string): string {
  const first = content.split(/\r?\n/).map((line) => line.trim()).find(Boolean) ?? '感想'
  return Array.from(first).slice(0, 200).join('')
}

/** 后端规范 record_card（reflection）：标题、kind、时间、正文、编辑/撤销动作齐全。 */
function reflectionCard(content: string, overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'reflection-card',
    recordId: 'reflection-record-1',
    kind: 'reflection',
    kindName: '感想',
    title: firstLineTitle(content),
    tags: [],
    occurredOn: '2026-12-25',
    status: 'active',
    version: 1,
    actions: [
      { name: 'edit_record', label: '修改', style: 'default' },
      { name: 'void_record', label: '撤销', style: 'danger' },
    ],
    content,
    ...overrides,
  }
}

async function fulfillJson(
  route: Parameters<Parameters<Page['route']>[1]>[0],
  status: number,
  body: unknown,
) {
  await route.fulfill({
    status,
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify(body),
  })
}

async function setupReflectionApp(page: Page, options: SetupOptions = {}): Promise<ReflectionApi> {
  const api: ReflectionApi = {
    requests: [],
    failRemaining: options.failFirst ?? 0,
  }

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

  await page.route(/\/api\/v1\/chat\/messages(?:\?|$)/, async (route) => {
    const request = route.request()
    const method = request.method()
    if (method === 'GET') {
      await fulfillJson(route, 200, { data: { messages: [], hasMore: false, nextCursor: null } })
      return
    }
    if (method !== 'POST') {
      await route.continue()
      return
    }
    const payload = (request.postDataJSON() ?? {}) as ChatRequestBody
    api.requests.push(payload)
    if (options.hold) await options.hold
    const mode = payload.mode === 'reflection' ? 'reflection' : 'chat'
    const content = payload.content ?? ''
    const suffix = payload.clientMessageId || `mock-${api.requests.length}`
    const now = new Date().toISOString()
    const userId = `mock-user-${suffix}`

    if (api.failRemaining > 0) {
      api.failRemaining -= 1
      await fulfillJson(route, 500, {
        error: { code: 'INTERNAL_ERROR', message: '服务器开小差了，请稍后重试。' },
      })
      return
    }

    const doneStep = mode === 'reflection'
      ? { key: 'save_reflection', label: '保存感想', status: 'done' }
      : { key: 'understand', label: '理解你的话', status: 'done' }
    const trace = [
      { key: 'message', label: '读取消息', status: 'done' },
      doneStep,
    ]
    const assistantMessage = mode === 'reflection'
      ? {
          id: `mock-assistant-${suffix}`,
          role: 'assistant',
          text: '记下了。',
          status: 'completed',
          replyToMessageId: userId,
          blocks: [
            {
              id: `reflection-card-${suffix}`,
              type: 'record_card',
              schemaVersion: 1,
              props: reflectionCard(content),
            },
          ],
          createdAt: now,
          trace,
        }
      : {
          id: `mock-assistant-${suffix}`,
          role: 'assistant',
          text: '好的，记下了。',
          status: 'completed',
          replyToMessageId: userId,
          blocks: [],
          createdAt: now,
          trace,
        }

    // 与真实后端一致：userMessage 不回传 mode，前端须保留本地乐观消息上的模式。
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
              content,
              clientMessageId: suffix,
              createdAt: now,
            },
            assistantMessage,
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

  await page.route(/\/api\/v1\/notifications\?/, (route) =>
    fulfillJson(route, 200, { data: { notifications: [], unreadCount: 0 } }))
  await page.route(/\/api\/v1\/push\/config$/, (route) =>
    fulfillJson(route, 200, { data: { enabled: false, publicKey: null } }))
  await page.route(/\/api\/v1\/push\/subscriptions$/, (route) =>
    fulfillJson(route, 200, { data: { subscribed: false, unsubscribed: true } }))
  await page.route(/\/api\/v1\/weekly-reviews\/current$/, (route) =>
    fulfillJson(route, 200, { data: { review: null } }))
  await page.route(/\/api\/v1\/weekly-reviews\?/, (route) =>
    fulfillJson(route, 200, { data: { reviews: [] } }))

  await page.goto('/')
  await expect(page.getByRole('textbox', { name: '给一寸发消息' })).toBeEnabled()
  return api
}

function modeButton(page: Page, label: '聊天' | '感想') {
  return page.getByRole('button', { name: label, exact: true })
}

async function send(page: Page, text: string) {
  const box = page.getByRole('textbox', { name: '给一寸发消息' })
  await box.fill(text)
  await box.press('Enter')
}

test('默认聊天：发送普通消息 body mode=chat，不出现感想卡片，模式保持聊天', async ({ page }) => {
  const api = await setupReflectionApp(page)
  const chatButton = modeButton(page, '聊天')
  const reflectionButton = modeButton(page, '感想')
  const box = page.getByRole('textbox', { name: '给一寸发消息' })

  await expect(chatButton).toHaveAttribute('aria-pressed', 'true')
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'false')
  await expect(box).toHaveAttribute('placeholder', CHAT_PLACEHOLDER)

  await send(page, '今天跑步 30 分钟，5 公里')
  await expect(page.getByText('好的，记下了。', { exact: true })).toBeVisible()
  await expect(page.locator('.user-bubble')).toContainText('今天跑步 30 分钟，5 公里')

  expect(api.requests).toHaveLength(1)
  expect(api.requests[0]).toMatchObject({ content: '今天跑步 30 分钟，5 公里', mode: 'chat' })
  expect(api.requests[0].clientMessageId).toBeTruthy()

  await expect(page.locator('[data-block-type="record_card"]')).toHaveCount(0)
  await expect(chatButton).toHaveAttribute('aria-pressed', 'true')
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'false')
  await expect(box).toHaveAttribute('placeholder', CHAT_PLACEHOLDER)
})

test('感想模式：aria-pressed/placeholder 切换，发送 mode=reflection，出现确认与卡片，发送后保持选中；切回聊天 mode=chat', async ({ page }) => {
  const api = await setupReflectionApp(page)
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const chatButton = modeButton(page, '聊天')
  const reflectionButton = modeButton(page, '感想')
  const box = page.getByRole('textbox', { name: '给一寸发消息' })

  await reflectionButton.click()
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'true')
  await expect(chatButton).toHaveAttribute('aria-pressed', 'false')
  await expect(box).toHaveAttribute('placeholder', REFLECTION_PLACEHOLDER)

  const text = '今天有点累。\n<b>但还是</b>把该做的事做完了。'
  await send(page, text)
  await expect(page.getByText('记下了。', { exact: true })).toBeVisible()

  // 用户消息：保留换行，且 HTML 只是文本（不会被当成富文本）。
  const userBubble = page.locator('.user-bubble')
  await expect(userBubble).toHaveCount(1)
  await expect(userBubble).toContainText('<b>但还是</b>把该做的事做完了。')
  expect(await userBubble.locator('b').count()).toBe(0)

  // 请求：body mode=reflection，内容与输入一致。
  expect(api.requests).toHaveLength(1)
  expect(api.requests[0]).toMatchObject({ content: text, mode: 'reflection' })
  expect(api.requests[0].clientMessageId).toBeTruthy()

  // 感想卡片：kind 标签、标题、时间、正文、编辑/撤销按钮。
  const card = page.locator('[data-block-type="record_card"] article')
  await expect(card).toBeVisible()
  await expect(card.getByText('感想', { exact: true })).toBeVisible()
  await expect(card.getByRole('heading', { name: '今天有点累。' })).toBeVisible()
  await expect(card).toContainText('2026年12月25日')
  const note = card.getByTestId('reflection-content')
  await expect(note).toBeVisible()
  await expect(note).toContainText('<b>但还是</b>把该做的事做完了。')
  await expect(note.locator('b')).toHaveCount(0)
  expect(await note.locator('p').innerText()).toContain('今天有点累。\n<b>但还是</b>把该做的事做完了。')
  await expect(card.getByRole('button', { name: /修改记录：/ })).toBeVisible()
  await expect(card.getByRole('button', { name: /撤销记录：/ })).toBeVisible()

  // sticky：发送完成后仍是感想模式，placeholder 不变。
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'true')
  await expect(chatButton).toHaveAttribute('aria-pressed', 'false')
  await expect(box).toHaveAttribute('placeholder', REFLECTION_PLACEHOLDER)

  // 切回聊天再发送：mode=chat，且不再新增感想卡片。
  await chatButton.click()
  await expect(chatButton).toHaveAttribute('aria-pressed', 'true')
  await expect(box).toHaveAttribute('placeholder', CHAT_PLACEHOLDER)
  await send(page, '晚饭吃了 20 元')
  await expect(page.getByText('好的，记下了。', { exact: true })).toBeVisible()
  expect(api.requests).toHaveLength(2)
  expect(api.requests[1]).toMatchObject({ content: '晚饭吃了 20 元', mode: 'chat' })
  expect(api.requests[1].clientMessageId).not.toBe(api.requests[0].clientMessageId)
  await expect(page.locator('[data-block-type="record_card"]')).toHaveCount(1)
  await expect(chatButton).toHaveAttribute('aria-pressed', 'true')
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'false')
  expect(errors).toEqual([])
})

test('模式选择键盘可达：Tab 聚焦「感想」后 Enter 选中，方向键切回聊天', async ({ page }) => {
  await setupReflectionApp(page)
  const chatButton = modeButton(page, '聊天')
  const reflectionButton = modeButton(page, '感想')
  const box = page.getByRole('textbox', { name: '给一寸发消息' })

  await chatButton.focus()
  await page.keyboard.press('Tab')
  await expect(reflectionButton).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'true')
  await expect(chatButton).toHaveAttribute('aria-pressed', 'false')
  await expect(box).toHaveAttribute('placeholder', REFLECTION_PLACEHOLDER)

  await page.keyboard.press('ArrowLeft')
  await expect(chatButton).toBeFocused()
  await expect(chatButton).toHaveAttribute('aria-pressed', 'true')
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'false')
  await expect(box).toHaveAttribute('placeholder', CHAT_PLACEHOLDER)
})

test('发送中：状态显示「正在记下…」，按钮名称合理，不能重复发送，切换下一条模式不影响在途请求', async ({ page }) => {
  let release: (() => void) | null = null
  const hold = new Promise<void>((resolve) => { release = resolve })
  const api = await setupReflectionApp(page, { hold })
  const chatButton = modeButton(page, '聊天')
  const reflectionButton = modeButton(page, '感想')
  const box = page.getByRole('textbox', { name: '给一寸发消息' })

  await reflectionButton.click()
  await send(page, '慢慢写下来。')
  await expect(page.getByText('正在记下…', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '正在记下，请稍候' })).toBeVisible()
  expect(api.requests).toHaveLength(1)
  expect(api.requests[0].mode).toBe('reflection')

  // 发送中再按 Enter：沿用现有约束，不重复发送。
  await box.fill('第二条先不发')
  await box.press('Enter')
  expect(api.requests).toHaveLength(1)

  // 发送中可以预选下一条的模式；在途状态仍对应正在保存的感想请求。
  await chatButton.click()
  await expect(chatButton).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByText('正在记下…', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '正在记下，请稍候' })).toBeVisible()

  if (release) release()
  await expect(page.getByText('记下了。', { exact: true })).toBeVisible()
  const card = page.locator('[data-block-type="record_card"]')
  await expect(card).toHaveCount(1)
  await expect(card.getByTestId('reflection-content')).toContainText('慢慢写下来。')
  // 完成后保持用户当前选择（聊天），不会把下一条拽回感想。
  await expect(chatButton).toHaveAttribute('aria-pressed', 'true')
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'false')
  await expect(box).toHaveValue('第二条先不发')
})

test('失败重试：同一 clientMessageId，切回聊天后重试仍带 mode=reflection', async ({ page }) => {
  const api = await setupReflectionApp(page, { failFirst: 1 })
  const chatButton = modeButton(page, '聊天')
  const reflectionButton = modeButton(page, '感想')

  await reflectionButton.click()
  await send(page, '今天心里有点乱。')

  // 首次请求失败：保留用户消息与错误，提供重试。
  await expect(page.getByText('服务器开小差了，请稍后重试。')).toBeVisible()
  await expect(page.getByText('未发送', { exact: true })).toBeVisible()
  const retryButton = page.getByRole('button', { name: '重试发送这条消息' })
  await expect(retryButton).toBeVisible()
  expect(api.requests).toHaveLength(1)
  const first = api.requests[0]
  expect(first.mode).toBe('reflection')
  expect(first.clientMessageId).toBeTruthy()

  // 当前模式切回聊天：重试仍必须沿用这条失败消息自己的 mode。
  await chatButton.click()
  await expect(chatButton).toHaveAttribute('aria-pressed', 'true')
  await retryButton.click()
  await expect(page.getByText('记下了。', { exact: true })).toBeVisible()

  expect(api.requests).toHaveLength(2)
  expect(api.requests[1].clientMessageId).toBe(first.clientMessageId)
  expect(api.requests[1].mode).toBe('reflection')
  expect(api.requests[1].content).toBe('今天心里有点乱。')

  await expect(page.locator('.user-bubble')).toHaveCount(1)
  await expect(page.getByText('未发送', { exact: true })).toHaveCount(0)
  const card = page.locator('[data-block-type="record_card"]')
  await expect(card).toHaveCount(1)
  await expect(card.getByTestId('reflection-content')).toContainText('今天心里有点乱。')
  // 重试不会改动当前输入模式。
  await expect(chatButton).toHaveAttribute('aria-pressed', 'true')
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'false')
})

test('感想卡片保留编辑/撤销：正文回填到编辑面板，撤销后正文与已撤销状态仍在', async ({ page }) => {
  await setupReflectionApp(page)
  const text = '今天把心里的话写下来。\n第二行。'
  await modeButton(page, '感想').click()
  await send(page, text)

  const card = page.locator('[data-block-type="record_card"]')
  await expect(card.getByTestId('reflection-content')).toContainText('今天把心里的话写下来。')

  const fullRecord = {
    id: 'reflection-record-1',
    kind: 'reflection',
    title: firstLineTitle(text),
    tags: [],
    occurredOn: '2026-12-25',
    localTime: null,
    category: null,
    primaryValue: null,
    primaryUnit: null,
    data: { content: text },
    metrics: [],
    version: 1,
    status: 'active',
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
  }
  await page.route(/\/api\/v1\/records\/reflection-record-1$/, async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue()
      return
    }
    await fulfillJson(route, 200, {
      data: {
        record: fullRecord,
        kind: {
          code: 'reflection',
          name: '感想',
          schemaConfig: { fields: [{ key: 'content', type: 'text', label: '正文', required: true }] },
          statsConfig: null,
          isBuiltin: true,
        },
      },
    })
  })

  // 编辑：打开面板不报错，正文按记录 data.content 回填。
  await card.getByRole('button', { name: /修改记录：/ }).click()
  const editDialog = page.locator('[role="dialog"]').filter({ hasText: '修改记录' })
  await expect(editDialog).toBeVisible()
  await expect(editDialog.getByLabel('正文')).toHaveValue(text)
  await editDialog.getByRole('button', { name: '关闭修改面板' }).click()
  await expect(editDialog).toBeHidden()

  // 撤销：动作响应返回带 content 的规范卡片，正文不丢失。
  let voidBody: Record<string, unknown> | null = null
  await page.route('**/api/v1/assistant-actions', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    voidBody = (route.request().postDataJSON() ?? {}) as Record<string, unknown>
    await fulfillJson(route, 200, {
      data: {
        applied: true,
        message: '已撤销这条记录。',
        card: reflectionCard(text, {
          status: 'voided',
          version: 2,
          actions: [],
          updatedAt: new Date().toISOString(),
        }),
      },
    })
  })
  await card.getByRole('button', { name: /撤销记录：/ }).click()
  const undoDialog = page.getByTestId('undo-confirm-dialog')
  await expect(undoDialog).toBeVisible()
  await undoDialog.getByRole('button', { name: '撤销记录', exact: true }).click()
  await expect(undoDialog).toBeHidden()

  await expect(page.getByText('已撤销', { exact: true })).toBeVisible()
  await expect(card.getByTestId('reflection-content')).toContainText('今天把心里的话写下来。')
  await expect(card.getByRole('button', { name: /修改记录：/ })).toHaveCount(0)
  await expect(card.getByRole('button', { name: /撤销记录：/ })).toHaveCount(0)
  expect(voidBody).toMatchObject({ action: 'void_record', targetId: 'reflection-record-1', expectedVersion: 1 })
})

test('390px：模式选择器与长正文感想卡片不横向溢出', async ({ browser }) => {
  const context = await browser.newContext({
    serviceWorkers: 'block',
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    locale: 'zh-CN',
  })
  const page = await context.newPage()
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await setupReflectionApp(page)

  const reflectionButton = modeButton(page, '感想')
  await reflectionButton.click()
  await expect(reflectionButton).toHaveAttribute('aria-pressed', 'true')

  const longContent = `今天把一直拖着的事做完了。${'心里很安静。'.repeat(30)}\nhttps://example.com/${'a'.repeat(160)}\n最后一句。`
  await send(page, longContent)
  const card = page.locator('[data-block-type="record_card"] article')
  await expect(card).toBeVisible()
  await expect(card.getByRole('heading', { name: firstLineTitle(longContent) })).toBeVisible()
  const note = card.getByTestId('reflection-content')
  await expect(note).toBeVisible()
  await expect(note).toContainText('最后一句。')

  // 文档级无横向滚动。
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1)

  const layout = await page.evaluate(() => {
    const rectOf = (element: Element) => {
      const rect = element.getBoundingClientRect()
      return {
        left: rect.left,
        right: rect.right,
        width: rect.width,
        scrollWidth: element.scrollWidth,
        clientWidth: element.clientWidth,
      }
    }
    const cardElement = document.querySelector('[data-block-type="record_card"] article')
    const noteElement = document.querySelector('[data-testid="reflection-content"]')
    const modeGroup = document.querySelector('[role="group"][aria-label="输入模式"]')
    const textbox = document.querySelector('textarea[aria-label="给一寸发消息"]')
    if (!cardElement || !noteElement || !modeGroup || !textbox) return null
    return {
      viewport: window.innerWidth,
      card: rectOf(cardElement),
      note: rectOf(noteElement),
      modeGroup: rectOf(modeGroup),
      textbox: rectOf(textbox),
      modeButtons: Array.from(modeGroup.querySelectorAll('button')).map((button) => ({
        ...rectOf(button),
        pressed: button.getAttribute('aria-pressed'),
        label: button.textContent ?? '',
      })),
    }
  })
  expect(layout).not.toBeNull()
  if (layout) {
    expect(layout.card.left).toBeGreaterThanOrEqual(0)
    expect(layout.card.right).toBeLessThanOrEqual(391)
    expect(layout.card.scrollWidth - layout.card.clientWidth).toBeLessThanOrEqual(1)
    expect(layout.note.left).toBeGreaterThanOrEqual(layout.card.left - 1)
    expect(layout.note.right).toBeLessThanOrEqual(layout.card.right + 1)
    expect(layout.note.scrollWidth - layout.note.clientWidth).toBeLessThanOrEqual(1)
    expect(layout.modeGroup.left).toBeGreaterThanOrEqual(0)
    expect(layout.modeGroup.right).toBeLessThanOrEqual(391)
    expect(layout.modeButtons).toHaveLength(2)
    for (const button of layout.modeButtons) {
      expect(button.left).toBeGreaterThanOrEqual(0)
      expect(button.right).toBeLessThanOrEqual(391)
      expect(button.width).toBeGreaterThan(30)
      expect(button.label.length).toBeGreaterThan(0)
    }
    expect(layout.modeButtons.filter((button) => button.pressed === 'true')).toHaveLength(1)
    expect(layout.textbox.right).toBeLessThanOrEqual(layout.viewport)
  }

  // 发送后模式选择器仍可见（sticky），输入区未被挤出屏幕。
  await expect(reflectionButton).toBeVisible()
  await expect(page.getByRole('textbox', { name: '给一寸发消息' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1)
  expect(errors).toEqual([])
  await context.close()
})
