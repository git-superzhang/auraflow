<script setup lang="ts">
/**
 * 设置页整体布局：左侧竖向目录(约 180px) + 右侧独立滚动内容区。
 * 依赖：无；通过 data-section 锚点实现跳转与滚动监听高亮。
 */
import { onBeforeUnmount, onMounted, ref } from 'vue'

export interface SettingsSectionItem {
  id: string
  label: string
}

const props = defineProps<{ sections: SettingsSectionItem[] }>()

const contentRef = ref<HTMLElement | null>(null)
const active = ref(props.sections[0]?.id ?? '')

// 点击锚点后平滑滚动期间锁住高亮，避免 scroll 监听把选中项改回上一节
let lockUntil = 0

function scrollTo(id: string): void {
  const container = contentRef.value
  const el = container?.querySelector<HTMLElement>(`[data-section="${id}"]`)
  if (!container || !el) return
  const top =
    el.getBoundingClientRect().top - container.getBoundingClientRect().top + container.scrollTop
  const max = Math.max(0, container.scrollHeight - container.clientHeight)
  active.value = id
  lockUntil = Date.now() + 700
  container.scrollTo({ top: Math.min(Math.max(top - 16, 0), max), behavior: 'smooth' })
}

function onScroll(): void {
  const container = contentRef.value
  if (!container) return
  if (Date.now() < lockUntil) return
  const boundary = container.getBoundingClientRect().top + 32
  let current = props.sections[0]?.id ?? ''
  for (const section of props.sections) {
    const el = container.querySelector(`[data-section="${section.id}"]`)
    if (el && el.getBoundingClientRect().top <= boundary) current = section.id
  }
  // 末尾区块可能永远顶不到 boundary（内容不够高），滚到底时直接判定为最后一节
  const atBottom =
    container.scrollTop > 0 &&
    container.scrollTop + container.clientHeight >= container.scrollHeight - 2
  if (atBottom) {
    const last = props.sections[props.sections.length - 1]
    if (last) current = last.id
  }
  active.value = current
}

onMounted(() => contentRef.value?.addEventListener('scroll', onScroll, { passive: true }))
onBeforeUnmount(() => contentRef.value?.removeEventListener('scroll', onScroll))
</script>

<template>
  <div class="flex h-full min-h-0">
    <aside class="w-[180px] shrink-0 overflow-y-auto border-r border-slate-200 bg-white py-4">
      <nav class="flex flex-col gap-0.5 px-2">
        <a
          v-for="section in sections"
          :key="section.id"
          :href="`#${section.id}`"
          class="rounded-md px-3 py-2 text-xs font-medium transition"
          :class="
            active === section.id
              ? 'bg-slate-100 text-slate-900'
              : 'text-slate-500 hover:bg-slate-50 hover:text-slate-700'
          "
          @click.prevent="scrollTo(section.id)"
        >
          {{ section.label }}
        </a>
      </nav>
    </aside>

    <div ref="contentRef" class="min-w-0 flex-1 overflow-y-auto">
      <div class="mx-auto w-full max-w-4xl space-y-8 px-6 py-6">
        <slot />
      </div>
    </div>
  </div>
</template>
