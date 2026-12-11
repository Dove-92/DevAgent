<template><section class="page-heading task-heading"><span class="eyebrow">DEVAGENT / 研发任务</span><h1>{{ taskLabels[task] }}<span class="agent-badge">{{ agentDetails[task].label }}</span></h1><p>{{ descriptions[task] }}</p></section>
  <div class="task-grid"><section class="panel"><div class="panel-title"><span>任务材料</span><span class="mono muted">01 / 输入</span></div>
    <el-alert v-if="error" type="error" :title="error" :closable="false" class="spaced" role="alert" />
    <el-button :disabled="loading || creatingWorkcopy" @click="newSession">新建会话</el-button>
    <el-form label-position="top" @submit.prevent="submit">
      <el-form-item v-if="task === 'auto'" label="执行方式"><el-select v-model="mode" aria-label="执行方式"><el-option label="自动识别任务" value="auto" /><el-option label="先审查，再生成测试" value="review_then_test" /></el-select></el-form-item>
      <el-form-item v-if="task === 'auto' && mode === 'auto'" label="你希望完成什么？"><el-input v-model="message" aria-label="任务需求" type="textarea" :rows="4" maxlength="4000" placeholder="例如：请解释这个项目的签名校验流程" /></el-form-item>
      <el-form-item label="仓库接入方式"><el-radio-group v-model="repositoryMode" :disabled="loading || creatingWorkcopy || acquiring" aria-label="仓库接入方式"><el-radio value="public">平台公共仓库（只读）</el-radio><el-radio value="existing">我的已有仓库</el-radio><el-radio value="github">接入公开 GitHub 仓库</el-radio></el-radio-group></el-form-item>
      <template v-if="repositoryMode === 'github'">
        <el-form-item label="公开 GitHub HTTPS 地址"><el-input v-model="githubUrl" aria-label="公开 GitHub HTTPS 地址" :disabled="acquiring" maxlength="300" placeholder="https://github.com/owner/repository" /></el-form-item>
        <el-form-item label="仓库别名（可选）"><el-input v-model="githubAlias" aria-label="仓库别名" :disabled="acquiring" maxlength="80" placeholder="便于在列表中识别本次固定版本" /></el-form-item>
        <el-button :loading="acquiring" :disabled="loading || creatingWorkcopy || acquiring" @click="acquireGithub">{{ acquiring ? '正在获取并审核…' : '获取并审核仓库' }}</el-button>
        <p v-if="acquiring" role="status" class="hint">后端正在获取公开仓库、固定 Commit 并提取审核证据，请等待。本次不在浏览器下载源码。</p>
        <el-alert v-if="intakeError" :title="intakeError" type="error" :closable="false" class="spaced" role="alert" />
      </template>
      <el-form-item label="当前仓库"><el-select :model-value="repoId" aria-label="代码仓库" placeholder="选择有权访问的仓库" :disabled="loading || creatingWorkcopy || acquiring || repositoriesLoading" clearable @update:model-value="selectRepo"><el-option-group v-if="publicRepos.length" label="平台公共仓库 · 只读"><el-option v-for="repo in publicRepos" :key="repo.id" :label="`${repo.alias} · 平台只读`" :value="repo.id" /></el-option-group><el-option-group v-if="existingRepos.length" label="我的已有仓库"><el-option v-for="repo in existingRepos" :key="repo.id" :label="`${repo.alias} · ${indexLabels[repo.index_status] ?? repo.index_status}`" :value="repo.id" /></el-option-group><el-option-group v-if="workcopies.length" label="我的工作副本"><el-option v-for="copy in workcopies" :key="copy.id" :label="workcopyLabel(copy)" :value="copy.id" /></el-option-group></el-select><small class="hint">公共仓库仅共享原始源码与必要索引；报告、会话和测试产物仍归当前账号。切换仓库会使用新的会话。</small><small v-if="repositoryMode === 'public' && !publicRepos.length && !repositoriesLoading" class="hint">管理员尚未发布公共仓库。你仍可使用自己的仓库或接入公开 GitHub 地址。</small></el-form-item>
      <p v-if="repositoryMode === 'public'" class="hint">平台公共原仓库始终只读；编辑和保存只能在自己的独立副本中进行。</p>
      <el-button v-if="publicRepos.some(repo => repo.id === repoId)" :loading="creatingWorkcopy" :disabled="loading || creatingWorkcopy || acquiring || detailLoading || !repository || creatingWorkcopy" @click="createOrOpenWorkcopy">创建 / 打开我的工作副本</el-button>
      <el-button :disabled="creatingWorkcopy" @click="refreshWorkcopies">刷新我的工作副本</el-button>
      <el-alert v-if="workcopyError" :title="workcopyError" type="error" :closable="false" role="alert" class="spaced" />
      <section v-if="repository?.source_metadata.source_kind === 'user_workcopy'" aria-label="我的工作副本" class="spaced">
        <h3>{{ workcopyLabel(repository) }}</h3><p>工作副本 ID：{{ repository.source_metadata.workspace_id }}</p>
        <p>仓库 ID：{{ repository.id }}</p><p>公共来源：{{ repository.source_metadata.origin?.source_url }}</p>
        <p>原始 Commit：{{ repository.source_metadata.origin?.base_commit }}</p><p>当前正式 Commit：{{ repository.source_metadata.current_commit }}</p><p>任务选定版本：{{ commit || '未确认' }}</p>
        <el-alert title="任务使用选定的正式 Commit。任务执行期间可继续编辑草稿，正在执行的源码版本不会改变。" type="info" :closable="false" />
        <WorkcopyEditor ref="editor" :key="repository.id" :repository="repository" :task-commit="commit" :file-location="fileLocation" @updated="loadRepository" @task-version="selectTaskVersion" @file-location="selectFile" @unsaved="unsavedInput = $event" @version-ready="taskVersionReady = $event" @review="useWorkcopyDiff" />
      </section>
      <el-alert v-if="publicError" :title="publicError" type="warning" :closable="false" />
      <el-button v-if="publicError" @click="refreshPublic">重新读取公共目录</el-button>
      <p v-if="detailLoading" role="status">正在读取固定版本与审核结果…</p>
      <el-alert v-if="detailError" :title="detailError" type="error" :closable="false" role="alert" />
      <el-button v-if="detailError" @click="applyLocation">重新读取审核</el-button>
      <RepositoryAssessment v-if="repository && repository.source_metadata.source_kind !== 'user_workcopy'" :repository="repository" />
      <el-form-item v-if="task === 'auto' && mode === 'auto'" label="补充材料类型"><el-select v-model="material" aria-label="补充材料类型"><el-option label="无需补充材料" value="" /><el-option v-for="key in ['code_review','repo_qa','test_gen','bug_locator']" :key="key" :value="key" :label="taskLabels[key]" /></el-select></el-form-item>
      <template v-if="kind === 'code_review' || mode === 'review_then_test'"><el-form-item label="Git Diff"><el-input v-model="patch" aria-label="Git Diff" type="textarea" :rows="9" placeholder="粘贴 diff --git ... 格式的变更" class="code-input" /><label class="file-picker">或读取本地 .diff / .patch 文件<input aria-label="上传 Diff" type="file" accept=".diff,.patch,.txt" @change="readDiff" /></label></el-form-item><small class="hint">仅分析所提供的 Diff；上限256KiB、20个文件、4000行变更。</small></template>
      <el-form-item v-if="kind === 'code_review' || mode === 'review_then_test'"><el-checkbox v-model="reviewContext" aria-label="补充同版本被调函数">补充同版本被调函数（可选）</el-checkbox><small class="hint">需选择仓库并填写固定 Commit；仅补充变更文件内直接被调函数，审查位置仍限 Diff。</small></el-form-item>
      <el-form-item v-if="kind === 'code_review' && reviewContext && mode !== 'review_then_test'" label="参考源码 Commit"><el-input v-model="commit" aria-label="参考源码 Commit" placeholder="与补丁新侧一致的完整SHA" class="code-input" /></el-form-item>
      <el-form-item v-if="kind === 'repo_qa'" label="代码问题"><el-input v-model="question" aria-label="代码问题" type="textarea" :rows="5" maxlength="4000" placeholder="可用反引号注明文件或符号，例如 `normalize_username`" /></el-form-item>
      <template v-if="['test_gen','bug_locator'].includes(kind) || mode === 'review_then_test'"><el-form-item :label="kind === 'bug_locator' ? '固定 Commit（可选，留空使用 HEAD）' : '固定 Commit'"><el-input v-model="commit" aria-label="固定 Commit" placeholder="完整40或64位小写SHA" class="code-input" /></el-form-item></template>
      <template v-if="kind === 'test_gen' || mode === 'review_then_test'"><el-form-item label="目标文件"><el-input v-model="path" aria-label="目标文件" placeholder="例如 accounts.py" /></el-form-item><el-form-item label="函数或类（可选）"><el-input v-model="symbol" aria-label="函数或类" placeholder="例如 AccountStore.create" /></el-form-item><el-form-item label="预期行为"><el-input v-model="expected" aria-label="预期行为" type="textarea" :rows="4" maxlength="4000" placeholder="说明正常、边界及异常情况下应当发生什么" /></el-form-item><small class="hint">使用固定 Python 3.11 basic 环境，在禁网 Docker 中执行一次；不自动修复失败测试。</small></template>
      <el-form-item v-if="kind === 'bug_locator'" label="异常与日志"><el-input v-model="traceback" aria-label="异常与日志" type="textarea" :rows="10" placeholder="粘贴 Traceback 或错误日志，最多64KiB" class="code-input" /></el-form-item>
      <div class="form-footer"><span class="muted">材料与检索片段可能发送至已配置模型服务</span><el-button type="primary" native-type="submit" :loading="loading" :disabled="submissionUncertain || repositoryBlocked">提交任务 →</el-button></div>
    </el-form></section><aside><div class="panel help-panel"><span class="eyebrow">任务指南</span><h3>{{ agentDetails[task].title }}</h3><div class="capability-tags"><span v-for="tag in agentDetails[task].tags" :key="tag">{{ tag }}</span></div><ol><li>选择任务与代码范围</li><li>查看真实执行进度</li><li>核对报告与来源证据</li></ol><div class="divider"></div><p>「部分完成」和「失败」也会保留。报告状态表示流程结果，不代表代码一定没有问题。</p><RouterLink to="/reports" class="text-link">查看历史报告 ↗</RouterLink></div></aside></div>
