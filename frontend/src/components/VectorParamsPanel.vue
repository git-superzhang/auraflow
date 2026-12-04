<script setup lang="ts">
/**
 * 参数配置页：渲染 vector.properties 全部键，支持全局 / task 覆盖、默认值来源与影响面提示。
 * 依赖：vectorApi（/api/vector/params*、/admin/reset-threshold）。
 * 关系：VectorLayerPanel 的「参数配置」二级 tab；控件由后端 meta 驱动，不硬编码键清单。
 */
import { computed, onMounted, reactive, ref, watch } from 'vue'

import { describeError } from '@/api/client'
import { vectorApi, type ParamItem, type TaskInfo } from '@/api/queries/vector'

const props = defineProps<{ tasks: TaskInfo[] }>()
const emit = defineEmits<{ refresh: [] }>()

const rows = ref<ParamItem[]>([])
const task = ref('')
const error = ref('')
const notice = ref('')
const history = ref<Array<{ at: string; key: string; from: string; to: string }>>([])
const values = reactive<Record<string, string | number | boolean>>({})
const importText = ref('')
const busy = ref(false)
const showImport = ref(false)

const groups = computed(() => {
  const map = new Map<string, ParamItem[]>()
  for (const row of rows.value) {
    const bucket = map.get(row.group) ?? []
    bucket.push(row)
    map.set(row.group, bucket)
  }
  return [...map.entries()]
})

const sourceLabel: Record<string, string> = {
  default: '全局默认',
  global: '全局覆盖',
  task: '本 task 已覆盖',
}

// 当前作用域下的覆盖数量：task 模式看 task 覆盖，全局模式看全局覆盖
const overrideCount = computed(() =>
  rows.value.filter((row) => row.source === (task.value ? 'task' : 'global')).length,
)

async function run(action: () => Promise<void>): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    busy.value = false
  }
}

async function load(): Promise<void> {
  await run(async () => {
    rows.value = await vectorApi.getParams(task.value || undefined)
    for (const row of rows.value) values[row.key] = row.value
  })
}

async function save(row: ParamItem, raw: unknown): Promise<void> {
  const next = typeof raw === 'boolean' ? raw : String(raw)
  if (String(next) === String(values[row.key])) return
  if (['vector.sim_th_default', 'vector.gap_th_default', 'vector.conf_high'].includes(row.key)) {
    const ok = window.confirm('该参数将影响现有样本的命中判定，是否立即重算阈值？【确定=立即重算，取消=下次自动】')
    if (ok) await run(async () => void (await vectorApi.resetThreshold(task.value || undefined)))
  }
  const before = String(values[row.key])
  await run(async () => {
    const updated = await vectorApi.putParams({ [row.key]: next }, task.value || undefined)
    rows.value = updated
    for (const item of updated) values[item.key] = item.value
    history.value.unshift({ at: new Date().toLocaleString(), key: row.key, from: before, to: String(next) })
    notice.value = `${row.label} 已保存`
  })
  emit('refresh')
}

async function rollback(item: { at: string; key: string; from: string; to: string }): Promise<void> {
  await run(async () => {
    rows.value = await vectorApi.putParams({ [item.key]: item.from }, task.value || undefined)
    for (const row of rows.value) values[row.key] = row.value
    notice.value = `${item.key} 已回滚`
  })
}

async function resetGroup(group: ParamItem[]): Promise<void> {
  if (!window.confirm(`恢复「${group[0]?.group}」全部默认值？`)) return
  // 清除覆盖（含只读参数的残留覆盖），比写默认值更彻底
  const keys = group.map((row) => row.key)
  await run(async () => {
    rows.value = await vectorApi.clearParams(keys, task.value || undefined)
    for (const item of rows.value) values[item.key] = item.value
    notice.value = '本组已恢复默认'
  })
}

async function resetTaskThreshold(): Promise<void> {
  if (!task.value) return
  if (!window.confirm(`重置 ${task.value} 的阈值与滑窗为全局默认？`)) return
  await run(async () => {
    await vectorApi.resetThreshold(task.value)
    await load()
    notice.value = '已重置为全局默认阈值'
  })
}

function exportJson(): void {
  const data = Object.fromEntries(rows.value.map((row) => [row.key, row.value]))
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = `vector-params-${task.value || 'global'}.json`
  link.click()
  URL.revokeObjectURL(link.href)
}

async function importJson(): Promise<void> {
  try {
    const parsed = JSON.parse(importText.value) as Record<string, string | number | boolean>
    await run(async () => {
      rows.value = await vectorApi.putParams(parsed, task.value || undefined)
      for (const item of rows.value) values[item.key] = item.value
      showImport.value = false
      importText.value = ''
      notice.value = '配置已导入'
    })
  } catch (cause) {
    error.value = describeError(cause)
  }
}

watch(task, () => void load())
onMounted(load)
</script>

