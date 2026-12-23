import { expect, test, type Page } from '@playwright/test'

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
  await expect(page.getByRole('button', { name: '退出' })).toBeVisible()
}

async function send(page: Page, text: string) {
  const box = page.getByRole('textbox', { name: '给一寸发消息' })
  await expect(box).toBeEnabled({ timeout: 30_000 })
  await box.fill(text)
  await box.press('Enter')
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
