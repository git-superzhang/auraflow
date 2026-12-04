<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'

import AppIcon from '@/components/AppIcon.vue'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const navGroups = [
  {
    label: '通用对话',
    items: [{ name: 'chat', label: '通用对话', icon: 'chat' }],
  },
  {
    label: 'Agent 运行',
    items: [
      { name: 'agents', label: 'Agent 中心', icon: 'agents' },
      { name: 'tasks', label: '任务中心', icon: 'tasks' },
      { name: 'workflows', label: '编排', icon: 'workflow' },
    ],
  },
  {
    label: '知识与资产',
    items: [
      { name: 'knowledge', label: '知识库', icon: 'knowledge' },
      { name: 'prompt-lab', label: 'Prompt 资产', icon: 'sparkles' },
    ],
  },
  {
    label: '系统',
    items: [
      { name: 'monitor', label: '控制台', icon: 'monitor' },
      { name: 'gateway', label: '模型网关', icon: 'gateway' },
      { name: 'schedules', label: '调度中心', icon: 'history' },
      { name: 'router-config', label: '路由配置', icon: 'database' },
      { name: 'settings', label: '系统设置', icon: 'settings' },
    ],
  },
]

/** 移动端底部导航：拍平所有分组为扁平列表。 */
const mobileNavItems = computed(() => navGroups.flatMap((g) => g.items))

/** 详情页（如 /tasks/{id}）通过 meta.nav 复用列表页高亮。 */
function isActive(name: string): boolean {
  return route.name === name || route.meta.nav === name
}

const title = computed(() => (route.meta.title as string | undefined) ?? 'AuraFlow')
const subtitle = computed(() => (route.meta.subtitle as string | undefined) ?? '')

function logout(): void {
  auth.logout()
  void router.push({ name: 'login' })
}
</script>

<template>
  <div class="flex h-screen overflow-hidden bg-slate-50">
    <aside class="hidden w-60 shrink-0 flex-col bg-ink-950 text-slate-300 md:flex">
      <div class="flex items-center gap-2.5 px-5 py-5">
        <div
          class="flex h-9 w-9 items-center justify-center rounded-lg bg-gradient-to-br from-indigo-500 to-violet-500 text-sm font-bold text-white"
        >
          AF
        </div>
        <div class="leading-tight">
          <p class="text-sm font-semibold text-white">AuraFlow</p>
          <p class="text-[10px] uppercase tracking-[0.14em] text-slate-500">Local Workspace</p>
        </div>
      </div>

      <nav class="mt-2 flex flex-1 flex-col gap-4 overflow-y-auto px-3 pb-2">
        <div v-for="group in navGroups" :key="group.label" class="flex flex-col gap-1">
          <p
            v-if="group.items.length > 1"
            class="px-3 text-[10px] font-semibold uppercase tracking-[0.12em] text-slate-500"
          >
            {{ group.label }}
          </p>
          <RouterLink
            v-for="item in group.items"
            :key="item.name"
            :to="{ name: item.name }"
            class="group flex items-center gap-3 rounded-lg px-3 py-2 text-sm transition"
            :class="
              isActive(item.name)
                ? 'bg-white/10 text-white shadow-inner'
                : 'text-slate-400 hover:bg-white/5 hover:text-slate-200'
            "
          >
            <AppIcon :name="item.icon" :size="18" />
            <span class="font-medium">{{ item.label }}</span>
            <span
              v-if="isActive(item.name)"
              class="ml-auto h-1.5 w-1.5 rounded-full bg-indigo-400"
            />
          </RouterLink>
        </div>
      </nav>

      <div class="mt-3 border-t border-white/10 p-3">
        <div class="flex items-center gap-2.5 rounded-lg px-2 py-2">
          <div
            class="flex h-8 w-8 items-center justify-center rounded-full bg-white/10 text-xs font-semibold text-white"
          >
            {{ (auth.username || 'A').slice(0, 1).toUpperCase() }}
          </div>
          <div class="min-w-0 flex-1 leading-tight">
            <p class="truncate text-xs font-medium text-slate-200">
              {{ auth.username || '未登录' }}
            </p>
            <p class="text-[10px] text-slate-500">单机 · 本地优先</p>
          </div>
          <button
            class="rounded-md p-1.5 text-slate-400 transition hover:bg-white/10 hover:text-white"
            title="退出登录"
            type="button"
            @click="logout"
          >
            <AppIcon name="logout" :size="16" />
          </button>
        </div>
      </div>
    </aside>

    <div class="flex min-w-0 flex-1 flex-col">
      <header
        class="flex h-16 shrink-0 items-center justify-between border-b border-slate-200 bg-white/90 px-4 backdrop-blur md:px-8"
      >
        <div class="flex min-w-0 items-center gap-3">
          <div
            class="flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-br from-indigo-500 to-violet-500 text-[10px] font-bold text-white md:hidden"
          >
            AF
          </div>
          <div class="min-w-0">
            <h1 class="truncate text-base font-semibold text-slate-900">{{ title }}</h1>
            <p class="hidden truncate text-xs text-slate-500 sm:block">{{ subtitle }}</p>
          </div>
        </div>
        <div class="flex items-center gap-3">
          <span class="chip bg-emerald-50 text-emerald-700">
            <span class="h-1.5 w-1.5 rounded-full bg-emerald-500" />
            本地优先
          </span>
          <div
            class="flex h-8 w-8 items-center justify-center rounded-full bg-slate-900 text-xs font-semibold text-white"
            :title="auth.username"
          >
            {{ (auth.username || 'A').slice(0, 1).toUpperCase() }}
          </div>
        </div>
      </header>

      <nav class="flex shrink-0 gap-1 overflow-x-auto border-b border-slate-200 bg-white px-3 py-2 md:hidden">
        <RouterLink
          v-for="item in mobileNavItems"
          :key="item.name"
          :to="{ name: item.name }"
          class="chip shrink-0 border"
          :class="
            isActive(item.name)
              ? 'border-indigo-200 bg-indigo-50 text-indigo-700'
              : 'border-transparent text-slate-500'
          "
        >
          <AppIcon :name="item.icon" :size="14" />
          {{ item.label }}
        </RouterLink>
      </nav>

      <main class="min-h-0 flex-1 overflow-hidden">
        <RouterView />
      </main>
    </div>
  </div>
</template>
