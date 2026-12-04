<script setup lang="ts">
/**
 * 系统设置页：账号、已安装模型、系统健康、运行时检索/采样/路由配置、
 *            提供商/注册表/开放接口/Webhook 管理。
 * 数据源：/api/models、/api/system/health、/api/settings（由 SettingsRuntimePanel 单独管理）。
 */
import { computed, ref } from 'vue'
import { NButton, useMessage } from 'naive-ui'
import { useRouter } from 'vue-router'

import { describeError } from '@/api/client'
import {
  useModelLoadMutation,
  useModelUnloadMutation,
  useModelsQuery,
  useSystemHealthQuery,
} from '@/api/queries/models'
import AppIcon from '@/components/AppIcon.vue'
import AnchorBindingPanel from '@/components/settings/AnchorBindingPanel.vue'
import ApiKeysPanel from '@/components/settings/ApiKeysPanel.vue'
import ModelRegistryPanel from '@/components/settings/ModelRegistryPanel.vue'
import ProviderPanel from '@/components/settings/ProviderPanel.vue'
import SettingsRuntimePanel from '@/components/settings/SettingsRuntimePanel.vue'
import WebhooksPanel from '@/components/settings/WebhooksPanel.vue'
import SettingRow from '@/components/SettingRow.vue'
import SettingsLayout from '@/components/SettingsLayout.vue'
import SettingsSection from '@/components/SettingsSection.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { useAuthStore } from '@/stores/auth'
import { formatUptime, type Tone } from '@/utils/format'

const auth = useAuthStore()
const router = useRouter()
const messageApi = useMessage()

const modelsQuery = useModelsQuery()
const healthQuery = useSystemHealthQuery()

const loadMutation = useModelLoadMutation()
const unloadMutation = useModelUnloadMutation()

const sections = [
  { id: 'account', label: '账号' },
  { id: 'api-keys', label: '开放接口' },
  { id: 'webhooks', label: 'Webhook 回调' },
  { id: 'providers', label: '模型提供商' },
  { id: 'registry', label: '模型注册表' },
  { id: 'anchors', label: '角色锚点' },
  { id: 'models', label: '已注册模型' },
  { id: 'health', label: '系统健康' },
  { id: 'config', label: '检索与任务' },
]

// 后端已按四类分好，直接用 group_order + group_labels
const groupOrder = computed(() => modelsQuery.data.value?.group_order ?? [])
const groupLabels = computed(() => modelsQuery.data.value?.group_labels ?? {})
const allGroups = computed(() => {
  const groups = modelsQuery.data.value?.groups ?? {}
  return groupOrder.value.map((g) => [g, groups[g] ?? []] as const)
})
const ollamaReachable = computed(() => modelsQuery.data.value?.ollama_reachable ?? true)
const ollamaError = computed(() => modelsQuery.data.value?.ollama_error ?? null)

const health = computed(() => healthQuery.data.value ?? null)
const healthError = computed(() =>
  healthQuery.error.value ? describeError(healthQuery.error.value) : '',
)

const modelsDescription = computed(() => {
  const base = '来自数据库注册表 · 每 30s 自动刷新'
  if (!ollamaReachable.value) {
    return ollamaError.value ? `${base} · 全部 Provider 离线：${ollamaError.value}` : `${base} · 全部 Provider 离线`
  }
  return base
})

function logout(): void {
  auth.logout()
  messageApi.success('已退出登录')
  void router.push({ name: 'login' })
}

/** 模型状态单一来源：文案与色调一一对应，避免徽标颜色与文案不一致。 */
function modelStatus(status: string): { label: string; tone: Tone } {
  switch (status) {
    case 'ok':
      return { label: '在线', tone: 'emerald' }
    case 'down':
      return { label: 'Provider 离线', tone: 'rose' }
    case 'registered':
      return { label: '未检测', tone: 'slate' }
    default:
      return { label: status, tone: 'slate' }
  }
}

/** lifecycle Provider：ollama / llamacpp（云端无 load/unload）。 */
function isLifecycleProvider(model: { details: Record<string, unknown> }): boolean {
  const t = String(model.details.provider_type ?? '')
  return t === 'ollama' || t === 'llamacpp'
}

function slotLabel(slot: string | null): { label: string; tone: Tone } {
  if (slot === 'exclusive') return { label: '互斥槽', tone: 'amber' }
  if (slot === 'resident') return { label: '常驻槽', tone: 'sky' }
  return { label: '-', tone: 'slate' }
}

const dependencyLabels: Record<string, string> = {
  ollama: 'Ollama',
  ollama_embed: 'Ollama（向量）',
  sqlite: 'SQLite',
  searxng: 'SearXNG',
}

function dependencyState(state: string): { label: string; tone: Tone } {
  return state === 'ok' ? { label: '正常', tone: 'emerald' } : { label: '异常', tone: 'rose' }
}

