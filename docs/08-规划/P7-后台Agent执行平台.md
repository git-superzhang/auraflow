# P7 后台 Agent 执行平台与模型网关重构方案

> 适用阶段：P7（项目定位重构：公开路由接口 + 本地模型网关 + 7×24 Agent 执行 + Agent 提供商）
> 最后更新：2026-12-02
> 对应代码版本：`2026-12-02 工作区`
> 状态：**已实现（2026-12-02）**，本文保留为设计溯源；现行实现说明见 [../docs/README.md](../README.md)

---

## 1. 背景、定位与目标

### 1.1 项目新定位（四个能力面）

| 能力面 | 含义 | 现状 | 本阶段处理 |
| --- | --- | --- | --- |
| 公开路由接口 | 对外提供意图路由 `/api/router/route` | **已落地** | 不改协议，补充配额与调用统计扩展位 |
| 本地模型网关 | 统一模型入口，叠加**前置排队、优先级、调用日志** | 入口已统一，**无排队、无调用日志** | 重点改造（§5） |
| 7×24 Agent 执行 | 常驻进程内持续执行长时批处理与定时 Agent | 单 Worker 串行，无断点续跑、定时不持久化 | 重点改造（§6） |
| Agent 提供商 | Agent 可插拔、可配置、可扩展；并可作为「能力」对外发布 | 文件系统扫描注册，仅 2 个内建 Agent | 重点改造（§6.2、§6.3） |

### 1.2 现状与差距

| 现状 | 文件 | 问题 |
| --- | --- | --- |
| `ModelGateway` 直接调用适配器，无并发控制 | `infra/model_gateway.py` | 本地模型服务器**核显（iGPU）+ 4 核 CPU，vulkan 推理，生成 5~10 t/s**，一次只能有效处理一个推理请求：并发请求直接打到 llama.cpp/Ollama，表现为超时或互相拖慢；看不到排队情况 |
| 模型调用只累计 `TokenStats`，无逐次记录 | `infra/model_gateway.py` | 无法回答「刚才哪次调用慢、提示词是什么、谁发起的」 |
| 单 Worker 串行所有后台任务 | `domain/runtime/worker.py` | 10 小时批量任务会饿死其它后台任务；非模型任务（wget 归档）也被模型任务阻塞 |
| 恢复 = 整体重放，靠 Agent 自身幂等 | `worker.recover()` | 长批处理务重跑成本高；没有「已完成多少、从哪里继续」的记录 |
| 定时作业为 APScheduler 内存 jobstore | `domain/runtime/scheduler.py` | 重启即丢；`task.low_peak.*` 低峰窗口仅配置、未实现 |
| 联网搜索逻辑内嵌在 `GeneralChatAgent._collect_evidence` | `domain/agents/general_chat_agent.py` | 其它 Agent 无法复用搜索能力 |
| `Artifact` 表与 `ArtifactStore` 只有协议无实现 | `db/models.py`、`agents/base.py` | 批处理产物无处落、无法下载 |
| Agent 只有文件系统扫描一种来源，无「同一 Agent 多套配置」 | `agents/registry.py` | 无法做到可配置；第三方 Agent 无法接入 |

### 1.3 目标（可验收）

1. **模型调用全量受控**：所有进入本地 Provider 的调用经网关排队，同一时刻本地 Provider 并发 = 1；交互请求优先于后台批处理。
2. **队列可见**：网关页实时显示每个 Provider 的在途调用、等待队列（谁发起、等多久、预计还要等多久）。
3. **调用可追溯**：每次模型调用有完整记录（发起方、Task/Run/消息、模型、排队时长、首字、总耗时、token、提示词与输出原文）。
4. **7 个 P1 Agent 落地**：全部基于统一的批处理内核，支持断点续跑、暂停、只重试失败项、产物下载。
5. **联网搜索 Agent 化**：搜索管线抽成可复用能力，`general_chat` 与新 `web_search` Agent 共用同一条链路。
6. **Agent 可插拔可配置**：新增 Agent 只加文件或安装一个包；同一 Agent 可配置出多个实例并绑定各自的默认参数与定时间表。
7. **Agent 监控**：运行总览、Run 时间线（步骤 + 模型调用）、Agent 健康度、定时间表状态、阈值告警。

### 1.4 非目标

- 不部署、不管理 Ollama / llama.cpp / SearXNG（仍为外部已部署服务）。
- 不引入 Kubernetes、消息队列、Redis、Kafka、Celery、LangChain。
- 不做多租户、配额计费、审批流；对外调用的 API Key 鉴权仅保留扩展位（P1 沿用 JWT）。
- 不做模型微调、训练、数据合成。
- 不实现完整 A2A / MCP 协议栈，只对齐其清单（Agent Card）形态。

---

## 2. 约束

| 类型 | 约束 |
| --- | --- |
| 部署形态 | 单机（N150 主机）、FastAPI 单进程 + 进程内 asyncio；不拆 Worker 容器 |
| 依赖边界 | 不引入中间件；新增 Python 依赖仅限轻量纯 Python 库（`croniter`）与系统 `wget` |
| 模型并发 | 本地 Provider 不支持并发调用（每 Provider 并发 = 1）；云端 Provider 可放宽 |
| 数据与兼容 | SQLite 仍为唯一真相源；新增表通过 Alembic 迁移；现有 `tasks/runs/steps` 表只增列不删列 |
| 资源 | N150 为 4 核低功耗 CPU + 核显（iGPU），无独显；本地推理为 llama.cpp **vulkan** 后端（核显 offload），生成 5~10 t/s（峰值 15 t/s）；模型调用严格串行，CPU 密集步骤（解析 PDF）与模型推理错峰执行；批处理逐项让出 |
| 安全 | 现有 JWT 鉴权不变；第三方 Agent 包按「声明式能力」约束（§6.3） |
| 既有硬约束 | 继续满足：模型只经 `ModelGateway`、模型名称不硬编码、Agent 不 import FastAPI/SQLAlchemy、配置用 properties |

### 2.1 部署环境与模型适配（2026-12-02 修订）

**关键修订**：本地模型服务器为 **4 核 CPU + 核显（iGPU）**、无独显，推理后端为 llama.cpp **vulkan** 后端（核显 offload，与既有「vulkan / iGPU offload」一致）。4 核 CPU 与核显与 AuraFlow 应用进程同机共享，生成速度一般 **5~10 t/s**、峰值 15 t/s。

该事实对本方案的三个直接影响：

1. **模型严格串行**：核显 + 4 核 CPU 推理资源有限，一次只能有效执行一个推理请求，§5 LaneGate 的「并发=1」是硬约束而非优化项。
2. **token 速度预算**：一次 256 token 输出在 7 t/s 下约 36s、512 token 约 73s。交互路径（`realtime`）必须用最小模型 + 短输出；长输出只在批处理/低峰窗口执行。
3. **提示词前缀也慢**：核显 + CPU 的 prompt 预处理（prefill）同样受限，长上下文合成首字延迟显著。§8 搜索链路「只把 Top-K 片段入模」不仅省 token，更是**控制首字延迟**的必要手段。

**模型角色预适配**（下表为参考映射，用于提前设计角色语义与维度校验，**不写入代码、不硬编码**，运行时仍以 `model_registry` 人工注册为准）：

| 模型（参考） | 建议角色 | 关键属性 | 适配要点 |
| --- | --- | --- | --- |
| MiniCPM5-2B-Q4_K_M | `fast` | 2B，最小最快 | 交互首字、打标、路由分类、轻量摘要 |
| LFM2.5-8B-A1B-Q4_K_M | `general`（首选候选） | 8B 总量 / 激活约 1B（MoE 稀疏），推理速度接近小模型、质量接近 8B | 联网合成、翻译、报告；需用 `model_benchmark` 实测确认 |
| Qwen3-4B-Instruct-2507-IQ4_NL | `reasoning` / `general` 高质量档 | 4B 稠密，质量最高、最慢 | 推理/数学/代码/多步、judge 打分 |
| d1-2B-Q4_K_M | `router` | 2B 意图分类 | 路由判定；非 Ollama Provider 自动跳过 d1router |
| bge-base-zh-v1.5-q8_0 | `embedding`（搜索/路由，dim=768） | 512 token 上限 | 联网检索向量、路由向量层 |
| Qwen3-Embedding-0.6B-Q8_0 | `embedding`（知识库，dim=1024） | 长上下文 | 知识库向量 |

- 两条 embedding 链路**维度不同（768 vs 1024）**，注册时须校验 `dim`，切换模型必须重嵌入；与既有「搜索/知识库 embedding 解耦」约束一致。
- 角色归类是**人工决策**，上表仅为默认 seed 建议；最终以 `model_registry` 为准，并用 `model_benchmark` Agent 的 latency/generation 指标校准。

---

## 3. 依赖

| 依赖项 | 现状 | 本方案依赖的能力 |
| --- | --- | --- |
| `ModelGateway` + `RegistryResolver` + Provider 适配器 | 已实现（P6） | 在 `complete/stream/embed` 外包一层排队与日志 |
| `Worker` / `TaskQueue` / `Scheduler` | 已实现 | 改造为多槽 Worker + 持久化调度 |
| `EventEmitter` / `EventRecord` / SSE | 已实现 | 进度事件、网关实时事件 |
| `Artifact` 表 | 已建表、未使用 | 实现文件型 `ArtifactStore` |
| `DocumentStore` / `Chunk` / FTS5 | 已实现 | 全量向量化 Agent |
| 搜索管线 `fetch/clean/chunk/retrieve/verifier` | 已实现 | 抽成可复用能力 |
| `scripts/migrate_embed.py`、`vector_smoke.py` | 已实现 | 向量化 Agent 复用其迁移与冒烟逻辑 |
| `OutputVerifier.complete_json` | 已实现 | 标注、结构化抽取的输出校验 |
| 外部：llama.cpp-server / Ollama | 已部署 | Provider 端点；不支持并发 |
| 外部：SearXNG | 已部署 | `web_search` 能力 |
| 系统：`wget` | 待确认已安装 | `web_archive` Agent（缺失时给出明确提示） |

---

## 4. 总体设计

### 4.1 架构图

```mermaid
flowchart TB
    subgraph callers["调用方"]
        CHAT[ChatService / general_chat]
        APIP[公开网关 OpenAI 兼容端点]
        AG[后台 Agents]
    end

    subgraph gateway["ModelGateway（统一入口）"]
        CTX[CallContext<br/>contextvars 传播]
        ANCHOR[锚点 fallback 链]
        GATE[LaneGate<br/>每 Provider 一个通道<br/>优先级 + 老化 + 熔断 + 超时]
        LOG[CallRecorder<br/>逐次调用日志]
    end

    CTX --> ANCHOR --> GATE --> LOG
    CHAT --> CTX
    APIP --> CTX
    AG --> CTX
    LOG --> AD[ProviderAdapter ×3]
    AD --> L[(本地 llama.cpp / Ollama<br/>并发=1)]
    AD --> C[(云端 OpenAI 兼容<br/>并发=N)]
    GATE -.实时快照.-> UI[前端 模型网关页]
    LOG --> DB[(model_call_log)]
```

### 4.2 分层与依赖规则

```mermaid
flowchart TB
    subgraph L4["领域层"]
        SDK["Agent SDK<br/>BaseAgent / BatchRunner / Skills / ItemSource"]
        AGS["Agents（内建 7 个 + general_chat + document）"]
        RT["Task Runtime<br/>TaskQueue / Worker 多槽 / ScheduleService"]
    end
    subgraph L5["基础设施抽象层"]
        MG["ModelGateway<br/>+ LaneGate + CallRecorder"]
        SK["web_search / archive / embed 能力实现"]
        AS["ArtifactStore（文件型）"]
        LS["BatchStore（batch_items）"]
    end
    L4 --> L5
```

