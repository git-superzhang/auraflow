<script setup lang="ts">
/**
 * 统一的状态徽标：颜色与文案由 tone 单一来源决定，避免散落各处导致不一致。
 * 依赖：@/utils/format 的 toneClass / toneDot；用于模型状态、依赖状态、路由轨迹状态。
 */
import { toneClass, toneDot, type Tone } from '@/utils/format'

withDefaults(
  defineProps<{
    label: string
    tone?: Tone
    /** 是否显示状态圆点，默认不显示 */
    dot?: boolean
  }>(),
  { tone: 'slate', dot: false },
)
</script>

<template>
  <span class="chip shrink-0 whitespace-nowrap border" :class="toneClass(tone)">
    <span v-if="dot" class="h-1.5 w-1.5 rounded-full" :class="toneDot(tone)" />
    {{ label }}
  </span>
</template>
