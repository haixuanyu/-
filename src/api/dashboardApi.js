import { recordDashboardNetworkTiming, recordDashboardRequestOutcome } from '../utils/dashboardPerformance.js'

// Chart payloads include 16 chart structures and source/evidence metadata.
// The backend is database-only; the timeout is kept bounded for slow or
// unavailable database connections and never waits on an upstream provider.
const CATALOG_API_TIMEOUT_MS = 12_000
const READINESS_API_TIMEOUT_MS = 45_000
const CHART_API_TIMEOUT_MS = 30_000
const RECORDS_API_TIMEOUT_MS = 30_000
const DEFAULT_YEAR = new Date().getFullYear()

export const DASHBOARD_ERROR_TYPES = Object.freeze({
  ABORTED: 'aborted',
  TIMEOUT: 'timeout',
  HTTP: 'http',
  PARSE: 'parse',
  OFFLINE: 'offline',
})

function requestError(type, message = '', status = null) {
  return {
    type,
    status: Number.isFinite(Number(status)) ? Number(status) : null,
    message: message || type,
  }
}

function classifyFetchError(error, timeoutController, signal) {
  // A selection change intentionally aborts the old request. Treat that as
  // silent cancellation even when the compatibility fallback also aborts
  // the timeout controller at the same time.
  if (signal?.aborted) {
    return requestError(DASHBOARD_ERROR_TYPES.ABORTED, '请求已取消')
  }
  if (timeoutController?.signal?.aborted) {
    return requestError(DASHBOARD_ERROR_TYPES.TIMEOUT, '请求超时')
  }
  if (error?.name === 'AbortError') {
    return requestError(DASHBOARD_ERROR_TYPES.ABORTED, '请求已取消')
  }
  return requestError(DASHBOARD_ERROR_TYPES.OFFLINE, '网络不可用')
}

async function fetchJson(path, { signal, timeout = CATALOG_API_TIMEOUT_MS } = {}) {
  const timeoutController = new AbortController()
  const requestSignal = signal && typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function'
    ? AbortSignal.any([signal, timeoutController.signal])
    : signal || timeoutController.signal
  const timer = setTimeout(() => timeoutController.abort(), timeout)
  try {
    const response = await fetch(path, {
      signal: requestSignal,
      headers: { Accept: 'application/json' },
    })
    let payload = null
    try {
      payload = await response.json()
    } catch {
      return { response, payload: null, error: requestError(DASHBOARD_ERROR_TYPES.PARSE, '响应格式无效', response.status) }
    }
    if (!response.ok) {
      return { response, payload, error: requestError(DASHBOARD_ERROR_TYPES.HTTP, `HTTP ${response.status}`, response.status) }
    }
    return { response, payload, error: null }
  } catch (error) {
    return { response: null, payload: null, error: classifyFetchError(error, timeoutController, signal) }
  } finally {
    clearTimeout(timer)
  }
}

export async function fetchHealthStatus({ signal, timeout = CATALOG_API_TIMEOUT_MS } = {}) {
  const result = await fetchJson('/api/health', { signal, timeout })
  return result?.response?.ok && result.payload ? result.payload : null
}

export async function fetchDataStatus({ signal, timeout = CATALOG_API_TIMEOUT_MS } = {}) {
  const result = await fetchJson('/api/data/status', { signal, timeout })
  // Keep the structured degraded response, including the no-database case,
  // so the page can explain whether a local verified snapshot is serving.
  return result?.payload && typeof result.payload === 'object' ? result.payload : null
}

