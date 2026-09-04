export const chartColors = {
  primary: '#00e5ff',
  secondary: '#ffab40',
  muted: '#a9c3d3',
  positive: '#69f0ae',
  danger: '#ff5252',
  cool: '#448aff',
  text: '#f2fbff',
  surface: '#071a31',
  grid: 'rgba(177, 215, 232, 0.09)',
  axis: 'rgba(177, 215, 232, 0.24)',
}

export const CHART_LABEL_FONT_SIZE = 11
export const CHART_VISUAL_VERSION = 'display-v10'

export const chartVisual = Object.freeze({
  animation: { enter: 220, update: 140 },
  line: { primary: 2.4, secondary: 1.55, reference: 1.1 },
  symbol: { normal: 4, important: 7 },
  density: {
    compact: { maxAxisLabels: 4, fontSize: 10, legendFontSize: 10, barWidth: 10 },
    standard: { maxAxisLabels: 6, fontSize: 11, legendFontSize: 10, barWidth: 13 },
    expanded: { maxAxisLabels: 8, fontSize: 12, legendFontSize: 11, barWidth: 16 },
  },
  risk: {
    safe: 'rgba(105, 240, 174, 0.045)',
    warning: 'rgba(255, 171, 64, 0.065)',
    danger: 'rgba(255, 82, 82, 0.075)',
  },
})

export function resolveChartDensity(size = {}) {
  const width = Number(size.width) || 0
  const height = Number(size.height) || 0
  if (width >= 620 && height >= 300) return 'expanded'
  if (width >= 390 && height >= 180) return 'standard'
  return 'compact'
}

// The chart body is the flex remainder below a data-dependent heading.  A
// heading can gain or lose a line when real-data metadata arrives, so using
// the raw breakpoint here can create a feedback loop (compact -> standard ->
// compact) that makes chart-top labels visibly resize.  Keep the existing
// breakpoints for cold classification, but require a small extra margin when
// promoting and allow a matching margin when demoting.
export function resolveStableChartDensity(size = {}, currentDensity = 'compact', hysteresis = 16) {
  const width = Number(size.width) || 0
  const height = Number(size.height) || 0
  const current = ['compact', 'standard', 'expanded'].includes(currentDensity)
    ? currentDensity
    : 'compact'
  const margin = Math.max(0, Number(hysteresis) || 0)
  const standardEnter = { width: 390 + margin, height: 180 + margin }
  const standardLeave = { width: 390 - margin, height: 180 - margin }
  const expandedEnter = { width: 620 + margin, height: 300 + margin }
  const expandedLeave = { width: 620 - margin, height: 300 - margin }

  if (current === 'compact') {
    if (width >= expandedEnter.width && height >= expandedEnter.height) return 'expanded'
    if (width >= standardEnter.width && height >= standardEnter.height) return 'standard'
    return 'compact'
  }
  if (current === 'standard') {
    if (width >= expandedEnter.width && height >= expandedEnter.height) return 'expanded'
    if (width < standardLeave.width || height < standardLeave.height) return 'compact'
    return 'standard'
  }
  if (width < expandedLeave.width || height < expandedLeave.height) {
    return width >= standardEnter.width && height >= standardEnter.height ? 'standard' : 'compact'
  }
  return 'expanded'
}

export function chartAnimationEnabled({ prefersReducedMotion = false, structuralChange = false } = {}) {
  return !prefersReducedMotion && !structuralChange
}

export function densityTokens(density = 'standard') {
  return chartVisual.density[density] || chartVisual.density.standard
}

export function validValueStats(values = []) {
  const valid = values
    .map((value, index) => ({ value: value == null || value === '' ? Number.NaN : Number(value), index }))
    .filter(item => Number.isFinite(item.value))
  if (!valid.length) return { count: 0, latest: null, min: null, max: null }
  return {
    count: valid.length,
    latest: valid.at(-1),
    min: valid.reduce((result, item) => item.value < result.value ? item : result),
    max: valid.reduce((result, item) => item.value > result.value ? item : result),
  }
}

export function formatChartValue(value, unit = '', maximumFractionDigits = 2) {
  if (value == null || value === '') return '暂无观测'
  const numeric = Number(value)
  if (!Number.isFinite(numeric)) return '暂无观测'
  const formatted = new Intl.NumberFormat('zh-CN', { maximumFractionDigits }).format(numeric)
  return unit ? `${formatted} ${unit}` : formatted
}

