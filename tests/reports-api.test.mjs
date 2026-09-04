import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { REPORT_SOURCES, generateReport, generateReportStream, getHistoricalReport, getHistoricalReportHtml, getHistoricalReportMarkdown, getLatestReport, getLatestReportHtml, getLatestReportMarkdown, getReportHistory, getReportSource, getSuccessfulSearchResults } from '../src/api/reports.js'

const viteConfig = readFileSync(new URL('../vite.config.js', import.meta.url), 'utf8')

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

test('ten report sources are configured with source-specific analysis sections', () => {
  assert.deepEqual(REPORT_SOURCES.map(({ id }) => id), ['eia', 'gdacs', 'fao', 'openmeteo', 'epu', 'shipping', 'gscpi', 'worldbank', 'bdi', 'comtrade'])
  assert.ok(REPORT_SOURCES.every((source) => source.analysisSections.length > 0))
  assert.equal(getReportSource('fao').label, 'FAO 食品价格')
  assert.deepEqual(getReportSource('shipping').analysisSections.map(({ key }) => key), ['freight_market_assessment', 'index_divergence_assessment'])
  assert.deepEqual(getReportSource('gscpi').analysisSections.map(({ key }) => key), ['pressure_assessment', 'trend_assessment'])
  assert.deepEqual(getReportSource('worldbank').analysisSections.map(({ key }) => key), ['commodity_market_assessment', 'cross_commodity_assessment'])
  assert.deepEqual(getReportSource('bdi').analysisSections.map(({ key }) => key), ['dry_bulk_market_assessment', 'trend_assessment'])
  assert.deepEqual(getReportSource('comtrade').analysisSections.map(({ key }) => key), ['trade_momentum_assessment', 'country_commodity_assessment'])
  assert.throws(() => getReportSource('unknown'), /不支持/)
})

test('shipping and gscpi use the existing source-qualified report routes', async () => {
  const calls = []
  const fetchImpl = async (path, options = {}) => {
    calls.push([path, options.method || 'GET'])
    if (path.endsWith('/render')) return new Response('<section>report</section>')
    if (path.includes('/generate')) return jsonResponse({ status: 'skipped' })
    return jsonResponse({ report: { analysis: {} } })
  }

  for (const sourceId of ['shipping', 'gscpi']) {
    await getLatestReport(sourceId, { fetchImpl })
    await generateReport(sourceId, { fetchImpl })
    assert.equal(await getLatestReportHtml(sourceId, { fetchImpl }), '<section>report</section>')
  }

  assert.deepEqual(calls, [
    ['/api/reports/shipping/latest', 'GET'],
    ['/api/reports/shipping/generate', 'POST'],
    ['/api/reports/shipping/latest/render', 'GET'],
    ['/api/reports/gscpi/latest', 'GET'],
    ['/api/reports/gscpi/generate', 'POST'],
    ['/api/reports/gscpi/latest/render', 'GET'],
  ])
})

