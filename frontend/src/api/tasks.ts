import client from './client'
export const taskLabels: Record<string, string> = { auto: '统一任务入口', code_review: '代码审查', repo_qa: '代码库问答', test_gen: '测试生成', bug_locator: '缺陷定位', review_then_test: '审查 → 测试', general: '通用回复', clarify: '需要补充信息' }
export const statusLabels: Record<string, string> = { processing: '执行中', done: '已完成', partial: '部分完成', failed: '失败', interrupted: '已中断' }
export interface Repository { id: string; alias: string; index_status: string; indexed_commit: string | null }
export interface Source { repository: string; commit: string; file_path: string; symbol?: string; start_line: number; end_line: number; content_hash: string }
export interface Report { report_id: string; session_id: string; task_type: string; status: string; input: Record<string, unknown>; result: any; error: { code: string; message: string } | null; created_at: string; finished_at: string | null }
export const tasksApi = {
  repositories: () => client.get<{items: Repository[]}>('/repositories'),
  submit: (body: unknown) => client.post<{report_id: string; result_url: string; events_url: string}>('/unified/chat', body),
  list: (offset = 0) => client.get<{items: Report[]}>('/reports', { params: { limit: 20, offset } }),
  get: (id: string) => client.get<Report>(`/reports/${encodeURIComponent(id)}`),
  source: (source: Source) => client.get<{content: string}>(`/repositories/${encodeURIComponent(source.repository)}/source`, { params: { commit: source.commit, path: source.file_path, start_line: source.start_line, end_line: source.end_line } }),
  artifact: (id: string) => client.get<{content: string}>(`/reports/${encodeURIComponent(id)}/artifact`),
}
