# API 接口手册

更新日期：2026-12-04。**以当前代码为准；数量是当日 OpenAPI 快照**：136 个 path、170 个 operation。OpenAPI 由运行中的应用生成，路由装饰器未声明的响应、权限和错误分支不一定完整出现在 schema 中，因此本文同时以路由、依赖和服务实现为准。

旧文档的端点数量和契约检查脚本说明均已失效，不要继续引用。字段级配置范围见 [配置项](../05-配置/配置项.md)，任务、编排和 SSE 的内部语义见 [任务运行时](../03-模块/任务运行时.md)、[Agent 编排](../03-模块/Agent编排.md) 与 [前端架构](../02-架构/前端架构.md)。

## 1. 通用约定

### 1.1 地址、前缀与在线 schema

- 应用入口为 `app.main:app`。HTTP 主机和端口由启动命令决定；本地开发常见基础地址为 `http://127.0.0.1:8000`。
- 除 `/healthz`、`/readyz`、`/v1/*`、`/docs`、`/redoc`、`/openapi.json` 外，业务路径以 `/api` 开头。**没有全局 `/api` 前缀**，各路由器自行声明完整路径。
- 前端开发服务器通常把 `VITE_API_BASE_URL=/api` 的请求代理到后端；后端未额外启用浏览器 CORS。生产跨域与同源代理应由部署层处理。
- Swagger UI 为 `/docs`，ReDoc 为 `/redoc`，OpenAPI JSON 为 `/openapi.json`，三者公开。OpenAPI 的 HTTPBearer 只表示存在 Bearer 输入，不能区分管理员 JWT 与 API Key，也不能表达 scope、白名单和对象归属。

### 1.2 管理 JWT、API Key 与公开访问

`/api/*` 管理端点在路由级或函数级要求**管理员 access JWT**；API Key 不能替代管理员 JWT。`/v1/*` 机器端点要求 `Authorization: Bearer afk_...`，并分别检查 scope。`admin` scope 可绕过普通 scope、模型/Agent/Workflow/task/tenant 白名单及 Run 所有权限制，但不能调用 `/api/*`。

JWT 使用 HS256：

- access token 的 `type` 必须为 `access`，refresh token 必须为 `refresh`，且都必须含 `sub`；access 默认 7200 秒，refresh 默认 604800 秒。
- 系统只有一个由 `AURAFLOW_ADMIN_USERNAME` 指定的管理员；用户 ID 是用户名 SHA-256 的前 32 位。没有多管理员角色体系。
- `AURAFLOW_JWT_SECRET` 缺失时，登录签发和受保护端点校验会返回 `token_invalid`，Web 进程仍可能启动。
- API Key 使用独立的 `AURAFLOW_API_KEY_PEPPER` 计算 HMAC；缺失或不足 16 字节时，创建、认证和校验 Key 返回 503 `api_key_pepper_missing`。数据库只保存前缀和摘要，明文仅在创建时返回一次。

可用 scope：

| scope | 使用位置 |
| --- | --- |
| `models:read` | `GET /v1/models` |
| `chat:write` | `POST /v1/chat/completions` |
| `embeddings:write` | `POST /v1/embeddings` |
| `router:write` | `POST /v1/router/route` |
| `agents:run` | 创建/取消 Agent Run |
| `workflows:run` | 创建/取消 Workflow Run |
| `runs:read` | 查询公共 Run、Workflow Run 和订阅 Run 事件 |
| `admin` | 绕过上述 scope 与资源白名单/所有权检查，不开放管理 JWT 接口 |

空白名单表示不限制。模型、Agent、Workflow、路由 task 白名单分别在创建入口和/或资源访问时检查；`allowed_tenants` 只限制请求中**显式提供的非空 tenant**，不会强制所有请求必须带 tenant。Agent/Workflow 内部实际调用的模型候选还会再次检查模型白名单。公共 Run 的查询、取消和事件要求 `api_key_id` 属于当前 Key；非本人资源通常按 404 处理，避免泄露存在性。

### 1.3 请求 ID、响应头与数据格式

- 每个请求由中间件重新生成 32 位 hex `request_id`，不采用客户端传入的 `X-Request-Id`。
- 所有 HTTP 响应包含 `X-Request-Id` 和 `X-Api-Version: 1`；`/v1/*` 还包含同值的 `X-AuraFlow-Request-Id`。
- 普通请求和响应为 JSON；文档与评测集导入为 `multipart/form-data`；路由日志导出为 `text/csv`；产物下载使用文件响应；SSE 使用 `text/event-stream`。
- 时间格式不完全统一：聊天、任务、配置和多数数据库记录使用 ISO 8601 字符串；管理端 Workflow Run 的 `started_at/finished_at` 是 epoch 秒或 `null`；Lane 的 `acquired_at/enqueued_at` 是 monotonic 时钟值，不是 Unix 时间。
- OpenAPI 中常见的 `422` 是框架自动生成的文档响应。当前 `RequestValidationError` 处理器实际通常把请求体/查询参数校验失败转换为 **HTTP 400**，详见下节。

### 1.4 错误响应：并非全部统一

`ApiError` 和 `RequestValidationError` 使用管理端统一外壳：

```json
{
  "error": {
    "code": "validation_error",
    "message": "请求体校验失败",
    "request_id": "<32-hex>",
    "details": {"errors": []}
  }
}
```

`details` 默认 `{}`；请求校验错误的 `details.errors` 是 Pydantic/FastAPI 错误数组。未知路由和多数 `HttpException` 的 404 也会变成 `not_found`。常见 `ApiError` 映射包括：

| HTTP | code 与含义 |
| --- | --- |
| 400 | `validation_error`：请求校验或业务输入非法；`invalid_slot_type`：互斥槽用于不支持的 Provider |
| 401 | `unauthorized`、`token_expired`、`token_invalid`、`invalid_credentials`、`api_key_invalid`、`api_key_expired` |
| 403 | `api_key_scope_forbidden`、`api_key_model_forbidden`、`api_key_agent_forbidden`、`api_key_workflow_forbidden`、`api_key_task_forbidden`、`api_key_tenant_forbidden` |
| 404 | `not_found`、`model_not_registered` |
| 409 | `conflict`、`provider_in_use`、`model_in_use`、`idempotency_conflict`、`task_not_cancellable`、`task_not_deletable`、`run_not_resumable`、`embedding_space_incompatible`、`embedding_reembed_required` |
| 429 | `api_key_quota_exceeded`：RPM/TPM/并发；`api_key_budget_exceeded`：预算拒绝。`rate_limited` 虽在映射表中，但不代表全局限流已启用 |
| 502 | `internal_error` 或上游模型操作失败；`/v1` chat/embeddings 另有 `model_upstream_error` |
| 503 | `api_key_pepper_missing`、服务/编排/向量层未就绪等 |
| 500 | `internal_error`：未处理异常或部分评测执行失败 |

必须注意以下例外：

1. 许多管理路由直接抛 `HTTPException`。统一处理器对非 404 的该异常使用 `code=internal_error` 和固定“服务内部错误”，**保留原 HTTP 状态但丢弃原 detail**。因此 Agent 配置、Workflow、Prompt、Schedule、Artifact、Gateway、Vector、Workflow Run 等接口的 400/404/409/503 可能仍显示 `internal_error`，不能只按 code 判断具体原因。
2. `PATCH /api/tasks/{task_id}` 缺少 `priority` 或无法转成整数时，直接返回无 `error` 外层的 `{"code":"validation_error","message":"..."}` 和 HTTP 400。
3. `POST /api/tasks` 的 Workflow 分支在编排服务未装配时返回 503：`{"code":"internal","message":"编排服务未就绪"}`。
4. `/v1/chat/completions` 和 `/v1/embeddings` 在端点内捕获的错误使用 OpenAI 风格：`error.message/type/code/request_id`，没有 `details`。但进入端点前的请求模型校验以及未被其捕获的异常仍可能走全局外壳。
5. `/v1/models`、`/v1/router/route`、公共 Agent/Workflow Run 的 `ApiError` 通常直接走全局 `error` 外壳，**不能声称所有 `/v1` 错误都是 OpenAI 格式**。
6. SSE 建连并输出响应头后，错误只能表现为流中的 `error` 事件，不能再改变 HTTP 状态。

### 1.5 幂等范围

