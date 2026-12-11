<template><section class="page-heading"><span class="eyebrow">EXECUTION / 任务报告</span><div class="heading-row"><h1>{{ actualTitle }}</h1><el-button :loading="loading" @click="reload">刷新报告</el-button></div><p class="mono">{{ id }}</p></section>
  <el-alert v-if="error" :title="error" type="warning" :closable="false" class="spaced" role="alert" />
  <section v-if="report" class="panel progress-panel"><div class="panel-title"><span><span class="status" :class="report.status">{{ statusLabels[report.status] }}</span><span v-if="isStreaming" class="stream-note">● 实时连接</span></span><time>{{ new Date(report.created_at).toLocaleString() }}</time></div><div class="progress-feed" role="log" aria-live="polite"><div v-for="(entry,i) in progress" :key="i"><span class="live-dot"></span>{{ entry }}</div><p v-if="!progress.length" class="muted">{{ report.status === 'processing' ? '任务已提交，等待执行进度。' : '报告已保存，可查看完整结果。' }}</p></div><p v-if="report.error" class="warning-line">{{ report.error.code }}：{{ report.error.message }}</p><el-button v-if="isStreaming" text @click="pause">暂停实时更新</el-button><el-collapse><el-collapse-item title="本次提交材料"><pre>{{ JSON.stringify(report.input, null, 2) }}</pre></el-collapse-item></el-collapse></section>
  <section v-if="!report" class="panel"><p>任务已提交，正在读取报告与连接执行进度。请保留任务ID，不要重复提交。</p><div role="log" aria-live="polite"><p v-for="(entry,i) in progress" :key="i">{{ entry }}</p></div></section>
  <section v-if="draft && !report?.result" class="panel"><MarkdownRenderer :content="draft" /></section>
  <ReportResult v-if="report?.result" :result="report.result" :report-id="id" />
  <section v-if="snapshot" class="panel spaced" aria-label="任务源码版本"><h3>本轮固定源码版本</h3><p>工作副本：{{ snapshot.workspace_id }}</p><p>仓库：{{ snapshot.repository_id }}</p><p>Commit：{{ snapshot.commit }}</p><p>任务：{{ actualTitle }}。草稿及后续版本不会改变这份报告的源码依据。</p></section>
  <section v-if="report" class="panel spaced" aria-label="返回源码版本"><p v-if="binding?.error" class="warning-line">{{ binding.error }}，不能安全跳转。</p><RouterLink v-else-if="workcopyLocation" :to="{path: '/tasks/new', query: {...workcopyLocation}}" class="text-link">打开对应工作副本正式版本 ↗</RouterLink><p v-else>本报告没有完整的工作副本版本绑定，不能推测跳转；已有源码引用仍可查看。</p></section>
  <section v-if="report" class="panel spaced">
    <div class="panel-title"><span>继续本会话</span><el-button :disabled="submitting" @click="newSession">新建会话</el-button></div>
    <el-form label-position="top" @submit.prevent="followUp">
      <el-form-item label="继续提问"><el-input v-model="question" aria-label="继续提问" type="textarea" :rows="3" maxlength="4000" placeholder="例如：刚才发现的问题有哪些？" /></el-form-item>
      <el-button type="primary" native-type="submit" :loading="submitting" :disabled="report.status === 'processing' || submissionUncertain">发送追问</el-button>
    </el-form>
  </section>
  <el-skeleton v-if="loading && !report" :rows="5" animated />
</template>
<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useSessionStore } from '@/stores/session'
import { tasksApi, taskLabels, statusLabels, type Report } from '@/api/tasks'
import { errorMessage } from '@/api/client'
import { useSSEChat } from '@/composables/useSSEChat'
import ReportResult from '@/components/ReportResult.vue'
import MarkdownRenderer from '@/components/chat/MarkdownRenderer.vue'
import { createReportRecovery } from '@/utils/report-recovery.mjs'
import { reportRepository, reportBinding, reportWorkcopyLocation, actualTaskTypes } from '@/utils/repository.mjs'
const props = defineProps<{id: string}>()
const router = useRouter(), sessions = useSessionStore()
const question = ref(''), submitting = ref(false), submissionUncertain = ref(false)
const report = ref<Report | null>(null), loading = ref(false), error = ref(''), progress = ref<string[]>([]), draft = ref('')
const snapshot = computed(() => report.value?.input.repository_snapshot as {workspace_id: string; repository_id: string; commit: string} | undefined)
const binding = computed(() => report.value ? reportBinding(report.value) : null)
const workcopyLocation = computed(() => report.value ? reportWorkcopyLocation(report.value) : null)
const actualTitle = computed(() => report.value ? actualTaskTypes(report.value).map(t => taskLabels[t] ?? t).join(' → ') : '任务报告')
const { connect, disconnect, isStreaming } = useSSEChat()
let recovery: ReturnType<typeof createReportRecovery> | undefined
function mountReport(id: string) {
  recovery?.stop(); report.value = null; progress.value = []; draft.value = ''; error.value = ''; question.value = ''; submissionUncertain.value = false
  recovery = createReportRecovery({
    read: async () => (await tasksApi.get(id)).data,
    connect: handler => connect(id, handler), disconnect,
    onReport: value => { sessions.restore(value.session_id, reportRepository(value)); report.value = value; if (value.result || value.status !== 'processing') draft.value = '' },
    onError: value => { error.value = value }, onLoading: value => { loading.value = value },
    describeError: errorMessage,
    onEvent: event => {
      if (event.event === 'progress') { const data = event.data; progress.value = [...progress.value, [data.agent, data.stage, data.message, data.status].filter(Boolean).join(' · ')].slice(-40) }
      if (event.event === 'token') draft.value += event.data.delta ?? ''
      if (event.event === 'error') error.value = `${event.data.code}：${event.data.message}`
    },
  })
  recovery.start()
}
function reload() { recovery?.start() }
function pause() { recovery?.stop(); loading.value = false }
async function newSession() { sessions.startNew(report.value ? reportRepository(report.value) : null); await router.push('/tasks/new') }
async function followUp() {
  if (!report.value || report.value.status === 'processing' || submitting.value || submissionUncertain.value) return
  error.value = ''
  if (!question.value.trim()) { error.value = '请输入追问内容。'; return }
  let sending = false
  try {
    submitting.value = true
    const repoId = reportRepository(report.value)
    const body = { session_id: report.value.session_id, task_type: 'auto', message: question.value.trim(), ...(repoId ? { repo_id: repoId } : {}), payload: snapshot.value ? {commit: snapshot.value.commit} : {} }
    sessions.restore(body.session_id, repoId)
    sending = true
    const { data } = await tasksApi.submit(body)
    sending = false
    await router.push(`/reports/${data.report_id}`)
  } catch (e) {
    submissionUncertain.value = sending && !((e as any)?.response)
    error.value = submissionUncertain.value ? '追问提交结果尚未确认，请先到历史报告核对，避免重复提交。' : errorMessage(e)
  } finally { submitting.value = false }
}
watch(() => props.id, mountReport, { immediate: true })
onBeforeUnmount(pause)
</script>
