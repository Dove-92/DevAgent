// UI guidance only. The backend rechecks owner, assessment and snapshot on every task.
export function repositoryAccess(repository) {
  const metadata = repository?.source_metadata
  if (!repository) return { allowed: false, state: 'pending', reason: '正在读取仓库审核信息，请稍后。' }
  if (metadata?.source_kind === 'user_workcopy') return { allowed: repository.professional_tasks_enabled === true, state: 'workcopy', reason: repository.professional_tasks_enabled === true ? '任务只读取选定的正式 Commit；草稿不参与执行，后端会重新核查该版本的范围审核。' : '尚未开放专业任务，请先完成正式版本保存并重新读取副本。' }
  if (metadata && Object.keys(metadata).length === 0 && !repository.source_url) return { allowed: true, state: 'legacy', reason: '' }
  const assessment = metadata?.assessment, scoring = assessment?.scoring
  if (metadata?.source_kind !== 'public_github' || assessment?.status !== 'scored' || scoring?.evidence_status !== 'sufficient' || !Number.isFinite(scoring?.score) || scoring?.grade == null) {
    return { allowed: false, state: 'pending', reason: '审核证据尚未充分，暂不能执行专业任务。请查看缺失项，补充仓库资料后重新获取。' }
  }
  if (scoring.professional_tasks_allowed === false && scoring.grade === 'low') return { allowed: false, state: 'low', reason: scoring.recommendation }
  if (scoring.professional_tasks_allowed === true && ['medium', 'high'].includes(scoring.grade)) return { allowed: true, state: scoring.grade, reason: scoring.recommendation }
  return { allowed: false, state: 'pending', reason: '审核结果尚未确认，请重新读取仓库信息。' }
}