1. Agent 只依赖 SDK 抽象（`ModelGateway`、`BatchStore`、`ArtifactStore`、`ItemSource`、Skills），不感知排队、日志、持久化实现。
2. 排队与日志在 `ModelGateway` 内部完成，**Agent 与服务层零改动**即可获得受控并发。
3. 批处理通用逻辑（分片、进度、断点、重试、让出）全部收敛到 `BatchRunner`，各 Agent 只写「单条怎么处理」。

### 4.3 成熟实现对照（借鉴什么、为何不直接引入）

| 需求 | 借鉴的成熟实现 | 借鉴点 | 本方案做法 |
| --- | --- | --- | --- |
| 网关排队 | LiteLLM Proxy 的 deployment 级 `max_parallel_requests` + priority 路由；API 网关的连接上限排队 | 并发上限按部署点设置、请求带优先级 | 每 Provider 一个 Lane，`asyncio` 优先级队列 + 老化 |
| 防饿死 | 多级反馈队列（MLFQ） | 等待越久优先级越高 | 每 60s 等待提升一级 |
| 熔断 | resilience4j / pybreaker 三态 | closed → open → half-open | 每 Lane 一个熔断器 |
| 调用追踪 | OpenTelemetry 的 contextvars 上下文传播；Langfuse generations | 逐次 generation 记录并与 trace 关联 | `CallContext` + `model_call_log` |
| 批处理断点 | MapReduce；持久化任务队列的 job 表 | 逐项状态表是断点真相源 | `batch_items` 台账 |
| 调度 | cron + `croniter`；APScheduler 的 misfire 策略 | cron 表达式、错过触发策略 | `schedules` 表 + 启动重注册 |
| 插件发现 | setuptools entry points（pytest 插件 / Sphinx 扩展） | 包安装即发现、无需改宿主 | `auraflow.agents` entry point 组 |
| Agent 发布 | A2A 的 Agent Card | 标准化的能力清单 | `GET /api/agents/{id}/card` |
| 模型评测 | lm-evaluation-harness / HELM 的指标定义 | accuracy、exact_match、recall@k | `model_benchmark` 指标集 |
| Prompt 优化 | GEPA / DSPy MIPROv2 的「反思 → 变异 → 评估」循环；promptfoo 的 A/B | 小批量反思、留出集验证、成对比较 | `prompt_lab` |
| 长文摘要 | LangChain 的 map-reduce / refine | 先分块摘要再归并（只借思想不引依赖） | `doc_digest` |
| 翻译 | 分段对齐 + 占位符保护 | 占位符遮蔽 URL / 数字 / 代码后还原 | `batch_translate` |
| 网页归档 | `wget --mirror` / WARC | 成熟工具直接调用 | `web_archive` |
| 监控指标 | RED 方法（Rate / Errors / Duration） | 统一按此口径统计 | 监控接口 |

---

## 5. 模型网关前置处理（LaneGate）

### 5.1 问题定义

N150 上本地推理服务一次只能处理一个请求。现状网关把调用直接转发，结果有三类：

| 场景 | 现象 |
| --- | --- |
| 后台批处理跑着，用户来聊天 | 聊天请求与批处理请求同时到达模型，聊天首字被拖到数十秒或超时 |
| 多个 Agent 同时跑 | 互相排队发生在模型服务内部，AuraFlow 看不到也管不了 |
| 调用慢或失败 | 无法回溯是哪个任务、哪个提示词、哪次调用

结论：并发控制必须前移到网关，模型服务永远只看到 1 个在途请求。

### 5.2 通道（Lane）：按 Provider 一条

```python
# backend/app/infra/gateway/lane.py（新增）
@dataclass
class LaneConfig:
    max_concurrency: int = 1        # 本地=1；云端按 providers 表覆盖，默认 4
    queue_timeout_s: float = 3600.0 # 排队超时，超时抛 QueueTimeout
    max_queue_size: int = 500       # 等待上限，超出直接拒绝（QueueOverflow）

class Lane:
    key: str                        # = provider key
    async def acquire(req: CallRequest) -> None      # 入队 → 等待 → 获得执行权
    async def release(call_id: str) -> None          # 归还 + 唤醒下一个
    def snapshot() -> LaneSnapshot                    # 在途 + 等待队列
    def pause(reason) / def resume()                   # 暂停接收（排空后维护）
```

规则：

1. `Lane` 与 `model_providers.key` 一一对应。本地 llama.cpp、Ollama 对话、Ollama 向量若是不同端点，就是不同 Lane，各自并发 = 1。
2. 并发上限取值顺序：`model_providers.max_concurrency`（非空）> `gateway.properties` 按 Provider 类型的默认值（`ollama`/`llamacpp` = 1，`openai_compat` = 4）。
3. 同一 Lane 内严格按优先级出队；一次「模型调用」是排队单元（一次 `chat`、一次 `stream`、一次批量 `embed` 各算一次）。流式调用在整个生成期间持有 Lane。
4. 熔断器状态为 `open` 时 `acquire` 立即抛 `BreakerOpen`，由锚点 fallback 链切到下一个候选（可跨 Provider），不占用等待时间。

### 5.3 优先级与老化

| 级别 | 名称 | 来源 | 排队超时默认 |
| --- | --- | --- | --- |
| 0 | `realtime` | 聊天的每一次模型调用（判定、直答、联网合成） | 120s |
| 1 | `api` | 公开网关 `/v1/*` 调用 | 300s |
| 2 | `system` | 向量层写回、路由向量索引、Provider 探活 | 600s |
| 3 | `batch` | 后台 Agent 批处理项 | 3600s |
| 4 | `idle` | 低峰窗口任务、维护类（全量重嵌入、归档入库） | 7200s |

- 出队键：`(有效优先级, 入队序号)` 升序。有效优先级 = `max(0, 初始级别 - 已等待秒数 // 老化间隔)`，老化间隔默认 60s。
- 老化保证批处理不会被持续不断的交互请求饿死；代价是交互请求最坏需要等一次批处理调用完成。CPU 推理 5~10 t/s 下，**后台调用的 `max_tokens` 默认上限为 256**（`gateway.batch_max_tokens`，约 30~50s/次），把单次占用时间压短；批处理的长输出应拆成多条短调用或放入低峰窗口。
- 实现取舍：等待队列长度上限 500，每次释放时线性扫描求最小键即可，不需要堆结构，代码更直观。

### 5.4 调用上下文（CallContext）

```python
# backend/app/infra/gateway/context.py（新增）
@dataclass
class CallContext:
    call_id: str
    source: str                 # chat | api | agent | system
    priority: int               # 0~4
    task_id: str | None = None
    run_id: str | None = None
    agent_id: str | None = None
    message_id: str | None = None
    request_id: str | None = None

_current: ContextVar[CallContext | None] = ContextVar("auraflow_call_ctx", default=None)
```

- `Worker._execute` 进入任务时设置 `CallContext(source="agent", priority=3, task/run/agent)`；`ChatService` 处理消息时设置 `source="chat", priority=0`；公开网关设置 `source="api", priority=1`；未设置时按 `system`。
- 通过 `contextvars` 自动随 asyncio 任务传播，Agent 代码无需感知。
- API 约定：优先级只能由入口层设置，Agent 不得自行提升优先级（单测断言）。

### 5.5 交互让行与等待提示

- 聊天请求进入 Lane 后若前面有在途调用，`ChatService` 先发一条 `debug` 事件（`stage=queue_wait`，`position`、`estimated_wait_s`、`blocked_by=agent:xxx`），前端在对话页显示「排队中 · 前面 1 个后台调用」。
- Lane 上同时存在 ≥1 个 `realtime` 等待者时，记 `interactive_pending` 标志；后台 Agent 的批处理项在两条调用之间检查该标志并主动 `await asyncio.sleep(0)` 让出（实际上由优先级保证，标志只用于监控展示与 ETA 修正）。
- 预计等待：`ETA = 在途调用已耗时与该 (model, op) 平均耗时之差（最小 0）+ 前方同级及更高优先级等待数 × 平均耗时`。平均耗时按 `(model_key, op)` 维护 EWMA（α=0.2），初始取该模型最近 20 条日志的中位数。

### 5.6 熔断、超时与拒绝

| 机制 | 参数（默认） | 行为 |
| --- | --- | --- |
| 排队超时 | 按优先级，见 §5.3 | 抛 `QueueTimeout`；`error_type=queue_timeout`，列入 `RETRYABLE`，任务退避重试 |
| 队列上限 | `max_queue_size=500` | 抛 `QueueOverflow`；任务直接 `failed`，提示「模型通道繁忙」 |
| 熔断 | 连续失败 5 次或 60s 窗口失败率 ≥ 80%（样本 ≥ 5）→ `open` 60s → `half_open` 放行 1 次探测 | `open` 期间直接 `BreakerOpen`；`half_open` 成功 → `closed`，失败 → 重新 `open` |
| 手动暂停 | `POST /api/gateway/lanes/{key}/pause` | 不再放行新调用，在途调用正常完成；用于模型服务维护 |
| 调用超时 | 沿用现状：非流式 `timeout_s`，流式仅空闲读超时 | 不变；排队等待时间不计入调用超时 |

### 5.7 模型调用日志（CallRecorder）

#### 5.7.1 记录内容

每次调用产生一条 `model_call_log`（摘要入库）+ 一份完整请求/响应文件。

| 字段组 | 字段 |
| --- | --- |
| 身份 | `id`、`call_id`、`ts_queued`、`ts_started`、`ts_finished` |
| 发起方 | `source`、`priority`、`request_id`、`message_id`、`task_id`、`run_id`、`agent_id` |
| 模型 | `target`（角色或 registry key）、`registry_key`、`provider_key`、`model_id`、`op`（chat/stream/embed） |
| 结果 | `status`（ok / error / timeout / cancelled / queue_timeout / breaker_open / fallback）、`attempt`、`error_type`、`http_status` |
| 耗时 | `queue_wait_ms`、`ttft_ms`（流式首增量）、`duration_ms` |
| 用量 | `prompt_tokens`、`completion_tokens`、`tokens_per_sec`、`batch_size`（embed） |
| 预览 | `prompt_preview`、`output_preview`（各截断 500 字） |
| 参数 | `options_json`（temperature、max_tokens、num_ctx 等） |
| 全文 | `detail_ref`（完整提示词与输出文件路径） |

#### 5.7.2 存储与保留

- 表：`model_call_log`（§10.1），索引 `(ts_started)`、`(run_id)`、`(registry_key, status)`。
- 全文文件：`data/model_calls/YYYYMMDD/{call_id}.json`（`messages`、`output.text`、`output.thinking`、`usage`、错误堆栈）。
- 保留策略：DB 摘要默认保留 30 天且最多 5 万行；全文文件 7 天；由 Scheduler 每日 03:30 清理（配置见 §13）。
- 写入时机：`queued` 事件只在内存中；`finished` 时一次性 INSERT，避免每条调用多次写 SQLite。
- 结构化日志事件：`model_call_finished`（含全部摘要字段）、`lane_breaker_state`、`lane_paused`。

#### 5.7.3 与现有日志的关系

- `logging_conf.py` 已有 `request_id` 字段；新增 `call_id`、`task_id`、`run_id`、`agent_id` 到 JSON 日志白名单，保证普通日志能与调用日志对齐。
- `TokenStats`（累计值）保留不变，`/api/system/health` 的 token 口径不受影响。

