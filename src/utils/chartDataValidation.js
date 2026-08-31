/**
 * Runtime validation and defensive normalisation for dashboard chart
 * payloads.  The backend remains the source of truth; this module only
 * prevents malformed transport data from reaching ECharts and records a
 * truthful quality warning on the affected chart.
 */

const TIME_SERIES_FIELDS = Object.freeze({
  C01: ['values', 'ma', 'lower', 'upper'],
  C02: ['values', 'mom', 'yoy'],
  C04: ['values', 'z', 'selectedZ'],
  C05: ['values', 'imports', 'exports', 'balance'],
  C06: ['values', 'supply', 'demand', 'stock', 'supplyReference', 'demandReference'],
  C10: ['values', 'netImport'],
  C12: ['values', 'index', 'selectedCommodityIndex', 'energyContribution', 'metalsContribution', 'agricultureContribution'],
  C14: ['values', 'z', 'inventoryZ', 'importsZ', 'balanceZ', 'ma', 'upper', 'lower'],
  C15: ['values', 'energy', 'food', 'selectedCommodityIndex', 'rollingCorrelation'],
  C16: ['values', 'temperatureZ', 'precipitationZ', 'price'],
  C18: ['values', 'composite', 'supplyGap', 'supplyGapRate', 'inventoryPressure', 'inventoryZ'],
  // C11 is a single-period radar vector.  Its arrays are dimensions, not a
  // date-aligned series, so it must not be rejected for lacking `dates`.
  C11: [],
})

const NON_TIME_SERIES_ARRAYS = new Set([
  'calendar', 'nodes', 'links', 'categoryRows', 'summaryRows', 'importRows',
  'exportRows', 'tradeParts', 'usageParts', 'points', 'indicators', 'sources',
  'evidenceIds', 'sourceRecordIds', 'qualityIssues', 'warnings', 'series',
])

function issue(code, message, severity = 'warning', fields = []) {
  return { code, message, severity, fields: [...new Set(fields.filter(Boolean))] }
}

function markChanged(state) {
  state.changed = true
  state.revision = (state.revision || 0) + 1
}

function dateOrder(value) {
  const text = String(value ?? '').trim()
  const match = /^(\d{4})(?:[./-](\d{1,2}|Q[1-4])(?:[./-]\d{1,2})?(?:[T ].*)?)?$/.exec(text)
  if (!match) return null
  const token = match[2] || '0'
  const offset = token.startsWith('Q') ? Number(token.slice(1)) * 3 - 2 : Number(token)
  if (token !== '0' && !token.startsWith('Q') && (offset < 1 || offset > 12)) return null
  return Number(match[1]) * 12 + offset
}

function collectNonFinite(value, path, output) {
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) output.push(path)
    return
  }
  if (Array.isArray(value)) {
    value.forEach((item, index) => collectNonFinite(item, `${path}[${index}]`, output))
    return
  }
  if (value && typeof value === 'object') {
    Object.entries(value).forEach(([key, item]) => collectNonFinite(item, `${path}.${key}`, output))
  }
}

function sanitizeNonFinite(value, state) {
  if (typeof value === 'number') {
    if (Number.isFinite(value)) return value
    markChanged(state)
    return null
  }
  if (Array.isArray(value)) {
    const changedBefore = state.revision || 0
    const copy = value.map(item => sanitizeNonFinite(item, state))
    return (state.revision || 0) === changedBefore ? value : copy
  }
  if (!value || typeof value !== 'object') return value
  const changedBefore = state.revision || 0
  const copy = {}
  Object.entries(value).forEach(([key, item]) => {
    copy[key] = sanitizeNonFinite(item, state)
  })
  return (state.revision || 0) === changedBefore ? value : copy
}

function addAlignmentIssues(chartId, chart, issues) {
  const dates = Array.isArray(chart.dates) ? chart.dates : null
  const fields = TIME_SERIES_FIELDS[chartId] || Object.keys(chart).filter(key => (
    Array.isArray(chart[key]) && !NON_TIME_SERIES_ARRAYS.has(key)
  ))
  if (!dates) {
    const presentSeries = fields.filter(field => Array.isArray(chart[field]))
    if (presentSeries.length) {
      issues.push(issue(
        'MISSING_DATES',
        `时间序列缺少 dates（${presentSeries.join('、')}）`,
        'error',
        ['dates', ...presentSeries],
      ))
    }
    return
  }
  fields.forEach((field) => {
    if (!Array.isArray(chart[field])) return
    if (chart[field].length !== dates.length) {
      issues.push(issue(
        'LENGTH_MISMATCH',
        `${field} 与 dates 长度不一致（${chart[field].length}/${dates.length}）`,
        'error',
        [field, 'dates'],
      ))
    }
  })
}

