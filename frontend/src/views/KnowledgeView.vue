<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NInput, NSelect, useMessage } from 'naive-ui'
import { useRouter } from 'vue-router'

import { describeError } from '@/api/client'
import { useRegisteredModelsQuery } from '@/api/modelRegistry'
import {
  useDeleteDocumentMutation,
  useDocumentsQuery,
  useKnowledgeEmbeddingPathsQuery,
} from '@/api/queries/documents'
import { useCreateTaskMutation } from '@/api/queries/tasks'
import AppIcon from '@/components/AppIcon.vue'
import DocumentList from '@/components/kb/DocumentList.vue'
import DocumentUpload from '@/components/kb/DocumentUpload.vue'
import SearchPanel from '@/components/kb/SearchPanel.vue'

const messageApi = useMessage()
const router = useRouter()
const createTaskMut = useCreateTaskMutation()

const tab = ref<'documents' | 'search'>('documents')
const status = ref('')
const appliedTag = ref('')
const tagInput = ref('')
const offset = ref(0)
const limit = ref(10)

const statusOptions = [
  { label: '全部状态', value: '' },
  { label: '已上传', value: 'uploaded' },
  { label: '解析中', value: 'parsing' },
  { label: '就绪', value: 'ready' },
  { label: '失败', value: 'failed' },
]

const filters = computed(() => ({
  status: status.value || undefined,
  tag: appliedTag.value || undefined,
  limit: limit.value,
  offset: offset.value,
}))

const pathsQuery = useKnowledgeEmbeddingPathsQuery()
const modelsQuery = useRegisteredModelsQuery('embedding')
const targetModel = ref('')
const embeddingOptions = computed(() =>
  (modelsQuery.data.value?.items ?? [])
    .filter((item) => item.enabled)
    .map((item) => ({
      label: `${item.display_name} · ${item.key}（${item.dim ?? '?'} 维）`,
      value: item.key,
    })),
)

const documentsQuery = useDocumentsQuery(filters)
const items = computed(() => documentsQuery.data.value?.items ?? [])
const total = computed(() => documentsQuery.data.value?.total ?? 0)
const listError = computed(() =>
  documentsQuery.error.value ? describeError(documentsQuery.error.value) : '',
)

watch([status, appliedTag], () => {
  offset.value = 0
})

function applyTag(tag?: string): void {
  appliedTag.value = tag ?? tagInput.value.trim()
  tagInput.value = appliedTag.value
  offset.value = 0
}

function onUploaded(): void {
  offset.value = 0
  void documentsQuery.refetch()
}

const deleteMutation = useDeleteDocumentMutation()

async function onDelete(documentId: string): Promise<void> {
  await deleteMutation.mutateAsync(documentId)
  void documentsQuery.refetch()
}

