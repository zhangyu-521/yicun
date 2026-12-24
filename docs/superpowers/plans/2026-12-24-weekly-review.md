# 周末回顾（站内周报）Implementation Plan

> **For agentic workers:** 按任务拆分执行；每个任务先读本文与设计文档，再写测试/实现并运行验证。后端与前端可由不同子 agent 并行完成，写入范围互不重叠。

**Goal:** 用户每周一打开「一寸」即可在聊天页顶部看到上一周（周一至周日）的站内回顾卡片，并在独立回顾面板查看支出、锻炼、睡眠、工作日志等统计与往期回顾；不依赖 Web Push/系统通知。

**Architecture:** 后端新增纯计算服务 + 只持久化已读标记的 `weekly_review_seen` 表 + 3 个 `/api/v1/weekly-reviews` 接口；前端新增 `useWeeklyReview` hook、顶部 Banner、独立 Sheet，并接入 ChatApp。统计由 `occurred_on`（用户本地日）与 `status='active'` 实时派生，不存快照、不调用 LLM、不改通知与 worker。

**Tech Stack:** FastAPI + SQLAlchemy 2 + Alembic + pytest（SQLite 内存）；React 19 + TypeScript + Vite + Tailwind + Radix Sheet + lucide-react + Playwright。

**Design spec:** `docs/superpowers/specs/2026-12-24-weekly-review-design.md`（唯一口径来源；接口字段、统计口径、非目标以它为准）。

---

## 文件结构

### 后端（写入范围：`backend/**`）

- Create `backend/app/models/weekly_reviews.py` — `WeeklyReviewSeen` 模型。
- Create `backend/app/services/weekly_reviews.py` — 周界、统计、对比、摘要、历史、已读。
- Create `backend/app/api/routes/weekly_reviews.py` — 三个接口。
- Create `backend/migrations/versions/20261224_0005_weekly_review_seen.py` — 新表迁移。
- Create `backend/tests/test_weekly_reviews.py` — 服务 + API 测试。
- Modify `backend/app/models/__init__.py` — 导出新模型。
- Modify `backend/app/main.py` — include_router。
- Modify `backend/tests/test_records_migration.py` — 既有迁移 head 断言从 `20261223_0004` 更新为 `20261224_0005` 并追加 lineage。
- 不改通知、Web Push、worker、AI、chat 服务。

### 前端（写入范围：`app/**`）

- Modify `app/src/types/index.ts` — 周报类型。
- Modify `app/src/lib/api.ts` — 3 个请求函数。
- Create `app/src/lib/weeklyReview.ts` — 归一化与展示格式化 helper。
- Create `app/src/hooks/useWeeklyReview.ts` — 数据与已读状态。
- Create `app/src/components/chat/WeeklyReviewBanner.tsx` — 顶部卡片。
- Create `app/src/components/chat/WeeklyReviewSheet.tsx` — 独立回顾面板。
- Modify `app/src/components/chat/ChatApp.tsx` — 接线（页头入口、Banner、Sheet）。
- Modify `app/src/index.css` — `weekly-*` 样式/keyframes（可选）。
- Create `app/tests/weekly-review.spec.ts` — Playwright mock 验收。
- 不改 `usePushNotifications.ts`、`public/push-sw.js`、通知既有行为。

---

## Task 1：后端模型 + 迁移（backend-dev）

**Files:** `backend/app/models/weekly_reviews.py`, `backend/app/models/__init__.py`, `backend/migrations/versions/20261224_0005_weekly_review_seen.py`

