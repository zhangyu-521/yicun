# 一寸 · 通用目标系统 v1 设计

> 日期：2026-12-25
> 用户确认：目标要能概括任意目标（量化 / 里程碑 / 方向性），先做通用模型，界面先做窄。派子 agent 实现，lead 做契约与集成。
> 第一版范围：目标数据模型 + 进度计算 + REST API + AI 工具 + 目标卡 + 目标面板入口 + 周末回顾「目标进度」。不做目标编辑表单/新建表单（创建与更新先通过聊天工具），不做子目标层级、连续达标、提醒、月报。

## 1. 目标模型

表 **`user_goals`**（Alembic 新迁移 `20261225_0006_goals`，down_revision `20261224_0005`；只新增表，不动旧表。**注意：数据库已存在旧业务遗留表 `goals`，绝不能复用/覆盖；新表名、索引、约束统一用 `user_goals` 前缀**）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | String(36) PK UUID | |
| `user_id` | String(64) FK users.id ON DELETE CASCADE | 只取自 JWT |
| `title` | String(200) NOT NULL | 目标标题 |
| `description` | Text NULL | 可选描述/动机 |
| `goal_type` | String(16) NOT NULL | `metric` / `milestones` / `open` |
| `status` | String(16) NOT NULL default `active` | `active` / `paused` / `achieved` / `abandoned` |
| `start_on` | Date NOT NULL | 用户本地日期 |
| `target_on` | Date NULL | 目标日期/截止日 |
| `recurrence` | String(16) NOT NULL default `none` | `none` / `weekly` / `monthly`；`milestones/open` 必须为 `none` |
| `metric_config` | JSON NULL | 仅 metric：`{kind, aggregation, unit, comparator, target}` |
| `milestones` | JSON NULL | 仅 milestones：`[{id,title,done}]`（id UUID/唯一，title 非空 ≤200，done bool） |
| `version` | Integer NOT NULL default 1 | 乐观并发 |
| `created_at` / `updated_at` | UTC naive | |

- metric_config：`kind` 记录种类（任意合法 kind，如 exercise/expense/sleep/reflection）；`aggregation` = `count` / `sum` / `average`（仅主指标 primary_value；count 不需要 primary）；`comparator` = `gte`（至少） / `lte`（不超过）；`target` 十进制字符串（非负）；`unit` 展示单位字符串（如 次/条/分钟/小时/元/CNY）。sum/average 若种类无主值配置/无数据，进度 current 为 `"0"`（不报错），但创建时应校验 kind 存在（目录查不到可允许未知 kind？为安全：允许任意 kind，但 sum/average 仅当 kind 有 primary 配置才接受；count 任意 kind）。
- milestones：非空、最多 50 项；id 缺失时服务端生成；PATCH 时以提交数组整体替换（保留原 id）。
- 校验：title trim 非空 ≤200；description ≤2000；target_on ≥ start_on（若给）；start_on 缺省为今天（用户时区）；metric 必须提供 metric_config；milestones 必须非空；open 不需要 metric/milestones；不允许跨用户读写。
- 状态转换：PATCH 可改 status 任意合法值；不自动改 status（`progress.achieved` 仅计算指示）；abandoned/paused 仍可计算/展示进度，但周报只展示 active 目标。

## 2. 进度计算（服务端实时算，不存进度）

按用户时区 `UserSetting.timezone`（默认 Asia/Shanghai），以用户本地今天求周期：
- metric + `weekly`：当前自然周（周一–周日）；`monthly`：当前自然月（1 日–月末）；`none`：`start_on` 至 `target_on`（无 target_on 则至今天）。只统计 `status='active'` 且 `occurred_on` 在 `[periodStart, periodEnd]` 的本人记录。`count` = 记录数；`sum` = primary_value 求和；`average` = 有主值记录的平均值。单位换算/Decimal 用现有 stats 服务或等价 Decimal 逻辑（不引入浮点金额）。
- metric 进度：`current` 十进制字符串；`target` config.target；`unit` config.unit；`comparator`；`achieved` = gte: current>=target，lte: current<=target；`percent` = 0..100 整数（current/target*100，四舍五入，封顶 100；target=0 时 gte achieved=true percent=100，lte current<=0 时 100 否则 0）；`periodStart`/`periodEnd` ISO 日期。
- milestones 进度：`current` = 已完成数（字符串），`target` = 总数（字符串），`unit="项"`，`comparator="gte"`，`achieved` = 全部完成，`percent` = 完成比例 0..100 整数，`periodStart/End=null`。
- open：`current/target/unit/comparator/percent=null`，`achieved=null`，`periodStart/End=null`。
- 返回结构（GoalView，camelCase）：
  ```
  {
    id, title, description, type, status, startOn, targetOn, recurrence,
    metric: {kind, aggregation, unit, comparator, target} | null,
    milestones: [{id, title, done}] | null,
    progress: {
      current: string|null, target: string|null, unit: string|null,
      comparator: "gte"|"lte"|null, achieved: boolean|null, percent: number|null,
      periodStart: string|null, periodEnd: string|null
    },
    createdAt, updatedAt, version
  }
  ```
  列表/创建/更新接口返回该结构；`type` 字段对应 goal_type。

## 3. REST API（`/api/v1/goals`，JWT，用户只取自 Token）

