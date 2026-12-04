/**
 * 契约类型定义，严格对应 docs/04-接口/API.md。
 * 不引入任何后端内部字段。
 */

export type SearchMode = 'auto' | 'none' | 'force_search'
export type ResolvedSearchMode = 'none' | 'searched'

export interface Paginated<T> {
  items: T[]
  total: number
  limit: number
  offset: number
}

export interface TokenResponse {
  access_token: string
  refresh_token: string
  token_type: string
  expires_in: number
}

export interface AgentSpec {
  name: string
  version: string
  description: string
  execution_mode: 'both' | 'sync' | 'async'
  default_model_profile: string
  allow_cloud: boolean
  estimated_duration_ms: number
  resource_level: 'low' | 'medium' | 'high'
  status: string
  // P7 扩展（docs/04-接口/API.md §4.1）
  resource_class: 'model' | 'io' | 'cpu'
  supports_batch: boolean
  roles_used: string[]
  provider: string
  min_interval_s: number
  // P8 扩展
  category: string
}

export interface AgentDetail extends AgentSpec {
  input_schema: Record<string, unknown>
  output_schema: Record<string, unknown>
  /** P8：业务参数 JSON Schema（驱动前端通用表单） */
  config_schema: Record<string, unknown>
  /** P8：业务参数默认值 */
  config_defaults: Record<string, unknown>
}

export interface ChatSessionSummary {
  id: string
  title: string
  message_count: number
  created_at: string
  updated_at?: string
}

export interface ChatMessageDetail {
  id: string
  role: 'user' | 'assistant'
  content: string
  status: string
  model: string | null
  search_mode: string
  citations: Citation[]
  prompt_tokens: number
  completion_tokens: number
  created_at: string
}

export interface ChatMessageResponse {
  message_id: string
  session_id: string
  status: string
  search_mode: string
}

export interface Citation {
  index: number
  title: string
  url: string
  source_id: number
  published_at: string | null
  evidence_level: 'high' | 'low'
}

export type QueueTier = 'interactive' | 'background' | 'scheduled'
export type TaskStatus =
  | 'scheduled'
  | 'queued'
  | 'running'
  | 'completed'
  | 'failed'
  | 'cancelled'

export interface ReembedProgress {
  job?: 'knowledge_reembed'
  total: number
  processed: number
  status: 'queued' | 'running' | 'completed' | 'failed' | string
  phase?: string
  target_model: string
  error: string | null
  committed?: boolean
  resume_mode?: 'full_restart' | string
  updated_at?: string
}

export interface TaskSummary {
  task_id: string
  type: string
  agent_id: string
  tier: QueueTier
  status: TaskStatus
  priority: number
  scheduled_at: string | null
  available_at: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  progress?: ReembedProgress | Record<string, unknown> | null
}

export interface TaskStep {
  step_id: string
  name: string
  order: number
  status: string
  duration_ms: number | null
}

export interface TaskRun {
  run_id: string
  seq: number
  status: string
  agent_version: string
  model_profile: string
  error_type: string | null
  retry_count: number
  started_at: string | null
  finished_at: string | null
  steps: TaskStep[]
  /** P1：成功后的 Agent 输出（编排调试 / 结果查看） */
  output: Record<string, unknown> | null
}

export interface TaskDetail {
  task_id: string
  idempotency_key: string | null
  type: string
  agent_id: string
  tier: QueueTier
  status: TaskStatus
  input: Record<string, unknown>
  priority: number
  timeout_s: number
  /** P1：单次定时与恢复元数据 */
  scheduled_at: string | null
  available_at: string | null
  attempt: number
  resumable: boolean
  config_id: string | null
  /** P2：租约与心跳诊断 */
  runtime_attempt?: number
  max_attempts?: number
  lease_owner?: string | null
  lease_expires_at?: string | null
  heartbeat_at?: string | null
  cancel_requested?: boolean
  last_error?: string | null
  /** 持久化任务进度；知识重嵌使用 total/processed/status/error。 */
  progress?: ReembedProgress | Record<string, unknown> | null
  /** P1：编排来源（单 Agent 任务为 null） */
  workflow_id: string | null
  /** P1：编排步骤序号 */
  step_seq: number | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  runs: TaskRun[]
}

/* ------------------------- P1：产物与批处理 ------------------------- */

