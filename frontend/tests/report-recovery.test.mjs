import test from 'node:test'
import assert from 'node:assert/strict'
import { createReportRecovery } from '../src/utils/report-recovery.mjs'

const flush = () => new Promise(resolve => setImmediate(resolve))
function fixture(read) {
  const timers = new Map(), reports = [], errors = [], loading = [], events = []
  let timerId = 0, callback, rejectStream, reads = 0, connects = 0
  const controller = createReportRecovery({
    read: () => { reads++; return read(reads) },
    connect: handler => { callback = handler; connects++; return new Promise((_, reject) => { rejectStream = reject }) },
    disconnect: () => rejectStream?.(Error('controlled stream abort')),
    onReport: value => reports.push(value), onEvent: value => events.push(value),
    onError: value => errors.push(value), onLoading: value => loading.push(value),
    describeError: error => `read failed: ${error.message}`,
    schedule: (fn, delay) => { const id = ++timerId; timers.set(id, { fn, delay }); return id },
    cancel: id => timers.delete(id), maxFailures: 3,
  })
  return { controller, timers, reports, errors, loading, events,
    get reads() { return reads }, get connects() { return connects },
    emit(event, data = {}) { callback({ event, data }) },
    async tick() { const [id, task] = timers.entries().next().value; timers.delete(id); task.fn(); await flush() },
    breakStream() { rejectStream(Error('controlled network failure')) },
  }
}

test('SSE starts while the initial report GET is still pending', async () => {
  let resolveRead
  const f = fixture(() => new Promise(resolve => { resolveRead = resolve }))
  f.controller.start()
  assert.equal(f.connects, 1)
  f.emit('progress', { stage: 'agent_started' })
  assert.equal(f.events[0].data.stage, 'agent_started')
  resolveRead({ status: 'processing' }); await flush()
  assert.equal(f.reports.length, 1)
  f.controller.stop()
})

test('initial timeout and subsequent network failure recover without resubmission', async () => {
  const f = fixture(async n => {
    if (n < 3) throw Error(n === 1 ? 'timeout' : 'network')
    return { status: n === 3 ? 'processing' : 'done', result: { content: 'saved' } }
  })
  f.controller.start(); await flush()
  assert.match(f.errors.at(-1), /自动恢复查询/)
  await f.tick(); await f.tick()
  assert.equal(f.reports.at(-1).status, 'processing')
  await f.tick()
  assert.equal(f.reports.at(-1).result.content, 'saved')
  assert.equal(f.errors.at(-1), '') // Intentional terminal stream abort is not a network failure.
  assert.equal(f.timers.size, 0)
  f.controller.stop()
})

test('stream disconnect falls back to saved reports and reconnects only while processing', async () => {
  const f = fixture(async n => ({ status: n < 3 ? 'processing' : 'partial' }))
  f.controller.start(); await flush(); f.breakStream(); await flush()
  assert.match(f.errors.at(-1), /不会重复提交/)
  await f.tick(); assert.equal(f.connects, 2)
  await f.tick(); assert.equal(f.reports.at(-1).status, 'partial')
  assert.equal(f.connects, 2)
  f.controller.stop()
})

test('done racing an existing read schedules another authoritative read', async () => {
  let resolveRead
  const f = fixture(n => n === 1 ? new Promise(resolve => { resolveRead = resolve }) : Promise.resolve({ status: 'failed', error: { code: 'MODEL_TIMEOUT' } }))
  f.controller.start(); f.emit('done', { report_saved: true })
  resolveRead({ status: 'processing' }); await flush(); await f.tick()
  assert.equal(f.reports.at(-1).status, 'failed')
  assert.equal(f.reports.at(-1).error.code, 'MODEL_TIMEOUT')
  assert.equal(f.timers.size, 0)
  f.controller.stop()
})

test('persistence failure stops and never overwrites uncertainty with a successful report', async () => {
  let resolveRead
  const f = fixture(() => new Promise(resolve => { resolveRead = resolve }))
  f.controller.start(); f.emit('done', { report_saved: false })
  resolveRead({ status: 'done' }); await flush()
  assert.match(f.errors.at(-1), /保存未确认/)
  assert.equal(f.reports.length, 0)
  assert.equal(f.timers.size, 0)
})

test('unmount and restart reject stale reads and stale stream events', async () => {
  let resolveOld
  const f = fixture(n => n === 1 ? new Promise(resolve => { resolveOld = resolve }) : Promise.resolve({ status: 'done', result: 'current' }))
  f.controller.start(); f.controller.stop(); f.emit('progress', { stage: 'stale' })
  f.controller.start(); await flush(); resolveOld({ status: 'failed' }); await flush()
  assert.equal(f.reports.length, 1)
  assert.equal(f.reports[0].result, 'current')
  assert.equal(f.events.length, 0)
  f.controller.stop()
})

test('authorization/not-found failures stop automatic requests', async () => {
  for (const status of [401, 403, 404]) {
    const f = fixture(async () => { throw Object.assign(Error('protected'), { response: { status } }) })
    f.controller.start(); await flush()
    assert.equal(f.timers.size, 0)
    assert.equal(f.reads, 1)
    assert.match(f.errors.at(-1), /protected/)
  }
})

test('repeated read failures are bounded and manual refresh can recover', async () => {
  let broken = true
  const f = fixture(async () => { if (broken) throw Error('unavailable'); return { status: 'done' } })
  f.controller.start(); await flush(); await f.tick(); await f.tick()
  assert.equal(f.reads, 3)
  assert.equal(f.timers.size, 0)
  assert.match(f.errors.at(-1), /不要重复提交/)
  broken = false; f.controller.start(); await flush()
  assert.equal(f.reports.at(-1).status, 'done')
  f.controller.stop()
})
