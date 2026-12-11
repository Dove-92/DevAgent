<template>
  <div v-if="result" class="result-stack">
    <el-alert v-if="result.missing_fields?.length" type="warning" :closable="false" :title="`请补充或修正：${result.missing_fields.join('、')}`" />
    <div v-if="result.plan?.length" class="plan"><span v-for="(step,i) in result.plan" :key="step"><span v-if="i"> → </span>{{ taskLabels[step] }}</span></div>
    <section v-for="(step,index) in steps" :key="index" class="panel result-panel"><div class="panel-title"><span>{{ taskLabels[step.task_type] ?? step.task_type }}</span><span class="status" :class="step.status">{{ statusLabels[step.status] ?? step.status }}</span></div>
      <MarkdownRenderer :content="step.content || '暂无正文'" />
      <el-alert v-if="step.error" class="spaced" type="error" :closable="false" :title="`${step.error.code}：${step.error.message}`" />
      <div v-for="warning in step.warnings || []" :key="warning" class="warning-line">{{ warning }}</div>
      <template v-if="step.data?.dimensions"><div class="dimension-row"><span v-for="d in step.data.dimensions" :key="d.dimension" class="mini-card">{{ ({ defects:'缺陷',security:'安全',style:'规范' } as Record<string,string>)[d.dimension] }} · {{ statusLabels[d.status] }}<small>{{ d.findings.length }}项发现 / {{ Math.round(d.elapsed_ms) }}ms</small></span></div><div v-for="(finding,i) in step.data.findings" :key="i" class="finding"><span class="severity">{{ finding.kind === "defect" ? "缺陷/风险" : finding.kind === "suggestion" ? "改进建议" : "历史未分类" }} · {{ finding.severity }}</span><strong>{{ finding.location.file_path }} · {{ finding.location.side }}:{{ finding.location.start_line }}–{{ finding.location.end_line }}</strong><p>{{ finding.condition }}</p><pre>{{ finding.evidence }}</pre><p>建议：{{ finding.suggestion }}</p></div></template>
      <template v-if="step.data?.execution"><div class="dimension-row"><span class="mini-card">执行状态<strong>{{ step.data.execution.execution_status }}</strong></span><span v-for="label in ['passed','failed','errors','skipped']" :key="label" class="mini-card">{{ label }}<strong>{{ step.data.execution.counts?.[label] ?? '—' }}</strong></span></div><p class="muted">退出码：{{ step.data.execution.exit_code ?? '未执行/未确认' }} · 耗时 {{ step.data.execution.elapsed_ms ? (step.data.execution.elapsed_ms/1000).toFixed(2)+'s' : '—' }}</p><pre v-if="step.data.execution.log_summary">{{ step.data.execution.log_summary }}</pre><el-button v-if="step.data.artifact" @click="loadArtifact">查看生成的 pytest</el-button><ul><li v-for="(scenario,i) in step.data.scenarios" :key="i">{{ scenario.category }} · {{ scenario.description }} → {{ scenario.expected }}</li></ul></template>
      <template v-if="step.data?.context_sources?.length"><h3>审查参考源码（问题位置仍以 Diff 为准）</h3><button v-for="(source,i) in step.data.context_sources" :key="i" class="source-ref" @click="showSource(source)">{{ source.file_path }}:{{ source.start_line }}–{{ source.end_line }}<small>{{ source.symbol }} · {{ source.commit.slice(0,12) }}</small></button></template>
      <template v-if="step.data?.sources"><h3>来源引用</h3><button v-for="(source,i) in step.data.sources" :key="i" class="source-ref" @click="showSource(source)">[{{ i+1 }}] {{ source.file_path }}:{{ source.start_line }}–{{ source.end_line }}<small>{{ source.symbol }} · {{ source.commit.slice(0,12) }}</small></button></template>
      <template v-if="step.data?.candidates"><h3>候选原因与证据（非已确认根因）</h3><article v-for="(cause,i) in step.data.candidates" :key="i" class="finding"><button class="source-ref" @click="showSource(cause.location)">{{ cause.location.file_path }}:{{ cause.location.start_line }}–{{ cause.location.end_line }}</button><p>{{ cause.reason }}</p><p>建议：{{ cause.suggested_fix }}</p><p class="muted">仍需确认：{{ cause.uncertainty }}</p><button v-for="(source,j) in cause.evidence_refs" :key="j" class="source-ref" @click="showSource(source)">证据 {{ j+1 }} · {{ source.file_path }}:{{ source.start_line }}</button></article></template>
      <p v-for="limit in step.data?.limitations || []" :key="limit" class="warning-line">{{ limit }}</p>
      <el-collapse class="spaced"><el-collapse-item title="查看结构化结果"><pre>{{ JSON.stringify(step.data ?? step, null, 2) }}</pre></el-collapse-item></el-collapse>
    </section>
    <el-dialog v-model="dialog" :title="dialogTitle" width="min(900px, 94vw)"><el-alert v-if="error" :title="error" type="error" :closable="false" /><pre v-else v-loading="loading" class="source-code">{{ code }}</pre></el-dialog>
  </div>
</template>
<script setup lang="ts">
import { computed, ref } from 'vue'
import MarkdownRenderer from './chat/MarkdownRenderer.vue'
import { tasksApi, taskLabels, statusLabels, type Source } from '@/api/tasks'
import { errorMessage } from '@/api/client'
const props = defineProps<{ result: any; reportId: string }>()
const steps = computed(() => props.result?.steps?.length ? props.result.steps.map((s:any) => s.response) : [props.result])
const dialog = ref(false), dialogTitle = ref(''), code = ref(''), error = ref(''), loading = ref(false)
async function showSource(source: Source) { dialog.value = true; dialogTitle.value = `${source.file_path}:${source.start_line}–${source.end_line}`; error.value = ''; code.value = ''; loading.value = true; try { code.value = (await tasksApi.source(source)).data.content } catch(e) { error.value = errorMessage(e) } finally { loading.value = false } }
async function loadArtifact() { dialog.value = true; dialogTitle.value = 'test_generated.py'; error.value = ''; code.value = ''; loading.value = true; try { code.value = (await tasksApi.artifact(props.reportId)).data.content } catch(e) { error.value = errorMessage(e) } finally { loading.value = false } }
</script>
