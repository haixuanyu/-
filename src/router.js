import { computed, ref } from 'vue'

const PAGE_PATHS = new Set(['/screen', '/workbench'])
const CHART_DETAIL_PATH = /^\/charts\/([^/]+)$/i
const PAGE_TITLES = {
  '/screen': '物资态势监测与自动简报系统',
  '/workbench': '分析工作台 · 物资态势监测系统',
}

function normalizePath(pathname) {
  if (PAGE_PATHS.has(pathname)) return pathname
  return CHART_DETAIL_PATH.test(pathname) ? pathname : '/screen'
}

const currentPath = ref(
  typeof window === 'undefined' ? '/screen' : normalizePath(window.location.pathname),
)
const currentRoute = ref(readRoute())
let initialized = false

function readRoute() {
  if (typeof window === 'undefined') {
    return { path: '/screen', chartId: '', commodity: '' }
  }
  const path = normalizePath(window.location.pathname)
  const match = path.match(CHART_DETAIL_PATH)
  const chartId = decodeChartId(match)
  return {
    path,
    chartId,
    commodity: new URLSearchParams(window.location.search).get('commodity') || '',
  }
}

function decodeChartId(match) {
  if (!match) return ''
  try {
    return decodeURIComponent(match[1]).toUpperCase()
  } catch {
    return match[1].toUpperCase()
  }
}

function updateDocumentTitle(pathname) {
  if (typeof document !== 'undefined') {
    document.title = CHART_DETAIL_PATH.test(pathname)
      ? '图表详情 · 物资态势监测系统'
      : PAGE_TITLES[pathname] || PAGE_TITLES['/screen']
  }
}

function syncPath() {
  if (typeof window === 'undefined') return
  const pathname = normalizePath(window.location.pathname)
  if (window.location.pathname !== pathname) {
    window.history.replaceState({}, '', pathname)
  }
  currentPath.value = pathname
  currentRoute.value = readRoute()
  updateDocumentTitle(pathname)
}

function navigateTo(pathname) {
  const raw = String(pathname || '')
  const parsed = typeof window === 'undefined'
    ? new URL(raw, 'http://localhost')
    : new URL(raw, window.location.origin)
  const nextPath = normalizePath(parsed.pathname)
  const nextUrl = `${nextPath}${parsed.search}${parsed.hash}`
  if (typeof window === 'undefined') {
    currentPath.value = nextPath
    const match = nextPath.match(CHART_DETAIL_PATH)
    currentRoute.value = {
      path: nextPath,
      chartId: decodeChartId(match),
      commodity: parsed.searchParams.get('commodity') || '',
    }
    return
  }
  if (`${window.location.pathname}${window.location.search}${window.location.hash}` !== nextUrl) {
    window.history.pushState({}, '', nextUrl)
  }
  currentPath.value = nextPath
  currentRoute.value = readRoute()
  updateDocumentTitle(nextPath)
}

function initializeRouter() {
  if (initialized || typeof window === 'undefined') return
  initialized = true
  syncPath()
  window.addEventListener('popstate', syncPath)
}

export function useAppRouter() {
  initializeRouter()
  return {
    currentPath,
    isWorkbench: computed(() => currentPath.value === '/workbench'),
    isChartDetail: computed(() => Boolean(currentRoute.value.chartId)),
    chartDetailId: computed(() => currentRoute.value.chartId),
    chartDetailCommodity: computed(() => currentRoute.value.commodity),
    navigateTo,
  }
}
