<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NInput, useMessage } from 'naive-ui'

import { apiUpload, describeError } from '@/api/client'
import AppIcon from '@/components/AppIcon.vue'

const emit = defineEmits<{ (e: 'uploaded', documentId: string): void }>()
const messageApi = useMessage()

const MAX_BYTES = 10 * 1024 * 1024
const ACCEPT = '.md,.markdown,.txt,.pdf'

const fileInput = ref<HTMLInputElement | null>(null)
const file = ref<File | null>(null)
const tags = ref('')
const uploading = ref(false)
const dragging = ref(false)

const fileSizeLabel = computed(() => {
  if (!file.value) return ''
  const kb = file.value.size / 1024
  if (kb < 1024) return `${kb.toFixed(0)} KB`
  return `${(kb / 1024).toFixed(1)} MB`
})

function pick(): void {
  fileInput.value?.click()
}

function applyFile(next: File | null): void {
  if (!next) return
  if (next.size > MAX_BYTES) {
    messageApi.error('文件超过 10MB 上限')
    return
  }
  file.value = next
}

function onPick(event: Event): void {
  const input = event.target as HTMLInputElement
  applyFile(input.files?.[0] ?? null)
  input.value = ''
}

function onDrop(event: DragEvent): void {
  dragging.value = false
  applyFile(event.dataTransfer?.files?.[0] ?? null)
}

async function upload(): Promise<void> {
  if (!file.value || uploading.value) return
  const form = new FormData()
  form.append('file', file.value)
  const tagText = tags.value.trim()
  if (tagText) form.append('tags', tagText)
  uploading.value = true
  try {
    const result = await apiUpload<{ document_id: string; filename: string; status: string }>(
      '/documents',
      form,
    )
    messageApi.success(`已上传 ${result.filename}，正在后台解析`)
    emit('uploaded', result.document_id)
    file.value = null
    tags.value = ''
  } catch (error) {
    messageApi.error(describeError(error))
  } finally {
    uploading.value = false
  }
}
</script>

<template>
  <div class="panel p-4">
    <div class="flex items-center justify-between">
      <p class="text-xs font-semibold text-slate-700">上传文档</p>
      <span class="text-[11px] text-slate-400">≤ 10MB · md / txt / pdf</span>
    </div>

    <div
      class="mt-3 flex flex-col items-center justify-center rounded-xl border-2 border-dashed px-4 py-6 text-center transition"
      :class="dragging ? 'border-indigo-400 bg-indigo-50/60' : 'border-slate-300 bg-slate-50'"
      @dragover.prevent="dragging = true"
      @dragleave.prevent="dragging = false"
      @drop.prevent="onDrop"
    >
      <input ref="fileInput" type="file" :accept="ACCEPT" class="hidden" @change="onPick" />
      <AppIcon name="upload" :size="22" class="text-slate-400" />
      <p v-if="file" class="mt-2 text-xs font-medium text-slate-700">
        {{ file.name }} <span class="text-slate-400">· {{ fileSizeLabel }}</span>
      </p>
      <p v-else class="mt-2 text-xs text-slate-500">拖拽文件到此处，或</p>
      <button type="button" class="mt-1 text-xs font-medium text-indigo-600 hover:underline" @click="pick">
        选择文件
      </button>
    </div>

    <div class="mt-3 flex items-center gap-2">
      <NInput v-model:value="tags" size="small" placeholder="标签，逗号分隔（可选）" />
      <NButton size="small" type="primary" :disabled="!file" :loading="uploading" @click="upload">
        上传
      </NButton>
    </div>
  </div>
</template>
