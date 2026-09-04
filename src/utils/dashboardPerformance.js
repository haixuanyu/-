const AUDIT_LIMIT = 120
const auditEnabled = Boolean(
  import.meta.env?.DEV
  || (typeof location !== 'undefined' && new URLSearchParams(location.search).has('chartAudit')),
)

const audit = {
  batches: [],
  network: [],
  requestOutcomes: [],
  longTasks: [],
  chartLongTasks: [],
}
const activeBatches = new Map()
const pendingInteractions = new Map()

export const DASHBOARD_PERFORMANCE_BUDGETS = Object.freeze({
  warmRequestP95Ms: 500,
  firstChartAfterDataP95Ms: 600,
  allChartsP95Ms: 1500,
  interactionFeedbackMs: 100,
  longTaskMs: 200,
})

function now() {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
}

function cap(items) {
  if (items.length > AUDIT_LIMIT) items.splice(0, items.length - AUDIT_LIMIT)
}

function rebuildChartLongTasks() {
  audit.chartLongTasks = audit.longTasks.filter((entry) => {
    const startTime = Number(entry.startTime)
    const endTime = startTime + Number(entry.duration)
    return audit.batches.some((batch) => {
      // Map/Cesium startup is deliberately outside the chart budget.  The
      // observer can see such a task before dataReadyAt is written, so the
      // classification is rebuilt on every expose after the marker exists.
      const chartStart = Number(batch.dataReadyAt)
      const chartEnd = Number(batch.allChartsAt ?? now())
      return Number.isFinite(chartStart)
        && startTime < chartEnd
        // Attribute a task to charts only when it begins after data is
        // available.  A task that began before the marker (for example a
        // Cesium/Vue commit finishing during the response) belongs to page
        // startup even if its tail crosses dataReadyAt.
        && startTime >= chartStart
        && endTime > startTime
    })
  })
  cap(audit.chartLongTasks)
}

function exposeAudit() {
  if (!auditEnabled || typeof globalThis === 'undefined') return
  rebuildChartLongTasks()
  audit.performance = summarizeDashboardPerformance(getDashboardChartAudit())
  audit.budget = evaluateDashboardPerformance(getDashboardChartAudit())
  globalThis.__DASHBOARD_CHART_AUDIT__ = audit
  if (typeof document !== 'undefined') {
    document.documentElement.setAttribute('data-dashboard-chart-audit', JSON.stringify(audit))
  }
}

if (auditEnabled && typeof PerformanceObserver !== 'undefined') {
  try {
    const observer = new PerformanceObserver((list) => {
      list.getEntries().forEach(entry => audit.longTasks.push({
        startTime: Number(entry.startTime.toFixed(2)),
        duration: Number(entry.duration.toFixed(2)),
      }))
      cap(audit.longTasks)
      exposeAudit()
    })
    observer.observe({ type: 'longtask', buffered: true })
  } catch {
    // Long Task timing is optional; request/render metrics remain available.
  }
}
exposeAudit()

export function beginDashboardBatchAudit(key, expectedIds, { cacheHit = false } = {}) {
  if (!auditEnabled) return
  const startedAt = now()
  const interactionStartedAt = pendingInteractions.get(key) ?? null
  pendingInteractions.delete(key)
  const batch = {
    key,
    expectedIds: [...new Set(expectedIds || [])],
    renderedIds: [],
    cacheHit,
    interactionStartedAt,
    startedAt,
    dataReadyAt: null,
    firstChartAt: null,
    allChartsAt: null,
    dataReadyMs: null,
    firstChartMs: null,
    firstChartAfterDataMs: null,
    allChartsMs: null,
    interactionToFirstChartMs: null,
    interactionToAllChartsMs: null,
  }
  activeBatches.set(key, batch)
  audit.batches.push(batch)
  cap(audit.batches)
  exposeAudit()
}

/** Mark the instant a user selection changes, before the latest-only debounce. */
export function markDashboardSelectionStarted(key) {
  if (!auditEnabled) return
  const normalizedKey = String(key || '')
  if (!normalizedKey) return
  pendingInteractions.set(normalizedKey, now())
  while (pendingInteractions.size > AUDIT_LIMIT) {
    pendingInteractions.delete(pendingInteractions.keys().next().value)
  }
}

export function markDashboardDataReady(key) {
  if (!auditEnabled) return
  const batch = activeBatches.get(key)
  if (!batch || batch.dataReadyAt != null) return
  batch.dataReadyAt = now()
  batch.dataReadyMs = Number((batch.dataReadyAt - batch.startedAt).toFixed(2))
  exposeAudit()
}

export function markDashboardChartRendered(key, chartId, renderMs = null, details = {}) {
  if (!auditEnabled) return
  const batch = activeBatches.get(key)
  if (!batch || batch.allChartsAt != null || batch.renderedIds.includes(chartId)) return
  const completedAt = now()
  batch.renderedIds.push(chartId)
  if (!Array.isArray(batch.renderTimings)) batch.renderTimings = []
  batch.renderTimings.push({
    chartId,
    completedAt: Number(completedAt.toFixed(2)),
    renderMs: Number.isFinite(Number(renderMs))
      ? Number(Number(renderMs).toFixed(2))
      : null,
    buildMs: Number.isFinite(Number(details?.buildMs))
      ? Number(Number(details.buildMs).toFixed(2))
      : null,
  })
  if (batch.firstChartAt == null) {
    batch.firstChartAt = completedAt
    batch.firstChartMs = Number((completedAt - batch.startedAt).toFixed(2))
    if (batch.dataReadyAt != null) {
      batch.firstChartAfterDataMs = Number((completedAt - batch.dataReadyAt).toFixed(2))
    }
    if (batch.interactionStartedAt != null) {
      batch.interactionToFirstChartMs = Number((completedAt - batch.interactionStartedAt).toFixed(2))
    }
  }
  if (batch.expectedIds.every(id => batch.renderedIds.includes(id))) {
    batch.allChartsAt = completedAt
    batch.allChartsMs = Number((completedAt - batch.startedAt).toFixed(2))
    if (batch.interactionStartedAt != null) {
      batch.interactionToAllChartsMs = Number((completedAt - batch.interactionStartedAt).toFixed(2))
    }
    activeBatches.delete(key)
  }
  exposeAudit()
}

