// Fetch authenticated SSE events and decode packets across network chunk boundaries.
import { ref, onBeforeUnmount } from 'vue'
import { useAuthStore } from '@/stores/auth'
import router from '@/router'
import { apiBase } from '@/api/client'
import { SSEParser, type SSEEvent } from '@/utils/sse.mjs'
export function useSSEChat() {
  const isStreaming = ref(false)
  let controller: AbortController | null = null
  function disconnect() { controller?.abort(); controller = null; isStreaming.value = false }
  async function connect(id: string, onEvent: (event: SSEEvent) => void) {
    disconnect()
    const current = new AbortController(); controller = current
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined
    let sawDone = false
    isStreaming.value = true
    try {
      const auth = useAuthStore()
      const response = await fetch(`${apiBase}/reports/${encodeURIComponent(id)}/events`, { headers: { Authorization: `Bearer ${auth.token}` }, signal: current.signal })
      if (response.status === 401) { auth.logout(); void router.replace('/login'); throw Error('登录已失效') }
      if (!response.ok || !response.body) throw Object.assign(Error(`实时连接失败（${response.status}）`), { status: response.status })
      reader = response.body.getReader()
      const decoder = new TextDecoder()
      const parser = new SSEParser(event => {
        if (event.data.report_id !== id) return
        if (event.event === 'done') sawDone = true
        onEvent(event)
      })
      while (!sawDone) { const value = await reader.read(); if (value.done) break; parser.feed(decoder.decode(value.value, { stream: true })) }
      parser.feed(decoder.decode())
      return sawDone
    } finally {
      if (reader) { await reader.cancel().catch(() => {}); reader.releaseLock() }
      if (controller === current) { controller = null; isStreaming.value = false }
    }
  }
  onBeforeUnmount(disconnect)
  return { isStreaming, connect, disconnect }
}