| 入口 | 行为 |
| --- | --- |
| `POST /api/chat/sessions/{session_id}/messages` | 读取 `Idempotency-Key`，仅保存在 ChatService **进程内 dict**；比较 `session_id + content + search_mode`。一致时 200 返回原 `message_id`，不一致 409；重启后不保证幂等 |
| `POST /api/tasks` 的普通 Agent 分支 | 持久化到 Task 幂等字段；管理端作用域为 `default`。请求哈希包含合并配置后的 `agent_id/tier/input/timeout_s/scheduled_at/priority/model_overrides`。一致返回原任务和 200，不一致 409 |
| `POST /v1/agents/{agent_id}/runs` | 同样持久化，但作用域为 `api_key_id`，不同 Key 的相同键互不影响；重放 200，新运行 202 |
| `POST /v1/workflows/{workflow_id}/runs` | 按 `api_key_id + Idempotency-Key` 查询 WorkflowRun；比较 Workflow 和完整 input。一致 200，不一致 409；并发唯一约束也会触发相同检查 |
| 其他端点 | 不承诺 `Idempotency-Key` 语义，包括管理端 Workflow 启动、Schedule run-now、Retry、Replay、PATCH/DELETE 等 |

未提供幂等键时，服务端也会为普通 Task 生成内部唯一键，但不会据此合并重复请求。

### 1.6 分页、写操作状态码与 Key 配额

- 列表没有统一 envelope。任务、文档、路由日志、样本、API Key 用量等通常为 `items/total/limit/offset`；Agent、Provider、模型、Prompt、Workflow、Schedule 等多为不分页的 `items/total` 或仅 `items`。
- 创建操作常见 201，但 Agent 配置和 Prompt 创建是 200，评测版本 apply/rollback 是 201，公共 Run 新资源是 202。幂等重放可能为 200。
- 删除常见 `{"ok":true}`、`{"deleted":true}` 或带资源 ID 的对象；个别 DELETE 对不存在 ID 仍返回成功，以下逐端点说明。
- API Key 的 `0` 限额通常表示不限制。RPM 根据最近 60 秒已记录且 `status_code > 0` 的用量计数；TPM 根据最近 60 秒 Token 加本次 `max_tokens` 估算；并发配额是当前**进程内**活动 Lease 数，不是跨进程全局计数。
- Token 预算与金额预算是“或”关系，任一达到上限即耗尽；`day/month` 按 UTC 自然日/自然月重置，`total` 不按周期重置。`reject` 直接拒绝；`allow_overage` 记录告警并放行；`local_only` 在预算耗尽时只允许 `ollama/llamacpp` 候选，云候选拒绝。每个实际模型候选调用前还会重新读取预算与模型白名单。
- 公共 Chat/Router 在请求结束按 `request_id` 汇总成功模型调用；后台 Agent 按 `call_id` 幂等写入，避免 Worker 重试重复扣减。金额来自模型注册表的每百万输入/输出 Token 价格；`estimated=true` 表示估算用量。

---

## 2. 系统、认证与健康（5 个操作）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/healthz` | 公开 | 存活探针；进程可响应即 200 `{"status":"ok"}` |
| GET | `/readyz` | 公开 | 检查 `ollama`、`ollama_embed`、`searxng`、`sqlite` 和可用内存；成功 200 `status=ready`，否则 503 `status=not_ready` 并给 `reasons`。响应含 `dependencies/mem_available_mb` |
| GET | `/api/system/health` | JWT | 返回 `status/version/uptime_s/dependencies`；依赖非 ok 时 `status=degraded`，HTTP 仍为 200 |
| POST | `/api/auth/login` | 公开 | JSON `username/password`；返回 `access_token/refresh_token/token_type=bearer/expires_in`；凭据错误 401 `invalid_credentials` |
| POST | `/api/auth/refresh` | 公开，但校验 refresh JWT | JSON `refresh_token`；重新签发 access + refresh；过期/非法分别为 401 `token_expired/token_invalid` |

`/readyz` 使用配置中的旧服务地址探活，不遍历数据库中的 Provider 列表；依赖状态为 `ok/error`，内存不足原因是 `mem_available_low`。

## 3. Agent 与配置实例（7 个操作）

### 3.1 内建 Agent

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/agents` | JWT | 返回 `items/total`；列表项含 `name/version/description/execution_mode/default_model_profile/allow_cloud/estimated_duration_ms/resource_level/status/resource_class/supports_batch/roles_used/provider/min_interval_s/category` |
| GET | `/api/agents/{agent_id}/configs` | JWT | Agent 必须已注册；返回该 Agent 的配置 `items/total`，字段含 `id/key/name/agent_id/enabled/params_json/model_overrides_json/schedule_json/tier/priority/timeout_s/updated_at`；未知 Agent 404 |
| GET | `/api/agents/{agent_id}` | JWT | Agent 摘要及 `input_schema/output_schema/config_schema/config_defaults`；未知 Agent 404 |

没有 `POST /api/agents/{id}/run`；普通执行入口是 `POST /api/tasks`。

### 3.2 Agent 配置实例

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/agent-configs` | JWT | 返回全部实例 `items`，无 `total`；字段同上 |
| POST | `/api/agent-configs` | JWT | **HTTP 200**。必填 `key/name/agent_id`；可传 `params` 对象、兼容字段 `defaults_json`、`enabled/model_overrides_json/schedule_json/tier/priority/timeout_s`。合并 `config_defaults` 并按简化 schema 校验；返回 `id/key/params`。缺字段、JSON 非法或 schema 错误为 400，未知 Agent 404 |
| PUT | `/api/agent-configs/{config_id}` | JWT | 可更新 `name/params/model_overrides_json/schedule_json/tier/priority/timeout_s/enabled`；`params` 是整体替换而非字段级 patch。无有效更新返回 `{"ok":true}`；不存在 404，参数/schema 错误 400 |
| DELETE | `/api/agent-configs/{config_id}` | JWT | 存在非 `completed/failed/cancelled` 的关联 Task 时 409；否则删除并返回 `{"ok":true}`。当前未先检查 ID 是否存在，删除不存在的 ID 也返回成功 |

## 4. 对话 Chat（7 个操作）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| POST | `/api/chat/sessions` | JWT | 可空请求体或 `title`（默认“新对话”）；201 返回 `id/title/message_count/created_at` |
| GET | `/api/chat/sessions` | JWT | `limit` 1–200，默认 50；返回会话数组，每项含 `id/title/message_count/created_at/updated_at`，按更新时间倒序 |
| POST | `/api/chat/sessions/{session_id}/messages` | JWT | `content` 非空，`search_mode=auto/none/force_search`；支持幂等键。新消息 201、重放 200，返回 `message_id/session_id/status/search_mode`；会话不存在 404，幂等内容冲突 409 |
| GET | `/api/chat/sessions/{session_id}/messages` | JWT | 按创建顺序返回消息数组：`id/role/content/status/model/search_mode/citations/prompt_tokens/completion_tokens/created_at`；会话不存在 404 |
| DELETE | `/api/chat/sessions/{session_id}` | JWT | 删除消息、事件和会话，并取消该会话在途生成；返回 `deleted/session_id`；不存在 404 |
| GET | `/api/chat/sessions/{session_id}/debug` | JWT | 返回 `session` 和 `entries`；每条 entry 含 `message` 与完整 `events`，事件为 `seq/ts/event/payload`；不存在 404 |
| GET | `/api/chat/messages/{message_id}/events` | JWT | SSE 订阅 assistant 消息；仅使用 `Last-Event-ID` 重连；消息不存在 404，响应含 `X-Event-Protocol-Version: 1.0` |

发送消息会创建用户消息、assistant 消息及关联 Task/Run。SSE 的具体事件与重连见第 16 节。

## 5. 任务、产物、批处理与调度（22 个操作）

