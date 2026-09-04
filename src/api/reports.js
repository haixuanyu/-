export const REPORT_SOURCES = Object.freeze([
  { id: 'eia', icon: 'energy', label: 'EIA 能源市场', description: '原油与天然气价格 · EIA 入库数据', analysisSections: [{ key: 'wti_analysis', label: '原油走势' }, { key: 'henry_hub_analysis', label: '天然气走势' }] },
  { id: 'gdacs', icon: 'alert', label: 'GDACS 灾害事件', description: '全球灾害预警 · GDACS 入库事件', analysisSections: [{ key: 'situation_assessment', label: '灾害态势评估' }] },
  { id: 'fao', icon: 'agriculture', label: 'FAO 食品价格', description: '食品价格指数 · FAO 月度数据', analysisSections: [{ key: 'food_price_analysis', label: '食品价格走势' }] },
  { id: 'openmeteo', icon: 'weather', label: 'Open-Meteo 天气海况', description: '陆地天气与海洋预报 · 入库快照', analysisSections: [{ key: 'land_weather_assessment', label: '陆地天气评估' }, { key: 'marine_weather_assessment', label: '海洋天气评估' }] },
  { id: 'epu', icon: 'economy', label: 'EPU 经济政策不确定性', description: '全球与国家指数 · EPU 月度数据', analysisSections: [{ key: 'global_assessment', label: '全球不确定性评估' }, { key: 'country_comparison', label: '国家比较' }] },
  { id: 'shipping', icon: 'shipping', label: 'SCFI / CCFI 航运指数', description: '集装箱运价指数 · GreenPacific 周度数据', analysisSections: [{ key: 'freight_market_assessment', label: '航运市场评估' }, { key: 'index_divergence_assessment', label: '指数差异评估' }] },
  { id: 'gscpi', icon: 'supply-chain', label: 'GSCPI 全球供应链压力', description: '全球供应链压力 Z-score · 纽约联储月度数据', analysisSections: [{ key: 'pressure_assessment', label: '供应链压力评估' }, { key: 'trend_assessment', label: '压力趋势评估' }] },
  { id: 'worldbank', icon: 'commodity', label: 'World Bank 商品价格', description: '商品价格序列 · World Bank 入库数据', analysisSections: [{ key: 'commodity_market_assessment', label: '商品市场评估' }, { key: 'cross_commodity_assessment', label: '商品间观察' }] },
  { id: 'bdi', icon: 'bulk', label: 'BDI 干散货运价', description: '波罗的海干散货指数 · 工作日日度数据', analysisSections: [{ key: 'dry_bulk_market_assessment', label: '干散货市场评估' }, { key: 'trend_assessment', label: '指数趋势评估' }] },
  { id: 'comtrade', icon: 'trade', label: 'UN Comtrade 国际贸易', description: '贸易金额与国家、商品结构 · 入库数据', analysisSections: [{ key: 'trade_momentum_assessment', label: '贸易动能评估' }, { key: 'country_commodity_assessment', label: '国家与商品结构' }] },
])

const sourceById = new Map(REPORT_SOURCES.map((source) => [source.id, source]))

export function getReportSource(sourceId) {
  const source = sourceById.get(sourceId)
  if (!source) throw new Error(`不支持的简报数据源：${sourceId}`)
  return source
}

export function getSuccessfulSearchResults(savedReport) {
  const calls = savedReport?.report?.search?.calls
  if (!Array.isArray(calls)) return []

  const links = []
  const seenUrls = new Set()
  calls.forEach((call) => {
    if (call?.success !== true || !Array.isArray(call.results)) return
    call.results.forEach((result) => {
      let url
      try {
        url = new URL(String(result?.url || '').trim())
      } catch {
        return
      }
      if (!['http:', 'https:'].includes(url.protocol) || seenUrls.has(url.href)) return
      seenUrls.add(url.href)
      links.push({
        sourceId: String(result?.source_id || `WEB-${links.length + 1}`),
        title: String(result?.title || result?.source_domain || url.hostname),
        url: url.href,
        sourceDomain: String(result?.source_domain || url.hostname),
        snippet: String(result?.snippet || ''),
      })
    })
  })
  return links
}