### 5.8 网关内部调用链（改造后）

```
Agent → ModelGateway.complete(target, messages)
  1. 读取 CallContext（contextvars）                 # 无则默认 system/2
  2. 展开锚点链 → [(model, adapter), ...]
  3. 对每个候选：
       lane = lanes[provider_key]
       lane.check()  → BreakerOpen / QueueOverflow → 记录并切下一个候选
       await lane.acquire()                           # 排队；超时 → QueueTimeout
       try:   adapter.chat(...)（现有逻辑）
       finally: lane.release(); recorder.record(...)
       成功 → 返回
       NetworkError/ServerError → 切下一个候选（现有 fallback 规则不变）
  4. 全部失败 → 抛出最后一个错误
```

对 `stream`：在 `acquire` 之后才打开迭代器，`release` 放在 `finally`；fallback 仍遵守「未产出任何增量才允许切换」。

### 5.9 公开网关端点（OpenAI 兼容）

让局域网内其它工具也能通过 AuraFlow 使用受排队的本地模型：

| 端点 | 说明 |
| --- | --- |
| `POST /v1/chat/completions` | `model` 填 registry key 或角色别名（`fast`/`general`/...）；支持 `stream=true`；请求头 `X-Priority` 可选（默认 `api`） |
| `POST /v1/embeddings` | 同上 |
| `GET /v1/models` | 返回已注册且启用的模型 |

- 实现：新增 `OpenAiCompatServer`，请求/响应转换与 `OpenAICompatAdapter` 的解析逻辑对称复用（同一组工具函数）。
- 排队等待期间流式请求保持连接但不输出；超过 30s 未获得 Lane 时发一条 SSE 注释行 `: queued position=N`（OpenAI 客户端会忽略）。
- 鉴权沿用 JWT；API Key 鉴权为扩展位。
- 该步可独立裁剪，不影响 §5.2~§5.8。

---

## 6. Agent 执行平台

### 6.1 核心概念

| 概念 | 定义 | 载体 |
| --- | --- | --- |
| Agent | 一类可执行能力（如「批量翻译」），声明输入/输出 Schema 与资源类型 | 一个 `*_agent.py` |
| AgentProvider | Agent 的**供给来源**：内建包、第三方 pip 包、外部 HTTP 服务 | entry point / `agent_providers` 配置 |
| Agent 配置实例 | 同一 Agent 的一套预设参数 + 模型绑定 + 时间表（如「周报 zh→en 翻译」） | `agent_configs` 表 |
| Skill | 可被多个 Agent 复用的无状态能力（`web_search`、`archive`、`embed`） | `domain/skills/` |
| 批处理任务 | 对一批条目逐项执行同一步骤的长任务 | `tasks` + `batch_items` |
| 产物 | 任务输出文件（JSONL / CSV / Markdown / 目录） | `artifacts` 表 + 文件 |

「Agent 提供商」在本方案中取两层含义：**对内**，Agent 从不同来源可插拔接入；**对外**，AuraFlow 把每个 Agent 以标准清单（Agent Card）+ 任务 API 发布为可调用能力。

### 6.2 AgentSpec 扩展

```python
class ResourceClass(str, Enum):
    MODEL = "model"   # 主要耗时在模型调用（占 model 槽）
    IO = "io"         # 主要耗时在网络/磁盘（占 io 槽）
    CPU = "cpu"       # 主要耗时在本地解析（占 cpu 槽）

class AgentSpec(BaseModel):
    # —— 现有字段保持不变 ——
    name: str; version: str; description: str
    input_schema: type[BaseModel]; output_schema: type[BaseModel]
    execution_mode: ExecutionMode; default_model_profile: str
    allow_cloud: bool; estimated_duration_ms: int; resource_level: ResourceLevel
    # —— P7 新增 ——
    resource_class: ResourceClass = ResourceClass.MODEL
    supports_batch: bool = False                 # 是否基于 BatchRunner
    roles_used: list[str] = []                   # 使用哪些模型角色，用于实例绑定与监控
    config_schema: type[BaseModel] | None = None # 可配置项（实例默认值的 Schema）
    provider: str = "builtin"                    # 所属 AgentProvider key
    min_interval_s: int = 0                      # 两次触发的最小间隔（限频）
```

- `roles_used` 决定配置实例可覆盖的模型：实例可把 `fast` 等角色替换为任意已注册模型 key（Agent 代码仍按角色调用，网关按「实例覆盖 → 全局锚点」解析）。
- 前端表单直接由 `input_schema` + `config_schema` 的 JSON Schema 渲染，新增 Agent 无需新增页面组件。

### 6.3 AgentProvider：可插拔

#### 6.3.1 三种来源

| 类型 | 接入方式 | 发现时机 | 适用 |
| --- | --- | --- | --- |
| `builtin` | `app/domain/agents/*_agent.py`（现状扫描） | 启动 | 内建 Agent |
| `package` | 第三方包在 `pyproject` 声明 entry point 组 `auraflow.agents`，值为「返回 `(SPEC, create_agent)` 列表的工厂」 | 启动，`importlib.metadata.entry_points` | 团队共享、社区分发 |
| `http` | `agent_providers` 表一行配置：目标 URL、输入/输出 Schema、鉴权方式 | 启动读表 | Dify / Coze / n8n 等外部工作流 |

#### 6.3.2 包清单

每个 `package` 类型 Provider 提供模块级 `PROVIDER`：

```python
PROVIDER = AgentProviderMeta(
    key="acme-agents",
    name="ACME 行业 Agent 包",
    version="1.0.0",
    agents=["acme_invoice_agent", "acme_contract_agent"],   # 模块名列表
    settings_schema=None,                                  # Provider 级设置（如第三方 API Key），走 Fernet 加密存储
    capabilities=["model", "network"],                    # 声明：model / network / fs.read / fs.write / shell
)
```

- **能力声明**：`AgentDeps` 按 Provider 声明注入依赖；未声明 `network` 的 Agent 调 `web_search` Skill 时在 `instantiate` 阶段即被拒绝（`AgentCapabilityError`），而不是运行时才报错。
- `shell` 能力仅内建 `web_archive` 使用；第三方包默认不授予。
- 禁止热加载：安装/卸载后重启生效（与现状一致）。

#### 6.3.3 `http` 类型：外部工作流包装为 Agent

- 配置字段：`url`、`method`、`headers`（密文）、`input_schema`（JSON Schema）、`output_schema`、`completion_mode`（`sync`：请求返回即结果；`poll`：返回 `job_id` 后按 `poll_url` + `poll_interval_s` 轮询）。
- 实现：通用 `HttpAgent(BaseAgent)`，`plan` 固定一步 `call_remote`；超时、取消、重试沿用 Worker 规则。
- P1 只实现 `sync` 与 `poll` 两种；Webhook 回调为扩展位。

#### 6.3.4 Agent Card（对外发布）

`GET /api/agents/{id}/card` 返回与 A2A Agent Card 字段对齐的子集：

```json
{
  "name": "batch_translate", "version": "0.1.0", "description": "批量离线翻译",
  "provider": "builtin",
  "capabilities": {"batch": true, "stream": false, "schedule": true},
  "inputSchema": {...}, "outputSchema": {...},
  "endpoints": {"submit": "/api/tasks", "cancel": "/api/tasks/{task_id}/cancel", "events": "/api/tasks/{task_id}/events"}
}
```

### 6.4 配置实例（可配置）

`agent_configs` 表让同一 Agent 派生多套实例：

| 字段 | 说明 | 示例 |
| --- | --- | --- |
| `key` / `name` | 唯一键 / 展示名 | `weekly-en-zh` / 「周报英译中」 |
| `agent_id` | 所属 Agent | `batch_translate` |
| `enabled` | 是否出现在启动入口 | 1 |
| `defaults_json` | 输入默认值（须通过 `input_schema` 校验） | `{"target_lang":"zh","glossary":{...}}` |
| `model_overrides_json` | 角色覆盖 | `{"fast":"qwen3-4b-local"}` |
| `schedule_json` | cron + 时间窗口 | `{"cron":"0 3 * * 1","window":"01:00-06:00"}` |
| `tier` / `priority` / `timeout_s` | 调度参数 | `scheduled` / 0 / 86400 |
| `dataset_default` | 默认数据源 | `{"type":"dir","path":"data/inbox/weekly"}` |

生效规则：

1. `POST /api/tasks` 可带 `config_key`；有效输入 = `defaults_json` ⊕ 请求输入（请求优先）。
2. 模型解析：调用角色 R 时，若任务所属配置实例的 `model_overrides_json[R]` 非空 → 用该 registry key；否则走全局锚点。通过 `CallContext.model_overrides` 传递，网关 `_chain` 读取，Agent 代码不变。
3. `schedule_json` 非空时，`ScheduleService` 自动为其登记一条 `schedules` 记录（`source=agent_config`）。
4. 删除配置实例 → 409 若存在非终态任务或关联时间表。

### 6.5 批处理内核（BatchRunner）

所有「逐项处理」型 Agent 共用一个内核，Agent 只实现单条处理函数。

```python
# backend/app/domain/agents/batch.py（新增）
class BatchRunner:
    def __init__(self, store: BatchStore, ctx: RunContext, cfg: BatchConfig): ...

    async def run_map(self,
        items: AsyncIterator[BatchItem],       # 由 ItemSource 产出
        handle: Callable[[BatchItem, RunContext], Awaitable(dict)],  # 单条处理
        *,
        item_timeout_s: float = 120.0,
    ) -> BatchSummary:
        """init 台账 → 逐项（跳过已完成）→ 进度事件 → 汇总 → 产物"""

@dataclass
class BatchSummary:
    total: int; done: int; failed: int; skipped: int
    duration_ms: int; prompt_tokens: int; completion_tokens: int
    output_artifact_id: str; report_artifact_id: str
```

执行规则：

| 环节 | 规则 |
| --- | --- |
| 台账初始化 | 首次运行把全部条目写入 `batch_items`（`status=pending`），键为 `(task_id, item_key)` 唯一；10 万条以内一次性写入（分批 1000 条提交） |
| 续跑 | 新 Run 启动时只取 `pending` 的条目（中断时正在处理的条目未写终态，自然保持 `pending`）；`done` / `skipped` 直接跳过 |
| 单条处理 | 取 `pending` → `handle` → 终态写库：`done`（`output_json`）/ `failed`（`error`）；`asyncio.wait_for(item_timeout_s)`；`pending` 是否在处理中仅为内存标记 |
| 单条重试 | 可重试错误（网络、5xx、超时、`queue_timeout`、`output_invalid`）最多 2 次，间隔 2s×n；4xx、输入非法不重试 |
| 进度事件 | 每完成 `batch.progress_every`（默认 5）条或每 10s（先到者）发一次 `step_progress{done,total,failed,rate_per_min,eta_s}` |
| 任务进度落库 | `tasks.progress_json` 每 10 条更新一次（`{done,total,failed,skipped,updated_at}`） |
| 取消/暂停 | 每条之间检查 `ctx.cancelled` / `ctx.pause_requested`；暂停时当前条完成后退出，Run 置 `paused` |
| 让出 | 每条处理前 `await asyncio.sleep(0)`；模型调用的排队由 LaneGate 保证，内核不重复做优先级逻辑 |
| 汇总 | 结束后生成两份产物：结果文件（JSONL，逐条输入+输出）与报告（Markdown：总数、成功/失败、耗时、token、失败清单） |
| 终态 | `failed=0` → `completed`；`failed>0 且 done>0` → `completed` 且 `partial=true`；`done=0 且 failed>0` → `failed` |

