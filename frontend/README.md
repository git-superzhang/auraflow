# AuraFlow 前端

> 更新基线：2026-12-04

Vue 3 + TypeScript + Vite 单页应用，提供 AuraFlow 的管理员控制台、通用对话、Agent/任务/Workflow、知识库、调度、路由评测和系统配置界面。前端只消费后端 API，不包含模型网关或任务执行逻辑。

## 技术栈

| 技术 | 当前版本范围 | 用途 |
| --- | --- | --- |
| Vue | ^3.5.13 | 组合式 API |
| TypeScript | ~5.6.3 | 类型安全 |
| Vite | ^6.0.5 | 开发服务器、代理、生产构建 |
| Vue Router | ^4.5.0 | History 路由、懒加载、登录守卫 |
| Pinia | ^2.3.0 | 认证状态与对话状态 |
| @tanstack/vue-query | ^5.62.0 | 服务端缓存、轮询与 mutation 失效 |
| Axios | ^1.7.9 | REST、上传下载、401 刷新 |
| Naive UI | ^2.40.1 | 表单、表格、弹窗、Drawer、Tabs |
| Tailwind CSS | ^3.4.17 | 布局与响应式工具类 |
| ECharts | ^5.6.0 | 图表 |

## 快速开始

```bash
cd frontend
npm install
npm run dev       # http://localhost:5173
npm run typecheck # vue-tsc --noEmit
npm run build     # 先 typecheck，再 vite build，产物 dist/
npm run preview   # 预览生产构建
```

开发时需后端运行在 `http://127.0.0.1:8000`。Vite 默认代理 `/api`、`/healthz`、`/readyz`，REST 与 SSE 因此保持同源。

```bash
# 覆盖代理目标
VITE_PROXY_TARGET=http://127.0.0.1:8000 npm run dev

# 覆盖 API 基础路径（默认 /api，SSE 也使用该前缀）
VITE_API_BASE_URL=/api npm run dev
```

`@` 指向 `src/`。生产环境由静态服务器托管 `dist/`；History 路由必须配置未知路径回退 `index.html`，反向代理需转发 `/api` 和健康探针，并避免缓冲 SSE。

## 目录

```text
src/
  main.ts / App.vue
  router/index.ts               # 路由、登录守卫、标题、meta.nav
  stores/
    auth.ts                     # JWT、localStorage、共享 refresh Promise
    chat.ts                     # 会话、消息、阶段、SSE 续订与本地缓存
  api/
    client.ts                   # Axios、认证桥接、错误规范化、上传/下载
    sse.ts                      # fetch SSE、seq、Last-Event-ID、退避重连
    types.ts                    # API/SSE 类型
    queries/                    # agents、tasks、workflows、schedules、gateway 等 Query hooks
    agentConfigs.ts / apiKeys.ts / gateway.ts / modelRegistry.ts
    monitor.ts / prompts.ts / providers.ts / webhooks.ts / workflows.ts
  views/                        # 13 个视图文件
  components/
    AppLayout.vue               # 4 组 11 项侧栏与移动端导航
    chat/ task/ agent/ kb/ settings/ common/
    VectorLayerPanel.vue 及 Vector* 子面板
  utils/format.ts
  style.css
```

## 路由与导航

根路径 `/` 重定向 `/chat`。未登录访问管理页跳 `/login?redirect=...`，已登录访问登录页跳 `/chat`；未知路径重定向 `/monitor`。

主导航共 **4 组 11 项**：

| 分组 | 页面 |
| --- | --- |
| 通用对话（1） | 通用对话 `/chat` |
| Agent 运行（3） | Agent 中心 `/agents`；任务中心 `/tasks`；编排 `/workflows` |
| 知识与资产（2） | 知识库 `/knowledge`；Prompt 资产 `/prompt-lab` |
| 系统（5） | 控制台 `/monitor`；模型网关 `/gateway`；调度中心 `/schedules`；路由配置 `/router-config`；系统设置 `/settings` |

其余路由与兼容行为：

- `/login`：独立登录页。
- `/chat/debug`：当前或 `?session=` 指定会话的持久化事件日志。
- `/tasks/:taskId`：复用 `TasksView.vue`，高亮“任务中心”。
- `/agent-configs`：重定向 `/agents?tab=configs`。AgentsView 当前不读取该 query，也没有独立配置 Tab；配置实例显示在所选 Agent 详情中。
- 13 个视图文件包括 Login、Chat、ChatDebug、Agents、Tasks、Workflow、Schedules、Knowledge、PromptLab、Monitor、Gateway、RouterConfig、Settings。

## 页面数据流与主要区域

