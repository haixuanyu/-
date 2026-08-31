import assert from 'node:assert/strict'
import test from 'node:test'

import {
  DASHBOARD_ERROR_TYPES,
  fetchDashboardCharts,
  fetchDashboardReadiness,
  fetchDataStatus,
  fetchHealthStatus,
} from '../src/api/dashboardApi.js'

function response(body, status = 200, headers = {}) {
  const values = new Map(Object.entries(headers).map(([key, value]) => [key.toLowerCase(), value]))
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() { return body },
    headers: { get(name) { return values.get(String(name).toLowerCase()) || null } },
  }
}

test('health client preserves structured runtime status', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (path) => {
    assert.equal(path, '/api/health')
    return response({ status: 'degraded', checks: { database: { status: 'ok' } }, degradedReasons: ['news'] })
  }
  try {
    const payload = await fetchHealthStatus()
    assert.equal(payload.status, 'degraded')
    assert.equal(payload.checks.database.status, 'ok')
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('readiness client sends selected filters and accepts compact summaries', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (path) => {
    assert.match(path, /^\/api\/dashboard\/readiness\?/)
    const query = new URLSearchParams(path.split('?', 2)[1])
    assert.equal(query.get('commodity'), 'corn')
    assert.equal(query.get('year'), '2026')
    assert.equal(query.get('period'), 'month')
    return response({ status: 'degraded', summary: { totalCharts: 16, frequencyFallbackCharts: 4 } })
  }
  try {
    const payload = await fetchDashboardReadiness({ commodity: 'corn', year: 2026, period: 'month' })
    assert.equal(payload.summary.totalCharts, 16)
    assert.equal(payload.summary.frequencyFallbackCharts, 4)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('data status client keeps local snapshot mode and stale warning details', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (path) => {
    assert.equal(path, '/api/data/status')
    return response({
      status: 'degraded',
      mode: 'snapshot-read-only',
      currentSnapshot: { available: true, warningLevel: 'warning', snapshotId: 'snapshot-test' },
    })
  }
  try {
    const payload = await fetchDataStatus()
    assert.equal(payload.mode, 'snapshot-read-only')
    assert.equal(payload.currentSnapshot.warningLevel, 'warning')
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('chart client sends the all-history overview scope', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (path) => {
    assert.match(path, /^\/api\/dashboard\/charts\?/)
    const query = new URLSearchParams(path.split('?', 2)[1])
    assert.equal(query.get('commodity'), 'corn')
    assert.equal(query.get('year'), 'all')
    assert.equal(query.get('period'), 'month')
    assert.equal(query.get('ids'), 'C01')
    return response({ query: { commodity: 'corn', year: 'all', period: 'month' }, charts: {} })
  }
  try {
    const result = await fetchDashboardCharts({ commodity: 'corn', time: 'all', period: 'month', ids: ['C01'] })
    assert.equal(result.payload.query.year, 'all')
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('chart client classifies HTTP failures instead of collapsing them into empty data', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async () => response({ detail: 'busy' }, 503)
  try {
    const result = await fetchDashboardCharts(
      { commodity: 'corn', time: 2026, period: 'month', ids: ['C01'] },
      { auditKey: 'test-http' },
    )
    assert.equal(result.payload, null)
    assert.equal(result.error.type, DASHBOARD_ERROR_TYPES.HTTP)
    assert.equal(result.error.status, 503)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('chart client keeps an actively cancelled selection silent', async () => {
  const originalFetch = globalThis.fetch
  const controller = new AbortController()
  controller.abort()
  globalThis.fetch = async () => {
    throw Object.assign(new Error('aborted'), { name: 'AbortError' })
  }
  try {
    const result = await fetchDashboardCharts(
      { commodity: 'corn', time: 2026, period: 'month', ids: ['C01'] },
      { signal: controller.signal, auditKey: 'test-aborted' },
    )
    assert.equal(result.error.type, DASHBOARD_ERROR_TYPES.ABORTED)
  } finally {
    globalThis.fetch = originalFetch
  }
})
