# 一寸 · 周末回顾（站内周报）设计

> 日期：2026-12-24
> 状态：需求已与用户确认，剩余取舍由实现方按本文决定（用户：「你自己定吧」）。
> 范围：站内「周末回顾」。**不改动现有通知 / Web Push / worker 行为**。

## 1. 背景与目标

Chrome PWA 的 Web Push 依赖 Google FCM，当前网络不可达；Edge/WNS 只是可选绕行，不能作为产品前提。用户确认：

- 通知这条路先不走，**Web Push 代码与入口保留**；
- 周末回顾改为「反向反馈」：不靠推送去找用户，而是**用户打开 App 时，回顾主动出现在眼前**；
- 呈现方式选 **A：聊天页顶部回顾卡片 + 独立回顾面板**。

目标：每周一（用户本地时区）起，打开「一寸」第一眼能看到刚结束的上一周（周一至周日）的回顾：花了多少钱、锻炼几次多少分钟，以及睡眠、工作日志、其它记录的补充信息。全站内可达，不依赖任何系统通知权限。

## 2. 用户可见行为

### 2.1 时间口径

- 「一周」= 用户本地时区的 **周一到周日**（ISO 周）。时区取 `UserSetting.timezone`，默认 `Asia/Shanghai`。
- 任一时刻的「当前回顾」= **最近一个已经结束的完整自然周**：
  - 周一 00:00（本地）起，切到刚结束的上一周；
  - 周二至周日打开，看到的仍是同一个「上周回顾」，直到下周一才换新。
- 不新增定时任务：回顾由读取时**即时计算**（derived view）。周一零点后首次读取自然就是新一周的回顾；记录被修改/作废后，回顾数字随之更新，不保留会过期的快照。
- 某周没有任何 `active` 记录 → 该周不产生回顾（`current` 返回 `null`，历史列表不包含该周）。不推空周报。

### 2.2 顶部回顾卡片（Banner）

- 位置：聊天页 `<header>` 之下、消息滚动区之上，**打开 App 即可见**，不依赖滚动到底部。
- 显示条件：存在当前回顾，且本周回顾 **尚未查看**（`seenAt == null`）。
- 内容：小标题「上周回顾」、日期范围（如 `12.14 – 12.20`）、一句总结、关键数字（支出总额、锻炼次数/分钟；有睡眠时可带平均睡眠）、主按钮「翻开回顾 →」。
- 整张卡片是**单一可交互元素**（整卡 `<button>`，内部「翻开回顾 →」只是样式 `<span>`，不得 button 套 button）→ 打开独立回顾面板；**打开面板即调用 `POST .../seen` 标记已读**（幂等）。
- 已读后 Banner 收起，不常驻占用聊天空间。

### 2.3 顶部「回顾」入口

- 登录后页头新增一个「回顾」图标按钮（与通知铃铛并列，独立未读提示点）。
- 当前回顾未读时显示小圆点（用叶绿色系，避免与通知的陶土红未读数混淆）；未读点 `aria-hidden`，按钮 `aria-label` 必须包含未读状态（如「回顾，有未读的上周回顾」），不能只靠颜色表达。
- 任何时候点击都能打开独立回顾面板；无回顾时面板显示温和空状态。
- 未读态仅针对「当前回顾」；历史周报不显示未读红点。

### 2.4 独立回顾面板（Sheet）

- 复用现有 `ui/sheet` 右侧抽屉模式（与 NotificationSheet 一致），移动端全宽可滚动。
- 面板标题「回顾」，副标题「每一周，都值得被轻轻翻过。」（可微调文案，保持克制）。
- 当前回顾详情：
  - 日期范围 + 一句总结；
  - **固定展示**：支出、锻炼两张主统计；
  - **有数据才展示**：睡眠、工作日志、其它种类；
  - 与上一周对比（仅当上一周该指标有数据时显示中性趋势，如「比前一周少 ¥42.00」；不评判好坏、不制造焦虑）；
  - 「七日足迹」：周一至周日 7 个小柱/点，展示每日记录条数（有支出时可用花费作辅助说明），作为有呼吸感的视觉节奏，不喧宾夺主。