export async function fetchDashboardCommodities({ signal, timeout = CATALOG_API_TIMEOUT_MS } = {}) {
  const timeoutController = new AbortController()
  const requestSignal = signal && typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function'
    ? AbortSignal.any([signal, timeoutController.signal])
    : signal || timeoutController.signal
  const timer = setTimeout(() => timeoutController.abort(), timeout)

  try {
    const response = await fetch('/api/dashboard/commodities', {
      signal: requestSignal,
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) return []
    const payload = await response.json()
    return Array.isArray(payload?.items) ? payload.items : []
  } catch {
    return []
  } finally {
    clearTimeout(timer)
  }
}

function buildQuery({ commodity = 'corn', time = String(DEFAULT_YEAR), period = 'month', ids, refresh = false, trace = 'summary', scope } = {}) {
  const params = new URLSearchParams({
    commodity,
    year: String(time),
    period,
    trace,
  })
  if (Array.isArray(ids) && ids.length) params.set('ids', ids.join(','))
  if (refresh) params.set('refresh', 'true')
  if (scope) params.set('scope', String(scope))
  return params.toString()
}

function buildBundleQuery({ commodity = 'corn', period = 'month', ids, refresh = false, scope } = {}) {
  const params = new URLSearchParams({
    commodity,
    period,
  })
  if (Array.isArray(ids) && ids.length) params.set('ids', ids.join(','))
  if (refresh) params.set('refresh', 'true')
  if (scope) params.set('scope', String(scope))
  return params.toString()
}

/**
 * Fetch the structured dashboard payload.  The caller owns cache and request
 * sharing so individual chart slots never create duplicate requests.
 */
export async function fetchDashboardCharts(filters = {}, options = {}) {
  const query = buildQuery({ trace: 'summary', ...filters, ...options })
  const requestStartedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
  const timeoutController = new AbortController()
  let signal = timeoutController.signal
  if (options.signal) {
    if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function') {
      signal = AbortSignal.any([options.signal, timeoutController.signal])
    } else {
      signal = options.signal
      if (!options.signal.aborted) options.signal.addEventListener('abort', () => timeoutController.abort(), { once: true })
    }
  }
  const timer = setTimeout(() => timeoutController.abort(), options.timeout || CHART_API_TIMEOUT_MS)

  try {
    const response = await fetch(`/api/dashboard/charts?${query}`, {
      signal,
      headers: {
        Accept: 'application/json',
        ...(options.etag ? { 'If-None-Match': options.etag } : {}),
      },
    })
    const responseAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const etag = response.headers?.get?.('etag') || options.etag || ''
    if (response.status === 304) {
      recordDashboardNetworkTiming({
        key: options.auditKey || '',
        requestMs: Number((responseAt - requestStartedAt).toFixed(2)),
        parseMs: 0,
        totalMs: Number((responseAt - requestStartedAt).toFixed(2)),
        serverTiming: response.headers?.get?.('server-timing') || '',
        cache: response.headers?.get?.('x-dashboard-cache') || 'not-modified',
      })
      recordDashboardRequestOutcome('completed', options.auditKey || '')
      return { notModified: true, etag }
    }
    if (!response.ok) {
      const error = requestError(DASHBOARD_ERROR_TYPES.HTTP, `HTTP ${response.status}`, response.status)
      recordDashboardRequestOutcome(error.type, options.auditKey || '')
      return { payload: null, etag, error }
    }
    let payload
    try {
      payload = await response.json()
    } catch {
      const error = requestError(DASHBOARD_ERROR_TYPES.PARSE, '响应格式无效', response.status)
      recordDashboardRequestOutcome(error.type, options.auditKey || '')
      return { payload: null, etag, error }
    }
    const parsedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    recordDashboardNetworkTiming({
      key: options.auditKey || '',
      requestMs: Number((responseAt - requestStartedAt).toFixed(2)),
      parseMs: Number((parsedAt - responseAt).toFixed(2)),
      totalMs: Number((parsedAt - requestStartedAt).toFixed(2)),
      serverTiming: response.headers?.get?.('server-timing') || '',
      cache: response.headers?.get?.('x-dashboard-cache') || '',
    })
    recordDashboardRequestOutcome(payload && payload.charts ? 'completed' : DASHBOARD_ERROR_TYPES.PARSE, options.auditKey || '')
    return {
      payload: payload && payload.charts ? payload : null,
      etag,
      error: payload && payload.charts ? null : requestError(DASHBOARD_ERROR_TYPES.PARSE, '响应缺少图表数据', response.status),
    }
  } catch (error) {
    const classified = classifyFetchError(error, timeoutController, options.signal)
    recordDashboardRequestOutcome(classified.type, options.auditKey || '')
    return { payload: null, etag: options.etag || '', error: classified }
  } finally {
    clearTimeout(timer)
  }
}

/**
 * Fetch one render-ready all-years bundle for a commodity/frequency pair.
 * The year is intentionally absent from this request: year/overview changes
 * select an existing window in the client state.
 */