`BatchStore` 与 `ArtifactStore` 均为 `AgentDeps` 可选项，遵守「Agent 不直接访问数据库」。

### 6.6 数据源与产物

#### 6.6.1 ItemSource（条目来源）

```python
class DatasetRef(BaseModel):
    type: Literal["file", "dir", "kb", "inline", "url_list"]
    dataset_id: str | None = None     # type=file：上传后的数据集 id
    path: str | None = None          # type=dir：服务端目录（限定在 data/ 下）
    pattern: str | None = None       # glob 过滤，如 "**/*.md"
    document_ids: list[str] | None = None  # type=kb
    items: list[dict] | None = None  # type=inline，≤1000 条
    urls: list[str] | None = None    # type=url_list
```

| 类型 | 解析方式 | 条目键 |
| --- | --- | --- |
| `file` | 按扩展名：`.jsonl` 逐行 JSON；`.csv`（首行列名 → 每行 dict）；`.txt` 空行分段；`.md` 按一级/二级标题分段；`.pdf/.docx` 走 `document` 管线的文本提取后按固定长度分段 | 行号 / 段序号 |
| `dir` | 遍历目录下匹配 `pattern` 的文件，每个文件一条 | 相对路径 |
| `kb` | 知识库文档（可按 tag 过滤） | `document_id` |
| `inline` | 请求体直接携带 | `id` 字段或序号 |
| `url_list` | 每个地址一条 | URL |

- `POST /api/agents/{id}/preview` 用同一解析器做**试解析**：返回条数、前 3 条样例、预估耗时（条数 × 该 Agent 最近平均单条耗时）与预估 token。超过 `batch.max_items`（默认 10 万）拒绝。
- 上传数据集：`POST /api/datasets`（multipart，≤ 50MB）→ `data/datasets/{id}/原文件名`；`datasets` 表记录来源、条数、状态。

#### 6.6.2 ArtifactStore（文件型，落地现状协议）

- 目录：`data/artifacts/{run_id}/{seq}_{kind}_{filename}`；`artifacts` 表写 `storage_path`、`content_hash`、`meta`（行数、字节数、格式）。
- `kind` 取值：`jsonl`、`csv`、`markdown`、`json`、`directory`（归档目录，打包下载时现场 tar.gz）。
- 下载：`GET /api/artifacts/{id}/download`，`directory` 类型流式打包。
- 清理：随任务删除级联；无引用产物 30 天后清理。

### 6.7 多槽 Worker

现状单 Worker 串行一切。改为按资源类型分槽，仍是同一进程、同一事件循环：

```mermaid
flowchart LR
    Q[TaskQueue<br/>tier 优先级] --> W0[model 槽 ×1]
    Q --> W1[io 槽 ×2]
    Q --> W2[cpu 槽 ×1]
    W0 --> MG[LaneGate 排队]
    W1 --> NET[网络 / 磁盘]
    W2 --> PARSE[PDF / 文档解析]
```

| 槽 | 默认并发 | 配置 | 承载 |
| --- | --- | --- | --- |
| `model` | 1 | `task.worker.model_slots=1` | 所有 `ResourceClass.MODEL` 的后台 Agent； LaneGate 再做模型级排队 |
| `io` | 2 | `task.worker.io_slots=2` | `web_archive`、`web_search` 批量报告、抓取类 |
| `cpu` | 1 | `task.worker.cpu_slots=1` | 重型解析（大 PDF） |

- 出队时只取「所属槽有空位」的任务：`dequeue()` 跳过被占用槽的队首，继续向后找（保持 tier/priority 顺序，不全局乱序）。
- 聊天不经过 Worker（请求内直接执行，现状不变），交互延迟仅受 LaneGate 的在途调用影响。
- 现有约束「单 Worker 串行」调整为「**每槽内串行**」；`TaskQueue/Worker/Scheduler` 接口边界不变。

### 6.8 调度持久化与 7×24

#### 6.8.1 schedules 表（唯一真相源）

| 字段 | 说明 |
| --- | --- |
| `id`、`name` | 标识 |
| `cron` | 5 段 cron（分 时 日 月 周），`croniter` 解析 |
| `window` | 允许执行的时间窗口，如 `01:00-06:00`；为空表示不限制 |
| `agent_id` + `config_key` | 触发时创建的任务 |
| `input_json` | 触发时的固定输入（可含占位符 `{date}`、`date-1d`） |
| `enabled`、`misfire` | `skip`（错过即跳过，默认）/ `run_once`（启动后补跑一次） |
| `next_fire_at`、`last_fire_at`、`last_task_id`、`last_status` | 运行态 |

#### 6.8.2 调度循环

1. 启动时 `ScheduleService.load()`：读全部 `enabled` 的行，为每行计算 `next_fire_at` 并注册 APScheduler `date` 触发器。
2. 触发：`fire(schedule)` → 检查 `min_interval_s` 与上一任务是否仍在运行（在运行则记 `skipped_overlap` 并跳过）→ 创建 Task（`tier=scheduled`、`source=schedule`）→ 重算下一次并重注册。
3. 错过触发（进程重启期间）：`next_fire_at < now` → 按 `misfire` 处理；`run_once` 只补一次。
4. 修改 cron/启停 → 事务内更新行并重注册；APScheduler 仍只是「定时器」，**不保存状态**。

#### 6.8.3 低峰窗口（落地现有预留配置）

- 任务带 `window` 时，`RunContext` 暴露 `pause_requested`：窗口结束（`task.low_peak.end_hour`，默认 6 点）后置位，当前条目完成后 Run 置 `paused`。
- 下一个窗口开始（默认 2 点）由 Scheduler 的窗口开启事件唤醒：`paused` 的任务以新 Run（`seq+1`）重新入队，`BatchRunner` 跳过已完成条目继续。
- 手动创建的任务不带窗口则不受影响；低峰窗口只约束 `tier=scheduled` 且 `window` 非空的任务。

#### 6.8.4 7×24 保障

- 进程内循环全部带异常隔离（沿用 `_loop` 外层捕获）；`ScheduleService` 的触发失败只记 `last_status=error`，不中断其它时间表。
- 每 5 分钟自检：`next_fire_at` 为空的启用行 → 告警 `schedule_stuck`。
- 重启后：`Worker.recover()` 恢复 `queued` 与 `running`；`paused` 任务等待窗口事件或人工恢复。

### 6.9 任务状态机变化

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    running --> completed
    running --> failed
    running --> paused: 窗口结束 / 人工暂停
    paused --> queued: 窗口开启 / 人工恢复
    queued --> cancelled
    running --> cancelled
    paused --> cancelled
    failed --> queued: 重试失败项（新 Run）
    completed --> queued: 重跑（新 Run）