### 5.1 普通 Task 与 Workflow 启动（14 个 Task 操作）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| POST | `/api/tasks` | JWT | 普通 Agent 或 Workflow 启动，见下；普通新建 201、幂等重放 200，Workflow 分支 202 |
| GET | `/api/tasks` | JWT | 可选 `status/agent_id/tier/schedule_id`；`limit` 1–100 默认 20，`offset≥0`；返回 `items/total/limit/offset` 和任务摘要 |
| GET | `/api/tasks/queue` | JWT | 当前进程内有序队列快照 `items/total`；条目含 `position/task_id/tier/priority/enqueued_at/waiting_s` |
| POST | `/api/tasks/{task_id}/jump` | JWT | 仅 `queued` 可插队；返回 `task_id/priority/moved`。若队列中找不到且为 scheduled tier，会退化为降低 DB priority；其他情况 400 |
| PATCH | `/api/tasks/{task_id}` | JWT | JSON 必须含可转整数的 `priority`；更新 DB，若 queued 且实际从内存队列移除则重排；返回 `task_id/priority/requeued`。字段错误为上述非统一 400 外壳 |
| GET | `/api/tasks/{task_id}` | JWT | 返回任务输入、状态、优先级、调度/租约/心跳/取消/进度、`workflow_id/step_seq` 和 `runs`；每个 run 含 `run_id/seq/status/agent_version/model_profile/error_type/retry_count/started_at/finished_at/output/steps`；不存在 404 |
| DELETE | `/api/tasks/{task_id}` | JWT | 仅 `completed/failed/cancelled`；级联清理 Run、步骤、checkpoint、产物、事件和批处理台账并删除产物文件。非终态 409 `task_not_deletable`；返回 `task_id/deleted/runs/artifacts` |
| POST | `/api/tasks/{task_id}/cancel` | JWT | queued/scheduled 通常同步 `cancelled`；running 先持久化取消意图，可能返回 `cancelling`。终态或状态竞争失败 409 `task_not_cancellable` |
| POST | `/api/tasks/{task_id}/runs/{run_id}/resume` | JWT | 从指定 run 的 checkpoint 创建新 run 并入队；run 不属于 Task 为 404，无 checkpoint、任务仍活动或已有活动 run 为 409 `run_not_resumable`；返回新 `run_id/status=created` |
| GET | `/api/tasks/{task_id}/events` | JWT | SSE 订阅**最新 run**；支持 `Last-Event-ID`；Task 不存在 404。等待约 10 秒仍无 run 时直接结束；恢复 Run 后需重新连接以跟随新 run |
| GET | `/api/tasks/{task_id}/artifacts` | JWT | 先确认 Task 存在，返回 `items/total`；每项含 `artifact_id/run_id/kind/content_hash/size/meta/created_at/download_url`，文件缺失时 `size=0` |
| GET | `/api/tasks/{task_id}/batch-items` | JWT | 可选 `status`；`limit` 1–500 默认 50，`offset≥0`；返回 `items/total/limit/offset/summary` |
| POST | `/api/tasks/{task_id}/batch-items/retry-failed` | JWT | 将全部 failed 条目重置 pending 并重新入队，已完成项不重复；仅终态 Task，且必须有可重置项；返回 `task_id/reset/status=queued`，否则 400 |
| POST | `/api/tasks/{task_id}/batch-items/{item_key}/retry` | JWT | 只重置指定 failed 条目并重新入队；响应和限制同上 |

创建 Task 的 JSON 字段：

- `agent_id` 与 `workflow_id` 至少一个；Workflow 模式不能同时传 `agent_id`。
- `input` 必须是 object，默认 `{}`；`config_id` 可引用属于该 Agent 的配置实例，其 params 作为默认值，显式 input 优先。
- `tier=interactive|background|scheduled`，默认 `background`；`timeout_s≥1`，默认 600。
- `scheduled_at` 为 ISO 8601；无时区按 `Asia/Shanghai` 解释。仅 `tier=scheduled` 可传，且必须晚于当前时间。配置实例可能在后台分支覆盖 tier/timeout/priority。
- 普通摘要含 `task_id/type/agent_id/tier/status/priority/scheduled_at/available_at/created_at/started_at/finished_at/progress`。
- Workflow 分支忽略这里的 `tier/scheduled_at/timeout_s` 对整条链的控制，使用 Workflow 自身超时；成功启动返回 202 和 `run_id/workflow_id/status/step_count` 等编排结果。

### 5.2 产物元数据与下载（2 个操作）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/artifacts/{artifact_id}` | JWT | 可选 `preview=false`；返回产物元数据和 `download_url`。`preview=true` 时，UTF-8 文本截取前 200000 字符，并返回 `preview_truncated`；非文本 `preview` 为空字符串 |
| GET | `/api/artifacts/{artifact_id}/download` | JWT | 安全校验存储路径后下载；`batch_output` 为 JSON，`batch_report` 为 Markdown，其他类型按扩展名或 octet-stream；含 `X-Content-Type-Options: nosniff` |

Artifact 不存在为 404；存储路径越界为 400，文件丢失为 404。由于这些路由使用 `HTTPException(detail=...)`，错误 code/message 可能被全局处理器替换，见 1.4。当前**没有** `GET /api/artifacts` 列表端点，任务产物应从 Task 子资源获取。

### 5.3 调度计划（6 个操作）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/schedules` | JWT | 返回 `items`，无 total；含 `id/target_type/agent_id/workflow_id/config_key/cron/timezone/overlap_policy/enabled/status/tier/priority/timeout_s/input/window_start/window_end/next_run_at/last_run_at/last_run_id/last_run_type/last_task_id/created_at/updated_at` |
| POST | `/api/schedules` | JWT | 201。`agent_id` 与 `workflow_id` 二选一；必填 `cron`。可传 `timezone`（默认 Asia/Shanghai）、`overlap_policy=skip\|queue`、`enabled`、`input`、`config_key`、`tier/priority/timeout_s`、`window_start/window_end`；返回完整 Schedule |
| GET | `/api/schedules/{schedule_id}` | JWT | 返回单个 Schedule；不存在 404 |
| PATCH | `/api/schedules/{schedule_id}` | JWT | 可改 cron/timezone/overlap、目标、config_key、tier/priority/timeout、时间窗、input、enabled；重算下次运行并注册/移除 APScheduler job；返回完整对象 |
| DELETE | `/api/schedules/{schedule_id}` | JWT | 删除计划并移除调度 job；返回 `id/deleted=true`；不存在 404 |
| POST | `/api/schedules/{schedule_id}/run-now` | JWT | 立即触发一次；`force=true` 的内部调用会忽略暂停、时间窗和 overlap skip。Agent 返回 `status=queued,task_id`，Workflow 返回 `status=running,run_id`；也可能为 `outside_window/skipped_overlap/paused/missing` 等普通触发结果 |

Agent 的 tier/priority/timeout/config_key 只对 Agent 目标有意义；Workflow 目标会忽略这些执行参数。cron 为五段 crontab；错过的周期不补跑。

## 6. Workflow 与单次运行（11 个操作）

### 6.1 Workflow 定义（7 个操作，均 JWT）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/workflows` | 管理 JWT | 返回 `items/total`，每项为定义摘要及 `step_count` |
| POST | `/api/workflows` | 管理 JWT | 201；必填 `name`，`key` 可自动生成；key 为 2–64 位小写字母/数字/`-/_`。可传 `description/enabled/on_failure=stop\|continue/timeout_s/steps`。**steps 必须是非空数组**；返回 `id/key/step_count`。key 冲突 409，校验失败 400 |
| GET | `/api/workflows/{workflow_id}` | 管理 JWT | 返回摘要、`step_count` 和 `steps`；步骤含 `id/seq/step_type/agent_id/code/config_id/condition/input_map/params/model_overrides`；不存在 404 |
| PUT | `/api/workflows/{workflow_id}` | 管理 JWT | 可更新 `name/description/enabled/on_failure/timeout_s`；仅当 `steps` 非 `null` 时校验并全量替换，空数组不合法；成功 `{"ok":true}` |
| DELETE | `/api/workflows/{workflow_id}` | 管理 JWT | 删除 Workflow 及其步骤定义，返回 `{"ok":true}`；不存在 404。不提供 WorkflowRun 删除端点 |
| POST | `/api/workflows/{workflow_id}/run` | 管理 JWT | 请求体可省略或为 `{"input":{...}}`；校验存在、启用和非空步骤后异步启动，返回 `run_id/workflow_id/status/step_count` 等；停用或无步骤 400，不存在 404，编排服务未装配 503 |
| GET | `/api/workflows/{workflow_id}/runs` | 管理 JWT | 可选 `status`；`limit` 默认 50、`offset` 默认 0（未在 Query 中限制范围）。返回 `items/tasks/total/limit/offset`；`items` 为当前页 WorkflowRun，`tasks` 只含当前页 run 关联的子 Task 及最新 output |

步骤规则：

- `step_type=agent|python`，默认 agent。Agent 步骤必须有已注册 `agent_id`；`config_id` 若提供，必须存在且属于同一 Agent。Python 步骤必须有非空 `code`，不需要 Agent/config。
- `condition` 是 object，例如 `{"$.input.enabled":true}`，所有路径期望值相等才执行，否则记为 skipped。
- `input_map` 支持 `$.input.x`、`$.steps.<seq>.output.y`、`$.prev.output.z`；`params` 覆盖配置实例参数，`model_overrides` 按逻辑模型角色覆盖。
- Python 通过给 `result` 赋值产生 object 输出；可用 `input/steps/prev`，标准输出尾部可进入 `stdout`。这是高可信管理代码执行能力，不应暴露给不可信调用方。
- `on_failure=stop|continue`；`timeout_s` 控制整条链的 deadline，子 Task 仍受自身 timeout 限制。

