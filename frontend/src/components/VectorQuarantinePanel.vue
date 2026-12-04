<script setup lang="ts">
/**
 * 人工举报页：只处理隔离队列与在用样本查看，不提供任何审批类动作。
 * 依赖：vectorApi（/api/vector/quarantine*）。
 * 关系：VectorLayerPanel 的「人工纠正」二级 tab，实际语义为举报/止血。
 */
import { computed, onMounted, ref } from 'vue'

import { describeError } from '@/api/client'
import { vectorApi, type SampleItem, type TaskInfo } from '@/api/queries/vector'

const props = defineProps<{ tasks: TaskInfo[] }>()

const view = ref<'queue' | 'active'>('queue')
const task = ref('')
const items = ref<SampleItem[]>([])
const error = ref('')
const notice = ref('')
const busy = ref(false)
const labels = computed(() => {
  const names = new Set<string>()
  for (const info of props.tasks) for (const label of info.label_set) names.add(label)
  return [...names]
})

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
    items.value = await vectorApi.listQuarantine({ task: task.value })
    notice.value = ''
  })
}

async function restore(sample: SampleItem, label?: string): Promise<void> {
  await run(async () => {
    await vectorApi.restoreQuarantine(sample.id, label)
    await load()
  })
}

async function restoreAllSuggested(): Promise<void> {
  if (!window.confirm(`将 ${items.value.length} 条隔离样本恢复为建议标签，是否继续？`)) return
  await run(async () => {
    for (const sample of items.value) {
      await vectorApi.restoreQuarantine(sample.id, sample.suggested_label ?? undefined)
    }
    await load()
  })
}

async function remove(sample: SampleItem): Promise<void> {
  if (!window.confirm('永久删除该样本？同文本不再回填。')) return
  await run(async () => {
    await vectorApi.tombstoneQuarantine(sample.id)
    await load()
  })
}

async function removeAll(): Promise<void> {
  if (!items.value.length || !window.confirm(`永久删除全部 ${items.value.length} 条隔离样本？`)) return
  await run(async () => {
    for (const sample of items.value) await vectorApi.tombstoneQuarantine(sample.id)
    await load()
  })
}

async function blacklist(sample: SampleItem): Promise<void> {
  await run(async () => {
    await vectorApi.blacklistQuarantine(sample.id)
    notice.value = '已加入黑名单，秒级止血'
  })
}

onMounted(load)
</script>

<template>
  <section class="space-y-3">
    <div class="flex flex-wrap items-center gap-2">
      <button type="button" class="rounded-lg px-3 py-1.5 text-xs" :class="view === 'queue' ? 'bg-slate-900 text-white' : 'text-slate-500 hover:bg-slate-100'" @click="view = 'queue'">
        隔离队列 ({{ items.length }})
      </button>
      <button type="button" class="rounded-lg px-3 py-1.5 text-xs" :class="view === 'active' ? 'bg-slate-900 text-white' : 'text-slate-500 hover:bg-slate-100'" @click="view = 'active'">
        在用样本
      </button>
      <select v-model="task" class="input ml-auto w-40" @change="load">
        <option value="">全部 task</option>
        <option v-for="info in props.tasks" :key="info.task" :value="info.task">{{ info.task }}</option>
      </select>
    </div>

    <p v-if="error" class="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-600">{{ error }}</p>
    <p v-if="notice" class="rounded-lg bg-emerald-50 px-3 py-2 text-xs text-emerald-700">{{ notice }}</p>

    <div v-if="view === 'active'" class="rounded-xl border border-slate-200 bg-white p-8 text-center text-xs text-slate-400">
      在用样本请在「样本」页查看与筛选，本页只保留举报与止血入口。
    </div>

    <template v-else>
      <div class="flex flex-wrap items-center gap-2 text-[11px]">
        <button type="button" class="btn-ghost" :disabled="busy || !items.length" @click="restoreAllSuggested">全部恢复为建议标签</button>
        <button type="button" class="rounded-md px-2 py-1 text-rose-500 hover:bg-rose-50" :disabled="busy || !items.length" @click="removeAll">全部删除</button>
      </div>

      <div class="overflow-x-auto rounded-xl border border-slate-200 bg-white">
        <table class="w-full text-left text-xs">
          <thead class="border-b border-slate-100 text-slate-400">
            <tr>
              <th class="px-3 py-3 font-medium">文本</th>
              <th class="px-3 py-3 font-medium">原标签</th>
              <th class="px-3 py-3 font-medium">建议标签</th>
              <th class="px-3 py-3 font-medium">隔离原因</th>
              <th class="px-3 py-3 font-medium">命中</th>
              <th class="px-3 py-3 font-medium">隔离时间</th>
              <th class="px-3 py-3 font-medium">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="sample in items" :key="sample.id" class="border-b border-slate-50 last:border-0">
              <td class="max-w-[20rem] truncate px-3 py-3 text-slate-600" :title="sample.text">{{ sample.text }}</td>
              <td class="px-3 py-3 text-slate-700">{{ sample.label }}</td>
              <td class="px-3 py-3">
                <select class="input" :value="sample.suggested_label ?? ''" @change="restore(sample, ($event.target as HTMLSelectElement).value || undefined)">
                  <option value="">改标签…</option>
                  <option v-for="label in labels" :key="label" :value="label">{{ label }}</option>
                </select>
              </td>
              <td class="px-3 py-3 text-amber-600">{{ sample.quarantine_reason ?? '—' }}</td>
              <td class="px-3 py-3 text-slate-500">{{ sample.hit_count }}</td>
              <td class="px-3 py-3 text-slate-500">{{ sample.quarantined_at ?? '—' }}</td>
              <td class="px-3 py-3">
                <div class="flex flex-wrap gap-1.5">
                  <button type="button" class="btn-ghost" :disabled="busy" @click="restore(sample)">恢复原标签</button>
                  <button type="button" class="rounded-md px-2 py-1 text-rose-500 hover:bg-rose-50" :disabled="busy" @click="remove(sample)">删除</button>
                  <button type="button" class="rounded-md px-2 py-1 text-amber-600 hover:bg-amber-50" :disabled="busy" @click="blacklist(sample)">加入黑名单</button>
                </div>
              </td>
            </tr>
            <tr v-if="!items.length">
              <td colspan="7" class="px-3 py-12 text-center text-slate-400">暂无隔离样本，无需处理</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </section>
</template>
