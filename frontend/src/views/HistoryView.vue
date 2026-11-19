<template><section class="page-heading"><span class="eyebrow">HISTORY / 留下可复查的结果</span><div class="heading-row"><h1>历史报告</h1><el-button :loading="loading" @click="load">刷新</el-button></div><p>审查发现、代码证据与测试结果，都在这里。</p></section>
  <el-alert v-if="error" :title="error" type="error" :closable="false" class="spaced" role="alert" />
  <section class="panel"><el-table :data="rows" v-loading="loading" @row-click="open" class="history-table"><el-table-column label="任务" min-width="150"><template #default="{row}"><strong>{{ taskLabels[row.task_type] ?? row.task_type }}</strong><small class="table-id">{{ row.report_id.slice(0,8) }}</small></template></el-table-column><el-table-column label="状态" width="120"><template #default="{row}"><span class="status" :class="row.status">{{ statusLabels[row.status] }}</span></template></el-table-column><el-table-column label="提交时间" min-width="170"><template #default="{row}">{{ new Date(row.created_at).toLocaleString() }}</template></el-table-column><el-table-column label="操作" width="100"><template #default="{row}"><RouterLink :to="`/reports/${row.report_id}`" class="text-link" @click.stop>查看 ↗</RouterLink></template></el-table-column></el-table><el-empty v-if="!loading && !rows.length" description="还没有报告，从一个任务开始。" /><div class="pagination"><el-button :disabled="offset === 0 || loading" @click="page(-20)">上一页</el-button><span class="muted">第 {{ offset/20+1 }} 页</span><el-button :disabled="rows.length < 20 || loading" @click="page(20)">下一页</el-button></div></section>
</template>
<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { tasksApi, taskLabels, statusLabels, type Report } from '@/api/tasks'
import { errorMessage } from '@/api/client'
const router = useRouter(), rows = ref<Report[]>([]), offset = ref(0), loading = ref(false), error = ref('')
async function load() { loading.value = true; error.value = ''; try { rows.value = (await tasksApi.list(offset.value)).data.items } catch(e) { error.value = errorMessage(e) } finally { loading.value = false } }
function page(delta: number) { offset.value += delta; void load() }
function open(row: Report) { void router.push(`/reports/${row.report_id}`) }
onMounted(load)
</script>
