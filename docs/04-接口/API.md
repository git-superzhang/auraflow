# API 接口手册

更新时间：2026-12-03（P2–P5 加固进行中）· 依据：当前 OpenAPI 与 `backend/app` 实际路由。

HTTP 方法 + 路径操作总数由当前代码的 `app.openapi()` 实际统计，可运行 `python3 scripts/check_api_contracts.py --format json` 重新生成；文档不手工维护“最终操作总数”。CI 的契约检查覆盖鉴权依赖、OpenAPI security、关键路径和文档链接。表中“JWT”表示管理员登录令牌，“API Key”表示 `/v1` 机器调用凭据。

上游架构说明见 [总体架构](../02-架构/总体架构.md)，前端如何封装请求与 SSE 见 [前端架构](../02-架构/前端架构.md)。

### 路由模块与操作数

| 模块文件 | 操作数 | 对应章节 |
| --- | ---: | --- |
| `system.py` | 3 | §2 |
| `auth.py` | 2 | §2 |
| `agents.py` | 3 | §3.1 |
| `agent_configs.py` | 4 | §3.2 |
| `chat.py` | 7 | §4 |
| `tasks.py` | 10 | §5 |
| `workflows.py` | 7 | §6 |
| `documents.py` | 3 | §7 |
| `knowledge.py` | 1 | §7 |
| `providers.py` | 5 | §8.1 |
| `model_registry.py` | 6 | §8.2 |
| `models.py` | 3 | §8.3 |
| `router.py` | 1 | §9.1 |
| `vector_admin.py` | 36 | §9.2–§9.7 |
| `settings.py` | 3 | §10 |
| `gateway.py` | 6 | §11.1 |
| `model_calls.py` | 2 | §11.2 |
| `monitor.py` | 2 | §11.3 |
| `prompts.py` | 8（含版本列表、指定版本、回滚） | §12 |
| `public_v1.py` | 3 | §13 |
| `public_runs.py` | 7 | §13.4 |
| `public_router.py` | 1 | §13.5 |
| `api_keys.py` | 5 | §14.1 |
| `webhooks.py` | 6 | §14.2 |
| `router_evaluation.py` | 19 | §9.8 |
| `workflow_runs.py` | 4 | §6.4 |
| `schedules.py` | 6 | §5.6 |
| `artifacts.py` | 2 | §5.5 |

> 上表按 OpenAPI tag 统计，tag 名称与文件名并非完全一致；合计以契约脚本的实时结果为准。

---

## 1. 通用约定

### 1.1 监听地址、前缀与前端 Base URL

- 应用对象为 `app.main:app`。应用本身没有写死监听主机或端口；部署命令使用 `uvicorn app.main:app --host 0.0.0.0 --port 8000` 时，基础地址是 `http://<host>:8000`。
- 除 `/healthz`、`/readyz`、`/v1/*`、`/docs`、`/redoc`、`/openapi.json` 外，业务路径均以 `/api` 开头。**没有全局 `/api` 前缀**，前缀由各 `APIRouter` 声明。
- 前端 Axios 默认 `VITE_API_BASE_URL=/api`，因此 `apiGet('/chat/sessions')` 实际请求 `/api/chat/sessions`。SSE 的 `apiPath()` 也使用同一 Base URL。
- 后端未添加 CORS 中间件。开发环境由 Vite 将 `/api`、`/healthz`、`/readyz` 代理到 `VITE_PROXY_TARGET`（默认 `http://127.0.0.1:8000`）；跨域部署应由反向代理处理同源访问或另行配置，不能默认浏览器可直接跨域调用。

### 1.2 认证现状（逐模块核实）

`main.py` **没有全局 JWT 中间件**，只注册请求 ID 响应头中间件。认证完全依赖各路由函数或路由级 `dependencies`。

| 模块 | 当前认证情况 |
| --- | --- |
| `auth` | `/api/auth/login`、`/api/auth/refresh` 公开；refresh 校验 refresh token |
| `system` | `/healthz`、`/readyz` 公开；`/api/system/health` 需 JWT |
| `agents` | 3 个操作均需 JWT |
| `chat` | 7 个操作均需 JWT，包括 SSE |
| `tasks` | 10 个操作均需 JWT，包括 SSE 和删除 |
| `documents` | 3 个操作均需 JWT |
| `knowledge` | 搜索需 JWT |
| `providers` | 5 个操作均需 JWT |
| `model_registry` | 6 个操作均需 JWT |
| `models` | 3 个操作均需 JWT |
| `router` | 路由级 `require_user`，`/api/router/route` 需 JWT |
| `settings` | 3 个操作均需 JWT |
| `vector_admin` | 路由级 `require_user`，36 个操作均需 JWT |
| `agent_configs` | 4 个操作均需 JWT（2026-12-03 批次 A 补齐） |
| `workflows` | 7 个操作均需 JWT（2026-12-03 批次 A 补齐） |
| `gateway` | 6 个操作均需 JWT，包括暂停/恢复/取消/插队 |
| `model_calls` | 2 个操作均需 JWT |
| `monitor` | 2 个操作均需 JWT |
| `prompts` | 5 个操作均需 JWT |
| `public_v1/public_runs/public_router` | `/v1` 使用 `Authorization: Bearer afk_...` API Key；校验过期、吊销、scope、模型/Agent/Workflow/task/tenant 白名单。管理员 JWT 不再作为 `/v1` 机器调用凭据 |
| `api_keys/webhooks/router_evaluation` | 管理端均需管理员 JWT；API Key 不能调用 `/api` 管理端点 |

需要 JWT 时使用：

```http
Authorization: Bearer <access_token>
```

- 算法为 HS256；access token 默认 7200 秒，refresh token 默认 604800 秒。
- access token 的 `type` 必须为 `access`，refresh token 必须为 `refresh`；两者均须含 `sub`。
- 系统只有一个由 `AURAFLOW_ADMIN_USERNAME` 指定的管理员账号，用户 ID 是用户名的 SHA-256 前 32 位。没有角色权限、租户授权或对象级 ownership 校验；vector 的 `tenant` 主要是路由样本命名空间标签，不是访问控制边界。
- `AURAFLOW_JWT_SECRET` 未配置时，令牌签发/校验不能正常工作；启动仅记录 `secrets_not_configured` 警告，并不会阻止 Web 进程启动。
- `AURAFLOW_API_KEY_PEPPER` 是独立的 API Key HMAC 密钥，至少 16 字节；缺失时创建/校验 API Key 返回 503 `api_key_pepper_missing`。不要复用 JWT secret。Key 明文只在创建响应出现一次，数据库仅保存前缀与 HMAC 摘要。

> `/api/*` 管理端点要求管理员 JWT，`/v1/*` 要求 API Key；`/healthz`、`/readyz`、登录/刷新及 OpenAPI 文档公开。可信内网少量调用方不等于完整多租户系统，Run 归属隔离仅按 `api_key_id` 和白名单实现。

### 1.3 请求 ID 与版本头

每个 HTTP 请求都会由中间件重新生成 32 位 hex 的 `request_id`，写入 `request.state.request_id`，并在响应返回：

```http
X-Request-Id: <32-hex>
X-Api-Version: 1
```

即使客户端发送 `X-Request-Id`，当前中间件也不会采用它作为错误体中的 request ID。模型调用日志是一个例外：`/v1` 调用上下文会读取请求头 `X-Request-ID`（大小写不敏感），缺省时另生成 hex；它与 HTTP 响应头中的请求 ID 可能不同。

### 1.4 请求/响应格式

- 普通 API 使用 `application/json; charset=utf-8`。
- 文档上传使用 `multipart/form-data`；路由日志导出使用 `text/csv`。
- 时间字段并不完全统一：聊天/任务/数据库记录多为 ISO 8601 字符串；workflow run 的 `started_at`、`finished_at` 为 epoch 秒或 `null`；任务队列等待时间和 Lane 的时间字段使用 monotonic 时钟派生值。
- 查询参数校验失败通常返回 HTTP 400；路径不存在通常返回 404。

### 1.5 错误响应与真实错误码

`ApiError`、Pydantic `RequestValidationError` 和大多数 Starlette `HTTPException` 由统一处理器转换为：

```json
{
  "error": {
    "code": "validation_error",
    "message": "请求体校验失败",
    "request_id": "0123456789abcdef0123456789abcdef",
    "details": {
      "errors": []
    }
  }
}
```

`details` 默认为 `{}`；请求体/查询参数校验失败时，`details.errors` 是 FastAPI/Pydantic 错误数组（ctx 中不可序列化对象已转成字符串）。

