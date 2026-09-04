import test from 'node:test'
import assert from 'node:assert/strict'
import {
  clearDashboardChartCache,
  cancelDashboardPrefetches,
  dashboardChartState,
  getDashboardChartPayload,
  getDashboardChartRevision,
  loadDashboardChartBundle,
  selectDashboardChartWindow,
  prefetchDashboardChartBundle,
  scheduleDashboardBundlePrefetch,
  loadDashboardChartTrace,
  loadDashboardCharts,
  scheduleDashboardCommodityPrefetch,
  prefetchDashboardCharts,
} from '../src/state/dashboardChartData.js'
import { dashboardBundleRequestKey, fetchDashboardChartRecords } from '../src/api/dashboardApi.js'
import { createDashboardChartOptionBuilder } from '../src/charts/dashboardChartOptions.js'
import { chartAnimationEnabled, enhanceChartAccessibility, enhanceChartText, resolveChartDensity, resolveStableChartDensity, validValueStats } from '../src/charts/dashboardChartData.js'
import { optimizeDashboardChartOption } from '../src/utils/chartOptionOptimization.js'
import { aggregateSeries, getSeries, getYearSlice, rollingStats } from '../src/mock/commoditySeries.js'
import { CHART_REGISTRY, dashboardSnapshotChartIds } from '../src/state/dashboardLayout.js'

const ALL_CHART_IDS = ['C01', 'C02', 'C04', 'C05', 'C06', 'C07', 'C09', 'C10', 'C11', 'C12', 'C13', 'C14', 'C15', 'C16', 'C17', 'C18']

test('dashboard snapshot ids are the immutable complete chart registry', () => {
  assert.equal(Object.isFrozen(dashboardSnapshotChartIds), true)
  assert.deepEqual(dashboardSnapshotChartIds, CHART_REGISTRY.map(chart => chart.id))
  assert.deepEqual(dashboardSnapshotChartIds, ALL_CHART_IDS)
})

function assertDisplayOption(option, chartId, density) {
  const visit = (value, path = 'option') => {
    if (typeof value === 'number') {
      assert.ok(Number.isFinite(value), `${chartId}-${density} ${path} must be finite`)
      return
    }
    if (Array.isArray(value)) {
      value.forEach((item, index) => visit(item, `${path}[${index}]`))
      return
    }
    if (value && typeof value === 'object') {
      Object.entries(value).forEach(([key, item]) => visit(item, `${path}.${key}`))
    }
  }

  visit(option)
  const axes = ['xAxis', 'yAxis'].flatMap(name => Array.isArray(option[name]) ? option[name] : option[name] ? [option[name]] : [])
  axes.forEach((axis, index) => {
    if (typeof axis.min === 'number' && typeof axis.max === 'number') {
      assert.ok(axis.min <= axis.max, `${chartId}-${density} axis ${index} range must be ordered`)
    }
    if (axis.axisLabel?.interval != null) {
      assert.ok(Number.isInteger(axis.axisLabel.interval) && axis.axisLabel.interval >= 0, `${chartId}-${density} axis ${index} label interval must be non-negative`)
    }
  })
  const legends = Array.isArray(option.legend) ? option.legend : option.legend ? [option.legend] : []
  legends.forEach((legend, index) => {
    if (!Array.isArray(legend.data)) return
    const names = legend.data.map(String)
    assert.equal(new Set(names).size, names.length, `${chartId}-${density} legend ${index} must not duplicate entries`)
    assert.ok(names.every(name => name.trim()), `${chartId}-${density} legend ${index} must have visible labels`)
  })
  const series = Array.isArray(option.series) ? option.series : option.series ? [option.series] : []
  const labelSeries = series.filter(item => item?.label?.show === true && Array.isArray(item.data))
  const labelPointCount = labelSeries.reduce((total, item) => total + item.data.filter(value => value != null).length, 0)
  const dataPointCount = series.reduce((total, item) => total + (Array.isArray(item?.data) ? item.data.length : 0), 0)
  assert.ok(labelPointCount >= 0 && labelPointCount <= dataPointCount, `${chartId}-${density} label count must fit series data`)
}

test('chart detail records request keeps the all-history scope and paginates', async () => {
  const previousFetch = globalThis.fetch
  let requestedUrl = ''
  globalThis.fetch = async (url) => {
    requestedUrl = String(url)
    return { ok: true, async json() { return { chartId: 'C01', records: [], total: 0, page: 1, pageSize: 50, totalPages: 1 } } }
  }
  try {
    const result = await fetchDashboardChartRecords('c01', {
      commodity: 'corn', page: 1, pageSize: 500,
      // These legacy dashboard fields must not leak into the detail query.
      time: '2025', period: 'month',
    })
    assert.equal(result.chartId, 'C01')
    const parsed = new URL(requestedUrl, 'http://test')
    assert.equal(parsed.pathname, '/api/dashboard/charts/C01/records')
    assert.equal(parsed.searchParams.get('commodity'), 'corn')
    assert.equal(parsed.searchParams.get('page'), '1')
    assert.equal(parsed.searchParams.get('page_size'), '100')
    assert.equal(parsed.searchParams.has('year'), false)
    assert.equal(parsed.searchParams.has('period'), false)
  } finally {
    globalThis.fetch = previousFetch
  }
})

