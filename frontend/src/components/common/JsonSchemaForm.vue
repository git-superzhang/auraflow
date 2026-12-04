<script setup lang="ts">
/**
 * 通用 JSON Schema 表单（P8）。
 *
 * 根据后端 AgentManifest.config_schema 动态渲染 naive-ui 表单。
 * 支持本项目所需最小 JSON Schema 子集：
 *   type: object/string/integer/number/boolean/array
 *   properties / required / items / enum / default / title / description
 *   minimum / maximum / minItems / additionalProperties=false
 *
 * 用法：
 *   <JsonSchemaForm v-model:params="formData" :schema="agentDetail.config_schema"
 *                   :defaults="agentDetail.config_defaults" />
 *
 * 额外约定：通过 title/description 直接显示；type=array 且 items.enum 渲染多选。
 */
import { computed, ref, watch } from 'vue'
import { NForm, NFormItem, NInput, NInputNumber, NSelect, NSwitch } from 'naive-ui'

const props = defineProps<{
  schema: Record<string, unknown>
  defaults?: Record<string, unknown>
  /** 是否把 array 字段渲染为「JSON 文本框」（简单场景）。默认 false。 */
  arraysAsJsonText?: boolean
}>()

// 动态 Schema 表单：字段类型由运行时 Schema 决定，值类型无法静态收敛，
// 这里用 Record<string, any> 让各控件 v-model 通过类型检查。
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const params = defineModel<Record<string, any>>('params', { required: true })

const properties = computed<Record<string, Record<string, unknown>>>(() => {
  const sch = props.schema?.properties as Record<string, Record<string, unknown>> | undefined
  return sch ?? {}
})

const requiredSet = computed<Set<string>>(() => {
  const r = props.schema?.required
  return Array.isArray(r) ? new Set(r as string[]) : new Set()
})

// tags 输入：用户以逗号或换行分隔，组件用 textarea 接收
// 注意：必须在 watch(immediate) 之前声明，否则 TDZ 报错
const tagInputs = ref<Record<string, string>>({})

function initTagInput(key: string): void {
  const val = (params.value[key] as unknown[]) ?? []
  tagInputs.value[key] = Array.isArray(val) ? val.join(', ') : ''
}

function commitTagInput(key: string): void {
  const raw = tagInputs.value[key] ?? ''
  const arr = raw
    .split(/[,，\n]/)
    .map((s) => s.trim())
    .filter(Boolean)
  params.value[key] = arr
}

// 当 schema 切换时，用 defaults 初始化缺失字段（不覆盖已有值）
watch(
  () => props.schema,
  () => {
    if (!params.value) params.value = {}
    const defs = props.defaults ?? {}
    const merged = { ...defs, ...params.value }
    for (const key of Object.keys(properties.value)) {
      if (!(key in merged)) {
        const sch = properties.value[key]
        if (typeof sch === 'object' && sch !== null && 'default' in sch) {
          merged[key] = (sch as Record<string, unknown>).default
        }
      }
    }
    params.value = merged
    // array 非 enum 字段用逗号分隔文本框编辑，切换 Schema 时回填已有值
    for (const key of Object.keys(properties.value)) {
      const sch = properties.value[key]
      if (getType(sch) === 'array' && !arrayIsSimple(sch)) {
        initTagInput(key)
      }
    }
  },
  { immediate: true },
)

function getType(sch: Record<string, unknown>): string {
  return (sch.type as string) ?? 'string'
}

function getTitle(sch: Record<string, unknown>, key: string): string {
  return (sch.title as string) ?? key
}

function getDescription(sch: Record<string, unknown>): string | undefined {
  return sch.description as string | undefined
}

function isRequired(key: string): boolean {
  return requiredSet.value.has(key)
}

function isEnum(sch: Record<string, unknown>): boolean {
  return Array.isArray(sch.enum) && (sch.enum as unknown[]).length > 0
}

