<script setup lang="ts">
/**
 * ECharts 轻量封装：只负责初始化、选项更新与容器尺寸自适应。
 * 依赖：echarts（按需自行传入完整 option）。
 * 关系：被 VectorMonitorPanel.vue 使用；不承载任何业务逻辑。
 */
import type { EChartsOption } from 'echarts'
import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import type { EChartsType } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

// 只注册监控页用到的图表与组件，避免打包整个 echarts
echarts.use([LineChart, BarChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer])

const props = withDefaults(defineProps<{ option: EChartsOption; height?: string }>(), {
  height: '16rem',
})

const container = ref<HTMLDivElement | null>(null)
let chart: EChartsType | null = null
let observer: ResizeObserver | null = null

onMounted(() => {
  if (!container.value) return
  const instance = echarts.init(container.value)
  chart = instance
  instance.setOption(props.option)
  observer = new ResizeObserver(() => instance.resize())
  observer.observe(container.value)
})

watch(
  () => props.option,
  (option) => chart?.setOption(option, true),
  { deep: true },
)

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div ref="container" :style="{ height: props.height, width: '100%' }" />
</template>