| HTTP | code | 实际含义/触发点 |
| --- | --- | --- |
| 401 | `unauthorized` | 缺少 Bearer 凭据 |
| 401 | `token_expired` | token 过期 |
| 401 | `token_invalid` | 签名、类型、claims 非法，或服务端未配置 JWT secret |
| 401 | `invalid_credentials` | 管理员用户名或密码错误 |
| 400 | `validation_error` | 请求校验失败、业务输入非法、Embedding 维度变更未确认等 |
| 400 | `invalid_slot_type` | 创建模型时互斥槽用于非 `ollama`/`llamacpp` Provider；由代码显式指定 400 |
| 404 | `not_found` | 会话、任务、Agent、Provider、模型、样本等不存在；也是未知路由的统一 code |
| 404 | `model_not_registered` | 模型 key 未注册/已禁用，或加载/卸载标识符无法解析 |
| 409 | `conflict` | Provider/model registry key 重复等状态冲突 |
| 409 | `provider_in_use` | 删除 Provider 时仍有注册模型 |
| 409 | `model_in_use` | 删除模型时仍被当前或默认角色锚点引用 |
| 409 | `idempotency_conflict` | 同一幂等键对应不同请求内容 |
| 409 | `task_not_cancellable` | 任务已处于终态，不能取消 |
| 409 | `task_not_deletable` | 任务非终态（排队中/运行中等），需先取消或等待结束后才能删除 |
| 409 | `run_not_resumable` | Run 不存在可用 checkpoint |
| 429 | `rate_limited` | 错误映射表中有此 code，但当前路由未主动抛出；保留映射，不代表已实现全局限流 |
| 500 | `internal_error` | 未处理异常；也用于其他 Starlette HTTP 状态的统一外壳 |
| 502 | `internal_error` + 显式 502 | 候选模型拉取、模型加载/卸载等上游操作失败 |
| 503 | `internal_error` 或非统一 JSON | 向量层/路由/编排服务不可用等；各路由实现不完全一致 |

需要特别注意：

1. `agent_configs`、`prompts`、`workflows`、`gateway` 以及 `/v1` 的部分代码直接抛出 `HTTPException`。统一处理器对非 404 的 HTTP 异常使用 `code=internal_error`、固定文案“服务内部错误”，并**丢弃原 `detail`**，但保留原 HTTP 状态（例如 400/409/503）。因此这些接口即使返回 400，也可能显示 `internal_error`。
2. `PATCH /api/tasks/{task_id}` 在缺少 `priority` 或不是整数时直接返回 `{"code":"validation_error","message":"..."}`，没有 `error` 外层。
3. `POST /api/tasks` 在编排服务未装配时直接返回 HTTP 503 和 `{"code":"internal","message":"编排服务未就绪"}`。
4. SSE 已经开始后发生的错误以事件流中的 `error` 事件表示，不能再修改 HTTP 状态码。聊天事件中可见 `model_timeout`、`internal_error`；任务事件中可见 `timeout`、`config_missing`、`network`、`server_5xx`、`output_invalid`、`invalid_input` 等运行错误类型。

### 1.6 分页、幂等与写操作状态码

- 分页没有统一 envelope。任务、文档、路由日志、样本等通常返回 `items/total/limit/offset`；模型调用日志返回 `items/total`，但其 `total` 是估算值而非精确 COUNT。Agent、Provider、模型、Prompt、Workflow 等列表通常不分页。
- `limit/offset` 的范围逐接口列出；未列出的筛选参数不支持或会被忽略。
- 只有以下两个创建入口读取 `Idempotency-Key`，且持久化能力不同：
  - `POST /api/chat/sessions/{session_id}/messages`：键只记录在 `ChatService` 的**进程内 dict** 中，比较 `session_id + content + search_mode`；新消息 201，当前进程内键命中 200。没有 chat 幂等表，**服务重启后不保证幂等**，重复请求可能再次创建消息。
  - `POST /api/tasks` 且为普通 Agent 任务：键写入 `tasks.idempotency_key`（未提供时由服务端生成），重启后仍可按数据库记录查重；比较 `agent_id + tier + input`，一致时返回已有任务和 200，不一致返回 409。`timeout_s`、`scheduled_at` 等不参与比较；带 `workflow_id` 的编排分支不执行该幂等逻辑。
- 其他 POST/PUT/PATCH/DELETE 不承诺幂等键语义；发送 `Idempotency-Key` 不会自动生效。
- 创建成功通常为 201；聊天/任务幂等重放为 200；编排任务经 `POST /api/tasks` 返回 202；删除成功通常为 200 和 `{"ok":true}` 或 `{"deleted":true}`。

### 1.7 FastAPI 在线文档

当前 `app.openapi()` 实测为 **88 个 path、112 个 operation**（新增的 `DELETE /api/tasks/{task_id}` 复用已有路径，因此 path 数仍为 88），`components.securitySchemes` 中只有 HTTPBearer。`FastAPI(...)` 未设置 `docs_url=None`、`redoc_url=None` 或 `openapi_url=None`，因此默认暴露：

- Swagger UI：`/docs`
- ReDoc：`/redoc`
- OpenAPI JSON：`/openapi.json`

三者均未挂 JWT 依赖。OpenAPI 文档由当前装饰器和 Pydantic 模型生成；本文额外说明了代码中的非统一响应和未挂认证情况。

---

## 2. 系统、认证（5 个操作）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/healthz` | 公开 | 存活探针；进程可响应即 `{"status":"ok"}`，HTTP 200 |
| GET | `/readyz` | 公开 | 就绪探针；并行检查旧 `OLLAMA_BASE_URL`、`OLLAMA_EMBED_BASE_URL`、`SEARXNG_BASE_URL` 与 SQLite，并检查可用内存。成功 200，未就绪 503；返回 `status/dependencies/mem_available_mb`，失败时另有 `reasons` |
| GET | `/api/system/health` | JWT | 详细健康信息：`status/version/uptime_s/dependencies`；任一依赖非 ok 时 `status=degraded`，HTTP 仍为 200 |
| POST | `/api/auth/login` | 公开 | JSON `username/password`；成功返回 `access_token/refresh_token/token_type=bearer/expires_in`；失败 401 `invalid_credentials` |
| POST | `/api/auth/refresh` | 公开（校验 refresh token） | JSON `refresh_token`；成功重新签发 access + refresh；过期/非法分别返回 401 |

`/readyz` 的依赖名固定为 `ollama`、`ollama_embed`、`sqlite`、`searxng`，状态为 `ok/error`；内存低于 `AURAFLOW_MEM_MIN_AVAILABLE_MB` 时增加 `mem_available_low`。这些探针使用 `.env` 中的旧服务地址，不读取数据库里的 Provider 列表。

---

## 3. Agent 与配置实例（7 个操作）

### 3.1 内建 Agent

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/agents` | JWT | 返回 `items/total`；列表项含 `name/version/description/execution_mode/default_model_profile/allow_cloud/estimated_duration_ms/resource_level/status/resource_class/supports_batch/roles_used/provider/min_interval_s/category` |
| GET | `/api/agents/{agent_id}/configs` | JWT | 校验 Agent 已注册后返回其配置实例 `items/total`；字段含 `id/key/name/agent_id/enabled/params_json/model_overrides_json/schedule_json/tier/priority/timeout_s/updated_at`，其中两个 `*_json` 字段是数据库中的 JSON 字符串 |
| GET | `/api/agents/{agent_id}` | JWT | Agent 摘要 + `input_schema/output_schema/config_schema/config_defaults`；未注册返回 404 |

Agent 不能通过 `/api/agents/{id}/run` 直接运行。普通任务入口见 `POST /api/tasks`，配置实例主要供 workflow 步骤引用。

### 3.2 Agent 配置实例

这 4 个端点均由路由级 `Depends(require_user)` 保护，使用管理员 JWT。

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/agent-configs` | JWT | 返回全部配置实例，结构同 3.1 子资源列表，但无 `total` |
| POST | `/api/agent-configs` | JWT | 创建实例；必填 `key/name/agent_id`。可传 `params` 对象、`defaults_json` JSON 字符串（兼容旧字段）、`enabled/model_overrides_json/schedule_json/tier/priority/timeout_s`。最终参数与 `config_defaults` 合并并按 `config_schema` 校验；成功返回 `id/key/params`，未注册 Agent 为 404，schema 错误为 400 |
| PUT | `/api/agent-configs/{config_id}` | JWT | 可更新 `name/params/model_overrides_json/schedule_json/tier/priority/timeout_s/enabled`；`params` 整体按 schema 校验，不是字段级 patch。无有效更新返回 `{"ok":true}`；不存在 404 |
| DELETE | `/api/agent-configs/{config_id}` | JWT | 删除实例；存在状态不属于 `completed/failed/cancelled` 的关联任务时返回 409，否则删除并 `{"ok":true}` |

---