function overallStatus(status: string): { label: string; tone: Tone } {
  return status === 'ok' ? { label: '正常', tone: 'emerald' } : { label: '降级', tone: 'amber' }
}

// 加载/卸载互斥：单 Worker 串行，一次只允许一个操作，同时提供单按钮 loading 态
const pendingAction = ref<{ ident: string; action: 'load' | 'unload' } | null>(null)

function modelIdent(model: { name: string; profile_key: string | null }): string {
  return model.profile_key ?? model.name
}

function isPending(ident: string, action: 'load' | 'unload'): boolean {
  return pendingAction.value?.ident === ident && pendingAction.value?.action === action
}

function isBusy(): boolean {
  return pendingAction.value !== null
}

async function handleLoad(model: { name: string; profile_key: string | null }): Promise<void> {
  const ident = modelIdent(model)
  if (pendingAction.value) return
  pendingAction.value = { ident, action: 'load' }
  try {
    await loadMutation.mutateAsync(ident)
    messageApi.success(`已加载 ${model.name}`)
    await modelsQuery.refetch()
  } catch (err) {
    messageApi.error(describeError(err))
  } finally {
    pendingAction.value = null
  }
}

async function handleUnload(model: { name: string; profile_key: string | null }): Promise<void> {
  const ident = modelIdent(model)
  if (pendingAction.value) return
  pendingAction.value = { ident, action: 'unload' }
  try {
    await unloadMutation.mutateAsync(ident)
    messageApi.success(`已卸载 ${model.name}`)
    await modelsQuery.refetch()
  } catch (err) {
    messageApi.error(describeError(err))
  } finally {
    pendingAction.value = null
  }
}
</script>

