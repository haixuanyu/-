const API_TIMEOUT_MS = 8_000
const NEWS_API_TIMEOUT_MS = 30_000
const inFlightRequests = new Map()
const completedRequests = new Map()
const MAP_CACHE_TTL_MS = 2 * 60 * 1000
const MAP_CACHE_LIMIT = 40
// Incrementing this generation makes a cache clear invalidate responses that
// were already in flight. Without it, an older request could resolve after a
// warehouse import and repopulate the cache with stale route coordinates.
let cacheGeneration = 0

function readCachedRequest(requestKey) {
  const cached = completedRequests.get(requestKey)
  if (!cached) return null
  if (Date.now() - cached.storedAt >= MAP_CACHE_TTL_MS) {
    completedRequests.delete(requestKey)
    return null
  }
  completedRequests.delete(requestKey)
  completedRequests.set(requestKey, cached)
  return cached.payload
}

function writeCachedRequest(requestKey, payload) {
  if (!payload) return
  completedRequests.delete(requestKey)
  completedRequests.set(requestKey, { payload, storedAt: Date.now() })
  while (completedRequests.size > MAP_CACHE_LIMIT) {
    completedRequests.delete(completedRequests.keys().next().value)
  }
}

function buildQuery(filters = {}, layerId = '') {
  const params = new URLSearchParams()
  // News is a global information layer. In the 2D map the material selector
  // belongs only to trade routes, so metric/node layers must not be narrowed
  // by the local route commodity state.
  const commodityApplies = layerId !== 'news-event'
    && (!filters.routeCommodityOnly || layerId === 'trade-route' || layerId === '')
  if (filters.commodity && commodityApplies) params.set('commodity', filters.commodity)
  const legacyPeriodYear = typeof filters.period === 'number' || /^\d{4}$/.test(String(filters.period || ''))
    ? filters.period
    : null
  const selectedYear = filters.year || filters.time || legacyPeriodYear
  if (selectedYear && String(selectedYear).toLowerCase() !== 'all' && layerId !== 'news-event' && !filters.routeCommodityOnly) {
    params.set('year', String(selectedYear))
  }
  if (layerId === 'trade-route') {
    if (filters.measure) params.set('measure', String(filters.measure))
    if (filters.includeRouteMetrics) params.set('includeRouteMetrics', 'true')
    // Trade routes are backed by reviewed warehouse, Customs-port or explicit
    // city/port evidence. Do not opt into the legacy country-centre estimate
    // mode when a mapping is missing.
    params.set('includeUnmapped', 'false')
  }
  if (layerId === 'weather') {
    params.set('weatherMetric', filters.weatherMetric || 'temperature')
  }
  // News keeps the pre-database query shape while the backend exposes an
  // explicit provider/degradation state in the same map-layer response.
  if (layerId === 'news-event') {
    params.set('days', String(filters.newsDays || 2))
    params.set('limit', String(filters.newsLimit || 120))
    const providers = Array.isArray(filters.newsProviderIds) ? filters.newsProviderIds : []
    providers.filter(Boolean).forEach(provider => params.append('provider', String(provider)))
    const feeds = Array.isArray(filters.newsFeeds) ? filters.newsFeeds : []
    feeds.filter(feed => feed && feed.url).forEach(feed => params.append('rss_feed', JSON.stringify(feed)))
    if (filters.newsPaidTrigger) params.set('paid_trigger', String(filters.newsPaidTrigger))
  }
  if (layerId !== 'news-event' && !filters.routeCommodityOnly) {
    if (filters.country) params.set('country', filters.country)
    if (filters.province) params.set('province', filters.province)
    if (filters.bbox) params.set('bbox', filters.bbox)
    if (filters.riskLevel) params.set('risk_level', filters.riskLevel)
  }
  return params.toString()
}

/**
 * The map renderer accepts only the database-backed API response.  Empty
 * results and database failures are kept distinct so the UI can explain the
 * actual state instead of silently substituting local sample data.
 */
