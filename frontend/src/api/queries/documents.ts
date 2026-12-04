import { useMutation, useQuery } from '@tanstack/vue-query'
import { computed, toValue, type MaybeRefOrGetter } from 'vue'

import { apiDelete, apiGet, apiPost } from '@/api/client'
import type {
  DocumentSummary,
  KnowledgeSearchResponse,
  Paginated,
} from '@/api/types'

export interface DocumentFilters {
  status?: string
  tag?: string
  limit?: number
  offset?: number
}

function cleanParams(filters: DocumentFilters): Record<string, unknown> {
  const params: Record<string, unknown> = {}
  if (filters.status) params.status = filters.status
  if (filters.tag) params.tag = filters.tag
  params.limit = filters.limit ?? 20
  params.offset = filters.offset ?? 0
  return params
}

export function useDocumentsQuery(filters: MaybeRefOrGetter<DocumentFilters>) {
  return useQuery({
    queryKey: computed(() => ['documents', toValue(filters)] as const),
    queryFn: () =>
      apiGet<Paginated<DocumentSummary>>('/documents', cleanParams(toValue(filters))),
    // 上传后异步解析，轮询感知 uploaded → parsing → ready/failed
    refetchInterval: 3_000,
  })
}

export function useDeleteDocumentMutation() {
  return useMutation({
    mutationFn: (documentId: string) =>
      apiDelete<{ document_id: string; deleted: boolean }>(
        `/documents/${encodeURIComponent(documentId)}`
      ),
  })
}

export interface KnowledgeSearchInput {
  query: string
  top_k?: number
  embedding_model?: string
}

export interface EmbeddingPathInfo {
  model: string
  source: string
  dim: number | null
  reembed_implemented?: boolean
}

export interface KnowledgeEmbeddingPaths {
  knowledge_ingest: EmbeddingPathInfo
  knowledge_query: EmbeddingPathInfo
  router_vector: EmbeddingPathInfo
  chunks: number
  usable_vectors: number
  compatible: boolean
  error: string | null
  reembed_progress_implemented: boolean
  atomic_chunk_swap: boolean
  resumable_reembed: boolean
}

export function useKnowledgeEmbeddingPathsQuery() {
  return useQuery({
    queryKey: ['knowledge-embedding-paths'],
    queryFn: () => apiGet<KnowledgeEmbeddingPaths>('/knowledge/embedding-paths'),
    staleTime: 5_000,
  })
}

export function useKnowledgeSearchMutation() {
  return useMutation({
    mutationFn: (input: KnowledgeSearchInput) =>
      apiPost<KnowledgeSearchResponse>('/knowledge/search', {
        query: input.query,
        top_k: input.top_k ?? 3,
        embedding_model: input.embedding_model,
      }),
  })
}
