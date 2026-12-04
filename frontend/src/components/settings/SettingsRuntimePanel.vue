<script setup lang="ts">
/**
 * 运行时设置面板（P1 — 设置页检索/采样/路由配置化）。
 * model（采样参数 4 项，角色锚点仍由 AnchorBindingPanel 管理）
 * search（12 项，抓取/清洗/分块/召回）
 * router（3 项，兜底开关与阈值）
 * PUT /api/settings 一次性提交；遇到 409 embedding_reembed_required 会提示重嵌。
 */
import { reactive, ref, watch } from 'vue'
import { NButton, NSwitch, NTabPane, NTabs, useMessage } from 'naive-ui'

import { describeError } from '@/api/client'
import { useSettingsQuery, useUpdateSettingsMutation } from '@/api/queries/settings'
import type { RuntimeSettingsPayload } from '@/api/types'
import AppIcon from '@/components/AppIcon.vue'

const message = useMessage()
const settingsQuery = useSettingsQuery()
const updateMutation = useUpdateSettingsMutation()
const form = reactive<{
  model: RuntimeSettingsPayload['model'] | null
  search: RuntimeSettingsPayload['search'] | null
  router: RuntimeSettingsPayload['router'] | null
}>({
  model: null,
  search: null,
  router: null,
})

watch(
  () => settingsQuery.data.value,
  (data) => {
    if (data && data.current) {
      form.model = JSON.parse(JSON.stringify(data.current.model))
      form.search = JSON.parse(JSON.stringify(data.current.search))
      form.router = JSON.parse(JSON.stringify(data.current.router))
    }
  },
  { immediate: true },
)

const dirty = ref(false)

async function save(): Promise<void> {
  if (!form.model || !form.search || !form.router) {
    message.warning('设置尚未加载完成')
    return
  }
  try {
    await updateMutation.mutateAsync({
      payload: {
        model: form.model,
        search: form.search,
        router: form.router,
      },
    })
    message.success('运行时设置已保存')
    dirty.value = false
  } catch (err: unknown) {
    const msg = describeError(err)
    if (msg.includes('embedding_reembed_required')) {
      if (window.confirm('向量模型维度不兼容，需要重嵌知识库。确认执行重嵌（会消耗较长时间）？')) {
        try {
          await updateMutation.mutateAsync({
            payload: {
              model: form.model,
              search: form.search,
              router: form.router,
            },
            confirm_reembed: true,
          })
          message.success('已提交重嵌；可在任务队列查看进度')
          dirty.value = false
        } catch (retryErr) {
          message.error(describeError(retryErr))
        }
      }
    } else {
      message.error(msg)
    }
  }
}

async function reload(): Promise<void> {
  await settingsQuery.refetch()
  dirty.value = false
  message.success('已从服务器重新加载')
}

function markDirty(): void {
  dirty.value = true
}
</script>