test('dashboard chart requests are shared for identical filters', async () => {
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.fetch = async (url) => {
    requests.push(url)
    return {
      ok: true,
      async json() {
        return {
          status: 'demo',
          dataWindow: { start: '2025-01-01', end: '2025-12-31' },
          charts: { C01: { dates: ['2025.01'], values: [1], meta: { isDemo: true } } },
          warnings: [],
        }
      },
    }
  }

  try {
    clearDashboardChartCache()
    const filters = { commodity: 'corn', time: '2025', period: 'month' }
    const results = await Promise.all(Array.from({ length: 6 }, () => loadDashboardCharts(filters)))
    assert.equal(requests.length, 1)
    assert.ok(results.every(payload => payload === results[0]))
    assert.equal(dashboardChartState.data.status, 'demo')
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('a chart outside the visible layout renders from the current full snapshot without another request', async () => {
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.fetch = async (url) => {
    requests.push(String(url))
    return {
      ok: true,
      async json() {
        return {
          status: 'mysql',
          charts: Object.fromEntries(dashboardSnapshotChartIds.map(chartId => [
            chartId,
            { revision: `full-${chartId}`, values: [chartId] },
          ])),
        }
      },
    }
  }

  try {
    clearDashboardChartCache()
    const filters = { commodity: 'corn', time: '2025', period: 'month' }
    await loadDashboardCharts(filters, { ids: dashboardSnapshotChartIds })
    assert.equal(requests.length, 1)
    assert.equal(new URL(requests[0], 'http://test').searchParams.get('ids'), dashboardSnapshotChartIds.join(','))
    assert.deepEqual(getDashboardChartPayload('C18').values, ['C18'])
    await loadDashboardCharts(filters, { ids: dashboardSnapshotChartIds })
    assert.equal(requests.length, 1)
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('backend revision remains stable across cache-only snapshot changes', async () => {
  const previousFetch = globalThis.fetch
  let call = 0
  globalThis.fetch = async () => {
    call += 1
    return {
      ok: true,
      async json() {
        return {
          charts: { C01: { revision: 'render-r1', values: [1], meta: { source: 'mysql' } } },
          cache: { status: call === 1 ? 'miss' : 'fresh', generatedAt: new Date().toISOString() },
        }
      },
    }
  }
  try {
    clearDashboardChartCache()
    const filters = { commodity: 'corn', time: '2025', period: 'month' }
    await loadDashboardCharts(filters, { ids: ['C01'] })
    const firstRevision = getDashboardChartRevision('C01')
    await loadDashboardCharts(filters, { ids: ['C01'], refresh: true })
    assert.equal(firstRevision, 'render-r1')
    assert.equal(getDashboardChartRevision('C01'), 'render-r1')
    assert.equal(call, 2)
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('trace request failure leaves the rendered chart snapshot untouched', async () => {
  const previousFetch = globalThis.fetch
  globalThis.fetch = async (url) => {
    if (String(url).includes('/trace?')) throw new Error('trace unavailable')
    return {
      ok: true,
      async json() {
        return { charts: { C01: { revision: 'r1', values: [42], meta: { source: 'mysql' } } } }
      },
    }
  }
  try {
    clearDashboardChartCache()
    const filters = { commodity: 'corn', time: '2025', period: 'month' }
    await loadDashboardCharts(filters, { ids: ['C01'] })
    const snapshot = dashboardChartState.data
    const trace = await loadDashboardChartTrace('C01', filters)
    assert.equal(trace, null)
    assert.equal(dashboardChartState.data, snapshot)
    assert.deepEqual(dashboardChartState.data.charts.C01.values, [42])
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('rapid filter changes commit only the final response', async () => {
  const previousFetch = globalThis.fetch
  const pending = new Map()
  globalThis.fetch = async (url) => {
    const year = new URL(String(url), 'http://test').searchParams.get('year')
    if (year === '2025') {
      return { ok: true, async json() { return { charts: { C01: { revision: 'r2025', values: [2025] } } } } }
    }
    await new Promise(resolve => { pending.set(year, resolve) })
    return { ok: true, async json() { return { charts: { C01: { revision: `r${year}`, values: [Number(year)] } } } } }
  }
  try {
    clearDashboardChartCache()
    await loadDashboardCharts({ commodity: 'corn', time: '2025', period: 'month' }, { ids: ['C01'] })
    const middle = loadDashboardCharts({ commodity: 'corn', time: '2026', period: 'month' }, { ids: ['C01'] })
    const latest = loadDashboardCharts({ commodity: 'corn', time: '2027', period: 'month' }, { ids: ['C01'] })
    await Promise.resolve()
    pending.get('2027')()
    await latest
    pending.get('2026')()
    await middle
    assert.deepEqual(dashboardChartState.data.charts.C01.values, [2027])
    assert.equal(getDashboardChartRevision('C01'), 'r2027')
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('rapid commodity, year and period changes reject stale batches for all charts', async () => {
  const previousFetch = globalThis.fetch
  const pending = new Map()
  globalThis.fetch = async (url) => {
    const parsed = new URL(String(url), 'http://test')
    const key = `${parsed.searchParams.get('commodity')}|${parsed.searchParams.get('year')}|${parsed.searchParams.get('period')}`
    await new Promise(resolve => { pending.set(key, resolve) })
    return {
      ok: true,
      async json() {
        return {
          query: { commodity: parsed.searchParams.get('commodity'), year: Number(parsed.searchParams.get('year')), period: parsed.searchParams.get('period') },
          charts: Object.fromEntries(ALL_CHART_IDS.map(chartId => [chartId, { revision: `${key}|${chartId}`, values: [key] }])),
        }
      },
    }
  }
  try {
    clearDashboardChartCache()
    const older = loadDashboardCharts({ commodity: 'corn', time: '2025', period: 'month' }, { ids: ALL_CHART_IDS })
    const latest = loadDashboardCharts({ commodity: 'soybean', time: '2026', period: 'quarter' }, { ids: ALL_CHART_IDS })
    await Promise.resolve()
    pending.get('soybean|2026|quarter')()
    await latest
    pending.get('corn|2025|month')()
    await older
    assert.equal(dashboardChartState.key, `soybean|2026|quarter|${[...ALL_CHART_IDS].sort().join(',')}`)
    ALL_CHART_IDS.forEach(chartId => {
      assert.equal(getDashboardChartRevision(chartId), `soybean|2026|quarter|${chartId}`)
    })
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('active chart loads reuse an in-flight prefetch without changing state during prefetch', async () => {
  const previousFetch = globalThis.fetch
  const requests = []
  let resolveResponse
  globalThis.fetch = async (url) => {
    requests.push(url)
    await new Promise(resolve => { resolveResponse = resolve })
    return {
      ok: true,
      async json() {
        return {
          status: 'mysql',
          cache: { status: 'miss', generatedAt: new Date().toISOString(), refreshing: false },
          charts: { C01: { dates: ['2025.01'], values: [1], meta: { source: 'mysql' } } },
          warnings: [],
        }
      },
    }
  }

  try {
    clearDashboardChartCache()
    const filters = { commodity: 'corn', time: '2025', period: 'month' }
    const prefetch = prefetchDashboardCharts(filters, { ids: ['C01'] })
    assert.equal(dashboardChartState.data, null)
    const active = loadDashboardCharts(filters, { ids: ['C01'] })
    assert.equal(requests.length, 1)
    resolveResponse()
    await Promise.all([prefetch, active])
    assert.equal(dashboardChartState.data.charts.C01.values[0], 1)
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('selected prefetch survives selection cancellation and is promoted without a duplicate request', async () => {
  const previousFetch = globalThis.fetch
  const requests = []
  let resolveResponse
  globalThis.fetch = async (url) => {
    requests.push(String(url))
    await new Promise(resolve => { resolveResponse = resolve })
    return {
      ok: true,
      async json() {
        return { charts: { C01: { values: [2026], meta: { source: 'mysql' } } } }
      },
    }
  }

  try {
    clearDashboardChartCache()
    const filters = { commodity: 'corn', time: '2026', period: 'month' }
    const prefetched = prefetchDashboardCharts(filters, { ids: ['C01'] })
    const key = 'corn|2026|month|C01'
    cancelDashboardPrefetches({ preserveKey: key })
    const active = loadDashboardCharts(filters, { ids: ['C01'] })
    assert.equal(requests.length, 1)
    resolveResponse()
    await Promise.all([prefetched, active])
    assert.deepEqual(dashboardChartState.data.charts.C01.values, [2026])
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('commodity bundle loads all years once and year selection stays local', async () => {
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.fetch = async (url) => {
    requests.push(String(url))
    return {
      ok: true,
      status: 200,
      headers: { get: () => '' },
      async json() {
        return {
          query: { commodity: 'corn', period: 'month', chartIds: ['C01'] },
          availableYears: ['2025', '2026', 'all'],
          windows: {
            '2025': { query: { commodity: 'corn', year: '2025', period: 'month' }, charts: { C01: { values: [2025], meta: { coverage: 'complete' } } }, warnings: [] },
            '2026': { query: { commodity: 'corn', year: '2026', period: 'month' }, charts: { C01: { values: [2026], meta: { coverage: 'complete' } } }, warnings: [] },
            all: { query: { commodity: 'corn', year: 'all', period: 'month' }, charts: { C01: { values: [1, 2], meta: { coverage: 'complete' } } }, warnings: [] },
          },
          cache: { status: 'bundle-summary' },
        }
      },
    }
  }
  try {
    clearDashboardChartCache()
    const filters = { commodity: 'corn', time: '2025', period: 'month' }
    await loadDashboardChartBundle(filters, { ids: ['C01'] })
    assert.equal(requests.length, 1)
    assert.match(requests[0], /\/api\/dashboard\/charts\/bundle\?/)
    assert.doesNotMatch(requests[0], /(?:year|time)=/)
    assert.equal(getDashboardChartPayload('C01').values[0], 2025)

    filters.time = '2026'
    assert.equal(selectDashboardChartWindow(filters, { ids: ['C01'] }).charts.C01.values[0], 2026)
    assert.equal(requests.length, 1)
    filters.time = 'all'
    selectDashboardChartWindow(filters, { ids: ['C01'] })
    assert.equal(requests.length, 1)
    assert.equal(dashboardBundleRequestKey({ ...filters, time: '2025' }, ['C01']), dashboardBundleRequestKey({ ...filters, time: '2026' }, ['C01']))
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('bundle prefetch is promoted by the formal load without a second request', async () => {
  const previousFetch = globalThis.fetch
  const requests = []
  let resolveResponse
  globalThis.fetch = async (url) => {
    requests.push(String(url))
    await new Promise(resolve => { resolveResponse = resolve })
    return {
      ok: true,
      status: 200,
      headers: { get: () => '' },
      async json() {
        return { availableYears: ['2026', 'all'], windows: {
          '2026': { charts: { C01: { values: [1], meta: { coverage: 'complete' } } }, warnings: [] },
          all: { charts: { C01: { values: [2], meta: { coverage: 'complete' } } }, warnings: [] },
        } }
      },
    }
  }
  try {
    clearDashboardChartCache()
    const filters = { commodity: 'soybean', time: '2026', period: 'quarter' }
    const prefetched = prefetchDashboardChartBundle(filters, { ids: ['C01'] })
    const active = loadDashboardChartBundle(filters, { ids: ['C01'] })
    assert.equal(requests.length, 1)
    resolveResponse()
    await Promise.all([prefetched, active])
    assert.equal(requests.length, 1)
    assert.equal(getDashboardChartPayload('C01').values[0], 1)
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('commodity warm-up queues every remaining year and frequency without changing the active snapshot', async () => {
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.fetch = async (url) => {
    const parsed = new URL(String(url), 'http://test')
    requests.push({
      commodity: parsed.searchParams.get('commodity'),
      year: parsed.searchParams.get('year'),
      period: parsed.searchParams.get('period'),
    })
    return {
      ok: true,
      async json() {
        const key = `${parsed.searchParams.get('commodity')}|${parsed.searchParams.get('year')}|${parsed.searchParams.get('period')}`
        return { charts: { C01: { revision: key, values: [1] } } }
      },
    }
  }

  try {
    clearDashboardChartCache()
    const result = await scheduleDashboardCommodityPrefetch({
      commodity: 'soybean',
      time: '2026',
      period: 'month',
    }, {
      ids: ['C01'],
      years: ['2025', '2026'],
      periods: ['month', 'quarter'],
      delay: 0,
    })
    assert.deepEqual(result, { status: 'completed', total: 3, completed: 3, failed: 0 })
    assert.equal(requests.length, 3)
    assert.deepEqual(requests.map(item => `${item.year}|${item.period}`), [
      '2026|quarter',
      '2025|month',
      '2025|quarter',
    ])
    assert.equal(dashboardChartState.data, null)
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('a newer commodity warm-up cancels queued windows from the previous commodity', async () => {
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.fetch = async (url) => {
    const parsed = new URL(String(url), 'http://test')
    requests.push(`${parsed.searchParams.get('commodity')}|${parsed.searchParams.get('year')}|${parsed.searchParams.get('period')}`)
    return {
      ok: true,
      async json() { return { charts: { C01: { values: [1] } } } },
    }
  }

  try {
    clearDashboardChartCache()
    const previous = scheduleDashboardCommodityPrefetch({ commodity: 'soybean', time: '2026', period: 'month' }, {
      ids: ['C01'], years: ['2025'], periods: ['month'], delay: 100,
    })
    const current = scheduleDashboardCommodityPrefetch({ commodity: 'corn', time: '2026', period: 'month' }, {
      ids: ['C01'], years: ['2025'], periods: ['month'], delay: 0,
    })
    assert.equal((await previous).status, 'cancelled')
    assert.equal((await current).status, 'completed')
    assert.deepEqual(requests, ['corn|2025|month'])
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('fresh client snapshots revalidate in the background with a conditional request', async () => {
  const previousFetch = globalThis.fetch
  const previousNow = Date.now
  const requests = []
  let logicalNow = 1_800_000_000_000
  Date.now = () => logicalNow
  globalThis.fetch = async (url, options = {}) => {
    requests.push({ url: String(url), headers: options.headers || {} })
    if (requests.length === 1) {
      return {
        status: 200,
        ok: true,
        headers: { get: name => name === 'etag' ? 'W/"dashboard-v1"' : '' },
        async json() {
          return { charts: { C01: { revision: 'r1', values: [1] } } }
        },
      }
    }
    return {
      status: 304,
      ok: false,
      headers: { get: name => name === 'etag' ? 'W/"dashboard-v1"' : '' },
    }
  }

  try {
    clearDashboardChartCache()
    const filters = { commodity: 'corn', time: '2025', period: 'month' }
    await loadDashboardCharts(filters, { ids: ['C01'] })
    // The homepage keeps a warm client snapshot for 15 minutes.  A revisit
    // before the five-minute revalidation threshold must not issue a request.
    logicalNow += 4 * 60 * 1000
    const stillFresh = await loadDashboardCharts(filters, { ids: ['C01'] })
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.equal(stillFresh.charts.C01.values[0], 1)
    assert.equal(requests.length, 1)

    // Once the revalidation threshold is reached, the cached chart remains
    // immediately usable while one conditional request runs in the background.
    logicalNow += 60 * 1000
    const cached = await loadDashboardCharts(filters, { ids: ['C01'] })
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.equal(cached.charts.C01.values[0], 1)
    assert.equal(requests.length, 2)
    assert.equal(requests[1].headers['If-None-Match'], 'W/"dashboard-v1"')
    assert.equal(dashboardChartState.data.charts.C01.values[0], 1)
  } finally {
    Date.now = previousNow
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('blocked coverage states render an explicit no-data option', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'crude_oil', period: 'month' },
    selectedCommodity: { value: { value: 'crude_oil', label: '原油' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries,
    getYearSlice,
    aggregateSeries,
    rollingStats,
  })
  for (const coverage of ['frequencyMismatch', 'notApplicable', 'unavailable']) {
    const option = builder('C05', {
      dates: ['2025.01'],
      values: [100],
      meta: { coverage, isDemo: false },
    })
    assert.equal(option.series.length, 0, coverage)
    assert.deepEqual(option.legend.data, [], coverage)
    assert.match(option.title.text, /暂无|不适用/)
  }
})

test('production chart builders refuse metadata-free payloads without legacy helpers', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
  })
  const option = builder('C01', { dates: ['2025.01'], values: [100], unit: '元/吨' })
  assert.equal(option.series.length, 0)
  assert.match(option.title.text, /暂无真实数据/)
})

test('all-history monthly axes expose each overview year', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: 'all', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries,
    getYearSlice,
    aggregateSeries,
    rollingStats,
  })
  const option = builder('C01', {
    dates: ['2020.01', '2020.02', '2021.01', '2021.02', '2022.01'],
    values: [100, 101, 102, 103, 104],
    ma: [100, 101, 102, 103, 104],
    upper: [101, 102, 103, 104, 105],
    lower: [99, 100, 101, 102, 103],
    unit: '元/吨',
    meta: { isOverview: true, source: 'test' },
  }, { visualDensity: 'compact' })

  const formatter = option.xAxis.axisLabel.formatter
  assert.equal(formatter('2020.01', 0), '2020')
  assert.equal(formatter('2020.02', 1), '')
  assert.equal(formatter('2021.01', 2), '2021')
  assert.equal(formatter('2022.01', 4), '2022')
  assert.equal(option.xAxis.axisLabel.interval, 0)
})

test('dashboard chart batches are keyed by sorted visible ids and reused', async () => {
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.fetch = async (url) => {
    requests.push(String(url))
    return {
      ok: true,
      async json() {
        return {
          status: 'mysql',
          cache: {
            status: 'fresh',
            generatedAt: new Date().toISOString(),
            refreshing: false,
          },
          charts: {
            C01: { dates: ['2025.01'], values: [1], meta: { source: 'mysql' } },
            C02: { dates: ['2025.01'], values: [1], meta: { source: 'mysql' } },
          },
          warnings: [],
        }
      },
    }
  }

  try {
    clearDashboardChartCache()
    const filters = { commodity: 'corn', time: '2025', period: 'month' }
    await loadDashboardCharts(filters, { ids: ['C02', 'C01'] })
    await loadDashboardCharts(filters, { ids: ['C01', 'C02'] })
    assert.equal(requests.length, 1)
    assert.match(requests[0], /ids=C01%2CC02/)
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('a filter change withdraws the previous snapshot while the next batch loads', async () => {
  const previousFetch = globalThis.fetch
  let resolveNext
  let requestIndex = 0
  globalThis.fetch = async () => {
    requestIndex += 1
    if (requestIndex === 1) {
      return {
        ok: true,
        async json() {
          return { charts: { C01: { values: [2025], meta: { source: 'mysql' } } }, cache: { generatedAt: new Date().toISOString() } }
        },
      }
    }
    await new Promise(resolve => { resolveNext = resolve })
    return {
      ok: true,
      async json() {
        return { charts: { C01: { values: [2026], meta: { source: 'mysql' } } }, cache: { generatedAt: new Date().toISOString() } }
      },
    }
  }

  try {
    clearDashboardChartCache()
    await loadDashboardCharts({ commodity: 'corn', time: '2025', period: 'month' }, { ids: ['C01'] })
    const next = loadDashboardCharts({ commodity: 'corn', time: '2026', period: 'month' }, { ids: ['C01'] })
    assert.equal(dashboardChartState.key, 'corn|2026|month|C01')
    assert.equal(dashboardChartState.data, null)
    assert.equal(dashboardChartState.loading, true)
    resolveNext()
    await next
    assert.deepEqual(dashboardChartState.data.charts.C01.values, [2026])
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('a failed filter change cannot leave the previous commodity rendered as current', async () => {
  const previousFetch = globalThis.fetch
  let requestIndex = 0
  globalThis.fetch = async () => {
    requestIndex += 1
    if (requestIndex === 1) {
      return {
        ok: true,
        async json() {
          return { charts: { C01: { values: [204.5], meta: { requestedCommodity: 'corn' } } } }
        },
      }
    }
    return { ok: false, status: 500, headers: { get() { return '' } } }
  }

  try {
    clearDashboardChartCache()
    await loadDashboardCharts({ commodity: 'corn', time: '2026', period: 'month' }, { ids: ['C01'] })
    await loadDashboardCharts({ commodity: 'soybean', time: '2026', period: 'month' }, { ids: ['C01'] })
    assert.equal(dashboardChartState.key, 'soybean|2026|month|C01')
    assert.equal(dashboardChartState.data, null)
    assert.match(dashboardChartState.error, /暂无可显示数据/)
    assert.equal(getDashboardChartPayload('C01'), null)
  } finally {
    globalThis.fetch = previousFetch
    clearDashboardChartCache()
  }
})

test('all backend chart payload shapes render through the existing option builder', () => {
  const dates = ['2025.01', '2025.02', '2025.03', '2025.04']
  const values = [100, 104, 102, 108]
  const z = [-1, 0.5, -0.2, 1.8]
  const data = {
    C01: { dates, values, ma: values, upper: [102, 106, 104, 110], lower: [98, 102, 100, 106], unit: 'USD/ton' },
    C02: { dates, values, mom: [null, 4, -1.9, 5.9], yoy: [null, 2, 1, 4], unit: '%' },
    C04: { dates, z, unit: 'Z-score' },
    C05: { dates, imports: [10, 12, 11, 13], exports: [4, 5, 4, 6], net: [6, 7, 7, 7], unit: 'USD' },
    C06: { dates, supply: [10, 11, 12, 13], demand: [8, 9, 10, 10], stock: [20, 21, 20, 22], unit: '1000 t' },
    C07: { dates, importRows: [{ name: '美国', value: 60 }], exportRows: [{ name: '韩国', value: 40 }], unit: '%' },
    C09: { dates, importRows: [{ name: '美国', value: 60 }], exportRows: [{ name: '韩国', value: 40 }], usageParts: [{ name: '饲料', value: 70 }], unit: '%' },
    C10: { dates, values, netImport: [6, 7, 7, 7], points: [[6, 100], [7, 104], [7, 102], [7, 108]], correlation: 0.72, lag: 1, slope: 1, intercept: 94, unit: 'USD/ton' },
    C11: { values, indicators: ['波动', '价格', '集中', '扰动', '库存', '传导'], riskValues: [20, 30, 40, 50, 60, 70], stateValues: [70, 60, 50, 40, 30, 20], previous: [18, 28, 38, 48, 58, 68], unit: '指数' },
    C12: { dates, values: [100, 101, 99, 103], index: [100, 101, 99, 103], energyContribution: [0, 1, -1, 2], metalsContribution: [0, 0.2, -0.2, 0.4], agricultureContribution: [0, 0.1, -0.1, 0.6], unit: '基期=100' },
    C13: { nodes: [{ name: '美国', depth: 0 }, { name: '中国', depth: 1 }, { name: '韩国', depth: 2 }], links: [{ source: '美国', target: '中国', value: 10 }, { source: '中国', target: '韩国', value: 5 }], unit: 'USD' },
    C14: { dates, values, z, inventoryZ: [0, 1, 0, -1], importsZ: [1, 0, 1, 2], balanceZ: [-1, 0, 1, 1], ma: values, upper: [102, 106, 104, 110], lower: [98, 102, 100, 106], unit: 'USD/ton' },
    C15: { dates, energy: [100, 102, 101, 105], food: [100, 101, 102, 104], rollingCorrelation: [null, null, 0.2, 0.5], correlation: 0.5, lag: 1, unit: '指数' },
    C16: { dates, weather: [0, 1.2, -0.5, 1.8], price: values, cropLabel: '玉米', cropUnit: 'USD/ton', extremeCount: 1, unit: 'USD/ton' },
    C17: { calendar: [['2025-01-01', 0.2], ['2025-01-02', -1.2]], unit: 'Z-score' },
    C18: { dates, values, composite: [40, 45, 50, 55], supplyGap: [35, 42, 48, 52], inventoryPressure: [45, 48, 52, 58], unit: '/ 100' },
  }
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries,
    getYearSlice,
    aggregateSeries,
    rollingStats,
  })
  for (const chartId of Object.keys(data)) {
    try {
      const originalPayload = structuredClone(data[chartId])
      for (const visualDensity of ['compact', 'standard', 'expanded']) {
        const option = enhanceChartText(builder(chartId, data[chartId], { rankingMode: 'import', structureMode: 'usage', visualDensity }))
        assert.ok(option && (option.series || option.calendar), `${chartId}-${visualDensity}`)
        assertDisplayOption(option, chartId, visualDensity)
      }
      assert.deepEqual(data[chartId], originalPayload, `${chartId} payload must remain unchanged`)
    } catch (error) {
      throw new Error(`${chartId}: ${error.message}`)
    }
  }
})

test('global trade summaries keep absolute units and unique sankey labels', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2026', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries,
    getYearSlice,
    aggregateSeries,
    rollingStats,
  })

  const ranking = builder('C07', {
    summaryRows: [
      { name: '进口总额', value: 3_758_781_558, direction: 'import' },
      { name: '出口总额', value: 6_974_977, direction: 'export' },
    ],
    importRows: [],
    exportRows: [],
    unit: 'USD',
    meta: { coverage: 'snapshotFallback' },
  }, { rankingMode: 'import' })
  assert.equal(ranking.xAxis.name, 'USD')
  assert.equal(ranking.series[0].name, '金额')
  assert.deepEqual(ranking.series[0].data.map(item => item.value), [6_974_977, 3_758_781_558])

  const quantityRanking = builder('C07', {
    summaryRows: [
      { name: '进口数量', value: 120, direction: 'import' },
      { name: '出口数量', value: 40, direction: 'export' },
    ],
    importRows: [],
    exportRows: [],
    unit: 'metric_ton',
    tradeMeasure: 'quantity',
    meta: { coverage: 'snapshotFallback' },
  }, { rankingMode: 'import' })
  assert.equal(quantityRanking.series[0].name, '数量')

  const structure = builder('C09', {
    tradeParts: [{ name: '进口', value: 99.8 }, { name: '出口', value: 0.2 }],
    importRows: [],
    exportRows: [],
    usageParts: [],
    unit: '%',
  }, { structureMode: 'summary' })
  assert.equal(structure.series[0].type, 'treemap')
  assert.deepEqual(structure.series[0].data.map(item => item.name), ['进口', '出口'])

  const correlation = builder('C10', {
    dates: ['2024'],
    values: [166.8],
    netImport: [3_751_806_581],
    points: [[3_751_806_581, 166.8]],
    correlation: 0,
    lag: 0,
    slope: 0,
    intercept: 166.8,
    unit: 'USD/ton',
    tradeUnit: 'USD',
    tradeMeasure: 'value',
  })
  assert.equal(correlation.xAxis.name, '净进口金额（USD）')

  const quantityCorrelation = builder('C10', {
    dates: ['2024'],
    values: [166.8],
    netImport: [100],
    points: [[100, 166.8]],
    correlation: 0,
    lag: 0,
    slope: 0,
    intercept: 166.8,
    unit: 'USD/ton',
    tradeUnit: 'metric_ton',
    tradeMeasure: 'quantity',
  })
  assert.equal(quantityCorrelation.xAxis.name, '净进口数量（metric_ton）')

  const sankey = builder('C13', {
    nodes: [
      { name: '来源·全球', displayName: '全球来源', depth: 0 },
      { name: '中国', displayName: '中国', depth: 1 },
      { name: '去向·全球', displayName: '全球去向', depth: 2 },
    ],
    links: [
      { source: '来源·全球', target: '中国', value: 100 },
      { source: '中国', target: '去向·全球', value: 20 },
    ],
    unit: 'USD',
  })
  assert.equal(sankey.series[0].data[0].label.formatter(), '全球来源')
  assert.equal(sankey.series[0].data[2].label.formatter(), '全球去向')
  assert.equal(sankey.series[0].data[0].itemStyle.opacity, 0.92)
  assert.equal(sankey.series[0].data[0].label.position, 'left')
  assert.equal(sankey.series[0].data[2].label.position, 'right')
  assert.deepEqual(sankey.series[0].data.map(item => item.value), [100, 100, 20])
  assert.deepEqual(sankey.series[0].links.map(item => item.value), [100, 20])
})

test('severely imbalanced backend sankey sides use independent visual scales without changing tooltip values', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2026', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries,
    getYearSlice,
    aggregateSeries,
    rollingStats,
  })
  const option = builder('C13', {
    meta: { coverage: 'direct' },
    topN: 6,
    directionTotals: { imports: 1000, exports: 10 },
    nodes: [
      { name: '来源·甲', displayName: '甲', depth: 0 },
      { name: '商品·corn', displayName: '玉米', depth: 1 },
      { name: '去向·乙', displayName: '乙', depth: 2 },
    ],
    links: [
      { source: '来源·甲', target: '商品·corn', value: 1000 },
      { source: '商品·corn', target: '去向·乙', value: 10 },
    ],
    unit: 'metric_ton',
  })
  const renderedLinks = option.series[0].links
  assert.deepEqual(renderedLinks.map(link => link.value), [100, 100])
  assert.deepEqual(renderedLinks.map(link => link.rawValue), [1000, 10])
  assert.deepEqual(option.series[0].data.map(node => node.value), [100, 100, 100])
  assert.match(option.graphic[0].style.text, /双侧独立比例化/)
  const edgeTooltip = option.tooltip.formatter({
    dataType: 'edge',
    data: renderedLinks[0],
  })
  assert.match(edgeTooltip, /1,000/)
  assert.match(edgeTooltip, /100\.0%/)
})

test('chart density changes only at compact, standard and expanded breakpoints', () => {
  assert.equal(resolveChartDensity({ width: 320, height: 210 }), 'compact')
  assert.equal(resolveChartDensity({ width: 420, height: 240 }), 'standard')
  assert.equal(resolveChartDensity({ width: 720, height: 360 }), 'expanded')
  assert.equal(resolveChartDensity({ width: 720, height: 200 }), 'standard')
  assert.equal(resolveChartDensity({ width: 720, height: 160 }), 'compact')
})

test('chart density keeps a stable band around flex-layout breakpoints', () => {
  assert.equal(resolveStableChartDensity({ width: 410, height: 190 }, 'compact'), 'compact')
  assert.equal(resolveStableChartDensity({ width: 410, height: 200 }, 'compact'), 'standard')
  assert.equal(resolveStableChartDensity({ width: 400, height: 170 }, 'standard'), 'standard')
  assert.equal(resolveStableChartDensity({ width: 370, height: 170 }, 'standard'), 'compact')
  assert.equal(resolveStableChartDensity({ width: 630, height: 305 }, 'standard'), 'standard')
  assert.equal(resolveStableChartDensity({ width: 640, height: 320 }, 'standard'), 'expanded')
  assert.equal(resolveStableChartDensity({ width: 600, height: 280 }, 'expanded'), 'standard')
})

test('chart structural changes render without competing ECharts animations', () => {
  assert.equal(chartAnimationEnabled(), true)
  assert.equal(chartAnimationEnabled({ structuralChange: true }), false)
  assert.equal(chartAnimationEnabled({ prefersReducedMotion: true }), false)
})

test('direct-value helpers retain missing observations instead of converting them to zero', () => {
  assert.deepEqual(validValueStats([null, 0, undefined, 4]), {
    count: 2,
    latest: { value: 4, index: 3 },
    min: { value: 0, index: 1 },
    max: { value: 4, index: 3 },
  })
})

test('C09 renders every supplied category at every visual density', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const rows = Array.from({ length: 12 }, (_, index) => ({ name: `分类${index + 1}`, value: 12 - index }))
  for (const visualDensity of ['compact', 'standard', 'expanded']) {
    const option = builder('C09', { importRows: rows, exportRows: [], usageParts: [], tradeParts: [], unit: '%' }, { structureMode: 'import', visualDensity })
    const displayedCounts = option.series.map(series => series.data?.length || 0)
    assert.ok(displayedCounts.every(count => count === rows.length), visualDensity)
  }
})

test('C09 does not render aggregate-only usage totals as a fake 100% breakdown', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'crude_oil', period: 'month' },
    selectedCommodity: { value: { value: 'crude_oil', label: '原油' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  for (const name of ['美国消费总量', '全球消费总量', 'Total domestic use', 'Derived domestic use', 'US', 'WORLD', 'Total', 'United States total', 'Total US']) {
    const option = builder('C09', {
      importRows: [],
      exportRows: [],
      tradeParts: [],
      usageParts: [{ name, value: 100 }],
      unit: '%',
      meta: { coverage: 'available' },
    }, { structureMode: 'usage', visualDensity: 'standard' })
    assert.deepEqual(option.series, [], name)
    assert.match(option.title.text, /暂无可计算用途结构|消费总量|用途分类/, name)
  }
})

test('C09 excludes an aggregate usage row when an older snapshot mixes it with categories', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'year' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'year' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C09', {
    usageParts: [
      { name: 'Total domestic use', value: 100 },
      { name: '饲料及损耗', value: 70 },
      { name: '食品、种用及工业消费', value: 30 },
    ],
    importRows: [], exportRows: [], tradeParts: [], unit: '%',
    meta: { coverage: 'available' },
  }, { structureMode: 'usage', visualDensity: 'compact' })
  assert.deepEqual(option.series[0].data.map(item => item.name), ['饲料及损耗', '食品、种用及工业消费'])
})

test('C17 renders real months as a one-row heatmap and keeps missing scores explicit', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C17', {
    calendar: [['2025.01', null], ['2025.07', 2.2]],
    unit: 'Z-score',
    meta: { coverage: 'complete' },
  }, { visualDensity: 'standard' })
  assert.equal(option.xAxis.type, 'category')
  assert.equal(option.yAxis.type, 'category')
  assert.equal(option.series[0].type, 'heatmap')
  assert.deepEqual(option.series[0].data[0], ['2025.01', 0, null])
  assert.match(option.title.text, /真实月份/)
})

test('C17 samples dense overview cell labels instead of overlapping every month', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '总览', commodity: 'iron_ore', period: 'month' },
    selectedCommodity: { value: { value: 'iron_ore', label: '铁矿石' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const calendar = Array.from({ length: 79 }, (_, index) => [`${2020 + Math.floor(index / 12)}.${String(index % 12 + 1).padStart(2, '0')}`, index % 3 - 1])
  const option = builder('C17', { calendar, unit: 'Z-score', meta: { coverage: 'complete' } }, { visualDensity: 'standard' })
  const formatter = option.series[0].label.formatter
  assert.notEqual(formatter({ dataIndex: 0, value: option.series[0].data[0] }), '')
  assert.equal(formatter({ dataIndex: 1, value: option.series[0].data[1] }), '')
  assert.notEqual(formatter({ dataIndex: option.series[0].data.length - 1, value: option.series[0].data.at(-1) }), '')
})

test('compact C07 limits ranking labels to Top5 while expanded keeps the full list', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const rows = Array.from({ length: 10 }, (_, index) => ({ name: `来源${index + 1}`, value: 100 - index }))
  const compact = builder('C07', { importRows: rows, exportRows: [], summaryRows: [], unit: '%' }, { rankingMode: 'import', visualDensity: 'compact' })
  const expanded = builder('C07', { importRows: rows, exportRows: [], summaryRows: [], unit: '%' }, { rankingMode: 'import', visualDensity: 'expanded' })
  assert.equal(compact.series[0].data.length, 5)
  assert.equal(expanded.series[0].data.length, 10)
})

test('C12 renders only the fixed-base index trend at every density', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const payload = { dates: ['2025.01', '2025.02'], values: [100, 102], index: [100, 102], selectedCommodityIndex: [108, 112], energyContribution: [0, 0.5], metalsContribution: [0, 0.3], agricultureContribution: [0, 0.2], unit: '基期=100' }
  const compact = builder('C12', payload, { visualDensity: 'compact' })
  const expanded = builder('C12', payload, { visualDensity: 'expanded' })
  assert.equal(compact.series.length, 2)
  assert.equal(expanded.series.length, 2)
  assert.equal(compact.series[1].name, '玉米定基')
  assert.deepEqual(compact.series[1].data, [108, 112])
  assert.ok(compact.series.every(series => series.type === 'line'))
  assert.deepEqual(compact.xAxis.data, ['2025.01', '2025.02'])
  assert.equal(compact.legend.data.includes('本期贡献'), false)
})

test('plan-specific chart payloads select the revised visual forms', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const dates = ['2025.01', '2025.02', '2025.03']
  const categoryRows = [
    { name: '原油', yoy: 3.2, z: 2.4, yoyDate: '2025.03', zDate: '2025.03' },
    { name: '玉米', yoy: -1.1, z: -0.7, yoyDate: '2025.03', zDate: '2025.03' },
  ]
  const yoy = builder('C02', { dates, values: [1, 2, 3], categoryRows, unit: '%' })
  assert.deepEqual(yoy.series.map(item => item.type), ['bar', 'scatter'])
  assert.deepEqual(yoy.series[1].data.map(item => item.label.position), ['right', 'left'])
  assert.equal(yoy.yAxis.data.at(-1), '玉米')
  assert.equal(yoy.series[1].data.at(-1).itemStyle.borderWidth, 3)

  const anomaly = builder('C04', { dates, z: [0, 1, 2], unit: 'Z-score' })
  assert.deepEqual(anomaly.series.map(item => item.type), ['line'])
  assert.equal(anomaly.series[0].name, '玉米 Z')
  assert.equal(anomaly.series[0].data.at(-1).value, 2)
  assert.equal(anomaly.yAxis.name, 'Z-score')

  const supply = builder('C06', { dates, supply: [100, 108, 112], demand: [101, 110, 115], stock: [80, 75, 70], supplyReference: 105, demandReference: 107, inventoryPercentile: 34, latestGap: -3, unit: 'MBBL/D', flowUnit: 'MBBL/D', inventoryUnit: 'MBBL' })
  assert.deepEqual(supply.series.map(item => item.type), ['bar', 'scatter', 'gauge'])
  assert.equal(supply.series.filter(item => item.type === 'gauge').length, 1)
  assert.equal(supply.series[2].detail.show, true)
  assert.equal(supply.series[2].title.show, true)
  assert.ok(Number.parseFloat(supply.series[2].radius) > 41)
  assert.equal(supply.xAxis.name, 'MBBL/D')
  assert.match(supply.tooltip.formatter({ seriesType: 'gauge' }), /MBBL/)
  assert.doesNotMatch(supply.tooltip.formatter({ seriesType: 'gauge' }), /MBBL\/D/)
  assert.match(supply.title.text, /供给短缺/)

  const bubble = builder('C10', { dates, values: [100, 102, 104], points: [[2, 1, 1000, '2025.02'], [-3, 2, 4000, '2025.03']], correlation: 0.5, lag: 1, slope: 0.2, intercept: 0, unit: 'USD/ton', tradeUnit: 'USD' })
  assert.equal(bubble.series[0].type, 'scatter')
  assert.match(bubble.xAxis.name, /贸易金额变化/)
  assert.match(bubble.graphic[0].style.text, /气泡大小.*贸易金额/)

  const deviation = builder('C14', { dates, values: [100], categoryRows, z: [0], inventoryZ: [0], importsZ: [0], balanceZ: [0], ma: [100], upper: [102], lower: [98], unit: 'USD/ton' })
  assert.deepEqual(deviation.series.map(item => item.type), ['bar', 'scatter'])
  assert.equal(deviation.yAxis.data.at(-1), '玉米')
  assert.equal(deviation.series[1].data.at(-1).itemStyle.borderWidth, 3)

  const pressure = builder('C18', { dates, values: [40, 50, 65], composite: [40, 50, 65], supplyGap: [35, 48, 62], inventoryPressure: [45, 52, 70], unit: '/ 100' })
  assert.deepEqual(pressure.series.slice(0, 3).map(item => item.type), ['gauge', 'gauge', 'gauge'])
  assert.equal(pressure.series.filter(item => item.type === 'gauge').length, 3)
  assert.ok(pressure.series.slice(0, 3).every(item => item.detail.show && item.title.show))
  assert.ok(pressure.series.slice(0, 3).every(item => item.alignTicks === false))
  assert.deepEqual(pressure.series.slice(0, 3).map(item => item.name), ['综合压力', '供需压力', '库存压力'])
  assert.ok(Number.parseFloat(pressure.series[0].radius) > 32)
  assert.ok(Number.parseFloat(pressure.series[1].radius) > 25)

  const transmission = builder('C15', { dates, energy: [100, 102, 104], food: [100, 101, 103], selectedCommodityIndex: [100, 103, 106], rollingCorrelation: [null, 0.4, 0.7], correlation: 0.7, lag: 1, sampleCount: 36, unit: '指数' })
  assert.equal(transmission.yAxis.length, 2)
  assert.match(transmission.title.text, /样本 36/)
  assert.equal(transmission.series.find(item => item.name === '玉米定基').lineStyle.type, 'dashed')
  assert.equal(transmission.series.find(item => item.name === '能源指数').yAxisIndex, 0)
  assert.equal(transmission.series.find(item => item.name === '食品指数').yAxisIndex, 0)
  assert.equal(transmission.legend.orient, 'vertical')
  assert.equal(transmission.legend.formatter('玉米定基'), '玉米定基')
  assert.ok(transmission.grid[0].top >= 76)

  const weather = builder('C16', { dates, temperatureZ: [0.5, -1.8, 1.2], precipitationZ: [0.2, -2.1, 0.4], price: [100, 98, 104], cropLabel: '玉米', cropUnit: 'USD/ton', extremeCount: 1 })
  assert.equal(weather.grid.length, 2)
  assert.deepEqual(weather.series.map(item => item.xAxisIndex), [0, 0, 1])
})

test('C14 explains insufficient same-frequency history instead of listing deviation as missing', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2020', commodity: 'iron_ore', period: 'year' },
    selectedCommodity: { value: { value: 'iron_ore', label: '铁矿石' } },
    selectedPeriod: { value: { value: 'year' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C14', {
    dates: ['2020'],
    values: [82.25],
    z: [null],
    inventoryZ: [null],
    importsZ: [null],
    balanceZ: [null],
    ma: [null],
    upper: [null],
    lower: [null],
    meta: {
      coverage: 'snapshotFallback',
      sampleCount: 1,
      method: { minSamples: 12 },
      recommendedAlternative: 'C01 价格趋势',
    },
  })
  assert.equal(option.series.length, 0)
  assert.match(option.title.text, /暂无可计算偏离度/)
  assert.match(option.title.text, /至少 12 个历史样本基线/)
  assert.match(option.title.text, /可替代：C01 价格趋势/)
  assert.doesNotMatch(option.title.text, /缺失：deviation/)
})

test('C14 renders a category-only partial ranking without a time-series date axis', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2026', commodity: 'iron_ore', period: 'month' },
    selectedCommodity: { value: { value: 'iron_ore', label: '铁矿石' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C14', {
    dates: [],
    values: [],
    categoryRows: [
      { id: 'crude_oil', name: '原油', z: 0.6, zDate: '2026.07' },
      { id: 'natural_gas', name: '天然气', z: -0.4, zDate: '2026.07' },
    ],
    meta: {
      coverage: 'partial',
      categoryFrequency: 'monthly',
      selectedCommodity: 'iron_ore',
      excludedCategories: ['soybean', 'corn', 'iron_ore'],
    },
  })
  assert.deepEqual(option.series.map(item => item.type), ['bar', 'scatter'])
  assert.deepEqual(option.yAxis.data, ['天然气', '原油'])
  assert.equal(option.title.text, '最新可得 Z-score · 点击查看历史布林带')
})

test('C18 refuses to manufacture pressure values when backend components are missing', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C18', {
    dates: ['2025.01'], values: [50], composite: [], supplyGap: [], inventoryPressure: [],
    meta: { coverage: 'partial' },
  })
  assert.equal(option.series.length, 0)
  assert.match(option.title.text, /暂无真实数据/)
})

test('C18 renders available supply pressure while labeling insufficient inventory history', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'year' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'year' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C18', {
    dates: ['2025'], values: [66.6667], composite: [66.6667], supplyGap: [66.6667],
    supplyGapRate: [10], inventoryPressure: [null], inventoryZ: [null],
    meta: { coverage: 'partial', isPartial: true },
  })
  assert.deepEqual(option.series.slice(0, 2).map(item => item.name), ['综合压力', '供需压力'])
  assert.equal(option.series.filter(item => item.type === 'gauge').length, 2)
  assert.match(option.title.text, /库存历史不足/)
})

test('C18 keeps a supply-only gauge visible when the composite lacks inventory history', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2021', commodity: 'natural_gas', period: 'month' },
    selectedCommodity: { value: { value: 'natural_gas', label: '天然气' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C18', {
    dates: ['2021.01', '2021.02'],
    values: [null, null],
    composite: [null, null],
    supplyGap: [45.9016, 100],
    supplyGapRate: [6.8852, 16.1025],
    inventoryPressure: [null, null],
    inventoryZ: [null, null],
    meta: { coverage: 'partial', isPartial: true },
  })
  assert.deepEqual(option.series.slice(0, 1).map(item => item.name), ['供需压力'])
  assert.equal(option.series.filter(item => item.type === 'gauge').length, 1)
  assert.match(option.title.text, /供需压力/)
  assert.match(option.title.text, /库存历史不足/)
  assert.ok(!option.series.some(item => item.name === '综合压力'))
})

test('C18 explains a capped raw gap and keeps the threshold legend outside the trend plot', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2020', commodity: 'crude_oil', period: 'month' },
    selectedCommodity: { value: { value: 'crude_oil', label: '原油' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C18', {
    dates: ['2020.11', '2020.12'],
    values: [null, null],
    composite: [null, null],
    supplyGap: [100, 100],
    supplyGapRate: [20.5, 20.9],
    supplyGapScoreMethod: ['relative_gap', 'relative_gap'],
    inventoryPressure: [null, null],
    inventoryZ: [null, null],
    meta: {
      coverage: 'partial',
      method: { shortageCap: 0.15, gapRateBasis: 'supply_minus_demand' },
    },
  })
  assert.match(option.title.text, /上限（缺口≥15%）/)
  assert.match(option.title.text, /库存历史不足/)
  assert.match(option.title.text, /供需缺口估算/)
  assert.equal(option.graphic[1].top, '60%')
  assert.equal(option.graphic[2].bottom, 10)
  assert.match(option.tooltip.formatter({ name: '供需压力', value: 100 }), /供需缺口率/)
})

test('C18 explains an unavailable pressure baseline instead of listing raw metrics as missing', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2020', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C18', {
    dates: [], values: [], composite: [], supplyGap: [], inventoryPressure: [],
    meta: { coverage: 'frequencyMismatch', recommendedAlternative: 'C06 供需平衡' },
  })
  assert.equal(option.series.length, 0)
  assert.match(option.title.text, /暂无可计算压力/)
  assert.match(option.title.text, /此前同频基准/)
  assert.match(option.title.text, /可替代：C06 供需平衡/)
  assert.doesNotMatch(option.title.text, /缺失：demand/)
})

test('C18 keeps exact zero and one-hundred pressure values visible at every density', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  for (const value of [0, 39, 40, 69, 70, 100]) {
    for (const visualDensity of ['compact', 'standard', 'expanded']) {
      const option = builder('C18', {
        dates: ['2025.01'], values: [value], composite: [value], supplyGap: [value],
        supplyGapRate: [0], inventoryPressure: [value], inventoryZ: [0], unit: '/ 100',
      }, { visualDensity })
      const gauges = option.series.filter(series => series.type === 'gauge')
      assert.equal(gauges.length, 3, `${value}-${visualDensity}`)
      assert.deepEqual(gauges.map(series => series.data[0].value), [value, value, value], `${value}-${visualDensity}`)
      assert.match(option.title.text, new RegExp(`综合${value}`), `${value}-${visualDensity}`)
      if (value === 0) assert.match(option.title.text, /下限/)
      if (value === 100) assert.match(option.title.text, /上限/)
    }
  }
})

test('C12 does not require hidden contribution inputs or leak NaN/Infinity', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C12', {
    dates: ['2025.01', '2025.02', '2025.03'],
    values: [100, 102, 103], index: [100, 102, 103],
    energyContribution: [0, null, 1], metalsContribution: [0, Number.NaN, 0.5], agricultureContribution: [0, 0.4, null],
    meta: { coverage: 'direct' }, unit: '基期=100',
  }, { visualDensity: 'expanded' })
  const visit = (value, path = 'option') => {
    if (typeof value === 'number') {
      assert.ok(Number.isFinite(value), `${path} must be finite`)
      return
    }
    if (Array.isArray(value)) {
      value.forEach((item, index) => visit(item, `${path}[${index}]`))
      return
    }
    if (value && typeof value === 'object') {
      Object.entries(value).forEach(([key, item]) => visit(item, `${path}.${key}`))
    }
  }
  visit(option)
  assert.doesNotMatch(option.aria.label.description, /NaN|Infinity/)
  assert.ok(option.series.every(series => series.type === 'line'))
})

test('chart accessibility labels describe sparse points as 无数据 instead of NaN', () => {
  const option = enhanceChartAccessibility({
    title: { text: '年度压力趋势' },
    aria: { enabled: true },
    series: [
      { name: '供需压力', type: 'line', data: [12.3456789, null, ['2021.02', 0, null], { name: '2022.01', value: null }] },
    ],
  })
  assert.match(option.aria.label.description, /年度压力趋势/)
  assert.match(option.aria.label.description, /无数据/)
  assert.doesNotMatch(option.aria.label.description, /NaN|Infinity|undefined|null/)
  assert.doesNotMatch(option.aria.label.description, /\[object Object\]/)
})

test('chart accessibility preserves custom descriptions while sanitizing non-finite text', () => {
  const option = enhanceChartAccessibility({
    aria: { enabled: true, label: { description: '当前值 NaN，上一期 Infinity' } },
    series: [{ name: '指数', type: 'line', data: [100] }],
  })
  assert.equal(option.aria.label.description, '当前值 无数据，上一期 无数据')
})

test('C12 ignores contribution arrays in the trend-only overview', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C12', {
    dates: ['2025.01', '2025.02'], values: [100, 100], index: [100, 100],
    energyContribution: [0, 0], metalsContribution: [0, -0.5], agricultureContribution: [0, 0.5],
    unit: '基期=100',
  }, { visualDensity: 'standard' })
  assert.equal(option.series.length, 1)
  assert.ok(option.series.every(series => series.type === 'line'))
  assert.equal(option.legend.data.includes('本期贡献'), false)
})

