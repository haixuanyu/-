import { CHART_REGISTRY, SLOT_KEYS } from './dashboardLayout.js'

export const HOMEPAGE_FALLBACK_POOL = Object.freeze(['C01', 'C02', 'C04', 'C12', 'C14', 'C15', 'C17'])
const STANDARD_COMMODITIES = Object.freeze(['crude_oil', 'soybean', 'corn', 'iron_ore', 'natural_gas'])
const CROP_COMMODITIES = new Set(['corn', 'soybean'])

// This is only the offline catalog used before the API responds. Live catalog
// capabilities take precedence once available.
const STATIC_METRICS = Object.freeze({
  crude_oil: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage'],
  soybean: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage', 'weather_temperature', 'weather_precipitation', 'weather_anomaly'],
  corn: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage', 'weather_temperature', 'weather_precipitation', 'weather_anomaly'],
  iron_ore: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage'],
  natural_gas: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage'],
})

const CHART_REQUIREMENTS = Object.freeze({
  C01: { all: [['price']] },
  C02: { all: [['portfolio_price']] },
  C04: { all: [['portfolio_price']] },
  C05: { all: [['imports', 'exports']] },
  C06: { all: [['supply', 'demand', 'inventory']] },
  C07: { all: [['trade_flow']] },
  C09: { any: [['trade_flow'], ['usage']] },
  C10: { all: [['price', 'imports', 'exports']] },
  C11: { all: [['price', 'inventory', 'imports']] },
  C12: { all: [['portfolio_price']] },
  C13: { all: [['trade_flow']] },
  C14: { all: [['portfolio_price']] },
  C15: { all: [['portfolio_price']] },
  C16: { all: [['price', 'weather_temperature', 'weather_precipitation']] },
  C17: { all: [['price']] },
  C18: { all: [['supply', 'demand', 'inventory']] },
})

function optionFor(commodity, catalogOptions = []) {
  return catalogOptions.find(item => item?.value === commodity) || null
}

function metricsFor(commodity, catalogOptions = []) {
  const option = optionFor(commodity, catalogOptions)
  if (Array.isArray(option?.availableMetrics) && option.availableMetrics.length) {
    return new Set(option.availableMetrics.map(value => String(value)))
  }
  return new Set(STATIC_METRICS[commodity] || [])
}

function hasPortfolioPrice(catalogOptions) {
  return STANDARD_COMMODITIES.every(item => metricsFor(item, catalogOptions).has('price'))
}

export function isHomepageChartCompatible(chartId, commodity, catalogOptions = []) {
  const requirements = CHART_REQUIREMENTS[chartId]
  if (!requirements) return false
  const metrics = metricsFor(commodity, catalogOptions)
  if (chartId === 'C16' && !CROP_COMMODITIES.has(commodity)) return false
  const check = group => group.every(metric => metric === 'portfolio_price' ? hasPortfolioPrice(catalogOptions) : metrics.has(metric))
  if (requirements.all?.some(check)) return true
  return Boolean(requirements.any?.some(check))
}

function replacementCandidates(chartId) {
  if (chartId === 'C16') return ['C15', 'C04', ...HOMEPAGE_FALLBACK_POOL]
  if (chartId === 'C06' || chartId === 'C18' || chartId === 'C11') return ['C14', 'C04', ...HOMEPAGE_FALLBACK_POOL]
  return [...HOMEPAGE_FALLBACK_POOL]
}

function reasonFor(chartId, commodity) {
  if (chartId === 'C16') {
    return `${commodity} 不适用气象联动或缺少可用气象数据`
  }
  if (chartId === 'C06' || chartId === 'C18') {
    return '缺少完整的真实供需库存记录'
  }
  if (chartId === 'C11') {
    return '缺少产品风险画像所需的完整库存/贸易记录'
  }
  return '当前商品缺少该图表所需的真实数据结构'
}

function candidateChartIds(chartId) {
  return [...new Set([chartId, ...replacementCandidates(chartId), ...CHART_REGISTRY.map(item => item.id)])]
}

/**
 * Resolve only the current homepage view. The persisted layout object is
 * never modified, and every slot receives a unique effective chart ID.
 */
export function resolveHomepageLayout(layout, { commodity, catalogOptions = [] } = {}) {
  const used = new Set()
  const slots = {}
  const selected = []

  SLOT_KEYS.forEach(({ key }) => {
    const requestedId = layout?.slots?.[key] || layout?.selectedCharts?.[selected.length] || 'C01'
    const candidate = candidateChartIds(requestedId).find(chartId => (
      !used.has(chartId) && isHomepageChartCompatible(chartId, commodity, catalogOptions)
    ))
    const chartId = candidate || CHART_REGISTRY.find(item => !used.has(item.id))?.id || requestedId
    used.add(chartId)
    selected.push(chartId)
    const replaced = chartId !== requestedId
    slots[key] = {
      chartId,
      requestedId,
      replacementFrom: replaced ? requestedId : null,
      replacementReason: replaced ? reasonFor(requestedId, commodity) : '',
    }
  })

  return {
    slots,
    chartIds: selected,
    selectedCharts: selected,
  }
}

export function resolveHomepageChartIds(layout, options = {}) {
  return resolveHomepageLayout(layout, options).chartIds
}
