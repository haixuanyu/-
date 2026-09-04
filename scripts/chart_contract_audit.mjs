import { mkdir, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { validateDashboardPayload } from '../src/utils/chartDataValidation.js'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const outputPath = resolve(projectRoot, process.env.CHART_AUDIT_OUTPUT || 'output/chart_contract_audit.json')
const baseUrl = process.env.BACKEND_URL || `http://127.0.0.1:${process.env.BACKEND_PORT || process.env.SERVER_PORT || 8765}`
const commodities = ['corn', 'soybean', 'crude_oil', 'natural_gas', 'iron_ore']
const years = Array.from({ length: 7 }, (_, index) => 2020 + index)
const expectedChartIds = ['C01', 'C02', 'C04', 'C05', 'C06', 'C07', 'C09', 'C10', 'C11', 'C12', 'C13', 'C14', 'C15', 'C16', 'C17', 'C18']
// Building all sixteen cards in one cold request can exceed the API's
// synchronous chart-build deadline even though each dashboard slot is fast
// enough on its own.  Audit the same window in small request groups and merge
// the returned chart objects; this exercises every production renderer while
// keeping the audit bounded and representative of the six-card first paint.
const chartGroups = [
  expectedChartIds.slice(0, 6),
  expectedChartIds.slice(6, 12),
  expectedChartIds.slice(12),
]
const timeoutMs = Number(process.env.CHART_AUDIT_TIMEOUT_MS || 45_000)
const groupP95BudgetMs = Number(process.env.CHART_AUDIT_GROUP_P95_MS || 2_000)
// Keep a second gate for the complete three-group audit window. This catches
// the former ~9s all-chart request even when individual six-chart groups look
// healthy after the query split.
const requestP95BudgetMs = Number(process.env.CHART_AUDIT_REQUEST_P95_MS || 6_000)
// Keep the default deliberately conservative: one process-local dashboard
// builder shares the database connection pool, and parallel cold windows can
// starve one another even when each chart group is individually healthy.
const concurrency = Math.max(1, Math.min(8, Number(process.env.CHART_AUDIT_CONCURRENCY || 1)))

async function requestGroup(commodity, year, chartIds) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  const startedAt = performance.now()
  try {
    const query = new URLSearchParams({ commodity, year: String(year), period: 'month', trace: 'summary', ids: chartIds.join(',') })
    const response = await fetch(`${baseUrl}/api/dashboard/charts?${query}`, {
      signal: controller.signal,
      headers: { Accept: 'application/json' },
    })
    const payload = await response.json().catch(() => null)
    const elapsedMs = Number((performance.now() - startedAt).toFixed(2))
    if (!response.ok) return { chartIds, elapsedMs, error: `HTTP ${response.status}` }
    return { chartIds, elapsedMs, payload }
  } catch (error) {
    return { chartIds, elapsedMs: Number((performance.now() - startedAt).toFixed(2)), error: error?.name === 'AbortError' ? 'timeout' : error?.message || 'request failed' }
  } finally {
    clearTimeout(timer)
  }
}

async function request(commodity, year) {
  const startedAt = performance.now()
  const groups = []
  // Keep groups sequential inside one window.  The outer worker pool still
  // covers independent commodity/year windows without hammering one DB.
  for (const chartIds of chartGroups) {
    const group = await requestGroup(commodity, year, chartIds)
    groups.push(group)
    if (group.error) {
      return { commodity, year, elapsedMs: Number((performance.now() - startedAt).toFixed(2)), error: group.error, failedGroup: chartIds }
    }
  }
  const charts = Object.assign({}, ...groups.map(group => group.payload?.charts || {}))
  const payload = { ...(groups[0].payload || {}), charts }
  const validation = validateDashboardPayload(payload)
  const pressureCoverage = auditC18Coverage(charts.C18)
  const returnedIds = Object.keys(charts)
  const missingChartIds = expectedChartIds.filter(id => !returnedIds.includes(id))
  return {
    commodity,
    year,
    elapsedMs: Number((performance.now() - startedAt).toFixed(2)),
    validation,
    pressureCoverage,
    missingChartIds,
    cache: groups.map(group => group.payload?.cache?.status || '').filter(Boolean).join(','),
    groups: groups.map(group => ({ chartIds: group.chartIds, elapsedMs: group.elapsedMs, cache: group.payload?.cache?.status || '' })),
  }
}

