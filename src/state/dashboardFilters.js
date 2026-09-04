import { reactive, computed, ref } from 'vue'
import { fetchDashboardCommodities } from '../api/dashboardApi.js'

export const CHART_HISTORY_START_YEAR = 2020
export const DASHBOARD_OVERVIEW_VALUE = 'all'
const CURRENT_YEAR = new Date().getFullYear()

function createTimeOptions(startYear = CHART_HISTORY_START_YEAR, endYear = new Date().getFullYear()) {
  return Array.from({ length: Math.max(1, endYear - startYear + 1) }, (_, index) => {
    const year = startYear + index
    return {
      label: `${year}年`,
      value: String(year),
      start: `${year}-01-01`,
      end: `${year}-12-31`,
    }
  })
}

const TIME_OPTIONS = [
  ...createTimeOptions(CHART_HISTORY_START_YEAR, CURRENT_YEAR),
  {
    label: '总览',
    value: DASHBOARD_OVERVIEW_VALUE,
    isOverview: true,
  },
]

const DEFAULT_COMMODITY_OPTIONS = [
  { label: '原油', value: 'crude_oil', seriesKey: '原油', kind: 'energy', availableMetrics: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage'] },
  { label: '大豆', value: 'soybean', seriesKey: '大豆', kind: 'agriculture', availableMetrics: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage', 'weather_temperature', 'weather_precipitation', 'weather_anomaly'] },
  { label: '玉米', value: 'corn', seriesKey: '玉米', kind: 'agriculture', availableMetrics: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage', 'weather_temperature', 'weather_precipitation', 'weather_anomaly'] },
  { label: '铁矿石', value: 'iron_ore', seriesKey: '铁矿石', kind: 'metal', availableMetrics: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage'] },
  { label: '天然气', value: 'natural_gas', seriesKey: '天然气', kind: 'energy', availableMetrics: ['price', 'imports', 'exports', 'trade_flow', 'supply', 'demand', 'inventory', 'usage'] },
]

const CATALOG_STORAGE_KEY = 'wuziditu-commodity-catalog-v1'
const CATALOG_MAX_AGE_MS = 30 * 60 * 1000

// Used only until the backend catalog responds or when the backend is
// unavailable.  Normal operation replaces this list with discovered data.
// This list keeps the shell usable while the backend catalog is loading, but
// it must never look like a live catalog.  The status bar exposes the
// ``fallback`` state and each option carries the same explicit marker.
const commodityOptionsState = ref(DEFAULT_COMMODITY_OPTIONS.map(item => ({
  ...item,
  isDemo: true,
  catalogState: 'fallback',
  ready: true,
})))
const commodityCatalogState = ref('fallback')
let commodityCatalogFetchedAt = 0
let commodityCatalogPromise = null

const PERIOD_OPTIONS = [
  { label: '月度', value: 'month' },
  { label: '季度', value: 'quarter' },
  { label: '年度', value: 'year' },
]

// Period remains an internal compatibility value for the chart builders and
// API payloads. It is intentionally not a user-facing filter: the visible
// dashboard window is controlled by TIME and each source reports its own
// effective frequency in the returned metadata.
const INTERNAL_DASHBOARD_PERIOD = 'month'

const SCOPE_OPTIONS = [
  { label: '按图表默认', value: '' },
  { label: '美国', value: 'US' },
  { label: '全球', value: 'global' },
  { label: '中国', value: 'China' },
  { label: '作物代表区', value: 'crop-region' },
]

const filters = reactive({
  time: String(CURRENT_YEAR),
  commodity: 'corn',
  period: INTERNAL_DASHBOARD_PERIOD,
  // An empty value lets each chart use its documented default scope. An
  // explicit value is useful for same-scope comparisons in the workbench.
  scope: '',
  mapMode: '3d',
  // Legacy alias kept for charts or saved layouts that still read geoMode.
  geoMode: 'world',
})

function findOption(options, value, fallbackIndex = 0) {
  return options.find(item => item.value === value) || options[fallbackIndex]
}

function normalizeCommodityOption(item) {
  if (!item || typeof item !== 'object') return null
  const value = String(item.value || '').trim()
  if (!value) return null
  const label = String(item.label || value)
  return {
    ...item,
    value,
    label,
    seriesKey: item.seriesKey || label,
    kind: item.kind || item.category || 'other',
    availableMetrics: Array.isArray(item.availableMetrics)
      ? item.availableMetrics.map(value => String(value).trim()).filter(Boolean)
      : [],
    ready: item.ready !== false,
    availableYears: Array.isArray(item.availableYears)
      ? item.availableYears.map(Number).filter(Number.isFinite)
      : null,
  }
}

function readStoredCatalog() {
  if (typeof localStorage === 'undefined') return null
  try {
    const stored = JSON.parse(localStorage.getItem(CATALOG_STORAGE_KEY) || 'null')
    if (!stored || !Array.isArray(stored.items) || !Number.isFinite(Number(stored.storedAt))) return null
    const items = stored.items.map(normalizeCommodityOption).filter(item => item?.ready)
    if (!items.length) return null
    return { items, storedAt: Number(stored.storedAt) }
  } catch {
    return null
  }
}

function applyCatalogItems(items, state) {
  commodityOptionsState.value = items.map(item => ({
    ...item,
    // A catalog snapshot is metadata, not chart data. Keep the marker
    // separate from chart demo flags so a stale selector cannot look live.
    isDemo: false,
    catalogState: state,
  }))
  commodityCatalogState.value = state
}

function hydrateStoredCatalog() {
  const stored = readStoredCatalog()
  if (!stored) return
  commodityCatalogFetchedAt = stored.storedAt
  const state = Date.now() - stored.storedAt > CATALOG_MAX_AGE_MS ? 'expired' : 'cached'
  applyCatalogItems(stored.items, state)
}

hydrateStoredCatalog()

function isTimeAvailable(value) {
  if (String(value || '').trim().toLowerCase() === DASHBOARD_OVERVIEW_VALUE || String(value || '').trim() === '总览') return true
  const option = commodityOptionsState.value.find(item => item.value === filters.commodity)
  if (!Array.isArray(option?.availableYears) || !option.availableYears.length) return true
  return option.availableYears.includes(Number(value))
}

export async function loadCommodityOptions({ refresh = false } = {}) {
  if (commodityCatalogPromise && !refresh) return commodityCatalogPromise
  const request = fetchDashboardCommodities()
    .then((items) => {
      // ``ready=false`` catalog rows are known but intentionally not
      // selectable on the homepage (for example food_price_index and
      // surface_weather have no complete source window).
      const normalized = items.map(normalizeCommodityOption).filter(item => item?.ready)
      if (normalized.length) {
        commodityCatalogFetchedAt = Date.now()
        applyCatalogItems(normalized, 'live')
        if (typeof localStorage !== 'undefined') {
          try {
            localStorage.setItem(CATALOG_STORAGE_KEY, JSON.stringify({
              storedAt: commodityCatalogFetchedAt,
              items: normalized,
            }))
          } catch {
            // Private browsing/quota restrictions should not block the page.
          }
        }
        if (!normalized.some(item => item.value === filters.commodity)) {
          filters.commodity = normalized[0].value
        }
        const selected = normalized.find(item => item.value === filters.commodity)
        if (filters.time !== DASHBOARD_OVERVIEW_VALUE && Array.isArray(selected?.availableYears) && selected.availableYears.length && !selected.availableYears.includes(Number(filters.time))) {
          const latest = Math.max(...selected.availableYears.filter(year => year <= CURRENT_YEAR))
          if (Number.isFinite(latest)) filters.time = String(latest)
        }
      }
      return commodityOptionsState.value
    })
    .catch(() => {
      if (commodityCatalogFetchedAt) {
        const state = Date.now() - commodityCatalogFetchedAt > CATALOG_MAX_AGE_MS ? 'expired' : 'cached'
        applyCatalogItems(commodityOptionsState.value, state)
      } else {
        commodityCatalogState.value = 'fallback'
      }
      return commodityOptionsState.value
    })
  commodityCatalogPromise = request
  return request
}

export function useDashboardFilters() {
  const commodityOptions = computed(() => commodityOptionsState.value)
  const selectedTime = computed(() => findOption(TIME_OPTIONS, filters.time, TIME_OPTIONS.length - 1))
  const selectedCommodity = computed(() => findOption(commodityOptionsState.value, filters.commodity, 0))
  const selectedPeriod = computed(() => findOption(PERIOD_OPTIONS, filters.period, 0))

  function setTime(value) {
    const next = typeof value === 'number' ? TIME_OPTIONS[value]?.value : String(value || '')
    if (next && TIME_OPTIONS.some(item => item.value === next) && isTimeAvailable(next)) filters.time = next
  }

  function setCommodity(value) {
    if (typeof value === 'number') {
      const next = commodityOptionsState.value[value]?.value
      if (next) setCommodity(next)
      return
    }
    if (commodityOptionsState.value.some(item => item.value === value)) {
      filters.commodity = value
      if (!isTimeAvailable(filters.time)) {
        const option = commodityOptionsState.value.find(item => item.value === value)
        const latest = Math.max(...(option?.availableYears || []).filter(year => year <= CURRENT_YEAR))
        if (Number.isFinite(latest)) filters.time = String(latest)
      }
    }
  }

  function setPeriod(value) {
    // Kept as a no-op for older callers. PERIOD is no longer a selectable
    // dashboard dimension; changing TIME is the only temporal control.
    void value
  }

  function setScope(value) {
    const normalized = String(value || '')
    if (SCOPE_OPTIONS.some(item => item.value === normalized)) filters.scope = normalized
  }

  function setMapMode(value) {
    const normalized = value === 'world' ? '3d' : value === 'china' ? '2d' : value
    if (normalized !== '3d' && normalized !== '2d') return
    filters.mapMode = normalized
    filters.geoMode = normalized === '3d' ? 'world' : 'flat'
  }

  function setGeoMode(value) {
    setMapMode(value)
  }

  return {
    filters,
    timeOptions: TIME_OPTIONS,
    commodityOptions,
    periodOptions: PERIOD_OPTIONS,
    scopeOptions: SCOPE_OPTIONS,
    selectedTime,
    selectedCommodity,
    selectedPeriod,
    isTimeAvailable,
    catalogState: computed(() => commodityCatalogState.value),
    setTime,
    setCommodity,
    setPeriod,
    setScope,
    setMapMode,
    setGeoMode,
    loadCommodityOptions,
  }
}