- 往期回顾：列出最近最多 12 个有记录的周（**不含当前回顾周**），显示日期范围与一句摘要；点击切换到该周详情；可返回当前回顾。接口列表包含当前周，前端按 `weekStart` 过滤；为拿满 12 条往期请求 `limit=13`。
- 状态：加载骨架、错误 + 重试、空状态（「上周还没有记录，本周记下的第一笔，下周会出现在这里。」）。**空状态只替换「当前回顾」区；若往期列表非空仍照常展示并可切换。**
- 无障碍：SheetTitle/SheetDescription、按钮 aria-label、键盘可达、`prefers-reduced-motion` 下关闭入场动效；390px 宽度无横向溢出。七日足迹用 `<ol>`/列表语义，每日条目有 `aria-label`（日期、记录数、支出），不能只靠柱高/颜色。从 Banner 打开后 Banner 卸载，关闭 Sheet 时焦点应回退到页头「回顾」按钮（不能丢到 body）。

### 2.5 样式方向

沿用现有「纸感米白 + 森林绿 + 宋体标题」设计语言，不引入新的视觉体系：

- 像一页从周记本上裁下来的纸：细线、留白、轻微纸张纹理/渐变，避免通用仪表盘卡片堆砌；
- 数字用有分量的衬线大字号（`font-display` / `tabular-nums`），小标签用字距拉开的英文小字（如 `WEEKLY REVIEW`）作点缀；
- 主色只用现有 CSS 变量（`--leaf-*`、`--paper-*`、`--ink-*`、`--clay-*`），可少量新增 `--weekly-*` 语义变量；
- 入场轻动效（卡片浮起、柱条生长），尊重 reduced motion；桌面与 390px 手机都精致。

## 3. 统计口径

只统计当前用户的 `status = 'active'` 记录，按 `occurred_on`（用户本地日历日）落在 `[weekStart, weekEnd]`。作废记录不计；其它用户不计。

| 板块 | 口径 |
| --- | --- |
| 支出 `expense` | `kind='expense'` 的记录：`count` = 记录条数；`total` = 非空 `primary_value` 求和，`currency='CNY'`。**始终返回**，无记录时为 `count=0,total="0.00"`。 |
| 锻炼 `exercise` | `kind='exercise'`：`count` = 记录条数；`minutes` = 非空主值按种类配置 `stats_config.unitConversions` 换算到分钟求和（`minute` 系数 1，`hour→minute` 取配置系数 60）。**始终返回**，无记录时为 `count=0,minutes="0"`。 |
| 睡眠 `sleep` | `kind='sleep'` 且主值非空：`nights` = 有数值的记录数；`averageHours` = 主值换算为小时后的平均值（四舍五入 1 位小数）。`hour` 原值；`minute` 优先读 `stats_config.unitConversions`，睡眠种子目前无该配置则按 `/60` 换算。无记录/无数值时为 `null`。 |
| 工作日志 `workLog` | `kind='work_log'`：`entries` = 记录条数；`tasks` = 各记录 `data.tasks` 中非空字符串项的总数。无记录时为 `null`。 |
| 其它种类 `otherKinds` | 除 `expense/exercise/sleep/work_log` 外的 active 记录，按 `kind` 分组计数；`name` 取 `record_kinds.name`，查不到（未知种类）用原始 `kind` 兜底。按数量降序、名称升序；无则 `[]`。 |
| 对比 `previous` | **仅支出、锻炼、睡眠三个板块**额外计算前一周（`weekStart-7` 至 `weekStart-1`）同口径数据；上一周支出 `count>0`、锻炼 `count>0`、睡眠 `nights>0` 才返回对象，否则 `null`；允许当前周该板块为 0 而上一周有数据时 `previous` 非空。支出：`{total,count}`；锻炼：`{count,minutes}`；睡眠：`{nights,averageHours}`。`workLog`/`otherKinds` 不返回 `previous`。 |
| 每日 `daily` | 周一至周日 7 条：`{date, records, expenseTotal}`；`records` = 当日全部 active 记录数；`expenseTotal` = 当日支出求和（无则 `"0.00"`）。 |
| `summary` | 服务端确定性生成的中文一句话，**周次中性**（当前周与历史周共用），如「这一周你花了 ¥356.00，锻炼了 3 次、共 128 分钟。」；只提及有数据的板块，不调用 LLM。分句顺序：支出→锻炼→睡眠→工作日志→其它。规则：支出仅 `total>0` 时提「花了 ¥…」；锻炼 `count>0` 时提「锻炼了 N 次」，`minutes>0` 才追加「、共 X 分钟」；睡眠有数值时提「睡了 N 晚、平均 X 小时」；工作日志 `entries>0` 时提「写了 N 条工作日志、记下 M 项任务」；其它种类逐项「名称 N 条」。全部零值但有记录时兜底「这一周你记下了 N 条记录。」，不得为空句。 |

