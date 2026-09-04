const API_TIMEOUT_MS = 8_000
const NEWS_API_TIMEOUT_MS = 30_000
const COUNTRY_OVERVIEW_API_TIMEOUT_MS = 15_000
const NEWS_TRANSLATION_API_TIMEOUT_MS = 15_000
const NEWS_ANALYSIS_STATUS_TIMEOUT_MS = 8_000
const NEWS_ANALYSIS_API_TIMEOUT_MS = 15_000
// Industrial locations contain hundreds of thousands of source rows. The
// map asks the backend for a stratified overview once, then a denser sample
// for the current 2D viewport. Both paths stay bounded for the 8s map budget.
const INDUSTRY_OVERVIEW_LIMIT = 600
const INDUSTRY_VIEWPORT_LIMIT = 800
const INDUSTRY_LOCATION_LAYER_GROUPS = Object.freeze({
  'mineral-location': 'mineral',
  'port-location': 'port',
})
const isIndustryLocationLayer = (layerId) => layerId === 'industry-location' || Object.prototype.hasOwnProperty.call(INDUSTRY_LOCATION_LAYER_GROUPS, layerId)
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
  if (filters.commodity && commodityApplies && !isIndustryLocationLayer(layerId)) params.set('commodity', filters.commodity)
  if (isIndustryLocationLayer(layerId) && (filters.industryCommodity || filters.locationCommodity)) {
    params.set('commodity', filters.industryCommodity || filters.locationCommodity)
  }
  const legacyPeriodYear = typeof filters.period === 'number' || /^\d{4}$/.test(String(filters.period || ''))
    ? filters.period
    : null
  // In 2D the route commodity is intentionally local to trade routes, but
  // disaster markers still use an explicit annual window. Keep that year
  // available to the risk layer without leaking it to other route-only data.
  const selectedYear = layerId === 'risk' && filters.riskYear
    ? filters.riskYear
    : filters.year || filters.time || legacyPeriodYear
  const yearApplies = layerId === 'risk' || !filters.routeCommodityOnly
  if (selectedYear && String(selectedYear).toLowerCase() !== 'all' && layerId !== 'news-event' && !isIndustryLocationLayer(layerId) && yearApplies) {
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
  if (isIndustryLocationLayer(layerId)) {
    const locationGroup = INDUSTRY_LOCATION_LAYER_GROUPS[layerId] || filters.industryLocationGroup
    if (locationGroup) params.set('locationGroup', String(locationGroup))
    if (filters.locationType || filters.industryLocationType) {
      params.set('locationType', filters.locationType || filters.industryLocationType)
    }
    if (filters.includeUnmappable) params.set('includeUnmappable', 'true')
    // The default map request is a bounded page. Callers that explicitly opt
    // into topPercent may still ask the server for a ranked complete set.
    if (filters.industryTopPercent !== false && filters.industryTopPercent !== null && filters.industryTopPercent !== undefined) {
      params.set('topPercent', String(filters.industryTopPercent))
    }
    const sampling = filters.industrySampling === 'viewport' ? 'viewport' : 'overview'
    params.set('sampling', sampling)
    if (filters.industryZoom !== null && filters.industryZoom !== undefined && Number.isFinite(Number(filters.industryZoom))) {
      params.set('zoom', String(filters.industryZoom))
    }
    if (filters.bbox) params.set('bbox', String(filters.bbox))
    if (filters.industryLimit) params.set('limit', String(filters.industryLimit))
    else params.set('limit', String(sampling === 'viewport' ? INDUSTRY_VIEWPORT_LIMIT : INDUSTRY_OVERVIEW_LIMIT))
    if (filters.industryOffset) params.set('offset', String(filters.industryOffset))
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
  if (layerId !== 'news-event' && (!filters.routeCommodityOnly || isIndustryLocationLayer(layerId))) {
    if (filters.country) params.set('country', filters.country)
    if (filters.province) params.set('province', filters.province)
    if (filters.bbox) params.set('bbox', filters.bbox)
    if (filters.riskLevel) params.set('risk_level', filters.riskLevel)
  }
  return params.toString()
}

/**
 * The map renderer accepts database-backed responses plus the explicit
 * official-reference infrastructure layer used by natural gas. Empty results
 * and database failures remain distinct so the UI can explain the actual
 * state instead of silently substituting local sample data.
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
      const endpoint = isIndustryLocationLayer(layerId)
        ? '/api/industry-locations'
        : `/api/map/layers/${encodeURIComponent(layerId)}`
      const response = await fetch(`${endpoint}${query ? `?${query}` : ''}`, {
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
      if (layerId !== 'news-event' && payload.provider && !['mysql', 'local-snapshot', 'official-reference'].includes(payload.provider)) {
        throw new Error('地图接口返回了未支持的数据源')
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

export async function fetchCountryOverview(countryCode, filters = {}, { signal } = {}) {
  const normalizedCode = String(countryCode || '').trim()
  if (!normalizedCode) {
    const error = new Error('国家编码缺失')
    error.status = 422
    throw error
  }

  const params = new URLSearchParams()
  if (filters.commodity) params.set('commodity', String(filters.commodity))
  const selectedYear = filters.year ?? filters.time
  if (selectedYear !== undefined && selectedYear !== null
    && String(selectedYear).trim()
    && !['all', '总览'].includes(String(selectedYear).trim().toLowerCase())) {
    params.set('year', String(selectedYear))
  }
  if (filters.mineralCommodity) params.set('mineralCommodity', String(filters.mineralCommodity))
  if (filters.mineralYear !== undefined && filters.mineralYear !== null && String(filters.mineralYear).trim()) {
    params.set('mineralYear', String(filters.mineralYear))
  }
  if (filters.newsDays !== undefined && filters.newsDays !== null) params.set('newsDays', String(filters.newsDays))
  if (filters.newsLimit !== undefined && filters.newsLimit !== null) params.set('newsLimit', String(filters.newsLimit))

  const controller = new AbortController()
  const forwardAbort = () => controller.abort()
  if (signal) {
    if (signal.aborted) controller.abort()
    else signal.addEventListener('abort', forwardAbort, { once: true })
  }
  const timeout = window.setTimeout(() => controller.abort(), COUNTRY_OVERVIEW_API_TIMEOUT_MS)
  try {
    const query = params.toString()
    const endpoint = `/api/countries/${encodeURIComponent(normalizedCode)}/overview`
    const response = await fetch(`${endpoint}${query ? `?${query}` : ''}`, {
      signal: controller.signal,
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    })
    const payload = await response.json().catch(() => ({}))
    if (!response.ok) {
      const error = new Error(payload?.detail || `国家概览接口 HTTP ${response.status}`)
      error.status = response.status
      throw error
    }
    if (!payload || typeof payload !== 'object' || !payload.country || !payload.overview) {
      throw new Error('国家概览接口返回格式无效')
    }
    return payload
  } catch (error) {
    error.requestKey = `${normalizedCode}?${params.toString()}`
    throw error
  } finally {
    window.clearTimeout(timeout)
    signal?.removeEventListener?.('abort', forwardAbort)
  }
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

export async function fetchNewsTranslationStatus() {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), API_TIMEOUT_MS)
  try {
    const response = await fetch('/api/news/translation/status', {
      signal: controller.signal,
      headers: { Accept: 'application/json' },
    })
    if (!response.ok) return null
    const payload = await response.json()
    return payload && typeof payload === 'object' ? payload : null
  } catch {
    return null
  } finally {
    window.clearTimeout(timeout)
  }
}

export async function translateNewsItem(title, summary) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), NEWS_TRANSLATION_API_TIMEOUT_MS)
  try {
    const response = await fetch('/api/news/translate', {
      method: 'POST',
      signal: controller.signal,
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ title, summary }),
    })
    const payload = await response.json().catch(() => ({}))
    if (!response.ok) {
      const error = new Error(payload?.detail || `资讯翻译接口 HTTP ${response.status}`)
      error.status = response.status
      throw error
    }
    return payload
  } finally {
    window.clearTimeout(timeout)
  }
}

function newsAnalysisQuery(days = 2, limit = 120) {
  const params = new URLSearchParams({ days: String(Math.max(1, Number(days) || 2)), limit: String(Math.max(1, Number(limit) || 120)) })
  return params.toString()
}

export async function fetchNewsAnalysisStatus(days = 2, limit = 120) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), NEWS_ANALYSIS_STATUS_TIMEOUT_MS)
  try {
    const response = await fetch(`/api/news/analysis?${newsAnalysisQuery(days, limit)}`, {
      signal: controller.signal,
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    })
    const payload = await response.json().catch(() => ({}))
    if (!response.ok) {
      const error = new Error(payload?.detail || `资讯分析状态接口 HTTP ${response.status}`)
      error.status = response.status
      throw error
    }
    return payload && typeof payload === 'object' ? payload : null
  } finally {
    window.clearTimeout(timeout)
  }
}

export async function generateNewsAnalysis(days = 2, limit = 120, force = false) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), NEWS_ANALYSIS_API_TIMEOUT_MS)
  try {
    const response = await fetch(`/api/news/analysis?${newsAnalysisQuery(days, limit)}`, {
      method: 'POST',
      signal: controller.signal,
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ force: Boolean(force) }),
    })
    const payload = await response.json().catch(() => ({}))
    if (!response.ok) {
      const error = new Error(payload?.detail || `资讯分析接口 HTTP ${response.status}`)
      error.status = response.status
      throw error
    }
    return payload && typeof payload === 'object' ? payload : null
  } finally {
    window.clearTimeout(timeout)
  }
}

function parseNewsAnalysisSseBlock(block) {
  let event = 'message'
  const dataLines = []
  block.split(/\r?\n/).forEach((line) => {
    if (!line || line.startsWith(':')) return
    if (line.startsWith('event:')) event = line.slice(6).trim() || 'message'
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart())
  })
  if (!dataLines.length) return null
  const rawData = dataLines.join('\n')
  let data = rawData
  try {
    data = JSON.parse(rawData)
  } catch {
    // Keep a text payload usable if the server adds a non-JSON event later.
  }
  return { event, data }
}

export async function generateNewsAnalysisStream(
  days = 2,
  limit = 120,
  force = false,
  { onEvent = () => {}, signal, fetchImpl = globalThis.fetch } = {},
) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), NEWS_ANALYSIS_API_TIMEOUT_MS)
  const abortFromCaller = () => controller.abort()
  if (signal) {
    if (signal.aborted) controller.abort()
    else signal.addEventListener('abort', abortFromCaller, { once: true })
  }
  try {
    const response = await fetchImpl(`/api/news/analysis/stream?${newsAnalysisQuery(days, limit)}`, {
      method: 'POST',
      signal: controller.signal,
      cache: 'no-store',
      headers: { Accept: 'text/event-stream', 'Content-Type': 'application/json' },
      body: JSON.stringify({ force: Boolean(force) }),
    })
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}))
      const error = new Error(payload?.detail || `资讯分析流接口 HTTP ${response.status}`)
      error.status = response.status
      throw error
    }
    if (!response.body?.getReader) throw new Error('资讯分析流响应不可读')

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let completed = null
    let eventsSincePaint = 0

    const dispatch = async (block) => {
      const parsed = parseNewsAnalysisSseBlock(block)
      if (!parsed) return
      if (parsed.event === 'complete') completed = parsed.data?.result || parsed.data
      await onEvent(parsed)
      if (parsed.event === 'error') throw new Error(parsed.data?.message || 'AI 资讯分析失败')
      eventsSincePaint += 1
      if (eventsSincePaint >= 24) {
        eventsSincePaint = 0
        await new Promise((resolve) => setTimeout(resolve, 0))
      }
    }

    try {
      while (true) {
        const { value, done } = await reader.read()
        buffer += decoder.decode(value || new Uint8Array(), { stream: !done })
        const blocks = buffer.split(/\r?\n\r?\n/)
        buffer = blocks.pop() || ''
        for (const block of blocks) await dispatch(block)
        if (done) break
      }
      if (buffer.trim()) await dispatch(buffer)
      if (!completed) throw new Error('资讯分析流提前结束，未收到完成标记')
      return completed
    } catch (exception) {
      try {
        await reader.cancel(exception)
      } catch {
        // The browser may already have closed the stream.
      }
      throw exception
    } finally {
      reader.releaseLock?.()
    }
  } finally {
    window.clearTimeout(timeout)
    signal?.removeEventListener?.('abort', abortFromCaller)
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
