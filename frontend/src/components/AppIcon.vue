<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(defineProps<{ name: string; size?: number }>(), { size: 20 })

// 轻量线性图标集，避免额外图标依赖
const ICONS: Record<string, string> = {
  chat: 'M4 5h16v11H9l-5 4V5z|M8 9h8|M8 12h5',
  history: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z|M12 7v5l3 2',
  agents: 'M9 3v2M15 3v2M6 8h12v9H6zM9 12h.01M15 12h.01M9 21v-4M15 21v-4',
  tasks: 'M4 6h16M4 12h16M4 18h10|M19 16l2 2 3-3',
  knowledge: 'M4 5a2 2 0 0 1 2-2h12v18H6a2 2 0 0 1-2-2V5z|M8 3v18',
  settings:
    'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z|M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-2.87 1.21V21a2 2 0 1 1-4 0v-.09A1.7 1.7 0 0 0 7.2 19.3a1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.7 1.7 0 0 0 2.84 15H3a2 2 0 1 1 0-4h.09A1.7 1.7 0 0 0 4.64 9.1a1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.7 1.7 0 0 0 9 4.64 1.7 1.7 0 0 0 10 3.09V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1 1.55 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.7 1.7 0 0 0 19.36 9V9a1.7 1.7 0 0 0 1.55 1H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.51 1z',
  send: 'M4 20l16-8L4 4v6l10 2-10 2v6z',
  stop: 'M7 7h10v10H7z',
  plus: 'M12 5v14M5 12h14',
  refresh: 'M20 11a8 8 0 1 0-2.34 5.66|M20 4v7h-7',
  upload: 'M12 16V4|M7 9l5-5 5 5|M5 20h14',
  search: 'M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16z|M21 21l-4.35-4.35',
  logout: 'M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4|M10 17l5-5-5-5|M15 12H3',
  alert: 'M12 9v4|M12 17h.01|M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z',
  check: 'M20 6L9 17l-5-5',
  external: 'M14 3h7v7|M10 14L21 3|M21 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5',
  copy: 'M8 8h12v12H8z|M4 16H2V2h14v2',
  database:
    'M12 8c4.4 0 8-1.3 8-3s-3.6-3-8-3-8 1.3-8 3 3.6 3 8 3z|M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5|M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3',
  sparkles:
    'M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z|M19 17l.7 1.8L21.5 19.5l-1.8.7L19 22l-.7-1.8-1.8-.7 1.8-.7L19 17z',
  monitor: 'M3 4h18v12H3zM8 20h8|M12 16v4|M7 8l4 4|M15 8l-4 4',
  gateway: 'M4 4h16v16H4zM4 12h16|M8 4v16|M16 4v16|M12 4v16',
  workflow: 'M4 4h5v4H4zM15 4h5v4h-5zM4 16h5v4H4zM9 6h6M17.5 8v6a2 2 0 0 1-2 2H9',
}

const paths = computed(() => (ICONS[props.name] ?? ICONS.chat).split('|'))
</script>

<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path v-for="(d, index) in paths" :key="index" :d="d" />
  </svg>
</template>