数值一律十进制字符串（沿用项目 Decimal 约定）；金额 `format_money` 保留 2 位小数；分钟/小时去掉无意义尾零（`128`、`90.5`、`7.2`）。`summary` 与前端展示使用中文全角标点。未知/无配置换算的单位：记录仍计入 `count`，数值跳过、不伪造分钟/小时。周归属以写入记录时生成的 `occurred_on`（用户本地日历日）为准；当前 `UserSetting.timezone` 只用于求「最近已结束周」和返回 `timezone`，不按当前时区重算历史 `occurred_at`。

## 4. API 契约

所有接口要求 `Authorization: Bearer <JWT>`，用户只取自 Token；成功 `{"data": ...}`，失败沿用统一 `{"error": {"code","message","fields"}}`。

### `GET /api/v1/weekly-reviews/current`

```json
{"data": {"review": {
  "weekStart": "2026-12-14",
  "weekEnd": "2026-12-20",
  "timezone": "Asia/Shanghai",
  "summary": "这一周你花了 ¥356.00，锻炼了 3 次、共 128 分钟。",
  "expense": {"total": "356.00", "currency": "CNY", "count": 8,
              "previous": {"total": "320.00", "count": 6}},
  "exercise": {"count": 3, "minutes": "128",
               "previous": {"count": 2, "minutes": "100"}},
  "sleep": {"nights": 6, "averageHours": "7.2",
            "previous": {"nights": 5, "averageHours": "6.8"}},
  "workLog": {"entries": 2, "tasks": 7},
  "otherKinds": [{"kind": "reading", "name": "阅读", "count": 2}],
  "daily": [{"date": "2026-12-14", "records": 2, "expenseTotal": "35.00"}],
  "seenAt": null
}}}
```

- 当前回顾没有数据时：`{"data": {"review": null}}`（HTTP 200）。
- `seenAt` 为 UTC ISO `Z` 毫秒字符串或 `null`；`daily` 固定 7 条（示例为缩写）。

### `GET /api/v1/weekly-reviews?limit=12`

- `limit` 默认 12，范围 1..52。
- 返回最近 `limit` 个**有 active 记录**的周（从最近已结束的周向前找，跳过空周，直到凑满 `limit` 条或没有更早记录），新→旧：`{"data": {"reviews": [review, ...]}}`。
- **列表包含最近已结束的当前回顾周**（若其有数据）；前端展示「往期」时按 `weekStart` 排除当前周，并请求 `limit=13` 以拿到最多 12 条往期。
- 每项结构同 `review`；历史周的 `seenAt` 可为 `null`（未点开过），前端仅对当前周显示未读，历史周 `seenAt=null` 不显示未读点。

### `POST /api/v1/weekly-reviews/{weekStart}/seen`

- `weekStart` 为 `YYYY-MM-DD` 的周一日期。
- 幂等：首次写入 `seen_at = utc_now()`；已存在则保留原 `seen_at`。
- 成功：`{"data": {"review": review}}`（含最新 `seenAt`）。
- 非法（不是周一 / 未结束的周或未来周 / 该周无 active 记录）：`404 WEEKLY_REVIEW_NOT_FOUND`；未登录 `401 UNAUTHORIZED`；日期格式非法或 `limit` 越界走现有 **400 `VALIDATION_ERROR`** 校验错误包（项目统一把 RequestValidationError 映射为 400，无 422）。

## 5. 数据模型与迁移

只持久化「已读」标记，不保存统计快照：

表 `weekly_review_seen`：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `user_id` | `String(64)` | 主键之一，FK `users.id` ON DELETE CASCADE |
| `week_start` | `Date` | 主键之一，该周周一（用户本地日历日） |
| `seen_at` | `DateTime`（UTC naive） | 首次标记已读时间，非空 |
| `created_at` | `DateTime`（UTC naive） | 创建时间，非空 |