## 4. 对话 Chat（7 个操作）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| POST | `/api/chat/sessions` | JWT | 创建会话；请求体可省略，或传 `{"title":"..."}`；新会话 201，返回 `id/title/message_count/created_at` |
| GET | `/api/chat/sessions` | JWT | 查询 `limit`（1–200，默认 50）；按更新时间倒序，返回会话数组，含 `id/title/message_count/created_at/updated_at` |
| POST | `/api/chat/sessions/{session_id}/messages` | JWT | 提交用户消息并异步创建 assistant 消息；body `content`（非空）、`search_mode=auto\|none\|force_search`（默认 `auto`）；支持 `Idempotency-Key`。新消息 201、重放 200，返回 `message_id/session_id/status/search_mode` |
| DELETE | `/api/chat/sessions/{session_id}` | JWT | 删除会话及其消息、事件，并取消该会话在途生成；返回 `deleted/session_id`；不存在 404 |
| GET | `/api/chat/sessions/{session_id}/messages` | JWT | 按创建顺序返回消息数组：`id/role/content/status/model/search_mode/citations/prompt_tokens/completion_tokens/created_at`；不存在会话 404 |
| GET | `/api/chat/sessions/{session_id}/debug` | JWT | 返回 `session` 与 `entries`；每条 entry 含 `message` 和完整 `events`（`seq/ts/event/payload`），用于调试页；不存在会话 404 |
| GET | `/api/chat/messages/{message_id}/events` | JWT | SSE 订阅指定 **assistant 消息 scope**；支持 `Last-Event-ID`；消息不存在 404，响应头含 `X-Event-Protocol-Version: 1.0` |

### 4.1 发送消息示例

先创建会话：

```bash
curl -s -X POST http://localhost:8000/api/chat/sessions \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title":"接口测试"}'
```

再发送消息（`$SESSION_ID` 为上一步返回的 `id`）：

```bash
curl -s -X POST "http://localhost:8000/api/chat/sessions/$SESSION_ID/messages" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: 5b0f0d2e-7f4b-4d8e-9f50-example' \
  -d '{"content":"用一句话说明什么是向量检索","search_mode":"auto"}'
```

成功响应：

```json
{
  "message_id": "assistant-message-id",
  "session_id": "session-id",
  "status": "streaming",
  "search_mode": "auto"
}
```

随后连接 SSE；`$MESSAGE_ID` 取响应中的 `message_id`：

```bash
curl -N "http://localhost:8000/api/chat/messages/$MESSAGE_ID/events" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Accept: text/event-stream' \
  -H 'Last-Event-ID: 0'
```

---

## 5. 任务运行时（10 个操作）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| POST | `/api/tasks` | JWT | 创建普通 Agent 任务，或在提供 `workflow_id` 时启动编排。body 见 5.1；普通任务 201/幂等重放 200，编排分支 202 |
| GET | `/api/tasks` | JWT | 查询 `status/agent_id/tier`；`limit` 1–100 默认 20，`offset` ≥0 默认 0；返回 `items/total/limit/offset` |
| GET | `/api/tasks/queue` | JWT | 内存任务队列有序快照，返回 `items/total`；条目含 `position/task_id/tier/priority/enqueued_at/waiting_s` |
| POST | `/api/tasks/{task_id}/jump` | JWT | 仅 `queued` 任务可插队到同 tier 队首；返回 `task_id/priority/moved`。尚未入内存队列的 scheduled 任务只降低 DB priority |
| PATCH | `/api/tasks/{task_id}` | JWT | body 必须为 `{"priority":整数}`；更新优先级，排队中任务会摘除并按新优先级重排；返回 `task_id/priority/requeued` |
| GET | `/api/tasks/{task_id}` | JWT | 返回任务字段、`workflow_id/step_seq`、`input` 与 `runs`；每个 run 含 `run_id/seq/status/agent_version/model_profile/error_type/retry_count/started_at/output/steps` |
| GET | `/api/tasks/{task_id}/events` | JWT | SSE 订阅该任务**最新 run** 的事件；支持 `Last-Event-ID`；任务不存在 404。创建后最多等待约 10 秒出现 run，仍无 run 则直接结束响应 |
| DELETE | `/api/tasks/{task_id}` | JWT | 删除终态任务，级联清理 runs/steps/checkpoints/artifacts/batch_items/run 事件及产物文件，并把 workflow_runs.steps_json 与 schedules.last_task_id 中该任务引用置空；任务不存在 404，排队中/运行中 409 `task_not_deletable`；返回 `task_id/deleted/runs/artifacts` |
| POST | `/api/tasks/{task_id}/cancel` | JWT | 取消排队中/运行中任务；终态任务 409；返回 `task_id/status=cancelled` |
| POST | `/api/tasks/{task_id}/runs/{run_id}/resume` | JWT | 从 checkpoint 创建新 run 并重新入队；无 checkpoint 409，run 不属于 task 或不存在 404；返回新 `run_id/status=created` |

### 5.1 创建任务请求

```json
{
  "agent_id": "web_search",
  "input": {
    "query": "AuraFlow"
  },
  "tier": "background",
  "timeout_s": 600,
  "scheduled_at": null
}
```

字段约束：

- `agent_id` 与 `workflow_id` 至少一个；编排模式不能同时传 `agent_id`。
- `input` 必须是 JSON object，默认 `{}`。
- `tier`：`interactive`、`background`（默认）或 `scheduled`。
- `timeout_s`：整数，≥1，默认 600。
- `scheduled_at`：`tier=scheduled` 时必填，须为合法 ISO 8601；无时区时按 `Asia/Shanghai` 解释，内部转 UTC。
- 普通任务创建响应含 `task_id/type/agent_id/tier/status/priority/created_at/started_at/finished_at`。
- 带 `workflow_id` 的分支立即创建并异步执行 workflow run，不使用这里的 `tier/scheduled_at/timeout_s` 控制整条链；编排 deadline 取 workflow 自身的 `timeout_s`。

编排启动示例：

```json
{
  "workflow_id": "workflow-id",
  "input": {
    "text": "待处理内容"
  }
}
```

该分支返回 202 和 `run_id/workflow_id/status=running/step_count`；不创建一个代表整条链的普通 task。

### 5.2 任务事件订阅

```bash
curl -N "http://localhost:8000/api/tasks/$TASK_ID/events" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Accept: text/event-stream' \
  -H 'Last-Event-ID: 12'
```

重连时应把 `12` 换成该 run 已处理的最大 seq。恢复 run 后应重新调用本端点以获取“最新 run”，因为旧连接中的 run_id 不会自动切换到后来新建的 run。

---

## 6. Workflow 编排（7 个操作）

