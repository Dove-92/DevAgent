<template>
  <section aria-label="工作副本编辑" class="workcopy-editor">
    <h3>文件、草稿与正式版本</h3>
    <el-alert v-if="error" :title="error" type="error" :closable="false" role="alert" />
    <p v-if="notice" role="status">{{ notice }}</p>
    <p>当前正式 Commit：<span class="mono">{{ currentCommit }}</span> · <span role="status">{{ draftStatus(treeLoading, dirty) }}</span></p>
    <p>任务选定版本：<span class="mono">{{ taskCommit || '未确认' }}</span> · 文件查看版本：{{ loadedPath ? (loadedCommit || '服务器草稿') : '尚未打开文件' }}</p>
    <p v-if="unsaved" class="warning-line">当前文本尚未保存到服务器，离开前请保存草稿。</p>
    <RouterLink :to="{path: '/reports', query: {repository: repository.id, workspace: repository.source_metadata.workspace_id}}" class="text-link">查看本副本任务 ↗</RouterLink>
    <p class="hint">编辑仅限独立副本内普通 Python / Markdown 文件；其他文件可查看，许可证保持只读。未保存到服务器的输入不会出现在 Diff 中。</p>
    <div class="editor-controls">
      <el-select v-model="browsePath" aria-label="工作副本文件" placeholder="选择目录中的文件" :disabled="busy" @change="chooseFile"><el-option v-for="file in files" :key="file.path" :label="`${file.path} · ${file.size}B${file.editable ? '' : ' · 只读'}`" :value="file.path" /></el-select>
      <el-button :disabled="busy" @click="refresh">刷新目录与版本</el-button>
    </div>
    <div class="editor-controls">
      <el-input v-model="newPath" aria-label="新文件相对路径" placeholder="例如 experiments/probe.py" :disabled="busy" />
      <el-button :disabled="busy || Boolean(pendingOperation)" @click="createFile">创建文件</el-button>
    </div>
    <div class="editor-controls">
      <el-select v-model="selectedVersion" aria-label="查看文件版本" :disabled="busy"><el-option label="当前草稿" value="" /><el-option v-for="version in versions" :key="version.commit" :label="`${version.commit.slice(0, 12)} · ${version.message.slice(0, 60)}`" :value="version.commit" /></el-select>
      <el-button :disabled="busy || !loadedPath" @click="readSelected">读取所选版本</el-button>
    </div>
    <p v-if="loadedPath">{{ loadedPath }} · {{ loadedCommit ? `正式版本 ${loadedCommit}` : '服务器草稿' }}</p>
    <el-input v-model="content" aria-label="工作副本代码" type="textarea" :rows="16" class="code-input" :readonly="Boolean(loadedCommit) || !editable || Boolean(pendingOperation)" :disabled="busy || !loadedPath" />
    <div class="editor-controls">
      <el-button :disabled="busy || !loadedPath || !editable || Boolean(loadedCommit) || Boolean(pendingOperation)" @click="saveFile">保存草稿</el-button>
      <el-popconfirm title="删除此草稿文件？未保存到正式版本的内容无法恢复。" @confirm="deleteFile"><template #reference><el-button :disabled="busy || !loadedPath || !editable || Boolean(loadedCommit) || Boolean(pendingOperation)">删除文件</el-button></template></el-popconfirm>
      <el-button v-if="loadedCommit" :disabled="busy || !editable || Boolean(pendingOperation)" @click="restoreFile">将此历史文件恢复为草稿</el-button>
    </div>
    <el-input v-model="versionMessage" aria-label="正式版本说明" maxlength="1000" placeholder="描述这次保存的修改" :disabled="busy" />
    <el-button :disabled="busy || (!dirty && !pendingOperation)" @click="saveVersion">{{ pendingOperation ? '继续完成未结束的版本保存' : '确认保存正式版本（Git Commit）' }}</el-button>
    <details><summary>历史正式版本（最多最近100条）</summary><p v-if="hasMore" class="hint">还有更早版本，当前接口只返回最近100条。</p><ul><li v-for="version in versions" :key="version.commit"><span class="mono">{{ version.commit }}</span> · {{ version.created_at }} · {{ version.message }} <RouterLink :to="{path: '/reports', query: {repository: repository.id, workspace: repository.source_metadata.workspace_id, task_commit: version.commit}}">查看该版本任务 ↗</RouterLink></li></ul></details>
    <p v-if="!versionReady" class="warning-line">任务版本尚未核验；不在最近100条内时，需要真实历史文件证据，不能自动改用最新版本。</p>
    <el-select aria-label="任务正式版本" :model-value="taskCommit" @update:model-value="emit('taskVersion', $event)"><el-option v-for="version in versions" :key="version.commit" :label="`${version.commit.slice(0, 12)} · ${version.message}`" :value="version.commit" /></el-select>
    <div class="editor-controls">
      <el-select v-model="diffBase" aria-label="Diff基准正式版本" :disabled="busy"><el-option v-for="version in versions" :key="version.commit" :label="version.commit.slice(0, 12)" :value="version.commit" /></el-select>
      <el-select v-model="diffHead" aria-label="Diff目标版本" :disabled="busy"><el-option label="当前已保存草稿" value="" /><el-option v-for="version in versions" :key="version.commit" :label="version.commit.slice(0, 12)" :value="version.commit" /></el-select>
      <el-button :disabled="busy || Boolean(pendingOperation)" @click="showDiff">查看 Git Diff</el-button>
      <el-button :disabled="busy || !diffHead || !diffBase" @click="reviewDiff">使用两个正式版本的 Diff 审查</el-button>
    </div>
    <pre v-if="changes.length" aria-label="修改文件列表">{{ changes.join('\n') }}</pre>
    <pre v-if="diffVisible" aria-label="真实Git Diff" class="code-preview">{{ patch || '所选范围无差异' }}</pre>
  </section>
