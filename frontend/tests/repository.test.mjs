import test from 'node:test'
import assert from 'node:assert/strict'
import { repositoryAccess, reportRepository, workcopyLabel, readWorkcopyLocation, reportBinding, actualTaskTypes, reportWorkcopyLocation, testEvidence, reportMatches, mergeReportPage, draftStatus } from '../src/utils/repository.mjs'

test('workcopy is explicitly view-only in this batch', () => {
  const access = repositoryAccess({source_metadata: {source_kind: 'user_workcopy'}})
  assert.equal(access.allowed, false)
  assert.equal(access.state, 'workcopy')
  assert.match(access.reason, /尚未开放/)
})

test('workcopy task entry requires explicit server enablement and uses saved versions', () => {
  const access = repositoryAccess({professional_tasks_enabled: true, source_metadata: {source_kind: 'user_workcopy'}})
  assert.equal(access.allowed, true)
  assert.match(access.reason, /正式 Commit/)
  assert.match(access.reason, /草稿不参与/)
})

function repo(grade, score, evidence = 'sufficient') {
  return { source_url: 'https://github.com/example/repo', source_metadata: { source_kind: 'public_github', assessment: {
    status: evidence === 'sufficient' ? 'scored' : 'awaiting_evidence',
    scoring: { evidence_status: evidence, score, grade, professional_tasks_allowed: grade == null ? null : grade !== 'low', recommendation: '后端原始建议' },
  } } }
}
test('backend low, medium, high decisions are displayed without recalculating scores', () => {
  for (const [grade, score, allowed] of [['low', 29.99, false], ['medium', 30, true], ['medium', 69, true], ['high', 70, true]]) {
    assert.deepEqual(repositoryAccess(repo(grade, score)), { allowed, state: grade, reason: '后端原始建议' })
  }
})
test('missing, partial and insufficient evidence never becomes a zero-score refusal or permission', () => {
  for (const value of [null, repo(null, null, 'partial'), repo(null, null, 'insufficient'), repo('high', null), {source_metadata:{source_kind:'public_github'}}]) {
    const result = repositoryAccess(value)
    assert.equal(result.allowed, false); assert.equal(result.state, 'pending')
  }
})
test('only explicit legacy records keep original flow; malformed public records fail closed', () => {
  assert.equal(repositoryAccess({ source_url: null, source_metadata: {} }).state, 'legacy')
  assert.equal(repositoryAccess({ source_url: 'https://github.com/example/repo', source_metadata: {} }).allowed, false)
  assert.equal(repositoryAccess(repo('high', 80)).allowed, true)
  const value = repo('high', 80); value.source_metadata.assessment.scoring.professional_tasks_allowed = false
  assert.equal(repositoryAccess(value).allowed, false)
})
test('report repository comes from saved input or executed step, never current UI selection', () => {
  assert.equal(reportRepository({input:{repo_id:'a'}}), 'a')
  assert.equal(reportRepository({input:{payload:{test_gen:{repo_id:'a'}}}}), 'a')
  assert.equal(reportRepository({input:{},result:{steps:[{input:{repo_id:'b'}}]}}), 'b')
  assert.equal(reportRepository({input:{},result:{kind:'general'}}), null)
  assert.throws(() => reportRepository({input:{repo_id:'a'},result:{steps:[{input:{repo_id:'b'}}]}}), /不同仓库/)
})