<template>
  <SettingsLayout :sections="sections">
    <!-- 账号 -->
    <SettingsSection id="account" title="账号" description="当前登录身份与安全操作">
      <div class="flex items-center gap-3 px-4 py-3">
        <div
          class="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-slate-900 text-sm font-semibold text-white"
        >
          {{ (auth.username || 'A').slice(0, 1).toUpperCase() }}
        </div>
        <div class="min-w-0 flex-1">
          <p class="text-sm font-medium text-slate-900">{{ auth.username || '未登录' }}</p>
          <p class="text-xs text-slate-400">管理员 · 单机部署</p>
        </div>
        <NButton size="small" secondary @click="logout">
          <template #icon>
            <AppIcon name="logout" :size="14" />
          </template>
          退出登录
        </NButton>
      </div>
    </SettingsSection>

    <ApiKeysPanel />
    <WebhooksPanel />

    <!-- 模型接入（P6）：提供商 → 注册表 → 角色锚点 -->
    <ProviderPanel />
    <ModelRegistryPanel />
    <AnchorBindingPanel />

    <!-- 已注册模型 -->
    <SettingsSection id="models" title="已注册模型" :description="modelsDescription">
      <template #actions>
        <StatusBadge
          :label="ollamaReachable ? 'Provider 在线' : 'Provider 离线'"
          :tone="ollamaReachable ? 'emerald' : 'rose'"
          dot
        />
        <NButton
          size="small"
          quaternary
          :loading="modelsQuery.isFetching.value"
          @click="modelsQuery.refetch()"
        >
          <template #icon>
            <AppIcon name="refresh" :size="14" />
          </template>
          刷新
        </NButton>
      </template>

      <div v-if="modelsQuery.isPending.value" class="divide-y divide-slate-100">
        <div v-for="index in 4" :key="index" class="h-14 animate-pulse bg-slate-50" />
      </div>

      <div
        v-else-if="modelsQuery.error.value"
        class="px-4 py-3 text-xs text-rose-600"
      >
        {{ describeError(modelsQuery.error.value) }}
      </div>

      <p
        v-else-if="!allGroups.length"
        class="px-4 py-8 text-center text-xs text-slate-400"
      >
        暂无模型
      </p>

      <div v-else>
        <div v-for="[group, list] in allGroups" :key="group">
          <div class="border-b border-slate-100 bg-slate-50/60 px-4 py-2">
            <span class="text-[11px] font-medium uppercase tracking-wide text-slate-400">
              {{ groupLabels[group] ?? group }}
            </span>
            <span class="ml-1.5 text-slate-300">· {{ list.length }}</span>
          </div>
          <div class="divide-y divide-slate-100">
            <div
              v-for="model in list"
              :key="model.profile_key ?? model.name"
              class="flex items-center gap-3 px-4 py-3"
            >
              <div class="min-w-0 flex-1">
                <div class="flex items-center gap-1.5">
                  <p class="truncate text-sm font-medium text-slate-800" :title="model.name">
                    {{ model.name }}
                  </p>
                  <span
                    v-if="model.registered"
                    class="shrink-0 rounded border border-sky-200 bg-sky-50 px-1 text-[9px] text-sky-600"
                    title="已注册调度配置"
                  >已注册</span>
                  <span
                    v-else
                    class="shrink-0 rounded border border-slate-200 bg-slate-50 px-1 text-[9px] text-slate-400"
                    title="未注册调度配置，仅展示"
                  >未注册</span>
                </div>
                <div class="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-slate-400">
                  <span>量化 {{ model.quant || '-' }}</span>
                  <span>上下文 {{ model.context || '-' }}</span>
                  <span>{{ model.params_b ? model.params_b + 'B' : '-' }}</span>
                  <span v-if="model.registered">keep_alive {{ model.keep_alive }}</span>
                  <span
                    v-if="model.slot !== null && model.slot !== undefined"
                    class="shrink-0 rounded px-1 py-0.5 text-[9px] font-medium"
                    :class="model.slot === 'exclusive' ? 'bg-amber-50 text-amber-600' : 'bg-sky-50 text-sky-600'"
                    :title="model.slot === 'exclusive'
                      ? `互斥槽（全局容量 ${model.slot_capacity ?? '-'}，LRU 自动踢除）`
                      : '常驻槽（加载后常驻显存）'"
                  >{{ slotLabel(model.slot).label }}</span>
                </div>
              </div>

              <div class="flex shrink-0 items-center gap-2">
                <!-- 加载状态点：仅 lifecycle Provider 有意义 -->
                <span
                  v-if="isLifecycleProvider(model)"
                  class="inline-flex items-center gap-1 text-[10px]"
                >
                  <span
                    class="inline-block h-1.5 w-1.5 rounded-full"
                    :class="model.loaded ? 'bg-emerald-500' : 'bg-slate-300'"
                    :title="model.loaded ? '已加载到显存' : '未加载'"
                  />
                  <span :class="model.loaded ? 'text-emerald-600' : 'text-slate-400'">
                    {{ model.loaded ? '已加载' : '未加载' }}
                  </span>
                </span>
                <StatusBadge
                  :label="modelStatus(model.status).label"
                  :tone="modelStatus(model.status).tone"
                  dot
                />
                <NButton
                  v-if="isLifecycleProvider(model) && ollamaReachable"
                  size="small"
                  secondary
                  :loading="isPending(modelIdent(model), 'unload')"
                  :disabled="isBusy() && !isPending(modelIdent(model), 'unload')"
                  @click="handleUnload(model)"
                >
                  卸载
                </NButton>
                <NButton
                  v-if="isLifecycleProvider(model) && ollamaReachable"
                  size="small"
                  type="primary"
                  :loading="isPending(modelIdent(model), 'load')"
                  :disabled="isBusy() && !isPending(modelIdent(model), 'load')"
                  @click="handleLoad(model)"
                >
                  加载到内存
                </NButton>
                <span
                  v-if="!ollamaReachable"
                  class="text-[11px] text-rose-500"
                >
                  无法执行加载 / 卸载
                </span>
                <span
                  v-else-if="!isLifecycleProvider(model)"
                  class="text-[11px] text-slate-400"
                >
                  常驻模型
                </span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </SettingsSection>

    <!-- 系统健康 -->
    <SettingsSection id="health" title="系统健康" description="依赖连通性与进程运行状态">
      <template #actions>
        <span v-if="health" class="text-xs text-slate-400">v{{ health.version }}</span>
      </template>

      <div v-if="healthError" class="px-4 py-3 text-xs text-rose-600">{{ healthError }}</div>
      <div v-else-if="healthQuery.isPending.value" class="px-4 py-3 text-xs text-slate-400">
        检测中…
      </div>
      <div v-else-if="health" class="divide-y divide-slate-100">
        <SettingRow
          v-for="[name, state] in Object.entries(health.dependencies)"
          :key="name"
          :title="dependencyLabels[name] ?? name"
          :description="name"
        >
          <StatusBadge
            :label="dependencyState(state).label"
            :tone="dependencyState(state).tone"
            dot
          />
        </SettingRow>
        <div class="flex items-center justify-between px-4 py-3">
          <span class="text-xs text-slate-400">整体状态</span>
          <span class="flex items-center gap-3">
            <StatusBadge
              :label="overallStatus(health.status).label"
              :tone="overallStatus(health.status).tone"
              dot
            />
            <span class="text-xs text-slate-400">运行 {{ formatUptime(health.uptime_s) }}</span>
          </span>
        </div>
      </div>
    </SettingsSection>

    <!-- 检索与任务配置（可编辑） -->
    <SettingsSection
      id="config"
      title="检索与采样"
      description="运行时可动态生效 · 预算配置与 gateway/queue 静态项仍需修改 backend/config/*.properties"
    >
      <SettingsRuntimePanel />
    </SettingsSection>
  </SettingsLayout>
</template>
