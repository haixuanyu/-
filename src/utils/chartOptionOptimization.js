function list(value) {
  if (Array.isArray(value)) return value
  return value == null ? [] : [value]
}

function valueShape(value) {
  if (value == null) return 'null'
  if (Array.isArray(value)) return `array:${value.length}`
  if (typeof value === 'object') {
    return Object.prototype.hasOwnProperty.call(value, 'value') ? 'object:value' : 'object'
  }
  return typeof value
}

function hasMeaningfulValue(value) {
  if (value == null) return false
  if (Array.isArray(value)) return value.some(item => item != null)
  if (typeof value === 'object' && Object.prototype.hasOwnProperty.call(value, 'value')) {
    return hasMeaningfulValue(value.value)
  }
  return true
}

function seriesShape(series, index) {
  const data = Array.isArray(series?.data) ? series.data : []
  const firstValue = data.find(value => value != null)
  const encode = series?.encode && typeof series.encode === 'object'
    ? [series.encode.x ?? null, series.encode.y ?? null]
    : null
  return {
    id: String(series?.id || `${series?.type || 'series'}:${series?.name || index}`),
    type: String(series?.type || ''),
    coordinateSystem: String(series?.coordinateSystem || ''),
    xAxisIndex: Number(series?.xAxisIndex || 0),
    yAxisIndex: Number(series?.yAxisIndex || 0),
    datasetId: series?.datasetId ? String(series.datasetId) : '',
    encode,
    dataShape: series?.datasetId ? 'dataset' : valueShape(firstValue),
    dataPresence: series?.datasetId ? 'dataset' : data.some(hasMeaningfulValue) ? 'populated' : 'empty',
  }
}

/**
 * Return a numeric-value-independent description of the ECharts option shape.
 *
 * Category values and series lengths are deliberately excluded: changing a
 * year or the number of available observations is still a data update that
 * ECharts can interpolate.  Empty-versus-populated data is retained because
 * that boundary needs a complete replacement, while series identity,
 * coordinate type and dataset dimensions prevent a mode/category switch from
 * accidentally merging stale components into the new chart.
 */
export function chartOptionStructureSignature(option) {
  if (!option || typeof option !== 'object' || Array.isArray(option)) return ''
  const axes = axisName => list(option[axisName]).map((axis, index) => ({
    id: String(axis?.id || `${axisName}:${index}`),
    type: String(axis?.type || ''),
    gridIndex: Number(axis?.gridIndex || 0),
  }))
  const datasets = list(option.dataset).map((dataset, index) => {
    const source = Array.isArray(dataset?.source) ? dataset.source : []
    const dimensions = Array.isArray(source[0])
      ? source[0].map(value => String(value))
      : Array.isArray(dataset?.dimensions)
        ? dataset.dimensions.map(value => String(value))
        : []
    const hasData = source.slice(1).some(row => Array.isArray(row) && row.slice(1).some(hasMeaningfulValue))
    return {
      id: String(dataset?.id || `dataset:${index}`),
      dimensions,
      dataPresence: hasData ? 'populated' : 'empty',
    }
  })
  return JSON.stringify({
    series: list(option.series).map(seriesShape),
    xAxis: axes('xAxis'),
    yAxis: axes('yAxis'),
    dataset: datasets,
    gridCount: list(option.grid).length,
  })
}

function setLabelValueAnimation(label, enabled) {
  if (!label || typeof label !== 'object' || label.show === false) return
  label.valueAnimation = enabled
}

/**
 * Apply the short homepage transition and numeric-label interpolation in one
 * place.  Complex coordinate labels (scatter, heatmap, treemap and sankey)
 * are intentionally left alone because their displayed value is an array or
 * a category name rather than a scalar number.
 */
export function configureDashboardChartAnimation(option, { enabled = false, duration = 180 } = {}) {
  if (!option || typeof option !== 'object' || Array.isArray(option)) return option
  const active = Boolean(enabled)
  const transitionDuration = active ? Math.max(0, Number(duration) || 0) : 0
  option.animation = active
  option.animationDuration = transitionDuration
  option.animationDurationUpdate = transitionDuration
  option.animationEasing = 'cubicOut'
  option.animationEasingUpdate = 'cubicOut'

  list(option.series).forEach(series => {
    if (!series || typeof series !== 'object') return
    if (series.type === 'gauge') {
      if (series.detail && typeof series.detail === 'object') {
        series.detail.valueAnimation = active
      }
      return
    }
    if (series.type === 'bar' || series.type === 'line') {
      setLabelValueAnimation(series.label, active)
      setLabelValueAnimation(series.endLabel, active)
    }
  })
  return option
}

function safeId(value) {
  return String(value || 'item')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9\u4e00-\u9fff]+/g, '-')
    .replace(/^-+|-+$/g, '') || 'item'
}