这 7 个端点均使用管理员 JWT。编排仅支持顺序步骤、条件跳过和数据映射，不是通用流程引擎。

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/workflows` | JWT | 返回 `items/total`；每项含 workflow 摘要和 `step_count` |
| POST | `/api/workflows` | JWT | 创建 workflow，201；`name` 必填，`key` 可省略并自动生成；`key` 仅允许小写字母/数字/`-/_`，长度 2–64；可传 `description/enabled/on_failure=stop\|continue/timeout_s/steps`。返回 `id/key/step_count` |
| GET | `/api/workflows/{workflow_id}` | JWT | 返回摘要和 `steps`；步骤含 `id/seq/step_type/agent_id/code/config_id/condition/input_map/params/model_overrides`；不存在 404 |
| PUT | `/api/workflows/{workflow_id}` | JWT | 更新 `name/description/enabled/on_failure/timeout_s`；若传 `steps`（包括空数组）则先校验再全量替换；成功 `{"ok":true}` |
| DELETE | `/api/workflows/{workflow_id}` | JWT | 当前仅删除 `workflow_steps` 和 `workflows` 行，不显式删除 `workflow_runs` 或已产生的 tasks；成功 `{"ok":true}`，不存在 404 |
| POST | `/api/workflows/{workflow_id}/run` | JWT | body 可省略或 `{"input":{...}}`；校验 enabled、steps 后创建异步 chain，返回 `run_id/workflow_id/status=running/step_count`。停用或无步骤为 400，不存在 404 |
| GET | `/api/workflows/{workflow_id}/runs` | JWT | 返回 `items`（workflow run 状态/输入/步骤/错误/epoch 时间）和 `tasks`（关联的每步 task 及最新 run output） |

### 6.1 步骤格式与 Python 步骤

当前 `step_type` 支持 `agent`（默认）和 `python`：

- Agent 步骤必须有已注册的 `agent_id`；`config_id` 若提供，必须存在且属于同一 Agent。
- Python 步骤必须提供非空 `code`，不需要 `agent_id`/`config_id`；代码在服务端线程中执行，属于高可信管理操作，当前又无 JWT，必须严格限制网络暴露。
- Python 代码通过给 `result` 赋值产出输出，可用变量为 `input`（编排输入）、`steps`（`{seq: 该步 output}`）、`prev`（上一步 output）；`result` 非 dict 时包装为 `{"result": value}`，标准输出尾部最多 2000 字符会放入 `stdout`。不要在代码顶层使用 `return`。
- `condition`：JSON object，形如 `{"$.input.enabled": true}`；所有路径期望值相等才执行，否则记为 `skipped`。
- `input_map`：`{"目标字段":"映射表达式或字面量"}`。以 `$` 开头时支持：
  - `$.input.x`
  - `$.steps.<seq>.output.y`
  - `$.prev.output.z`
- `params`：步骤级业务参数，覆盖 `config_id` 对应实例的同名参数。
- `model_overrides`：对象，透传到步骤任务和 Run；网关按角色名查找该覆盖。
- 未配置 `input_map` 时，第一步透传 workflow 输入，后续步骤透传上一步输出（仅当来源是 object）。
- `on_failure=stop` 时失败即终止链；`continue` 时记录失败并继续。`timeout_s` 是整条链的 deadline；每步任务超时还受 task timeout 限制。

请求示例：

```json
{
  "key": "demo-flow",
  "name": "演示流程",
  "enabled": true,
  "on_failure": "stop",
  "timeout_s": 1800,
  "steps": [
    {
      "seq": 0,
      "step_type": "agent",
      "agent_id": "general_chat",
      "params": {},
      "input_map": {
        "content": "$.input.question",
        "search_mode": "none"
      }
    },
    {
      "seq": 1,
      "step_type": "python",
      "code": "result = {'text': str(prev)}",
      "condition": {"$.input.with_python": true}
    }
  ]
}
```

---

## 7. 文档与知识库（5 个操作）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/documents` | JWT | 查询 `status/tag`；`limit` 1–100 默认 20，`offset` ≥0；返回 `items/total/limit/offset`，条目含 `document_id/filename/kind/status/tags/chunk_count/created_at` |
| POST | `/api/documents` | JWT | `multipart/form-data`：必填 `file`，可选 `tags`（逗号分隔）。上传后创建文档及后台 `document` Agent 解析任务；返回 201 `document_id/filename/status`。相同内容哈希重复上传也固定返回 201，但不会重复创建解析任务 |
| DELETE | `/api/documents/{document_id}` | JWT | 删除文档、分块、上传文件及 FTS 记录；返回 `document_id/deleted=true`；不存在 404 |
| GET | `/api/knowledge/embedding-paths` | JWT | 返回入库、知识检索、路由向量三条 embedding 路径的实际 registry key/维度与兼容性；是否可切换及重嵌进度以响应字段为准 |
| POST | `/api/knowledge/search` | JWT | JSON `query`（非空）、`top_k` 1–20 默认 3、可选 `embedding_model`（registry key）；返回 `items`，每项含 `chunk_id/document_id/text/score/position`。向量空间不兼容时返回 409 `embedding_space_incompatible`，要求先完成重嵌，不把新旧向量混合 top-k |

支持的上传后缀为 `.md`、`.markdown`、`.txt`、`.pdf`，并受 `knowledge.kind.*` 和大小限制。文档状态通常为 `uploaded → parsing → ready/failed`。FTS 关键词分支不依赖向量模型；向量空间不兼容时允许明确的关键词检索，但不能宣称向量混合检索可用。**通用 `general_chat` 尚未自动接入知识库 RAG**，知识搜索 API/页面不等于聊天已引用知识库。

---

## 8. Provider、模型注册表与运行时模型（14 个操作）

### 8.1 Provider（5 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/providers` | JWT | 返回 `items/total`；包含 `key/name/type/base_url/api_key/enabled/timeout_s/health/last_check_at/last_error/model_count`。`api_key` 是掩码，不是明文 |
| POST | `/api/providers` | JWT | 创建 201。body：`key`（1–64 位字母/数字/`_/-`）、`name`、`type=ollama\|llamacpp\|openai_compat`、`base_url`、可选 `api_key`、`enabled=true`、`timeout_s` 1–600 默认 60；base URL 会去掉末尾 `/`；key 重复 409 |
| PATCH | `/api/providers/{provider_key}` | JWT | 可更新 `name/type/base_url/enabled/timeout_s/api_key`；`api_key` 留空或 `null` 表示不变，非空才覆盖；不存在 404 |
| DELETE | `/api/providers/{provider_key}` | JWT | 其下仍有模型时 409 `provider_in_use`；否则删除并清理适配器缓存，返回 `{"ok":true}` |
| POST | `/api/providers/{provider_key}/test` | JWT | 无请求体；执行 ping，并尝试拉取候选数量（ping 成功但列表失败不影响探活结论）；返回 `ok/latency_ms/model_count/error`，同时刷新 Provider 健康缓存 |

### 8.2 模型注册表（6 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/model-registry` | JWT | 可选 `role` 精确过滤；返回 `items/total`，含 Provider 摘要、模型 ID、角色、tags、enabled、context、dim、推理参数、slot、`provider_extra_json`、时间等 |
| POST | `/api/model-registry` | JWT | 人工注册模型，201；字段见下方示例。`key` 1–64 位字母/数字/`_.-`；同一 Provider 下 `model_id` 唯一；`role=embedding` 必须填 `dim`，非 embedding 不允许填 `dim`；`slot_type=exclusive` 仅允许 Ollama/llama.cpp |
| PATCH | `/api/model-registry/{model_key}` | JWT | 可更新 `provider_key/model_id/display_name/role/tags/enabled/context/params_b/quant/dim/capabilities/temperature/max_tokens/keep_alive/slot_type/provider_extra_json/notes`；未提供或为 `null` 的字段默认保持原值。需要显式清空可选字段时传 `clear_fields`（如 `["dim"]`）；embedding 改其他角色必须清空旧 dim，否则 400 |
| DELETE | `/api/model-registry/{model_key}` | JWT | 被当前或默认七类角色锚点的 primary/fallback 引用时 409 `model_in_use`；否则删除并使 warmup 缓存失效 |
| POST | `/api/model-registry/import-candidates` | JWT | body `{"provider_key":"..."}`；实时调用 Provider 的模型列表，仅返回 `items[{model_id,display_name}]/total` 供表单预填，**不会自动注册或分类**；拉取失败返回 502 |
| POST | `/api/model-registry/{model_key}/test` | JWT | 无请求体；embedding 模型发送空字符串并探测/回写维度，chat 模型发送一条 `max_tokens=1` 的对话。成功含 `ok/latency_ms`；维度不一致返回 `ok=false,reason=dim_mismatch,dim,expected`；Provider 异常返回 `ok=false,reason=provider_error,error,latency_ms`，HTTP 仍为 200 |

注册请求示例：

```json
{
  "key": "qwen3-chat",
  "provider_key": "local-ollama",
  "model_id": "qwen3-4b:latest",
  "display_name": "Qwen3 4B",
  "role": "general",
  "tags": ["chat", "quality"],
  "enabled": true,
  "context": 8192,
  "params_b": 4.0,
  "quant": "Q4_K_M",
  "dim": null,
  "capabilities": "chat,stream",
  "temperature": 0.3,
  "max_tokens": 2048,
  "keep_alive": "30m",
  "slot_type": "exclusive",
  "provider_extra_json": "{\"enable_thinking\":false}",
  "notes": "仅作示例"
}
```

- `role` 枚举为 `fast/general/reasoning/embedding/decision/cloud/other`。注意它不包含 `chat`；对话窗口的 `chat` 是运行时设置中的角色锚点，可指向任意已注册模型 key。
- `provider_extra_json` 必须是合法 JSON object 的字符串；无法解析时网关忽略。其内容会合并到聊天请求的 Provider 扩展体；不要在其中放置密钥。
- `temperature` 0–2，`max_tokens` ≥1，`context` ≥1，`params_b` ≥0；`dim` ≥1。
- `GET /api/models` 是面向模型页面的分组视图，不是注册表 CRUD 的替代。

### 8.3 模型运行状态与生命周期（3 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/models` | JWT | 返回 `groups/group_order/group_labels/ollama_reachable/ollama_error`；只展示已注册模型，按 `fast/general/reasoning/embedding/cloud/decision/other` 分组。每项含 loaded、can_load、slot、slot_capacity、Provider 健康等。Provider 探活缓存 30 秒，真实 loaded 还会查询 Provider；这里的 `ollama_*` 字段名只是历史命名，实际汇总所有启用 Provider |
| POST | `/api/models/{ident}/load` | JWT | `ident` 可为 registry key，也兼容真实 `model_id`。可选 body `keep_alive`、`timeout_s`（默认 120），但当前路由未把这两个值传入 warmup；成功返回 `ok/name/loaded/slot_type`。无生命周期能力时 HTTP 200 返回 `ok=false,reason=provider_no_lifecycle`；上游失败 502 |
| POST | `/api/models/{ident}/unload` | JWT | 可选 body `timeout_s`（默认 60，当前未下传）；成功 `ok=true/name/loaded=false`；无生命周期能力返回 `provider_no_lifecycle`；llama.cpp router 无法手动卸载时返回 `ok=false,reason=router_no_unload,message` |

