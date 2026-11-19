<template><section class="page-heading task-heading"><span class="eyebrow">DEVAGENT / 研发任务</span><h1>{{ taskLabels[task] }}<span class="agent-badge">{{ agentDetails[task].label }}</span></h1><p>{{ descriptions[task] }}</p></section>
  <div class="task-grid"><section class="panel"><div class="panel-title"><span>任务材料</span><span class="mono muted">01 / 输入</span></div>
    <el-alert v-if="error" type="error" :title="error" :closable="false" class="spaced" role="alert" />
    <el-form label-position="top" @submit.prevent="submit">
      <el-form-item v-if="task === 'auto'" label="执行方式"><el-select v-model="mode" aria-label="执行方式"><el-option label="自动识别任务" value="auto" /><el-option label="先审查，再生成测试" value="review_then_test" /></el-select></el-form-item>
      <el-form-item v-if="task === 'auto' && mode === 'auto'" label="你希望完成什么？"><el-input v-model="message" aria-label="任务需求" type="textarea" :rows="4" maxlength="4000" placeholder="例如：请解释这个项目的签名校验流程" /></el-form-item>
      <el-form-item label="代码仓库"><el-select v-model="repoId" aria-label="代码仓库" placeholder="选择已登记的本地仓库" clearable @change="selectRepo"><el-option v-for="repo in repos" :key="repo.id" :label="`${repo.alias} · ${indexLabels[repo.index_status] ?? repo.index_status}`" :value="repo.id" /></el-select><small v-if="!repos.length" class="hint">尚无可选仓库。可先提交 Diff 或问候；仓库登记与索引请按 README 在本机完成。</small></el-form-item>
      <el-form-item v-if="task === 'auto' && mode === 'auto'" label="补充材料类型"><el-select v-model="material" aria-label="补充材料类型"><el-option label="无需补充材料" value="" /><el-option v-for="key in ['code_review','repo_qa','test_gen','bug_locator']" :key="key" :value="key" :label="taskLabels[key]" /></el-select></el-form-item>
      <template v-if="kind === 'code_review' || mode === 'review_then_test'"><el-form-item label="Git Diff"><el-input v-model="patch" aria-label="Git Diff" type="textarea" :rows="9" placeholder="粘贴 diff --git ... 格式的变更" class="code-input" /><label class="file-picker">或读取本地 .diff / .patch 文件<input aria-label="上传 Diff" type="file" accept=".diff,.patch,.txt" @change="readDiff" /></label></el-form-item><small class="hint">仅分析所提供的 Diff；上限256KiB、20个文件、4000行变更。</small></template>
      <el-form-item v-if="kind === 'repo_qa'" label="代码问题"><el-input v-model="question" aria-label="代码问题" type="textarea" :rows="5" maxlength="4000" placeholder="可用反引号注明文件或符号，例如 `normalize_username`" /></el-form-item>
      <template v-if="['test_gen','bug_locator'].includes(kind) || mode === 'review_then_test'"><el-form-item :label="kind === 'bug_locator' ? '固定 Commit（可选，留空使用 HEAD）' : '固定 Commit'"><el-input v-model="commit" aria-label="固定 Commit" placeholder="完整40或64位小写SHA" class="code-input" /></el-form-item></template>
      <template v-if="kind === 'test_gen' || mode === 'review_then_test'"><el-form-item label="目标文件"><el-input v-model="path" aria-label="目标文件" placeholder="例如 accounts.py" /></el-form-item><el-form-item label="函数或类（可选）"><el-input v-model="symbol" aria-label="函数或类" placeholder="例如 AccountStore.create" /></el-form-item><el-form-item label="预期行为"><el-input v-model="expected" aria-label="预期行为" type="textarea" :rows="4" maxlength="4000" placeholder="说明正常、边界及异常情况下应当发生什么" /></el-form-item><small class="hint">使用固定 Python 3.11 basic 环境，在禁网 Docker 中执行一次；不自动修复失败测试。</small></template>
      <el-form-item v-if="kind === 'bug_locator'" label="异常与日志"><el-input v-model="traceback" aria-label="异常与日志" type="textarea" :rows="10" placeholder="粘贴 Traceback 或错误日志，最多64KiB" class="code-input" /></el-form-item>
      <div class="form-footer"><span class="muted">材料与检索片段可能发送至已配置模型服务</span><el-button type="primary" native-type="submit" :loading="loading">提交任务 →</el-button></div>
    </el-form></section><aside><div class="panel help-panel"><span class="eyebrow">任务指南</span><h3>{{ agentDetails[task].title }}</h3><div class="capability-tags"><span v-for="tag in agentDetails[task].tags" :key="tag">{{ tag }}</span></div><ol><li>选择任务与代码范围</li><li>查看真实执行进度</li><li>核对报告与来源证据</li></ol><div class="divider"></div><p>「部分完成」和「失败」也会保留。报告状态表示流程结果，不代表代码一定没有问题。</p><RouterLink to="/reports" class="text-link">查看历史报告 ↗</RouterLink></div></aside></div>
