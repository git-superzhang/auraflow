<script setup lang="ts">
/**
 * 路由质量监控：命中率 / 纠错率 / P50·P95 / 分层流向趋势，30s 轮询。
 * 依赖：/api/vector/metrics、EChart（echarts）与 TaskInfo。
 * 关系：作为 VectorLayerPanel 的「监控」tab；只读聚合，不产生业务写入。
 */
import type { EChartsOption } from 'echarts'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { describeError } from '@/api/client'
import { vectorApi, type RouteMetrics, type TaskInfo } from '@/api/queries/vector'
import AppIcon from '@/components/AppIcon.vue'
import EChart from '@/components/EChart.vue'

const props = defineProps<{ tasks: TaskInfo[] }>()

type RangeKey = '24h' | '7d' | '30d'
const ranges: { key: RangeKey; label: string }[] = [
  { key: '24h', label: '近 24 小时' },
  { key: '7d', label: '近 7 天' },
  { key: '30d', label: '近 30 天' },
]

const STAGES = [
  { key: 'blacklist', label: '黑名单', color: '#94a3b8' },
  { key: 'vector', label: '向量层', color: '#0ea5e9' },
  { key: 'decision', label: '决策模型', color: '#8b5cf6' },
  { key: 'generative', label: '兜底复核', color: '#f59e0b' },
] as const

const range = ref<RangeKey>('24h')
const task = ref('')
const data = ref<RouteMetrics | null>(null)
const loading = ref(false)
const error = ref('')
let timer: number | undefined

async function load(): Promise<void> {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    data.value = await vectorApi.metrics({ range: range.value, task: task.value || undefined })
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    loading.value = false
  }
}

watch([range, task], () => void load())
onMounted(() => {
  void load()
  timer = window.setInterval(() => void load(), 30_000)
})
onBeforeUnmount(() => {
  if (timer !== undefined) window.clearInterval(timer)
})

const buckets = computed(() => data.value?.buckets ?? [])
const bucketUnit = computed(() => data.value?.bucket ?? '1h')

const labels = computed(() =>
  buckets.value.map((bucket) =>
    bucketUnit.value === '1d'
      ? bucket.ts.slice(5, 10).replace('-', '/')
      : bucket.ts.slice(11, 16),
  ),
)

const hitRates = computed(() =>
  buckets.value.map((bucket) =>
    bucket.total ? Number(((bucket.hit / bucket.total) * 100).toFixed(1)) : 0,
  ),
)

function fmtDelta(
  diff: number,
  unit: string,
  higherIsBetter: boolean,
): { text: string; tone: 'good' | 'bad' | 'flat' } {
  if (Math.abs(diff) < 1e-9) return { text: `0${unit}`, tone: 'flat' }
  const good = higherIsBetter ? diff > 0 : diff < 0
  return {
    text: `${diff > 0 ? '+' : ''}${diff.toFixed(1)}${unit}`,
    tone: good ? 'good' : 'bad',
  }
}

const cards = computed(() => {
  const current = data.value?.overview
  const previous = data.value?.previous
  if (!current || !previous) return []
  const pct = (value: number) => `${(value * 100).toFixed(1)}%`
  return [
    {
      label: '向量层命中率',
      value: pct(current.hit_rate),
      hint: `上一周期 ${pct(previous.hit_rate)}`,
      delta: fmtDelta(
        Number(((current.hit_rate - previous.hit_rate) * 100).toFixed(1)),
        'pp',
        true,
      ),
      risk: current.total > 0 && current.hit_rate === 0,
    },
    {
      label: '纠错率',
      value: pct(current.misroute_rate),
      hint: `上一周期 ${pct(previous.misroute_rate)}`,
      delta: fmtDelta(
        Number(((current.misroute_rate - previous.misroute_rate) * 100).toFixed(1)),
        'pp',
        false,
      ),
      risk: current.misroute_rate > 0.1,
    },
    {
      label: '路由 P95',
      value: `${current.p95_ms}ms`,
      hint: `P50 ${current.p50_ms}ms · 上一周期 ${previous.p95_ms}ms`,
      delta: fmtDelta(current.p95_ms - previous.p95_ms, 'ms', false),
      risk: current.p95_ms > 1500,
    },
    {
      label: '路由总数',
      value: String(current.total),
      hint: `上一周期 ${previous.total} · 回写 ${current.writeback}`,
      delta: fmtDelta(current.total - previous.total, '', true),
      risk: false,
    },
  ]
})

const hitRateOption = computed<EChartsOption>(() => ({
  grid: { left: 44, right: 16, top: 24, bottom: 28 },
  tooltip: { trigger: 'axis', valueFormatter: (value) => `${Number(value).toFixed(1)}%` },
  xAxis: {
    type: 'category',
    data: labels.value,
    axisLabel: { fontSize: 10, color: '#94a3b8' },
    axisLine: { lineStyle: { color: '#e2e8f0' } },
  },
  yAxis: {
    type: 'value',
    max: 100,
    axisLabel: { formatter: '{value}%', fontSize: 10, color: '#94a3b8' },
    splitLine: { lineStyle: { color: '#f1f5f9' } },
  },
  series: [
    {
      name: '命中率',
      type: 'line',
      smooth: true,
      symbolSize: 4,
      data: hitRates.value,
      itemStyle: { color: '#0ea5e9' },
      areaStyle: { color: 'rgba(14, 165, 233, 0.12)' },
    },
  ],
}))