### 6.2 单次 WorkflowRun（4 个操作，均 JWT）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/workflow-runs/{run_id}` | 管理 JWT | 返回 `run_id/workflow_id/workflow_name/status/input/steps/error/current_step_seq/attempt/cancel_requested/lease_owner/lease_expires_at/heartbeat_at/started_at/finished_at`，并附加 `tasks` 与 `step_runs`。后者含 `seq/step_type/agent_id/task_id/status/input/output/error/attempt/started_at/finished_at/duration_ms`；不存在 404，服务未就绪 503 |
| GET | `/api/workflow-runs/{run_id}/diagnose` | 管理 JWT | 返回 `run_id/status/current_step_seq/lease_owner/issues/healthy`；issues 可指出 step/task/run 终态不一致及 Workflow 租约过期；不存在 404 |
| POST | `/api/workflow-runs/{run_id}/cancel` | 管理 JWT | running 时持久化取消并传播到子 Task，返回 `run_id/status=cancelling`；已 cancelled 再取消返回 `status=cancelled`；其他终态 400，不存在 404 |
| POST | `/api/workflow-runs/{run_id}/retry` | 管理 JWT | 从首个失败/未完成步骤重试，复用已成功和 skipped 步骤上下文，创建**新 WorkflowRun**；返回新 `run_id/status=running/retry_from_seq`。running 不能重试，无步骤记录或无失败步骤为 400，定义已删除/不存在为 404 |

## 7. 文档与知识库（5 个操作，均 JWT）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/documents` | 管理 JWT | 可选 `status/tag`；`limit` 1–100 默认 20、`offset≥0`；返回 `items/total/limit/offset`，条目含 `document_id/filename/kind/status/tags/chunk_count/created_at` |
| POST | `/api/documents` | 管理 JWT | `multipart/form-data`：必填 `file`，可选逗号分隔 `tags`。201 返回 `document_id/filename/status`，并创建后台 document 解析任务。不支持类型或超过大小限制为 400；向量空间不兼容为 409 `embedding_space_incompatible` |
| DELETE | `/api/documents/{document_id}` | 管理 JWT | 删除文档、分块、上传文件及 FTS 记录；返回 `document_id/deleted=true`；不存在 404 |
| GET | `/api/knowledge/embedding-paths` | 管理 JWT | 返回知识入库、知识检索和路由向量三条 embedding 路径的实际配置、维度与兼容性；具体可切换性和状态以响应为准 |
| POST | `/api/knowledge/search` | 管理 JWT | `query` 非空，`top_k` 1–20 默认 3，可选 `embedding_model`；返回 `items`，每项含 `chunk_id/document_id/text/score/position`。向量空间不兼容时 409 `embedding_space_incompatible`，不会把新旧向量混合做 top-k |

支持 `.md/.markdown/.txt/.pdf`，受知识类型与大小配置约束；文档状态通常为 `uploaded → parsing → ready/failed`。FTS 是关键词分支，不等于通用 Chat 已自动接入知识库 RAG。

## 8. Provider、模型注册表与生命周期（14 个操作，均 JWT）

### 8.1 Provider（5 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/providers` | 管理 JWT | 返回 `items/total`；含 `key/name/type/base_url/api_key/enabled/timeout_s/health/last_check_at/last_error/model_count`；`api_key` 为掩码 |
| POST | `/api/providers` | 管理 JWT | 201；`key` 1–64 位字母/数字/`_/-`，`name` 1–128，`type=ollama\|llamacpp\|openai_compat`，`base_url`，可选 `api_key/enabled`，`timeout_s` 1–600 默认 60。base URL 去尾部 `/`；key 重复 409 |
| PATCH | `/api/providers/{provider_key}` | 管理 JWT | 可更新 `name/type/base_url/enabled/timeout_s/api_key`；`api_key` 空/null 表示不变，非空覆盖；返回更新后的 Provider；不存在 404 |
| DELETE | `/api/providers/{provider_key}` | 管理 JWT | 仍有注册模型时 409 `provider_in_use`；否则返回 `{"ok":true}`；不存在 404 |
| POST | `/api/providers/{provider_key}/test` | 管理 JWT | 无请求体；执行 ping，并在成功时尝试拉取模型数。返回 `ok/latency_ms/model_count/error` 并刷新健康缓存；候选列表失败不改变 ping 成功结论 |

### 8.2 模型注册表（6 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/model-registry` | 管理 JWT | 可选 `role` 精确过滤；返回 `items/total`，含 Provider 摘要、`key/model_id/display_name/role/tags/enabled/context/params_b/quant/dim/capabilities/temperature/max_tokens/keep_alive/slot_type/provider_extra_json/input_cost_per_million/output_cost_per_million/notes/时间` |
| POST | `/api/model-registry` | 管理 JWT | 201；`key` 1–64 位字母/数字/`_.-`，必填 `provider_key/model_id/role`。还可传 `display_name/tags/enabled/context/params_b/quant/dim/capabilities/temperature/max_tokens/keep_alive/slot_type/provider_extra_json/input_cost_per_million/output_cost_per_million/notes`。同 Provider 下 model_id 唯一；Provider/key 不存在或冲突分别 404/409 |
| PATCH | `/api/model-registry/{model_key}` | 管理 JWT | 可更新 Provider、model_id、展示、角色、标签、启用、上下文、维度、推理参数、槽位、扩展 JSON、价格和备注等；未提供或 null 默认不改。`clear_fields` 可显式清空允许字段，如 `dim`；非法清空字段或角色/dim 组合为 400 |
| DELETE | `/api/model-registry/{model_key}` | 管理 JWT | 被当前或默认角色锚点 primary/fallback 引用时 409 `model_in_use`；否则 `{"ok":true}` 并使 warmup 缓存失效 |
| POST | `/api/model-registry/import-candidates` | 管理 JWT | body `provider_key`；实时获取候选，仅返回 `items[{model_id,display_name}]/total`，**不自动注册或分类**；Provider 不存在 404，上游失败 502 |
| POST | `/api/model-registry/{model_key}/test` | 管理 JWT | 无请求体。embedding 发送空字符串探测/回写 dim；chat 发送 `max_tokens=1` 对话。成功返回 `ok/latency_ms`；维度不符为 200 `ok=false,reason=dim_mismatch,dim,expected`；Provider 异常为 200 `ok=false,reason=provider_error,error,latency_ms`；未注册/禁用 404 |

角色枚举为 `fast/general/reasoning/embedding/decision/cloud/other`，不含 `chat`；`chat` 是运行时设置中的对话锚点。`role=embedding` 必须有 `dim`，非 embedding 不允许保留 `dim`；`slot_type=exclusive` 仅允许 ollama/llamacpp Provider。温度范围 0–2、top 等其他范围以 schema 为准；`provider_extra_json` 应为合法 JSON object 字符串。

### 8.3 运行状态与生命周期（3 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/models` | 管理 JWT | 返回 `groups/group_order/group_labels/ollama_reachable/ollama_error`；只展示已注册模型，每项含 `name/profile_key/group/slot/slot_capacity/loaded/can_load/status/capabilities/details` 等。Provider 探活缓存约 30 秒，`ollama_*` 是历史字段名，实际汇总所有启用 Provider |
| POST | `/api/models/{ident}/load` | 管理 JWT | `ident` 可为 registry key 或真实 model_id；可选 body `keep_alive/timeout_s`。成功 `ok/name/loaded/slot_type`；无生命周期能力时 200 `ok=false,reason=provider_no_lifecycle`；未注册 404，上游失败 502 |
| POST | `/api/models/{ident}/unload` | 管理 JWT | 可选 body `timeout_s`；成功 `ok=true/name/loaded=false`；无生命周期返回 `provider_no_lifecycle`；llama.cpp router 无法手动卸载时返回 200 `ok=false,reason=router_no_unload,message`；其他失败 502 |

当前 load/unload 路由没有把可选 `timeout_s` 下传到 warmup/unload 实现。

## 9. 路由、向量管理与路由评测（56 个操作，均 JWT）

### 9.1 管理端路由判定（1 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| POST | `/api/router/route` | 管理 JWT | body `state` 非空、可选 `task`（缺省 `general_chat`）。返回 `intent/confidence/probabilities/fallback/source/model/low_confidence/vector_hit/vector_id/elapsed_ms/trace`；`source=decision\|generative\|vector\|blacklist`。只判定，不搜索、不回答 |