---

## 9. 公共路由与向量层（37 个操作）

### 9.1 公共路由（1 个操作，需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| POST | `/api/router/route` | JWT | body `state`（用户原始输入，非空）、可选 `task`（缺省 `general_chat`，测试可用 `router_test`）。返回 `intent/confidence/probabilities/fallback/source/model/low_confidence/vector_hit/vector_id/elapsed_ms/trace`；`source` 为 `decision/generative/vector/blacklist` 之一 |

该接口只做路由判定，不执行搜索或回答。`state` 应只传原始输入，不拼接历史。

### 9.2 Task/租户与在线测试（5 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/vector/tasks` | JWT | 返回全部 task 的 `TaskInfo` 数组，含 tenant、label_set/descriptions、sim/gap、样本数、上限、enabled、观察/隔离数量、参数等 |
| POST | `/api/vector/tasks` | JWT | 新建或更新 task 的基础信息：`task` 必填，`tenant=default`、`label_set=[]`、`label_descriptions={}`、可选 `max_samples`；返回 `TaskInfo` |
| GET | `/api/vector/tasks/{task}/window` | JWT | 返回阈值自适应滑窗统计；task 不存在 404 |
| PATCH | `/api/vector/tasks/{task}` | JWT | body `{"enabled":true\|false}`；启用/停用该 task，返回 `TaskInfo` |
| POST | `/api/vector/test` | JWT | body `tenant`（默认 `default`）、`task`（必填）、`state`（非空）；在指定 tenant/task 作用域内执行真实路由，`allow_writeback=False`，不污染线上样本；返回与 `/api/router/route` 相同的结果。task 不存在 404，路由服务不可用 503 |

在线测试示例：

```bash
curl -s -X POST http://localhost:8000/api/vector/test \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"tenant":"test","task":"router_test","state":"帮我查一下最新的模型发布信息"}'
```

### 9.3 路由日志、反馈与指标（6 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/vector/logs` | JWT | 查询 `tenant/task/stage/since/hit/q`；`limit` 1–500 默认 50，`offset` ≥0；返回 `items/total/limit/offset`。route_log 表未初始化时 503，提示执行 Alembic |
| GET | `/api/vector/logs/{route_id}/replay` | JWT | 按日志原文和 task 重新执行路由，返回新的 `RouteResult`；日志不存在 404 |
| GET | `/api/vector/logs/export` | JWT | 查询 `tenant/task/stage`；`limit` 1–50000 默认 5000；返回 `text/csv` 附件 `vector_route_log.csv`，不含 `q/hit/since/offset` 参数 |
| POST | `/api/vector/logs/{route_id}/feedback` | JWT | body `feedback=correct\|misrouted\|none`（默认 `misrouted`）、可选 `correct_label`、`apply_override=false`；标记反馈。`misrouted` 必须给 `correct_label`；`apply_override=true` 时把原文写成 protected override 样本。返回更新后的日志；向量化失败可返回 413/502 |
| GET | `/api/vector/metrics` | JWT | 查询 `range=24h\|7d\|30d`（默认 24h）、`bucket=1h\|1d`、`task`；返回 `range/bucket/since/overview/previous/buckets`，统计命中率、误路由率、P50/P95、错误和回写 |

### 9.4 参数配置（6 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/vector/params/meta` | JWT | 可选 `task`；返回参数元信息和当前值；与 `GET /params` 使用同一序列化逻辑 |
| GET | `/api/vector/params` | JWT | 可选 `task`；返回 `ParamItem[]`：`key/value/default/source/group/label/kind/description/minimum/maximum/step/readonly/deprecated/advisory` |
| PUT | `/api/vector/params` | JWT | body `{"values":{键:值},"task":null}`；校验类型、范围和 readonly 后保存；`task` 存在时写 task 级覆盖，否则写全局覆盖，并同步进程内 Config。返回更新后的参数数组 |
| POST | `/api/vector/params/clear` | JWT | body `{"keys":[...],"task":null}`；删除指定键的 task/global 覆盖，回到文件或代码默认；只读键的残留覆盖也允许清除 |
| GET | `/api/vector/params/{task}` | JWT | 校验 task 存在后返回该 task 视角的参数；等价于 `GET /params?task=...` |
| PUT | `/api/vector/params/{task}` | JWT | 将 body 中的 `task` 强制设为路径 task，再复用全局 PUT 逻辑；body 同样是 `values`，可含其他字段但会被覆盖 |

参数更新示例：

```json
{
  "task": "general_chat",
  "values": {
    "vector.sim_th_default": 0.84,
    "vector.gap_th_default": 0.06,
    "vector.writeback_enabled": true
  }
}
```

`source` 为 `task/global/default`。`readonly=true` 的键不能通过 PUT 修改，`deprecated/advisory=true` 的键即使展示也不应视为当前决策依据。

### 9.5 样本、隔离与覆盖（10 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/vector/samples` | JWT | 查询 `task/status/source/protected/observing/q`；`limit` 1–500 默认 50、`offset` ≥0；返回 `items/total/limit/offset`。总数为过滤后、分页前数量 |
| POST | `/api/vector/samples/tombstone-batch` | JWT | body `task`、`pattern`（1–500 字符）；按模式批量墓碑，返回 `{"removed":N}`；完成后重建/刷新索引 |
| GET | `/api/vector/quarantine` | JWT | 可选 `task`；不传则遍历全部 task，返回隔离样本数组 |
| POST | `/api/vector/quarantine/{sample_id}/restore` | JWT | 可选 body `{"label":"新标签"}` 或空；恢复隔离样本，可改标签并刷新索引；不存在 404 |
| POST | `/api/vector/quarantine/{sample_id}/tombstone` | JWT | 将隔离样本永久墓碑，返回 `{"deleted":true}` |
| POST | `/api/vector/quarantine/{sample_id}/blacklist` | JWT | 根据样本文本生成规范化黑名单项并 upsert，返回 `tenant/task/normalized/label` |
| POST | `/api/vector/samples/{sample_id}/quarantine` | JWT | 可选 body `{"reason":"..."}`（最长 200，默认 `manual_report`）；隔离样本并刷新索引，返回更新后的样本 |
| POST | `/api/vector/samples/{sample_id}/restore` | JWT | 从隔离区恢复，不接受 label body；样本不存在或已永久删除时 404 |
| DELETE | `/api/vector/samples/{sample_id}` | JWT | 永久墓碑并把文本 hash 拉黑，返回 `{"deleted":true}`；不是仅从列表隐藏 |
| POST | `/api/vector/overrides` | JWT | body `task`、`tenant=default`、`text`（非空）、`label`（非空）；实时向量化文本并写入 protected override 样本，返回 `SampleItem`。task 不存在 404，文本过长 413，向量化失败 502 |

样本列表项包含 `id/task/text/label/status/protected/source/hit_count/last_hit_at/created_at/active_days/consistency/confirmations/quarantine_reason/weight/supersedes/suggested_label/quarantined_at`。不同统计接口对 tombstone 的过滤口径不完全相同：`/health` 明确排除 tombstone，而 `/stats` 仍分别统计 active/quarantined/tombstone 和 total。

### 9.6 黑名单（3 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/vector/blacklist` | JWT | 返回全部黑名单项，每项 `tenant/task/normalized/label` |
| PUT | `/api/vector/blacklist` | JWT | body 同黑名单项；服务端会再次规范化 `normalized`，upsert 后返回该项 |
| DELETE | `/api/vector/blacklist` | JWT | 查询参数 `task`、`normalized` 必填，`tenant` 默认 `default`；删除对应项并返回 `{"deleted":true}`；即使不存在也通常返回成功 |