- [ ] 参考 `models/notifications.py` 的 `UTC_DATETIME`/`utc_now` 写法实现 `WeeklyReviewSeen`：表 `weekly_review_seen`，复合主键 `(user_id, week_start)`，`user_id` FK `users.id` ondelete CASCADE，`week_start: Date`，`seen_at: datetime` 非空，`created_at: datetime` 非空；必要时加合适索引。
- [ ] `models/__init__.py` 导入并 `__all__` 导出。
- [ ] 迁移 `20261224_0005`，`down_revision = "20261223_0004"`；upgrade 创建表（含 FK、PK），downgrade 删除表；风格参考 `20261223_0004_chat_message_trace.py` 与 `20261222_0003_chat_records.py`。同步更新 `tests/test_records_migration.py` 的 head 断言。
- [ ] 验证：`cd backend; .\.venv\Scripts\python.exe -m pytest -o addopts='' -q tests/test_records_migration.py` 通过；`python -c "from app.models import WeeklyReviewSeen"` 成功。

## Task 2：后端统计服务（backend-dev）

**Files:** `backend/app/services/weekly_reviews.py`, `backend/tests/test_weekly_reviews.py`

实现函数签名（供路由与测试直接调用）：

```python
def last_completed_week_start(today_local: date) -> date: ...
def build_weekly_review(db: Session, user_id: str, week_start: date, *, tz_name: str, now: datetime | None = None) -> dict[str, Any] | None: ...
def get_current_review(db: Session, user_id: str, *, now: datetime | None = None) -> dict[str, Any] | None: ...
def list_reviews(db: Session, user_id: str, *, limit: int = 12, now: datetime | None = None) -> list[dict[str, Any]]: ...
def mark_seen(db: Session, user_id: str, week_start: date, *, now: datetime | None = None) -> dict[str, Any]: ...
```

- [ ] `now` 为 UTC naive；缺省用 `time_utils.utc_now()`；用 `ZoneInfo(tz_name)` 转本地日期。`last_completed_week_start`：`this_monday = today - timedelta(days=today.weekday()); return this_monday - timedelta(days=7)`。
- [ ] 统计口径严格按设计文档第 3 节；返回字段严格按第 4 节（camelCase、Decimal 字符串、`seenAt` 用 `format_utc`）。
- [ ] `previous`：按上一周同口径计算；仅当上一周该板块有数据时返回对象；否则 `None`。支出/锻炼无当前记录时仍返回零值结构，`previous` 仅在上一周有数据时非空。
- [ ] `summary` 只提有数据板块，**周次中性**：「这一周你…」开头（当前周与历史周共用，不能写「上周」），规则与分句顺序按 spec §3（支出 total>0、锻炼 count>0、minutes>0 才追加分钟、睡眠/工作日志/其它有数据才出现、全零有记录时兜底「这一周你记下了 N 条记录。」），中文标点、以「。」结尾。
- [ ] `daily` 固定 7 条（周一→周日），包含 `date`、`records`、`expenseTotal`。
- [ ] `otherKinds`：排除 `expense/exercise/sleep/work_log`；`record_kinds` 查名兜底 `kind`；按 `count` 降序、`name` 升序。
- [ ] `get_current_review` 用用户时区（`get_user_timezone`）求上周；空周返回 `None`；附加 `seenAt`。
- [ ] `list_reviews` 从上周向前扫描直到凑满 `limit` 个有数据周（跳过空周），只返回有数据的周，新→旧；**包含当前回顾周（若有数据）**；附加各自 `seenAt`。
- [ ] `mark_seen`：校验 `week_start` 是周一且不晚于当前应回顾周（即 ≤ 上周周一）、该周有 active 记录，否则抛 `APIError(404, "WEEKLY_REVIEW_NOT_FOUND", ...)`；已存在保留原 `seen_at`；并发插入 IntegrityError 后回滚重读；返回带 `seenAt` 的 review。**只写当前用户**。
- [ ] 先写测试（覆盖设计第 8 节 1–15 条，含当前周空+历史非空、limit 跨空周、零值 summary、历史 summary 中性）再实现；使用 `tests/helpers_records.py` 的 `make_engine/make_record/seed_kinds/set_user_timezone/auth_headers/client` 等；不要访问真实 MySQL/模型。
- [ ] 运行：`backend\.venv\Scripts\python.exe -m pytest -o addopts='' -q tests/test_weekly_reviews.py` 全绿。