- 复合主键 `(user_id, week_start)`。
- Alembic 迁移：`20261224_0005_weekly_review_seen.py`，`down_revision = "20261223_0004"`；只新增该表，不动旧表；downgrade 删除该表。
- 新模型文件 `backend/app/models/weekly_reviews.py`，并在 `models/__init__.py` 导入导出，保证测试 `Base.metadata.create_all` 能建表。

## 6. 模块划分

### 后端（新建为主，尽量不碰既有大文件）

- `backend/app/models/weekly_reviews.py`：`WeeklyReviewSeen`。
- `backend/app/services/weekly_reviews.py`：
  - 纯函数：`last_completed_week_start(today_local: date) -> date`；
  - `build_weekly_review(db, user_id, week_start, *, tz_name, now=None) -> dict | None`；
  - `get_current_review(db, user_id, *, now=None) -> dict | None`；
  - `list_reviews(db, user_id, limit=12, *, now=None) -> list[dict]`；
  - `mark_seen(db, user_id, week_start, *, now=None) -> dict`；
  - 数值换算/格式化私有 helper，不依赖路由或 Pydantic 模型。
- `backend/app/api/routes/weekly_reviews.py`：三个只读/标记接口 + OpenAPI 错误响应声明。
- `backend/app/main.py`：仅新增 include_router。
- `backend/tests/test_weekly_reviews.py`：服务层 + API 层测试（见第 8 节）。
- **不改** `services/notifications.py`、`workers/notifier.py`、`core/config.py`、`app/ai/`、`services/chat.py`、`services/tools.py`。

### 前端

- `app/src/types/index.ts`：`WeeklyReview`、`WeeklyReviewExpense/Exercise/Sleep/WorkLog/OtherKind/Daily`、`WeeklyReviewFeed` 等类型。
- `app/src/lib/api.ts`：`fetchCurrentWeeklyReviewRequest`、`fetchWeeklyReviewsRequest`、`markWeeklyReviewSeenRequest`（沿用 `request<T>` / 现有错误处理）。
- `app/src/lib/weeklyReview.ts`（或 normalize 内新增）：响应防御性归一化 + 数字/对比文案格式化 helper。
- `app/src/hooks/useWeeklyReview.ts`：登录后加载 current + history；`visibilitychange` / `focus` / `online` 刷新；每 60s 仅轮询 current；`refresh()` 同时拉 current + history；`markSeen(weekStart)`；token 置空即重置；错误不弹 toast、不阻塞聊天。回顾接口的 401 使用 `api.ts` 的 silent 选项，不触发全局登出/toast（避免既有 mock 测试使用假 token 时被真实后端 401 打穿）；其余接口行为不变。
- 竞态：`markSeen` 成功后同步 current 与 reviews 同周 `seenAt`，并使更早发出的在途 current/history 响应失效（或合并非空 `seenAt`），绝不允许把已读覆盖回 `null`；`markSeen` 失败不标记已读，下次打开/刷新重试。轮询发现 `weekStart` 变化（跨周）时同时刷新 history，确保上一周进入往期。
- `app/src/components/chat/WeeklyReviewBanner.tsx`：顶部未读回顾卡片。
- `app/src/components/chat/WeeklyReviewSheet.tsx`：独立回顾面板（当前详情 + 七日足迹 + 往期切换 + 状态）。
- `app/src/components/chat/ChatApp.tsx`：仅接线：hook、页头「回顾」入口、`<header>` 后 Banner、Sheet 挂载。不得破坏现有聊天/通知/撤销等流程。
- `app/src/index.css`：追加 `weekly-*` 样式与少量 keyframes（如需要），不重写既有变量。
- `app/tests/weekly-review.spec.ts`：Playwright mock API 验收（见第 8 节）。
- **不改** `usePushNotifications.ts`、`push-sw.js`、`NotificationSheet.tsx` 的既有行为（如仅为布局微调需保持现有测试通过）。

## 7. 错误处理与边界

- 回顾接口失败（网络/500/404）只影响回顾自身：不弹全局错误、不影响聊天；Banner 不显示错误；面板内显示错误 + 重试。
- 标记已读失败：保持未读（Banner 仍在），面板可正常阅读；下次打开/刷新可重试。乐观更新仅在成功后生效（或失败回滚）。
- 未登录 / token 失效：不请求（`token=null`）；回顾接口的 401 走 silent 选项只记自身错误（避免影响聊天/通知会话），其余接口仍交现有 `api.ts` 全局处理。
- 空周：不展示 Banner；页头入口仍可打开面板显示空状态。
- 修改/作废记录：下次读取即反映；已读状态不受影响。
- 跨周：页面一直开着跨过周一 00:00，最多 60s 内 current 轮询会切到新一周（未读）。