test('Vite keeps the production-compatible report proxy default and supports an isolated local target', () => {
  assert.match(viteConfig, /process\.env\.REPORTS_PROXY_TARGET/)
  assert.match(viteConfig, /http:\/\/127\.0\.0\.1:8765/)
  assert.match(viteConfig, /['"]\/api\/reports['"]/)
  assert.match(viteConfig, /['"]\/api\/data['"]/)
})

test('report client calls the source-qualified routes in reports.py', async () => {
  const calls = []
  const fetchImpl = async (path, options = {}) => {
    calls.push([path, options.method || 'GET'])
    if (path.endsWith('/latest/render')) return new Response('<section>report</section>')
    if (path.includes('/generate')) return jsonResponse({ status: 'skipped' })
    return jsonResponse({ source: 'epu', report: { analysis: {} } })
  }
  await getLatestReport('epu', { fetchImpl })
  await generateReport('epu', { fetchImpl, force: true })
  assert.equal(await getLatestReportHtml('epu', { fetchImpl }), '<section>report</section>')
  assert.deepEqual(calls, [
    ['/api/reports/epu/latest', 'GET'],
    ['/api/reports/epu/generate?force=true', 'POST'],
    ['/api/reports/epu/latest/render', 'GET'],
  ])
})

test('report client preserves backend error details', async () => {
  await assert.rejects(
    () => getLatestReport('gdacs', { fetchImpl: async () => jsonResponse({ detail: '还没有生成过 gdacs 简报' }, 404) }),
    /还没有生成过 gdacs 简报/,
  )
})

test('report generation stream decodes split SSE events and emits every Markdown character', async () => {
  const encoder = new TextEncoder()
  const chunks = [
    'event: status\ndata: {"status":"generating","message":"正在生成"}\n\n',
    'event: token\ndata: {"index":0,"text":"#"}\n\nevent: token\ndata: {"index":1,',
    '"text":"数"}\n\nevent: complete\ndata: {"result":{"status":"generated"},"markdownLength":2}\n\n',
  ].map((chunk) => encoder.encode(chunk))
  const received = []
  let request = null
  const response = new Response(new ReadableStream({
    start(controller) {
      chunks.forEach((chunk) => controller.enqueue(chunk))
      controller.close()
    },
  }), { headers: { 'content-type': 'text/event-stream' } })

  const result = await generateReportStream('eia', {
    force: true,
    fetchImpl: async (path, options) => {
      request = [path, options]
      return response
    },
    onEvent: (event) => received.push(event),
  })

  assert.equal(result.result.status, 'generated')
  assert.deepEqual(received.filter((item) => item.event === 'token').map((item) => item.data.text), ['#', '数'])
  assert.equal(request[0], '/api/reports/eia/generate/stream?force=true')
  assert.equal(request[1].method, 'POST')
  assert.equal(request[1].headers.Accept, 'text/event-stream')
})

test('history client calls list and exact-version render routes', async () => {
  const calls = []
  const fetchImpl = async (path) => {
    calls.push(path)
    if (path.endsWith('/render')) return new Response('<section>historical report</section>')
    return jsonResponse({ source: 'fao', total: 2, offset: 0, limit: 12, items: [{ id: 31 }, { id: 28 }] })
  }

  const history = await getReportHistory('fao', { fetchImpl, offset: 0, limit: 12 })
  const html = await getHistoricalReportHtml('fao', 31, { fetchImpl })

  assert.equal(history.total, 2)
  assert.equal(html, '<section>historical report</section>')
  assert.deepEqual(calls, [
    '/api/reports/fao/history?offset=0&limit=12',
    '/api/reports/fao/history/31/render',
  ])
})

test('history client can load the exact saved report JSON version', async () => {
  let requestedPath = ''
  const report = { id: 31, source: 'fao', report: { analysis: { summary: '指定版本' } } }
  const result = await getHistoricalReport('fao', 31, {
    fetchImpl: async (path) => {
      requestedPath = path
      return jsonResponse(report)
    },
  })

  assert.deepEqual(result, report)
  assert.equal(requestedPath, '/api/reports/fao/history/31')
})

test('Markdown report clients validate payloads and call source-qualified routes', async () => {
  const calls = []
  const fetchImpl = async (path) => {
    calls.push(path)
    return jsonResponse({ markdown: '# 简报', charts: [] })
  }

  const latest = await getLatestReportMarkdown('eia', { fetchImpl })
  const historical = await getHistoricalReportMarkdown('eia', 31, { fetchImpl })

  assert.equal(latest.markdown, '# 简报')
  assert.deepEqual(historical.charts, [])
  assert.deepEqual(calls, [
    '/api/reports/eia/latest/markdown/render',
    '/api/reports/eia/history/31/markdown/render',
  ])
})

test('all successful Web Search result links are exposed regardless of evidence_ids', () => {
  const links = getSuccessfulSearchResults({
    report: {
      analysis: {
        external_findings: [{ claim: 'only one cited', evidence_ids: ['S1'] }],
      },
      search: {
        calls: [
          {
            success: true,
            results: [
              { source_id: 'S1', title: 'cited result', url: 'https://example.com/cited', source_domain: 'example.com', snippet: 'cited' },
              { source_id: 'S2', title: 'uncited result', url: 'https://example.org/uncited', source_domain: 'example.org', snippet: 'uncited' },
              { source_id: 'S3', title: 'duplicate URL', url: 'https://example.org/uncited', source_domain: 'example.org', snippet: 'duplicate' },
              { source_id: 'S4', title: 'unsafe protocol', url: 'ftp://example.net/file', source_domain: 'example.net', snippet: 'unsafe' },
            ],
          },
          {
            success: false,
            results: [{ source_id: 'S5', title: 'failed call', url: 'https://failed.example/result', source_domain: 'failed.example', snippet: 'failed' }],
          },
        ],
      },
    },
  })

  assert.deepEqual(links.map(({ sourceId, title, url }) => ({ sourceId, title, url })), [
    { sourceId: 'S1', title: 'cited result', url: 'https://example.com/cited' },
    { sourceId: 'S2', title: 'uncited result', url: 'https://example.org/uncited' },
  ])
})
