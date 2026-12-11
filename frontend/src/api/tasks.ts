import client from './client'
export const taskLabels: Record<string, string> = { auto: '统一任务入口', code_review: '代码审查', repo_qa: '代码库问答', test_gen: '测试生成', bug_locator: '缺陷定位', review_then_test: '审查 → 测试', general: '通用回复', clarify: '需要补充信息' }
export const statusLabels: Record<string, string> = { processing: '执行中', done: '已完成', partial: '部分完成', failed: '失败', interrupted: '已中断' }
export interface Repository { id: string; alias: string; index_status: string; indexed_commit: string | null; read_only?: boolean }
export type AgentSupport = 'professional' | 'partial' | 'unsupported'
export interface ModuleSupport { path: string; languages: string[]; relationship: string; agents: Record<string, AgentSupport>; evidence: string[]; limitations: string[] }
export interface ScopeScoring {
  policy_version: string; evidence_status: 'sufficient' | 'partial' | 'insufficient'; missing_evidence: string[];
  dimensions: Record<string, {score: number; basis: string; evidence: string[]}>;
  modules: ModuleSupport[]; score: number | null; grade: 'low' | 'medium' | 'high' | null;
  professional_tasks_allowed: boolean | null; recommendation: string;
}
export interface Assessment {
  commit: string; status: string; score: number | null; grade: string | null; scoring: ScopeScoring | null;
  technical_directions: string[]; stacks: string[]; related_content: string[]; unsupported_or_unknown: string[];
  task_scope: Record<string, string>; sampling_notes: string[];
  evidence: { id: number; path: string; start_line: number; end_line: number; technology: string; direction: string; basis: string; excerpt: string; content_hash: string }[];
}
export interface RepositoryIntake extends Repository {
  source_url: string | null;
  source_metadata: { source_kind?: string; repository_owner?: string; repository_name?: string; default_branch?: string; fetched_commit?: string; fetched_at?: string; created_at?: string; assessment?: Assessment; workspace_id?: string; current_commit?: string; pending_save?: {operation_id: string} | null; origin?: {repository_id: string; source_url: string; base_commit: string} };
}
export interface Workcopy extends RepositoryIntake { workspace_id: string; professional_tasks_enabled: boolean }
export interface WorkcopyFile { path: string; content: string; content_hash: string; commit: string | null; current_commit: string; editable: boolean }
export interface WorkcopyVersion { commit: string; parents: string[]; created_at: string; message: string }
export interface Source { repository: string; commit: string; file_path: string; symbol?: string; start_line: number; end_line: number; content_hash: string }
export interface Report { report_id: string; session_id: string; task_type: string; status: string; input: Record<string, unknown>; result: any; error: { code: string; message: string } | null; created_at: string; finished_at: string | null }
export const tasksApi = {
  repositories: () => client.get<{items: Repository[]}>('/repositories'),
  publicRepositories: () => client.get<{items: (Repository & {read_only: true; fixed_commit: string | null})[]}>('/repositories/public'),
  publicRepository: (id: string) => client.get<RepositoryIntake & {read_only: true}>(`/repositories/public/${encodeURIComponent(id)}`),
  workcopies: () => client.get<{items: Workcopy[]}>('/repositories/workcopies'),
  workcopy: (id: string) => client.get<Workcopy>(`/repositories/workcopies/${encodeURIComponent(id)}`),
  createWorkcopy: (id: string, base_commit: string) => client.post<Workcopy & {created: boolean}>(`/repositories/public/${encodeURIComponent(id)}/workcopy`, {base_commit}, {timeout: 150_000}),
  workcopyFiles: (id: string) => client.get<{items: {path: string; size: number; editable: boolean}[]; current_commit: string; dirty: boolean; pending_save: {operation_id: string} | null}>(`/repositories/workcopies/${encodeURIComponent(id)}/files`),
  workcopyFile: (id: string, path: string, commit?: string) => client.get<WorkcopyFile>(`/repositories/workcopies/${encodeURIComponent(id)}/file`, {params: {path, ...(commit ? {commit} : {})}}),
  saveDraft: (id: string, body: {path: string; content: string; expected_commit: string; expected_hash: string | null}) => client.put(`/repositories/workcopies/${encodeURIComponent(id)}/file`, body),
  deleteDraft: (id: string, body: {path: string; expected_commit: string; expected_hash: string}) => client.delete(`/repositories/workcopies/${encodeURIComponent(id)}/file`, {data: body}),
  workcopyVersions: (id: string) => client.get<{items: WorkcopyVersion[]; current_commit: string; base_commit: string; has_more: boolean}>(`/repositories/workcopies/${encodeURIComponent(id)}/versions`),
  saveWorkcopyVersion: (id: string, body: {expected_commit: string; operation_id: string; message: string}) => client.post<Workcopy & {commit: string}>(`/repositories/workcopies/${encodeURIComponent(id)}/versions`, body),
  workcopyDiff: (id: string, base?: string, head?: string) => client.get<{patch: string; changes: string[]; base_commit: string; head_commit: string | null}>(`/repositories/workcopies/${encodeURIComponent(id)}/diff`, {params: {...(base ? {base} : {}), ...(head ? {head} : {})}}),
  intake: (id: string) => client.get<RepositoryIntake>(`/repositories/${encodeURIComponent(id)}/intake`),
  registerGithub: (source_url: string, alias?: string) => client.post<RepositoryIntake>('/repositories/github', { source_url, ...(alias ? { alias } : {}) }, { timeout: 150_000 }),
  submit: (body: unknown) => client.post<{report_id: string; result_url: string; events_url: string}>('/unified/chat', body),
  list: (offset = 0) => client.get<{items: Report[]}>('/reports', { params: { limit: 20, offset } }),
  get: (id: string) => client.get<Report>(`/reports/${encodeURIComponent(id)}`),
  source: (source: Source) => client.get<{content: string}>(`/repositories/${encodeURIComponent(source.repository)}/source`, { params: { commit: source.commit, path: source.file_path, start_line: source.start_line, end_line: source.end_line } }),
  artifact: (id: string) => client.get<{content: string}>(`/reports/${encodeURIComponent(id)}/artifact`),
}
