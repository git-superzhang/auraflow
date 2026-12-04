<script setup lang="ts">
/**
 * 样本页：筛选、统计、4 类 source、protected、批量剔除。
 * 依赖：vectorApi（/api/vector/samples*）。
 * 关系：VectorLayerPanel 的「样本」二级 tab；不含审批类动作。
 */
import { computed, onMounted, ref } from 'vue'

import { describeError } from '@/api/client'
import { vectorApi, type SampleItem, type TaskInfo } from '@/api/queries/vector'

const props = defineProps<{ tasks: TaskInfo[] }>()

const items = ref<SampleItem[]>([])
const total = ref(0)
const offset = ref(0)
const limit = 50
const task = ref('')
const source = ref('')
const protectedOnly = ref('')
const observing = ref('')
const keyword = ref('')
const selected = ref<string[]>([])
const pattern = ref('')
const error = ref('')
const notice = ref('')
const busy = ref(false)
const sourceLabels: Record<string, string> = {
  generative_override: '兜底改判',
  fallback_confirmed: '兜底一致',
  d1_high: '高置信',
  low_margin: '擦线',
  auto: '自动',
  override: '人工',
}

const page = computed(() => Math.floor(offset.value / limit) + 1)
const pages = computed(() => Math.max(1, Math.ceil(total.value / limit)))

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
    const result = await vectorApi.listSamples({
      task: task.value,
      source: source.value,
      protected: protectedOnly.value === '' ? undefined : protectedOnly.value === 'yes',
      observing: observing.value === '' ? undefined : observing.value === 'yes',
      q: keyword.value,
      limit,
      offset: offset.value,
    })
    items.value = result.items
    total.value = result.total
    selected.value = []
  })
}

async function remove(sample: SampleItem): Promise<void> {
  if (!window.confirm(`永久删除「${sample.text.slice(0, 40)}」？同文本将不再回填。`)) return
  await run(async () => {
    await vectorApi.deleteSample(sample.id)
    await load()
  })
}

async function batchRemove(): Promise<void> {
  if (!task.value) {
    error.value = '批量剔除需要先选择 task'
    return
  }
  if (!pattern.value.trim()) {
    error.value = '请填写匹配模式：精确文本 / 前缀* / *'
    return
  }
  if (!window.confirm(`将永久删除 task=${task.value} 中匹配「${pattern.value}」的样本，是否继续？`)) return
  await run(async () => {
    const result = await vectorApi.tombstoneBatch({ task: task.value, pattern: pattern.value.trim() })
    notice.value = `已剔除 ${result.removed} 条`
    await load()
  })
}

async function batchSelected(): Promise<void> {
  if (!selected.value.length || !window.confirm(`永久删除已选 ${selected.value.length} 条？`)) return
  await run(async () => {
    for (const id of selected.value) await vectorApi.deleteSample(id)
    await load()
  })
}

onMounted(load)
</script>