export async function fetchDashboardChartBundle(filters = {}, options = {}) {
  const query = buildBundleQuery({ ...filters, ...options, time: undefined })
  const requestStartedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
  const timeoutController = new AbortController()
  let signal = timeoutController.signal
  if (options.signal) {
    if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function') {
      signal = AbortSignal.any([options.signal, timeoutController.signal])
    } else {
      signal = options.signal
      if (!options.signal.aborted) options.signal.addEventListener('abort', () => timeoutController.abort(), { once: true })
    }
  }
  const timer = setTimeout(() => timeoutController.abort(), options.timeout || CHART_API_TIMEOUT_MS)

  try {
    const response = await fetch(`/api/dashboard/charts/bundle?${query}`, {
      signal,
      headers: {
        Accept: 'application/json',
        ...(options.etag ? { 'If-None-Match': options.etag } : {}),
      },
    })
    const responseAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const etag = response.headers?.get?.('etag') || options.etag || ''
    if (response.status === 304) {
      const total = Number((responseAt - requestStartedAt).toFixed(2))
      recordDashboardNetworkTiming({
        key: options.auditKey || '', requestMs: total, parseMs: 0, totalMs: total,
        serverTiming: response.headers?.get?.('server-timing') || '',
        cache: response.headers?.get?.('x-dashboard-cache') || 'not-modified',
      })
      recordDashboardRequestOutcome('completed', options.auditKey || '')
      return { notModified: true, etag }
    }
    if (!response.ok) {
      const error = requestError(DASHBOARD_ERROR_TYPES.HTTP, `HTTP ${response.status}`, response.status)
      recordDashboardRequestOutcome(error.type, options.auditKey || '')
      return { payload: null, etag, error }
    }
    let payload
    try {
      payload = await response.json()
    } catch {
      const error = requestError(DASHBOARD_ERROR_TYPES.PARSE, '响应格式无效', response.status)
      recordDashboardRequestOutcome(error.type, options.auditKey || '')
      return { payload: null, etag, error }
    }
    const parsedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    recordDashboardNetworkTiming({
      key: options.auditKey || '',
      requestMs: Number((responseAt - requestStartedAt).toFixed(2)),
      parseMs: Number((parsedAt - responseAt).toFixed(2)),
      totalMs: Number((parsedAt - requestStartedAt).toFixed(2)),
      serverTiming: response.headers?.get?.('server-timing') || '',
      cache: response.headers?.get?.('x-dashboard-cache') || '',
    })
    const valid = Boolean(payload && payload.windows && typeof payload.windows === 'object')
    recordDashboardRequestOutcome(valid ? 'completed' : DASHBOARD_ERROR_TYPES.PARSE, options.auditKey || '')
    return {
      payload: valid ? payload : null,
      etag,
      error: valid ? null : requestError(DASHBOARD_ERROR_TYPES.PARSE, '响应缺少全年图表摘要', response.status),
    }
  } catch (error) {
    const classified = classifyFetchError(error, timeoutController, options.signal)
    recordDashboardRequestOutcome(classified.type, options.auditKey || '')
    return { payload: null, etag: options.etag || '', error: classified }
  } finally {
    clearTimeout(timer)
  }
}

export async function fetchDashboardChartTrace(chartId, filters = {}, options = {}) {
  const selectedChartId = String(chartId || '').trim().toUpperCase()
  if (!selectedChartId) return null
  const query = buildQuery({ ...filters, ...options, ids: undefined, refresh: false, trace: 'full' })
  const params = new URLSearchParams(query)
  params.delete('ids')
  params.delete('refresh')
  params.delete('trace')
  const timeoutController = new AbortController()
  let signal = timeoutController.signal
  if (options.signal) {
    if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function') {
      signal = AbortSignal.any([options.signal, timeoutController.signal])
    } else {
      signal = options.signal
      if (!options.signal.aborted) options.signal.addEventListener('abort', () => timeoutController.abort(), { once: true })
    }
  }
  const timer = setTimeout(() => timeoutController.abort(), options.timeout || CATALOG_API_TIMEOUT_MS)
  try {
    const response = await fetch(`/api/dashboard/charts/${encodeURIComponent(selectedChartId)}/trace?${params}`, {
      signal,
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) return null
    const payload = await response.json()
    return payload && payload.chartId ? payload : null
  } catch {
    return null
  } finally {
    clearTimeout(timer)
  }
}

/**
 * Fetch a paginated, all-history view of the records that feed one chart.
 * Deliberately does not forward dashboard year/period filters: the detail
 * page is an audit view of the complete database history.
 */