const latencyOption = computed<EChartsOption>(() => ({
  grid: { left: 48, right: 16, top: 28, bottom: 28 },
  tooltip: { trigger: 'axis', valueFormatter: (value) => `${Number(value)}ms` },
  legend: { top: 0, right: 0, itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 10 } },
  xAxis: {
    type: 'category',
    data: labels.value,
    axisLabel: { fontSize: 10, color: '#94a3b8' },
    axisLine: { lineStyle: { color: '#e2e8f0' } },
  },
  yAxis: {
    type: 'value',
    axisLabel: { formatter: '{value}ms', fontSize: 10, color: '#94a3b8' },
    splitLine: { lineStyle: { color: '#f1f5f9' } },
  },
  series: [
    {
      name: 'P50',
      type: 'line',
      smooth: true,
      symbolSize: 4,
      data: buckets.value.map((bucket) => bucket.p50_ms),
      itemStyle: { color: '#10b981' },
    },
    {
      name: 'P95',
      type: 'line',
      smooth: true,
      symbolSize: 4,
      data: buckets.value.map((bucket) => bucket.p95_ms),
      itemStyle: { color: '#f43f5e' },
    },
  ],
}))

const flowOption = computed<EChartsOption>(() => ({
  grid: { left: 44, right: 16, top: 32, bottom: 28 },
  tooltip: { trigger: 'axis', valueFormatter: (value) => `${Number(value).toFixed(1)}%` },
  legend: { top: 0, right: 0, itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 10 } },
  xAxis: {
    type: 'category',
    data: labels.value,
    axisLabel: { fontSize: 10, color: '#94a3b8' },
    axisLine: { lineStyle: { color: '#e2e8f0' } },
  },
  yAxis: {
    type: 'value',
    max: 100,
    axisLabel: { formatter: '{value}%', fontSize: 10, color: '#94a3b8' },
    splitLine: { lineStyle: { color: '#f1f5f9' } },
  },
  series: STAGES.map((stage) => ({
    name: stage.label,
    type: 'bar' as const,
    stack: 'flow',
    barWidth: '60%',
    itemStyle: { color: stage.color },
    data: buckets.value.map((bucket) => {
      const total = bucket.total || 0
      const count = bucket.by_stage?.[stage.key] ?? 0
      return total ? Number(((count / total) * 100).toFixed(1)) : 0
    }),
  })),
}))

const empty = computed(() => !error.value && (!data.value || data.value.overview.total === 0))
const errorBuckets = computed(() => buckets.value.filter((bucket) => bucket.errors > 0))
</script>

<template>
  <div class="space-y-3">
    <div class="flex flex-wrap items-center gap-2">
      <div class="inline-flex rounded-lg border border-slate-200 bg-white p-0.5">
        <button
          v-for="item in ranges"
          :key="item.key"
          type="button"
          class="rounded-md px-2.5 py-1 text-xs font-medium transition"
          :class="range === item.key ? 'bg-slate-900 text-white' : 'text-slate-500 hover:bg-slate-100'"
          @click="range = item.key"
        >
          {{ item.label }}
        </button>
      </div>
      <select v-model="task" class="h-8 rounded-lg border border-slate-200 bg-white px-2.5 text-xs text-slate-700 outline-none focus:border-slate-400">
        <option value="">全部 task</option>
        <option v-for="item in props.tasks" :key="item.task" :value="item.task">
          {{ item.task }}
        </option>
      </select>
      <button
        type="button"
        class="ml-auto inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-40"
        :disabled="loading"
        @click="load"
      >
        <AppIcon name="refresh" :size="14" />
        {{ loading ? '加载中' : '刷新' }}
      </button>
    </div>

    <p v-if="error" class="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-600">{{ error }}</p>

    <div class="grid grid-cols-2 gap-3 md:grid-cols-4">
      <div
        v-for="card in cards"
        :key="card.label"
        class="rounded-xl border bg-white p-4"
        :class="card.risk ? 'border-rose-300' : 'border-slate-200'"
      >
        <p class="text-[11px] text-slate-400">{{ card.label }}</p>
        <p class="mt-1 text-xl font-semibold" :class="card.risk ? 'text-rose-600' : 'text-slate-800'">
          {{ card.value }}
        </p>
        <p class="mt-0.5 flex items-center gap-1.5 text-[10px]">
          <span
            :class="card.delta.tone === 'good' ? 'text-emerald-600' : card.delta.tone === 'bad' ? 'text-rose-500' : 'text-slate-400'"
          >
            {{ card.delta.tone === 'good' ? '↑' : card.delta.tone === 'bad' ? '↓' : '→' }} {{ card.delta.text }}
          </span>
          <span class="truncate text-slate-400">{{ card.hint }}</span>
        </p>
      </div>
    </div>

    <div v-if="empty" class="rounded-xl border border-dashed border-slate-300 bg-white px-4 py-12 text-center text-xs text-slate-400">
      当前时间窗暂无路由日志。触发几次路由后即可看到命中率、耗时与分层流向趋势。
    </div>

    <template v-else>
      <div class="grid gap-3 md:grid-cols-2">
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <p class="mb-2 text-xs font-semibold text-slate-600">向量层命中率趋势</p>
          <EChart :option="hitRateOption" />
        </div>
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <p class="mb-2 text-xs font-semibold text-slate-600">路由耗时 P50 / P95</p>
          <EChart :option="latencyOption" />
        </div>
      </div>

      <div class="rounded-xl border border-slate-200 bg-white p-4">
        <p class="mb-2 text-xs font-semibold text-slate-600">分层流向分布（占比）</p>
        <EChart :option="flowOption" height="14rem" />
      </div>

      <div
        v-if="errorBuckets.length"
        class="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-700"
      >
        有 {{ errorBuckets.length }} 个时间桶出现向量层异常降级（已落 vector_error），请检查索引或 embedding 服务。
      </div>
    </template>
  </div>
</template>