function primitiveSeriesData(data, expectedLength) {
  return Array.isArray(data)
    && data.length === expectedLength
    && data.every(value => value == null || ['number', 'string', 'boolean'].includes(typeof value))
}

function addStableIds(option, chartId) {
  const prefix = safeId(chartId)
  const series = list(option.series)
  series.forEach((item, index) => {
    if (item && !item.id) item.id = `${prefix}-series-${safeId(item.name || item.type)}-${index}`
  })

  for (const axisName of ['xAxis', 'yAxis']) {
    list(option[axisName]).forEach((axis, index) => {
      if (axis && !axis.id) axis.id = `${prefix}-${axisName.toLowerCase()}-${index}`
    })
  }

  list(option.dataset).forEach((dataset, index) => {
    if (dataset && !dataset.id) dataset.id = `${prefix}-dataset-${index}`
  })
}

// ECharts enables tick alignment when multiple value axes are merged into an
// existing instance.  A fixed 0–100 risk scale then produces unreadable tick
// intervals (and a console warning), especially after a compact/expanded
// density switch.  Dashboard axes use deliberately independent units, so
// always make that decision explicit on every x/y axis before setOption.
function disableAxisTickAlignment(option) {
  for (const axisName of ['xAxis', 'yAxis']) {
    list(option[axisName]).forEach((axis) => {
      if (axis && typeof axis === 'object') axis.alignTicks = false
    })
  }
}

function tuneDenseSeries(option) {
  list(option.series).forEach((series) => {
    const pointCount = Array.isArray(series?.data) ? series.data.length : 0
    if (series?.type === 'line' && pointCount > 300) {
      series.showSymbol = false
      series.symbol = 'none'
    }
    if (series?.type === 'scatter' && pointCount > 3000) {
      series.large = true
      series.largeThreshold = 3000
      series.progressive = Math.max(Number(series.progressive) || 0, 2000)
      series.progressiveThreshold = 3000
    }
  })
}

function convertAlignedTimeSeries(option, chartId) {
  const axes = list(option.xAxis)
  const allSeries = list(option.series)
  const datasets = list(option.dataset).slice()

  axes.forEach((axis, axisIndex) => {
    const categories = axis?.type === 'category' && Array.isArray(axis.data) ? axis.data : null
    if (!categories?.length) return

    const candidates = allSeries.filter(series => (
      !series?.coordinateSystem
      && Number(series?.xAxisIndex || 0) === axisIndex
    ))
    if (!candidates.length || !candidates.every(series => (
      ['line', 'bar'].includes(series?.type)
      && primitiveSeriesData(series.data, categories.length)
    ))) return

    const datasetId = `${safeId(chartId)}-dataset-${axisIndex}`
    const dimensions = ['category', ...candidates.map((_, index) => `value_${axisIndex}_${index}`)]
    const source = [dimensions]
    for (let rowIndex = 0; rowIndex < categories.length; rowIndex += 1) {
      source.push([categories[rowIndex], ...candidates.map(series => series.data[rowIndex])])
    }
    datasets.push({ id: datasetId, source })
    delete axis.data
    candidates.forEach((series, seriesIndex) => {
      delete series.data
      series.datasetId = datasetId
      series.encode = { x: 'category', y: dimensions[seriesIndex + 1] }
    })
  })

  if (datasets.length) option.dataset = datasets
}

const DASHBOARD_OPTION_CACHE_LIMIT = 96
const dashboardOptionCache = new Map()

/**
 * Reuse an already-normalized option for the same drawing revision and mode.
 * ECharts receives the same stable option shape, while source/loading metadata
 * can change without rebuilding all formatter and dataset objects.
 */
export function getCachedDashboardOption(key, build) {
  const cacheKey = String(key || '')
  if (dashboardOptionCache.has(cacheKey)) {
    const option = dashboardOptionCache.get(cacheKey)
    dashboardOptionCache.delete(cacheKey)
    dashboardOptionCache.set(cacheKey, option)
    return option
  }
  const option = build()
  if (!option || typeof option !== 'object') return option
  dashboardOptionCache.set(cacheKey, option)
  while (dashboardOptionCache.size > DASHBOARD_OPTION_CACHE_LIMIT) {
    dashboardOptionCache.delete(dashboardOptionCache.keys().next().value)
  }
  return option
}

export function clearDashboardOptionCache() {
  dashboardOptionCache.clear()
}

/** Add deterministic component identities and dataset patches to a fresh option. */
export function optimizeDashboardChartOption(option, chartId) {
  if (!option || typeof option !== 'object') return option
  tuneDenseSeries(option)
  convertAlignedTimeSeries(option, chartId)
  disableAxisTickAlignment(option)
  addStableIds(option, chartId)
  return option
}