export async function fetchDashboardChartRecords(chartId, { commodity = 'corn', page = 1, pageSize = 50, signal, timeout = RECORDS_API_TIMEOUT_MS } = {}) {
  const selectedChartId = String(chartId || '').trim().toUpperCase()
  if (!selectedChartId) return null
  const params = new URLSearchParams({
    commodity: String(commodity || 'corn'),
    page: String(Math.max(1, Number(page) || 1)),
    page_size: String(Math.min(100, Math.max(1, Number(pageSize) || 50))),
  })
  const timeoutController = new AbortController()
  const requestSignal = signal && typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function'
    ? AbortSignal.any([signal, timeoutController.signal])
    : signal || timeoutController.signal
  const timer = setTimeout(() => timeoutController.abort(), timeout)
  try {
    const response = await fetch(`/api/dashboard/charts/${encodeURIComponent(selectedChartId)}/records?${params}`, {
      signal: requestSignal,
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) return null
    const payload = await response.json()
    return payload && payload.chartId ? payload : null
  } catch {
    return null
  } finally {
    clearTimeout(timer)
  }
}

export async function fetchEventInsights({ commodity = 'corn', metric = 'price', signal, timeout = RECORDS_API_TIMEOUT_MS } = {}) {
  const params = new URLSearchParams({ commodity: String(commodity || 'corn'), metric: String(metric || 'price'), start: '2021-01-01' })
  const timeoutController = new AbortController()
  const requestSignal = signal && typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function'
    ? AbortSignal.any([signal, timeoutController.signal])
    : signal || timeoutController.signal
  const timer = setTimeout(() => timeoutController.abort(), timeout)
  try {
    const response = await fetch(`/api/event-insights?${params}`, { signal: requestSignal, headers: { Accept: 'application/json' } })
    if (!response.ok) return null
    const payload = await response.json()
    return payload && Array.isArray(payload.anomalies) ? payload : null
  } catch {
    return null
  } finally {
    clearTimeout(timer)
  }
}

export async function fetchDashboardCoverage({ commodity, year, period, scope, signal, timeout = CATALOG_API_TIMEOUT_MS } = {}) {
  const params = new URLSearchParams()
  if (commodity) params.set('commodity', commodity)
  if (year) params.set('year', String(year))
  if (period) params.set('period', period)
  if (scope) params.set('scope', String(scope))
  const timeoutController = new AbortController()
  const requestSignal = signal && typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function'
    ? AbortSignal.any([signal, timeoutController.signal])
    : signal || timeoutController.signal
  const timer = setTimeout(() => timeoutController.abort(), timeout)
  try {
    const response = await fetch(`/api/dashboard/coverage${params.toString() ? `?${params}` : ''}`, {
      signal: requestSignal,
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) return null
    const payload = await response.json()
    return payload && Array.isArray(payload.items) ? payload : null
  } catch {
    return null
  } finally {
    clearTimeout(timer)
  }
}

export async function fetchDashboardReadiness({ commodity = 'corn', year, period = 'month', ids, scope, signal, timeout = READINESS_API_TIMEOUT_MS } = {}) {
  const params = new URLSearchParams({ commodity: String(commodity || 'corn') })
  if (year) params.set('year', String(year))
  if (period) params.set('period', String(period))
  if (Array.isArray(ids) && ids.length) {
    params.set('ids', [...new Set(ids.map(item => String(item).trim().toUpperCase()).filter(Boolean))].sort().join(','))
  }
  if (scope) params.set('scope', String(scope))
  const result = await fetchJson(`/api/dashboard/readiness?${params}`, { signal, timeout })
  return result?.response?.ok && result.payload?.summary ? result.payload : null
}

export function dashboardRequestKey(filters = {}, ids = []) {
  const requestedIds = Array.isArray(ids)
    ? [...new Set(ids.map(item => String(item).trim().toUpperCase()).filter(Boolean))].sort()
    : []
  const key = [
    filters.commodity || 'corn',
    filters.time || String(DEFAULT_YEAR),
    filters.period || 'month',
    requestedIds.join(','),
  ].join('|')
  return filters.scope ? `${key}|scope=${String(filters.scope)}` : key
}

/** Stable key shared by every year/overview window of one bundle. */
export function dashboardBundleRequestKey(filters = {}, ids = []) {
  const requestedIds = Array.isArray(ids)
    ? [...new Set(ids.map(item => String(item).trim().toUpperCase()).filter(Boolean))].sort()
    : []
  const key = [
    filters.commodity || 'corn',
    filters.period || 'month',
    requestedIds.join(','),
  ].join('|')
  return filters.scope ? `${key}|scope=${String(filters.scope)}` : key
}

// Domain-facing alias used by callers that distinguish a commodity bundle
// from the legacy per-year chart request key.
export const dashboardCommodityBundleKey = dashboardBundleRequestKey
