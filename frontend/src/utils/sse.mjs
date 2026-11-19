/** Packet parser shared by fetch reader and Node's built-in tests. */
export class SSEParser {
  buffer = ''
  constructor(onEvent) { this.onEvent = onEvent }
  feed(text) {
    this.buffer += text
    if (this.buffer.length > 1024 * 1024) throw Error('SSE事件超过大小限制')
    let match
    while ((match = /\r?\n\r?\n/.exec(this.buffer))) {
      const packet = this.buffer.slice(0, match.index)
      this.buffer = this.buffer.slice(match.index + match[0].length)
      let event = 'message'
      const data = []
      for (const line of packet.split(/\r?\n/)) {
        if (line.startsWith(':')) continue
        const colon = line.indexOf(':')
        if (colon < 0) continue
        const key = line.slice(0, colon)
        const value = line.slice(colon + 1).replace(/^ /, '')
        if (key === 'event') event = value
        if (key === 'data') data.push(value)
      }
      if (data.length) this.onEvent({ event, data: JSON.parse(data.join('\n')) })
    }
  }
}