function finiteNumber(value) {
  return value !== null && value !== undefined && Number.isFinite(Number(value))
}

/**
 * The schema validator checks aligned arrays, but a valid-shaped C18 payload
 * can still be unusable when every pressure component is null.  Keep this
 * audit explicit so every commodity/year window proves that at least the
 * source-backed supply pressure remains drawable.  A null composite is
 * allowed when the provider has not supplied enough prior same-frequency
 * inventory history; the renderer intentionally falls back to the real
 * supply component and labels that state.
 */
function auditC18Coverage(chart) {
  const issues = []
  if (!chart || typeof chart !== 'object') {
    return { dates: 0, supplyFinite: 0, inventoryFinite: 0, compositeFinite: 0, issues: [{ code: 'C18_MISSING' }] }
  }
  const dates = Array.isArray(chart.dates) ? chart.dates : []
  const supply = Array.isArray(chart.supplyGap) ? chart.supplyGap : []
  const inventory = Array.isArray(chart.inventoryPressure) ? chart.inventoryPressure : []
  const composite = Array.isArray(chart.composite) ? chart.composite : []
  const alignedFields = { supplyGap: supply, inventoryPressure: inventory, composite }
  const finiteCounts = Object.fromEntries(Object.entries(alignedFields).map(([name, values]) => [
    name,
    values.filter(finiteNumber).length,
  ]))
  if (!dates.length) issues.push({ code: 'C18_NO_DATES', message: 'C18 没有可展示的真实时间点' })
  if (dates.length && finiteCounts.supplyGap === 0) {
    issues.push({ code: 'C18_NO_SUPPLY_PRESSURE', message: '所有年度窗口都必须至少保留一个真实供需压力值' })
  }
  for (const [name, values] of Object.entries(alignedFields)) {
    if (values.length && values.length !== dates.length) {
      issues.push({ code: 'C18_LENGTH_MISMATCH', field: name, dates: dates.length, values: values.length })
    }
    if (values.some(value => value != null && !finiteNumber(value))) {
      issues.push({ code: 'C18_NON_FINITE', field: name })
    }
  }
  const coverage = chart.meta?.coverage
  if (coverage === 'unavailable' || coverage === 'frequencyMismatch') {
    issues.push({ code: 'C18_UNAVAILABLE', coverage })
  }
  return {
    dates: dates.length,
    supplyFinite: finiteCounts.supplyGap,
    inventoryFinite: finiteCounts.inventoryPressure,
    compositeFinite: finiteCounts.composite,
    coverage,
    effectiveFrequency: chart.meta?.effectiveFrequency || null,
    latestDate: dates.length ? dates[dates.length - 1] : null,
    issues,
  }
}

async function mapWithConcurrency(items, workerCount, worker) {
  const results = []
  let cursor = 0
  async function run() {
    while (cursor < items.length) {
      const index = cursor++
      results[index] = await worker(items[index])
    }
  }
  await Promise.all(Array.from({ length: Math.min(workerCount, items.length) }, run))
  return results
}

