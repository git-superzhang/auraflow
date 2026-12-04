/** 编排（workflows）API（P8：顺序步骤 + 条件跳过 + 数据映射） */

import { apiDelete, apiGet, apiPost, apiPut } from '@/api/client'
import type {
  Workflow,
  WorkflowCreateResponse,
  WorkflowDetail,
  WorkflowRunResponse,
  WorkflowRunsResponse,
  WorkflowUpsertPayload,
} from '@/api/types'

export async function listWorkflows(): Promise<{ items: Workflow[]; total: number }> {
  return apiGet<{ items: Workflow[]; total: number }>('/workflows')
}

export async function getWorkflow(id: string): Promise<WorkflowDetail> {
  return apiGet<WorkflowDetail>(`/workflows/${encodeURIComponent(id)}`)
}

export async function createWorkflow(payload: WorkflowUpsertPayload): Promise<WorkflowCreateResponse> {
  return apiPost<WorkflowCreateResponse>('/workflows', payload)
}

/** steps 传入即全量替换。 */
export async function updateWorkflow(
  id: string,
  payload: WorkflowUpsertPayload,
): Promise<{ ok: boolean }> {
  return apiPut<{ ok: boolean }>(`/workflows/${encodeURIComponent(id)}`, payload)
}

export async function deleteWorkflow(id: string): Promise<{ ok: boolean }> {
  return apiDelete<{ ok: boolean }>(`/workflows/${encodeURIComponent(id)}`)
}

export async function runWorkflow(
  id: string,
  input: Record<string, unknown>,
): Promise<WorkflowRunResponse> {
  return apiPost<WorkflowRunResponse>(`/workflows/${encodeURIComponent(id)}/run`, { input })
}

export async function listWorkflowRuns(
  id: string,
  params?: { status?: string; limit?: number; offset?: number },
): Promise<WorkflowRunsResponse> {
  return apiGet<WorkflowRunsResponse>(
    `/workflows/${encodeURIComponent(id)}/runs`,
    params,
  )
}

/** P1-6：取消单次编排运行。 */
export async function cancelWorkflowRun(runId: string): Promise<{ run_id: string; status: string }> {
  return apiPost(`/workflow-runs/${encodeURIComponent(runId)}/cancel`)
}

/** P1-6：从失败步骤重试，创建新的 WorkflowRun。 */
export async function retryWorkflowRun(runId: string): Promise<{
  run_id: string
  workflow_id: string
  status: string
  retry_from_seq: number
}> {
  return apiPost(`/workflow-runs/${encodeURIComponent(runId)}/retry`)
}