test('C10 suppresses regression conclusions when fewer than three aligned points exist', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C10', {
    dates: ['2025.01', '2025.02'], values: [100, 102], netImport: [10, 12], points: [[10, 100], [12, 102]], correlation: 0.9, lag: 1, slope: 1, intercept: 90, unit: 'USD/ton', tradeUnit: 'metric_ton',
  })
  assert.equal(option.series.length, 1)
  assert.match(option.title.text, /样本不足/)
})

test('expanded C07 and C11 add same-data comparison layers with stable ids', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const ranking = optimizeDashboardChartOption(builder('C07', {
    summaryRows: [{ name: '进口总额', value: 100, direction: 'import' }, { name: '出口总额', value: 40, direction: 'export' }],
    importRows: [{ name: '美国', value: 60 }, { name: '巴西', value: 40 }], exportRows: [], unit: 'USD',
  }, { rankingMode: 'import', visualDensity: 'expanded' }), 'C07')
  assert.equal(ranking.series.length, 2)
  assert.ok(ranking.series.every(series => series.id))

  const radar = optimizeDashboardChartOption(builder('C11', {
    values: [100, 104, 102], indicators: ['波动', '价格', '集中', '扰动', '库存', '传导'],
    riskValues: [20, 30, 40, 50, 60, 70], previous: [18, 28, 38, 48, 58, 68],
  }, { visualDensity: 'expanded' }), 'C11')
  assert.deepEqual(radar.series.map(series => series.type), ['radar', 'bar'])
  assert.ok(radar.series.every(series => series.id))
})

