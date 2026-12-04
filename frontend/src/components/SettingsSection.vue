<script setup lang="ts">
/**
 * 设置分区：小标题 + 一句说明 + 圆角描边卡片（浅底、无阴影）。
 * 依赖：无；作为 SettingsLayout 右侧内容区的最小分区单元，id 用于左侧锚点定位。
 */
withDefaults(defineProps<{ id: string; title: string; description?: string }>(), {
  description: '',
})
</script>

<template>
  <section :data-section="id" class="scroll-mt-4">
    <div class="mb-2 flex items-start justify-between gap-3">
      <div class="min-w-0">
        <h2 class="text-sm font-semibold text-slate-900">{{ title }}</h2>
        <p v-if="description" class="mt-0.5 text-xs text-slate-400">{{ description }}</p>
      </div>
      <div v-if="$slots.actions" class="flex shrink-0 items-center gap-2">
        <slot name="actions" />
      </div>
    </div>
    <div class="overflow-hidden rounded-xl border border-slate-200 bg-white">
      <slot />
    </div>
  </section>
</template>