### 9.2 Task、在线测试（5 个）

| 方法 | 完整路径 | 鉴权 | 主要参数与响应 |
| --- | --- | --- | --- |
| GET | `/api/vector/tasks` | 管理 JWT | 返回 TaskInfo 数组：`task/tenant/label_set/label_descriptions/sim_th/gap_th/sample_count/max_samples/enabled/quarantined/observing/sample_share/params` 等 |
| POST | `/api/vector/tasks` | 管理 JWT | body `task`、`tenant=default`、`label_set=[]`、`label_descriptions={}`、可选 `max_samples`；新建或更新基础信息并返回 TaskInfo |
| GET | `/api/vector/tasks/{task}/window` | 管理 JWT | 返回阈值自适应滑窗统计；task 不存在 404 |
| PATCH | `/api/vector/tasks/{task}` | 管理 JWT | body `enabled` 布尔值；返回更新后的 TaskInfo；不存在 404 |
| POST | `/api/vector/test` | 管理 JWT | body `tenant=default`、必填 `task`、`state`；在指定作用域执行真实路由但强制 `allow_writeback=false`，返回 RouteResult；task 不存在 404，向量空间不兼容 409，路由服务不可用 503 |

### 9.3 路由日志、反馈与指标（5 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/vector/logs` | 管理 JWT | 可选 `tenant/task/stage/since/hit/q`；`limit` 1–500 默认 50、`offset≥0`；返回 `items/total/limit/offset`。route_log 不可查时 503 |
| GET | `/api/vector/logs/{route_id}/replay` | 管理 JWT | 按日志原文和 task 重新路由，返回新 RouteResult；日志不存在 404，路由服务不可用 503 |
| GET | `/api/vector/logs/export` | 管理 JWT | 可选 `tenant/task/stage`；`limit` 1–50000 默认 5000；返回 `text/csv` 附件 `vector_route_log.csv`。不支持 `q/hit/since/offset` |
| POST | `/api/vector/logs/{route_id}/feedback` | 管理 JWT | body `feedback=correct\|misrouted\|none`（默认 misrouted）、可选 `correct_label/apply_override=false`；`none` 用于清除反馈。misrouted 必须给 correct_label；apply_override 时把原文写成 protected override；返回更新后的 RouteLogItem。文本过长 413，向量化失败 502，空间不兼容 409 |
| GET | `/api/vector/metrics` | 管理 JWT | `range=24h\|7d\|30d` 默认 24h，`bucket=1h\|1d`，可选 `task`；返回 `range/bucket/since/overview/previous/buckets`。overview 含 `total/hit_rate/misroute_rate/p50_ms/p95_ms/errors/writeback`；非法 range/bucket 400，日志表不可用 503 |

### 9.4 参数配置（6 个）

| 方法 | 完整路径 | 鉴权 | 主要参数与响应 |
| --- | --- | --- | --- |
| GET | `/api/vector/params/meta` | 管理 JWT | 可选 `task`；返回 ParamItem 数组，与 `/params` 使用同一序列化 |
| GET | `/api/vector/params` | 管理 JWT | 可选 `task`；返回 `key/value/default/source/group/label/kind/description/minimum/maximum/step/readonly/deprecated/advisory` |
| PUT | `/api/vector/params` | 管理 JWT | body `values` 对象、可选 `task`；校验类型、范围和 readonly 后保存；task 存在写 task 覆盖，否则写全局；返回更新后的 ParamItem 数组 |
| POST | `/api/vector/params/clear` | 管理 JWT | body `keys[]`、可选 `task`；删除指定 task/global 覆盖，只读键的残留覆盖也允许清除；返回参数数组 |
| GET | `/api/vector/params/{task}` | 管理 JWT | 校验 task 后返回该 task 视角参数，等价于 `GET /params?task=...` |
| PUT | `/api/vector/params/{task}` | 管理 JWT | 强制以路径 task 覆盖 body.task，再复用全局 PUT；body 需含 `values` |

`source=task|global|default`；`readonly=true` 的键不能通过 PUT 修改，`deprecated/advisory` 仅表示展示和决策状态，不应自动视为当前有效规则。

### 9.5 样本、隔离、墓碑与覆盖（10 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/vector/samples` | 管理 JWT | 可选 `task/status/source/protected/observing/q`；`limit` 1–500 默认 50、`offset≥0`；返回 `items/total/limit/offset`，total 为过滤后、分页前数量 |
| POST | `/api/vector/samples/tombstone-batch` | 管理 JWT | body `task`、`pattern` 1–500 字符；按模式批量墓碑并刷新索引，返回 `{"removed":N}`；task 不存在 404 |
| GET | `/api/vector/quarantine` | 管理 JWT | 可选 `task`；不传则遍历全部 task，返回隔离 SampleItem 数组 |
| POST | `/api/vector/quarantine/{sample_id}/restore` | 管理 JWT | 可空 body 或 `{"label":"新标签"}`；恢复并刷新索引，返回样本；不存在 404 |
| POST | `/api/vector/quarantine/{sample_id}/tombstone` | 管理 JWT | 永久墓碑并返回 `{"deleted":true}`；不存在 404 |
| POST | `/api/vector/quarantine/{sample_id}/blacklist` | 管理 JWT | 根据样本文本规范化并 upsert 黑名单，返回 `tenant/task/normalized/label`；样本不存在 404 |
| POST | `/api/vector/samples/{sample_id}/quarantine` | 管理 JWT | 可空 body；`reason` 最长 200，默认 `manual_report`；隔离并返回更新后的样本 |
| POST | `/api/vector/samples/{sample_id}/restore` | 管理 JWT | 从隔离区恢复，不接受 label body；样本不存在或已永久删除 404 |
| DELETE | `/api/vector/samples/{sample_id}` | 管理 JWT | 永久墓碑并把文本 hash 拉黑，返回 `{"deleted":true}`；不是仅从列表隐藏 |
| POST | `/api/vector/overrides` | 管理 JWT | body `task`、`tenant=default`、非空 `text/label`；实时向量化并写入 protected override，返回 SampleItem；task 不存在 404，文本过长 413，向量化失败 502，空间不兼容 409 |

样本项包含 `id/task/text/label/status/protected/source/hit_count/last_hit_at/created_at/active_days/consistency/confirmations/quarantine_reason/weight/supersedes/suggested_label/quarantined_at`。

### 9.6 黑名单（3 个）

| 方法 | 完整路径 | 鉴权 | 主要参数与响应 |
| --- | --- | --- | --- |
| GET | `/api/vector/blacklist` | 管理 JWT | 返回全部 `tenant/task/normalized/label` 条目 |
| PUT | `/api/vector/blacklist` | 管理 JWT | body 同黑名单条目；服务端再次规范化 `normalized`，upsert 后返回该项 |
| DELETE | `/api/vector/blacklist` | 管理 JWT | Query 必填 `task/normalized`，可选 `tenant=default`；返回 `{"deleted":true}`，条目不存在通常也成功 |

### 9.7 健康、统计与索引维护（7 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、响应与注意事项 |
| --- | --- | --- | --- |
| POST | `/api/vector/admin/reset-threshold` | 管理 JWT | 可空 body 或 `{"task":"..."}`；重置全局或指定 task 的自适应阈值，返回 `{"reset":[...]}` |
| POST | `/api/vector/admin/rebuild` | 管理 JWT | 调用 `ensure_index()`；返回 `indexed/backend`，其中 indexed 只统计 active 样本。不会重新 embedding 全库 |
| POST | `/api/vector/admin/flush` | 管理 JWT | 立即写回 embedding 与 registry JSON，返回 `{"flushed":true}` |
| POST | `/api/vector/admin/restore-backend` | 管理 JWT | 当前直接复用 admin rebuild，返回 `indexed/backend`；不会把配置恢复为 numpy 或改写 properties |
| GET | `/api/vector/stats` | 管理 JWT | 返回路由命中率、延迟、隔离/样本计数、来源和趋势等汇总；route_log 查询失败时按空日志继续 |
| GET | `/api/vector/health` | 管理 JWT | 返回 `tasks/total_samples/sample_requests/hit_rate/avg_elapsed_ms`；样本排除 tombstone，路由日志最多取最近 500 条，查询失败按空处理 |
| POST | `/api/vector/reindex` | 管理 JWT | 调用 `ensure_index()`，返回 `indexed/backend`；此处 indexed 使用全部 `iter_items()`，可能含非 active 状态，口径与 admin rebuild 不同 |

### 9.8 路由评测、Badcase、版本、灰度与影子（19 个，均 JWT）

