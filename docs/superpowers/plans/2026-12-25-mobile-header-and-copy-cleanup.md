# 移动端头部减负与文案清理 Implementation Plan

**Goal:** 手机顶部只留品牌 + 单一菜单按钮；回顾模块去解释性小字/英文装饰；桌面端不变。

**Design spec:** `docs/superpowers/specs/2026-12-25-mobile-header-and-copy-cleanup-design.md`

## 文件范围（仅 `app/**` + docs）

- Create `app/src/components/chat/MobileMenuSheet.tsx`：移动端底部菜单。
- Modify `app/src/components/chat/ChatApp.tsx`：
  - 新增 `menuOpen` 状态与 `menuTriggerRef`；
  - 手机 `<sm` 只渲染 `mobile-menu-trigger`；`≥sm` 原桌面控件包在 `hidden sm:flex`；
  - `openWeekly` 同时关菜单；抽 `openNotifications` 复用于铃铛与菜单；`handleLogout` 从菜单调用；
  - `WeeklyReviewSheet` 的 `onRestoreFocus` 按 `matchMedia('(min-width:640px)')` 回焦桌面回顾按钮或手机菜单按钮；
  - 挂载 `MobileMenuSheet`。
- Modify `app/src/components/chat/WeeklyReviewBanner.tsx`：删英文 eyebrow/周序号/文字 CTA，改圆形箭头。
- Modify `app/src/components/chat/WeeklyReviewSheet.tsx`：按 spec §3.2 删除解释小字/英文/编号/印章/页脚/安慰句，保留数据与操作；`SheetDescription` 改 sr-only。
- Modify `app/src/index.css`：菜单底部 Sheet 纸感样式（少量）、圆形箭头/必要样式；移除仅被删除文案使用的样式（不强制）。
- Modify `app/tests/weekly-review.spec.ts`：更新文案断言、390 选择器、新增移动端菜单用例。
- Modify `app/tests/push.spec.ts`：`openSheet` 适配 390 菜单。
- Modify `app/tests/app.spec.ts`：如移动端测试受影响则适配。
- Docs：验收记录、交接文档、截图。

## 验收要点

1. 390px 登录后页头 `header` 内可见控件仅：品牌「一寸」+ `mobile-menu-trigger`；`weekly-review-trigger`/铃铛/用户名/退出在手机不可见（仍可存在于 DOM 的 `sm:flex` 桌面容器内但不可见/不可聚焦）。
2. 打开菜单：显示 displayName、@username、回顾、通知、退出登录；无解释小字/英文；回顾未读/通知未读数正确；点击回顾/通知/退出行为正确。
3. 菜单按钮 aria-label 含未读状态；未读小圆点 `aria-hidden`；键盘可达；菜单关闭焦点回菜单按钮（至少 Esc/关闭按钮）。
4. 桌面 1440：现有 4 个控件可见可点，原测试通过。
5. 回顾 Banner/Sheet 不再出现已删文案；数据/操作/错误/空/加载状态仍可用；无横向溢出。
6. `npm run lint`、`npm run build`、`npx playwright test` 全量、后端 pytest 225 passed。