async function request(path, { fetchImpl = globalThis.fetch, ...options } = {}) {
  const response = await fetchImpl(path, options)
  if (!response.ok) {
    let detail = ''
    try {
      const body = await response.json()
      detail = typeof body.detail === 'string' ? body.detail : ''
    } catch {
      // Keep the status-based error if the response is not JSON.
    }
    throw new Error(detail || `请求失败（HTTP ${response.status}）`)
  }
  return response
}

export async function getLatestReport(sourceId, options = {}) {
  getReportSource(sourceId)
  const response = await request(`/api/reports/${encodeURIComponent(sourceId)}/latest`, options)
  return response.json()
}

export async function getHistoricalReport(sourceId, reportId, options = {}) {
  getReportSource(sourceId)
  const response = await request(`/api/reports/${encodeURIComponent(sourceId)}/history/${encodeURIComponent(String(reportId))}`, options)
  return response.json()
}

export async function generateReport(sourceId, { force = false, ...options } = {}) {
  getReportSource(sourceId)
  const suffix = force ? '?force=true' : ''
  const response = await request(`/api/reports/${encodeURIComponent(sourceId)}/generate${suffix}`, { method: 'POST', ...options })
  return response.json()
}

function parseSseBlock(block) {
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
    // Keep non-JSON SSE data usable for future server messages.
  }
  return { event, data }
}

export async function generateReportStream(sourceId, { force = false, onEvent = () => {}, fetchImpl = globalThis.fetch, ...options } = {}) {
  getReportSource(sourceId)
  const suffix = force ? '?force=true' : ''
  const response = await fetchImpl(`/api/reports/${encodeURIComponent(sourceId)}/generate/stream${suffix}`, {
    ...options,
    method: 'POST',
    cache: 'no-store',
    headers: {
      Accept: 'text/event-stream',
      ...(options.headers || {}),
    },
  })
  if (!response.ok) {
    let detail = ''
    try {
      const body = await response.json()
      detail = typeof body.detail === 'string' ? body.detail : ''
    } catch {
      // Keep the status-based error if the response is not JSON.
    }
    throw new Error(detail || `请求失败（HTTP ${response.status}）`)
  }
  if (!response.body?.getReader) throw new Error('简报流响应不可读')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let completed = null
  let eventsSincePaint = 0

  const dispatch = async (block) => {
    const parsed = parseSseBlock(block)
    if (!parsed) return
    if (parsed.event === 'complete') completed = parsed.data
    await onEvent(parsed)
    if (parsed.event === 'error') {
      throw new Error(parsed.data?.message || '简报生成失败')
    }
    // One network read may contain thousands of token events. Yield to a
    // browser task periodically so the live Vue preview can actually paint
    // before the stream reaches its completion event.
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
    if (!completed) throw new Error('简报流提前结束，未收到完成标记')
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
}

export async function getLatestReportHtml(sourceId, options = {}) {
  getReportSource(sourceId)
  const response = await request(`/api/reports/${encodeURIComponent(sourceId)}/latest/render`, options)
  return response.text()
}

export async function getLatestReportMarkdown(sourceId, options = {}) {
  getReportSource(sourceId)
  const response = await request(`/api/reports/${encodeURIComponent(sourceId)}/latest/markdown/render`, options)
  const payload = await response.json()
  if (typeof payload?.markdown !== 'string' || !Array.isArray(payload?.charts)) {
    throw new Error('Markdown 简报响应格式无效')
  }
  return payload
}

export async function getReportHistory(sourceId, { offset = 0, limit = 12, ...options } = {}) {
  getReportSource(sourceId)
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  const response = await request(`/api/reports/${encodeURIComponent(sourceId)}/history?${query}`, options)
  return response.json()
}

export async function getHistoricalReportHtml(sourceId, reportId, options = {}) {
  getReportSource(sourceId)
  const response = await request(`/api/reports/${encodeURIComponent(sourceId)}/history/${encodeURIComponent(String(reportId))}/render`, options)
  return response.text()
}

export async function getHistoricalReportMarkdown(sourceId, reportId, options = {}) {
  getReportSource(sourceId)
  const response = await request(`/api/reports/${encodeURIComponent(sourceId)}/history/${encodeURIComponent(String(reportId))}/markdown/render`, options)
  const payload = await response.json()
  if (typeof payload?.markdown !== 'string' || !Array.isArray(payload?.charts)) {
    throw new Error('历史 Markdown 简报响应格式无效')
  }
  return payload
}