<template>
  <section class="space-y-3 pb-16">
    <div class="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3 text-xs">
      <select v-model="task" class="input w-44">
        <option value="">全局参数</option>
        <option v-for="info in props.tasks" :key="info.task" :value="info.task">{{ info.task }} 覆盖</option>
      </select>
      <span class="text-slate-400" title="键集合与 vector.properties 一致，值可被覆盖">
        共 {{ rows.length }} 项 · 已覆盖 {{ overrideCount }} 项（{{ task ? '本 task' : '全局' }}）
      </span>
      <button type="button" class="btn-ghost" :disabled="busy" @click="load">刷新</button>
      <button v-if="task" type="button" class="btn-ghost" :disabled="busy" @click="resetTaskThreshold">重置阈值→全局默认</button>
      <span v-if="notice" class="ml-auto text-emerald-600">{{ notice }}</span>
    </div>

    <p v-if="error" class="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-600">{{ error }}</p>

    <div v-if="busy && !rows.length" class="rounded-xl border border-slate-200 bg-white p-4">
      <div class="animate-pulse space-y-2">
        <div v-for="n in 8" :key="n" class="h-3 rounded bg-slate-100" />
      </div>
    </div>

    <div v-for="[group, groupRows] in groups" :key="group" class="rounded-xl border border-slate-200 bg-white">
      <div class="flex items-center justify-between border-b border-slate-100 px-4 py-2.5">
        <p class="text-xs font-semibold text-slate-600">{{ group }}</p>
        <button type="button" class="text-[11px] text-slate-400 hover:text-slate-600" :disabled="busy" @click="resetGroup(groupRows)">
          恢复本组默认
        </button>
      </div>
      <div class="divide-y divide-slate-50">
        <div v-for="row in groupRows" :key="row.key" class="grid gap-2 px-4 py-3 md:grid-cols-[minmax(0,1.1fr)_minmax(0,1.4fr)_minmax(0,1fr)] md:items-center">
          <div>
            <p class="flex flex-wrap items-center gap-1.5 text-xs font-medium text-slate-700">
              {{ row.label }}
              <span
                class="rounded px-1.5 py-0.5 text-[10px]"
                :class="row.source === 'task' ? 'bg-violet-50 text-violet-600' : row.source === 'global' ? 'bg-sky-50 text-sky-600' : 'bg-slate-100 text-slate-500'"
              >{{ sourceLabel[row.source] ?? row.source }}</span>
              <span v-if="row.deprecated" class="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-600">deprecated</span>
              <span
                v-if="row.advisory"
                class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500"
                title="当前版本不参与决策，仅展示或预留"
              >仅展示</span>
            </p>
            <p class="mt-0.5 text-[11px] text-slate-400">{{ row.description }}</p>
            <p class="mt-0.5 font-mono text-[10px] text-slate-300">{{ row.key }}</p>
          </div>

          <div class="flex items-center gap-2">
            <template v-if="row.kind === 'bool'">
              <input
                type="checkbox"
                :checked="String(values[row.key]) === 'true'"
                :disabled="row.readonly || busy"
                @change="save(row, ($event.target as HTMLInputElement).checked)"
              />
              <span class="text-[11px] text-slate-500">{{ String(values[row.key]) === 'true' ? '开启' : '关闭' }}</span>
            </template>
            <template v-else-if="row.kind === 'int' || row.kind === 'float'">
              <input
                class="input w-24"
                type="number"
                :value="values[row.key]"
                :min="row.minimum ?? undefined"
                :max="row.maximum ?? undefined"
                :step="row.step"
                :disabled="row.readonly || busy"
                @change="save(row, ($event.target as HTMLInputElement).value)"
              />
              <input
                v-if="row.minimum !== null && row.maximum !== null"
                type="range"
                class="flex-1 accent-slate-800"
                :value="Number(values[row.key])"
                :min="row.minimum"
                :max="row.maximum"
                :step="row.step"
                :disabled="row.readonly || busy"
                @change="save(row, ($event.target as HTMLInputElement).value)"
              />
            </template>
            <input
              v-else
              class="input flex-1"
              :value="values[row.key]"
              :disabled="row.readonly || busy"
              @change="save(row, ($event.target as HTMLInputElement).value)"
            />
          </div>

          <div class="text-[11px] text-slate-400">
            <p>默认：{{ row.default || '—' }}</p>
            <p v-if="row.minimum !== null && row.maximum !== null">范围：{{ row.minimum }} ~ {{ row.maximum }}</p>
            <p v-if="row.readonly">只读</p>
          </div>
        </div>
      </div>
    </div>

    <details class="rounded-xl border border-slate-200 bg-white p-4">
      <summary class="cursor-pointer text-xs text-slate-500">变更历史（{{ history.length }}）</summary>
      <div v-for="(item, index) in history" :key="index" class="mt-1 flex flex-wrap gap-2 text-[11px] text-slate-500">
        <span>{{ item.at }}</span><span class="font-mono">{{ item.key }}</span>
        <span>{{ item.from }} → {{ item.to }}</span>
        <button type="button" class="text-sky-600 hover:underline" @click="rollback(item)">回滚</button>
      </div>
      <p v-if="!history.length" class="mt-1 text-[11px] text-slate-400">本次会话暂无变更</p>
    </details>

    <div class="fixed inset-x-0 bottom-0 z-10 border-t border-slate-200 bg-white/95 px-4 py-2 backdrop-blur md:px-8">
      <div class="mx-auto flex max-w-6xl flex-wrap items-center gap-2 text-[11px]">
        <button type="button" class="btn-ghost" @click="exportJson">导出全部配置 JSON</button>
        <button type="button" class="btn-ghost" @click="showImport = !showImport">导入 JSON</button>
        <span class="text-slate-400">失焦即保存 · 覆盖来源标记：{{ task ? '本 task 覆盖 / 全局默认' : '全局覆盖 / 全局默认' }}</span>
      </div>
      <div v-if="showImport" class="mx-auto mt-2 flex max-w-6xl gap-2">
        <textarea v-model="importText" rows="3" class="input flex-1 font-mono" placeholder='{"vector.sim_th_default":"0.85"}' />
        <button type="button" class="btn-primary" :disabled="busy" @click="importJson">导入</button>
      </div>
    </div>
  </section>
</template>
