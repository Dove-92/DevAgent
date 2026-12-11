<template>
  <section class="page-heading"><span class="eyebrow">HISTORY / 留下可复查的结果</span><div class="heading-row"><h1>历史报告</h1><el-button :loading="loading" @click="load(true)">刷新窗口</el-button></div><p>每轮结果独立保留，测试证据仅适用于该报告的实际目标，不代表整个仓库质量合格。</p></section>
  <el-alert v-if="error || filterError" :title="error || filterError" type="error" :closable="false" class="spaced" role="alert" />
  <section class="panel">
    <el-form label-position="top" @submit.prevent="applyFilter" inline>
      <el-form-item label="仓库 UUID"><el-input v-model="repositoryFilter" aria-label="历史仓库筛选" clearable /></el-form-item>
      <el-form-item label="工作副本 UUID"><el-input v-model="workspaceFilter" aria-label="历史工作副本筛选" clearable /></el-form-item>
      <el-form-item label="完整 Commit"><el-input v-model="commitFilter" aria-label="历史版本筛选" clearable /></el-form-item>
      <el-button native-type="submit">筛选已加载记录</el-button><RouterLink to="/reports" class="text-link">全部已加载记录</RouterLink>
    </el-form>
    <p role="status">已检查最近 {{ checked }} 条记录，去重后 {{ rows.length }} 条，当前匹配 {{ visibleRows.length }} 条。{{ more ? '当前历史窗口尚未完整加载，可能还有更早记录。' : '已到达本次分页读取末尾。' }}此处仅筛选已加载窗口，不是完整历史搜索。</p>
    <el-table :data="visibleRows" v-loading="loading" @row-click="open" class="history-table">
      <el-table-column label="实际任务" min-width="140"><template #default="{row}"><strong>{{ actualTaskTypes(row).map(t => taskLabels[t] ?? t).join(' → ') }}</strong><small class="table-id">{{ row.report_id.slice(0,8) }}</small></template></el-table-column>
      <el-table-column label="状态" width="110"><template #default="{row}"><span class="status" :class="row.status">{{ statusLabels[row.status] }}</span></template></el-table-column>
      <el-table-column label="仓库 / 工作副本 / Commit" min-width="240"><template #default="{row}"><template v-if="!reportBinding(row).error"><div>仓库：{{ reportBinding(row).repository || '未保存' }}</div><div>副本：{{ reportBinding(row).workspace || '未保存/非工作副本' }}</div><div>版本：{{ reportBinding(row).commit || '未保存' }}</div></template><span v-else>{{ reportBinding(row).error }} 关联未确认</span></template></el-table-column>
      <el-table-column label="本轮测试证据" min-width="260"><template #default="{row}">
        <p v-if="!testEvidence(row).length">{{ row.status === 'processing' ? '尚未获得执行证据' : '无已保存的 TestGen 执行证据' }}</p>
        <article v-for="(item,i) in testEvidence(row)" :key="i"><strong>{{ item.label }}</strong><p>目标：{{ item.target }}</p><p>passed {{ item.counts?.passed ?? '—' }} · failed {{ item.counts?.failed ?? '—' }} · errors {{ item.counts?.errors ?? '—' }} · skipped {{ item.counts?.skipped ?? '—' }} · exit {{ item.exit_code ?? '未确认' }}</p><p v-if="item.error">{{ item.error }}</p><el-collapse @click.stop><el-collapse-item title="执行证据及产物"><pre>{{ item.log || '无已保存执行日志' }}</pre><p>{{ item.artifact ? '原报告内可查看测试代码' : '无已保存测试代码引用' }}</p><RouterLink :to="`/reports/${row.report_id}`">打开原始 Report ↗</RouterLink></el-collapse-item></el-collapse></article>
      </template></el-table-column>
      <el-table-column label="提交时间" min-width="165"><template #default="{row}">{{ new Date(row.created_at).toLocaleString() }}</template></el-table-column>
      <el-table-column label="操作" width="100"><template #default="{row}"><RouterLink :to="`/reports/${row.report_id}`" class="text-link" @click.stop>查看 ↗</RouterLink></template></el-table-column>
    </el-table>
    <el-empty v-if="!loading && !visibleRows.length" :description="more ? '已加载窗口内暂无匹配记录，可继续加载更早历史。' : '本次已读取记录中没有匹配报告。'" />
    <el-button :disabled="loading || !more" :loading="loading" @click="load(false)">主动加载更早20条</el-button>
  </section>
</template>
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { tasksApi, taskLabels, statusLabels, type Report } from '@/api/tasks'
import { errorMessage } from '@/api/client'
import { actualTaskTypes, reportBinding, testEvidence, reportMatches, readWorkcopyLocation, mergeReportPage } from '@/utils/repository.mjs'
const router = useRouter(), route = useRoute(), rows = ref<Report[]>([]), checked = ref(0), loading = ref(false), more = ref(true), error = ref(''), filterError = ref('')
const repositoryFilter = ref(''), workspaceFilter = ref(''), commitFilter = ref('')
const filter = computed(() => { try { return readWorkcopyLocation(route.query) } catch { return null } })
const visibleRows = computed(() => filter.value ? rows.value.filter(r => reportMatches(r, filter.value!)) : [])
let epoch = 0, disposed = false
async function load(reset: boolean) {
  if (loading.value && !reset || !more.value && !reset) return
  const current = ++epoch
  if (reset) { rows.value = []; checked.value = 0; more.value = true }
  loading.value = true; error.value = ''
  try {
    const page = (await tasksApi.list(checked.value)).data.items
    if (disposed || current !== epoch) return
    rows.value = mergeReportPage(rows.value, page); checked.value += page.length; more.value = page.length === 20
  } catch(e) { if (!disposed && current === epoch) error.value = errorMessage(e) }
  finally { if (current === epoch) loading.value = false }
}
function applyFilter() {
  try { const query = {repository: repositoryFilter.value.trim(), workspace: workspaceFilter.value.trim(), task_commit: commitFilter.value.trim()}; readWorkcopyLocation(query); filterError.value = ''; void router.push({query}) }
  catch(e) { filterError.value = errorMessage(e) }
}
function readFilter() {
  try { const q = readWorkcopyLocation(route.query); repositoryFilter.value = q.repository; workspaceFilter.value = q.workspace; commitFilter.value = q.task_commit; filterError.value = '' }
  catch(e) { filterError.value = errorMessage(e) }
}
function open(row: Report) { void router.push(`/reports/${row.report_id}`) }
watch(() => route.query, readFilter, {immediate: true})
onMounted(() => { void load(true) })
onBeforeUnmount(() => { disposed = true; epoch++ })
</script>
<style scoped>
article p { margin: 5px 0; } pre { max-height: 220px; overflow: auto; white-space: pre-wrap; } .el-table { overflow-wrap: anywhere; }
</style>