</template>
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { tasksApi, type RepositoryIntake, type WorkcopyVersion } from '@/api/tasks'
import { errorMessage } from '@/api/client'
import { draftStatus, type WorkcopyLocation } from '@/utils/repository.mjs'
const props = defineProps<{repository: RepositoryIntake; taskCommit: string; fileLocation: WorkcopyLocation | null}>()
const emit = defineEmits<{updated: []; taskVersion: [commit: string]; review: [patch: string, commit: string]; fileLocation: [location: {file: string; file_commit: string}]; unsaved: [value: boolean]; versionReady: [value: boolean]}>()
const files = ref<{path: string; size: number; editable: boolean}[]>([]), versions = ref<WorkcopyVersion[]>([])
const currentCommit = ref(props.repository.source_metadata.current_commit ?? ''), dirty = ref<boolean | null>(null), treeLoading = ref(true), pendingOperation = ref(''), hasMore = ref(false)
const browsePath = ref(''), loadedPath = ref(''), newPath = ref(''), content = ref(''), originalContent = ref(''), contentHash = ref<string | null>(null)
const selectedVersion = ref(''), loadedCommit = ref(''), editable = ref(false), versionMessage = ref(''), operation = ref('')
const diffBase = ref(''), diffHead = ref(''), patch = ref(''), changes = ref<string[]>([]), diffVisible = ref(false)
const busy = ref(false), error = ref(''), notice = ref('')
const unsaved = computed(() => !loadedCommit.value && content.value !== originalContent.value)
function discardInput() { content.value = originalContent.value }
defineExpose({discardInput})
const locationFailed = ref(false)
const versionReady = computed(() => !treeLoading.value && dirty.value !== null && !locationFailed.value && Boolean(props.taskCommit) && (versions.value.some(v => v.commit === props.taskCommit) || loadedCommit.value === props.taskCommit))
watch(unsaved, value => emit('unsaved', value), {flush: 'sync'})
watch(versionReady, value => emit('versionReady', value), {immediate: true})
let disposed = false, locationPending = false
onBeforeUnmount(() => { disposed = true })
function requireSavedInput() { if (content.value !== originalContent.value && !loadedCommit.value) throw Error('请先保存当前输入为草稿，避免丢失未保存内容。') }
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await action() } catch(e) { if (!disposed) error.value = errorMessage(e) } finally { busy.value = false; if (locationPending && !disposed) void restoreLocation() }
}
async function refreshData() {
  // Both reads use the same nonblocking repository lock.
  treeLoading.value = true; dirty.value = null
  try {
    const tree = await tasksApi.workcopyFiles(props.repository.id)
    const history = await tasksApi.workcopyVersions(props.repository.id)
    if (disposed) return
    files.value = tree.data.items; versions.value = history.data.items; currentCommit.value = tree.data.current_commit; hasMore.value = history.data.has_more
    dirty.value = tree.data.dirty; pendingOperation.value = tree.data.pending_save?.operation_id ?? ''
    if (!diffBase.value || !history.data.items.some(v => v.commit === diffBase.value)) diffBase.value = currentCommit.value
  } finally { treeLoading.value = false }
}
async function loadFile(path: string, commit = '') {
  const {data} = await tasksApi.workcopyFile(props.repository.id, path, commit || undefined)
  if (disposed) return
  if (commit && data.commit !== commit) throw Error('历史文件返回版本与请求不一致，不能替换为当前版本。')
  loadedPath.value = data.path; browsePath.value = data.path; loadedCommit.value = commit
  content.value = data.content; originalContent.value = data.content; contentHash.value = data.content_hash
  currentCommit.value = data.current_commit; editable.value = data.editable
  selectedVersion.value = commit
  if (!files.value.some(f => f.path === data.path)) files.value.push({path: data.path, size: new TextEncoder().encode(data.content).length, editable: false})
}
function publishFileLocation() { emit('fileLocation', {file: loadedPath.value, file_commit: loadedCommit.value}) }
async function restoreLocation() {
  locationPending = true
  if (busy.value) return
  await run(async () => {
    locationPending = false
    const location = props.fileLocation
    if (!location || location.repository !== props.repository.id) return
    locationFailed.value = false
    if (!location.file) { loadedPath.value = ''; browsePath.value = ''; content.value = ''; originalContent.value = ''; loadedCommit.value = ''; selectedVersion.value = ''; return }
    if (loadedPath.value === location.file && loadedCommit.value === location.file_commit) return
    requireSavedInput()
    try { await loadFile(location.file, location.file_commit) }
    catch(e) { locationFailed.value = true; loadedPath.value = ''; browsePath.value = ''; content.value = ''; originalContent.value = ''; throw e }
    if (props.fileLocation?.file !== location.file || props.fileLocation?.file_commit !== location.file_commit) locationPending = true
  })
}
async function refresh() { await run(async () => { requireSavedInput(); await refreshData(); if (loadedPath.value) await loadFile(loadedPath.value, loadedCommit.value) }) }
async function chooseFile() { await run(async () => { try { requireSavedInput(); await loadFile(browsePath.value, selectedVersion.value); locationFailed.value = false; publishFileLocation() } catch(e) { browsePath.value = loadedPath.value; throw e } }) }
async function readSelected() { await run(async () => { requireSavedInput(); await loadFile(loadedPath.value, selectedVersion.value); locationFailed.value = false; publishFileLocation() }) }
async function saveFile() { await run(async () => {
  await tasksApi.saveDraft(props.repository.id, {path: loadedPath.value, content: content.value, expected_commit: currentCommit.value, expected_hash: contentHash.value})
  await loadFile(loadedPath.value); await refreshData(); notice.value = '草稿已保存到你的副本；尚未产生新正式版本。'
}) }
async function createFile() { await run(async () => {
  requireSavedInput(); const path = newPath.value.trim()
  if (!path) throw Error('请输入新文件的相对路径。')
  await tasksApi.saveDraft(props.repository.id, {path, content: '', expected_commit: currentCommit.value, expected_hash: null})
  selectedVersion.value = ''; await refreshData(); await loadFile(path); publishFileLocation(); newPath.value = ''; notice.value = '新文件已作为草稿创建。'
}) }
async function deleteFile() { await run(async () => {
  requireSavedInput()
  if (!contentHash.value) return
  await tasksApi.deleteDraft(props.repository.id, {path: loadedPath.value, expected_commit: currentCommit.value, expected_hash: contentHash.value})
  loadedPath.value = ''; browsePath.value = ''; content.value = ''; originalContent.value = ''; contentHash.value = null
  publishFileLocation()
  await refreshData(); notice.value = '文件已从草稿删除，已有正式版本仍保留。'
}) }
async function restoreFile() { await run(async () => {
  let hash: string | null = null
  try { hash = (await tasksApi.workcopyFile(props.repository.id, loadedPath.value)).data.content_hash }
  catch(e) { if ((e as any)?.response?.data?.error?.code !== 'WORKCOPY_FILE_NOT_FOUND') throw e }
  await tasksApi.saveDraft(props.repository.id, {path: loadedPath.value, content: content.value, expected_commit: currentCommit.value, expected_hash: hash})
  selectedVersion.value = ''; await loadFile(loadedPath.value); publishFileLocation(); await refreshData(); notice.value = '历史文件已恢复为草稿，Git历史没有重置。'
}) }
async function saveVersion() { await run(async () => {
  requireSavedInput()
  if (!versionMessage.value.trim() && !pendingOperation.value) throw Error('请输入版本说明。')
  operation.value = pendingOperation.value || operation.value || crypto.randomUUID()
  const {data} = await tasksApi.saveWorkcopyVersion(props.repository.id, {expected_commit: currentCommit.value, operation_id: operation.value, message: versionMessage.value || '继续完成已确认保存'})
  operation.value = ''; currentCommit.value = data.commit; diffBase.value = data.commit; selectedVersion.value = ''; loadedCommit.value = ''
  await refreshData(); if (loadedPath.value) { await loadFile(loadedPath.value); publishFileLocation() }
  notice.value = `正式版本已保存：${data.commit}`; versionMessage.value = ''; emit('updated')
}) }
async function showDiff() { await run(async () => {
  const {data} = await tasksApi.workcopyDiff(props.repository.id, diffBase.value || undefined, diffHead.value || undefined)
  if (!disposed) { patch.value = data.patch; changes.value = data.changes; diffVisible.value = true }
}) }
async function reviewDiff() { await run(async () => {
  const {data} = await tasksApi.workcopyDiff(props.repository.id, diffBase.value, diffHead.value)
  if (!disposed && data.head_commit) emit('review', data.patch, data.head_commit)
}) }
watch(() => [props.fileLocation?.file, props.fileLocation?.file_commit], () => { void restoreLocation() })
onMounted(() => { void run(async () => { await refreshData(); locationPending = true }) })
</script>
<style scoped>
.workcopy-editor { padding: 12px 0; overflow-wrap: anywhere; }
.editor-controls { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0; }
.editor-controls > .el-select, .editor-controls > .el-input { flex: 1; min-width: 200px; }
.code-preview { max-height: 450px; overflow: auto; white-space: pre-wrap; }
</style>
