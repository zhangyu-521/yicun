import { expect, test, type Page } from '@playwright/test'

/**
 * 目标 v1.1 真实本地后端 E2E（需要 127.0.0.1:8001，本地 MySQL；与 app.spec.ts 相同约定）。
 * 覆盖：新建量化目标、暂停/继续、编辑标题与目标值、里程碑勾选、单位不兼容 400。
 */

function uniqueUsername() {
  return `goals_${Date.now().toString(36)}${Math.floor(Math.random() * 1000)}`
}

async function registerThroughUi(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: '登录 / 注册' }).click()
  const dialog = page.locator('[role="dialog"]')
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '去注册' }).click()
  await dialog.getByPlaceholder('希望一寸怎么称呼你').fill('目标验收')
  await dialog.getByPlaceholder('3～32 位字母、数字或下划线').fill(uniqueUsername())
  await dialog.getByPlaceholder('至少 8 位').fill('Test123456')
  await dialog.getByRole('button', { name: '注册并开始记录' }).click()
  await expect(dialog).toBeHidden({ timeout: 15_000 })
  await expect(page.getByRole('button', { name: '退出' })).toBeVisible()
}

async function openGoals(page: Page) {
  await page.getByTestId('goals-trigger').click()
  const sheet = page.getByTestId('goals-sheet')
  await expect(sheet).toBeVisible()
  await expect(page.getByTestId('goals-loading')).toHaveCount(0, { timeout: 15_000 })
  return sheet
}

function goalItem(page: Page, title: string) {
  return page.locator('[data-testid="goal-item"]').filter({ hasText: title })
}

async function createCountGoal(page: Page, title: string) {
  await page.getByTestId('goal-new').click()
  await page.getByTestId('goal-form-title').fill(title)
  await page.getByTestId('goal-form-type-metric').check({ force: true })
  await page.getByTestId('goal-form-kind').selectOption('exercise')
  await page.getByTestId('goal-form-aggregation').selectOption('count')
  await page.getByTestId('goal-form-comparator').selectOption('gte')
  await page.getByTestId('goal-form-target').fill('3')
  await page.getByTestId('goal-form-unit').fill('次')
  await page.getByTestId('goal-form-recurrence').selectOption('weekly')
  await page.getByTestId('goal-form-submit').click()
  await expect(page.getByTestId('goal-form')).toHaveCount(0, { timeout: 15_000 })
  await expect(goalItem(page, title)).toBeVisible()
}

function jsonRoute(body: unknown, status = 200) {
  return {
    status,
    contentType: 'application/json; charset=utf-8',
    body: JSON.stringify(body),
  }
}

test('目标 v1.1：新建每周锻炼 3 次、暂停/继续、编辑标题与目标值', async ({ page }) => {
  await registerThroughUi(page)
  await openGoals(page)

  await page.getByTestId('goal-new').click()
  await expect(page.getByTestId('goal-form')).toBeVisible()
  await page.getByTestId('goal-form-title').fill('每周锻炼 3 次')
  await page.getByTestId('goal-form-type-metric').check({ force: true })
  await page.getByTestId('goal-form-kind').selectOption('exercise')
  await page.getByTestId('goal-form-aggregation').selectOption('count')
  await page.getByTestId('goal-form-comparator').selectOption('gte')
  await page.getByTestId('goal-form-target').fill('3')
  await page.getByTestId('goal-form-unit').fill('次')
  await page.getByTestId('goal-form-recurrence').selectOption('weekly')
  await page.getByTestId('goal-form-submit').click()

  await expect(page.getByTestId('goal-form')).toHaveCount(0, { timeout: 15_000 })
  const item = goalItem(page, '每周锻炼 3 次')
  await expect(item).toBeVisible()
  await expect(item).toContainText('进行中')

  // 暂停 → 已暂停 → 继续
  await item.getByRole('button', { name: '暂停目标：每周锻炼 3 次' }).click()
  await expect(goalItem(page, '每周锻炼 3 次')).toContainText('已暂停')
  await goalItem(page, '每周锻炼 3 次').getByRole('button', { name: '继续目标：每周锻炼 3 次' }).click()
  await expect(goalItem(page, '每周锻炼 3 次')).toContainText('进行中')

  // 编辑标题与目标值
  await goalItem(page, '每周锻炼 3 次').getByRole('button', { name: '编辑目标：每周锻炼 3 次' }).click()
  await expect(page.getByTestId('goal-form')).toBeVisible()
  await expect(page.getByTestId('goal-form-title')).toHaveValue('每周锻炼 3 次')
  await page.getByTestId('goal-form-title').fill('每周锻炼 4 次')
  await page.getByTestId('goal-form-target').fill('4')
  await page.getByTestId('goal-form-submit').click()
  await expect(page.getByTestId('goal-form')).toHaveCount(0, { timeout: 15_000 })
  await expect(goalItem(page, '每周锻炼 4 次')).toBeVisible()
})