评测运行使用创建运行时的样本快照，固定 stable 或指定配置快照，`allow_writeback=false`、不写线上 route_log，并跳过线上灰度；这是**同步执行**接口。

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/router-evaluation/sets` | 管理 JWT | 返回 `items`；评测集含 `id/name/task/sample_count/source/created_at` |
| POST | `/api/router-evaluation/sets` | 管理 JWT | 201；`name`、`task=general_chat`、`samples[]`；样本可用 `input` 或 `text`，`expected_label` 或 `label`，可选 tags/source；返回 `id/sample_count` |
| POST | `/api/router-evaluation/sets/import` | 管理 JWT | 201；`multipart/form-data` 必填 `file`，可选 query/form `task/name/set_id`。UTF-8 CSV/JSON，上限读取前 10,000,000 字节；指定 set_id 时追加。返回评测集字段和 `imported_count`；格式/样本错误 400 |
| GET | `/api/router-evaluation/sets/{set_id}` | 管理 JWT | 返回单个评测集元数据；不存在 404 |
| GET | `/api/router-evaluation/sets/{set_id}/samples` | 管理 JWT | `limit` 1–10000 默认 500；返回 `items/total`，样本含 `id/input/expected_label/tags/source`；set 不存在 404 |
| POST | `/api/router-evaluation/sets/{set_id}/samples` | 管理 JWT | 201；body `input/expected_label/tags[]`；返回 `id/sample_id/set_id/added=1/sample_count` |
| POST | `/api/router-evaluation/badcases` | 管理 JWT | 201；可传 `set_id` 或 `evaluation_set_id`，以及 `route_log_id`、`run_id + sample_id/input` 或显式 `input + expected_label/correct_label`；可选 `task/tags/actual_label/reason`。未指定集时查找或创建 `badcases:{task}`；返回 `sample_id/set_id/source=badcase/sample_count`。只有显式调用才入集，自动写回不会进入固定评测集 |
| POST | `/api/router-evaluation/runs/{set_id}` | 管理 JWT | 同步执行；query `config_version` 或 body `config_version/version`（数字版本或 ID）。成功返回 `id/status=completed/metrics/results`；空集或目标版本不存在 404；执行异常时 Run 落 failed，并返回 500 `internal_error` |
| GET | `/api/router-evaluation/runs` | 管理 JWT | 可选 `set_id`；`limit` 1–500 默认 100；返回 `items`，列表中 `results=[]`，不含完整逐样本结果 |
| GET | `/api/router-evaluation/runs/{run_id}` | 管理 JWT | 返回 `id/set_id/evaluation_set_id/config_version_id/status/metrics/results/error/created_at/finished_at`；不存在 404 |
| GET | `/api/router-evaluation/runs/{run_id}/metrics` | 管理 JWT | 返回 `run_id/status/metrics/error`；不存在 404 |
| GET | `/api/router-evaluation/versions` | 管理 JWT | 返回配置版本 `items`，按 version 倒序；每项含 `id/version/snapshot/diff/operator/source/action/created_at`，apply/rollback 还可能含 target 信息 |
| POST | `/api/router-evaluation/versions` | 管理 JWT | 201；可传完整 `snapshot`、`operator/source`；省略 snapshot 时保存当前运行时配置。校验并规范化后计算与上一版 diff；返回新版本 |
| GET | `/api/router-evaluation/versions/{version_ref}` | 管理 JWT | `version_ref` 为数字版本号或版本 ID；返回快照和 diff；不存在 404 |
| POST | `/api/router-evaluation/versions/{version_ref}/apply` | 管理 JWT | 201；可空 body 或 `operator`。校验并应用目标快照，再生成 `source=apply:<target>` 的新版本；返回新版本字段、`applied_version` 和 `current` |
| POST | `/api/router-evaluation/versions/{version_ref}/rollback` | 管理 JWT | 201；可传 `operator/task/stop_rollout`（默认 true）。应用历史快照并生成 `rollback:<target>` 新版本；默认将全部或指定 task 的灰度规则重置为 stable，返回 `rolled_back_to/rollout_rules_reset/current` |
| GET | `/api/router-evaluation/rollout` | 管理 JWT | 可选 `task`；无 task 返回 `items`；指定 task 无规则时返回默认 `stable/candidate_version=null/percentage=0`，有规则时返回单对象 |
| POST | `/api/router-evaluation/rollout` | 管理 JWT | body `task/mode=stable\|shadow\|percentage`，可选 `candidate_version/percentage`（0–100）；候选版本必须存在。stable 强制 percentage=0；返回规则对象 |
| GET | `/api/router-evaluation/shadow-logs` | 管理 JWT | 可选 `task`；`limit` 1–500 默认 50；返回 `items`，含 `id/task/request_hash/candidate_version/stable_result/candidate_result/created_at` |

`metrics` 包括 `total/accuracy/macro_f1/f1_by_label/misroute_rate/search_miss_rate/false_search_rate/p50_ms/p95_ms`，成功运行还含 `sample_count` 和 `config_snapshot`，指定候选时含 `config_version`。灰度 percentage 使用稳定分桶；shadow 只记录 stable 与 candidate 结果，不改变真实返回。

## 10. 运行时设置（3 个操作，均 JWT）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/settings` | 管理 JWT | 返回 `current/defaults`，均为 `model/search/router` 完整快照 |
| PUT | `/api/settings` | 管理 JWT | Query `confirm_reembed` 默认 0；body 为完整 RuntimeSettingsPayload。校验、持久化并立即生效，返回 `current/defaults`；模型维度/向量空间不兼容时见下 |
| POST | `/api/settings/reset` | 管理 JWT | 删除 DB 中的 runtime 覆盖并恢复 properties/代码默认，返回 `current/defaults`；不删除模型注册表或向量数据 |

PUT 不是局部 patch：`model/search` 应提交完整对象；缺失的旧字段可能按兼容规则补全，`router` 可使用 schema 默认值。具体范围见 [配置项](../05-配置/配置项.md)。

Embedding 切换规则以当前已有向量为准：

- 存在有效旧向量，且目标模型、维度或历史模型标记与现有空间不兼容时，返回 **409 `embedding_reembed_required`**，details 含当前/目标 key、维度、已存模型、chunk 数和 `action=reembed_first`。此时 `confirm_reembed=1` **不能绕过**，必须先完成指定目标模型的全量重嵌；也不会自动重嵌。
- 没有可用旧向量时，当前与目标 dim 不同仍要求 `confirm_reembed=1`，否则 400 `validation_error`；确认后只允许保存设置，不会执行迁移。

## 11. 网关队列、调用日志与监控（10 个操作，均 JWT）

### 11.1 Lane（6 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/gateway/lanes` | 管理 JWT | 返回 `{"lanes":[...]}`；含并发、等待、暂停、熔断、ETA、交互等待及 `in_flight_items/waiting_items` |
| GET | `/api/gateway/lanes/{key}` | 管理 JWT | 返回指定 Lane；当前 get_or_create 会为任意 key 建状态，通常不会 404 |
| POST | `/api/gateway/lanes/{key}/pause` | 管理 JWT | body 可省略或 `{"reason":"maintenance"}`；停止放行新调用，在途继续，返回 LaneState |
| POST | `/api/gateway/lanes/{key}/resume` | 管理 JWT | 恢复并返回 LaneState |
| POST | `/api/gateway/lanes/{key}/calls/{req_id}/cancel` | 管理 JWT | 取消排队或在途调用；返回 `success/req_id/lane_key/message`；找不到 req_id 404 |
| POST | `/api/gateway/lanes/{key}/calls/{req_id}/preempt` | 管理 JWT | 仅等待队列中的调用可提升优先级并尝试抢占；返回同结构；不在等待队列 404 |

`LaneCallItem` 含 `req_id/priority/acquired_at/enqueued_at/source/agent_id/task_id/run_id`；两个时间字段为 monotonic 值。

### 11.2 模型调用记录（2 个）

| 方法 | 完整路径 | 鉴权 | 主要参数与响应 |
| --- | --- | --- | --- |
| GET | `/api/model-calls` | 管理 JWT | `limit` 1–1000 默认 100、`offset≥0`；可选 `provider_key/registry_key/status/source/run_id/since`。返回 `items/total`，total 是排除 probe 后符合条件的精确 COUNT；条目含时间、来源、上下文、目标、状态、尝试、错误、排队/TTFT/耗时、Token、成本、预览和 options |
| GET | `/api/model-calls/stats` | 管理 JWT | 可选 `since`；返回 `total/success/error/total_prompt_tokens/total_completion_tokens/avg_duration_ms/avg_queue_wait_ms/by_provider/by_op` |