export interface ArtifactItem {
  artifact_id: string
  run_id: string
  kind: string
  content_hash: string
  size: number
  meta: Record<string, unknown>
  created_at: string
  download_url: string
}

export interface ArtifactDetail extends ArtifactItem {
  preview: string | null
  preview_truncated?: boolean
}

export type BatchItemStatus = 'pending' | 'done' | 'failed' | 'skipped'

export interface BatchItem {
  id: string
  item_key: string
  status: BatchItemStatus
  output_json: string
  error: string
  retry_count: number
  created_at: string
  updated_at: string
}

export interface BatchItemsResponse {
  items: BatchItem[]
  total: number
  limit: number
  offset: number
  summary: { pending: number; done: number; failed: number; skipped: number; total: number }
}

/* ------------------------- P1：周期调度 ------------------------- */

export interface ScheduleItem {
  id: string
  agent_id: string | null
  workflow_id: string | null
  config_key: string | null
  cron: string
  timezone: string
  overlap_policy: 'skip' | 'queue'
  enabled: boolean
  status: string
  tier: string
  priority: number
  timeout_s: number
  input: Record<string, unknown>
  window_start: string | null
  window_end: string | null
  next_run_at: string | null
  last_run_at: string | null
  last_task_id: string | null
  created_at: string
  updated_at: string
}

export interface DocumentSummary {
  document_id: string
  filename: string
  kind: string
  status: 'uploaded' | 'parsing' | 'ready' | 'failed' | string
  tags: string[]
  chunk_count: number
  created_at: string
}

export interface KnowledgeHit {
  chunk_id: string
  document_id: string
  text: string
  score: number
  position: [number, number] | number[]
}

export interface KnowledgeSearchResponse {
  items: KnowledgeHit[]
}

export interface ModelCard {
  /** Provider 上的真实模型名（含 tag） */
  name: string
  /** 注册表 key（业务引用） */
  profile_key: string | null
  /** 是否已注册（P6 起恒为 true） */
  registered: boolean
  /** 角色分组 key：fast | general | reasoning | embedding | cloud | decision | other */
  group: string
  /** 角色中文名 */
  group_label: string
  params_b: number
  quant: string
  context: number
  dim: number | null
  slot: 'resident' | 'exclusive' | null
  slot_capacity: number | null
  keep_alive: string | null
  allow_cloud: boolean
  tags: string[]
  /** 状态：registered（未知）| ok | down */
  status: string
  loaded: boolean
  can_load: boolean
  size: string
  modified_at?: string | null
  capabilities: string[]
  details: Record<string, unknown>
}

export interface ModelsListResponse {
  groups: Record<string, ModelCard[]>
  group_order: string[]
  group_labels: Record<string, string>
  ollama_reachable: boolean
  ollama_error: string | null
}

export interface AnchorBinding {
  primary: string
  fallback: string[]
}

export type ProviderType = 'ollama' | 'llamacpp' | 'openai_compat'
export type ModelRole = 'fast' | 'general' | 'reasoning' | 'embedding' | 'decision' | 'cloud' | 'other'

export interface ProviderInfo {
  key: string
  name: string
  type: ProviderType
  base_url: string
  api_key: string | null
  enabled: boolean
  timeout_s: number
  health: 'unknown' | 'ok' | 'down' | string
  last_check_at: string | null
  last_error: string | null
  model_count: number
}

export interface ProvidersListResponse {
  items: ProviderInfo[]
  total: number
}

export interface RegisteredModelInfo {
  key: string
  provider_key: string
  provider_name: string
  provider_type: string
  provider_health: string
  model_id: string
  display_name: string
  role: ModelRole
  tags: string[]
  enabled: boolean
  context: number | null
  params_b: number | null
  quant: string | null
  dim: number | null
  capabilities: string[]
  temperature: number | null
  max_tokens: number | null
  keep_alive: string | null
  slot_type: 'resident' | 'exclusive'
  provider_extra_json: string | null
  input_cost_per_million: number
  output_cost_per_million: number
  notes: string | null
  created_at: string
  updated_at: string
}

export interface RegisteredModelsResponse {
  items: RegisteredModelInfo[]
  total: number
}

export interface SystemHealth {
  status: string
  version: string
  uptime_s: number
  dependencies: Record<string, string>
}