```

| 新增/变化 | 说明 |
| --- | --- |
| Task 状态 `paused` | 新增；`cancel` 对 `paused` 有效；`resume` 有效 |
| `POST /api/tasks/{id}/pause` | 仅对 `running` 的批处理任务有效；非批处理返回 409 `task_not_pausable` |
| `POST /api/tasks/{id}/retry-failed` | 把 `failed` 条目重置为 `pending`，新建 Run（`seq+1`），Task → `queued` |
| `tasks.source` | `manual` / `schedule` / `api` / `chat` / `config` |
| `tasks.partial` | 批处理部分失败标记 |
| `runs.status=paused` | 与 Task 同步 |

---

## 7. P1 Agent 设计

7 个 Agent 全部为 `ExecutionMode.ASYNC`、`supports_batch=true`（`web_archive` 除外），基于 `BatchRunner`。模型调用一律按**角色**引用，不出现模型名。

### 7.1 批量数据集推理打标（`batch_label`）

| 项 | 内容 |
| --- | --- |
| 输入 | `dataset: DatasetRef`、`labels: list[{name, description}]`（人工给定的标签体系）、`multi_label: bool=false`、`prompt_template`（可选，含 `{text}` 占位）、`examples: list[{text, labels}]`（少样本，≤10）、`text_field`（条目中取文本的字段名，默认 `text`）、`confidence_review: bool=true` |
| 输出 | `BatchSummary` + 产物：`labels.jsonl`（逐条 `item_key, labels, raw_output, model, ok`）、`report.md`（标签分布、低置信数、失败清单） |
| 单条处理 | `complete_json("fast", messages, LabelOutput)`：temperature=0，标签限定在给定集合；模型输出之外的标签丢弃并记 `out_of_scope` |
| 步骤 | `init_ledger → label(items) → summarize` |
| 配置 | `batch_label.temperature=0`、`batch_label.max_text_chars=2000`（超长截断，截断位置记入输出） |
| 幂等 | 按 `item_key` 台账跳过已完成 |
| 监控口径 | 条/分钟、单条平均 token、标签分布 |

说明：标签体系由人工给定，不做聚类式自动发现（属于「模型微调/数据合成」非目标范畴）。

### 7.2 模型评估基准测试（`model_benchmark`）

| 项 | 内容 |
| --- | --- |
| 输入 | `models: list[str]`（registry key，≥2 才做对比）、`dataset: DatasetRef`、`task_type: classification|generation|embedding|latency`、`metric`、`params`（temperature、max_tokens）、`repeats: int=1`、`judge_prompt`（可选，需 `reasoning` 角色） |
| 输出 | `benchmark.json`（逐模型逐条预测）、`benchmark.md`（对比表）、`summary` |
| 步骤 | `warmup → run_models → aggregate` |

指标集（沿用 lm-evaluation-harness 定义）：

| task_type | 指标 |
| --- | --- |
| `classification` | `accuracy`（预测标签 = 期望标签）；`exact_match` |
| `generation` | `exact_match`、`contains`、可选 `judge_score`（1~5，由 `reasoning` 角色按 `judge_prompt` 打分） |
| `embedding` | `recall@k`（k 取 1/3/5，基于「query → 期望命中条目」）、`mrr` |
| `latency` | `ttft_ms`、`duration_ms`、`tokens_per_sec`、`queue_wait_ms`（p50 / p95 / 均值） |

公平性规则：

1. 预热：每个模型先发 1 条 2 token 调用，不计入结果。
2. 顺序：逐条样例轮转各模型（A₁ B₁ A₂ B₂…），而不是「先跑完 A 再跑完 B」，减少时段性漂移。
3. 计时口径：`duration_ms` 不含排队等待；排队等待单独报告。当队列中存在其它来源调用时报告标注「受干扰」。
4. 独占模式：`exclusive=true` 时任务启动后请求 LaneGate 暂停其它来源的 `batch`/`idle` 级调用直到任务结束（`realtime` 不受影响）。
5. 回归对比：输入可选 `baseline_run_id`，报告中给出相对基线的差值与 `regressed=true`（阈值 `benchmark.regression_threshold=0.03`）。

### 7.3 长文档批量处理（`doc_digest`）

| 项 | 内容 |
| --- | --- |
| 输入 | `dataset`（`file`/`dir`/`kb`）、`operation: summarize|key_points|extract`、`schema`（`extract` 必填，JSON Schema → Pydantic）、`max_summary_chars=400`、`key_points_count=5`、`chunk_size=450`、`overlap=75`、`preserve_structure=true` |
| 输出 | 逐文档 `result.jsonl`（`item_key, operation, result, sections, model, tokens`）、汇总 `digest.md` |
| 长文策略 | map-reduce：按标题层级切块（Markdown 优先按标题，否则按固定长度）→ 每块 `map` 生成中间结果 → 超过上下文预算（注册 `context × 0.6`）时继续向上归并 → `reduce` 输出最终结果 |
| 角色与参数 | `map` 用 `fast`，`reduce` 用 `general`；`extract` 用 `complete_json(schema)`，校验失败补正一次 |
| 结构保持 | 结果携带 `sections[{heading_path, summary}]`，`preserve_structure=true` 时输出按原文标题顺序组装 |
| 速率 | 单文档耗时 ≈ 块数 × 单块时间；N150 上 100 页 PDF 约 60 块，预计 15~30 分钟，前端 ETA 据此展示 |

### 7.4 批量离线翻译（`batch_translate`）

| 项 | 内容 |
| --- | --- |
| 输入 | `dataset`、`target_lang`（必填）、`source_lang`（默认 `auto`）、`glossary: dict[str,str]`（可选术语表）、`style: literal|fluent|concise`、`context_sentences: int=1`（携带上一段末尾句数作上下文）、`max_chunk_chars=1200`、`placeholder_protection=true` |
| 输出 | `translation.jsonl`（`item_key, source, target, lang_detected, tokens`）、`translation.md`（原文/译文对照）；`dir` 源额外输出与源目录同构的译文目录（`directory` 产物） |
| 单条处理 | 按段落切块（段落 > `max_chunk_chars` 时再按句切）→ 逐块翻译（携带前文摘要性上下文）→ 回填占位符 → 按原段落顺序重组 |
| 占位符保护 | 翻译前把 URL、邮箱、路径、代码片段、数字/日期替换为 `⟦P1⟧` 形式占位符；翻译后还原；还原失败（模型删除占位符）记 `placeholder_lost` 并降级保留原文 |
| 术语表 | 术语表作为 system 提示词的一部分逐块附带；输出后校验术语是否按表翻译，偏差记入报告 |
| 角色 | `general`（质量优先）；配置实例可覆盖为 `fast` 换取速度 |
| 语言检测 | 首块由模型在同一调用中返回 `lang_detected`（JSON 输出），避免额外一次调用 |

### 7.5 Prompt 自动优化与 A/B 测试（`prompt_lab`）

| 项 | 内容 |
| --- | --- |
| 输入 | `mode: ab|optimize`、`base_prompt`（含 `{input}` 等变量）、`dataset`（每条含输入与期望）、`objective: accuracy|exact_match|contains|judge`、`judge_prompt`（`judge` 时必填）、`variants: list[{name, prompt}]`（A/B 必填）、`max_iters=3`、`model_role=fast`、`validation_ratio=0.3` |
| 输出 | `report.md`、`report.json`（逐条预测）、迭代历史 `history.json`、`best_prompt` |
| 步骤 | A/B：`split → run_variants(interleaved) → score → compare`；优化：`split → loop(evaluate → reflect → mutate) → final_validate` |

A/B 测试：

1. 同一批数据逐条轮转执行各变体（与 benchmark 同样交错执行）。
2. 指标按 `objective` 计算；`judge` 模式用 `reasoning` 角色按 `judge_prompt` 打分。
3. 成对比较：逐样本统计胜/负/平，给出配对符号检验 p 值（正态近似，n≥8 才计算）；`p<0.05` 才标注「显著」。
4. 报告：各变体得分、耗时、token、显著性与推荐；逐条对比表可下载。

自动优化（GEPA 式反思进化）：

1. 数据按 `validation_ratio` 切成探索集与留出集；探索集每轮抽样 20~32 条。
2. 每轮：评估当前提示词 → 取失败样例 → 由 `reasoning` 角色生成「失败原因 + 改进后的完整提示词」（反思式变异）→ 新提示词在探索集评估。
3. 留出集只用于最终确认：探索集最优的提示词在留出集评估，防止过拟合。
4. 预算：`max_iters` 轮内得分无提升（Δ<0.01）提前停止；全部轮次记录到 `history.json`。
5. 产物可一键「存为 Prompt 资产」（§10.1 `prompts` 表），供 `batch_label`、`doc_digest`、`batch_translate` 通过 `prompt_key` 引用。

### 7.6 存量文档全量向量化入库（`reindex_vectors`）

| 项 | 内容 |
| --- | --- |
| 输入 | `scope: all|pending|document_ids`（`pending` = 未解析或分块缺向量的文档）、`document_ids`、`embedding_model`（registry key，可选；默认当前 `embedding` 锚点）、`batch_size=16`、`max_batch_chars=8192`、`parse_unparsed=true`、`dry_run=false` |
| 输出 | `reindex.jsonl`（逐文档 `document_id, chunks, vectors_written, status, duration_ms`）、`report.md`（总数、跳过数、失败数、维度校验结果、冒烟查询结果） |
| 步骤 | `plan（列出待处理分块）→ parse（未解析文档先走 document 管线）→ embed（分批）→ write（回写 chunks.embedding + embedding_model）→ verify` |
| 条目键 | 分块 `chunk.id`；台账按分块记，按文档汇总 |
| 批处理 | 每批 ≤ `batch_size` 条且总字符 ≤ `max_batch_chars`（知识库 embedding 为 Qwen3-Embedding-0.6B，dim=1024、长上下文；搜索 embedding 为 bge-base-zh-v1.5，dim=768、512 token 上限；单条超长沿用 `EmbeddingTooLong` 处理） |
| 维度校验 | 首批返回后校验维度 = 注册 `dim`，不一致立即失败并提示「需切换锚点或更换模型」 |
| 幂等 | 按 `chunk.id` 回写；重跑跳过 `embedding_model = 目标模型` 的分块 |
| 优先级 | `idle` 级（不抢占聊天与搜索）；可由配置实例设定低峰窗口 |
| verify | 复用 `scripts/vector_smoke.py`：取 3 条已知分块做 Top-K 查询，召回率写入报告 |
| 来源 | `scripts/migrate_embed.py` 的核心逻辑迁入本 Agent，脚本保留为命令行入口调用 Agent |

### 7.7 低频静态网页归档（`web_archive`）

| 项 | 内容 |
| --- | --- |
| 输入 | `start_url`、`max_depth=2`、`include`/`exclude`（glob）、`max_pages=500`、`disk_quota_gb=5`、`warc=false`、`obey_robots=true`、`import_to_kb=false` |
| 输出 | `directory` 产物（镜像目录：`data/archives/{site_key}/{yyyymmdd}/`）、`manifest.json`（页数、字节数、耗时、失败 URL 清单）、`archive.md` 报告 |
| 资源类型 | `ResourceClass.IO`；**不调用模型**（除非 `import_to_kb=true`） |
| 实现 | 调用系统 `wget`：`wget --mirror --convert-links --adjust-extension --page-requisites --no-parent --restrict-file-names=windows --level {max_depth} --wait {wait} --limit-rate {rate} --timeout {t} --tries 3 --execute robots=on`，`include/exclude` 映射为 `--accept-regex` / `--reject-regex` |
| 约束 | `max_pages` 通过监控 wget 日志行数超限后终止；`disk_quota_gb` 启动前检查可用空间；进程以 `asyncio.create_subprocess_exec` 运行，可取消（终止进程，保留已下载内容并记 `partial=true`） |
| 前置校验 | `validate_input` 检查 `wget` 可执行（`shutil.which`），缺失返回 `invalid_input` 并提示安装命令 |
| 限频 | 配置实例 `min_interval_s` 默认 6 小时；典型 cron `0 4 * * 0`（每周） |
| 可选入库 | `import_to_kb=true` 时对 HTML 文件走 `CleanService` 清洗后以 `source_url` 元数据入库（走 `document` 管线，`idle` 级） |

### 7.8 Agent 清单汇总

| Agent | 资源类型 | 使用角色 | 批处理 | 典型时长（4 核 CPU，5~10 t/s，估算） | 定时 |
| --- | --- | --- | --- | --- | --- |
| `batch_label` | model | fast | 是 | 千条约 3~5 小时（建议低峰窗口） | 可选 |
| `model_benchmark` | model | 被测模型 + reasoning（judge 可选） | 是 | 百条 × 3 模型约 40~60 分钟 | 可选（回归） |
| `doc_digest` | model | fast + general | 是 | 100 页 PDF 约 30~60 分钟 | 可选 |
| `batch_translate` | model | general | 是 | 万字文档 20~40 分钟 | 可选 |
| `prompt_lab` | model | 指定 + reasoning | 是 | A/B：数百次调用；优化：轮数 × 探索集 | 否 |
| `reindex_vectors` | model | embedding | 是 | 取决于分块数 | 推荐（周） |
| `web_archive` | io | 无（入库时 embedding） | 否 | 取决于站点规模 | 推荐（周/月） |

---

## 8. 联网搜索改造为可调用 Agent

### 8.1 现状与目标

现状：联网链路（搜索 → 抓取 → 清洗 → 分块 → BM25 召回 → 证据校验 → 合成）写在 `GeneralChatAgent._collect_evidence` / `_search_path` 内部，只有通用对话能使用。

目标：把链路抽成 **`web_search` Skill**，`general_chat` 与新 `web_search` Agent 共用；未来任何 Agent 通过 `ToolRunner` 调用。

### 8.2 拆分边界

```mermaid
flowchart LR
    DEC[SearchDecisionService<br/>是否需要搜索] --> SKILL
    GC[general_chat] -->|need_search=true| SKILL
    WS[web_search Agent] --> SKILL
    TR[ToolRunner<br/>其它 Agent] --> SKILL
    SKILL["WebSearchSkill.search(queries, options)<br/>→ SearchReport"] --> SYN[Synthesizer<br/>合成回答 + 引用]
    SYN --> GC
    SYN --> WS