### 9.7 健康、统计与索引维护（7 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| POST | `/api/vector/admin/reset-threshold` | JWT | 可选 body `{"task":"..."}`；重置全局或指定 task 的自适应阈值，返回 `{"reset":[...]}` |
| POST | `/api/vector/admin/rebuild` | JWT | 调用 `ensure_index()`，统计 active 样本数；返回 `indexed/backend`。不会重新 embedding 全库，也不保证丢弃现有 ANN 文件 |
| POST | `/api/vector/admin/flush` | JWT | 立即写回 embedding 与 registry JSON，返回 `{"flushed":true}` |
| POST | `/api/vector/admin/restore-backend` | JWT | 当前实现直接复用 admin rebuild；返回 `indexed/backend`，**不会把 backend 配置恢复为 numpy 或重写 properties** |
| GET | `/api/vector/stats` | JWT | 返回命中率、命中 P50、隔离/样本计数、来源计数、按日趋势、近 7 日隔离和自动升级数等；route_log 查询失败时按空日志继续 |
| GET | `/api/vector/health` | JWT | 返回 `tasks/total_samples/sample_requests/hit_rate/avg_elapsed_ms`；样本统计排除 tombstone，路由日志最多取最近 500 条且查询失败时按空处理 |
| POST | `/api/vector/reindex` | JWT | 调用 `ensure_index()`，返回 `indexed/backend`；这里的 `indexed` 使用 `len(store.iter_items())`，可能包含非 active 状态，与 admin rebuild 的 active 计数口径不同 |

向量层合计 **36 个操作**：task/window/test 5 个，日志/反馈/指标 5 个，参数 6 个，样本/隔离/override 10 个，黑名单 3 个，管理/健康/统计/索引 7 个；再加公共路由 1 个，本章共 37 个操作。

### 9.8 路由评测、配置版本与灰度（19 个操作，均需 JWT）

所有路径前缀为 `/api/router-evaluation`。评测运行固定使用创建运行时读出的样本快照，`allow_writeback=false`，并跳过线上随机灰度；可通过 `config_version`/`version` 指定历史配置快照重放。

| 方法 | 完整路径 | 用途与关键响应 |
| --- | --- | --- |
| GET | `/api/router-evaluation/sets` | 评测集列表，含 `id/name/task/sample_count/source/created_at` |
| POST | `/api/router-evaluation/sets` | 创建评测集；body `name/task/samples[]`，样本需 `input/expected_label` |
| POST | `/api/router-evaluation/sets/import` | 上传 UTF-8 CSV/JSON；可传 `task/name/set_id`，指定 `set_id` 时追加；返回 `imported_count` |
| GET | `/api/router-evaluation/sets/{set_id}` | 单个评测集元数据 |
| GET | `/api/router-evaluation/sets/{set_id}/samples` | 样本列表；`limit` 1–10000 |
| POST | `/api/router-evaluation/sets/{set_id}/samples` | 显式追加一个样本，返回 `sample_id/sample_count` |
| POST | `/api/router-evaluation/badcases` | 从 `route_log_id`、`run_id + sample_id/input` 或显式 input 创建 badcase；可指定 `set_id`，否则进入 `badcases:{task}`。**只有显式调用才入集，自动写回不会进入固定评测集** |
| POST | `/api/router-evaluation/runs/{set_id}` | 同步执行评测；body/query 可指定 `config_version`。返回 `id/status/metrics/results`；失败时 Run 落 `failed` 并返回错误 |
| GET | `/api/router-evaluation/runs` | 运行列表，可按 `set_id` 过滤；列表不携带完整 results |
| GET | `/api/router-evaluation/runs/{run_id}` | 运行状态、指标、逐样本结果和配置版本 |
| GET | `/api/router-evaluation/runs/{run_id}/metrics` | 仅状态与 metrics |
| GET | `/api/router-evaluation/versions` | 配置版本列表（含 snapshot/diff/operator/source） |
| POST | `/api/router-evaluation/versions` | 保存当前或请求体中的 `snapshot`，自动计算与上一版 diff 和操作者 |
| GET | `/api/router-evaluation/versions/{version_ref}` | 按版本号或 ID 获取快照/diff |
| POST | `/api/router-evaluation/versions/{version_ref}/apply` | 校验并应用目标快照，随后生成 `apply:<target>` 新版本；返回 `applied_version/current` |
| POST | `/api/router-evaluation/versions/{version_ref}/rollback` | 应用历史快照并生成 `rollback:<target>` 新版本；默认停用全部或指定 `task` 的灰度规则，返回 `rollout_rules_reset` |
| GET | `/api/router-evaluation/rollout` | 查询单个 task 或全部灰度规则；无规则时 task 默认 `stable/0` |
| POST | `/api/router-evaluation/rollout` | 设置 `task/mode=stable\|shadow\|percentage/candidate_version/percentage` |
| GET | `/api/router-evaluation/shadow-logs` | 查询稳定结果与候选结果的影子记录，可按 task 过滤 |

指标包括 `accuracy/macro_f1/f1_by_label/misroute_rate/search_miss_rate/false_search_rate/p50_ms/p95_ms`。配置版本保存完整运行时快照及附加审计字段；应用前按当前 schema 校验，非法快照返回 400。灰度比例使用稳定 hash；`shadow` 只记录候选结果，不改变真实返回，`percentage` 仅命中指定 task 的稳定分桶请求。当前没有独立的前端评测面板，需通过 API 或后续 UI 使用。

---

## 10. 运行时设置（3 个操作，均需 JWT）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/settings` | JWT | 返回 `current/defaults`；两者均为 `model/search/router` 完整快照 |
| PUT | `/api/settings` | JWT | 查询参数 `confirm_reembed` 默认 0；body 为完整 `RuntimeSettingsPayload`。校验并持久化到 `app_settings`，立即刷新进程内快照，返回 `current/defaults`。切换 embedding primary 且新旧 registry `dim` 均存在且不同时，必须显式 `confirm_reembed=1`，否则 400，details 含当前/目标 key、维度和 `action=confirm_reembed`。**确认参数只跳过拦截并保存设置，不会删除旧向量、不会自动重嵌知识库或向量层**；错误文案中的“删除旧向量库并重建”是要求用户后续手工处理的提示 |
| POST | `/api/settings/reset` | JWT | 删除 DB 中 `runtime` 设置并恢复 properties/代码默认，返回 `current/defaults`；不会删除模型注册表或向量数据 |

字段范围和默认值详见 05-配置中的“配置项”。PUT 不是局部 patch：`model`、`search` 通常应提交完整对象；缺失的可空角色可能按兼容规则补全，`router` 可使用 schema 默认值。

---

## 11. 网关队列、调用日志与监控（10 个操作）

这 10 个端点均使用管理员 JWT。

### 11.1 Lane 状态与控制（6 个）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/gateway/lanes` | JWT | 返回 `{"lanes":[LaneState...]}`；包含并发、等待、暂停、熔断、ETA、交互等待以及 `in_flight_items/waiting_items` 明细 |
| GET | `/api/gateway/lanes/{key}` | JWT | 返回指定 Lane；当前 `get_or_create` 会为任意 key 创建状态，因此通常不会因 key 不存在而 404 |
| POST | `/api/gateway/lanes/{key}/pause` | JWT | body 可省略或 `{"reason":"maintenance"}`；暂停放行新调用，在途继续，返回暂停后的 LaneState |
| POST | `/api/gateway/lanes/{key}/resume` | JWT | 恢复 Lane 并返回状态 |
| POST | `/api/gateway/lanes/{key}/calls/{req_id}/cancel` | JWT | 取消排队中或在途调用；成功 `success/req_id/lane_key/message`；找不到 req_id 为 404 |
| POST | `/api/gateway/lanes/{key}/calls/{req_id}/preempt` | JWT | 将排队调用提升到 REALTIME 并尝试挤掉最低优先级在途调用；仅等待队列中的调用可插队，找不到为 404 |

`LaneCallItem` 含 `req_id/priority/acquired_at/enqueued_at/source/agent_id/task_id/run_id`。`acquired_at/enqueued_at` 是 monotonic 时间戳，不是 Unix 时间。

### 11.2 模型调用日志（2 个）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/model-calls` | JWT | `limit` 1–1000 默认 100、`offset` ≥0；可按 `provider_key/registry_key/status/source/run_id/since` 过滤。返回 `items/total`；日志含时间戳、来源、优先级、目标、操作、状态、尝试次数、错误、排队/TTFT/耗时、token、预览和 options 等 |
| GET | `/api/model-calls/stats` | JWT | 可选 `since`；返回 `total/success/error/total_prompt_tokens/total_completion_tokens/avg_duration_ms/avg_queue_wait_ms/by_provider/by_op` |

`since` 的具体解析由 recorder 实现；建议传 ISO 8601 时间。`total` 在满页时仅通过“是否还有下一条”估算，不能当作精确总数用于分页器。

