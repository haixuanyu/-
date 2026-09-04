import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const backendPort = Number(process.env.BACKEND_PORT || process.env.SERVER_PORT || 8765)
const baseUrl = process.env.BACKEND_URL || `http://127.0.0.1:${backendPort}`
const commodities = ['corn', 'soybean', 'crude_oil', 'natural_gas', 'iron_ore']
const coreLayers = ['trade-route', 'price', 'supply-demand']
const firstScreenChartIds = ['C01', 'C02', 'C04', 'C06', 'C11', 'C12']
const checks = []

function record(name, status, detail = '') {
  checks.push({ name, status, detail })
  const marker = status === 'pass' ? 'PASS' : status === 'degraded' ? 'DEGRADED' : 'FAIL'
  console.log(`[preflight] ${marker} ${name}${detail ? ` — ${detail}` : ''}`)
}

async function request(path, { timeout = 8_000 } = {}) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeout)
  try {
    const response = await fetch(`${baseUrl}${path}`, {
      signal: controller.signal,
      headers: { Accept: 'application/json' },
    })
    let body = null
    try { body = await response.json() } catch { /* non-JSON response */ }
    return { response, body }
  } catch (error) {
    return { error }
  } finally {
    clearTimeout(timer)
  }
}

async function runStatic() {
  const required = [
    'server/main.py',
    'src/App.vue',
    'src/api/dashboardApi.js',
    'src/utils/chartDataValidation.js',
    'src/utils/dashboardPerformance.js',
    'scripts/chart_contract_audit.mjs',
    'scripts/dev_all.mjs',
    'scripts/demo_preflight.mjs',
    'nginx.conf',
  ]
  const missing = required.filter(item => !existsSync(resolve(projectRoot, item)))
  if (missing.length) {
    record('静态交付契约', 'fail', `缺少 ${missing.join(', ')}`)
    process.exit(1)
  }
  const contracts = [
    ['server/main.py', ['/api/health/live', '/api/health/ready', '/api/dashboard/readiness']],
    ['src/api/dashboardApi.js', ['/api/health', '/api/dashboard/readiness']],
    ['src/utils/chartDataValidation.js', ['validateDashboardPayload', 'normalizeDashboardPayload']],
    ['src/utils/dashboardPerformance.js', ['DASHBOARD_PERFORMANCE_BUDGETS', 'evaluateDashboardPerformance']],
    ['nginx.conf', ['/api/dashboard/', '/api/map/', '/api/reports/', '/api/news/', '/api/health/ready']],
  ]
  const contractErrors = []
  for (const [file, needles] of contracts) {
    const content = readFileSync(resolve(projectRoot, file), 'utf8')
    const missingNeedles = needles.filter(needle => !content.includes(needle))
    if (missingNeedles.length) contractErrors.push(`${file}: ${missingNeedles.join(', ')}`)
  }
  if (contractErrors.length) {
    record('接口契约', 'fail', contractErrors.join('；'))
    process.exit(1)
  }
  record('静态交付契约', 'pass', '入口、启动器和代理配置存在')
  record('接口契约', 'pass', '健康、就绪、仪表盘、地图和简报路径已对齐')
}