## 8. 验证

### 后端（pytest）

至少覆盖：

1. 周界：周一/周日/跨月/跨年；用户时区非 Asia/Shanghai（如 UTC、America/Los_Angeles）时 `current` 的周归属。
2. 归属与状态：只统计本人；`voided` 不计；`occurred_on` 落在边界日（周一、周日）计入，前后一天不计。
3. 支出：多笔求和、Decimal 精度、`count`、无支出时零值结构。
4. 锻炼：`minute` 与 `hour` 混合换算、无主值只计数、无记录零值结构。
5. 睡眠：hour/minute 换算、平均值四舍五入 1 位、无数据为 null。
6. 工作日志：条数与 `data.tasks` 事项总数（非字符串/空串不计）。
7. 其它种类：未知 kind 名称兜底、排序、排除四个已知板块。
8. 对比：上一周有数据时返回并正确；无数据时 `previous = null`。
9. `daily` 7 条、每日记录数与支出正确。
10. 空周：`current.review == null`，历史不包含。
11. 历史：limit、新→旧、只含有数据周、seenAt 正确。
12. seen：幂等、首次写入、保留原值、404 非法周/无数据周/未来周、401、不能替别人标记（只写自己）。
13. 修改/作废后重算反映最新数据。
14. 迁移文件 revision 链正确（静态检查或既有迁移测试风格）。
15. 当前回顾周为空、更早有数据：`current.review == null`，列表仍返回更早的有数据周；`limit=1` 跨空周仍取到最近有数据周；纯零值支出周 summary 非空且为中性 fallback；历史周 summary 不含「上周」。

命令：`backend\.venv\Scripts\python.exe -m pytest -o addopts='' -q`，全量应全绿。

### 前端

- `npm run lint`、`npm run build` 通过（Windows 下 `TEMP/TMP` 指向 `app/.tmp-build`，完成后清理）。
- 新增 Playwright `app/tests/weekly-review.spec.ts`（mock `/api/v1/weekly-reviews*` 与聊天/通知接口，注入登录 localStorage，参考 `push.spec.ts`）至少覆盖：
  1. 未读当前回顾 → 顶部 Banner 显示正确日期、摘要、关键数字；
  2. 点击 Banner → 面板打开、显示完整统计/对比/七日足迹；调用 `POST .../seen` 一次；已读后 Banner 收起、页头未读点消失；
  3. 页头「回顾」入口随时可打开；空周显示空状态、无 Banner；
  4. 往期列表展示并可切换详情；
  5. 接口失败显示面板错误 + 重试，不阻塞聊天；
  6. 390px 宽度无横向溢出；
  7. 已读（`seenAt` 非空）时首屏不出现 Banner。
  8. `POST seen` 失败时 Banner 保持未读、面板仍可读、再次打开重试；历史周 `seenAt=null` 不显示未读点；空 current + 非空 history 仍展示并可切换往期；往期不重复当前周；390px 长显示名已登录态不溢出；键盘/可访问名称/七日数据 aria 至少各一条。
- 既有 35 条 Playwright 与后端 195 条测试保持通过。

## 9. 非目标（本版不做）

- 不修改/删除 Web Push、通知面板、worker、通知偏好；不新增邮件/微信/第三方推送。
- 不新增设置界面（回顾默认展示；如需关闭，后续再做偏好）。
- 不调用 LLM 生成点评，不做「建议/打分」；只做确定性统计与中性对比。
- 不做月报/年报、不做分享海报、不做导出、不做每日推送。
- 不存统计快照、不做历史周报的定时预生成。

## 10. 验收标准

- 登录用户在任意时间打开 App，若最近完整自然周有 active 记录，且该周回顾未读，则在聊天页顶部第一屏看到回顾卡片；点击后面板展示与统计口径一致的数字，随后未读态消失。
- 页头「回顾」入口可反复打开面板查看当前与往期；390px 与桌面均美观、无横向溢出。
- 通知/Web Push 既有行为与测试不受影响；后端全量测试、前端 lint/build、新增 E2E 通过。