export interface ModelSettings {
  chat: AnchorBinding
  fast: AnchorBinding
  general: AnchorBinding
  reasoning: AnchorBinding
  embedding: AnchorBinding
  decision: AnchorBinding
  cloud: AnchorBinding
  temperature: number
  top_p: number
  top_k: number
  num_ctx: number
}

export interface SearchSettings {
  max_results: number
  fetch_max_pages: number
  fetch_concurrency: number
  fetch_timeout_s: number
  clean_max_chars_per_page: number
  clean_min_chars_per_page: number
  clean_total_context_max: number
  chunk_size: number
  chunk_overlap: number
  retrieval_top_k: number
  retrieval_min_score: number
  max_rounds: number
}

export interface RouterSettings {
  fallback_enabled: boolean
  fallback_threshold: number
  fallback_timeout_s: number
}

export interface RuntimeSettingsPayload {
  model: ModelSettings
  search: SearchSettings
  router: RouterSettings
}

/** 路由执行轨迹中的一次模型调用。 */
export interface RouteTraceAttempt {
  attempt: number
  response?: string
  thinking?: string
  parsed?: Record<string, unknown>
  error?: string
  elapsed_ms?: number
}

/** 三层路由执行轨迹：向量层 → 决策模型 → 策略判定 → reasoning 兜底。 */
export interface RouteTraceStep {
  stage: string
  status: string
  model?: string
  elapsed_ms?: number
  reason?: string
  request?: unknown
  response?: unknown
  parsed?: unknown
  error?: string
  attempts?: RouteTraceAttempt[]
  triggered?: boolean
  enabled?: boolean
  threshold?: number
  observed_confidence?: number
  // 向量层命中详情（stage === 'vector_layer'）
  candidate_count?: number
  top_sim?: number
  gap?: number
  sim_th?: number
  gap_th?: number
  miss_reason?: string
}

/** POST /api/router/route 响应：三层路由完整结果，包含兜底来源信息。 */
export interface RouteResult {
  intent: string
  confidence: number
  probabilities: Record<string, number>
  fallback: boolean
  source: string
  model: string
  low_confidence: boolean
  vector_hit?: boolean
  vector_id?: string | null
  elapsed_ms: number
  trace: RouteTraceStep[]
}

export interface SettingsResponse {
  current: RuntimeSettingsPayload
  defaults: RuntimeSettingsPayload
}

/* --------------------------------- P8：编排（workflows） --------------------------------- */

/** 步骤失败后的编排策略。 */
export type WorkflowOnFailure = 'stop' | 'continue'

/** 编排摘要（GET /workflows 列表项）。 */
export interface Workflow {
  id: string
  key: string
  name: string
  description: string
  enabled: boolean
  on_failure: WorkflowOnFailure
  timeout_s: number
  created_at: string
  updated_at: string
  /** 列表接口返回的步骤数量 */
  step_count?: number
}

/** 编排步骤类型：调用 Agent，或在编排内直接执行 Python 代码。 */
export type WorkflowStepType = 'agent' | 'python'

/** 编排步骤（后端已落库，含 id 与 seq）。 */
export interface WorkflowStep {
  id: string
  seq: number
  step_type: WorkflowStepType
  agent_id: string
  /** python 步骤的内联代码；agent 步骤为 null */
  code: string | null
  config_id: string | null
  /** 条件：{ "<jsonpath>": 期望值 }，全部相等才执行该步 */
  condition: Record<string, unknown> | null
  /** 入参映射：{ "目标字段": "$.input.x" | "$.steps.0.output.y" | "$.prev.output.z" | 字面量 } */
  input_map: Record<string, string>
  /** P1：步骤级业务参数，覆盖 config_id 同名参数 */
  params: Record<string, unknown>
  /** P1：步骤级模型覆盖（透传到任务/运行记录） */
  model_overrides: Record<string, unknown> | null
}

/** 编排详情（GET /workflows/{id}）。 */
export interface WorkflowDetail extends Workflow {
  steps: WorkflowStep[]
}

/** 创建 / 更新时提交的步骤定义。 */
export interface WorkflowStepDef {
  step_type?: WorkflowStepType
  agent_id?: string
  /** python 步骤代码（step_type=python 时必填） */
  code?: string | null
  config_id?: string | null
  condition?: Record<string, unknown> | null
  input_map?: Record<string, string>
  /** P1：步骤级业务参数覆盖 */
  params?: Record<string, unknown>
  /** P1：步骤级模型覆盖 */
  model_overrides?: Record<string, unknown> | null
  seq?: number
}