const repository = '7193f6dd-143b-41cf-816e-87c6c99fc00c', other = '55b357b4-7eb2-42db-8edc-56d55536d597'
const workspace = '71e5e35d-f7da-4da5-902f-30fcbc5b7ec0', commit = 'a'.repeat(40), old = 'b'.repeat(40)
const saved = () => ({report_id: 'one', task_type: 'auto', status: 'done', input: {repo_id: repository, payload: {commit}, repository_snapshot: {repository_id: repository, workspace_id: workspace, commit}}, result: {task_type: 'repo_qa'}})
const execution = state => ({execution_status: state, counts: {passed: 5, failed: state === 'test_failed' ? 1 : 0, errors: 0, skipped: 0}, exit_code: state === 'test_failed' ? 1 : 0, log_summary: 'actual pytest log'})
test('M1 labels distinguish workspaces and retain actual source and formal commit', () => {
  const a = {alias: 'internal', workspace_id: workspace, source_metadata: {origin: {source_url: 'https://github.com/pallets/itsdangerous'}, current_commit: commit}}
  assert.match(workcopyLabel(a), /pallets\/itsdangerous/); assert.match(workcopyLabel(a), /71e5e35d/); assert.match(workcopyLabel(a), /aaaaaaaaaaaa/)
  assert.notEqual(workcopyLabel(a), workcopyLabel({...a, workspace_id: other}))
})
test('M1 loading and failed reads never claim a clean draft', () => {
  assert.match(draftStatus(true, false), /读取中/); assert.match(draftStatus(false, null), /未确认/)
  assert.match(draftStatus(false, true), /已落盘/); assert.equal(draftStatus(false, false), '无草稿修改')
})
test('M2 filtering requires matching repository even for identical SHA', () => {
  const r = saved()
  assert.equal(reportMatches(r, {repository, workspace, task_commit: commit}), true)
  assert.equal(reportMatches(r, {repository: other, task_commit: commit}), false)
  assert.equal(reportMatches(r, {repository, task_commit: old}), false)
  assert.equal(reportMatches(r, {repository, workspace: other}), false)
})
test('M2 paging deduplicates only report IDs and keeps repeated runs at one commit', () => {
  const first = saved(), next = {...saved(), report_id: 'two'}, updated = {...first, status: 'partial'}
  const rows = mergeReportPage([first], [updated, next])
  assert.equal(rows.length, 2); assert.equal(rows[0].status, 'partial'); assert.equal(rows[1].report_id, 'two')
})
test('M2 real executed task types supersede automatic submission label', () => {
  assert.deepEqual(actualTaskTypes(saved()), ['repo_qa'])
  assert.deepEqual(actualTaskTypes({...saved(), result: {kind: 'general'}}), ['general'])
  assert.deepEqual(actualTaskTypes({...saved(), result: {kind: 'clarify'}}), ['clarify'])
  assert.deepEqual(actualTaskTypes({...saved(), status: 'processing', result: null}), ['auto'])
  assert.deepEqual(actualTaskTypes({...saved(), result: {steps: [{response: {task_type: 'code_review'}}, {response: {task_type: 'test_gen'}}]}}), ['code_review', 'test_gen'])
})
test('M3 saved snapshot opens its exact commit and known file, never current HEAD', () => {
  const r = saved(); r.input.payload.path = 'src/module.py'; r.input.payload.commit = old; r.input.repository_snapshot.commit = old
  const location = reportWorkcopyLocation(r)
  assert.equal(location.task_commit, old); assert.equal(location.file_commit, old); assert.equal(location.file, 'src/module.py')
  assert.equal(location.repository, repository); assert.equal(location.workspace, workspace)
})
test('M3 missing, malformed and conflicting bindings do not create a guessed return link', () => {
  assert.equal(reportWorkcopyLocation({input: {repo_id: repository, payload: {commit}}}), null)
  for (const change of [r => r.input.repo_id = other, r => r.input.payload.commit = old, r => r.input.repository_snapshot.workspace_id = 'bad']) {
    const r = saved(); change(r); assert.equal(reportWorkcopyLocation(r), null); assert.ok(reportBinding(r).error)
  }
})
test('M3 invalid file hint is omitted without losing a complete version binding', () => {
  const r = saved(); r.input.payload.path = '../secret.py'
  const location = reportWorkcopyLocation(r)
  assert.equal(location.file, ''); assert.equal(location.task_commit, commit)
})
test('M4 query preserves task and file versions independently across serialization', () => {
  const query = {repository, workspace, task_commit: old, file: 'src/file.py', file_commit: commit}
  assert.deepEqual(readWorkcopyLocation(Object.fromEntries(new URLSearchParams(query))), query)
  assert.equal(readWorkcopyLocation({repository, file: 'file.py'}).file_commit, '')
})
test('M4 invalid, duplicate, incomplete and unsafe navigation values are rejected', () => {
  for (const q of [{repository: [repository, other]}, {repository: 'bad'}, {repository, task_commit: 'HEAD'}, {repository, task_commit: commit.toUpperCase()}, {task_commit: commit}, {repository, file_commit: commit}]) assert.throws(() => readWorkcopyLocation(q))
  for (const file of ['../secret', '/root/file', 'C:/secret', 'a\\b', 'a/./b', 'a//b', 'a/../b', 'a\u0000b']) assert.throws(() => readWorkcopyLocation({repository, file}))
})
test('M5 done, general, clarify and review-only never become test passes', () => {
  for (const result of [{kind: 'general'}, {kind: 'clarify'}, {task_type: 'code_review', status: 'done'}, {task_type: 'repo_qa'}]) assert.deepEqual(testEvidence({...saved(), result}), [])
})
test('M5 Review partial and TestGen passed remain separate from report status', () => {
  const r = {...saved(), status: 'partial', result: {steps: [{response: {task_type: 'code_review', status: 'partial'}}, {input: {path: 'code.py', symbol: 'f', profile: 'python311-basic'}, response: {task_type: 'test_gen', status: 'done', data: {execution: execution('passed'), artifact: {name: 'test_generated.py'}}}}]}}
  const [e] = testEvidence(r)
  assert.equal(e.state, 'passed'); assert.equal(e.counts.passed, 5); assert.equal(e.counts.failed, 0); assert.equal(e.exit_code, 0)
  assert.match(e.target, /code.py.*f.*python311/); assert.equal(e.log, 'actual pytest log'); assert.equal(e.artifact, true)
})
test('M5 test failure preserves all actual counts and exit code', () => {
  const r = saved(); r.result = {task_type: 'test_gen', data: {execution: execution('test_failed')}}
  const [e] = testEvidence(r); assert.equal(e.state, 'test_failed'); assert.equal(e.counts.failed, 1); assert.equal(e.exit_code, 1)
})
test('M5 generation failure differs from failed pytest and absent execution evidence', () => {
  const base = saved()
  const failure = testEvidence({...base, result: {task_type: 'test_gen', error: {code: 'INVALID_GENERATION_OR_TIMEOUT', message: 'validation failed'}}})[0]
  assert.equal(failure.state, 'generation_failed'); assert.equal(failure.counts, null); assert.equal(failure.exit_code, null)
  assert.equal(testEvidence({...base, result: {task_type: 'test_gen', status: 'failed', error: {code: 'UNKNOWN', message: 'unknown'}}})[0].state, 'unverified')
  assert.equal(testEvidence({...base, result: {task_type: 'test_gen', data: {execution: {execution_status: 'syntax_failed'}}}})[0].state, 'syntax_failed')
})
test('M5 generated, timeout and environment errors do not become passed', () => {
  for (const state of ['generated', 'timeout', 'environment_error', 'unverified']) {
    const r = saved(); r.result = {task_type: 'test_gen', data: {execution: {execution_status: state}}}
    const e = testEvidence(r)[0]; assert.equal(e.state, state); assert.notEqual(e.label, '本轮测试通过'); assert.equal(e.counts, null)
  }
})
test('M5 a passed label still requires saved counts and successful execution evidence', () => {
  for (const data of [{execution_status: 'passed'}, {...execution('passed'), exit_code: 1}, {...execution('passed'), counts: {passed: 0, failed: 0, errors: 0, skipped: 0}}]) {
    const r = saved(); r.result = {task_type: 'test_gen', data: {execution: data}}
    assert.equal(testEvidence(r)[0].state, 'unverified')
  }
})
