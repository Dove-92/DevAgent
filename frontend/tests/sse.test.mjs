import test from 'node:test'
import assert from 'node:assert/strict'
import { SSEParser } from '../src/utils/sse.mjs'
test('UTF-8 bytes and CRLF packet boundaries survive every split', () => {
  const raw = ': heartbeat\r\n\r\nevent: token\r\ndata: {"delta":"代码"}\r\n\r\nevent: done\ndata: {"report_saved":true}\n\n'
  const bytes = new TextEncoder().encode(raw)
  for (let split = 1; split < bytes.length; split++) {
    const events = [], decoder = new TextDecoder(), parser = new SSEParser(e => events.push(e))
    parser.feed(decoder.decode(bytes.slice(0,split), {stream:true}))
    parser.feed(decoder.decode(bytes.slice(split), {stream:true}) + decoder.decode())
    assert.deepEqual(events, [{event:'token',data:{delta:'代码'}},{event:'done',data:{report_saved:true}}])
  }
})
test('multiline JSON, comments and incomplete EOF do not fabricate done', () => {
  const events = [], parser = new SSEParser(e => events.push(e))
  parser.feed('event: progress\ndata: {"stage":\ndata: "started"}\n\n: ping\n\nevent: done\ndata: {')
  assert.deepEqual(events, [{event:'progress',data:{stage:'started'}}])
})
test('malformed and oversized input fails explicitly', () => {
  assert.throws(() => new SSEParser(()=>{}).feed('data: not-json\n\n'))
  assert.throws(() => new SSEParser(()=>{}).feed('x'.repeat(1024*1024+1)))
})
