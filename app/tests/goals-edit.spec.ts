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
