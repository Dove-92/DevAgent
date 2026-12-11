<template>
  <section class="repository-assessment" aria-label="仓库审核结果">
    <h3>{{ repository.alias }} <el-tag v-if="repository.read_only">平台公共 · 只读</el-tag> <el-tag>{{ access.state === 'legacy' ? '已有授权仓库' : gradeLabels[access.state] ?? '待补充证据' }}</el-tag></h3>
    <dl class="repository-facts">
      <dt>来源地址</dt><dd>{{ repository.source_url ?? '旧仓库未登记来源地址' }}</dd>
      <dt>固定 Commit</dt><dd class="mono">{{ repository.source_metadata.fetched_commit ?? repository.indexed_commit ?? '未登记固定版本' }}</dd>
      <template v-if="repository.source_metadata.default_branch"><dt>默认分支</dt><dd>{{ repository.source_metadata.default_branch }}</dd></template>
    </dl>
    <template v-if="assessment">
      <el-alert :type="access.state === 'low' ? 'error' : access.state === 'high' ? 'success' : 'warning'" :title="access.reason" :closable="false" show-icon />
      <p v-if="access.state === 'medium'" class="warning-line">部分内容由专业 Agent 处理，其他内容可能依赖通用大模型，准确性和处理能力存在限制。不会因部分模块不相关而拒绝整个仓库。</p>
      <p v-if="access.state === 'high'" class="hint">可进入专业任务流程；审核表示潜在支持范围，不承诺所有技术栈和任务均能执行成功。</p>
      <p><strong>技术方向：</strong>{{ assessment.technical_directions.join('、') || '尚未识别' }}</p>
      <p><strong>主要技术栈：</strong>{{ assessment.stacks.join('、') || '尚未识别' }}</p>
      <p><strong>整体符合度：</strong>{{ access.state === 'pending' ? '待补充证据，暂无正式评分或等级' : `${scoring?.score} / 100 · ${gradeLabels[access.state]}` }}</p>
      <p><strong>证据充分性：</strong>{{ evidenceLabels[scoring?.evidence_status ?? ''] ?? '尚未确认' }}</p>
      <ul v-if="scoring?.missing_evidence.length"><li v-for="item in scoring.missing_evidence" :key="item">{{ item }}</li></ul>
      <template v-if="access.state !== 'pending' && scoring">
        <table class="assessment-table" aria-label="四维评分"><thead><tr><th>维度 / 权重</th><th>后端分数</th><th>判断依据</th></tr></thead><tbody>
          <tr v-for="dimension in dimensions" :key="dimension.key"><th>{{ dimension.label }} / {{ dimension.weight }}</th><td>{{ scoring.dimensions[dimension.key]?.score ?? '未返回' }}</td><td>{{ scoring.dimensions[dimension.key]?.basis }}<details><summary>依据文件</summary><ul><li v-for="item in scoring.dimensions[dimension.key]?.evidence ?? []" :key="item">{{ item }}</li></ul></details></td></tr>
        </tbody></table>
      </template>
      <details><summary>技术模块与四个 Agent 的能力范围（{{ scoring?.modules.length ?? 0 }}）</summary>
        <div class="assessment-scroll"><table class="assessment-table" aria-label="模块能力"><thead><tr><th>模块 / 技术</th><th v-for="agent in agents" :key="agent">{{ taskLabels[agent] }}</th><th>依据与限制</th></tr></thead><tbody>
          <tr v-for="module in scoring?.modules ?? []" :key="module.path"><th>{{ module.path }}<small class="hint">{{ module.languages.join('、') }} · {{ relationships[module.relationship] ?? module.relationship }}</small></th><td v-for="agent in agents" :key="agent">{{ supportLabels[module.agents[agent]] ?? '未确认' }}</td><td><ul><li v-for="item in [...module.evidence, ...module.limitations]" :key="item">{{ item }}</li></ul></td></tr>
        </tbody></table></div><p class="hint">以上为后端模块级潜在能力；任务仍受实际源码、Diff、语言及执行环境限制。</p>
      </details>
      <details><summary>相关内容、不支持内容及审核证据</summary>
        <h4>支持范围相关内容</h4><ul><li v-for="item in assessment.related_content" :key="item">{{ item }}</li></ul>
        <h4>不支持或尚未确认</h4><ul><li v-for="item in assessment.unsupported_or_unknown" :key="item">{{ item }}</li></ul>
        <h4>原始任务能力说明（采集时记录）</h4><ul><li v-for="(value, agent) in assessment.task_scope" :key="agent">{{ taskLabels[agent] ?? agent }}：{{ value }}</li></ul>
        <p class="hint">旧审核文字可能保留索引前置条件；当前动态仓库问答与定位可使用已核验的固定源码，执行结果以本轮 Report 为准。</p>
        <h4>源码与文档证据</h4><article v-for="item in assessment.evidence" :key="item.id"><p class="mono">{{ item.path }}:{{ item.start_line }}–{{ item.end_line }} · {{ item.basis }}</p><pre>{{ item.excerpt }}</pre></article>
        <h4>采样边界</h4><ul><li v-for="item in assessment.sampling_notes" :key="item">{{ item }}</li></ul>
      </details>
    </template>
    <p v-else-if="access.state === 'legacy'" class="hint">旧仓库没有动态审核结果，保持原有任务流程与权限校验，不补造历史评分。</p>
    <el-alert v-else :title="access.reason" type="warning" :closable="false" />
  </section>
</template>
<script setup lang="ts">
import { computed } from 'vue'
import { taskLabels, type RepositoryIntake } from '@/api/tasks'
import { repositoryAccess } from '@/utils/repository.mjs'
const props = defineProps<{ repository: RepositoryIntake }>()
const assessment = computed(() => props.repository.source_metadata.assessment)
const scoring = computed(() => assessment.value?.scoring)
const access = computed(() => repositoryAccess(props.repository))
const agents = ['code_review', 'repo_qa', 'test_gen', 'bug_locator']
const gradeLabels: Record<string, string> = { low: '低符合度 · 拒绝专业任务', medium: '中间符合度 · 部分支持', high: '高符合度' }
const evidenceLabels: Record<string, string> = { sufficient: '充分', partial: '部分充分', insufficient: '不足' }
const supportLabels: Record<string, string> = { professional: '专业支持', partial: '部分支持', unsupported: '暂不支持' }
const relationships: Record<string, string> = { specialist: '专业相关', general_development: '通用研发', nontechnical: '非技术', unknown: '未确认' }
const dimensions = [{key:'D',label:'D 领域与工程相关性',weight:'30%'},{key:'T',label:'T 技术栈适配',weight:'25%'},{key:'P',label:'P 项目结构可理解性',weight:'20%'},{key:'A',label:'A 任务适配性',weight:'25%'}]
</script>
<style scoped>
.repository-assessment { margin: 14px 0 24px; padding: 16px; border: 1px solid #d7e4f0; border-radius: 8px; overflow-wrap: anywhere; }
.repository-facts { display: grid; grid-template-columns: 92px minmax(0, 1fr); gap: 8px; font-size: 13px; }
dd { margin: 0; } dt { color: #6a8096; } small { display: block; }
details { margin-top: 16px; } summary { cursor: pointer; font-weight: 600; }
.assessment-scroll { overflow: auto; max-height: 440px; }
.assessment-table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 12px; }
th, td { text-align: left; padding: 8px; border: 1px solid #d7e4f0; vertical-align: top; }
ul { padding-left: 20px; } pre { white-space: pre-wrap; font-size: 12px; }
</style>