export function directValueGraphic(values, unit = '', density = 'standard', options = {}) {
  const stats = validValueStats(values)
  if (!stats.count) return []
  const expanded = density === 'expanded'
  const latest = formatChartValue(stats.latest.value, unit, options.maximumFractionDigits ?? 2)
  const range = expanded
    ? `  区间 ${formatChartValue(stats.min.value, unit, options.maximumFractionDigits ?? 2)} – ${formatChartValue(stats.max.value, unit, options.maximumFractionDigits ?? 2)}`
    : ''
  return [{
    id: 'direct-value-summary',
    type: 'text',
    right: 8,
    top: options.top ?? 3,
    silent: true,
    z: 20,
    style: {
      text: `最新 ${latest}${range}  ·  ${stats.count} 个观测`,
      fill: chartText.muted,
      font: `${density === 'compact' ? 8 : 9}px sans-serif`,
      textAlign: 'right',
    },
  }]
}

export function latestPointMark(values = [], unit = '', color = chartColors.primary) {
  const stats = validValueStats(values)
  if (!stats.latest) return undefined
  return {
    silent: true,
    symbol: 'circle',
    symbolSize: chartVisual.symbol.important,
    label: { show: false },
    itemStyle: { color, borderColor: '#e9fcff', borderWidth: 1.5 },
    data: [{ coord: [stats.latest.index, stats.latest.value], value: stats.latest.value, name: `最新 ${formatChartValue(stats.latest.value, unit)}` }],
  }
}

// Chart text is rendered over a very dark, semi-transparent background. Keep
// the palette distinct from the series colours, but lift the low-contrast
// blue-gray labels enough that axis values and legends remain readable.
export const chartText = {
  axis: '#c4dbe9',
  axisName: '#d6ebf5',
  legend: '#cfe5f1',
  muted: '#a9c3d3',
  strong: '#f2fbff',
}

const readableTextColors = new Map([
  ['#a9bfce', chartText.axis],
  ['#acc3d3', chartText.legend],
  ['#9fb8ca', chartText.axisName],
  ['#819bae', chartText.axis],
  ['#7893a8', chartText.muted],
  ['#7894a9', chartText.muted],
  ['#718da1', chartText.muted],
  ['#607e95', chartText.muted],
  ['#66849b', chartText.muted],
  ['#6f899c', chartText.muted],
  ['#8fa9ba', chartText.axisName],
  ['#9db7c8', chartText.axisName],
  ['#b4cad7', chartText.axisName],
  ['#bcd1df', chartText.legend],
  ['#bfd3df', chartText.strong],
  ['#8ca6ba', chartText.muted],
])

const textStyleKeys = new Set([
  'axisLabel',
  'axisName',
  'dayLabel',
  'label',
  'legend',
  'monthLabel',
  'nameTextStyle',
  'textStyle',
  'title',
  'yearLabel',
])

const ACCESSIBLE_DATA_LIMIT = 10

function accessibleNumber(value) {
  const numeric = Number(value)
  if (!Number.isFinite(numeric)) return '无数据'
  // Keep the label compact while avoiding JavaScript's binary floating-point
  // tails (for example 99.99999999999999) in screen-reader output.
  return new Intl.NumberFormat('zh-CN', {
    useGrouping: false,
    maximumFractionDigits: 6,
  }).format(numeric)
}

function accessibleValue(value) {
  if (value == null) return '无数据'
  if (typeof value === 'number') return accessibleNumber(value)
  if (typeof value === 'string') {
    const text = value.trim()
    if (!text || /^(?:nan|-?infinity|undefined|null)$/i.test(text)) return '无数据'
    return text
  }
  if (Array.isArray(value)) return value.map(item => accessibleValue(item)).join('、')
  if (typeof value === 'object') {
    // ECharts data items commonly use {name, value}; retaining the name makes
    // the generated description useful without exposing [object Object].
    if (Object.prototype.hasOwnProperty.call(value, 'value')) {
      const valueText = accessibleValue(value.value)
      const name = value.name == null ? '' : String(value.name).trim()
      return name ? `${name}：${valueText}` : valueText
    }
    return '无数据'
  }
  return String(value)
}

function accessibleSeriesValue(value, seriesName) {
  if (value && typeof value === 'object' && !Array.isArray(value)
    && Object.prototype.hasOwnProperty.call(value, 'value')
    && value.name != null
    && String(value.name).trim() === String(seriesName || '').trim()) {
    return accessibleValue(value.value)
  }
  return accessibleValue(value)
}

function containsMissingData(value) {
  if (value == null) return true
  if (typeof value === 'number') return !Number.isFinite(value)
  if (Array.isArray(value)) return value.some(item => containsMissingData(item))
  if (typeof value === 'object' && Object.prototype.hasOwnProperty.call(value, 'value')) {
    return containsMissingData(value.value)
  }
  return false
}

