<script setup lang="ts">
/**
 * 设置项单行布局：左侧标题(14px) + 灰色说明(12px)，右侧控件右对齐垂直居中。
 * 依赖：无；项之间的 1px 分隔线由父容器使用 divide-y 控制。
 */
withDefaults(defineProps<{ title: string; description?: string }>(), { description: '' })
</script>

<template>
  <div class="flex items-center gap-4 px-4 py-3">
    <div class="min-w-0 flex-1">
      <p class="text-sm font-medium text-slate-800">{{ title }}</p>
      <p v-if="description" class="mt-0.5 text-xs text-slate-400">{{ description }}</p>
    </div>
    <div class="flex shrink-0 items-center">
      <slot />
    </div>
  </div>
</template>