</template>
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter, onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { ElMessageBox } from 'element-plus'
import { tasksApi, taskLabels, type Repository, type RepositoryIntake, type Workcopy } from '@/api/tasks'
import { errorMessage } from '@/api/client'
import { useSessionStore } from '@/stores/session'
import RepositoryAssessment from '@/components/RepositoryAssessment.vue'
import WorkcopyEditor from '@/components/WorkcopyEditor.vue'
import { repositoryAccess, workcopyLabel, readWorkcopyLocation } from '@/utils/repository.mjs'
const props = defineProps<{task: string}>(), router = useRouter(), route = useRoute()
const descriptions: Record<string,string> = { auto: '一个入口，协调四类研发任务。明确的材料让协作更有效。', code_review: '从缺陷、安全和规范三个维度审查变更。', repo_qa: '基于固定版本的代码证据回答问题，保留文件与行号。', test_gen: '理解目标、生成 pytest，并在隔离环境中验证。', bug_locator: '沿异常线索检索代码，给出带证据的候选原因。' }
const indexLabels: Record<string, string> = { not_indexed: '未索引', indexing: '索引中', ready: '索引就绪', failed: '索引失败' }
const agentDetails: Record<string, { label: string; title: string; tags: string[] }> = {
  auto: { label: 'WORKSPACE', title: '输入明确，结果有据。', tags: ['四类任务', '组合工作流'] },
  code_review: { label: 'CODE REVIEW', title: '让每次变更，经得起审查。', tags: ['规范检查', '潜在缺陷', '安全风险'] },
  repo_qa: { label: 'REPO QA', title: '从代码中找答案。', tags: ['混合检索', '精排', '来源引用'] },
  test_gen: { label: 'TEST GEN', title: '让测试真正运行。', tags: ['pytest', '隔离执行', '结果校验'] },
  bug_locator: { label: 'BUG LOCATOR', title: '沿着证据，缩小问题范围。', tags: ['异常线索', '代码检索', '候选原因'] },
}
const mode = ref('auto'), material = ref(''), repoId = ref(''), repos = ref<Repository[]>([]), publicRepos = ref<Repository[]>([]), publicError = ref('')
const workcopies = ref<Workcopy[]>([]), creatingWorkcopy = ref(false), workcopyError = ref('')
const existingRepos = computed(() => repos.value.filter(repo => !workcopies.value.some(copy => copy.id === repo.id)))
const reviewContext = ref(false)
const message = ref(''), patch = ref(''), question = ref(''), commit = ref(''), path = ref(''), symbol = ref(''), expected = ref(''), traceback = ref(''), error = ref(''), loading = ref(false), submissionUncertain = ref(false)
const kind = computed(() => props.task === 'auto' ? material.value : props.task)
const sessions = useSessionStore()
const repositoryMode = ref('existing'), githubUrl = ref(''), githubAlias = ref(''), acquiring = ref(false), intakeError = ref('')
const repository = ref<RepositoryIntake | null>(null), repositoriesLoading = ref(true), detailLoading = ref(false), detailError = ref('')
const unsavedInput = ref(false), taskVersionReady = ref(false), editor = ref<InstanceType<typeof WorkcopyEditor> | null>(null)
const fileLocation = computed(() => { try { return readWorkcopyLocation(route.query) } catch { return null } })
const repositoryBlocked = computed(() => repositoriesLoading.value || acquiring.value || creatingWorkcopy.value || detailLoading.value || !fileLocation.value || Boolean(detailError.value) || Boolean(repoId.value && (!repositoryAccess(repository.value).allowed || repository.value?.source_metadata.source_kind === 'user_workcopy' && !taskVersionReady.value)))
let detailEpoch = 0, disposed = false
function beforeUnload(event: BeforeUnloadEvent) { if (unsavedInput.value) { event.preventDefault(); event.returnValue = '' } }
onBeforeUnmount(() => { disposed = true; detailEpoch++; window.removeEventListener('beforeunload', beforeUnload) })
async function confirmDiscard() {
  if (!unsavedInput.value) return true
  try { await ElMessageBox.confirm('当前文件有尚未保存到服务器的输入。离开将丢弃这些输入，是否继续？', '未保存输入', {confirmButtonText: '丢弃输入并继续', cancelButtonText: '保留输入', type: 'warning'}); editor.value?.discardInput(); return true } catch { return false }
}
onBeforeRouteLeave(confirmDiscard)
onBeforeRouteUpdate((to, from) => {
  try { readWorkcopyLocation(to.query) } catch { return confirmDiscard() }
  return ['repository', 'workspace', 'file', 'file_commit'].some(k => to.query[k] !== from.query[k]) ? confirmDiscard() : true
})
function updateLocation(values: Record<string, string | undefined>) { return router.push({query: {...route.query, ...values}}) }
function selectRepo(id: string) { void router.push({query: {repository: id || ''}}) }
function selectTaskVersion(value: string) { void updateLocation({repository: repoId.value, task_commit: value}) }
function selectFile(value: {file: string; file_commit: string}) { void updateLocation({repository: repoId.value, ...value}) }
function clearMaterials() { message.value = ''; patch.value = ''; question.value = ''; path.value = ''; symbol.value = ''; expected.value = ''; traceback.value = ''; submissionUncertain.value = false; error.value = '' }
function useWorkcopyDiff(value: string, revision: string) {
  if (!['auto', 'code_review'].includes(props.task)) { error.value = '请在统一任务或代码审查入口使用正式版本 Diff。'; return }
  mode.value = 'auto'; material.value = 'code_review'; patch.value = value; commit.value = revision; selectTaskVersion(revision); reviewContext.value = true
  if (!message.value) message.value = '审查我的工作副本这次正式版本修改，保留实际源码证据。'
}
function newSession() { sessions.startNew(repoId.value || null); clearMaterials() }
async function applyLocation() {
  let location
  try { location = readWorkcopyLocation(route.query) } catch(e) { ++detailEpoch; repository.value = null; detailLoading.value = false; detailError.value = errorMessage(e); return }
  const id = Object.prototype.hasOwnProperty.call(route.query, 'repository') ? location.repository : sessions.repository() || ''
  const changed = id !== repoId.value
  if (changed) { ++detailEpoch; repoId.value = id; repository.value = null; taskVersionReady.value = false; unsavedInput.value = false; clearMaterials(); commit.value = '' }
  if (publicRepos.value.some(repo => repo.id === repoId.value)) repositoryMode.value = 'public'
  else repositoryMode.value = 'existing'
  if (id && ![...repos.value, ...publicRepos.value, ...workcopies.value].some(r => r.id === id)) { repository.value = null; detailLoading.value = false; detailError.value = '仓库不在当前账号可访问列表中，请重新选择。'; return }
  sessions.current(id || null)
  if (location.task_commit) commit.value = location.task_commit
  if (!repository.value || repository.value.id !== id) await loadRepository()
  if (disposed || route.query.repository && route.query.repository !== id) return
  if (location.workspace && repository.value?.source_metadata.workspace_id !== location.workspace) { repository.value = null; detailError.value = '工作副本与报告绑定不一致，不能打开其他副本。' }
}
async function loadRepository() {
  const epoch = ++detailEpoch, id = repoId.value, initialCommit = commit.value
  repository.value = null; detailError.value = ''; detailLoading.value = Boolean(id)
  if (!id) { detailLoading.value = false; return }
  try {
    const { data } = await (publicRepos.value.some(repo => repo.id === id) ? tasksApi.publicRepository(id) : workcopies.value.some(copy => copy.id === id) ? tasksApi.workcopy(id) : tasksApi.intake(id))
    if (disposed || epoch !== detailEpoch) return
    repository.value = data
    if (!commit.value && commit.value === initialCommit) commit.value = data.source_metadata.current_commit ?? data.source_metadata.fetched_commit ?? data.indexed_commit ?? ''
  } catch(e) { if (epoch === detailEpoch) detailError.value = errorMessage(e) }
  finally { if (epoch === detailEpoch) detailLoading.value = false }
}
async function refreshPublic() {
  try {
    const { data } = await tasksApi.publicRepositories()
    if (disposed) return
    publicRepos.value = data.items; publicError.value = ''
    if (repoId.value && !repos.value.some(repo => repo.id === repoId.value) && !data.items.some(repo => repo.id === repoId.value)) {
      repository.value = null; detailError.value = '仓库已不在可访问目录中，请重新选择。'
    }
  } catch(e) { if (!disposed) publicError.value = errorMessage(e) }
}
async function refreshWorkcopies() {
  try {
    const { data } = await tasksApi.workcopies()
    if (!disposed) { workcopies.value = data.items; workcopyError.value = '' }
  } catch(e) { if (!disposed) workcopyError.value = errorMessage(e) }
}
async function createOrOpenWorkcopy() {
  if (creatingWorkcopy.value || !repository.value?.source_metadata.fetched_commit) return
  const sourceId = repoId.value, baseCommit = repository.value.source_metadata.fetched_commit
  creatingWorkcopy.value = true; workcopyError.value = ''
  try {
    const { data } = await tasksApi.createWorkcopy(sourceId, baseCommit)
    if (disposed) return
    workcopies.value = [...workcopies.value.filter(copy => copy.id !== data.id), data]
    repos.value = [...repos.value.filter(repo => repo.id !== data.id), data]
    await router.push({query: {repository: data.id}})
  } catch(e) {
    if (!disposed) workcopyError.value = `${errorMessage(e)} 请刷新我的工作副本核对结果；重试不会覆盖已有副本。`
  } finally { creatingWorkcopy.value = false }
}
async function acquireGithub() {
  if (acquiring.value || loading.value || creatingWorkcopy.value) return
  if (!await confirmDiscard()) return
  intakeError.value = ''
  if (!githubUrl.value.trim()) { intakeError.value = '请输入公开 GitHub HTTPS 仓库地址。'; return }
  acquiring.value = true
  try {
    const { data } = await tasksApi.registerGithub(githubUrl.value.trim(), githubAlias.value.trim() || undefined)
    if (disposed) return
    repos.value = [...repos.value, data]; unsavedInput.value = false
    await router.push({query: {repository: data.id}})
  } catch(e) {
    if (disposed) return
    const status = (e as any)?.response?.status
    const validation = status === 422 && (e as any)?.response?.data?.error?.code === 'INVALID_INPUT'
    const reason = validation ? '地址或别名未通过后端校验。仅支持 https://github.com/owner/repository 形式的公开仓库，不接受其他域名、子目录、凭证、查询参数或片段；别名不得包含控制字符。' : status === 409 ? '该别名或版本已登记，请选择已有仓库，或修改别名后重试。' : errorMessage(e)
    intakeError.value = `${reason} 若网络中断或超时，请先刷新已有仓库列表核对登记结果，再重试；后台可能已完成获取。`
    try { repos.value = (await tasksApi.repositories()).data.items } catch { /* Keep the original acquisition error visible. */ }
  } finally { acquiring.value = false }
}
async function readDiff(event: Event) { const file = (event.target as HTMLInputElement).files?.[0]; if (!file) return; if (file.size > 256*1024) { error.value = 'Diff 超过256KiB。'; return }; patch.value = await file.text() }
function payload(type: string): Record<string,unknown> {
  if (type === 'code_review') {
    if (!patch.value.trim() || new TextEncoder().encode(patch.value).length > 256*1024) throw Error('请提供不超过256KiB的Diff。')
    if (reviewContext.value && (!repoId.value || !/^[0-9a-f]{40}([0-9a-f]{24})?$/.test(commit.value))) throw Error('源码上下文需要选择仓库并填写完整固定 Commit。')
    return { patch: patch.value, ...(reviewContext.value || repository.value?.source_metadata.source_kind === 'user_workcopy' ? { context_commit: commit.value } : {}) }
  }
  if (!type) return repository.value?.source_metadata.source_kind === 'user_workcopy' ? {commit: commit.value} : {}
  if (!repoId.value) throw Error('请选择代码仓库。')
  if (type === 'repo_qa') { if (!(question.value || message.value).trim()) throw Error('请输入代码问题。'); return { question: question.value || message.value, ...(repository.value?.source_metadata.source_kind === 'user_workcopy' ? {commit: commit.value} : {}) } }
  if (commit.value && !/^[0-9a-f]{40}([0-9a-f]{24})?$/.test(commit.value)) throw Error('Commit应为完整40或64位小写SHA。')
  if (type === 'bug_locator') { if (!traceback.value.trim() || new TextEncoder().encode(traceback.value).length > 65536) throw Error('请提供不超过64KiB的异常日志。'); return { traceback: traceback.value, ...(commit.value ? { commit: commit.value } : {}) } }
  if (!commit.value || !path.value.trim() || !expected.value.trim()) throw Error('请填写Commit、目标文件和预期行为。')
  return { commit: commit.value, path: path.value.trim(), ...(symbol.value.trim() ? { symbol: symbol.value.trim() } : {}), expected_behavior: expected.value, profile: 'python311-basic' }
}
async function submit() { if (loading.value || submissionUncertain.value) return; error.value = ''; let sending = false; try {
  if (repositoryBlocked.value) throw Error(detailError.value || repositoryAccess(repository.value).reason || '请等待仓库获取与审核完成。')
  if (props.task === 'auto' && mode.value === 'auto' && !message.value.trim()) throw Error('请输入任务需求。')
  const taskType = props.task === 'auto' ? mode.value : props.task
  const body = { session_id: sessions.current(repoId.value || null), task_type: taskType, ...(repoId.value ? { repo_id: repoId.value } : {}), ...(message.value ? { message: message.value } : {}), payload: taskType === 'review_then_test' ? { code_review: payload('code_review'), test_gen: payload('test_gen') } : payload(kind.value) }
  loading.value = true; sending = true; const { data } = await tasksApi.submit(body); sending = false; await router.push(`/reports/${data.report_id}`)
} catch(e) {
  submissionUncertain.value = sending && !((e as any)?.response)
  error.value = submissionUncertain.value ? '任务提交结果尚未确认，请先到历史报告核对，避免重复提交。' : errorMessage(e)
} finally { loading.value = false } }
onMounted(async () => { try {
  const { data } = await tasksApi.repositories()
  if (disposed) return
  repos.value = data.items
  await refreshPublic()
  await refreshWorkcopies()
  if (disposed) return
  await applyLocation()
  window.addEventListener('beforeunload', beforeUnload)
} catch(e) { error.value = errorMessage(e) } finally { repositoriesLoading.value = false } })
watch(() => route.query, () => { if (!repositoriesLoading.value) void applyLocation() })
watch(commit, value => { if (!repositoriesLoading.value && repository.value?.source_metadata.source_kind === 'user_workcopy' && /^[0-9a-f]{40}([0-9a-f]{24})?$/.test(value) && value !== route.query.task_commit) void router.replace({query: {...route.query, repository: repoId.value, task_commit: value}}) })
</script>