function accessibleTitle(option) {
  const titles = Array.isArray(option?.title) ? option.title : option?.title ? [option.title] : []
  return titles
    .map(item => item?.text)
    .filter(text => text != null && String(text).trim())
    .map(text => String(text).trim())
    .join('；')
}

/**
 * Give ECharts a deterministic screen-reader description. ECharts' default
 * aria serializer joins raw data values, which turns null points into the
 * literal string "NaN". Missing observations are valid for sparse annual
 * series, so describe them explicitly as "无数据" instead of leaking an
 * implementation detail to users.
 */
export function enhanceChartAccessibility(option) {
  if (!option || typeof option !== 'object' || Array.isArray(option)) return option
  const aria = option.aria && typeof option.aria === 'object' ? option.aria : {}
  const label = aria.label && typeof aria.label === 'object' ? aria.label : {}
  const existing = typeof label.description === 'string' ? label.description.trim() : ''
  if (existing) {
    // Preserve chart-specific descriptions (for example C12) while making
    // the same guarantee for any custom text supplied by a future builder.
    const sanitized = existing.replace(/\b(?:NaN|-?Infinity|undefined|null)\b/gi, '无数据')
    option.aria = { ...aria, enabled: aria.enabled !== false, label: { ...label, description: sanitized } }
    return option
  }

  const series = Array.isArray(option.series) ? option.series : option.series ? [option.series] : []
  if (!series.length) return option
  const title = accessibleTitle(option)
  const seriesLabels = series.slice(0, ACCESSIBLE_DATA_LIMIT).map((item, index) => {
    const name = item?.name ? String(item.name) : `序列${index + 1}`
    const data = Array.isArray(item?.data) ? item.data : []
    if (!data.length) return `${name}：无数据`
    const shown = data.slice(0, ACCESSIBLE_DATA_LIMIT).map(value => accessibleSeriesValue(value, name)).join('；')
    const omitted = data.length > ACCESSIBLE_DATA_LIMIT ? `；其余 ${data.length - ACCESSIBLE_DATA_LIMIT} 个点省略` : ''
    return `${name}：${shown}${omitted}`
  })
  const omittedSeries = series.length > ACCESSIBLE_DATA_LIMIT ? `；其余 ${series.length - ACCESSIBLE_DATA_LIMIT} 个序列省略` : ''
  const hasMissing = series.some(item => Array.isArray(item?.data) && item.data.some(containsMissingData))
  const description = [
    title,
    `共 ${series.length} 个序列`,
    seriesLabels.join('；') + omittedSeries,
    hasMissing ? '缺失点标记为无数据' : '',
  ].filter(Boolean).join('。')
  option.aria = {
    ...aria,
    enabled: aria.enabled !== false,
    label: { ...label, description },
  }
  return option
}

/**
 * Raise the contrast of text supplied by individual chart options without
 * touching the neon series colours or layout. This keeps all chart variants
 * consistent, including options that intentionally define their own axes.
 */
export function enhanceChartText(option) {
  const visit = (value, key = '') => {
    if (Array.isArray(value)) {
      value.forEach(item => visit(item, key))
      return value
    }
    if (!value || typeof value !== 'object') return value

    if (typeof value.color === 'string') {
      const normalized = value.color.toLowerCase()
      if (readableTextColors.has(normalized)) value.color = readableTextColors.get(normalized)
    }
    if (textStyleKeys.has(key)) {
      const currentWeight = Number(value.fontWeight) || 0
      value.fontWeight = Math.max(currentWeight, key === 'title' ? 500 : 500)
      // Individual chart options historically used 8–9px labels in order to
      // fit the old, very tall metadata header.  The header is now compact,
      // so lift those labels to a readable floor in one place and keep all
      // chart variants visually consistent.
      const fontSize = Number(value.fontSize)
      if (Number.isFinite(fontSize) && fontSize > 0 && fontSize < 10) value.fontSize = 10
    }
    if ((key === 'xAxis' || key === 'yAxis') && value.type === 'value') {
      value.alignTicks = false
    }
    if (key === 'series') {
      if (!value.emphasis) value.emphasis = { focus: 'series', blurScope: 'coordinateSystem' }
      if (value.type === 'line' && value.connectNulls == null) value.connectNulls = false
    }
    Object.entries(value).forEach(([childKey, childValue]) => visit(childValue, childKey))
    return value
  }

  return enhanceChartAccessibility(visit(option))
}