/** POST / PUT /workflows 请求体（PUT 传入 steps 即全量替换）。 */
export interface WorkflowUpsertPayload {
  key?: string
  name: string
  description?: string
  enabled?: boolean
  on_failure?: WorkflowOnFailure
  timeout_s?: number
  steps: WorkflowStepDef[]
}

/** POST /workflows 响应（201）。 */
export interface WorkflowCreateResponse {
  id: string
  key: string
  step_count: number
}

/** POST /workflows/{id}/run 与 POST /tasks（workflow_id）响应。 */
export interface WorkflowRunResponse {
  run_id: string
  workflow_id: string
  status: string
  step_count: number
}

export type WorkflowRunStatus = 'running' | 'completed' | 'failed'
export type WorkflowStepStatus = 'running' | 'succeeded' | 'skipped' | 'failed' | 'cancelled' | 'timeout'

/** 运行内单步状态。 */
export interface WorkflowRunStep {
  seq: number
  step_type?: WorkflowStepType
  agent_id: string
  status: WorkflowStepStatus | string
  task_id: string | null
}

/** 一次编排运行（GET /workflows/{id}/runs 列表项）。 */
export interface WorkflowRunState {
  run_id: string
  workflow_id: string
  workflow_name: string
  status: WorkflowRunStatus | string
  input: Record<string, unknown>
  steps: WorkflowRunStep[]
  error: string | null
  /** epoch 秒 */
  started_at: number
  /** epoch 秒，运行中为 null */
  finished_at: number | null
}

/** 编排运行关联的任务摘要。 */
export interface WorkflowRunTask {
  task_id: string
  step_seq: number | null
  agent_id: string
  status: string
  created_at: string
  finished_at: string | null
  /** P1：该步 Agent 输出（仅成功步骤有值） */
  output: Record<string, unknown> | null
}

export interface WorkflowRunsResponse {
  items: WorkflowRunState[]
  tasks: WorkflowRunTask[]
  total?: number
  limit?: number
  offset?: number
}

/** P1-6：单 Run 详情（步骤 + 子任务输出/错误）。 */
export interface WorkflowRunDetail extends WorkflowRunState {
  tasks: Array<{
    task_id: string
    step_seq: number | null
    agent_id: string
    status: string
    created_at: string
    started_at: string | null
    finished_at: string | null
    error_type: string | null
    output: Record<string, unknown> | null
  }>
}

/* --------------------------------- P8：任务队列可视化 --------------------------------- */

/** 队列快照中的单个排队任务。 */
export interface TaskQueueItem {
  position: number
  task_id: string
  tier: QueueTier | string
  priority: number
  /** epoch 秒 */
  enqueued_at: number | null
  waiting_s: number | null
}

export interface TaskQueueResponse {
  items: TaskQueueItem[]
  total: number
}

/** POST /tasks/{id}/jump 响应。 */
export interface TaskJumpResponse {
  task_id: string
  priority: number
  moved: boolean
}

/** PATCH /tasks/{id} 调整优先级响应。 */
export interface TaskPriorityResponse {
  task_id: string
  priority: number
  requeued: boolean
}

/** SSE 事件名全集（docs/04-接口/API.md §9.1）。 */
export type SseEventName =
  | 'message_delta'
  | 'thinking_delta'
  | 'run_started'
  | 'step_started'
  | 'step_progress'
  | 'tool_called'
  | 'artifact_created'
  | 'warning'
  | 'error'
  | 'run_completed'

/** SSE 事件 payload：字段以契约为准，未知字段一律不依赖。 */
export interface SsePayload {
  seq: number
  delta?: string
  run_id?: string
  task_id?: string
  step_name?: string
  order?: number
  progress?: number
  tool?: string
  args?: Record<string, unknown>
  artifact_id?: string
  kind?: string
  code?: string
  message?: string
  status?: string
  result?: { text?: string }
  search_mode?: ResolvedSearchMode
  citations?: Citation[]
  /** 联网失败/证据不足后回落本地直答（无引用） */
  degraded?: boolean
}
