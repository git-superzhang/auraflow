<script setup lang="ts">
/** Agent 运行记录面板（P2-D1）：按 agent_id 过滤任务，点击进入任务详情。 */
import { computed } from 'vue'
import { useRouter } from 'vue-router'

import { useTasksQuery } from '@/api/queries/tasks'
import { formatDateTime, shortId, statusLabel, statusTone, tierLabel, toneClass } from '@/utils/format'

const props = defineProps<{ agentId: string }>()
const router = useRouter()

const tasksQuery = useTasksQuery(() => ({ agent_id: props.agentId, limit: 20, offset: 0 }))
const items = computed(() => tasksQuery.data.value?.items ?? [])

function openTask(taskId: string): void {
  void router.push({ name: 'task-detail', params: { taskId } })
}
</script>

<template>
  <div>
    <div class="mb-3 flex items-center justify-between">
      <p class="text-xs text-slate-500">该 Agent 最近 20 个任务（3s 自动刷新）</p>
      <button
        class="text-xs font-medium text-indigo-600 hover:text-indigo-800"
        @click="tasksQuery.refetch()"
      >刷新</button>
    </div>

    <div
      v-if="!items.length"
      class="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center"
    >
      <p class="text-sm font-medium text-slate-700">暂无运行记录</p>
      <p class="mt-1 text-xs text-slate-500">从「任务中心 → 新建任务」启动该 Agent 后即可看到</p>
    </div>

    <div v-else class="overflow-hidden rounded-xl border border-slate-200 bg-white">
      <table class="w-full text-sm">
        <thead class="bg-slate-50 text-left text-[11px] font-medium uppercase tracking-wide text-slate-500">
          <tr>
            <th class="px-4 py-2.5">任务</th>
            <th class="px-4 py-2.5">状态</th>
            <th class="px-4 py-2.5">层级</th>
            <th class="px-4 py-2.5">优先级</th>
            <th class="px-4 py-2.5">创建时间</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          <tr
            v-for="task in items"
            :key="task.task_id"
            class="cursor-pointer transition hover:bg-slate-50"
            @click="openTask(task.task_id)"
          >
            <td class="px-4 py-2.5 font-mono text-[11px] text-indigo-600">{{ shortId(task.task_id, 10) }}</td>
            <td class="px-4 py-2.5">
              <span class="chip border" :class="toneClass(statusTone(task.status))">
                {{ statusLabel(task.status) }}
              </span>
            </td>
            <td class="px-4 py-2.5 text-xs text-slate-600">{{ tierLabel(task.tier) }}</td>
            <td class="px-4 py-2.5 font-mono text-xs text-slate-500">{{ task.priority }}</td>
            <td class="px-4 py-2.5 text-xs text-slate-500">{{ formatDateTime(task.created_at) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