export function recordDashboardNetworkTiming(timing) {
  if (!auditEnabled) return
  audit.network.push({ recordedAt: now(), ...timing })
  cap(audit.network)
  exposeAudit()
}

/** Record the terminal state of a dashboard request without treating a user
 * initiated cancellation as a transport failure. */
export function recordDashboardRequestOutcome(type, key = '') {
  if (!auditEnabled) return
  audit.requestOutcomes.push({ recordedAt: now(), type: String(type || 'unknown'), key: String(key || '') })
  cap(audit.requestOutcomes)
  exposeAudit()
}

function percentile(values, rank = 0.95) {
  const sorted = values
    .map(Number)
    .filter(Number.isFinite)
    .sort((left, right) => left - right)
  if (!sorted.length) return null
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(sorted.length * rank) - 1))
  return Number(sorted[index].toFixed(2))
}

/** Return a serialisable copy for browser diagnostics and CI reports. */
export function getDashboardChartAudit() {
  return {
    batches: audit.batches.map(batch => ({ ...batch, expectedIds: [...batch.expectedIds], renderedIds: [...batch.renderedIds], renderTimings: batch.renderTimings ? batch.renderTimings.map(item => ({ ...item })) : [] })),
    network: audit.network.map(item => ({ ...item })),
    requestOutcomes: audit.requestOutcomes.map(item => ({ ...item })),
    longTasks: audit.longTasks.map(item => ({ ...item })),
    chartLongTasks: audit.chartLongTasks.map(item => ({ ...item })),
  }
}

export function summarizeDashboardPerformance(snapshot = getDashboardChartAudit()) {
  const batches = Array.isArray(snapshot?.batches) ? snapshot.batches : []
  const network = Array.isArray(snapshot?.network) ? snapshot.network : []
  const requestOutcomes = Array.isArray(snapshot?.requestOutcomes) ? snapshot.requestOutcomes : []
  const longTasks = Array.isArray(snapshot?.chartLongTasks)
    ? snapshot.chartLongTasks
    : Array.isArray(snapshot?.longTasks) ? snapshot.longTasks : []
  const outcomeCounts = Object.fromEntries(
    [...new Set(requestOutcomes.map(item => String(item.type || 'unknown')))].map(type => [
      type,
      requestOutcomes.filter(item => String(item.type || 'unknown') === type).length,
    ]),
  )
  const completedRequests = Number(outcomeCounts.completed || 0)
  const cancelledRequests = Number(outcomeCounts.aborted || 0)
  const realFailureRequests = ['timeout', 'http', 'parse', 'offline']
    .reduce((total, type) => total + Number(outcomeCounts[type] || 0), 0)
  const terminalRequests = completedRequests + cancelledRequests + realFailureRequests
  const finalSelectionCompletionMs = percentile(
    batches.filter(item => item.allChartsMs != null).map(item => item.allChartsMs),
  )
  return {
    sampleCounts: {
      batches: batches.length,
      network: network.length,
      longTasks: longTasks.length,
      requestOutcomes: requestOutcomes.length,
    },
    requestOutcomes: outcomeCounts,
    cancellationRate: terminalRequests ? Number((cancelledRequests / terminalRequests).toFixed(4)) : null,
    realFailureRate: terminalRequests ? Number((realFailureRequests / terminalRequests).toFixed(4)) : null,
    finalSelectionCompletionMs,
    p95: {
      warmRequestMs: percentile(network.filter(item => [
        'fresh',
        'shared',
        'not-modified',
        'summary-memory',
        'summary-db',
        'summary-refreshed',
      ].includes(String(item.cache))).map(item => item.totalMs)),
      firstChartAfterDataMs: percentile(batches.map(item => item.firstChartAfterDataMs)),
      allChartsMs: finalSelectionCompletionMs,
      interactionToFirstChartMs: percentile(batches.map(item => item.interactionToFirstChartMs)),
      interactionToAllChartsMs: percentile(batches.map(item => item.interactionToAllChartsMs)),
    },
    maxLongTaskMs: longTasks.length ? Number(Math.max(...longTasks.map(item => Number(item.duration) || 0)).toFixed(2)) : null,
  }
}

export function evaluateDashboardPerformance(snapshot = getDashboardChartAudit(), budgets = DASHBOARD_PERFORMANCE_BUDGETS) {
  const summary = summarizeDashboardPerformance(snapshot)
  const violations = []
  const checks = [
    ['warmRequestP95Ms', summary.p95.warmRequestMs, budgets.warmRequestP95Ms],
    ['firstChartAfterDataP95Ms', summary.p95.firstChartAfterDataMs, budgets.firstChartAfterDataP95Ms],
    ['allChartsP95Ms', summary.p95.allChartsMs, budgets.allChartsP95Ms],
    ['longTaskMs', summary.maxLongTaskMs, budgets.longTaskMs],
  ]
  checks.forEach(([name, actual, limit]) => {
    if (actual != null && Number(actual) > Number(limit)) violations.push({ name, actual, limit })
  })
  return { pass: violations.length === 0, budgets, summary, violations }
}