<template>
  <div class="px-4 py-3">
    <div v-if="settingsQuery.isPending.value" class="py-6 text-center text-xs text-slate-400">加载中…</div>
    <div v-else-if="settingsQuery.error.value" class="py-6 text-center text-xs text-rose-600">
      {{ describeError(settingsQuery.error.value) }}
    </div>
    <template v-else-if="form.model && form.search && form.router">
      <div class="mb-3 flex items-center justify-between">
        <p class="text-[11px] text-slate-400">
          运行时可动态生效 · 角色锚点仍在 <span class="font-medium text-slate-600">角色锚点</span> section 配置
        </p>
        <div class="flex items-center gap-2">
          <NButton
            size="tiny"
            quaternary
            :loading="settingsQuery.isFetching.value"
            @click="reload"
          >
            <template #icon><AppIcon name="refresh" :size="12" /></template>
            重载
          </NButton>
          <NButton
            size="small"
            type="primary"
            :loading="updateMutation.isPending.value"
            @click="save"
          >
            保存
          </NButton>
        </div>
      </div>

      <NTabs type="line" animated>
        <!-- ========== 采样参数 ========== -->
        <NTabPane name="model" tab="采样参数">
          <div class="mt-3 grid gap-3 md:grid-cols-2">
            <label class="block text-xs text-slate-500">
              temperature（0–2）
              <input
                type="number"
                v-model.number="form.model.temperature"
                min="0"
                max="2"
                step="0.1"
                @input="markDirty"
                class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none"
              />
            </label>
            <label class="block text-xs text-slate-500">
              top_p（0–1）
              <input
                type="number"
                v-model.number="form.model.top_p"
                min="0"
                max="1"
                step="0.01"
                @input="markDirty"
                class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none"
              />
            </label>
            <label class="block text-xs text-slate-500">
              top_k（0–200）
              <input
                type="number"
                v-model.number="form.model.top_k"
                min="0"
                max="200"
                step="1"
                @input="markDirty"
                class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none"
              />
            </label>
            <label class="block text-xs text-slate-500">
              num_ctx（512–131072）
              <input
                type="number"
                v-model.number="form.model.num_ctx"
                min="512"
                max="131072"
                step="256"
                @input="markDirty"
                class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none"
              />
            </label>
          </div>
        </NTabPane>

        <!-- ========== 检索管线 ========== -->
        <NTabPane name="search" tab="检索管线">
          <div class="mt-3 grid gap-3 md:grid-cols-2 lg:grid-cols-3">
            <label class="block text-xs text-slate-500">
              max_results（1–20）
              <input type="number" v-model.number="form.search.max_results" min="1" max="20" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              fetch_max_pages（1–20）
              <input type="number" v-model.number="form.search.fetch_max_pages" min="1" max="20" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              fetch_concurrency（1–10）
              <input type="number" v-model.number="form.search.fetch_concurrency" min="1" max="10" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              fetch_timeout_s（1–60）
              <input type="number" v-model.number="form.search.fetch_timeout_s" min="1" max="60" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              clean_max_chars_per_page（200–20000）
              <input type="number" v-model.number="form.search.clean_max_chars_per_page" min="200" max="20000" step="100" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              clean_min_chars_per_page（0–20000）
              <input type="number" v-model.number="form.search.clean_min_chars_per_page" min="0" max="20000" step="100" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              clean_total_context_max（500–100000）
              <input type="number" v-model.number="form.search.clean_total_context_max" min="500" max="100000" step="500" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              chunk_size（100–2000）
              <input type="number" v-model.number="form.search.chunk_size" min="100" max="2000" step="10" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              chunk_overlap（0–1000）
              <input type="number" v-model.number="form.search.chunk_overlap" min="0" max="1000" step="5" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              retrieval_top_k（1–10）
              <input type="number" v-model.number="form.search.retrieval_top_k" min="1" max="10" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              retrieval_min_score（0–1）
              <input type="number" v-model.number="form.search.retrieval_min_score" min="0" max="1" step="0.01" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              max_rounds（1–5）
              <input type="number" v-model.number="form.search.max_rounds" min="1" max="5" step="1" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
          </div>
        </NTabPane>

        <!-- ========== 路由兜底 ========== -->
        <NTabPane name="router" tab="路由兜底">
          <div class="mt-3 grid gap-3 md:grid-cols-3">
            <label class="flex items-center justify-between gap-2 rounded border border-slate-200 bg-slate-50 px-3 py-2">
              <span class="text-xs text-slate-600">开启兜底</span>
              <NSwitch
                :value="form.router.fallback_enabled"
                @update:value="(v: boolean) => { form.router!.fallback_enabled = v; markDirty() }"
              />
            </label>
            <label class="block text-xs text-slate-500">
              fallback_threshold（0–1）
              <input type="number" v-model.number="form.router.fallback_threshold" min="0" max="1" step="0.01" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
            <label class="block text-xs text-slate-500">
              fallback_timeout_s（1–600）
              <input type="number" v-model.number="form.router.fallback_timeout_s" min="1" max="600" step="5" @input="markDirty" class="mt-1 block w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700 focus:border-indigo-400 focus:outline-none" />
            </label>
          </div>
        </NTabPane>
      </NTabs>
    </template>
  </div>
</template>
