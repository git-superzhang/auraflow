<script setup lang="ts">
/**
 * 锚点绑定面板（P6 §7）：把「逻辑角色」绑定到注册模型，并配置有序 fallback 链。
 */
import { computed, reactive, watch } from 'vue'
import { NButton, NSelect, useMessage } from 'naive-ui'
import { useQueryClient } from '@tanstack/vue-query'

import { apiPut, describeError } from '@/api/client'
import { useRegisteredModelsQuery } from '@/api/modelRegistry'
import { useSettingsQuery, useUpdateSettingsMutation } from '@/api/queries/settings'
import type { RuntimeSettingsPayload, SettingsResponse } from '@/api/types'
import SettingsSection from '@/components/SettingsSection.vue'

const messageApi = useMessage()
const queryClient = useQueryClient()
const settingsQuery = useSettingsQuery()
const registryQuery = useRegisteredModelsQuery()
const updateMutation = useUpdateSettingsMutation()

const roles = [
  { key: 'chat', label: '对话 chat', description: '通用对话窗口与联网回答的统一模型' },
  { key: 'fast', label: '快模型 fast', description: '摘要、标签和部分后台 Agent' },
  { key: 'general', label: '通用 general', description: '联网合成、报告整合与旧对话兼容' },
  { key: 'reasoning', label: '思考 reasoning', description: '推理 / 数学 / 代码 / 路由生成式复核' },
  { key: 'embedding', label: '知识入库 embedding', description: '仅用于文档入库/重嵌；知识检索与路由向量有独立来源，切换前需兼容现有 chunks' },
  { key: 'decision', label: '路由决策 decision', description: '公共路由的决策式意图识别；为空则跳过' },
  { key: 'cloud', label: '云端 cloud', description: 'openai_compat 等远程 Provider 的统一入口' },
] as const

type RoleKey = (typeof roles)[number]['key']

const bindings = reactive<Record<RoleKey, { primary: string; fallback: string[] }>>({
  chat: { primary: '', fallback: [] },
  fast: { primary: '', fallback: [] },
  general: { primary: '', fallback: [] },
  reasoning: { primary: '', fallback: [] },
  embedding: { primary: '', fallback: [] },
  decision: { primary: '', fallback: [] },
  cloud: { primary: '', fallback: [] },
})

watch(
  () => settingsQuery.data.value?.current,
  (current) => {
    if (!current) return
    const cloned = JSON.parse(JSON.stringify(current)) as RuntimeSettingsPayload
    for (const role of roles) {
      bindings[role.key] = {
        primary: cloned.model[role.key].primary,
        fallback: [...cloned.model[role.key].fallback],
      }
    }
  },
  { immediate: true },
)

const modelOptions = computed(() =>
  (registryQuery.data.value?.items ?? [])
    .filter((item) => item.enabled)
    .map((item) => ({
      label: `${item.display_name}（${item.role} · ${item.key}）`,
      value: item.key,
    })),
)

function primaryOptions(role: RoleKey) {
  const roleModels = (registryQuery.data.value?.items ?? []).filter(
    (item) => item.enabled && item.role === role,
  )
  const preferred = roleModels.map((item) => ({
    label: `${item.display_name}（${item.key}）`,
    value: item.key,
  }))
  return preferred.length ? preferred : modelOptions.value
}

async function save(): Promise<void> {
  if (!settingsQuery.data.value?.current) return
  const payload = JSON.parse(
    JSON.stringify(settingsQuery.data.value.current),
  ) as RuntimeSettingsPayload
  for (const role of roles) {
    payload.model[role.key] = {
      primary: bindings[role.key].primary,
      fallback: bindings[role.key].fallback.filter((key) => key && key !== bindings[role.key].primary),
    }
  }
  try {
    await updateMutation.mutateAsync({ payload })
    messageApi.success('锚点绑定已保存')
  } catch (err) {
    const text = describeError(err)
    // 解析后端 ApiError details 里的维度信息
    const details = (err as any)?.response?.data?.details ?? (err as any)?.details
    if (details?.action === 'reembed_first') {
      messageApi.error('现有知识向量与目标模型不兼容；请先到知识库页选择目标模型执行全量重嵌，再保存切换。')
      return
    }
    if (details?.action === 'confirm_reembed') {
      const { current_embedding, current_dim, target_embedding, target_dim } = details
      const ok = window.confirm(
        `切换向量模型将导致维度变更：\n` +
        `  当前：${current_embedding}（${current_dim} 维）\n` +
        `  目标：${target_embedding}（${target_dim} 维）\n\n` +
        `当前没有可用旧向量；确认后仅保存配置，不会自动重嵌或删除数据。\n` +
        `是否确认切换？`,
      )
      if (ok) {
        const response = await apiPut<SettingsResponse>('/settings?confirm_reembed=1', payload)
        queryClient.setQueryData(['settings'], response)
        messageApi.success('锚点绑定已保存；未执行自动重嵌')
        return
      }
      return
    }
    messageApi.error(text)
  }
}
</script>

<template>
  <SettingsSection id="anchors" title="角色锚点绑定" description="业务代码只引用逻辑角色；主模型失败后按顺序切换到 fallback">
    <template #actions>
      <NButton size="small" type="primary" :loading="updateMutation.isPending.value" @click="save">
        保存绑定
      </NButton>
    </template>

    <div v-if="settingsQuery.isPending.value" class="px-4 py-6 text-xs text-slate-400">加载中…</div>
    <div v-else class="divide-y divide-slate-100">
      <div v-for="role in roles" :key="role.key" class="px-4 py-3">
        <div class="mb-2">
          <p class="text-sm font-medium text-slate-800">{{ role.label }}</p>
          <p class="mt-0.5 text-xs text-slate-400">{{ role.description }}</p>
        </div>
        <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <div>
            <p class="mb-1 text-[11px] text-slate-400">主模型</p>
            <NSelect
              v-model:value="bindings[role.key].primary"
              filterable
              :options="primaryOptions(role.key)"
              placeholder="选择注册模型"
            />
          </div>
          <div>
            <p class="mb-1 text-[11px] text-slate-400">降级候选（按顺序）</p>
            <NSelect
              v-model:value="bindings[role.key].fallback"
              multiple
              filterable
              :options="modelOptions"
              placeholder="可选，主模型失败后依次尝试"
            />
          </div>
        </div>
      </div>
    </div>
  </SettingsSection>
</template>
