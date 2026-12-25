# 一寸 · 感想模式（聊天框模式选择）设计

> 日期：2026-12-25
> 用户确认：不让 LLM 判断是不是感想；在聊天输入框上方增加可选项，第一版只做「聊天 / 感想」两个模式。
> 核心：选「感想」→ 后端确定性保存为一条感想记录，不调用模型；默认「聊天」行为保持不变。

## 1. 用户可见行为

- 聊天输入框上方新增两个胶囊按钮：`聊天`（默认）/ `感想`。
  - 选中态清晰（叶绿底或明确高亮）；键盘可达；`aria-pressed`；无解释性小字/英文。
  - 选择「感想」后，输入框 placeholder 变为「写下此刻的想法…」；发送中状态可显示「正在记下…」（可选）。
  - 模式保持选中（sticky），可随时点回「聊天」；发送后不自动切回。
- 在「感想」模式发送任意文本（trim 后非空，≤4000 字）：
  - 后端直接创建一条 `kind="reflection"` 的记录，正文保存原话，不调用 LLM、不判断是否值得保存；
  - 聊天时间线返回用户消息 + 助手消息（简短确定性确认文字 + 一张感想卡片）；
  - 卡片展示标题与正文（完整或合理截断），保留现有记录卡的操作（编辑/撤销等）不报错。
- 在「聊天」模式发送：完全沿用现有行为（AI 判断/工具/提醒等不变）。
- 重试/幂等：同一 `clientMessageId` 重复发送感想请求，不重复创建记录/消息，返回同一结果。
- 感想记录仍属于通用记录：`records.kind="reflection"`、`status="active"`、`occurred_on` 本地日期、`source_message_id` 指向用户消息、`data.content` 为原文；可在 `GET /api/v1/records?kind=reflection` 查询；后续可被 `query_records` 查询。

## 2. 后端契约

- `POST /api/v1/chat/messages` body 新增可选 `mode: "chat" | "reflection"`，缺省 `"chat"`；其它值返回现有 400 `VALIDATION_ERROR`。同步 JSON 与 SSE 都支持。
- `mode="reflection"` 时：
  - 不调用 provider/LLM（测试用会抛异常的 provider 证明）；
  - 用户消息按现有校验保存；助手消息 `status="completed"`，`content` 用简短确定性确认（如「记下了。」）；
  - 创建一条 `reflection` 记录：`title` 由正文确定性生成（如首个非空行截断，≤200；不能由模型生成）；`data={"content": <trim 后原文>}`；无 `primary_value/primary_unit`；日期取用户本地日期；`source_message_id=user_message.id`；
  - 助手消息写入一个规范 `record_card` block（经 blocks_service 构建），其 props 新增可选 `content`，仅从 `reflection` 记录的 `data.content` 派生、纯文本、长度上限（建议 2000 字符），不暴露其它 data 键；
  - 现有 trace/进度/序列化/历史刷新保持兼容；不得影响普通聊天、通知、统计。
- 幂等/重试：同 `clientMessageId` 已完成则返回既有 exchange；同 clientMessageId 重试不得重复建记录；失败/中断后重试可补齐（同一用户消息只对应一条 reflection）。
- 新内置种类 `reflection`（显示名「感想」）：加入 `BUILTIN_KIND_SEEDS`，`schema_config.fields` 含 `content`（text, required），无主数值；`seed_builtin_kinds` 启动时幂等插入（**无需新数据库迁移**）。更新因内置种类从 3 个变 4 个而受影响的既有测试。
- `record_card` props/schema 增加可选 `content`（默认空字符串或省略）；只对 `reflection` 派生，其他 kind 不返回任意 data。前端 RecordCard 有 content 时以纸感便签样式展示正文。
- 后端测试：感想模式 JSON/SSE、不调 provider、记录字段/日期/标题/正文、卡片 content 上限/不泄漏 data、同 clientMessageId 幂等与重试、非法 mode 400、普通聊天回归、内置种类种子/迁移相关测试更新。

## 3. 前端契约

- `Composer.tsx`：输入框上方增加模式选择（聊天/感想），props 增加 `mode` 与 `onModeChange`；移动端与桌面都不横向溢出；键盘/读屏可达；不改发送按钮既有 aria 名称语义（仍「发送消息」或按模式合理变化）。
- `ChatApp.tsx` / `useChat.ts`：保存当前模式（默认 chat），发送时传 `mode`；`sendMessageStreamRequest` body 增加 `mode`；本地用户消息/重试记录需保留该消息的 mode，重试时使用同一 mode；请求成功后保持当前模式（sticky）；登录前/离线/发送中状态沿用现有约束。
- 类型：`UserMessage` 或本地 timeline 可带 `mode?: 'chat'|'reflection'`（仅需要处）；后端用户消息序列化可回传 `mode`（若后端选择加列/字段；否则前端本地保存并在重试时带上）。跨刷新重试至少不把感想误走普通聊天（如无法无损实现，报告残余风险）。
- `RecordCard.tsx`：读取可选 `content`，有值时展示正文（不显示空占位）；保留现有标题、kind 标签、时间、编辑/撤销按钮；390px 无横向溢出。
- 前端测试（Playwright，mock chat API）：
  1. 默认模式为聊天；发送普通消息 body 无/为 mode chat，不出现感想卡片；
  2. 点「感想」→ 选中态/aria-pressed/placeholder 改变；发送后请求 body `mode:"reflection"`，聊天出现用户消息 + 助手确认 + 感想卡片（标题/正文）；模式保持选中；
  3. 切回「聊天」后发送 mode chat；
  4. 失败重试同一 `clientMessageId` 且 mode 仍为 reflection；
  5. 390px 模式选择器与卡片无横向溢出；
  6. 既有 app.spec/push/weekly 测试不回归。
- 验证：`npm run lint`、`npm run build`、`npx playwright test` 全量（需本地后端）；后端 pytest 全量。

## 4. 非目标（第一版）

- 不加支出/运动/睡眠/提醒模式；不改普通聊天 AI 的保存判断；不做感想搜索/列表页/月报；不专门设计感想周报统计（周报通用 `otherKinds` 会自动把 `reflection` 归入「其它」并计数，属既有通用行为）；不调用 LLM 生成标题/摘要/点评；不新增数据库迁移（除非实现确有必要，需先说明）。