```

| 组件 | 归属 | 职责 |
| --- | --- | --- |
| `SearchDecisionService` | 不动（`domain/pipeline/decision.py`） | 只判断「要不要搜」，不含搜索逻辑 |
| `WebSearchSkill`（新增，`domain/skills/web_search.py`） | Skill | 输入查询列表与选项，输出 `SearchReport`：`evidences`、`citations`、`pages`、`rounds_used`、`degraded`、`elapsed_ms` |
| `Synthesizer`（新增函数，`domain/skills/web_search.py`） | Skill | 把证据拼装为提示词并调用 `general` 角色生成回答；`general_chat` 仍用自己的流式拼装以保持 SSE 事件顺序不变 |
| `GeneralChatAgent` | 瘦身 | `_collect_evidence` 改为调用 Skill；事件序列、占位「正在联网核对…」、降级规则完全不变 |
| `web_search` Agent（新增） | Agent | 异步批量搜索 + 报告产物 |

### 8.3 `web_search` Agent

| 项 | 内容 |
| --- | --- |
| 输入 | `queries: list[str]`（≤20）、`max_rounds=1`、`max_results=3`、`fetch_max_pages=5`、`synthesize=true`、`output_format: report|evidence`、`min_score`（默认取 `search.retrieval.min_score`） |
| 输出 | `WebSearchOutput{reports: [...], artifact_ids}`；产物：`search_report.md`（每个查询一节：回答 + 引用）或 `evidence.jsonl`（证据包：`query, source_id, url, title, text, score, position`） |
| 步骤 | `search（逐查询调用 Skill）→ synthesize（可选）→ assemble` |
| 资源类型 | `IO`（搜索/抓取占 io 槽；合成阶段的模型调用经 LaneGate 按 `batch` 级排队） |
| 配置实例 | 例如「每日舆情摘要」：固定查询模板 `{date}` + cron；输出入库知识库（可选 `save_to_kb=true`，走 `document` 管线） |
| 不可变规则 | 只把 Top-K 片段入模；最多 `max_rounds` 轮；搜索失败降级为空证据并标 `degraded` |

### 8.4 迁移与兼容

1. `SearchPipeline` 的固定参数、SearXNG 配置优先级、`safesearch=0`、句末标点清洗等既有约定原样迁移到 Skill。
2. 通用对话的 SSE 事件与顺序不变（前端零改动）；现有 `test_m5` 相关用例改用 Skill 接口断言。
3. `ToolRunner` 新增工具 `web_search`（参数即 `web_search` Agent 的输入），其它 Agent 通过 `ctx` 调用；Skill 内部不递归创建 Task，直接执行。

---

## 9. Agent 执行监控

### 9.1 监控面

| 面 | 内容 | 数据来源 |
| --- | --- | --- |
| 网关实时 | 每 Lane：在途调用（模型、发起方、已耗时）、等待队列（位置、已等待、ETA）、熔断状态、暂停状态、吞吐 | `Lane.snapshot()` 内存态 |
| 调用记录 | 按时间/模型/Agent/状态/Task 筛选；详情抽屉展示完整提示词与输出、耗时分解（排队 / 首字 / 生成） | `model_call_log` + 全文文件 |
| 运行总览 | 进行中任务（Agent、进度条、速率、ETA）、各槽占用、最近 24h 成功率 | `tasks`、`batch_items`、`progress_json` |
| Run 时间线 | 步骤条 + 模型调用点（点击查看调用详情）+ 事件 | `steps` ⨝ `model_call_log` ⨝ `event_records` |
| Agent 健康度 | 每 Agent：24h 运行数、成功率、平均/最长时长、平均 token、失败原因分布、最近一次运行 | `runs`、`model_call_log` |
| 时间表 | 名称、cron、窗口、下次触发、上次触发与状态、是否被跳过 | `schedules` |
| 告警 | 当前未恢复告警列表 + 24h 告警历史 | `alerts`（内存 + 事件日志） |

### 9.2 指标口径（RED）

| 指标 | 定义 |
| --- | --- |
| 调用速率 | 每分钟模型调用数，按 `registry_key` 与 `agent_id` 分组 |
| 错误率 | `status != ok` 的占比（`cancelled` 单列） |
| 时延 | `queue_wait_ms`、`ttft_ms`、`duration_ms` 的 p50 / p95（最近 1h 窗口） |
| 饱和 | 每 Lane 等待深度、等待超时次数 |
| 吞吐 | 批处理 `done / 分钟`、`tokens_per_sec` |
| 成功率 | `runs.status=succeeded / 终态 runs`（按 Agent、24h） |

### 9.3 阈值告警

| 告警键 | 触发条件 | 级别 |
| --- | --- | --- |
| `queue_wait_high` | `realtime` 级 p95 排队 > 30s（1 分钟窗口，≥10 样本） | warning |
| `lane_breaker_open` | 任一 Lane 熔断打开 | critical |
| `lane_down` | Provider 健康 `down` 持续 > 5 分钟 | critical |
| `agent_failure_rate` | 某 Agent 24h 失败率 > 50% 且运行 ≥ 3 次 | warning |
| `schedule_stuck` | 启用的时间表 `next_fire_at` 为空超过 5 分钟 | warning |
| `schedule_overlap_skip` | 同一时间表连续 3 次因上一次仍在运行而跳过 | warning |
| `queue_overflow` | 1 分钟内 ≥ 5 次 `QueueOverflow` | warning |
| `disk_quota` | 数据目录可用空间 < 2GB，或归档目录超过 `disk_quota_gb` | warning |

- 告警产生与恢复都发事件；连续触发只更新 `count`，不重复告警。
- 通知渠道：应用内通知中心（铃铛 + 监控页）为主；Webhook 通知为扩展位（`monitor.webhook_url` 为空即不启用）。
- 既有 `/metrics` 与 `/api/system/health` 扩展字段：`gateway_lanes[]`（等待深度、熔断状态）、`worker_slots[]`（占用）、`alerts_active`。

### 9.4 实时推送

- `GET /api/gateway/events`（SSE）：`lane_snapshot`（去抖 500ms）、`call_started`、`call_finished`。不落 `event_records`（量大），重连即取最新快照。
- `GET /api/monitor/events`（SSE）：`task_progress`、`run_state`、`alert`。复用现有 SSE 基础设施（seq + Last-Event-ID）。

---

## 10. 数据模型

### 10.1 新增表

```sql
-- 模型调用日志（摘要；全文在文件）
CREATE TABLE model_call_log (
  id TEXT PRIMARY KEY,
  call_id TEXT NOT NULL UNIQUE,
  ts_queued TEXT NOT NULL, ts_started TEXT, ts_finished TEXT,
  source TEXT NOT NULL, priority INTEGER NOT NULL,
  request_id TEXT, message_id TEXT, task_id TEXT, run_id TEXT, agent_id TEXT,
  target TEXT NOT NULL, registry_key TEXT NOT NULL, provider_key TEXT NOT NULL, model_id TEXT NOT NULL,
  op TEXT NOT NULL,                     -- chat | stream | embed
  status TEXT NOT NULL,                 -- ok | error | timeout | cancelled | queue_timeout | breaker_open | fallback
  attempt INTEGER NOT NULL DEFAULT 1,
  error_type TEXT, http_status INTEGER,
  queue_wait_ms INTEGER NOT NULL DEFAULT 0, ttft_ms INTEGER, duration_ms INTEGER NOT NULL DEFAULT 0,
  prompt_tokens INTEGER NOT NULL DEFAULT 0, completion_tokens INTEGER NOT NULL DEFAULT 0,
  tokens_per_sec REAL, batch_size INTEGER,
  prompt_preview TEXT NOT NULL DEFAULT '', output_preview TEXT NOT NULL DEFAULT '',
  options_json TEXT NOT NULL DEFAULT '{}', detail_ref TEXT
);
CREATE INDEX idx_mcl_ts ON model_call_log(ts_started);
CREATE INDEX idx_mcl_run ON model_call_log(run_id);
CREATE INDEX idx_mcl_model_status ON model_call_log(registry_key, status);

-- 批处理条目台账（断点真相源）
CREATE TABLE batch_items (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id),
  item_key TEXT NOT NULL, seq INTEGER NOT NULL,
  input_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending | done | failed | skipped
  attempt INTEGER NOT NULL DEFAULT 0,
  output_json TEXT, error TEXT,
  model_key TEXT, prompt_tokens INTEGER NOT NULL DEFAULT 0, completion_tokens INTEGER NOT NULL DEFAULT 0,
  duration_ms INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE (task_id, item_key)
);
CREATE INDEX idx_bi_task_status ON batch_items(task_id, status);