test('partial C11 risk vectors remain drawable when cadence is warned', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C11', {
    meta: { coverage: 'frequencyMismatch', qualityStatus: 'warning', visualForm: 'metricCards' },
    indicators: ['异常波动', '价格压力', '来源集中', '外部扰动', '库存脆弱', '传导风险'],
    riskValues: [25, 40, null, null, null, null],
    previous: [20, 35, null, null, null, null],
  }, { visualDensity: 'standard' })
  assert.equal(option.series.length, 1)
  assert.equal(option.series[0].type, 'bar')
})

test('time-series tooltip explicitly labels a missing observation', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2025', commodity: 'corn', period: 'month' },
    selectedCommodity: { value: { value: 'corn', label: '玉米' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C01', { dates: ['2025.01', '2025.02'], values: [100, null], ma: [100, null], unit: 'USD/ton', meta: { coverage: 'partial' } })
  const label = option.tooltip.formatter([{ axisValueLabel: '2025.02', seriesName: '价格', value: null, marker: '' }])
  assert.match(label, /暂无观测/)
  assert.match(label, /部分覆盖/)
})

test('C01 rounds decimal axis bounds and labels for low-range prices', () => {
  const builder = createDashboardChartOptionBuilder({
    filters: { time: '2020', commodity: 'natural_gas', period: 'month' },
    selectedCommodity: { value: { value: 'natural_gas', label: '天然气' } },
    selectedPeriod: { value: { value: 'month' } },
    getSeries, getYearSlice, aggregateSeries, rollingStats,
  })
  const option = builder('C01', {
    dates: ['2020.01', '2020.02', '2020.03'],
    values: [2.02, 1.63, 2.58],
    ma: [2.02, 1.825, 2.077],
    unit: '$/MMBTU',
  })
  assert.equal(option.yAxis.min, 0.6)
  assert.equal(option.yAxis.axisLabel.formatter(0.6000000000000001), '0.6')
  assert.equal(option.yAxis.axisLabel.formatter(2.5), '2.5')
})