`since` 建议传 ISO 8601；列表查询与计数均排除内部 `probe` 来源。

### 11.3 监控（2 个）

| 方法 | 完整路径 | 鉴权 | 主要响应 |
| --- | --- | --- | --- |
| GET | `/api/monitor/overview` | 管理 JWT | 汇总 Lane、全量调用统计、运行任务和告警，返回总览及 `ts/alerts` 等 |
| GET | `/api/monitor/alerts` | 管理 JWT | 重新计算 overview，仅返回 `alerts/ts`；不是 SSE 或 WebSocket |

## 12. Prompt 资产与版本（8 个操作，均 JWT）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/prompts` | 管理 JWT | 可选 `agent_id`；返回 `items`，含 `id/key/name/template/agent_id/variables_json/version/tags/updated_at`，按更新时间倒序 |
| POST | `/api/prompts` | 管理 JWT | **200**；必填 `key/name/template`，可选 `agent_id/variables_json="[]"/tags="[]"`；两个 JSON 字符串必须可解析；返回 `id/version=1`；JSON 非法 400 |
| GET | `/api/prompts/{prompt_id}` | 管理 JWT | 返回当前 Prompt；不存在 404 |
| PUT | `/api/prompts/{prompt_id}` | 管理 JWT | **200**；请求字段同创建且此处均按 schema 必填；先保存旧版本快照再递增版本，返回 `id/version`；不存在 404 |
| DELETE | `/api/prompts/{prompt_id}` | 管理 JWT | 删除 Prompt 及其版本，返回 `{"ok":true}`；当前不检查是否存在 |
| GET | `/api/prompts/{prompt_id}/versions` | 管理 JWT | 返回 `items`，按 version 倒序，含 `version/template/variables_json/tags/created_at`；Prompt 不存在 404 |
| GET | `/api/prompts/{prompt_id}/versions/{version}` | 管理 JWT | 返回指定版本快照；版本不存在 404 |
| POST | `/api/prompts/{prompt_id}/rollback` | 管理 JWT | body `version≥1`；把目标内容写入当前 Prompt 并生成新版本号，返回 `id/version/rolled_back_to`；Prompt 或目标版本不存在 404 |

`variables_json/tags` 在 API 中是 JSON **字符串**，不是直接数组。Prompt 版本已供 `general_chat/tool_chat` 的可选 `prompt_id/prompt_version` 使用；其他 Agent 并未统一接入。

## 13. OpenAI 兼容模型接口（3 个操作，API Key）

| 方法 | 完整路径 | 鉴权/scope | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/v1/models` | `models:read` | 返回 `object=list/data[]`；只含启用模型、启用 Provider 且通过 Key 模型白名单的 registry key；每项 `id/object=model/created=0/owned_by=provider key` |
| POST | `/v1/chat/completions` | `chat:write` | 见下；非流式返回 `id/object=chat.completion/created/model/choices/usage`，流式为 OpenAI chunk SSE 并以 `data: [DONE]` 结束 |
| POST | `/v1/embeddings` | `embeddings:write` | `model/input/encoding_format=float\|base64`；返回 `object=list/data[{object,index,embedding}]/model/usage`。base64 为 float32 小端字节的 Base64；usage 为字符数整除 4 的估算值并标记 estimated |

Chat 请求允许的顶层字段只有：

- `model`、`messages`、`stream=false`；
- `temperature/max_tokens/top_p/stop/response_format/tools/tool_choice`；
- `stream_options`，且只允许 `include_usage`。

额外顶层字段会被拒绝。`messages` 支持 `system/user/assistant/tool`；普通消息 content 必须是字符串，assistant content 可为 `null`，tool 消息还必须有 `tool_call_id`。多模态数组内容和 token 输入未开放；只有 assistant 可带 `tool_calls`。流式请求不支持 tools/tool_calls，请使用非流式工具调用。`response_format/tools/tool_choice` 会透传 Provider，但是否支持取决于具体 Provider/模型。

模型名推荐使用 registry key；也可使用 `chat/fast/general/reasoning/embedding/decision/cloud` 等角色名，未知角色回退 chat。角色按 primary → fallback 顺序跳过空值和未注册/禁用候选。流式在尚未输出 delta 前可 fallback；已经向客户端输出内容后发生错误不会再切换模型，而会发送 `event: error`。

限制与错误边界：

- 不支持 `dimensions`、`logprobs` 等未声明字段；`extra=forbid`，不会静默忽略。
- Embeddings 仅支持 string 或 string 数组；token id 数组返回 400。
- `/v1/chat/completions` 和 `/v1/embeddings` 端点内错误通常为 OpenAI 风格错误体；全局请求校验和其他未捕获异常除外，见 1.4。
- 公共调用受 Key RPM/TPM/并发/预算和模型白名单限制，并进入模型网关 Lane、fallback、熔断和调用日志；不是完整 OpenAI API，也没有 `/v1/completions` 等未列出路径。

## 14. 公共 Agent/Workflow Runs 与 Router（8 个操作，API Key）

### 14.1 Agent Run（4 个）

| 方法 | 完整路径 | 鉴权/scope | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| POST | `/v1/agents/{agent_id}/runs` | `agents:run` + Agent 白名单 | body `input` object、`timeout_s` 1–86400 默认 600；额外字段禁止。校验 Agent 注册和 input schema；检查 input 顶层显式 `model` 及 `model_overrides` 值。新运行 202、幂等重放 200，返回 `id/object=agent.run/status/agent_id/output/error/usage/created_at/finished_at/request_id/cancel_requested` |
| GET | `/v1/runs/{run_id}` | `runs:read` + 所有权/Agent 白名单 | 返回单个 Agent Run；仅成功时 output 非空；usage 只汇总该任务当前/指定最新 run 的成功调用。非本人或不在 Agent 白名单按 404 |
| POST | `/v1/runs/{run_id}/cancel` | `agents:run` + 所有权/Agent 白名单 | 调用 Task 取消；返回 Run 资源及 `cancel_result`。running 可能先为 `status=running,cancel_requested=true`，不代表子进程或上游调用已立即停止；终态冲突 409 |
| GET | `/v1/runs/{run_id}/events` | `runs:read` + 所有权/Agent 白名单 | Query `after_seq≥0`，也支持 `Last-Event-ID`，后者优先；SSE 回放最新 run。尚无 run 时 404；约 1 小时空闲后服务端关闭 |

公共状态映射：Task `queued/scheduled → queued`、`running → running`、`completed → succeeded`、`failed → failed`、`cancelled → cancelled`。`usage` 按 run 汇总，不含同 Task 的历史 run。

### 14.2 Workflow Run（3 个）

| 方法 | 完整路径 | 鉴权/scope | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| POST | `/v1/workflows/{workflow_id}/runs` | `workflows:run` + Workflow 白名单 | body `input` object，额外字段禁止；检查显式模型字段。新运行 202、幂等重放 200；返回 `id/object=workflow.run/status/workflow_id/output/error/usage/current_step_seq/cancel_requested/created_at/finished_at/request_id`。Workflow 不存在 404，停用/无步骤 400 |
| GET | `/v1/workflow-runs/{run_id}` | `runs:read` + 所有权 | 返回单个 Workflow Run；`completed → succeeded`；output 取最后一个有输出的步骤，usage 汇总各步骤子 Task；非本人资源 404 |
| POST | `/v1/workflow-runs/{run_id}/cancel` | `workflows:run` + 所有权 | 返回 Workflow Run 资源及 `cancel_result`；取消语义同管理端，终态冲突为 400/409 等实际异常 |

公共 Workflow **没有**事件 SSE、diagnose 或 retry 端点；这些能力只在管理端提供。失败步重试可由管理员调用 `POST /api/workflow-runs/{run_id}/retry`。

### 14.3 公共 Router（1 个）

| 方法 | 完整路径 | 鉴权/scope | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| POST | `/v1/router/route` | `router:write` + task/tenant 白名单 | body `input` 非空；兼容可选 `state`（优先于 input）、`task=general_chat`、`tenant`、`include_trace=false`、`allow_writeback=false`。返回 RouteResult 加 `request_id`；未请求 trace 时移除 trace。显式 writeback 仍受信任和阈值规则约束，并非强制写入 |

该端点的 `ApiError` 使用全局管理端错误外壳，而非 OpenAI 错误体。Router 用量按 `request_id` 汇总实际模型调用；直接 decision HTTP 调用不一定进入 ModelCallLog，因此不能用 route_log.tokens 与 Key 用量相互替代推算全部成本。

## 15. API Key 与 Webhook 管理（11 个操作，均 JWT）

### 15.1 API Key（5 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/api-keys` | 管理 JWT | 返回 `items/total/scopes`；每项含 `id/name/key_prefix/subject/tenant_id/scopes/五类白名单/enabled/expires_at/last_used_at/RPM/TPM/并发/Token 与金额预算/周期/策略/spent_tokens/spent_amount/created_at/updated_at/revoked_at`，不含明文或摘要 |
| POST | `/api/api-keys` | 管理 JWT | 201；必填 `name`，可传 `subject/tenant_id/scopes/allowed_models/allowed_agents/allowed_workflows/allowed_tasks/allowed_tenants/expires_at` 及配额/预算字段；未知 scope 400。除完整 Key 对象外，仅本次响应额外含 `api_key` 明文 |
| PATCH | `/api/api-keys/{key_id}` | 管理 JWT | 可局部更新 name/subject/scopes、五类白名单、enabled、expires_at 和全部限额/预算字段；未提供字段不改；返回更新后的 Key；不存在 404 |
| POST | `/api/api-keys/{key_id}/revoke` | 管理 JWT | 设置 `enabled=false` 和 `revoked_at`，返回 Key 对象；重复调用保留首次吊销时间；不存在 404 |
| GET | `/api/api-keys/{key_id}/usage` | 管理 JWT | `limit` 1–500 默认 100、`offset≥0`；返回 `items/total/spent_tokens/spent_amount`。usage 含 `request_id/operation/status_code/tokens/amount/estimated/run_id/task_id/registry_key/error_code/elapsed_ms/ts`；Key 不存在 404 |

