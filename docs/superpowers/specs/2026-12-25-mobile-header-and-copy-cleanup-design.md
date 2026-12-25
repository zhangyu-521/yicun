# 一寸 · 移动端头部减负与文案清理设计

> 日期：2026-12-25
> 用户确认：移动端按方案 A 收敛为单一菜单入口；同时去掉解释性小字和装饰性英文，尤其是「周末回顾」模块。
> 范围：前端 `app/**` 与对应测试/文档；不改后端统计、接口、数据库、通知/Web Push 逻辑。

## 1. 目标

- 手机顶部不再同时挤着「回顾、通知、用户名、退出登录」，只保留**品牌 + 一个菜单按钮**。
- 回顾模块去掉解释性文案、英文装饰小字、编号、页脚、安慰句；只保留数据名、数字、日期、必要状态和操作。
- 桌面端（≥640px）保持现有顶部快捷入口不变；移动端（<640px）使用新菜单。

## 2. 移动端头部与菜单

- 断点：Tailwind `sm`（640px）。
- `<640px` 登录后页头：左侧品牌「一寸」；右侧**唯一**圆形菜单按钮（`data-testid="mobile-menu-trigger"`，图标 `UserRound`）。
  - 有未读回顾或未读通知时按钮显示一个小圆点（`data-testid="mobile-menu-unread-dot"`）。
  - `aria-label`：有未读时「打开菜单，有未读内容」，否则「打开菜单」。
- `≥640px` 保留现有桌面控件：`weekly-review-trigger`、通知铃铛、用户名、退出按钮，不改行为。
- 新组件 `app/src/components/chat/MobileMenuSheet.tsx`：底部 Sheet（`side="bottom"`），纸感风格，仅移动端菜单按钮打开。
  - 顶部：头像圆章 + `SheetTitle` = displayName + `@username`；右上关闭按钮 `aria-label="关闭菜单"`；`SheetDescription` 用 `sr-only`（如「菜单」），无可见解释文字。
  - 菜单项（大号、易点、无说明小字）：
    - `data-testid="mobile-menu-weekly"`：图标 +「回顾」+ 未读时小圆点/「新」标记。
    - `data-testid="mobile-menu-notifications"`：图标 +「通知」+ 未读数徽标（>99 显示 99+）。
    - 分隔线。
    - `data-testid="mobile-menu-logout"`：图标 +「退出登录」，危险色；`loggingOut` 时禁用。
  - 点「回顾」：关闭菜单并打开 `WeeklyReviewSheet`（复用 `openWeekly`，内部会刷新并标记已读）。
  - 点「通知」：关闭菜单并打开 `NotificationSheet`（复用通知刷新/push 刷新逻辑）。
  - 点「退出登录」：关闭菜单并调用现有 `handleLogout`。
  - 菜单打开时点击遮罩/Esc/关闭按钮关闭；不新增解释文案。
- 焦点回退：`WeeklyReviewSheet` 关闭时，≥640px 回焦 `weekly-review-trigger`，<640px 回焦 `mobile-menu-trigger`。其他 Sheet 沿用 Radix 默认。
- 互斥：菜单、通知面板、回顾面板、聊天编辑/撤销弹窗不同时打开（沿用现有状态互斥，菜单动作先关菜单）。

## 3. 文案清理（仅可见文字；sr-only 可保留必要语义）

### 3.1 `WeeklyReviewBanner.tsx`

删除：`Weekly Review` 英文 eyebrow、周序号/年份小字（`2026 · W51`）、文字 CTA「翻开回顾 →」。
保留：「上周回顾」标题、日期范围、摘要、支出/锻炼/睡眠关键数字。
CTA 改为：圆形箭头图标（无文字，`aria-hidden`，整卡仍是单一 `<button>`，aria-label 保留完整描述）。

### 3.2 `WeeklyReviewSheet.tsx`

删除：
- 头部 `Weekly Review` eyebrow、`SheetDescription` 可见文案「每一周，都值得被轻轻翻过。」（改为 sr-only「每周回顾」）。
- 封面 `Weekly Review · 上周/往期`、`上周 · 2026 年` / `往期周记 · 2026 年`、`Week / 周序号 / 周记` 印章装饰。
- 指标标签里的 `01`、`02`、`Expense`、`Exercise`、`Sleep`、`Work Log`、`Also Noted`。
- 次级区标题「还有这些」与 `In the Margins`（直接展示数据行，保留分隔线）。
- `Seven Days`、`Earlier Weeks`、`Weekly Review` 等英文小字。
- 七日足迹说明整段：「从周一到周日，每天记下的条数；有支出的日子，脚下会标上金额。」
- 页脚「一周一周，轻轻记下」整块。
- 错误页安慰句「回顾读不出来时，聊天和记录都不受影响。」
- 空状态「这一页，先留白」和长句「上周还没有记录，本周记下的第一笔，下周会出现在这里。」→ 只留一行「上周没有记录」。
- 往期空文案「更早的周记，会在这里慢慢叠起来。」→ 改为「暂无往期」。
- 已读失败提示「已读状态暂时没有同步成功，回顾内容不受影响。」→「已读状态未同步」；保留「再试一次」。

保留（数据/必要状态/操作）：
- 标题「回顾」、日期范围、摘要、`支出`、`锻炼`、`睡眠`、`工作日志`、`其它`。
- 数值、单位、笔数/次数/晚数、事项数、中性环比、七日足迹标题/柱图/每日 aria-label/「共 N 条记录」。
- 「往期回顾」标题、日期范围与摘要、正在看标记、返回当前按钮、重试/刷新/关闭按钮。
- 加载骨架（`sr-only` 状态文案可保留）；错误标题「回顾暂时没有加载出来」、具体错误信息、重试按钮。

### 3.3 新菜单

只使用：用户名、@username、回顾、通知、退出登录、未读数字/点、关闭按钮；不添加副标题、说明句、英文小字。

## 4. 测试与验证

- 更新 `app/tests/weekly-review.spec.ts`：
  - 删除/调整对已删文案的断言（`翻开回顾`、`每一周…`、`这一页，先留白`、旧空状态长句、旧往期空句、SheetDescription 可见文案等）。
  - 390px 用例改为量 `mobile-menu-trigger`，并断言桌面控件在手机隐藏、页头只有品牌 + 菜单。
  - 新增移动端菜单用例：打开菜单看到用户名/回顾/通知/退出；点回顾打开回顾面板并标记已读；点通知打开通知面板；退出登录回未登录态；菜单未读点与 aria-label；菜单关闭焦点/不溢出。
  - 桌面用例保持现有 `weekly-review-trigger`、通知铃铛、退出登录可用。
- 更新 `app/tests/push.spec.ts` 的 `openSheet`：在 390px 下先开移动端菜单再点「通知」，桌面仍直接点铃铛；既有 15 条断言不变。
- `app/tests/app.spec.ts` 移动端用例应继续通过（如有依赖顶部用户名/退出的断言则同步适配）。
- 验证：`npm run lint`、`npm run build`；`npx playwright test` 全量（需本地后端 `LLM_PROVIDER=rule` 跑 app.spec）；后端全量 pytest 不受影响仍应 225 passed。
- 重新生成桌面/移动端截图并转 WebP；更新验收文档与交接文档；提交推送。

## 5. 非目标

- 不改桌面端信息架构（仅复用现有控件）。
- 不改通知/回顾的后端逻辑、统计口径、数据库、Web Push。
- 不清洗与本次无关的聊天/登录/通知历史文案（本次只清回顾模块与新菜单；其他界面如后续需要可另做一轮）。
