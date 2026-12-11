import test from 'node:test'
import assert from 'node:assert/strict'
import { createSessionStorage } from '../src/utils/session.mjs'
import { createReportRecovery } from '../src/utils/report-recovery.mjs'

function fixture() {
  const data = new Map()
  const storage = { getItem: key => data.get(key), setItem: (key, value) => data.set(key, value) }
  let count = 0
  const generate = () => `00000000-0000-4000-8000-${String(++count).padStart(12, '0')}`
  return { storage, generate, sessions: createSessionStorage(storage, generate) }
}

test('first send, subsequent send, refresh and re-entry retain a session; new is explicit', () => {
  const f = fixture(), first = f.sessions.current('alice')
  assert.equal(f.sessions.current('alice'), first)
  const refreshed = createSessionStorage(f.storage, f.generate)
  assert.equal(refreshed.current('alice'), first)
  const next = refreshed.startNew('alice')
  assert.notEqual(next, first)
  assert.equal(refreshed.current('alice'), next)
})

test('authenticated report restores its original session and accounts stay separate', () => {
  const { sessions } = fixture(), alice = sessions.current('alice'), bob = sessions.current('bob')
  assert.notEqual(alice, bob)
  const old = '12345678-1234-4123-8123-123456789abc'
  sessions.restore('alice', old)
  assert.equal(sessions.current('alice'), old)
  assert.equal(sessions.current('bob'), bob)
  assert.throws(() => sessions.current(''), /登录/)
  assert.throws(() => sessions.restore('alice', 'bad'), /无效/)
})

test('repository switches isolate sessions; same repository and refresh preserve the session', () => {
  const f = fixture(), first = f.sessions.current('alice', 'repo-a')
  assert.equal(f.sessions.current('alice', 'repo-a'), first)
  assert.equal(f.sessions.repository('alice'), 'repo-a')
  const refreshed = createSessionStorage(f.storage, f.generate)
  assert.equal(refreshed.current('alice', 'repo-a'), first)
  const second = refreshed.current('alice', 'repo-b')
  assert.notEqual(second, first)
  assert.notEqual(refreshed.current('alice', null), second)
  assert.equal(refreshed.repository('alice'), null)
  assert.equal(refreshed.repository('bob'), null)
})

test('authenticated report restores both repository and session; new session retains chosen repository', () => {
  const f = fixture(), old = f.sessions.current('alice', 'repo-a')
  f.sessions.current('alice', 'repo-b')
  f.sessions.restore('alice', old, 'repo-a')
  assert.equal(f.sessions.current('alice', 'repo-a'), old)
  assert.equal(f.sessions.repository('alice'), 'repo-a')
  assert.notEqual(f.sessions.startNew('alice', 'repo-a'), old)
  assert.equal(f.sessions.repository('alice'), 'repo-a')
})

test('legacy unbound session is not silently reused for a selected repository', () => {
  const f = fixture(), old = '12345678-1234-4123-8123-123456789abc'
  f.sessions.restore('alice', old)
  assert.notEqual(f.sessions.current('alice', 'repo-a'), old)
  assert.equal(f.sessions.repository('alice'), 'repo-a')
})

test('report recovery, SSE disconnect and reconnect retain the report session without submitting', async () => {
  const f = fixture(), id = f.sessions.current('alice'), timers = []
  let disconnectStream, connects = 0
  const recovery = createReportRecovery({
    read: async () => ({ session_id: id, status: 'processing' }),
    connect: () => { connects++; return new Promise((_, reject) => { disconnectStream = reject }) },
    disconnect: () => disconnectStream?.(Error('abort')),
    onReport: report => f.sessions.restore('alice', report.session_id),
    onEvent() {}, onError() {}, onLoading() {}, describeError: e => e.message,
    schedule: fn => { timers.push(fn); return timers.length }, cancel() {},
  })
  recovery.start()
  await new Promise(resolve => setImmediate(resolve))
  disconnectStream(Error('network'))
  await new Promise(resolve => setImmediate(resolve))
  timers.shift()()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(connects, 2)
  assert.equal(f.sessions.current('alice'), id)
  recovery.stop()
})