export function reportRepository(report) {
  const input = report?.input ?? {}
  const ids = [input.repo_id, input.payload?.repo_id, input.payload?.code_review?.repo_id, input.payload?.test_gen?.repo_id,
    ...(report?.result?.steps ?? []).map(step => step.input?.repo_id)].filter(Boolean)
  const unique = [...new Set(ids)]
  if (unique.length > 1) throw Error('报告包含不同仓库，无法安全恢复会话。')
  return unique[0] ?? null
}

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const sha = /^[0-9a-f]{40}([0-9a-f]{24})?$/
export function workcopyLabel(copy) {
  const source = copy.source_metadata?.origin?.source_url ?? copy.source_url
  const name = /^https:\/\/github\.com\/([^/?#]+\/[^/?#]+)\/?$/.exec(source ?? '')?.[1] ?? copy.alias
  return `${name} · 我的副本 ${(copy.workspace_id ?? copy.source_metadata?.workspace_id ?? '').slice(0, 8)} · ${(copy.source_metadata?.current_commit ?? '').slice(0, 12) || '版本未确认'}`
}

// Query values are navigation intent, never authorization or filesystem paths.
export function readWorkcopyLocation(query) {
  const keys = ['repository', 'workspace', 'task_commit', 'file', 'file_commit']
  const value = Object.fromEntries(keys.map(key => {
    const v = query[key]
    if (v != null && typeof v !== 'string') throw Error('定位参数不能重复。')
    return [key, v ?? '']
  }))
  if (value.repository && !uuid.test(value.repository) || value.workspace && !uuid.test(value.workspace)) throw Error('仓库或工作副本 ID 无效。')
  for (const key of ['task_commit', 'file_commit']) if (value[key] && !sha.test(value[key])) throw Error('版本必须是完整的小写 Commit SHA。')
  if (value.file && (value.file.length > 500 || value.file.startsWith('/') || /[\\:\x00-\x1f\x7f]/.test(value.file) || value.file.split('/').some(p => !p || p === '.' || p === '..'))) throw Error('文件必须是安全的相对路径。')
  if ((value.task_commit || value.file || value.workspace) && !value.repository || value.file_commit && !value.file) throw Error('源码定位参数不完整。')
  return value
}

export function reportBinding(report) {
  const snapshot = report?.input?.repository_snapshot
  try {
    const repo = reportRepository(report)
    const payload = report?.input?.payload ?? {}
    const commits = [snapshot?.commit, payload.commit, payload.context_commit, payload.code_review?.context_commit, payload.test_gen?.commit,
      ...(report?.result?.steps ?? []).flatMap(s => [s.input?.commit, s.input?.context_commit])].filter(Boolean)
    if (snapshot?.repository_id && repo && snapshot.repository_id !== repo || new Set(commits).size > 1) throw Error('报告仓库或版本绑定不一致。')
    const repository = snapshot?.repository_id ?? repo ?? '', commit = commits[0] ?? '', workspace = snapshot?.workspace_id ?? ''
    readWorkcopyLocation({repository, workspace, task_commit: commit})
    return {repository, workspace, commit, complete: Boolean(snapshot && repository && workspace && commit), error: ''}
  } catch(e) { return {repository: '', workspace: '', commit: '', complete: false, error: e.message} }
}

export function actualTaskTypes(report) {
  const result = report?.result
  if (result?.steps?.length) return [...new Set(result.steps.map(s => s.response?.task_type ?? s.task_type).filter(Boolean))]
  if (result?.task_type) return [result.task_type]
  if (['general', 'clarify'].includes(result?.kind)) return [result.kind]
  return [report?.task_type ?? 'auto']
}

export function reportWorkcopyLocation(report) {
  const binding = reportBinding(report)
  if (!binding.complete || binding.error) return null
  const result = report.result, steps = result?.steps?.length ? result.steps : [{input: report.input?.payload, response: result}]
  const paths = steps.flatMap(s => {
    const data = s.response?.data
    return [s.input?.path, ...(data?.sources ?? []).filter(v => v.repository === binding.repository && v.commit === binding.commit).map(v => v.file_path)]
  }).filter(Boolean)
  const location = {repository: binding.repository, workspace: binding.workspace, task_commit: binding.commit}
  if (paths[0]) {
    try { return readWorkcopyLocation({...location, file: paths[0], file_commit: binding.commit}) } catch { /* Keep the verified report binding, omit an invalid file hint. */ }
  }
  return readWorkcopyLocation(location)
}

export function testEvidence(report) {
  const result = report?.result
  const steps = result?.steps?.length ? result.steps : [{input: report?.input?.payload, response: result}]
  const evidence = []
  for (const step of steps) {
    const response = step.response
    if ((response?.task_type ?? (report?.task_type === 'test_gen' ? 'test_gen' : '')) !== 'test_gen') continue
    const execution = response?.data?.execution
    let state = execution?.execution_status
    const counts = execution?.counts
    if (state === 'passed' && (execution.exit_code !== 0 || !counts || counts.passed < 1 || counts.failed !== 0 || counts.errors !== 0)) state = 'unverified'
    const generatedFailure = response?.error?.code === 'INVALID_GENERATION_OR_TIMEOUT' || state === 'syntax_failed'
    const labels = {passed: '本轮测试通过', test_failed: '本轮测试失败', generated: '已生成，尚未获得执行证据', syntax_failed: '测试生成失败（语法检查未通过）', environment_error: '测试环境异常', timeout: '测试执行超时', unverified: '尚未获得执行证据'}
    evidence.push({state: state ?? (generatedFailure ? 'generation_failed' : 'unverified'),
      label: labels[state] ?? (generatedFailure ? '测试生成失败或生成超时' : '尚未获得执行证据'), counts: execution?.counts ?? null,
      exit_code: execution?.exit_code ?? null, target: [step.input?.path, step.input?.symbol, step.input?.profile].filter(Boolean).join(' · ') || '目标未保存',
      log: execution?.log_summary ?? '', error: response?.error ? `${response.error.code}：${response.error.message}` : '', artifact: Boolean(response?.data?.artifact)})
  }
  // A generation error can precede any structured response at the automatic entry.
  if (!evidence.length && report?.error?.code === 'INVALID_GENERATION_OR_TIMEOUT') evidence.push({state: 'generation_failed', label: '测试生成失败或生成超时', counts: null, exit_code: null, target: '目标未保存', log: '', error: report.error.message, artifact: false})
  return evidence
}

export function reportMatches(report, location) {
  const b = reportBinding(report)
  if (!location.repository && !location.workspace && !location.task_commit) return true
  return !b.error && (!location.repository || b.repository === location.repository) && (!location.workspace || b.workspace === location.workspace) && (!location.task_commit || b.commit === location.task_commit)
}

export function mergeReportPage(previous, page) {
  return [...new Map([...previous, ...page].map(report => [report.report_id, report])).values()]
}

export function draftStatus(loading, dirty) {
  return loading ? '草稿状态读取中…' : dirty == null ? '草稿状态未确认' : dirty ? '有已落盘草稿（尚未保存正式版本）' : '无草稿修改'
}