<template>
  <section class="space-y-3">
    <div class="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3 text-xs">
      <select v-model="task" class="input" @change="offset = 0; load()">
        <option value="">全部 task</option>
        <option v-for="item in props.tasks" :key="item.task" :value="item.task">{{ item.task }}</option>
      </select>
      <select v-model="source" class="input" @change="offset = 0; load()">
        <option value="">全部 source</option>
        <option value="generative_override">兜底改判</option>
        <option value="fallback_confirmed">兜底一致</option>
        <option value="d1_high">高置信</option>
        <option value="low_margin">擦线</option>
      </select>
      <select v-model="protectedOnly" class="input" @change="offset = 0; load()">
        <option value="">保护状态</option>
        <option value="yes">仅 protected</option>
        <option value="no">非 protected</option>
      </select>
      <select v-model="observing" class="input" @change="offset = 0; load()">
        <option value="">观察期</option>
        <option value="yes">观察期内</option>
        <option value="no">已过观察期</option>
      </select>
      <input v-model="keyword" placeholder="搜索文本" class="input flex-1" @keyup.enter="offset = 0; load()" />
      <button type="button" class="btn-ghost" :disabled="busy" @click="offset = 0; load()">查询</button>
    </div>

    <div class="flex flex-wrap items-center gap-2 text-[11px]">
      <span class="rounded bg-slate-100 px-2 py-1 text-slate-600">当前筛选 {{ total }} 条</span>
      <input v-model="pattern" placeholder="批量模式：前缀* 或 *" class="input w-48" />
      <button type="button" class="btn-ghost" :disabled="busy" @click="batchRemove">按模式剔除</button>
      <button type="button" class="rounded-md px-2 py-1 text-rose-500 hover:bg-rose-50" :disabled="busy || !selected.length" @click="batchSelected">
        剔除已选 {{ selected.length || '' }}
      </button>
      <span v-if="notice" class="text-emerald-600">{{ notice }}</span>
    </div>

    <p v-if="error" class="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-600">{{ error }}</p>

    <div class="overflow-x-auto rounded-xl border border-slate-200 bg-white">
      <table class="w-full text-left text-xs">
        <thead class="border-b border-slate-100 text-slate-400">
          <tr>
            <th class="px-3 py-3"><input type="checkbox" :checked="selected.length === items.length && items.length > 0" @change="selected = selected.length === items.length ? [] : items.map((i) => i.id)" /></th>
            <th class="px-3 py-3 font-medium">文本</th>
            <th class="px-3 py-3 font-medium">标签</th>
            <th class="px-3 py-3 font-medium">source</th>
            <th class="px-3 py-3 font-medium">protected</th>
            <th class="px-3 py-3 font-medium">命中</th>
            <th class="px-3 py-3 font-medium">一致率</th>
            <th class="px-3 py-3 font-medium">观察期剩余</th>
            <th class="px-3 py-3 font-medium">权重</th>
            <th class="px-3 py-3 font-medium">最近命中</th>
            <th class="px-3 py-3 font-medium">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="sample in items" :key="sample.id" class="border-b border-slate-50 last:border-0">
            <td class="px-3 py-3"><input v-model="selected" type="checkbox" :value="sample.id" /></td>
            <td class="max-w-[22rem] truncate px-3 py-3 text-slate-600" :title="sample.text">{{ sample.text }}</td>
            <td class="px-3 py-3 text-slate-700">{{ sample.label }}</td>
            <td class="px-3 py-3">
              <span class="rounded bg-sky-50 px-1.5 py-0.5 text-[11px] text-sky-700">{{ sourceLabels[sample.source] ?? sample.source }}</span>
            </td>
            <td class="px-3 py-3">{{ sample.protected ? '🔒 保护' : '—' }}</td>
            <td class="px-3 py-3 text-slate-500">{{ sample.hit_count }}</td>
            <td class="px-3 py-3 text-slate-500">{{ (sample.consistency * 100).toFixed(0) }}%</td>
            <td class="px-3 py-3 text-slate-500">{{ sample.active_days }}d</td>
            <td class="px-3 py-3 text-slate-500">{{ sample.weight.toFixed(1) }}</td>
            <td class="px-3 py-3 text-slate-500">{{ sample.last_hit_at ?? '—' }}</td>
            <td class="px-3 py-3">
              <button type="button" class="text-rose-500 hover:underline" :disabled="busy" @click="remove(sample)">剔除</button>
            </td>
          </tr>
          <tr v-if="busy && !items.length">
            <td colspan="11" class="px-3 py-6">
              <div class="animate-pulse space-y-2">
                <div v-for="n in 5" :key="n" class="h-3 rounded bg-slate-100" />
              </div>
            </td>
          </tr>
          <tr v-else-if="!items.length">
            <td colspan="11" class="px-3 py-10 text-center text-slate-400">当前筛选下暂无样本</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="flex items-center justify-between text-[11px] text-slate-500">
      <span>第 {{ page }} / {{ pages }} 页 · 共 {{ total }} 条</span>
      <div class="flex gap-2">
        <button type="button" class="btn-ghost" :disabled="busy || offset === 0" @click="offset = Math.max(0, offset - limit); load()">上一页</button>
        <button type="button" class="btn-ghost" :disabled="busy || offset + limit >= total" @click="offset += limit; load()">下一页</button>
      </div>
    </div>
  </section>
</template>