## Task 3：后端路由 + 注册（backend-dev）

**Files:** `backend/app/api/routes/weekly_reviews.py`, `backend/app/main.py`, `backend/tests/test_weekly_reviews.py`

- [ ] `GET ""`（列表，`limit: int = Query(12, ge=1, le=52)`）、`GET "/current"`、`POST "/{week_start}/seen"`（路径参数 `datetime.date` 或字符串校验），前缀 `/api/v1/weekly-reviews`，tags `["weekly-reviews"]`。
- [ ] 响应：current → `{"data":{"review": review|None}}`；列表 → `{"data":{"reviews":[...]}}`；seen → `{"data":{"review": review}}`。
- [ ] 使用 `DBDependency`/`UserDependency` 同现有路由；401/404 用 `openapi_error` 声明。
- [ ] `main.py` 导入并 `app.include_router(..., prefix="/api/v1/weekly-reviews", tags=["weekly-reviews"])`。
- [ ] API 测试覆盖：登录/未登录、空周 null、正常数据结构、列表 limit、seen 幂等与 404、用户隔离。
- [ ] 运行：`backend\.venv\Scripts\python.exe -m pytest -o addopts='' -q tests/test_weekly_reviews.py` 全绿，然后跑全量后端测试（基线 195 passed + 新增）。

## Task 4：前端 API/类型/hook（frontend-dev）

**Files:** `app/src/types/index.ts`, `app/src/lib/api.ts`, `app/src/lib/weeklyReview.ts`, `app/src/hooks/useWeeklyReview.ts`

- [ ] 先读 `lib/api.ts` 的 `request<T>`、`fetchNotificationsRequest`、`markNotificationReadRequest` 与 `lib/normalize.ts` 风格。
- [ ] 类型严格对应设计第 4 节；未知/缺失字段防御性归一化（数值字符串保留精度，不转 float 做金额运算）。
- [ ] API：`fetchCurrentWeeklyReviewRequest(token): Promise<WeeklyReview | null>`（解析 `data.review`）、`fetchWeeklyReviewsRequest(token, limit=12): Promise<WeeklyReview[]>`、`markWeeklyReviewSeenRequest(token, weekStart): Promise<WeeklyReview>`（POST，无 body 或空 JSON 均可，需与后端兼容）。
- [ ] `useWeeklyReview(token)`：返回 `{current, reviews, loading, loaded, error, refreshing, refresh, markSeen, hasUnread}`；登录加载 current+history；`visibilitychange`（visible）/`focus`/`online` 刷新 current；每 60s 仅轮询 current，发现 `weekStart` 变化（跨周）时同时刷新 history；`refresh()` 同时拉 current+history；token 置空重置；错误静默保存到 `error` 不弹 toast；回顾接口 401 用 api 的 silent 选项不触发全局登出；`markSeen` 幂等、进行中去重、成功后更新 current 与 reviews 中同周 `seenAt`，失败不标记已读；卸载/过期请求用序号防竞态，**在途 GET 不得把已读 `seenAt` 覆盖回 null**。
- [ ] `weeklyReview.ts`：格式化金额（¥356.00）、分钟（128 分钟）、小时（7.2 小时）、日期范围（12.14 – 12.20）、对比文案（比前一周多/少/持平）、日期切换等纯函数；为 390px 提供紧凑数字格式。
- [ ] 类型检查：`cd app; npx tsc -b --pretty false`（如可用）或等构建统一验证。

## Task 5：前端 UI（frontend-dev）

**Files:** `app/src/components/chat/WeeklyReviewBanner.tsx`, `app/src/components/chat/WeeklyReviewSheet.tsx`, `app/src/components/chat/ChatApp.tsx`, `app/src/index.css`

