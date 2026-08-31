function list(value) {
  if (Array.isArray(value)) return value
  return value == null ? [] : [value]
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
