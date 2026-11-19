<template><section class="page-heading"><span class="eyebrow">EXECUTION / 任务报告</span><div class="heading-row"><h1>{{ taskLabels[report?.task_type ?? ''] ?? '任务报告' }}</h1><el-button :loading="loading" @click="reload">刷新报告</el-button></div><p class="mono">{{ id }}</p></section>
  <el-alert v-if="error" :title="error" type="warning" :closable="false" class="spaced" role="alert" />
  <section v-if="report" class="panel progress-panel"><div class="panel-title"><span><span class="status" :class="report.status">{{ statusLabels[report.status] }}</span><span v-if="isStreaming" class="stream-note">● 实时连接</span></span><time>{{ new Date(report.created_at).toLocaleString() }}</time></div><div class="progress-feed" role="log" aria-live="polite"><div v-for="(entry,i) in progress" :key="i"><span class="live-dot"></span>{{ entry }}</div><p v-if="!progress.length" class="muted">{{ report.status === 'processing' ? '任务已提交，等待执行进度。' : '报告已保存，可查看完整结果。' }}</p></div><p v-if="report.error" class="warning-line">{{ report.error.code }}：{{ report.error.message }}</p><el-button v-if="isStreaming" text @click="pause">暂停实时更新</el-button><el-collapse><el-collapse-item title="本次提交材料"><pre>{{ JSON.stringify(report.input, null, 2) }}</pre></el-collapse-item></el-collapse></section>
  <section v-if="draft && !report?.result" class="panel"><MarkdownRenderer :content="draft" /></section>
  <ReportResult v-if="report?.result" :result="report.result" :report-id="id" />
  <el-skeleton v-if="loading && !report" :rows="5" animated />
</template>
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { tasksApi, taskLabels, statusLabels, type Report } from '@/api/tasks'
import { errorMessage } from '@/api/client'
import { useSSEChat } from '@/composables/useSSEChat'
import ReportResult from '@/components/ReportResult.vue'
import MarkdownRenderer from '@/components/chat/MarkdownRenderer.vue'
const props = defineProps<{id: string}>()
const report = ref<Report | null>(null), loading = ref(false), error = ref(''), progress = ref<string[]>([]), draft = ref('')
const { connect, disconnect, isStreaming } = useSSEChat()
let timer: ReturnType<typeof setTimeout> | undefined, disposed = false, paused = false, polls = 0
async function readReport() { const { data } = await tasksApi.get(props.id); if (!disposed) report.value = data }
function schedulePoll() { if (disposed || paused || polls++ > 60) return; timer = setTimeout(async () => { try { await readReport(); if (report.value?.status === 'processing') schedulePoll() } catch(e) { if (!disposed) error.value = errorMessage(e) } }, 3000) }
async function stream() {
  try {
    const complete = await connect(props.id, event => {
      if (event.event === 'progress') { const data = event.data; progress.value = [...progress.value, [data.agent, data.stage, data.message, data.status].filter(Boolean).join(' · ')].slice(-40) }
      if (event.event === 'token') draft.value += event.data.delta ?? ''
      if (event.event === 'result' && report.value) { report.value.result = event.data.result; report.value.status = event.data.status; draft.value = '' }
      if (event.event === 'error') error.value = `${event.data.code}：${event.data.message}`
      if (event.event === 'done' && event.data.report_saved === false) { paused = true; error.value = '报告保存未确认，请保留任务ID并检查后端。不要自动重复提交。' }
    })
    if (!disposed && !paused) { await readReport(); if (!complete && report.value?.status === 'processing') { error.value = '实时连接已断开，正在查询已保存状态；不会重复提交任务。'; schedulePoll() } }
  } catch(e) { if (!disposed && !paused) { error.value = errorMessage(e); schedulePoll() } }
}
async function reload() { if (loading.value) return; clearTimeout(timer); paused = false; polls = 0; error.value = ''; loading.value = true; try { await readReport(); if (report.value?.status === 'processing' && !isStreaming.value) void stream() } catch(e) { error.value = errorMessage(e) } finally { loading.value = false } }
function pause() { paused = true; disconnect(); clearTimeout(timer) }
onMounted(reload)
onBeforeUnmount(() => { disposed = true; pause() })
</script>