</template>
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { tasksApi, taskLabels, type Repository } from '@/api/tasks'
import { errorMessage } from '@/api/client'
const props = defineProps<{task: string}>(), router = useRouter()
const descriptions: Record<string,string> = { auto: '一个入口，协调四类研发任务。明确的材料让协作更有效。', code_review: '从缺陷、安全和规范三个维度审查变更。', repo_qa: '基于固定版本的代码证据回答问题，保留文件与行号。', test_gen: '理解目标、生成 pytest，并在隔离环境中验证。', bug_locator: '沿异常线索检索代码，给出带证据的候选原因。' }
const indexLabels: Record<string, string> = { not_indexed: '未索引', indexing: '索引中', ready: '索引就绪', failed: '索引失败' }
const agentDetails: Record<string, { label: string; title: string; tags: string[] }> = {
  auto: { label: 'WORKSPACE', title: '输入明确，结果有据。', tags: ['四类任务', '组合工作流'] },
  code_review: { label: 'CODE REVIEW', title: '让每次变更，经得起审查。', tags: ['规范检查', '潜在缺陷', '安全风险'] },
  repo_qa: { label: 'REPO QA', title: '从代码中找答案。', tags: ['混合检索', '精排', '来源引用'] },
  test_gen: { label: 'TEST GEN', title: '让测试真正运行。', tags: ['pytest', '隔离执行', '结果校验'] },
  bug_locator: { label: 'BUG LOCATOR', title: '沿着证据，缩小问题范围。', tags: ['异常线索', '代码检索', '候选原因'] },
}
const mode = ref('auto'), material = ref(''), repoId = ref(''), repos = ref<Repository[]>([])
const message = ref(''), patch = ref(''), question = ref(''), commit = ref(''), path = ref(''), symbol = ref(''), expected = ref(''), traceback = ref(''), error = ref(''), loading = ref(false)
const kind = computed(() => props.task === 'auto' ? material.value : props.task)
const sessionId = crypto.randomUUID()
function selectRepo() { commit.value = repos.value.find(r => r.id === repoId.value)?.indexed_commit ?? '' }
async function readDiff(event: Event) { const file = (event.target as HTMLInputElement).files?.[0]; if (!file) return; if (file.size > 256*1024) { error.value = 'Diff 超过256KiB。'; return }; patch.value = await file.text() }
function payload(type: string): Record<string,unknown> {
  if (type === 'code_review') { if (!patch.value.trim() || new TextEncoder().encode(patch.value).length > 256*1024) throw Error('请提供不超过256KiB的Diff。'); return { patch: patch.value } }
  if (!type) return {}
  if (!repoId.value) throw Error('请选择代码仓库。')
  if (type === 'repo_qa') { if (!(question.value || message.value).trim()) throw Error('请输入代码问题。'); return { question: question.value || message.value } }
  if (commit.value && !/^[0-9a-f]{40}([0-9a-f]{24})?$/.test(commit.value)) throw Error('Commit应为完整40或64位小写SHA。')
  if (type === 'bug_locator') { if (!traceback.value.trim() || new TextEncoder().encode(traceback.value).length > 65536) throw Error('请提供不超过64KiB的异常日志。'); return { traceback: traceback.value, ...(commit.value ? { commit: commit.value } : {}) } }
  if (!commit.value || !path.value.trim() || !expected.value.trim()) throw Error('请填写Commit、目标文件和预期行为。')
  return { commit: commit.value, path: path.value.trim(), ...(symbol.value.trim() ? { symbol: symbol.value.trim() } : {}), expected_behavior: expected.value, profile: 'python311-basic' }
}
async function submit() { if (loading.value) return; error.value = ''; try {
  if (props.task === 'auto' && mode.value === 'auto' && !message.value.trim()) throw Error('请输入任务需求。')
  const taskType = props.task === 'auto' ? mode.value : props.task
  const body = { session_id: sessionId, task_type: taskType, ...(repoId.value ? { repo_id: repoId.value } : {}), ...(message.value ? { message: message.value } : {}), payload: taskType === 'review_then_test' ? { code_review: payload('code_review'), test_gen: payload('test_gen') } : payload(kind.value) }
  loading.value = true; const { data } = await tasksApi.submit(body); await router.push(`/reports/${data.report_id}`)
} catch(e) { error.value = errorMessage(e) } finally { loading.value = false } }
onMounted(async () => { try { repos.value = (await tasksApi.repositories()).data.items } catch(e) { error.value = errorMessage(e) } })
</script>