/** 分批生成并记录真实进度，最终单事务替换；失败后同任务从头重试。 */
async function rebuildVectors(): Promise<void> {
  const model = targetModel.value || pathsQuery.data.value?.knowledge_ingest.model || ''
  if (!model) {
    messageApi.warning('请先选择已注册的目标向量模型')
    return
  }
  if (
    !window.confirm(
      `将使用 ${model} 重新嵌入全部 ${pathsQuery.data.value?.chunks ?? 0} 个文档分块。\n` +
      '任务按批生成并持久化真实进度，全部成功后一次性替换；失败保留旧向量。\n' +
      '失败或重启后可复用同一任务从头全量重试，不支持从临时向量断点续跑。确认创建任务？',
    )
  ) {
    return
  }
  try {
    const task = await createTaskMut.mutateAsync({
      agent_id: 'reindex_vectors',
      input: { model, scope: 'all' },
      tier: 'background',
      timeout_s: 7200,
    })
    messageApi.success('全量重嵌任务已创建；完成前请勿切换模型或追加文档')
    void router.push({ name: 'task-detail', params: { taskId: task.task_id } })
  } catch (error) {
    messageApi.error(describeError(error))
  }
}
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="mx-auto w-full max-w-6xl px-4 py-6 md:px-8">
      <div class="mb-5 flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition"
          :class="tab === 'documents' ? 'bg-slate-900 text-white' : 'text-slate-500 hover:bg-slate-100'"
          @click="tab = 'documents'"
        >
          <AppIcon name="knowledge" :size="14" />
          文档
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition"
          :class="tab === 'search' ? 'bg-slate-900 text-white' : 'text-slate-500 hover:bg-slate-100'"
          @click="tab = 'search'"
        >
          <AppIcon name="search" :size="14" />
          检索
        </button>
        <div class="ml-auto flex items-center gap-2">
          <span class="chip bg-slate-100 text-slate-500">
            仅支持 md / txt / pdf
          </span>
          <NSelect
            v-model:value="targetModel"
            size="small"
            clearable
            filterable
            class="w-64"
            placeholder="重嵌目标模型"
            :options="embeddingOptions"
          />
          <NButton
            size="small"
            secondary
            :loading="createTaskMut.isPending.value"
            @click="rebuildVectors"
          >
            <template #icon><AppIcon name="refresh" :size="14" /></template>
            全量重嵌
          </NButton>
        </div>
      </div>

      <div class="mb-4 rounded-xl border border-slate-200 bg-white px-4 py-3 text-[11px] text-slate-500">
        <div class="flex flex-wrap items-center gap-x-5 gap-y-1">
          <span>入库：<code>{{ pathsQuery.data.value?.knowledge_ingest.model || '未配置' }}</code></span>
          <span>检索：<code>{{ pathsQuery.data.value?.knowledge_query.model || '未配置' }}</code></span>
          <span>路由：<code>{{ pathsQuery.data.value?.router_vector.model || '未配置' }}</code> / {{ pathsQuery.data.value?.router_vector.dim || '?' }} 维</span>
          <span>chunks：{{ pathsQuery.data.value?.chunks ?? 0 }}，有效向量：{{ pathsQuery.data.value?.usable_vectors ?? 0 }}</span>
          <span :class="pathsQuery.data.value?.compatible === false ? 'font-medium text-rose-600' : 'text-emerald-700'">
            {{ pathsQuery.data.value?.compatible === false ? '知识向量空间不兼容：检索/追加已阻止' : '知识向量空间兼容' }}
          </span>
        </div>
        <p class="mt-1.5 leading-5 text-amber-700">
          当前通用聊天未接入知识库 RAG；本页检索是独立测试入口。知识重嵌按批记录已生成数量，
          最终单事务替换；失败/重启可复用同一任务从头重试，不是临时向量断点续跑。
          路由 JSON 样本的专用重嵌未实现，不兼容时停用路由向量命中与回写。
        </p>
      </div>

      <div v-if="tab === 'documents'" class="grid gap-4 lg:grid-cols-[22rem_minmax(0,1fr)]">
        <div class="space-y-4">
          <DocumentUpload @uploaded="onUploaded" />

          <div class="panel p-4">
            <p class="mb-2 text-xs font-semibold text-slate-700">筛选</p>
            <div class="space-y-2">
              <NSelect v-model:value="status" size="small" :options="statusOptions" />
              <div class="flex gap-2">
                <NInput
                  v-model:value="tagInput"
                  size="small"
                  placeholder="按标签筛选"
                  @keydown.enter.prevent="applyTag()"
                />
                <NButton size="small" secondary @click="applyTag()">应用</NButton>
              </div>
              <button
                v-if="appliedTag"
                type="button"
                class="text-[11px] text-indigo-600 hover:underline"
                @click="applyTag('')"
              >
                清除标签筛选：#{{ appliedTag }}
              </button>
            </div>
          </div>
        </div>

        <div>
          <div
            v-if="listError"
            class="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
          >
            <p>{{ listError }}</p>
            <button class="mt-1 text-xs underline" @click="documentsQuery.refetch()">重新加载</button>
          </div>
          <DocumentList
            v-else
            :items="items"
            :total="total"
            :loading="documentsQuery.isFetching.value"
            :offset="offset"
            :limit="limit"
            @refresh="documentsQuery.refetch()"
            @prev="offset = Math.max(0, offset - limit)"
            @next="offset += limit"
            @tag="applyTag"
            @delete="onDelete"
          />
        </div>
      </div>

      <SearchPanel v-else />
    </div>
  </div>
</template>
