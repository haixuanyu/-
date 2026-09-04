import test from 'node:test'
import assert from 'node:assert/strict'

import { generateNewsAnalysisStream } from '../src/map/mapApi.js'

test('AI 资讯分析客户端解码分片 SSE 并逐段回调模型文本', async () => {
  const previousWindow = globalThis.window
  globalThis.window = { setTimeout, clearTimeout }
  try {
    const encoder = new TextEncoder()
    const chunks = [
      'event: status\ndata: {"status":"generating","message":"开始"}\n\n',
      'event: token\ndata: {"text":"总体"}\n\nevent: token\ndata: {"text":"态势"}\n\n',
      'event: complete\ndata: {"result":{"status":"available","analysis":{"overview":"总体态势"}}}\n\n',
    ].map((chunk) => encoder.encode(chunk))
    const events = []
    let request = null
    const response = new Response(new ReadableStream({
      start(controller) {
        chunks.forEach((chunk) => controller.enqueue(chunk))
        controller.close()
      },
    }), { headers: { 'content-type': 'text/event-stream' } })

    const result = await generateNewsAnalysisStream(2, 10, false, {
      fetchImpl: async (path, options) => {
        request = [path, options]
        return response
      },
      onEvent: (event) => events.push(event),
    })

    assert.equal(result.analysis.overview, '总体态势')
    assert.deepEqual(events.filter((event) => event.event === 'token').map((event) => event.data.text), ['总体', '态势'])
    assert.equal(request[0], '/api/news/analysis/stream?days=2&limit=10')
    assert.equal(request[1].method, 'POST')
    assert.equal(request[1].headers.Accept, 'text/event-stream')
  } finally {
    globalThis.window = previousWindow
  }
})