### 11.3 监控（2 个）

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/api/monitor/overview` | JWT | 汇总 Lane 快照、全量调用统计、运行任务和告警，返回监控总览及 `ts/alerts` 等 |
| GET | `/api/monitor/alerts` | JWT | 重新计算 overview，仅返回 `alerts/ts`；不是 SSE 端点，也没有 WebSocket |

---

## 12. Prompt 资产与版本（8 个操作，均需 JWT）

`prompts.py` 的路由级 `Depends(require_user)` 覆盖全部 8 个操作。

| 方法 | 完整路径 | 鉴权 | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET/POST/PUT/DELETE | `/api/prompts...` | JWT | Prompt CRUD；更新递增版本 |
| GET | `/api/prompts/{id}/versions` | JWT | 版本历史，按版本倒序 |
| GET | `/api/prompts/{id}/versions/{version}` | JWT | 指定版本快照 |
| POST | `/api/prompts/{id}/rollback` | JWT | 回滚到目标版本并生成新版本号 |

> Prompt 版本已接入 `general_chat` 与 `tool_chat` 的可选 `prompt_id/prompt_version`：执行时读取指定快照（未指定版本则取最新并固定到本次执行），并把实际版本写入 Task 的 `prompt_id/prompt_version`。`general_chat` 未传 `prompt_id` 时沿用原有系统提示；其他 Agent 尚未统一接入，不能宣称所有 Run 都可追溯到 Prompt 版本。

---

## 13. 公共 `/v1`：模型、Router 与 Runs

### 13.1 模型端点

| 方法 | 完整路径 | 鉴权/scope | 用途与关键参数/响应 |
| --- | --- | --- | --- |
| GET | `/v1/models` | API Key `models:read` | 返回启用且在 Key 模型白名单内的注册模型；`owned_by=provider key` |
| POST | `/v1/chat/completions` | API Key `chat:write` | 支持 temperature/max_tokens/top_p/stop/response_format/tools/tool_choice 透传；统一 request ID、usage 和 SSE chunk ID |
| POST | `/v1/embeddings` | API Key `embeddings:write` | 支持 string/string 数组；token id 数组返回 400。`encoding_format=float/base64`（float32 小端）；usage 为字符数估算，不是 Provider 精确 token |

公共错误体为 OpenAI 风格 `error.message/type/code/request_id`，响应头同时含 `X-Request-Id` 与 `X-AuraFlow-Request-Id`。Key 的 RPM/TPM/并发/预算在 Provider Lane 前检查；模型注册表可配置每百万 token 输入/输出价格，实际成本归集到成功候选。

模型名映射规则：

- 推荐直接使用 **registry key**，例如 `qwen3-chat`；实际调用的 Provider model ID 存在注册表中，不要求客户端知道 `model_id`。
- `model` 也可以是角色名。`ModelGateway` 识别 `chat/fast/general/reasoning/embedding/decision/cloud/router/other`，但运行时设置只有前七个角色中的七类绑定；`router`、`other` 经 `ModelSettings.binding()` 的未知角色分支回退到 `chat`。
- 角色按 `primary → fallback[]` 展开，跳过空值和重复 key；未注册或禁用候选会被跳过。`cloud` 是否使用云端模型完全取决于该链是否包含云端 Provider 的注册模型，没有独立的 `allow_cloud` 开关。
- 非流式调用默认 `timeout_s=60`，实际还会取 Provider timeout 与模型 timeout 的较小值；流式在首个 token 产出前可按 fallback 链切换，**一旦已经向客户端输出 delta，再发生错误不会切换到下一个模型**。
- `/v1` 调用进入 Lane 时使用 `source=api`、`priority=API(1)`，同样受本地 Provider 并发 1、熔断、队列等机制约束。当前 `ModelGateway` 对 complete/stream/embed 的单次排队超时硬编码为 3600 秒，并非客户端可控。
- 非流式与流式 chat 均透传请求中的 `temperature/max_tokens/top_p/stop/response_format/tools/tool_choice`；未传值由注册模型/运行时选项决定。流式 `tools` 调用的增量 tool_calls 尚未开放，需要工具调用时使用非流式请求。
- `/v1/embeddings` 不支持 `dimensions` 缩减；传入 `dimensions`、`logprobs` 等未实现的顶层参数返回 400，而不是静默忽略。Chat 的 `stream_options` 仅支持 `include_usage`。
- `GET /v1/models` 当前故障不影响手工填写 registry key 调用后两个端点，但角色未配置或模型调用失败时会返回 503 外壳；错误细节在统一异常处理中可能被替换为固定“服务内部错误”。

### 13.2 请求示例

```bash
curl -s http://localhost:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "chat",
    "messages": [{"role": "user", "content": "你好"}],
    "stream": false,
    "temperature": 0.3,
    "max_tokens": 256
  }'
```

流式：

```bash
curl -N http://localhost:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "general",
    "messages": [{"role": "user", "content": "用三句话介绍 AuraFlow"}],
    "stream": true
  }'
```

Embedding：

```bash
curl -s http://localhost:8000/v1/embeddings \
  -H 'Content-Type: application/json' \
  -d '{"model":"bge-base-zh","input":["第一段文本","第二段文本"]}'
```

`encoding_format` 为 `float` 时返回浮点数组；`base64` 目前仍返回浮点数组，不能宣称已实现 OpenAI base64 编码。不要把 `/v1` 当作完整兼容所有 OpenAI SDK 高级参数：`dimensions`、多模态消息和完整流式 tool_calls 尚未实现。

### 13.4 公共 Agent/Workflow Runs

| 方法 | 路径 | scope |
| --- | --- | --- |
| POST | `/v1/agents/{agent_id}/runs` | `agents:run` |
| GET | `/v1/runs/{run_id}` | `runs:read` |
| POST | `/v1/runs/{run_id}/cancel` | `agents:run` |
| GET | `/v1/runs/{run_id}/events?after_seq=0` | `runs:read` |
| POST | `/v1/workflows/{workflow_id}/runs` | `workflows:run` |
| GET | `/v1/workflow-runs/{run_id}` | `runs:read` |
| POST | `/v1/workflow-runs/{run_id}/cancel` | `workflows:run` |

- 创建支持 `Idempotency-Key`，作用域为 `api_key_id + key`；相同请求重放返回原资源（200），不同请求体返回 409。默认 202，不建立第二套执行器。
- 公共状态：`queued/running/succeeded/failed/cancelled`；Task 的 `completed` 映射为 `succeeded`，WorkflowRun 的 `completed` 同样映射为 `succeeded`。
- Run 查询/取消/事件校验 `api_key_id` 归属和 Agent 白名单；其他 Key 的资源返回 404。输入顶层 `model` 与 `model_overrides` 会在创建时检查；Worker/Workflow 实际调用每个模型候选前，网关还会按 Key 的 registry-key 白名单再次校验，防止通过默认模型或步骤覆盖绕过。
- 取消 running Task 是协作式过程，可能先返回 `status=running`、`cancel_requested=true`，不应同步宣称子进程/模型调用已立即停止。
- 事件使用 `run.started/run.completed/run.failed/run.warning` 等公共名称和递增 SSE `id`；`after_seq` 或 `Last-Event-ID` 用于回放（后者优先），响应头含 `X-Event-Protocol-Version: 1.0`。长连接空闲约 1 小时后由服务端关闭，客户端应按最后 seq 重连。
- Run/Workflow 资源含 `usage`：Agent 当前 Run 仅汇总该 `run_id` 的成功模型调用，不包含同 Task 历史 Run；Workflow 汇总各步骤子 Task 的成功调用。Workflow `output` 取最后一个有输出的步骤，`cancel_requested` 表示异步取消意图已持久化。

### 13.5 公共 Router

`POST /v1/router/route` 需要 `router:write`，请求：

```json
{"input":"帮我查一下最新资料","task":"general_chat","tenant":"default","include_trace":false,"allow_writeback":false}
```

返回 `intent/confidence/probabilities/source/model/fallback/trace/request_id`。task/tenant 必须在 Key 白名单内；公共调用默认 `allow_writeback=false`，不会把开放流量自动写入路由样本。

用量对账有两个不同口径：`ApiUsage` 按该公共请求的 `request_id` 汇总成功 `ModelCallLog` 的 Token/金额；管理端 `route_log.tokens` 只记录本次 reasoning 复核各轮的 Token。直接 decision HTTP 尚未进入 Gateway，因此不会出现在 `ModelCallLog`，也不贡献 `route_log.tokens`，不能用二者直接推算 decision 成本。

---

## 14. 管理 API Key 与 Webhook

### 14.1 API Key 管理

`/api/api-keys` 提供 GET 列表、POST 创建、PATCH 更新、`POST /{id}/revoke` 和 `GET /{id}/usage`。创建 body 可包含：

```json
{
  "name": "internal-search",
  "scopes": ["models:read", "chat:write", "agents:run", "runs:read"],
  "allowed_models": [],
  "allowed_agents": [],
  "allowed_workflows": [],
  "allowed_tasks": [],
  "allowed_tenants": [],
  "rpm_limit": 60,
  "tpm_limit": 0,
  "concurrent_limit": 2,
  "token_budget": 0,
  "budget_amount": 0,
  "budget_period": "month",
  "budget_policy": "reject"
}
```

`0` 限额表示不限制。预算周期支持 `day/month/total`；策略为 `reject/local_only/allow_overage`。Key 明文只在 POST 创建响应的 `api_key` 字段出现一次。

公共 Agent Run 和 Workflow 子 Task 会继承创建时的 `api_key_id`（失败步 retry 创建的新 WorkflowRun 也复制该字段）。后台模型调用按 `call_id` 即时、幂等写入 `api_usage` 并累计预算；同一调用不会重复扣费。公共 Chat/Router 则在请求结束按 `request_id` 汇总，不与该路径重复计算。`GET /api/api-keys/{id}/usage` 的 `operation` 可区分 `agent.model_call` 与公共请求操作。

### 14.2 Webhook

`/api/webhooks` 提供端点列表/创建/修改/停用、`GET /deliveries` 和 `POST /deliveries/{id}/replay`。请求头包含：

```text
X-AuraFlow-Event: run.completed
X-AuraFlow-Event-Id: <event_id>
X-AuraFlow-Timestamp: <unix seconds>
X-AuraFlow-Signature: sha256=<HMAC>
Idempotency-Key: <event_id>
```

签名原文为 `"{timestamp}.{event_id}." + raw_body`。状态变更与 outbox 同事务写入；投递失败指数退避。默认禁止 Webhook URL 指向 loopback/私网/保留地址，可信内网确需使用时由管理员显式设置 `webhook.allow_private=true`。

---

## 15. SSE 事件协议（Chat 与 Task）

### 15.1 帧格式、seq 与重放

两个端点都返回 `text/event-stream`，并带：

```http
Cache-Control: no-cache
Connection: keep-alive
X-Event-Protocol-Version: 1.0
```

每条持久化事件的实际格式为：

```text
event: message_delta
id: 17
data: {"delta":"你好","seq":17}