-- 持久化时间表
CREATE TABLE schedules (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL, cron TEXT NOT NULL, window TEXT,
  agent_id TEXT NOT NULL, config_key TEXT,
  input_json TEXT NOT NULL DEFAULT '{}',
  enabled INTEGER NOT NULL DEFAULT 1, misfire TEXT NOT NULL DEFAULT 'skip',
  next_fire_at TEXT, last_fire_at TEXT, last_task_id TEXT, last_status TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

-- Agent 配置实例
CREATE TABLE agent_configs (
  id TEXT PRIMARY KEY,
  key TEXT NOT NULL UNIQUE, name TEXT NOT NULL, agent_id TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  defaults_json TEXT NOT NULL DEFAULT '{}', model_overrides_json TEXT NOT NULL DEFAULT '{}',
  schedule_json TEXT NOT NULL DEFAULT '{}',
  tier TEXT NOT NULL DEFAULT 'scheduled', priority INTEGER NOT NULL DEFAULT 0, timeout_s INTEGER NOT NULL DEFAULT 86400,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

-- Prompt 资产库
CREATE TABLE prompts (
  id TEXT PRIMARY KEY,
  key TEXT NOT NULL, version INTEGER NOT NULL,
  template TEXT NOT NULL, meta_json TEXT NOT NULL DEFAULT '{}',   -- 变量说明、适用 Agent、来源 run_id
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  UNIQUE (key, version)
);

-- 上传的数据集
CREATE TABLE datasets (
  id TEXT PRIMARY KEY,
  filename TEXT NOT NULL, storage_path TEXT NOT NULL, kind TEXT NOT NULL,
  size_bytes INTEGER NOT NULL, item_count INTEGER, status TEXT NOT NULL DEFAULT 'uploaded', -- uploaded | parsed | invalid
  content_hash TEXT NOT NULL, created_at TEXT NOT NULL
);

-- 外部（http 类型）Agent 提供商配置
CREATE TABLE agent_providers (
  id TEXT PRIMARY KEY,
  key TEXT NOT NULL UNIQUE, name TEXT NOT NULL, type TEXT NOT NULL,       -- http
  url TEXT NOT NULL, method TEXT NOT NULL DEFAULT 'POST',
  headers_json TEXT,                                       -- 值密文
  input_schema TEXT NOT NULL, output_schema TEXT NOT NULL,
  completion_mode TEXT NOT NULL DEFAULT 'sync',           -- sync | poll
  poll_url TEXT, poll_interval_s REAL NOT NULL DEFAULT 5.0, timeout_s REAL NOT NULL DEFAULT 600.0,
  enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
```

### 10.2 既有表变更（只增不删）

| 表 | 新增列 | 说明 |
| --- | --- | --- |
| `tasks` | `source`、`schedule_id`、`agent_config_id`、`progress_json`、`partial` | 来源、批处理进度（`{done,total,failed,skipped,updated_at}`）、部分失败标记 |
| `runs` | `model_overrides_json` | 快照：本次 Run 生效的角色覆盖 |
| `model_providers` | `max_concurrency`、`queue_timeout_s`、`max_queue_size` | Lane 覆盖值；为空则按 `gateway.properties` 默认 |

### 10.3 存储布局

```
data/
  artifacts/{run_id}/{seq}_{kind}_{filename}     # 产物
  datasets/{dataset_id}/{filename}               # 上传数据集
  model_calls/YYYYMMDD/{call_id}.json            # 调用全文（7 天清理）
  archives/{site_key}/{yyyymmdd}/                # wget 镜像
```

### 10.4 SQLite 写入控制

- `batch_items`：初始化时按 1000 条分批写入 `pending`，之后每条仅在终态写 1 次；10 万条 ≈ 20 万次小事务，WAL 模式下可接受。
- `tasks.progress_json`：每 10 条或每 10s 更新一次。
- `model_call_log`：每次调用 1 次写，全文写文件。
- 清理任务每日 03:30 运行，按保留策略删除；SQLite 空间不自动回收，清理后执行 `PRAGMA incremental_vacuum`（建表时 `auto_vacuum=INCREMENTAL` 仅对新建库生效，存量库在迁移说明中标注「需一次 `VACUUM`」，由运维选择执行）。

---

## 11. API 设计

全部走现有 JWT Bearer 鉴权与统一错误体；分页参数统一 `page`、`page_size`（默认 50，上限 500）。

### 11.1 网关与调用日志

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/api/gateway/lanes` | GET | 全部 Lane：配置（并发、超时、上限）、健康、熔断状态、暂停状态、在途数、等待数 |
| `/api/gateway/lanes/{provider_key}` | PATCH | 覆盖 `max_concurrency` / `queue_timeout_s` / `max_queue_size`（写回 `model_providers`） |
| `/api/gateway/lanes/{provider_key}/pause` | POST | `{reason?}`；在途调用完成后停止放行 |
| `/api/gateway/lanes/{provider_key}/resume` | POST | 恢复放行并重算熔断状态为 `half_open` |
| `/api/gateway/queue` | GET | 等待队列快照（按 Lane 分组，含位置、已等待、ETA、发起方） |
| `/api/gateway/queue/{call_id}/cancel` | POST | 取消一个尚未获得 Lane 的等待项（`404 call_not_waiting`） |
| `/api/gateway/events` | GET (SSE) | `lane_snapshot` / `call_started` / `call_finished` |
| `/api/model-calls` | GET | 筛选：`from`、`to`、`registry_key`、`provider_key`、`agent_id`、`task_id`、`run_id`、`status`、`source`、`op`；按 `ts_started` 倒序 |
| `/api/model-calls/{id}` | GET | 完整记录 + 全文（`messages`、输出、错误） |
| `/api/model-calls/stats` | GET | `group_by=model|agent|provider|hour|source`；返回 count、ok 率、p50/p95（排队/首字/耗时）、平均 token、tok/s |
| `/api/model-calls/export` | GET | `format=csv`，应用当前筛选条件，流式输出 |

### 11.2 公开网关（OpenAI 兼容）

| 端点 | 说明 |
| --- | --- |
| `POST /v1/chat/completions` | 非流式与 `stream=true`；`model` = registry key 或角色别名；请求头 `X-Priority: realtime|api|batch`（默认 `api`） |
| `POST /v1/embeddings` | 同上 |
| `GET /v1/models` | 已注册且启用的模型，`owned_by` = provider key |

错误体与 OpenAI 一致（`{"error": {"message", "type", "code"}}`），`code` 取值：`queue_timeout`、`queue_overflow`、`breaker_open`、`model_not_found`、`rate_limited`（= 队列上限）。

### 11.3 Agent、提供商与配置实例

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/api/agents` | GET | 扩展返回：`resource_class`、`supports_batch`、`roles_used`、`provider`、`config_schema` |
| `/api/agents/{id}` | GET | 现有 + `config_schema` |
| `/api/agents/{id}/card` | GET | Agent Card（§6.3.4） |
| `/api/agents/{id}/preview` | POST | `{input}` → 试解析数据源：`item_count`、`samples[3]`、`estimated_duration_s`、`estimated_tokens` |
| `/api/agent-providers` | GET | 已加载的 Provider 列表（key、类型、版本、Agent 数、能力声明） |
| `/api/agent-providers` | POST | 新增 `http` 类型（§6.3.3）；`package` 类型只读（由安装决定） |
| `/api/agent-providers/{key}` | PATCH / DELETE | 修改 / 删除（下有启用的时间表或非终态任务 → 409） |
| `/api/agent-providers/{key}/test` | POST | 发一条最小探活请求，返回延迟与状态 |
| `/api/agent-configs` | GET / POST | 列表 / 新建（`defaults_json` 必须通过 `input_schema` 校验，否则 400 `config_invalid`） |
| `/api/agent-configs/{key}` | PATCH / DELETE | 更新 / 删除 |
| `/api/agent-configs/{key}/run` | POST | 以实例默认值创建任务（可带覆盖输入） |

### 11.4 数据集与任务

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/api/datasets` | POST | multipart 上传（≤50MB）→ `{dataset_id, filename, size_bytes}` |
| `/api/datasets` | GET | 列表 |
| `/api/datasets/{id}` | GET / DELETE | 详情（解析后的条数与状态）/ 删除 |
| `/api/tasks` | POST | 扩展：`config_key`、`source`、`dataset`（内嵌 `DatasetRef`）；返回 201 |
| `/api/tasks/{id}` | GET | 扩展返回 `progress`、`partial`、`source`、`artifacts[]` |
| `/api/tasks/{id}/items` | GET | `status`、`q`、分页；失败项筛选 |
| `/api/tasks/{id}/pause` | POST | 暂停批处理任务（409 `task_not_pausable`） |
| `/api/tasks/{id}/resume` | POST | 恢复 `paused` 任务（新 Run） |
| `/api/tasks/{id}/retry-failed` | POST | 失败项重置为 `pending`，新 Run；无失败项 → 409 `nothing_to_retry` |
| `/api/tasks/{id}/artifacts` | GET | 产物列表（id、kind、大小、行数） |
| `/api/artifacts/{id}/download` | GET | 下载；`directory` 类型 tar.gz 流式打包 |
| `/api/tasks/{id}/rerun` | POST | 整体重跑（清空台账后新 Run） |

### 11.5 时间表

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/api/schedules` | GET / POST | 列表（含 `next_fire_at`、上次状态）/ 新建 |
| `/api/schedules/{id}` | PATCH / DELETE | 修改（cron 校验失败 400 `cron_invalid`）/ 删除 |
| `/api/schedules/{id}/pause` / `resume` | POST | 停用 / 启用 |
| `/api/schedules/{id}/run-now` | POST | 立即触发一次（不计入 `next_fire_at` 重算） |
| `/api/schedules/{id}/fires` | GET | 最近 50 次触发记录（`ts`、`task_id`、`status`） |

### 11.6 监控与 Prompt 资产

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/api/monitor/overview` | GET | 进行中任务、各槽占用、Lane 等待深度、24h 成功率、活动告警 |
| `/api/monitor/agents` | GET | 每 Agent 24h 健康度（§9.1） |
| `/api/monitor/runs/{run_id}/timeline` | GET | 步骤 + 模型调用 + 事件，按时间排序 |
| `/api/monitor/alerts` | GET | `active=1` 当前未恢复；否则 24h 历史 |
| `/api/monitor/events` | GET (SSE) | `task_progress` / `run_state` / `alert` |
| `/api/prompts` | GET / POST | 列表 / 新建版本 |
| `/api/prompts/{key}/versions` | GET | 版本历史 |
| `/api/prompts/{key}/versions` | POST | 新版本（自动 `version+1`） |
| `/api/prompts/{key}/versions/{version}/activate` | POST | 设为当前版本 |

---

## 12. 前端设计

各页面按自身业务形态设计，不套统一模板。

### 12.1 页面与导航

| 页面 | 路由 | 形态 |
| --- | --- | --- |
| 模型网关 | `/gateway` | **实时管制塔**：左侧 Lane 卡片（本地/云端分列，显示在途与等待堆叠条、熔断灯），右侧等待队列表（每行显示发起方图标、模型、已等待计时、ETA），底部调用记录流水（虚拟滚动）+ 详情抽屉 |
| 运行监控 | `/monitor` | **总览大屏**：顶部 4 个 KPI（进行中、24h 成功率、平均排队、活动告警），中部进行中任务卡片（进度环 + 速率 + ETA），右栏告警流；点任务进入 Run 时间线（甘特式步骤条上叠加模型调用点） |
| Agent 目录 | `/agents` | **目录 + 启动向导**：卡片按 Provider 分组；点「启动」进入三步向导（选配置实例 → 填参数（Schema 表单）→ 预览条数与估时 → 提交） |
| 配置实例与时间表 | `/agents/schedules` | **日历 + 列表**：左侧周视图（时间表触发点与低峰窗口底色），右侧时间表列表（下次触发倒计时、上次状态、启停开关） |
| 任务 | `/tasks` | **批处理台账**：任务行展开为条目表（状态过滤、失败原因列），操作栏含暂停/恢复/只重试失败项/下载产物 |
| Prompt 实验室 | `/prompt-lab` | **双栏实验台**：左栏提示词编辑器（变量高亮），右栏结果区（A/B 并排对比表、逐条胜负热力、迭代历史折线） |
| 设置 → 模型管理 | 现有 tab | 提供商卡片增加并发上限、排队超时配置 |

### 12.2 关键交互

- **模型网关页**：SSE 连接 `/api/gateway/events`，断线后按现有恢复机制重连并取一次 `lane_snapshot`；点击等待项可取消；点击流水行打开详情抽屉（提示词/输出全文、耗时分解条）。
- **聊天页**：收到 `debug(stage=queue_wait)` 时在回复气泡上方显示「排队中 · 前面 N 个调用」，首字到达后移除。
- **任务页**：进度来自 `step_progress` 事件 + `tasks.progress_json`；页面刷新后先读一次任务详情再订阅事件（沿用现有 SSE 回放规则）。
- **Agent 启动向导**：表单由 `input_schema` + `config_schema` JSON Schema 渲染；字段级说明取 Schema 的 `description`；`prompt_key` 字段渲染为 Prompt 资产下拉。
- **Prompt 实验室**：A/B 结果表的「差异行」可展开查看两个变体的原始输出；「存为 Prompt 资产」按钮直接写入版本。

### 12.3 新增/修改文件

| 类型 | 文件 | 说明 |
| --- | --- | --- |
| API 模块 | `api/gateway.ts`、`modelCalls.ts`、`monitor.ts`、`schedules.ts`、`agentConfigs.ts`、`datasets.ts`、`prompts.ts` | 新增 |
| 视图 | `views/GatewayView.vue`、`MonitorView.vue`、`PromptLabView.vue`、`SchedulesView.vue` | 新增 |
| 视图 | `views/AgentsView.vue`（启动向导）、`views/TasksView.vue`（台账）、`views/ChatView.vue`（排队提示） | 修改 |
| 组件 | `components/gateway/LaneCard.vue`、`QueueTable.vue`、`CallDetailDrawer.vue`、`CallFeed.vue` | 新增 |
| 组件 | `components/agent/LaunchWizard.vue`、`SchemaForm.vue`、`ConfigInstancePanel.vue` | 新增 |
| 组件 | `components/task/ItemTable.vue`、`ArtifactList.vue`、`RunTimeline.vue` | 新增 |
| 组件 | `components/prompt/PromptEditor.vue`、`AbCompareTable.vue`、`OptimizeHistory.vue` | 新增 |
| 类型 | `api/types.ts` | 新增 `Lane`、`QueueEntry`、`ModelCall`、`BatchItem`、`Schedule`、`AgentConfig`、`Prompt` 等类型 |

---

## 13. 配置（properties）

### 13.1 `backend/config/gateway.properties`（新增）

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `gateway.local_concurrency` | `1` | 本地 Provider（ollama / llamacpp）Lane 并发默认值 |
| `gateway.cloud_concurrency` | `4` | 云端 Provider（openai_compat）Lane 并发默认值 |
| `gateway.queue.max_size` | `500` | 每 Lane 等待上限 |
| `gateway.queue.timeout.realtime_s` | `120` | `realtime` 级排队超时 |
| `gateway.queue.timeout.api_s` | `300` | `api` 级 |
| `gateway.queue.timeout.system_s` | `600` | `system` 级 |
| `gateway.queue.timeout.batch_s` | `3600` | `batch` 级 |
| `gateway.queue.timeout.idle_s` | `7200` | `idle` 级 |
| `gateway.aging_interval_s` | `60` | 每等待多久优先级提升一级 |
| `gateway.batch_max_tokens` | `256` | `batch`/`idle` 级调用未显式指定时的 `max_tokens` 上限（5~10 t/s 下控制单次占用 30~50s） |
| `gateway.eta.default_tps` | `7` | ETA 预估的默认生成速度（t/s），未采样前用于等待时间估算 |
| `gateway.eta.ewma_alpha` | `0.2` | 耗时 EWMA 系数 |
| `gateway.breaker.failure_threshold` | `5` | 连续失败阈值 |
| `gateway.breaker.window_s` | `60` | 滑动窗口 |
| `gateway.breaker.error_rate` | `0.8` | 窗口内失败率阈值 |
| `gateway.breaker.open_s` | `60` | 打开持续时间 |
| `gateway.call_log.db_retention_days` | `30` | 摘要保留天数 |
| `gateway.call_log.db_max_rows` | `50000` | 摘要最大行数 |
| `gateway.call_log.file_retention_days` | `7` | 全文文件保留天数 |
| `gateway.call_log.file_quota_mb` | `512` | 全文文件每日上限，超出后仅记摘要 |
| `gateway.call_log.preview_chars` | `500` | 预览截断长度 |
| `gateway.snapshot_debounce_ms` | `500` | SSE 快照去抖 |

### 13.2 `backend/config/batch.properties`（新增）

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `batch.max_items` | `100000` | 单任务最大条目数 |
| `batch.item_timeout_s` | `120` | 单条处理超时 |
| `batch.item_retry.max` | `2` | 单条可重试次数 |
| `batch.item_retry.backoff_base_s` | `2` | 单条重试退避基数 |
| `batch.progress_every` | `5` | 每多少条发一次进度事件 |
| `batch.progress_interval_s` | `10` | 进度事件最大间隔 |
| `batch.persist_every` | `10` | 任务进度落库间隔（条数） |
| `batch.embed.batch_size` | `16` | 向量化每批条数 |
| `batch.embed.max_batch_chars` | `8192` | 向量化每批最大字符 |

### 13.3 `backend/config/task.properties`（修改）

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `task.worker.model_slots` | `1` | 新增，model 槽并发 |
| `task.worker.io_slots` | `2` | 新增，io 槽并发 |
| `task.worker.cpu_slots` | `1` | 新增，cpu 槽并发 |
| `task.low_peak.start_hour` / `end_hour` | `2` / `6` | 开始生效（原来仅预留） |
| `task.schedule.cleanup_cron` | `0 30 3 * * *` | 新增，日志与产物清理任务 |

### 13.4 Agent 专属参数

| 文件 | 参数（默认） |
| --- | --- |
| `benchmark.properties` | `benchmark.regression_threshold=0.03`、`benchmark.warmup_tokens=2`、`benchmark.max_repeat_items=1000` |
| `translate.properties` | `translate.max_chunk_chars=1200`、`translate.context_sentences=1`、`translate.placeholder_protection=true` |
| `archive.properties` | `archive.wget_bin=/usr/bin/wget`、`archive.wait_s=1.0`、`archive.limit_rate=512k`、`archive.timeout_s=30`、`archive.tries=3`、`archive.max_depth=3`、`archive.max_pages=500`、`archive.disk_quota_gb=5`、`archive.obey_robots=true`、`archive.user_agent=AuraFlowArchiveBot/0.1` |

---

## 14. 后端改动清单

| 层 | 文件 | 改动 |
| --- | --- | --- |
| L5 | `infra/gateway/lane.py`、`context.py`、`recorder.py`、`breaker.py`、`snapshot.py`（新包） | LaneGate、CallContext、CallRecorder、熔断器、队列快照与发布 |
| L5 | `infra/model_gateway.py` | `complete/stream/embed` 接入 Lane + Recorder + 模型覆盖解析；对外签名不变 |
| L5 | `infra/gateway/openai_server.py` | OpenAI 兼容公开端点 |
| L5 | `infra/artifact_store.py`（新） | 文件型 ArtifactStore 实现（落地现有协议） |
| L5 | `infra/batch_store.py`（新） | `batch_items` 读写、聚合 |
| L5 | `infra/dataset_store.py`（新） | 数据集上传、ItemSource 解析 |
| L4 | `domain/agents/batch.py`（新） | BatchRunner / BatchSummary / BatchConfig |
| L4 | `domain/agents/skills.py` → `domain/skills/web_search.py` | WebSearchSkill 抽取 |
| L4 | `domain/agents/batch_label_agent.py` 等 8 个新文件 | P1 Agent + `web_search` |
| L4 | `domain/agents/general_chat_agent.py` | 瘦身为调用 Skill，事件序列不变 |
| L4 | `domain/agents/base.py`、`registry.py` | AgentSpec 扩展、entry point 发现、Provider 能力校验、`HttpAgent` |
| L4 | `domain/runtime/worker.py`、`task_queue.py` | 多槽 Worker、`paused` 状态、暂停/恢复、`CallContext` 设置 |
| L4 | `domain/runtime/schedule_service.py`（新） | 持久化时间表、misfire、窗口事件 |
| L3 | `services/task.py`、新增 `services/agent_config.py`、`services/schedule.py` | 任务扩展字段、配置实例、时间表 |
| L2 | `api/routes/gateway.py`、`model_calls.py`、`monitor.py`、`schedules.py`、`agent_configs.py`、`agent_providers.py`、`datasets.py`、`prompts.py`、`public_v1.py` | 新路由组 |
| L2 | `api/routes/agents.py`、`tasks.py` | 扩展字段、预览、暂停/恢复/重试失败项/产物下载 |
| DB | `db/models.py` + alembic | 7 张新表 + 3 张表增列 |
| 脚本 | `scripts/migrate_embed.py` | 改为调用 `reindex_vectors` Agent 逻辑 |
| 依赖 | `requirements.txt` | 新增 `croniter>=2.0` |

---

## 15. 实施步骤与验收

### 15.1 步骤（每步可独立回归）

| 步 | 内容 | 完成判据 |
| --- | --- | --- |
| P7.1 网关前置处理 | LaneGate + CallContext + 熔断 + Recorder + `model_call_log` 迁移 + 网关 API + 前端模型网关页 | 单测：并发 N=20 调用同一本地 Provider，适配器同一时刻在途 ≤ 1；`realtime` 请求在 1 次后台调用内获得 Lane；老化生效；熔断三态；排队超时；现有 200 用例基线不降。页面可见队列与流水 |
| P7.2 运行时升级 | 多槽 Worker、`paused` 状态、`batch_items` + BatchRunner、ArtifactStore、ItemSource、数据集上传、`schedules` + ScheduleService、低峰窗口 | 单测：1 万条任务中断后恢复只处理未完成条目；`io` 任务不被 `model` 任务阻塞；重启后时间表 `next_fire_at` 正确且 misfire 策略生效；暂停/恢复/只重试失败项接口通过 |
| P7.3 首批 Agent | `reindex_vectors`、`doc_digest`、`batch_translate`、`batch_label`、`web_archive` | 每个 Agent 单测（mock Provider）+ 冒烟：100 条数据端到端出产物；`web_archive` 对本地静态站点镜像成功并生成 manifest |
| P7.4 评测与 Prompt | `model_benchmark`、`prompt_lab`、`prompts` 表与 API、前端 Prompt 实验室 | 单测：指标计算正确（含 recall@k、符号检验）；A/B 报告含显著性与推荐；优化轮次受 `max_iters` 约束且留出集评估存在 |
| P7.5 联网搜索 Agent 化 | WebSearchSkill 抽取、`web_search` Agent、`general_chat` 切换、`ToolRunner.web_search` | 通用对话 SSE 事件序列与改造前一致（契约测试）；`web_search` 任务产出 `search_report.md` 与 `evidence.jsonl` |
| P7.6 可插拔与配置 | entry point 发现、`package` Provider 清单、能力校验、`agent_configs`、`http` Provider、Agent Card、前端目录/向导/时间表页 | 安装一个示例第三方包后重启即出现其 Agent；未声明 `network` 的 Agent 调搜索在实例化阶段被拒绝；同一 Agent 两个配置实例各自定时触发 |
| P7.7 监控 | 监控 API、告警规则、SSE、前端监控页与 Run 时间线 | 阈值触发与恢复事件正确；Run 时间线步骤与调用点按时间对齐 |
| P7.8 公开网关 | `/v1/chat/completions`、`/v1/embeddings`、`/v1/models` | 用 OpenAI 官方 SDK 指向 AuraFlow 可完成流式对话；排队期间不返回数据但保持连接 |

P7.8 可裁剪；其余步骤有顺序依赖：P7.1 → P7.2 → 其余并行。

### 15.2 验收标准

1. **并发受控**：以 20 个并发后台调用 + 10 个聊天请求压测，本地 Provider 侧观测到的最大并发 = 1；聊天请求 p95 排队 ≤ 30s（受 `gateway.batch_max_tokens=512` 约束）。
2. **队列可见**：网关页显示的在途与等待数量与 `GET /api/gateway/queue` 一致，延迟 ≤ 1s；等待项可取消。
3. **调用可追溯**：任意一次聊天回答可在 3 次点击内定位到对应的逐次调用记录，查看完整提示词、输出、排队/首字/生成耗时、token；按 `run_id` 可列出该 Run 的全部模型调用。
4. **批处理可靠**：1 万条标注任务在处理到 4000 条时终止进程，重启恢复后从第 4001 条继续，已完成条目不重复调用模型；「只重试失败项」不重跑成功条目。
5. **7×24 调度**：重启后启用的时间表全部恢复且 `next_fire_at` 正确；关闭进程跨过触发点，`skip` 策略不补跑、`run_once` 只补跑一次；低峰窗口任务在窗口结束时暂停、下一窗口继续。
6. **Agent 可插拔**：新增一个 `package` 类型 Provider（含 2 个 Agent）无需修改 `app/api`、`app/services`；配置实例覆盖模型角色后，该实例任务的实际调用记录显示覆盖后的模型。
7. **联网搜索一致性**：`general_chat` 改造前后对同一组查询的 SSE 事件类型序列一致；`web_search` Agent 产出的证据与 `general_chat` 对同一查询的引用来源一致。
8. **回归**：现有 200 用例基线不降；API 冒烟新增端点全部通过；前端 `vue-tsc` 与 `vite build` 无错误。

---

## 16. 风险与未决问题

| 问题 | 影响 | 处理 / 待定选项 |
| --- | --- | --- |
| 「Agent 提供商」的语义 | 决定 §6.3 的范围 | 本方案按「对内可插拔来源 + 对外 Agent Card 发布」双含义设计。若仅指其一，可裁剪 `http` Provider 或 Agent Card 部分 |
| 交互让行延迟上限 | 聊天最坏等待一次后台调用完成 | 后台调用 `max_tokens=512` 压短占用；若仍不达标，A. 进一步降到 256 / B. 为 `realtime` 等待者实现「中止在途后台调用并重排」（需适配器支持取消，llama.cpp 可通过断开连接实现） |
| 多槽 Worker 与既有「单 Worker 串行」约束冲突 | 内存中 2~4 个任务并存 | 默认槽位 `model=1 / io=2 / cpu=1`；可通过配置全部设为 1 回到严格串行 |
| 批处理数据量与 SQLite 写入 | 10 万条以上写入放大 | 台账仅终态写库；超过 10 万条拒绝；超过 50 万条再评估分库 |
| 本地模型做 Judge 质量不足 | benchmark / prompt_lab 的主观指标不可靠 | 默认仅用确定性指标；`judge` 模式需绑定云端或 `reasoning` 角色并提示质量风险 |
| `wget` 不在镜像内 | `web_archive` 不可用 | 镜像安装 wget；启动时 `validate_input` 明确提示 |
| 第三方 Agent 包的信任边界 | 任意 Python 代码执行 | 仅能力声明层面约束（不授予 `shell`），不做沙箱；安装包视为与宿主同信任级，文档明示 |
| 现有内存预算 | 多任务并存 + 全文日志写入 | 预计新增常驻 < 100MB；全文日志每日上限按磁盘配额（`gateway.call_log.file_quota_mb=512`，超出时仅记摘要） |
| N150 实测耗时未知 | ETA 与验收阈值 | 上线后以最近 20 条日志中位数校准；验收阈值为首版目标，可据实测调整 |

---

## 17. 状态

| 项 | 内容 |
| --- | --- |
| 当前状态 | **已实现（2026-12-02）**，P7.1~P7.8 全部落地；本文保留为设计溯源 |
| 触发条件 | 方案评审通过，确认 §16 中「Agent 提供商语义」与「多槽 Worker」两项 |
| 后续 | 评审后按 §15.1 步骤拆分实施；每步完成后同步更新 `03-模块`（任务运行时、模型网关、Agent 编排）、`04-接口/API.md`、`05-配置/配置项.md`、`07-测试/验收标准.md` |