预算周期为 `day/month/total`，策略为 `reject/local_only/allow_overage`；过期 Key 为 401 `api_key_expired`，无效、禁用或吊销为 401 `api_key_invalid`。`allowed_tasks` 控制路由 task，`allowed_tenants` 控制路由 tenant；`tenant_id` 是 Key 自身元数据，不等同于自动授予所有 tenant。

### 15.2 Webhook 端点与投递（6 个）

| 方法 | 完整路径 | 鉴权 | 主要参数、关键响应与特殊状态 |
| --- | --- | --- | --- |
| GET | `/api/webhooks` | 管理 JWT | 返回 `items/total`；含 `id/name/url/events/enabled/created_at/updated_at`，不回显 secret |
| POST | `/api/webhooks` | 管理 JWT | 201；必填 `name/url`，可选 `events[]/enabled/secret`。未提供 secret 时随机生成；响应仅本次返回 `secret`。URL 默认禁止 loopback/私网/保留地址，非法 URL 400 |
| PATCH | `/api/webhooks/{endpoint_id}` | 管理 JWT | 可改 `name/url/events/enabled/secret`；显式 null 与未提供一样忽略；返回不含 secret 的对象；不存在 404 |
| DELETE | `/api/webhooks/{endpoint_id}` | 管理 JWT | 当前是**停用**而非物理删除，返回 `id/disabled=true`；不存在 404 |
| GET | `/api/webhooks/deliveries` | 管理 JWT | 可选 `endpoint_id`；`limit` 1–500 默认 100；返回 `items/total`，按创建时间倒序，含 `id/endpoint_id/event_id/attempt/status/next_retry_at/response_status/last_error/created_at/updated_at`。无 offset，total 是本次返回条数 |
| POST | `/api/webhooks/deliveries/{delivery_id}/replay` | 管理 JWT | 同步重放指定投递；沿用原 `event_id`，新建 attempt/delivery 记录并保留历史；返回 `delivery_id/replayed=true`。delivery 不存在、端点不存在或已停用为 404 |

事件订阅 `events=[]` 或包含 `*` 表示全部。请求头：

```text
X-AuraFlow-Event: <event_type>
X-AuraFlow-Event-Id: <event_id>
X-AuraFlow-Timestamp: <unix seconds>
X-AuraFlow-Signature: sha256=<hex>
Idempotency-Key: <event_id>
```

签名原文为 `"{timestamp}.{event_id}." + raw_body`。POST body 为 `id/event/created_at/data`。只有 2xx 且响应体不超过 1,000,000 字节视为成功；失败指数退避，默认最多 6 次后 `dead`。状态变更与 outbox 同事务写入。可信内网需要向私网地址投递时，应由管理员显式配置 `webhook.allow_private=true`。

## 16. SSE 事件协议与重连

### 16.1 管理端 Chat / Task

两个端点均返回 `text/event-stream`，并带：

```http
Cache-Control: no-cache
Connection: keep-alive
X-Event-Protocol-Version: 1.0
```

帧格式：

```text
event: message_delta
id: 17
data: {"delta":"你好","seq":17}

```

- `id` 与 `data.seq` 相同；seq 在 `scope + scope_id` 内从 1 单调递增。Chat scope 为 `message` + assistant message ID；Task scope 为 `run` + 最新 run ID。
- 服务端先查询 `seq > after_seq` 的持久化事件并升序回放，再轮询/等待新事件。Chat 和 Task 从 `Last-Event-ID` 读取；非法或缺失按 0，负数取 0。它们没有 `after_seq` query 参数。
- 收到 `run_completed` 或 `error` 并发送后关闭；若资源已终态且确认没有更多事件，也会关闭，但不会额外合成终态事件。
- 没有 SSE `retry:` 字段和注释 heartbeat。空闲时约每秒检查一次；中间代理仍可能因长时间无字节而断开。
- Task 建连时最多等待约 10 秒寻找 run；始终没有 run 则无事件关闭。Task 始终跟随建连时的最新 run，resume/retry 产生新 run 后应重新订阅。

实际事件名和主要内容：

| scope | 事件 | 说明 |
| --- | --- | --- |
| message | `user_input` | 记录在用户消息自己的 scope，不是 assistant 流的常规事件 |
| message | `debug` | 路由、搜索、抓取、清洗、分块、召回、校验和回答调试信息，常见 `stage/message` 及检索字段 |
| message | `thinking_delta` | 推理增量 `{delta}`，不进入正文 |
| message | `message_delta` | 正文增量 `{delta}` |
| message | `tool_called` | 工具/搜索开始信息，如 `run_id/tool/args` |
| message | `warning` | `search_failed/evidence_insufficient` 等 `{code,message}` |
| message | `run_completed` | 成功或取消；含 run_id、公开状态、result、search_mode、degraded、citations 等 |
| message | `error` | `{code,message}`，随后消息为 failed |
| run | `run_started` | `{run_id,task_id}` |
| run | `step_progress` | 文档、批处理、重索引等进度；不同 Agent 的 payload 不统一 |
| run | `warning` | 重试、重复文档、解析/摘要/标签等警告，常见 `{code,message}` |
| run | `run_completed` | 成功或取消；含 run_id、status、result |
| run | `error` | 最终失败，常见 `{code,message,run_id}`；code 对应 run.error_type |
| run | `artifact_created` | SDK 默认流可能产生；当前 Worker 调用 `agent.run()` 时通常不会经 Task SSE 发出，不能作为所有任务的保证 |

当前没有可依赖的 `step_started` 服务端 emit 点；`run_completed.result` 的结构由各 Agent output schema 决定。

### 16.2 公共 Agent Run

`GET /v1/runs/{run_id}/events` 仍使用持久化 seq 和 `Last-Event-ID`，但：

- 额外支持 `after_seq`，且 `Last-Event-ID` 优先；
- 只保留公开字段：`run_id/task_id/status/seq`，有 result 时映射为 `output`，有 message 时保留 `message`；
- `run_started/run_completed/error/warning` 分别映射为 `run.started/run.completed/run.failed/run.warning`，其他事件名可能原样透传；
- 发送 `run.completed/run.failed` 后结束；Task 已终态且无剩余事件时也会结束；空闲约 3600 轮、即约 1 小时后关闭；
- 客户端应保存最后处理的 SSE id/seq，并在断开后通过 `after_seq` 或 `Last-Event-ID` 续订。公共 Workflow Run 不提供事件端点。

### 16.3 浏览器重连参考

前端使用 fetch + ReadableStream 设置 Bearer 头，而非原生 EventSource；只在已处理 seq > 0 时发送 `Last-Event-ID`，优先采用 `payload.seq`，并忽略重复/乱序 seq。网络中断、流提前结束、429 和 5xx 会重连，普通 4xx（除 401/429）直接失败；最多 8 次，指数退避约 1–15 秒，401 最多尝试一次刷新。该策略是当前前端实现，不是服务端 SSE 协议保证；其他客户端应自行实现最后 seq 持久化、退避和重新订阅。