test('目标 v1.1：里程碑目标新建并勾选，进度自动更新', async ({ page }) => {
  await registerThroughUi(page)
  await openGoals(page)

  await page.getByTestId('goal-new').click()
  await expect(page.getByTestId('goal-form')).toBeVisible()
  await page.getByTestId('goal-form-title').fill('学做 AI 视频各种风格')
  await page.getByTestId('goal-form-type-milestones').check({ force: true })
  await page.getByTestId('goal-form-milestone-0').fill('试写实风格')
  await page.getByTestId('goal-form-add-milestone').click()
  await page.getByTestId('goal-form-milestone-1').fill('试动画风格')
  await page.getByTestId('goal-form-submit').click()

  await expect(page.getByTestId('goal-form')).toHaveCount(0, { timeout: 15_000 })
  const item = goalItem(page, '学做 AI 视频各种风格')
  await expect(item).toBeVisible()
  const boxes = item.getByRole('checkbox')
  await expect(boxes).toHaveCount(2)
  await expect(item).toContainText('0 / 2 项')

  await boxes.first().check()
  await expect(boxes.first()).toBeChecked()
  await expect(item).toContainText('1 / 2 项')
})

test('目标 v1.1：sum 单位与种类不兼容时显示后端 400 字段错误，不关闭表单', async ({ page }) => {
  await registerThroughUi(page)
  await openGoals(page)

  await page.getByTestId('goal-new').click()
  await page.getByTestId('goal-form-title').fill('错误的单位目标')
  await page.getByTestId('goal-form-type-metric').check({ force: true })
  await page.getByTestId('goal-form-kind').selectOption('exercise')
  await page.getByTestId('goal-form-aggregation').selectOption('sum')
  await page.getByTestId('goal-form-target').fill('10')
  await page.getByTestId('goal-form-unit').fill('元')
  await page.getByTestId('goal-form-submit').click()

  await expect(page.getByTestId('goal-form-error')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByTestId('goal-form')).toBeVisible()
  await expect(page.getByTestId('goal-form-error')).toContainText(/单位|unit/i)
})

test('目标 v1.1：编辑遇到 409 后刷新版本并自动重试成功', async ({ page }) => {
  await registerThroughUi(page)
  await openGoals(page)
  await createCountGoal(page, '冲突目标')

  await goalItem(page, '冲突目标').getByRole('button', { name: '编辑目标：冲突目标' }).click()
  await expect(page.getByTestId('goal-form')).toBeVisible()
  await page.getByTestId('goal-form-title').fill('冲突目标已更新')

  let firstPatch = true
  await page.route('**/api/v1/goals/*', async (route) => {
    if (route.request().method() === 'PATCH' && firstPatch) {
      firstPatch = false
      await route.fulfill(jsonRoute({ error: { code: 'GOAL_VERSION_CONFLICT', message: '目标已被修改，请刷新后重试。', fields: {} } }, 409))
      return
    }
    await route.continue()
  })

  await page.getByTestId('goal-form-submit').click()
  await expect(page.getByTestId('goal-form-error')).toBeVisible()
  const refresh = page.getByTestId('goal-form-refresh')
  await expect(refresh).toBeVisible()
  await refresh.click()
  await expect(page.getByTestId('goal-form')).toHaveCount(0, { timeout: 15_000 })
  await expect(goalItem(page, '冲突目标已更新')).toBeVisible()
})