- **通用对话**：会话历史 Drawer、消息流、引用、thinking、搜索状态、模型/联网设置；Pinia 管理消息，不使用 Vue Query 存储聊天正文。
- **Agent 中心**：左侧搜索/分类，右侧 Schema、配置实例、运行记录和任务创建。Agent 来自代码注册，不支持在前端新增代码包。
- **任务中心**：筛选、分页、当前页统计、任务列表/详情、内存队列；支持创建、取消、checkpoint 恢复、终态删除、插队、优先级、产物预览/下载和 batch 失败项/单项重试。列表和详情 3 秒轮询，队列 5 秒轮询。
- **编排**：Workflow CRUD、agent/python 步骤、condition/input_map/params/model_overrides、运行 input、Run 历史、子 Task、取消和失败步 retry；运行中有活动 Run 时 3 秒轮询。当前没有 diagnose 可视化或 Workflow SSE。
- **调度中心**：Agent/Workflow 两类计划，Cron/timezone/overlap、input、时间窗控件、启停、删除和 run-now。`overlap_policy=queue` 后端当前不产生排队效果；时间窗前端提交 ISO datetime，而后端按 HH:MM 解释且要求首尾齐全，当前不能可靠使用。
- **知识库**：文档/检索两个视图，上传、筛选、删除、独立检索和全量重嵌；通用聊天未接入知识库 RAG。
- **Prompt 资产**：Prompt CRUD、版本历史和回滚；prompt_lab/model_benchmark 入口跳转编排页，不是独立实验台。
- **模型网关**：Lane 3 秒刷新、调用记录/统计 5 秒刷新，支持暂停/恢复、取消和插队。
- **路由配置**：向量层、决策层、租户/task、路由评测 4 个分区。向量层含租户、参数、样本、人工纠正、日志、黑名单、健康度、监控 8 个二级页；评测含评测集、运行、配置版本、灰度规则 4 个 Tab。
- **系统设置**：账号、API Key、Webhook、Provider、模型注册表、角色锚点、已注册模型、健康、检索与任务 9 个分区；运行时配置分采样参数、检索管线、路由兜底 3 个 Tab。API Key secret 仅创建后展示，当前没有 Key 编辑/独立用量页。

## 认证与 API 约定

- `api/client.ts` 导出 `apiGet/apiPost/apiPut/apiPatch/apiDelete/apiUpload/apiDownload`。
- Token 存于 Pinia 和 `localStorage` 的 `auraflow.auth.v1`；请求自动带 Bearer token 和 `X-Request-Id`。
- 普通请求 401 时只 refresh/重放一次，并发刷新共享 Promise；登录和 refresh 使用独立裸 Axios 实例，刷新失败会登出并跳登录。
- `ApiRequestError` 统一保存 code/status/requestId/details，但后端错误体并不完全统一；不要假设所有接口都返回同一 envelope。
- 写操作可通过 `apiPost(..., { idempotencyKey })` 添加 `Idempotency-Key`；Chat 提交和普通 Task 创建已使用。
- `apiPath()` 同时服务 REST 路径拼接和 SSE URL。
- Vue Query 全局 staleTime 为 5 秒、重试 1 次、关闭窗口聚焦刷新；各页面另有轮询。mutation 后应失效相关 queryKey，而不是整页刷新。

## Chat 与 SSE

聊天采用“先提交、后订阅”：

1. 首次发送创建会话，再 POST 消息并取得 assistant `message_id`。
2. 连接 `/api/chat/messages/{message_id}/events`，处理正文、thinking、引用、步骤、warning、artifact 和终态。
3. `localStorage` 的 `auraflow.chat.v1` 缓存当前会话和最近 60 条消息；刷新后对 streaming 消息按 lastSeq 续订，历史会话从服务端重新加载。
4. `stop()` 只停止接收事件，不取消后端生成；失败重试会重新提交原内容。

`api/sse.ts` 使用 `fetch + ReadableStream` 支持自定义 Authorization：

- 解析 event/id/data，优先 payload.seq，其次 SSE id；
- 只接受严格递增 seq，重复/乱序丢弃；
- 重连带 `Last-Event-ID`，网络错误、流关闭、429、5xx 按 1→15 秒指数退避，默认最多 8 次；
- 401 可刷新一次 token 后重连；
- 默认 `run_completed`、`error` 为终态。

任务详情还订阅 `/api/tasks/{taskId}/events`。Workflow 没有对应的前端 SSE 订阅。

## 当前边界

- `/api/tasks/queue` 只表示当前进程内存队列，不包含所有 DB queued、scheduled 或退避中的 Task。
- 任务列表的状态统计基于当前页；来源筛选支持普通 `schedule_id`，特殊值 `__manual__` 表示无周期计划来源。
- Task 创建弹窗的 Workflow 分支会立即运行，忽略 tier、priority、scheduled_at、timeout 和 config；返回 WorkflowRun，而当前调用方仍读取 `task_id` 并跳 `/tasks/:taskId`，该跳转未适配。
- 创建 Agent 任务时弹窗发送的 priority 不在 `TaskCreateRequest` 中，会被后端忽略；实际 priority 来自 Agent 配置实例，缺省为 0。
- checkpoint 恢复不等于从任意代码行续跑；批处理完成项是否跳过由具体 Agent 决定。
- 时间字段不统一：Task/Chat 多为 ISO 字符串，WorkflowRun 起止时间为 epoch 秒。

更完整的路由、轮询和实现差异见 [前端架构](../docs/02-架构/前端架构.md)；接口契约见 [API](../docs/04-接口/API.md)，部署见 [部署](../docs/06-运维/部署.md)。
