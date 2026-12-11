// Recover only reads/streams. This controller never submits a task.
export function createReportRecovery({ read, connect, disconnect, onReport, onEvent,
  onError, onLoading, describeError, schedule = setTimeout, cancel = clearTimeout,
  interval = 3000, maxFailures = 6 }) {
  let epoch = 0, stopped = true, terminal = false, timer, reading = false, streaming = false
  let failures = 0, readAgain = false
  function stop() {
    epoch++; stopped = true; cancel(timer); timer = undefined; disconnect()
  }
  function later(delay = interval) {
    cancel(timer)
    if (!stopped && !terminal) timer = schedule(() => { void refresh() }, delay)
  }
  function fatal(error) {
    return [401, 403, 404].includes(error?.response?.status ?? error?.status)
  }
  async function stream() {
    if (stopped || terminal || streaming) return
    const current = epoch
    streaming = true
    try {
      await connect(event => {
        if (stopped || terminal || current !== epoch) return
        onEvent(event)
        if (event.event === 'done') {
          if (event.data.report_saved === false) {
            stop()
            onLoading(false)
            onError('报告保存未确认，请保留任务ID并检查后端；不要重复提交任务。')
          } else void refresh()
        }
      })
    } catch (error) {
      if (stopped || terminal || current !== epoch) return
      if (fatal(error)) { stop(); onLoading(false); onError(describeError(error)); return }
      onError('实时连接暂时中断，正在查询已保存状态；不会重复提交任务。')
    } finally {
      if (current === epoch) streaming = false
    }
  }
  async function refresh() {
    if (stopped || terminal) return
    if (reading) { readAgain = true; return }
    const current = epoch
    reading = true; onLoading(true)
    try {
      const report = await read()
      if (stopped || current !== epoch) return
      failures = 0; onReport(report); onError('')
      terminal = report.status !== 'processing'
      if (terminal) { cancel(timer); disconnect() }
      else { later(); void stream() }
    } catch (error) {
      if (stopped || current !== epoch) return
      failures++
      if (fatal(error) || failures >= maxFailures) {
        stop()
        onError(fatal(error) ? describeError(error) :
          '暂时无法确认报告状态。请保留任务ID，稍后刷新或到历史报告核对；不要重复提交任务。')
        onLoading(false)
      } else {
        onError(`${describeError(error)} 正在自动恢复查询，任务可能仍在执行；不要重复提交。`)
        later(Math.min(interval * 2 ** (failures - 1), 15000))
      }
    } finally {
      if (current === epoch) {
        reading = false; onLoading(false)
        if (readAgain) { readAgain = false; later(0) }
      }
    }
  }
  function start() {
    stop(); stopped = false; terminal = false; reading = false; streaming = false
    failures = 0; readAgain = false
    void stream(); void refresh()
  }
  return { start, stop }
}