export const weatherZ = [1.1, 0.8, -0.4, -1.2, -1.7, -1.1, -0.6, 0.2, 0.7, 1.4, 0.9, 0.2, -0.5, -1.3, -0.8, 0.4, 1.2, 1.6, 0.7]

export function clamp(value, min = 0, max = 100) {
  return Math.min(max, Math.max(min, Number(value) || 0))
}

export function normalizeIndex(values, base = 100) {
  const first = Number(values.find(value => Number.isFinite(Number(value)))) || 1
  return values.map(value => Number(((Number(value) || 0) / first * base).toFixed(1)))
}

export function pearson(left, right) {
  const count = Math.min(left.length, right.length)
  if (count < 2) return 0
  const x = left.slice(-count).map(Number)
  const y = right.slice(-count).map(Number)
  const meanX = x.reduce((sum, value) => sum + value, 0) / count
  const meanY = y.reduce((sum, value) => sum + value, 0) / count
  const numerator = x.reduce((sum, value, index) => sum + (value - meanX) * (y[index] - meanY), 0)
  const denominatorX = Math.sqrt(x.reduce((sum, value) => sum + (value - meanX) ** 2, 0))
  const denominatorY = Math.sqrt(y.reduce((sum, value) => sum + (value - meanY) ** 2, 0))
  return denominatorX && denominatorY ? numerator / (denominatorX * denominatorY) : 0
}

export function bestLag(left, right, maxLag = 3) {
  let best = { lag: 0, r: pearson(left, right) }
  for (let lag = -maxLag; lag <= maxLag; lag += 1) {
    const x = lag < 0 ? left.slice(-lag) : lag > 0 ? left.slice(0, -lag) : left
    const y = lag > 0 ? right.slice(lag) : lag < 0 ? right.slice(0, lag) : right
    if (Math.min(x.length, y.length) < 3) continue
    const r = pearson(x, y)
    if (Math.abs(r) > Math.abs(best.r)) best = { lag, r }
  }
  return best
}

export function weatherSignal(count, offset = 0) {
  return Array.from({ length: count }, (_, index) => {
    const value = weatherZ[(weatherZ.length - count + index + offset + weatherZ.length * 2) % weatherZ.length]
    return Number((value + Math.sin((index + offset) * 0.72) * 0.28).toFixed(2))
  })
}

export function tradeSeries(data, seed = 0) {
  return data.values.map((value, index) => {
    const base = Math.max(20, value / Math.max(data.values[0] || 1, 1) * 100)
    const seasonal = Math.sin((index + seed) * 0.8) * 7
    const imports = Math.round(440 + base * 2.6 + seasonal * 3)
    const exports = Math.round(245 + base * 1.45 - seasonal * 2)
    return { imports, exports, net: imports - exports }
  })
}

export function chartBase() {
  return {
    animationDuration: chartVisual.animation.enter,
    animationDurationUpdate: chartVisual.animation.update,
    animationEasing: 'cubicOut',
    animationEasingUpdate: 'cubicOut',
    aria: { enabled: true, decal: { show: false } },
    tooltip: {
      trigger: 'axis',
      // Keep hover cards inside the chart viewport instead of letting them
      // extend beyond the browser edge on the small-multiple layouts.
      confine: true,
      backgroundColor: 'rgba(4, 15, 34, 0.96)',
      borderColor: 'rgba(92, 203, 226, 0.42)',
      borderWidth: 1,
      padding: [8, 10],
      extraCssText: 'box-shadow:0 8px 22px rgba(0,0,0,.34);border-radius:4px;',
      textStyle: { color: chartColors.text, fontSize: 12, lineHeight: 18 },
      axisPointer: { type: 'line', lineStyle: { color: 'rgba(145, 224, 237, 0.48)', width: 1 } },
      valueFormatter: value => formatChartValue(value),
    },
    grid: { top: 12, right: 20, bottom: 34, left: 28, containLabel: true },
    xAxis: {
      type: 'category',
      alignTicks: false,
      axisLine: { lineStyle: { color: chartColors.axis } },
      axisTick: { lineStyle: { color: chartColors.axis } },
      axisLabel: { color: '#a9bfce', fontSize: CHART_LABEL_FONT_SIZE, hideOverlap: true, showMinLabel: true, showMaxLabel: true },
      boundaryGap: false,
    },
    yAxis: {
      type: 'value',
      alignTicks: false,
      axisLabel: { color: '#a9bfce', fontSize: CHART_LABEL_FONT_SIZE, hideOverlap: true, showMinLabel: true, showMaxLabel: true },
      splitLine: { lineStyle: { color: chartColors.grid } },
    },
  }
}