test('目标 v1.1：里程碑勾选 PATCH 失败会回滚 checkbox 并显示错误', async ({ page }) => {
  await registerThroughUi(page)
  await openGoals(page)

  await page.getByTestId('goal-new').click()
  await page.getByTestId('goal-form-title').fill('里程碑回滚测试')
  await page.getByTestId('goal-form-type-milestones').check({ force: true })
  await page.getByTestId('goal-form-milestone-0').fill('第一步')
  await page.getByTestId('goal-form-add-milestone').click()
  await page.getByTestId('goal-form-milestone-1').fill('第二步')
  await page.getByTestId('goal-form-submit').click()
  await expect(page.getByTestId('goal-form')).toHaveCount(0, { timeout: 15_000 })

  const item = goalItem(page, '里程碑回滚测试')
  const box = item.getByRole('checkbox').first()
  await expect(box).not.toBeChecked()

  let firstPatch = true
  await page.route('**/api/v1/goals/*', async (route) => {
    if (route.request().method() === 'PATCH' && firstPatch) {
      firstPatch = false
      await route.fulfill(jsonRoute({ error: { code: 'INTERNAL_ERROR', message: '服务器暂时没有保存成功。', fields: {} } }, 500))
      return
    }
    await route.continue()
  })

  await box.check()
  await expect(page.getByTestId('goals-action-error')).toBeVisible()
  await expect(item.getByRole('checkbox').first()).not.toBeChecked()
  await expect(item).toContainText('0 / 2 项')
})

test('目标 v1.1：取消与 Esc 不保存，焦点回到新建入口', async ({ page }) => {
  await registerThroughUi(page)
  const sheet = await openGoals(page)

  await page.getByTestId('goal-new').click()
  await page.getByTestId('goal-form-title').fill('不应保存的目标')
  await page.getByTestId('goal-form-cancel').click()
  await expect(page.getByTestId('goal-form')).toHaveCount(0)
  await expect(page.getByTestId('goal-new')).toBeFocused()
  await expect(sheet).toContainText('暂无目标')

  await page.getByTestId('goal-new').click()
  await page.getByTestId('goal-form-title').fill('Esc 不应保存')
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('goal-form')).toHaveCount(0)
  await expect(sheet).toBeVisible()
  await expect(page.getByTestId('goal-new')).toBeFocused()
  await expect(sheet).toContainText('暂无目标')
})

test('目标 v1.1：提交中禁用表单，完成后新建方向性目标', async ({ page }) => {
  await registerThroughUi(page)
  await openGoals(page)

  await page.getByTestId('goal-new').click()
  await page.getByTestId('goal-form-title').fill('做出自己的产品')
  await page.getByTestId('goal-form-type-open').check({ force: true })

  let release: () => void = () => undefined
  const gate = new Promise<void>((resolve) => { release = resolve })
  await page.route('**/api/v1/goals', async (route) => {
    if (route.request().method() === 'POST') {
      await gate
    }
    await route.continue()
  })
  await page.getByTestId('goal-form-submit').click()
  await expect(page.getByTestId('goal-form-submit')).toBeDisabled()
  await expect(page.getByTestId('goal-form-submit')).toContainText('正在保存')
  await expect(page.getByTestId('goal-form-cancel')).toBeDisabled()
  release()
  await expect(page.getByTestId('goal-form')).toHaveCount(0, { timeout: 15_000 })
  await expect(goalItem(page, '做出自己的产品')).toBeVisible()
})

test('目标 v1.1：390px 手机新建目标表单不横向溢出', async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, locale: 'zh-CN' })
  const page = await context.newPage()
  await page.goto('/')
  await page.getByRole('button', { name: '登录 / 注册' }).click()
  const dialog = page.locator('[role="dialog"]')
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '去注册' }).click()
  await dialog.getByPlaceholder('希望一寸怎么称呼你').fill('目标手机验收')
  await dialog.getByPlaceholder('3～32 位字母、数字或下划线').fill(uniqueUsername())
  await dialog.getByPlaceholder('至少 8 位').fill('Test123456')
  await dialog.getByRole('button', { name: '注册并开始记录' }).click()
  await expect(dialog).toBeHidden({ timeout: 15_000 })
  await page.getByTestId('mobile-menu-trigger').click()
  await page.getByTestId('mobile-menu-goals').click()
  await expect(page.getByTestId('goals-sheet')).toBeVisible()
  await page.getByTestId('goal-new').click()
  await expect(page.getByTestId('goal-form')).toBeVisible()
  await page.waitForTimeout(650)
  const overflow = await page.evaluate(() => {
    const form = document.querySelector('[data-testid="goal-form"]')
    const scroll = form?.closest('.chat-scroll')
    return {
      doc: document.documentElement.scrollWidth - window.innerWidth,
      form: form ? form.scrollWidth - form.clientWidth : 999,
      scroll: scroll ? scroll.scrollWidth - scroll.clientWidth : 0,
    }
  })
  expect(overflow.doc).toBeLessThanOrEqual(1)
  expect(overflow.form).toBeLessThanOrEqual(1)
  expect(overflow.scroll).toBeLessThanOrEqual(1)
  await context.close()
})
