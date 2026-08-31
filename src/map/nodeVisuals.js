const GENERIC_METRICS = new Set([
  '真实贸易记录派生标签',
  '真实库存记录派生标签',
  '真实数据库节点',
  '地图节点',
  '持续监测',
  '行政边界',
])

function finiteNumber(value) {
  if (value === null || value === undefined || String(value).trim() === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

export function getNodeNumericValue(item) {
  if (!item || typeof item !== 'object') return null
  const candidates = [
    item.value,
    item.metricValue,
    item.nodeValue,
    item.stockQuantity,
    item.quantity,
    item.amount,
    item.tradeValue,
    item.volume,
    item.alertScore,
    item.severity,
  ]
  for (const candidate of candidates) {
    const value = finiteNumber(candidate)
    if (value !== null) return value
  }
  return null
}

export function formatNodeNumber(value) {
  const parsed = finiteNumber(value)
  if (parsed === null) return ''
  return parsed.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

export function getNodeDisplayMetric(item) {
  const metric = String(item?.metric || '').trim()
  if (metric && !GENERIC_METRICS.has(metric)) {
    const change = finiteNumber(item?.changePct ?? item?.change)
    if (item?.entityType === 'price' && change !== null && !/%/.test(metric)) {
      const direction = change > 0 ? '↑' : change < 0 ? '↓' : '→'
      return `${metric} · ${direction}${Math.abs(change).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}%`
    }
    return metric
  }

  const value = getNodeNumericValue(item)
  if (value !== null) {
    const unit = String(item?.unit || '').trim()
    return `${formatNodeNumber(value)}${unit ? ` ${unit}` : ''}`.trim()
  }

  const status = String(item?.status || '').trim()
  return status && !GENERIC_METRICS.has(status) ? status : ''
}

export function buildNodeLabelText(item) {
  const name = String(item?.name || '未命名节点').trim() || '未命名节点'
  const metric = getNodeDisplayMetric(item)
  return metric ? `${name}\n${metric}` : name
}

export function createNodeValueScale(items, valueAccessor = getNodeNumericValue) {
  const values = (Array.isArray(items) ? items : [])
    .map(item => finiteNumber(valueAccessor(item)))
    .filter(value => value !== null)
    .map(value => Math.abs(value))
  if (!values.length) return null
  return {
    min: Math.min(...values),
    max: Math.max(...values),
  }
}

export function getNodePixelSize(value, scale, { minSize = 8, maxSize = 15, fallbackSize = minSize } = {}) {
  const parsed = finiteNumber(value)
  if (parsed === null || !scale) return fallbackSize
  const magnitude = Math.abs(parsed)
  const minimum = finiteNumber(scale.min)
  const maximum = finiteNumber(scale.max)
  if (minimum === null || maximum === null || maximum <= minimum) {
    return Math.round((minSize + maxSize) / 2)
  }
  const ratio = Math.max(0, Math.min(1, (magnitude - minimum) / (maximum - minimum)))
  return Math.round(minSize + ratio * (maxSize - minSize))
}
