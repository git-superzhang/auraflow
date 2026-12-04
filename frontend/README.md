# AuraFlow 前端

Vue 3 + TypeScript + Vite 单页应用，提供 AuraFlow 后端的管理界面和通用对话入口。

## 技术栈

| 技术 | 版本 | 用途 |
| --- | --- | --- |
| Vue | 3.5 | 组合式 API |
| TypeScript | 5.6 | 类型安全 |
| Vite | 6 | 构建 + 开发服务器 + 代理 |
| Vue Router | 4 | History 路由 + 登录守卫 |
| Pinia | 2.3 | 认证状态 + 对话状态 |
| @tanstack/vue-query | 5.6 | 服务端状态缓存 |
| Axios | 1.7 | REST 请求 + 401 刷新 |
| Naive UI | 2.40 | 表单/表格/弹窗等基础组件 |
| Tailwind CSS | 3.4 | 布局和工具类 |
| ECharts | 5.6 | 图表 |

## 目录结构

```
src/
  main.ts / App.vue              # 应用入口
  router/index.ts                # 路由 + 登录守卫
  stores/
    auth.ts                      # JWT + localStorage
    chat.ts                      # 会话 + 消息 + SSE 状态
  api/
    client.ts                    # Axios + 认证桥接 + 错误规范化
    sse.ts                       # fetch SSE + seq + 重连
    types.ts                     # 通用 API/SSE 类型
    queries/                     # TanStack Query hooks，按后端模块分文件
      agents.ts / tasks.ts / workflows.ts / gateway.ts / monitor.ts
      models.ts / settings.ts / documents.ts / vector.ts
      routerEvaluation.ts        # 路由评测 API
      agentConfigs.ts / prompts.ts / schedules.ts
    agentConfigs.ts / apiKeys.ts / gateway.ts / modelRegistry.ts
    monitor.ts / prompts.ts / providers.ts / webhooks.ts / workflows.ts
  views/
    LoginView.vue                # 登录（独立布局）
    MonitorView.vue              # 控制台仪表盘
    ChatView.vue                 # 通用对话（首页）
    ChatDebugView.vue            # 执行日志（隐藏路由）
    AgentsView.vue               # Agent 中心
    TasksView.vue                # 任务中心
    WorkflowView.vue             # 编排
    KnowledgeView.vue            # 知识库
    PromptLabView.vue            # Prompt 资产
    GatewayView.vue              # 模型网关
    SchedulesView.vue            # 调度中心
    RouterConfigView.vue         # 路由配置 + 路由评测
    SettingsView.vue             # 系统设置
  components/
    AppLayout.vue                # 侧栏导航 + 顶栏主布局
    AppIcon.vue                  # 图标组件（SVG）
    StatusBadge.vue / SettingRow.vue / SettingsLayout.vue / SettingsSection.vue
    chat/                        # ChatInput、MessageItem、CitationList、SearchModeBadge、ChatSettingsDrawer
    task/                        # TaskList、TaskDetail、TaskCreateModal、StepTimeline
    agent/                       # AgentCard、AgentDetail、AgentConfigPanel、AgentRunsPanel
    kb/                          # DocumentList、DocumentUpload、SearchPanel
    settings/                    # ProviderPanel、ModelRegistryPanel、AnchorBindingPanel、ApiKeysPanel、WebhooksPanel、RouterEvaluationPanel
    Vector*.vue                  # 向量层参数/样本/监控/隔离/黑名单面板
    common/JsonSchemaForm.vue
  utils/format.ts
  style.css
```

## 快速开始

```bash
cd frontend
npm install       # 安装依赖
npm run dev       # 开发服务器 http://localhost:5173
npm run typecheck # 类型检查（vue-tsc --noEmit）
npm run build     # 先 typecheck 再 vite build
npm run preview   # 预览生产构建
```

开发环境需要后端在 `http://127.0.0.1:8000` 运行，Vite 自动代理：
- `/api` → 后端 REST
- `/healthz`、`/readyz` → 后端探针

代理目标可通过环境变量覆盖：
```bash
VITE_PROXY_TARGET=http://127.0.0.1:8000 npm run dev
```

## 导航结构

侧栏按业务分组，共 4 组 9 项：

**通用对话**（默认首页）
- 通用对话 `/chat`

**Agent 运行**
- Agent 中心 `/agents`
- 任务中心 `/tasks`、任务详情 `/tasks/:taskId`
- 编排 `/workflows`

**知识与资产**
- 知识库 `/knowledge`
- Prompt 资产 `/prompt-lab`

**系统**
- 控制台 `/monitor`
- 模型网关 `/gateway`
- 调度中心 `/schedules`
- 路由配置 `/router-config`（含向量层、决策层、租户 task、路由评测）
- 系统设置 `/settings`

辅助页面（不在侧栏）：登录 `/login`、Chat Debug `/chat/debug`。

## API 封装约定

- 每个后端模块对应一个 `api/queries/*.ts` 文件，导出 TanStack Query hooks
- 通用客户端在 `api/client.ts`：`apiGet` / `apiPost` / `apiPut` / `apiPatch` / `apiDelete`
- SSE 客户端在 `api/sse.ts`：`SseClient`，支持 fetch + Bearer + seq 重连 + 指数退避
- 类型定义集中在 `api/types.ts`

## 技术约束

- 不修改后端行为；前端仅消费 API
- 不引入企业级 UI 框架或复杂状态管理
- 项目优先简洁、实用