async function main() {
  // npm 11 treats ``npm run demo:preflight -- --static`` as a config flag on
  // Windows and exposes it as npm_config_static instead of forwarding argv.
  // Accept both forms so the documented one-liner remains portable.
  if (process.argv.includes('--static') || process.env.npm_config_static === 'true') return runStatic()

  const live = await request('/api/health/live')
  if (live.error || live.response?.status !== 200 || live.body?.status !== 'ok') {
    record('后端存活检查', 'fail', live.error?.message || `HTTP ${live.response?.status ?? '连接失败'}`)
    process.exit(1)
  }
  record('后端存活检查', 'pass')

  const health = await request('/api/health')
  if (health.error || health.response?.status !== 200 || !health.body?.status || !health.body?.checks || !Array.isArray(health.body?.degradedReasons) || !health.body?.checkedAt) {
    record('健康响应契约', 'fail', health.error?.message || `HTTP ${health.response?.status ?? '连接失败'}`)
  } else {
    record('健康响应契约', health.body.status === 'ok' ? 'pass' : 'degraded', health.body.degradedReasons.join(', '))
  }

  const ready = await request('/api/health/ready')
  if (ready.error) {
    record('后端就绪检查', 'fail', ready.error.message)
  } else if (ready.response.status === 503) {
    record('后端就绪检查', 'fail', (ready.body?.degradedReasons || []).join(', ') || 'readiness=503')
  } else if (ready.response.status !== 200) {
    record('后端就绪检查', 'fail', `HTTP ${ready.response.status}`)
  } else {
    record('后端就绪检查', ready.body?.status === 'ok' ? 'pass' : 'degraded', (ready.body?.degradedReasons || []).join(', '))
  }

  const year = new Date().getFullYear()
  for (const commodity of commodities) {
    const result = await request(`/api/dashboard/readiness?commodity=${commodity}&year=${year}&period=month`, { timeout: 45_000 })
    if (result.error || !result.response || result.response.status >= 500) {
      record(`商品覆盖 ${commodity}`, 'fail', result.error?.message || `HTTP ${result.response?.status ?? '连接失败'}`)
      continue
    }
    if (result.response.status !== 200 || !result.body?.summary) {
      record(`商品覆盖 ${commodity}`, 'fail', `HTTP ${result.response.status}`)
      continue
    }
    const summary = result.body.summary
    const detail = `${summary.totalCharts} 图，完整 ${summary.completeCharts}，部分 ${summary.partialCharts}，年频替代 ${summary.frequencyFallbackCharts}`
    record(`商品覆盖 ${commodity}`, result.body.status === 'ok' ? 'pass' : 'degraded', detail)
  }

  const chart = await request(`/api/dashboard/charts?commodity=corn&year=${year}&period=month&ids=${firstScreenChartIds.join(',')}`, { timeout: 45_000 })
  const chartIds = chart.body?.charts && typeof chart.body.charts === 'object' ? Object.keys(chart.body.charts) : []
  const missingChartIds = firstScreenChartIds.filter(chartId => !chartIds.includes(chartId))
  if (chart.error || chart.response?.status !== 200 || !chart.body?.charts || typeof chart.body.charts !== 'object' || missingChartIds.length) {
    const detail = chart.error?.message
      || (missingChartIds.length ? `缺少 ${missingChartIds.join(',')}` : `HTTP ${chart.response?.status ?? '连接失败'}`)
    record('首屏六图接口', 'fail', detail)
  } else {
    record('首屏六图接口', 'pass', `返回 ${firstScreenChartIds.length} 张图`)
  }

  for (const layer of coreLayers) {
    const result = await request(`/api/map/layers/${layer}?commodity=corn&year=${year}`)
    if (result.error || result.response?.status >= 500) {
      record(`地图图层 ${layer}`, 'fail', result.error?.message || `HTTP ${result.response?.status ?? '连接失败'}`)
    } else if (result.response?.status !== 200 || !Array.isArray(result.body?.items)) {
      record(`地图图层 ${layer}`, 'fail', `HTTP ${result.response?.status ?? '连接失败'}`)
    } else if (result.body.status === 'unavailable' || result.body.status === 'empty') {
      record(`地图图层 ${layer}`, 'degraded', result.body.status)
    } else {
      record(`地图图层 ${layer}`, 'pass', `${result.body.items.length} 条记录`)
    }
  }

  const report = await request('/api/reports/eia/latest')
  if (report.error || report.response?.status >= 500) {
    record('简报读取接口', 'fail', report.error?.message || `HTTP ${report.response?.status ?? '连接失败'}`)
  } else if (report.response.status === 404) {
    record('简报读取接口', 'degraded', '当前数据源暂无已生成简报')
  } else if (report.response.status !== 200) {
    record('简报读取接口', 'fail', `HTTP ${report.response.status}`)
  } else {
    record('简报读取接口', 'pass')
  }

  const failures = checks.filter(item => item.status === 'fail').length
  const degraded = checks.filter(item => item.status === 'degraded').length
  console.log(`\n[preflight] summary: ${checks.length - failures - degraded} passed, ${degraded} degraded, ${failures} failed`)
  process.exit(failures ? 1 : 0)
}

main().catch(error => {
  record('预检执行', 'fail', error.message)
  process.exit(1)
})
