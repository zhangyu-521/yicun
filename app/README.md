# 一寸 · 聊天前端

React 19 + TypeScript + Vite + Tailwind CSS + Radix UI + Recharts + PWA。整个 App 只有一个聊天框：用户说一句话，后端 AI 通过受控工具把事实写入数据库，并返回「文字 + 规范 UI 块」。

需求见 [聊天式通用记录 v1](../docs/一寸-聊天式通用记录-v1-需求.md)。

## 开发

需要 Node.js 20+；登录、聊天、统计、提醒和通知均需要本地或已部署的 FastAPI 后端。

```powershell
npm install
# 可选：复制 .env.example 为 .env，修改 VITE_API_BASE_URL
npm run dev
```

默认后端地址为 `http://127.0.0.1:8001`；后端在 `../backend` 运行，详见 [后端说明](../backend/README.md)。前端不得存放模型、数据库或 VAPID 密钥。

```powershell
npm run lint
npm run build
npx vite preview --host 127.0.0.1 --port 5173
```

Windows 下如果默认系统 TEMP 的 esbuild 清理遇到 `Access denied`，把 `TEMP`/`TMP` 指向工作区内的临时目录后重新构建即可。

## 结构

- `src/App.tsx`：仅渲染账号 Provider、单聊天壳和 Toaster；没有旧业务路由。
- `src/components/AuthDialog.tsx`、`src/store/AuthContext.tsx`：保留注册/登录/JWT 会话，401 或到期自动退出。
- `src/components/chat/ChatApp.tsx`：单聊天时间线、通知铃铛/抽屉、空状态、运行状态和输入区。
- `src/hooks/useChat.ts`、`useNotifications.ts`：历史分页、发送/重试幂等、卡片联动、未读通知轮询。
- `src/components/chat/RecordEditDialog.tsx`、`ReminderEditDialog.tsx`：聊天内修改记录与一次性提醒。
- `src/components/blocks/`：记录卡、统计卡、柱/线/饼图、月历、确认、提醒卡、推荐问题、未知/非法块降级；每块独立隔离失败。
- `src/lib/api.ts`、`normalize.ts`、`blocks.ts`、`format.ts`、`errors.ts`：统一 API、响应防御归一化、Zod 契约、十进制/日期展示与错误映射。
- `src/index.css`：保留纸感米白、森林绿、宋体标题和陶土警告色的设计语言。

## 验证

`npm run build` 与 `npm run lint` 应通过。`app/tests/app.spec.ts` 是聊天壳的真实浏览器验收；`npm run test:e2e` 使用本机 Chrome，需要后端已在 `127.0.0.1:8001` 运行。测试注册独立账号，覆盖未登录门禁、记录/多指标/统计/撤销、未知种类、提醒取消与通知抽屉、手机宽度无横向溢出。