function buildReport(results) {
  const issues = []
  const coverage = {}
  let requestMs = []
  const groupMs = []
  results.forEach(result => {
    requestMs.push(result.elapsedMs)
    ;(result.groups || []).forEach(group => groupMs.push(group.elapsedMs))
    const key = `${result.commodity}|${result.year}`
    coverage[key] = {
      cache: result.cache,
      groups: result.groups || [],
      pressureCoverage: result.pressureCoverage || null,
      missingChartIds: result.missingChartIds || [],
      issueCount: (result.validation?.issues?.length || 0) + (result.pressureCoverage?.issues?.length || 0),
      issues: [...(result.validation?.issues || []), ...(result.pressureCoverage?.issues || [])],
    }
    if (result.error) issues.push({ commodity: result.commodity, year: result.year, code: 'REQUEST_FAILED', message: result.error })
    if (result.missingChartIds?.length) issues.push({ commodity: result.commodity, year: result.year, code: 'MISSING_CHARTS', fields: result.missingChartIds })
    for (const item of result.validation?.issues || []) {
      issues.push({ commodity: result.commodity, year: result.year, ...item })
    }
    for (const item of result.pressureCoverage?.issues || []) {
      issues.push({ commodity: result.commodity, year: result.year, ...item })
    }
  })
  requestMs = requestMs.filter(Number.isFinite).sort((left, right) => left - right)
  const sortedGroupMs = groupMs.filter(Number.isFinite).sort((left, right) => left - right)
  const p95Index = Math.min(requestMs.length - 1, Math.max(0, Math.ceil(requestMs.length * 0.95) - 1))
  const groupP95Index = Math.min(sortedGroupMs.length - 1, Math.max(0, Math.ceil(sortedGroupMs.length * 0.95) - 1))
  const requestP95Ms = requestMs.length ? Number(requestMs[p95Index].toFixed(2)) : null
  const groupP95Ms = sortedGroupMs.length ? Number(sortedGroupMs[groupP95Index].toFixed(2)) : null
  if (requestP95Ms != null && requestP95Ms > requestP95BudgetMs) {
    issues.push({
      code: 'PERFORMANCE_BUDGET',
      metric: 'requestP95Ms',
      actual: requestP95Ms,
      limit: requestP95BudgetMs,
      message: `完整图表窗口请求 p95 ${requestP95Ms}ms 超过 ${requestP95BudgetMs}ms 门槛`,
    })
  }
  if (groupP95Ms != null && groupP95Ms > groupP95BudgetMs) {
    issues.push({
      code: 'PERFORMANCE_BUDGET',
      metric: 'chartGroupP95Ms',
      actual: groupP95Ms,
      limit: groupP95BudgetMs,
      message: `图表组请求 p95 ${groupP95Ms}ms 超过 ${groupP95BudgetMs}ms 门槛`,
    })
  }
  return {
    generatedAt: new Date().toISOString(),
    baseUrl,
    scope: { commodities, years, period: 'month', expectedChartIds },
    targetCount: commodities.length * years.length,
    resultCount: results.length,
    requestP95Ms,
    requestP95BudgetMs,
    chartGroupP95Ms: groupP95Ms,
    chartGroupP95BudgetMs: groupP95BudgetMs,
    issueCount: issues.length,
    pass: issues.length === 0 && results.length === commodities.length * years.length,
    coverage,
    issues,
  }
}

async function main() {
  const targets = commodities.flatMap(commodity => years.map(year => ({ commodity, year })))
  const results = await mapWithConcurrency(targets, concurrency, target => request(target.commodity, target.year))
  const report = buildReport(results)
  await mkdir(resolve(outputPath, '..'), { recursive: true })
  await writeFile(outputPath, `${JSON.stringify(report, null, 2)}\n`, 'utf8')
  console.log(`[chart-audit] ${report.pass ? 'PASS' : 'FAIL'} ${report.resultCount}/${report.targetCount} windows, ${report.issueCount} issues, request p95 ${report.requestP95Ms ?? '—'} ms`)
  if (!report.pass) {
    report.issues.slice(0, 12).forEach(item => console.error(`[chart-audit] ${item.commodity || ''} ${item.year || ''} ${item.code}: ${item.message || (item.fields || []).join(', ')}`))
    process.exitCode = 1
  }
}

main().catch(error => {
  console.error(`[chart-audit] FAIL ${error.message}`)
  process.exitCode = 1
})