function enumOptions(sch: Record<string, unknown>): Array<{ label: string; value: string | number }> {
  const e = sch.enum as unknown[] | undefined
  if (!e) return []
  return e.map((v) => ({ label: String(v), value: v as string | number }))
}

// ---- array 的渲染策略 ----

function arrayIsSimple(sch: Record<string, unknown>): boolean {
  /** array 且 items 是 enum（如 {type:'array', items:{type:'string', enum:['chat','search']}}） → 多选 */
  const items = sch.items as Record<string, unknown> | undefined
  if (!items) return false
  return isEnum(items)
}
</script>

<template>
  <NForm label-placement="left" label-width="180">
    <template v-if="Object.keys(properties).length === 0">
      <div class="rounded-lg border border-dashed border-slate-300 bg-slate-50 px-3 py-4 text-center text-xs text-slate-400">
        该 Agent 无业务参数（config_schema 为空）
      </div>
    </template>

    <template v-for="(sch, key) in properties" :key="String(key)">
      <!-- string -->
      <NFormItem
        v-if="getType(sch) === 'string'"
        :label="getTitle(sch as Record<string, unknown>, String(key))"
        :required="isRequired(String(key))"
        :extra="getDescription(sch as Record<string, unknown>)"
      >
        <NSelect
          v-if="isEnum(sch as Record<string, unknown>)"
          v-model:value="params[String(key)]"
          :options="enumOptions(sch as Record<string, unknown>)"
        />
        <NInput
          v-else
          v-model:value="params[String(key)]"
          :placeholder="(sch as Record<string, unknown>).title as string | undefined"
          type="textarea"
          :autosize="{ minRows: 2, maxRows: 6 }"
        />
      </NFormItem>

      <!-- integer / number -->
      <NFormItem
        v-else-if="getType(sch) === 'integer' || getType(sch) === 'number'"
        :label="getTitle(sch as Record<string, unknown>, String(key))"
        :required="isRequired(String(key))"
        :extra="getDescription(sch as Record<string, unknown>)"
      >
        <NInputNumber
          v-model:value="params[String(key)]"
          :min="(sch as Record<string, unknown>).minimum as number | undefined"
          :max="(sch as Record<string, unknown>).maximum as number | undefined"
          class="w-full"
        />
      </NFormItem>

      <!-- boolean -->
      <NFormItem
        v-else-if="getType(sch) === 'boolean'"
        :label="getTitle(sch as Record<string, unknown>, String(key))"
        :extra="getDescription(sch as Record<string, unknown>)"
      >
        <NSwitch v-model:value="params[String(key)]" />
      </NFormItem>

      <!-- array -->
      <NFormItem
        v-else-if="getType(sch) === 'array'"
        :label="getTitle(sch as Record<string, unknown>, String(key))"
        :extra="getDescription(sch as Record<string, unknown>)"
      >
        <!-- 简单 enum 数组 → NCheckboxGroup（或 NSelect multiple） -->
        <NSelect
          v-if="arrayIsSimple(sch as Record<string, unknown>)"
          v-model:value="params[String(key)]"
          multiple
          :options="enumOptions(((sch as Record<string, unknown>).items as Record<string, unknown>) || {})"
        />
        <!-- 其他 array → 通用 textarea（逗号分隔） -->
        <NInput
          v-else
          v-model:value="tagInputs[String(key)]"
          :placeholder="'每行一个，或逗号分隔'"
          type="textarea"
          :autosize="{ minRows: 2, maxRows: 6 }"
          @blur="commitTagInput(String(key))"
        />
      </NFormItem>

      <!-- 兜底：未知类型 → JSON textarea -->
      <NFormItem
        v-else
        :label="getTitle(sch as Record<string, unknown>, String(key))"
        :extra="getDescription(sch as Record<string, unknown>) ?? `未支持的类型 ${getType(sch as Record<string, unknown>)}，请用 JSON 填写`"
      >
        <NInput
          v-model:value="params[String(key)]"
          type="textarea"
          :autosize="{ minRows: 3 }"
        />
      </NFormItem>
    </template>
  </NForm>
</template>