export async function fetchMapLayer(layerId, filters = {}) {
  const query = buildQuery(filters, layerId)
  const requestKey = `${layerId}?${query}`
  const cached = readCachedRequest(requestKey)
  if (cached) return cached
  const pending = inFlightRequests.get(requestKey)
  if (pending) return pending

  let trackedRequest
  const requestGeneration = cacheGeneration
  const request = (async () => {
    const controller = new AbortController()
    const timeout = window.setTimeout(
      () => controller.abort(),
      layerId === 'news-event' ? NEWS_API_TIMEOUT_MS : API_TIMEOUT_MS,
    )

    try {
      const response = await fetch(`/api/map/layers/${encodeURIComponent(layerId)}${query ? `?${query}` : ''}`, {
        signal: controller.signal,
        // Route coordinates are mutable mapping data.  Keep the browser from
        // resurrecting a pre-mapping country-centre response even when the
        // backend is reached directly (without the nginx no-store header).
        cache: layerId === 'trade-route' ? 'no-store' : 'default',
        headers: { Accept: 'application/json' },
      })
      if (!response.ok) {
        const error = new Error(`地图接口 HTTP ${response.status}`)
        error.status = response.status
        throw error
      }
      const payload = await response.json()
      if (!payload || !Array.isArray(payload.items)) {
        throw new Error('地图接口返回格式无效')
      }
      if (layerId !== 'news-event' && payload.provider && !['mysql', 'local-snapshot'].includes(payload.provider)) {
        throw new Error('地图接口返回了非 MySQL 数据源')
      }
      if (layerId !== 'news-event' && payload.status === 'unavailable') {
        throw new Error('地图数据库不可用')
      }
      const result = payload
      if (requestGeneration === cacheGeneration) writeCachedRequest(requestKey, result)
      return result
    } catch (error) {
      error.requestKey = requestKey
      throw error
    } finally {
      window.clearTimeout(timeout)
    }
  })()
  trackedRequest = request.finally(() => {
    if (inFlightRequests.get(requestKey) === trackedRequest) inFlightRequests.delete(requestKey)
  })
  inFlightRequests.set(requestKey, trackedRequest)
  return trackedRequest
}

export function clearMapLayerCache() {
  cacheGeneration += 1
  completedRequests.clear()
  inFlightRequests.forEach(request => request.catch(() => null))
  inFlightRequests.clear()
}

export async function requestNewsRefresh() {
  try {
    const response = await fetch('/api/news/refresh', { method: 'POST', headers: { Accept: 'application/json' } })
    return response.ok ? response.json() : null
  } catch {
    return null
  }
}

export async function fetchMapLayerCatalog(filters = {}) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), API_TIMEOUT_MS)
  try {
    const query = buildQuery(filters, '')
    const response = await fetch(`/api/map/layers${query ? `?${query}` : ''}`, {
      signal: controller.signal,
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) return null
    const payload = await response.json()
    return Array.isArray(payload?.layers) ? payload.layers : null
  } catch {
    return null
  } finally {
    window.clearTimeout(timeout)
  }
}

export async function fetchNewsSourceCatalog() {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), API_TIMEOUT_MS)
  try {
    const response = await fetch('/api/news/sources', {
      signal: controller.signal,
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) return null
    const payload = await response.json()
    return Array.isArray(payload?.sources) ? payload : null
  } catch {
    return null
  } finally {
    window.clearTimeout(timeout)
  }
}

export async function fetchNewsProviderCatalog() {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), API_TIMEOUT_MS)
  try {
    const response = await fetch('/api/news/providers', {
      signal: controller.signal,
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) return null
    const payload = await response.json()
    return Array.isArray(payload?.providers) ? payload : null
  } catch {
    return null
  } finally {
    window.clearTimeout(timeout)
  }
}

async function mutateNewsProvider(path, method, body) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), API_TIMEOUT_MS)
  try {
    const response = await fetch(path, {
      method,
      signal: controller.signal,
      headers: { Accept: 'application/json', ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
    const payload = await response.json().catch(() => ({}))
    if (!response.ok) {
      const error = new Error(payload?.detail || `资讯供应商接口 HTTP ${response.status}`)
      error.status = response.status
      throw error
    }
    return payload
  } finally {
    window.clearTimeout(timeout)
  }
}

export async function setNewsProviderCredential(providerId, apiKey) {
  const result = await mutateNewsProvider(`/api/news/providers/${encodeURIComponent(providerId)}/credential`, 'PUT', { apiKey })
  clearMapLayerCache()
  return result
}

export async function deleteNewsProviderCredential(providerId) {
  const result = await mutateNewsProvider(`/api/news/providers/${encodeURIComponent(providerId)}/credential`, 'DELETE')
  clearMapLayerCache()
  return result
}

export async function testNewsProvider(providerId, options) {
  const result = await mutateNewsProvider(`/api/news/providers/${encodeURIComponent(providerId)}/test`, 'POST', options)
  clearMapLayerCache()
  return result
}

export async function setNewsProviderQuota(providerId, dailyLimit) {
  const result = await mutateNewsProvider(`/api/news/providers/${encodeURIComponent(providerId)}/quota`, 'PATCH', { dailyLimit })
  clearMapLayerCache()
  return result
}