- [ ] 先读 `ChatApp.tsx` 页头/滚动区/NotificationSheet 挂载、`components/ui/sheet.tsx`、`NotificationSheet.tsx`、`index.css` 设计变量与字体（注意文件为 UTF-8，PowerShell 控制台可能乱码，用 read 工具）。
- [ ] **Banner**：`<header>` 后、滚动区外；仅 `current && !current.seenAt` 显示；内容/点击行为按设计 2.2；整卡单一可交互元素（整卡 `<button>`，内部 CTA 用 `<span>`，禁止嵌套 button）；`aria-label` 清晰；移动端堆叠不溢出。
- [ ] **页头入口**：铃铛左侧新增「回顾」按钮（图标用 lucide，如 `BookOpenText`/`NotebookTabs`），未读小圆点（叶绿色系，`aria-hidden`），`aria-label` 含未读状态；任何登录状态都可点开 Sheet；Banner 卸载后关闭 Sheet 焦点回退到该按钮。
- [ ] **Sheet**：右侧抽屉，标题/描述语义完整；当前详情包含总结、支出/锻炼主统计（始终）、睡眠/工作日志/其它（有才显示）、中性对比、七日足迹（`<ol>` + 每日 `aria-label`）；往期列表（最多 12，**排除当前周**，请求 `limit=13`）可点击切换并返回当前；加载骨架、错误+重试、空状态（仅当前区；往期非空仍展示）。
- [ ] **视觉**：按设计 2.5 的纸感周记方向，用现有 tokens；新增少量 `weekly-*` CSS；桌面与 390px 都精致；键盘 focus-visible；reduced-motion。
- [ ] **接线**：`const weekly = useWeeklyReview(token)`；打开 Sheet 时 refresh（current+history）；`onOpenChange(open)` 若打开则刷新；点击 Banner 打开 Sheet；Sheet 打开后（或打开成功）调用 `weekly.markSeen(current.weekStart)`，失败不影响阅读且 Banner 保留；退出登录重置；不得影响聊天/通知/推送既有逻辑。
- [ ] 运行 `npm run lint` 与 `npm run build`（Windows 设置 `$env:TEMP='E:\desktop\001\app\.tmp-build'; $env:TMP=$env:TEMP`，完成后删除临时目录），必须通过。

## Task 6：前端 E2E（frontend-dev）

**Files:** `app/tests/weekly-review.spec.ts`

- [ ] 参考 `app/tests/push.spec.ts` 的登录注入与 `page.route` mock 方式，不依赖真实后端；确保既有接口 mock 完整（messages、notifications、push config 等），并在 `push.spec.ts` 的 `setupPushApp` 给 `/weekly-reviews/current`（review:null）与 `/weekly-reviews?`（reviews:[]）加默认 mock，避免新 hook 影响其他 spec。
- [ ] 按设计第 8 节前端 1–8 条写测试；至少包含 1440 与 390 视口（含长 displayName 已登录态）；断言 `POST /api/v1/weekly-reviews/{weekStart}/seen` 调用与 Authorization；断言 Banner 已读收起、未读点消失；覆盖 seen 失败保留未读+重试、历史 seenAt=null 不显示未读、空 current+非空 history、往期不含当前周、键盘/aria 名称/七日数据 aria。
- [ ] 运行：`cd app; npx playwright test tests/weekly-review.spec.ts`（需先 build；若本机 Chrome 不可用则如实报告并至少保证 TypeScript/lint/build）。

## Task 7：独立审查 + 集成（lead + reviewer）

- [ ] reviewer 审查 git diff 对照 spec：统计口径、时区、Decimal、幂等、401/404、用户隔离、前端状态、可访问性、390px、无副作用、未改通知/推送。
- [ ] lead 运行后端全量、前端 lint/build、新增 Playwright；修复所有问题；确认既有测试基线。
- [ ] 更新 `docs/续作交接.md`（新功能状态、文件、测试基线、部署状态）与新增验收记录 `docs/周末回顾-验收-2026-12-24.md`；如实写明未做/未部署项。

## Task 8：交付

- [ ] 给出改动摘要、验证结果、遗留项；部署需用户提供 `SERVER_PASSWORD`（不得写入文件/日志），未部署则明确说明。