- `GET /api/v1/goals?status=active|paused|achieved|abandoned|all`（默认 `all`）：`{"data":{"goals":[GoalView...]}}`；按 status（active 在前）与 created_at 新→旧排序（具体稳定即可）。
- `POST /api/v1/goals`：body `{title, type, description?, startOn?, targetOn?, recurrence?, metric?, milestones?}`；成功 201 `{"data":{"goal":GoalView}}`；校验失败现有 400 `VALIDATION_ERROR`。
- `PATCH /api/v1/goals/{goal_id}`：body 扁平可选字段 `{expectedVersion?, title?, description?, status?, startOn?, targetOn?, recurrence?, metric?, milestones?}`；版本冲突 409 `GOAL_VERSION_CONFLICT`；不存在/非本人 404 `GOAL_NOT_FOUND`；成功 `{"data":{"goal":GoalView}}`。
- 所有时间/日期沿用现有 API 约定；错误 envelope 同项目。

## 4. AI 工具（11 → 14）

- `create_goal`：参数 `{title, type, description?, startOn?, targetOn?, recurrence?, metric?, milestones?}`；仅用户明确要求“定目标/设目标/帮我记一个目标”或确认后调用；不要从随口愿望/计划自动建目标。成功返回 GoalView。
- `list_goals`：参数 `{status?: "active"|"paused"|"achieved"|"abandoned"|"all"}` 默认 all；返回 GoalView 列表（含实时进度）。
- `update_goal`：参数 `{goalId, expectedVersion?, ...可改字段}`；先取真实 id/version；可改标题、状态、里程碑（整体数组）、目标值/周期等。更新前不猜 id。
- 三个工具走受控服务/审计（同现有工具模式），不传 userId；`ToolExecution` 参数摘要不含敏感内容（目标标题/描述可摘要或只含 id/类型/状态，按现有工具审计风格）。
- 新增 `goal_card` 块类型：`{goal: GoalView}` 或规范扁平 props（后端 schema 定义，前端渲染）；create_goal/update_goal 成功时助手回复可带一张目标卡（模型可自由决定文本；至少 create_goal 成功后应返回目标卡，参考现有 record_card 模式）。`list_goals` 可返回多张或让模型用文字总结；v1 不强制每张都出卡。
- 系统提示/工具说明补充目标工具使用规则；现有记录/提醒/回顾/感想行为不变。

## 5. 周末回顾「目标进度」

- `GET /api/v1/weekly-reviews/current` 的 `review` 新增 `goals: GoalProgressItem[]`（可能为空数组；历史列表项也可同样带，或仅 current；为简单：所有 review 都带 `goals`）。只包含 `status='active'` 的目标，按创建时间/顺序稳定。`GoalProgressItem` = `{id, title, type, status, progress: GoalView.progress, targetOn?}`（或直接 GoalView 子集；前端只需标题/类型/进度/目标日期）。
- 前端 WeeklyReviewSheet 在总结/主统计之后、七日足迹之前（或其它合适位置）显示「目标」区块：每行目标标题 + 进度摘要（如 `3 / 3 次 · 已达成`、`¥356.00 / ¥2000.00`、`2 / 5 项`），achieved 用叶绿/对勾，无目标不渲染。保留现有回顾布局与测试。
- 注意 reflection 已作为其它种类出现在 weekly review；目标进度区块与其它种类互不影响。

## 6. 前端目标面板与目标卡

- 入口：
  - 手机底部菜单在「回顾」之后加 `mobile-menu-goals`：图标（Target/Flag 等）+「目标」+ 有 active 目标时可显示数量小徽标（可选）；点击关闭菜单并打开 `GoalsSheet`。
  - 桌面页头在「回顾」旁加「目标」按钮（`data-testid="goals-trigger"`），≥640px 可见；手机隐藏（走菜单）。
- `GoalsSheet`（新组件，右/底 Sheet 与现有纸感一致）：打开时 GET `/api/v1/goals?status=all`；列出全部目标（active 优先）；每项显示标题、类型标签（量化/里程碑/方向性）、状态、进度条/摘要（metric/milestones），open 只显示状态与描述（不显示假进度）；里程碑可显示 `已完成/总数`（v1 不要求面板内勾选，先只读；可后续再加）。有加载/错误+重试/空状态「暂无目标」；390px 无横向溢出。v1 不提供新建/编辑表单，创建通过聊天；面板顶部可只有刷新/关闭。
- `GoalCard`（BlockRenderer 新块 `goal_card`）：纸感目标卡显示标题、类型、状态、进度摘要/进度条、目标日期；不显示解释性小字/英文；可复用 GoalsSheet 的进度展示 helper。
- `useGoals` 或组件内 fetch；接口失败静默/面板内重试，不影响聊天/通知/回顾。
- 既有测试不得回归；新增 Playwright mock 测试：目标面板入口/列表/进度/空/错/390px、`goal_card` 渲染、周报目标区块（若有 goals）等。

## 7. 验证

- 后端：新 `tests/test_goals.py` 覆盖模型/迁移、CRUD/版本冲突/404/401/用户隔离、三种类型进度（周/月/一次、gte/lte、count/sum/average、Decimal/单位、无数据/无主值、里程碑、open）、周报 goals 字段、AI 工具 create/list/update、goal_card、既有测试回归（预计全量 ≥249 + 新增）。
- 前端：`npm run lint`、`npm run build`；Playwright 全量（含真实本地后端 app.spec）。新增测试覆盖面板/入口/目标卡/周报区块/390px。
- 文档：`docs/目标系统-验收-2026-12-25.md`、交接更新。
- 部署：未部署生产；无新迁移需执行 `alembic upgrade head`（迁移 0006）。