```

- `id` 与 JSON `data.seq` 相同；seq 在各自 **scope + scope_id** 内从 1 单调递增。
- Chat 使用 scope=`message`、scope_id=assistant message ID；Task 使用 scope=`run`、scope_id=最新 run ID。
- 服务端按 `seq > after_seq` 查询并升序回放，然后轮询新事件。
- `Last-Event-ID` 解析为整数并取 `max(n,0)`；缺失/非法值按 0。HTTP 头只在非 0 时由前端发送，但直接用 curl 发 0 也等价于从头回放。
- 没有 SSE `retry:` 字段，也没有注释型 heartbeat 帧。空闲时服务端约每 1 秒查询一次数据库/等待进程内唤醒；这不是网络心跳，中间代理可能因长时间无字节而超时。
- 回放或实时读取到 `run_completed`、`error` 记录后，发送完该记录并关闭。若 scope 对应消息/run 已处于终态且确认没有更多事件，也会关闭，但不会额外合成一条终态事件。
- 任务端点启动时若找不到 run，最多等待约 10 秒，然后无事件关闭。

### 15.2 当前实际事件名与 data

事件表由代码中的 emit 点得出；不要把旧文档的“固定 9 类事件”当成当前保证。

| scope | 事件名 | 当前产生位置与主要 data |
| --- | --- | --- |
| `message` | `user_input` | 提交时记录到**用户消息自己的 scope**：`{content,seq}`；不是 assistant 订阅流中的常规事件 |
| `message` | `debug` | 路由决策、搜索/抓取/清洗/分块/召回/校验、回答完成等：常见 `stage/message` 及 `need_search/label/reason/source/queries/round/results/...`；主要用于 `/debug` |
| `message` | `thinking_delta` | 思考模型的推理增量：`{delta}`；不进入正文 |
| `message` | `message_delta` | 正文增量：`{delta}`；联网路径开头发送固定占位 `正在联网核对…`，降级时还可能发送提示段落 |
| `message` | `tool_called` | 联网搜索开始：`{run_id,tool:"search",args:{queries:[...]}}` |
| `message` | `warning` | `search_failed`、`evidence_insufficient` 等：`{code,message}` |
| `message` | `run_completed` | 成功：`{run_id,status:"succeeded",result:{text},search_mode:"none\|searched",degraded:bool,citations:[...]}`；取消：`status="cancelled"`、`result.text` 为已生成内容，通常无 citations |
| `message` | `error` | 模型超时 `model_timeout` 或其他生成异常 `internal_error`：`{code,message}`；随后消息状态为 failed |
| `run` | `run_started` | Worker 开始执行：`{run_id,task_id}` |
| `run` | `step_progress` | 文档解析/批处理等进度：文档场景有 `step_name/progress/chunks/...`；批处理场景有 `done/failed/skipped/total/rate_per_min/eta_s`，并非统一 payload schema |
| `run` | `warning` | 例如任务失败准备重试：`{code:"retrying",message}`；文档 Agent 也可能发 `duplicate_document/parse_failed/summary_failed/tags_failed` |
| `run` | `run_completed` | 成功：`{run_id,status:"succeeded",result:<Agent output>}`；取消：`status="cancelled",result={}` |
| `run` | `error` | 最终失败：`{code:<error_type>,message:"任务执行失败",run_id}`；`code` 与 run 的 `error_type` 对应 |
| `run` | `artifact_created` | 仅 `BaseAgent.run_stream` 默认包装实现会产出；**当前 Worker 调用的是 `agent.run()`，所以普通任务执行通常不会经任务 SSE 发出该事件** |

当前代码中**没有 `step_started` 的 emit 点**；前端类型和 UI 仍兼容它，但不能依赖服务端一定会发送。`run_completed` 的 `result` 结构由 Agent 的 output schema 决定，不同 Agent 不同。

### 15.3 前端 fetch 重连规则

`frontend/src/api/sse.ts` 没有使用原生 `EventSource`，而是 `fetch + ReadableStream`，以便设置 Bearer 头：

- 请求头：`Accept: text/event-stream`、`Cache-Control: no-cache`、`Authorization: Bearer <token>`；`cache:"no-store"`。
- 仅当已处理 seq > 0 时发送 `Last-Event-ID: <seq>`。
- 优先使用 `payload.seq`，否则使用 SSE `id`，再否则使用 `currentSeq + 1`；只接受严格递增 seq，重复和乱序事件直接丢弃。
- 收到 `run_completed` 或 `error`（默认终态集合）后主动 abort 并以 `closed` 状态结束。
- 网络异常、流提前关闭、HTTP 429 或 5xx 会重连；普通 4xx（除 401/429）直接失败。
- 最多 8 次重试，延迟为 `1s × 2^attempt`，上限 15 秒；连接成功后 attempt 清零。
- 401 时最多尝试一次 refresh；成功则用新 token 重连，失败进入 `failed/unauthorized`。
- 不解析或响应 SSE `retry:` 指令，也没有客户端应用层心跳超时；如果连接保持但长期无任何字节，读取会继续等待。
- 新建消息后的首次连接从 seq 0 回放；页面切换历史会话并恢复 streaming 消息时也以 `initialSeq=0` 续订。用户手动重试时可能使用本地保存的 `lastSeq`，之后断线重连均从当前已处理 seq 继续。

---

## 15. curl 登录与对话完整链路

以下示例使用 shell 变量，不含真实密码、JWT 或 API Key。`your-password` 应替换为部署时管理员口令，而不是 Argon2 哈希本身。

```bash
# 1) 登录并手工取出 access_token（也可用 jq -r '.access_token'）
curl -s http://localhost:8000/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"your-password"}'

export ACCESS_TOKEN='<粘贴 access_token>'

# 2) 创建会话
curl -s -X POST http://localhost:8000/api/chat/sessions \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title":"curl 验证"}'

export SESSION_ID='<上一步的 id>'

# 3) 发送消息；新请求请更换 Idempotency-Key
curl -s -X POST "http://localhost:8000/api/chat/sessions/$SESSION_ID/messages" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: 7d2a5e91-3c64-4f8b-9a20-example' \
  -d '{"content":"你好","search_mode":"none"}'

export MESSAGE_ID='<上一步的 message_id>'

# 4) 订阅事件；断线后把 0 改为最后处理的 seq
curl -N "http://localhost:8000/api/chat/messages/$MESSAGE_ID/events" \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Accept: text/event-stream' \
  -H 'Last-Event-ID: 0'
```

调用需要 JWT 的路由判定：

```bash
curl -s -X POST http://localhost:8000/api/router/route \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"state":"你好","task":"general_chat"}'
```

调用无鉴权的内网 OpenAI 兼容端点不需要 token：

```bash
curl -s http://localhost:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"chat","messages":[{"role":"user","content":"你好"}]}'
```