function validateChart(chartId, chart) {
  const issues = []
  if (!chart || typeof chart !== 'object' || Array.isArray(chart)) {
    return { issues: [issue('INVALID_CHART_PAYLOAD', '图表载荷不是对象', 'error')], stats: { points: 0 } }
  }

  const dates = Array.isArray(chart.dates) ? chart.dates : null
  if (dates) {
    let previous = null
    dates.forEach((value, index) => {
      const current = dateOrder(value)
      if (current == null) {
        issues.push(issue('INVALID_DATE', `无法解析日期：${String(value ?? '') || '空值'}`, 'error', [`dates[${index}]`]))
      }
      if (current != null && previous != null && current < previous) {
        issues.push(issue('DATES_NOT_MONOTONIC', '日期序列不是升序', 'error', [`dates[${index}]`]))
      }
      if (current != null) previous = current
    })
  }
  addAlignmentIssues(chartId, chart, issues)

  const nonFinitePaths = []
  collectNonFinite(chart, `charts.${chartId}`, nonFinitePaths)
  if (nonFinitePaths.length) {
    issues.push(issue(
      'NON_FINITE_VALUE',
      `发现 ${nonFinitePaths.length} 个 NaN/Infinity 值，已转为空值`,
      'error',
      nonFinitePaths.slice(0, 20),
    ))
  }

  const points = dates?.length || 0
  return { issues, stats: { points, dateCount: points } }
}

/**
 * Validate a complete dashboard response without mutating the caller's
 * object.  `valid` means that no error-level contract issue was found.
 */
export function validateDashboardPayload(payload) {
  const charts = payload?.charts
  if (!charts || typeof charts !== 'object' || Array.isArray(charts)) {
    return {
      valid: false,
      issues: [issue('INVALID_DASHBOARD_PAYLOAD', '响应缺少 charts 对象', 'error')],
      charts: {},
    }
  }
  const chartResults = {}
  const issues = []
  Object.entries(charts).forEach(([chartId, chart]) => {
    const result = validateChart(chartId, chart)
    chartResults[chartId] = result
    result.issues.forEach(item => issues.push({ chartId, ...item }))
  })
  return {
    valid: !issues.some(item => item.severity === 'error'),
    issues,
    charts: chartResults,
  }
}

function normaliseAlignedSeries(chartId, chart, state) {
  if (!chart || typeof chart !== 'object' || Array.isArray(chart)) return chart
  const dates = Array.isArray(chart.dates) ? chart.dates : null
  if (!dates) return chart
  const fields = TIME_SERIES_FIELDS[chartId] || Object.keys(chart).filter(key => (
    Array.isArray(chart[key]) && !NON_TIME_SERIES_ARRAYS.has(key)
  ))
  const copy = { ...chart }
  fields.forEach((field) => {
    if (!Array.isArray(chart[field]) || chart[field].length === dates.length) return
    markChanged(state)
    copy[field] = dates.map((_, index) => chart[field][index] ?? null)
  })
  return copy
}

/**
 * Make a transport payload safe for ECharts and attach quality metadata.  No
 * value is invented: malformed numeric values become null and misaligned
 * series are padded with nulls so the missing observation remains visible.
 */
export function normalizeDashboardPayload(payload) {
  const validation = validateDashboardPayload(payload)
  if (!payload || typeof payload !== 'object' || !payload.charts) return { payload, validation }
  const state = { changed: false, revision: 0 }
  const charts = {}
  Object.entries(payload.charts).forEach(([chartId, chart]) => {
    const normalised = normaliseAlignedSeries(chartId, chart, state)
    const sanitized = sanitizeNonFinite(normalised, state)
    const result = validation.charts[chartId]
    if (result?.issues?.length) {
      const meta = { ...(sanitized?.meta || {}) }
      const existing = Array.isArray(meta.qualityIssues) ? meta.qualityIssues : []
      const additions = result.issues.map(item => ({
        code: item.code,
        severity: item.severity,
        message: item.message,
        fields: item.fields,
      }))
      meta.qualityIssues = [...existing, ...additions]
      meta.qualityStatus = result.issues.some(item => item.severity === 'error') ? 'invalid' : 'warning'
      charts[chartId] = { ...sanitized, meta }
    } else {
      charts[chartId] = sanitized
    }
  })
  if (!state.changed && Object.keys(charts).every(key => charts[key] === payload.charts[key])) {
    return { payload, validation }
  }
  return { payload: { ...payload, charts }, validation }
}

export { TIME_SERIES_FIELDS }
