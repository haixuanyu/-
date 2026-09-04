<template>
  <div ref="appRootRef" class="app-root" :class="{ 'detail-mode': showDetail, 'flat-mode': globeLayoutMode === '2d', 'news-sheet-dragging': newsSheetDragging, 'detail-opening': detailMotionPhase === 'opening', 'detail-closing': detailMotionPhase === 'closing', 'detail-settling': detailMotionPhase === 'settling' }">
    <canvas ref="starsCanvas" class="stars-canvas"></canvas>
    <template v-if="isChartDetail">
      <ChartDetailPage
        :chart-id="chartDetailId"
        :commodity="chartDetailCommodity"
        @back="backFromChartDetail"
      />
    </template>
    <template v-else-if="!isWorkbench">
    <header ref="headerRef" class="header">
      <div class="header-left">
        <span class="datetime">{{ currentTime }}</span>
      </div>
      <div class="header-title-block" :class="{ 'shift-left': showDetail && detailMotionPhase !== 'closing' }">
        <h1 class="main-title">物资态势监测与自动简报系统</h1>
      </div>
      <div class="header-right">
        <span>数据更新: {{ lastUpdate }}</span>
        <button class="config-trigger" type="button" @click="configOpen = true">
          首屏配置 <span>{{ layout.selectedCharts.length }}/6</span>
        </button>
        <button class="mode-switch" type="button" @pointerenter="preloadWorkbench" @focus="preloadWorkbench" @click="openWorkbench">分析工作台</button>
      </div>
    </header>

    <div class="main-stage">
      <div ref="leftPanelGroupRef" class="left-panel-group" :class="{ 'detail-hidden': showDetail, 'panels-hidden': panelsHidden, 'mode-switching': panelMotionEnabled, 'panel-collapsing': panelMotionPhase === 'collapse', 'panel-expanding': panelMotionPhase === 'expand' }">
        <div class="side-panels left-panels" :class="{ hide: showDetail || panelsHidden }">
          <div v-for="slot in slotKeys.slice(0, 3)" :key="slot.key" class="panel-slot">
            <DashboardChartSlot
              :key="slot.key"
              :chart-id="homepageLayout.slots[slot.key].chartId"
              :request-ids="dashboardSnapshotChartIds"
              :replacement-from="homepageLayout.slots[slot.key].replacementFrom"
              :replacement-reason="homepageLayout.slots[slot.key].replacementReason"
              :homepage="true"
              :show-id="false"
              @open-detail="openChartDetail"
              @rendered="handleHomepageChartRendered"
            />
          </div>
        </div>
        <div v-if="!showDetail" class="mode-toggle" role="group" aria-label="地图模式切换">
          <button type="button" :class="['toggle-btn', { active: globeMode === '3d' }]" :aria-pressed="globeMode === '3d'" @click="setGlobeMode('3d')">3D</button>
          <button type="button" :class="['toggle-btn', { active: globeMode === '2d' }]" :aria-pressed="globeMode === '2d'" @pointerenter="preloadChinaMode" @focus="preloadChinaMode" @click="setGlobeMode('2d')">2D</button>
        </div>
      </div>

      <div class="globe-area" :class="{ 'globe-left': showDetail && detailMotionPhase !== 'closing' }">
        <MapChart v-if="mapReady" ref="globeMapRef" @mode-change="handleMapModeChange" @news-layout="handleNewsFeedLayout" @ready="handleGlobeReady" @country-select="handleCountrySelect" />
        <div v-else class="map-loading-shell" role="status" aria-live="polite">
          <span class="loading-spinner" aria-hidden="true"></span>
          <span>正在准备地图资源…</span>
        </div>
      </div>
      <div class="globe-spacer"></div>
      <div
        class="globe-control-rings globe-ring-layer"
        :class="{ hidden: controlRingsHidden || !globeBoundsReady }"
        :style="globeRingStyle"
      >
          <div class="control-ring time-ring">
            <svg class="ring-svg left-arc" viewBox="0 0 240 520" aria-hidden="true">
              <path class="ring-path ring-path-soft" d="M 56 58 A 365 365 0 0 0 56 462"></path>
              <path class="ring-path ring-path-main" d="M 52 72 A 365 365 0 0 0 52 448"></path>
              <path class="ring-path ring-path-dash" d="M 69 38 A 365 365 0 0 0 69 482"></path>
            </svg>
            <div class="ring-button-rail" :class="{ 'is-moving': timeControlMoving }">
              <button
                v-for="(item, index) in timeControlOptions"
                :key="item"
                class="arc-button time-button"
                :class="{ active: index === timeControlIndex, unavailable: !isTimeAvailable(timeControlValues[index]) }"
                :style="getArcButtonPosition(timeControlSlots[index], 'left', timeControlOptions.length)"
                type="button"
                :disabled="!isTimeAvailable(timeControlValues[index])"
                :aria-pressed="index === timeControlIndex"
                :aria-disabled="!isTimeAvailable(timeControlValues[index])"
                :aria-label="`选择时间 ${item}`"
                @pointerenter="prefetchTimeOption(timeControlValues[index])"
                @focus="prefetchTimeOption(timeControlValues[index])"
                @click.stop="selectControlTime(index)"
              >
                {{ item }}
              </button>
              <span
                v-for="ghost in timeControlGhosts"
                :key="ghost.id"
                class="arc-button time-button arc-ghost"
                :style="getArcButtonPosition(ghost.slot, 'left', timeControlOptions.length)"
              >{{ ghost.label }}</span>
            </div>
          </div>

          <div class="control-ring commodity-ring">
            <svg class="ring-svg right-arc" viewBox="0 0 240 520" aria-hidden="true">
              <path class="ring-path ring-path-soft" d="M 184 58 A 365 365 0 0 1 184 462"></path>
              <path class="ring-path ring-path-main" d="M 188 72 A 365 365 0 0 1 188 448"></path>
              <path class="ring-path ring-path-dash" d="M 171 38 A 365 365 0 0 1 171 482"></path>
            </svg>
            <div class="ring-button-rail" :class="{ 'is-moving': commodityMoving }">
              <button
                v-for="(item, index) in commodityOptions"
                :key="item"
                class="arc-button commodity-button"
                :class="{ active: index === commodityIndex }"
                :style="getArcButtonPosition(commoditySlots[index], 'right', commodityOptions.length)"
                type="button"
                :aria-pressed="index === commodityIndex"
                :aria-label="`选择商品 ${item}`"
                @pointerenter="prefetchCommodityIndex(index)"
                @focus="prefetchCommodityIndex(index)"
                @click.stop="selectControlCommodity(index)"
              >
                {{ item }}
              </button>
              <span
                v-for="ghost in commodityGhosts"
                :key="ghost.id"
                class="arc-button commodity-button arc-ghost"
                :style="getArcButtonPosition(ghost.slot, 'right', commodityOptions.length)"
              >{{ ghost.label }}</span>
            </div>
          </div>
      </div>

      <div ref="rightPanelsRef" class="side-panels right-panels" :class="{ hide: showDetail || panelsHidden || rightPanelsHidden, 'mode-switching': panelMotionEnabled, 'panel-collapsing': panelMotionPhase === 'collapse', 'panel-expanding': panelMotionPhase === 'expand' }">
        <div class="briefing-toggle-tab">
          <button class="bt-btn" @click="toggleDetail">
            {{ showDetail ? '← 返回' : '数据简报' }}
          </button>
        </div>
        <div v-for="slot in slotKeys.slice(3)" :key="slot.key" class="panel-slot">
            <DashboardChartSlot
              :key="slot.key"
              :chart-id="homepageLayout.slots[slot.key].chartId"
              :request-ids="dashboardSnapshotChartIds"
              :replacement-from="homepageLayout.slots[slot.key].replacementFrom"
              :replacement-reason="homepageLayout.slots[slot.key].replacementReason"
              :homepage="true"
              :show-id="false"
              @open-detail="openChartDetail"
              @rendered="handleHomepageChartRendered"
            />
        </div>
      </div>

      <div class="detail-tables" :class="{ show: showDetail, 'content-ready': detailContentVisible }">
        <button class="detail-back-btn" @click="toggleDetail">返回仪表盘</button>
        <BriefingStream
          v-if="showDetail || detailMotionPhase === 'closing'"
          :active="showDetail || detailMotionPhase === 'closing'"
          @close="toggleDetail"
        />
      </div>
    </div>

    </template>
    <AdminWorkspace
      v-else
      @back-to-screen="openScreen"
      @open-config="configOpen = true"
      @open-briefing="openBriefing"
      @open-chart-detail="openChartDetail"
    />
    <DashboardConfigDrawer :open="configOpen" @close="configOpen = false" />
    <CountryOverviewDrawer
      :open="countryOverviewOpen"
      :country="selectedCountry"
      :commodity="countryOverviewCommodity"
      :year="countryOverviewYear"
      :news-days="newsDays"
      @close="closeCountryOverview"
    />
  </div>
</template>

<script setup>
import { computed, defineAsyncComponent, h, ref, onMounted, onUnmounted, nextTick } from 'vue'
import DashboardChartSlot from './components/DashboardChartSlot.vue'
import DashboardConfigDrawer from './components/DashboardConfigDrawer.vue'
import ChartDetailPage from './components/ChartDetailPage.vue'
import CountryOverviewDrawer from './components/CountryOverviewDrawer.vue'
import { useDashboardFilters } from './state/dashboardFilters.js'
import { dashboardSnapshotChartIds, useDashboardLayout } from './state/dashboardLayout.js'
import { resolveHomepageLayout } from './state/dashboardCompatibility.js'
import { cancelDashboardPrefetches, dashboardChartState, scheduleDashboardBundlePrefetch } from './state/dashboardChartData.js'
import { dashboardBundleRequestKey, fetchDashboardReadiness, fetchDataStatus, fetchHealthStatus } from './api/dashboardApi.js'
import { useAppRouter } from './router.js'
import { useArcControls } from './composables/useArcControls.js'
import { useStarfield } from './composables/useStarfield.js'
import { useDashboardChartBatch } from './composables/useDashboardChartBatch.js'
import { useNewsSources } from './state/newsSources.js'

const AsyncComponentLoading = {
  name: 'AsyncComponentLoading',
  render: () => h('div', { class: 'async-component-loading', 'aria-live': 'polite' }, [
    h('span', { class: 'loading-spinner', 'aria-hidden': 'true' }),
    h('span', '正在加载…'),
  ]),
}
const loadAdminWorkspace = () => import('./components/AdminWorkspace.vue')
const loadBriefingStream = () => import('./components/BriefingStream.vue')
const loadMapChart = () => import('./components/MapChart.vue')
const AdminWorkspace = defineAsyncComponent({ loader: loadAdminWorkspace, loadingComponent: AsyncComponentLoading, delay: 80 })
const BriefingStream = defineAsyncComponent({ loader: loadBriefingStream, loadingComponent: AsyncComponentLoading, delay: 80 })
const MapChart = defineAsyncComponent({ loader: loadMapChart, loadingComponent: AsyncComponentLoading, delay: 0 })

const showDetail = ref(false)
const detailMotionPhase = ref('')
const detailContentVisible = ref(false)
const configOpen = ref(false)
const currentTime = ref('')
const lastUpdate = ref('')
const mapReady = ref(false)
const systemHealth = ref(null)
const dataRuntimeStatus = ref(null)
const dataReadiness = ref(null)
const statusLoading = ref(false)
const healthRequestFailed = ref(false)
const readinessRequestFailed = ref(false)
let mapLoadIdleId = null
let mapLoadTimer = null
let statusRefreshTimer = null
let statusAuditTimer = null
let statusRequestSequence = 0
// Source data is monthly/annual and is already cached by the dashboard API.
// Periodic readiness checks repeat the expensive coverage summary; keep the
// lightweight health/runtime check at a five-minute cadence.
const STATUS_AUDIT_INTERVAL_MS = 5 * 60 * 1000
const PREFETCH_INTENT_DELAY_MS = 80

const starsCanvas = ref(null)
const headerRef = ref(null)
const leftPanelGroupRef = ref(null)
const rightPanelsRef = ref(null)
const globeMapRef = ref(null)
const appRootRef = ref(null)
const globeMode = ref('3d')
// Keep the map container at the previous projection's size while Cesium is
// morphing. Applying the news-sheet bottom offset in the middle of a morph
// changes the canvas aspect ratio and makes the globe visibly jump.
const globeLayoutMode = ref('3d')
const newsSheetDragging = ref(false)
const controlRingsHidden = ref(false)
const globeBoundsReady = ref(false)
const globeBounds = ref({ centerX: 0, centerY: 0, radius: 0 })
const panelMotionEnabled = ref(false)
const panelsHidden = ref(false)
const rightPanelsHidden = ref(false)
const panelMotionPhase = ref('')
const { filters, timeOptions: sharedTimeOptions, commodityOptions: sharedCommodityOptions, selectedTime, selectedCommodity, setTime: setFilterTime, setCommodity: setFilterCommodity, setMapMode, loadCommodityOptions, isTimeAvailable, catalogState } = useDashboardFilters()
const { newsDays } = useNewsSources()
const { layout, slotKeys } = useDashboardLayout()
const { isWorkbench, isChartDetail, chartDetailId, chartDetailCommodity, navigateTo } = useAppRouter()
const countryOverviewOpen = ref(false)
const selectedCountry = ref(null)

function handleCountrySelect(payload) {
  const countryCode = String(payload?.countryCode || '').trim()
  const atlasName = String(payload?.atlasName || '').trim()
  if (!countryCode && !atlasName) return
  selectedCountry.value = {
    countryCode,
    atlasName,
    commodity: payload?.commodity || filters.commodity,
    year: Object.prototype.hasOwnProperty.call(payload || {}, 'year') ? payload.year : filters.time,
  }
  countryOverviewOpen.value = true
}

const countryOverviewCommodity = computed(() => selectedCountry.value?.commodity || filters.commodity)
const countryOverviewYear = computed(() => (
  selectedCountry.value && Object.prototype.hasOwnProperty.call(selectedCountry.value, 'year')
    ? selectedCountry.value.year
    : filters.time
))

function closeCountryOverview() {
  countryOverviewOpen.value = false
  selectedCountry.value = null
}

// Selection changes immediately withdraw speculative work. The batch
// composable still debounces the visible request, so only the final choice
// reaches the backend while old hover/focus prefetch tasks are released.
function clearSelectionReadiness() {
  dataReadiness.value = null
  readinessRequestFailed.value = false
}

function setTime(value) {
  setFilterTime(value)
  cancelDashboardPrefetches({ preserveKey: dashboardBundleRequestKey(filters, dashboardSnapshotChartIds) })
  clearSelectionReadiness()
}

function setCommodity(value) {
  setFilterCommodity(value)
  cancelDashboardPrefetches({ preserveKey: dashboardBundleRequestKey(filters, dashboardSnapshotChartIds) })
  clearSelectionReadiness()
  // The page-level batch owns the one all-years bundle request. A hover
  // prefetch, when present, is keyed identically and is promoted by that
  // loader instead of starting another request.
}

const homepageLayout = computed(() => resolveHomepageLayout(layout, {
  commodity: selectedCommodity.value?.value,
  catalogOptions: sharedCommodityOptions.value,
}))
// The request always uses the complete registry; this separate reactive list
// only tells the audit which six homepage cards are expected to render.
const homepageRenderChartIds = computed(() => homepageLayout.value.chartIds.slice())
const { reloadDashboardCharts } = useDashboardChartBatch(
  filters,
  dashboardSnapshotChartIds,
  computed(() => !isWorkbench.value && !isChartDetail.value),
  { renderIdsSource: homepageRenderChartIds },
)

function summarizeVisibleCharts(charts) {
  const list = Object.values(charts || {})
  if (!list.length) return null
  const count = (predicate) => list.filter(predicate).length
  const dates = list.map(chart => chart?.meta?.latestAvailableDate).filter(Boolean).sort()
  return {
    totalCharts: list.length,
    completeCharts: count(chart => chart?.meta?.coverage === 'complete'),
    partialCharts: count(chart => chart?.meta?.coverage === 'partial'),
    frequencyFallbackCharts: count(chart => chart?.meta?.coverage === 'frequencyFallback'),
    snapshotFallbackCharts: count(chart => chart?.meta?.coverage === 'snapshotFallback'),
    demoCharts: count(chart => chart?.meta?.coverage === 'demo' || chart?.meta?.isDemo),
    staleCharts: count(chart => chart?.meta?.staleness?.status === 'stale'),
    unavailableCharts: count(chart => chart?.meta?.coverage === 'unavailable'),
    invalidCharts: count(chart => ['invalid', 'error'].includes(chart?.meta?.qualityStatus)),
    latestAvailableDate: dates.at(-1) || null,
    oldestAvailableDate: dates[0] || null,
  }
}

const visibleChartSummary = computed(() => summarizeVisibleCharts(dashboardChartState.data?.charts))

const dataSummary = computed(() => {
  // The visible response is authoritative for the current selection. A
  // delayed full readiness probe must not leave the previous commodity/year's
  // coverage banner on screen after a fast switch.
  if (visibleChartSummary.value) return visibleChartSummary.value
  if (dashboardChartState.loading) return {
    totalCharts: 0,
    completeCharts: 0,
    partialCharts: 0,
    frequencyFallbackCharts: 0,
    snapshotFallbackCharts: 0,
    demoCharts: 0,
    staleCharts: 0,
    unavailableCharts: 0,
    invalidCharts: 0,
    latestAvailableDate: null,
    oldestAvailableDate: null,
  }
  if (dataReadiness.value?.summary) return dataReadiness.value.summary
  return {
    totalCharts: 0,
    completeCharts: 0,
    partialCharts: 0,
    frequencyFallbackCharts: 0,
    snapshotFallbackCharts: 0,
    demoCharts: 0,
    staleCharts: 0,
    unavailableCharts: 0,
    invalidCharts: 0,
    latestAvailableDate: null,
    oldestAvailableDate: null,
  }
})

const systemStatusTone = computed(() => {
  if (healthRequestFailed.value) return 'error'
  if (readinessRequestFailed.value && !visibleChartSummary.value) return 'error'
  if (dashboardChartState.error && !visibleChartSummary.value) return 'error'
  const databaseStatus = systemHealth.value?.checks?.database?.status
  const hasCoreData = systemHealth.value?.coreDataAvailable || dataRuntimeStatus.value?.currentSnapshot?.available
  if (databaseStatus && databaseStatus !== 'ok' && !hasCoreData) return 'error'
  const visibleSummary = visibleChartSummary.value
  const visibleDegraded = visibleSummary && (
    Number(visibleSummary.partialCharts || 0) > 0
    || Number(visibleSummary.frequencyFallbackCharts || 0) > 0
    || Number(visibleSummary.snapshotFallbackCharts || 0) > 0
    || Number(visibleSummary.demoCharts || 0) > 0
    || Number(visibleSummary.staleCharts || 0) > 0
    || Number(visibleSummary.unavailableCharts || 0) > 0
    || Number(visibleSummary.invalidCharts || 0) > 0
  )
  if (systemHealth.value?.status === 'degraded' || dataRuntimeStatus.value?.mode === 'snapshot-read-only' || visibleDegraded || (!visibleSummary && dataReadiness.value?.status === 'degraded') || ['fallback', 'cached', 'expired'].includes(catalogState.value)) return 'warning'
  if (systemHealth.value?.status === 'ok') return 'ok'
  return 'checking'
})

const systemStatusLabel = computed(() => ({
  ok: '正常',
  warning: '有降级',
  error: '不可用',
  checking: '检查中',
}[systemStatusTone.value] || '检查中'))

const runtimeModeLabel = computed(() => {
  const mode = dataRuntimeStatus.value?.mode || systemHealth.value?.mode
  if (mode === 'snapshot-read-only') return '本机验证快照'
  if (mode === 'live' || mode === 'database-only' || systemHealth.value?.database) return '实时数据库'
  if (mode === 'unavailable') return '暂无核心数据'
  return '检查中'
})

const systemStatusDetail = computed(() => {
  const summary = dataSummary.value
  if (statusLoading.value && !summary.totalCharts) return '正在读取服务与数据状态'
  if (dataRuntimeStatus.value?.mode === 'snapshot-read-only') {
    const snapshot = dataRuntimeStatus.value.currentSnapshot || {}
    const generated = snapshot.generatedAt ? new Date(snapshot.generatedAt).toLocaleString('zh-CN', { hour12: false }) : '时间未知'
    if (snapshot.warningLevel === 'critical') return `本机验证快照 · ${generated} · 已超过 72 小时`
    if (snapshot.warningLevel === 'warning') return `本机验证快照 · ${generated} · 已超过 24 小时`
    return `本机验证快照 · ${generated} · 数据库暂不可用`
  }
  const visibleSummary = visibleChartSummary.value
  const visibleReasons = visibleSummary ? [
    visibleSummary.partialCharts ? 'partial_chart_coverage' : '',
    visibleSummary.frequencyFallbackCharts ? 'frequency_fallback' : '',
    visibleSummary.snapshotFallbackCharts ? 'snapshot_fallback' : '',
    visibleSummary.staleCharts ? 'stale_chart_data' : '',
    visibleSummary.unavailableCharts ? 'unavailable_chart_data' : '',
    visibleSummary.invalidCharts ? 'invalid_chart_data' : '',
  ].filter(Boolean) : []
  const reasons = [
    ...(systemHealth.value?.degradedReasons || []),
    ...(visibleSummary ? visibleReasons : (dataReadiness.value?.degradedReasons || [])),
  ]
  if (systemStatusTone.value === 'error') {
    if (healthRequestFailed.value) return '健康检查接口不可用 · 点击重试'
    if (readinessRequestFailed.value) return '仪表盘状态接口不可用 · 点击重试'
    if (dashboardChartState.error) return `${dashboardChartState.error} · 点击重试`
    if (reasons.some(reason => String(reason).includes('database'))) return '数据库连接或报表表结构不可用 · 点击重试'
    return '后端服务不可用 · 点击重试'
  }
  if (!summary.totalCharts) {
    if (catalogState.value === 'fallback') return '商品目录为本地临时目录，等待服务确认'
    if (catalogState.value === 'cached') return '商品目录使用缓存快照，等待服务确认'
    if (catalogState.value === 'expired') return '商品目录缓存已过期，点击重试'
    return '暂无覆盖摘要'
  }
  const latest = summary.latestAvailableDate ? `截至 ${summary.latestAvailableDate}` : '暂无日期'
  const oldest = summary.oldestAvailableDate ? `最早 ${summary.oldestAvailableDate}` : ''
  const fallback = Number(summary.frequencyFallbackCharts || 0)
  const snapshot = Number(summary.snapshotFallbackCharts || 0)
  const demo = Number(summary.demoCharts || 0)
  const stale = Number(summary.staleCharts || 0)
  const partial = Number(summary.partialCharts || 0)
  const unavailable = Number(summary.unavailableCharts || 0)
  const invalid = Number(summary.invalidCharts || 0)
  const complete = Number(summary.completeCharts || 0)
  const total = Number(summary.totalCharts || 0)
  const catalogNotice = catalogState.value === 'fallback'
    ? '商品目录待服务确认'
    : catalogState.value === 'cached'
      ? '商品目录缓存快照'
      : catalogState.value === 'expired'
        ? '商品目录缓存已过期'
        : ''
  const externalNewsNotice = reasons.some(reason => String(reason).includes('external_news_search'))
    ? '外部检索不可用，不展示演示资讯'
    : ''
  const llmNotice = reasons.includes('llm_not_configured') ? 'AI 简报未配置' : ''
  const schedulerNotice = reasons.includes('scheduler_not_running') ? '自动简报调度器未运行' : ''
  const configurationNotice = reasons.includes('configuration_invalid') ? '启动配置无效' : ''
  const warnings = [
    catalogNotice,
    demo ? `演示数据 ${demo}` : '',
    snapshot ? `缓存快照 ${snapshot}` : '',
    fallback ? `年频替代 ${fallback}` : '',
    stale ? `过期 ${stale}` : '',
    partial ? `部分覆盖 ${partial}` : '',
    unavailable ? `暂无数据 ${unavailable}` : '',
    invalid ? `质量阻断 ${invalid}` : '',
    externalNewsNotice,
    llmNotice,
    schedulerNotice,
    configurationNotice,
  ].filter(Boolean)
  const windowLabel = [latest, oldest].filter(Boolean).join(' · ')
  const coverageLabel = `完整 ${complete}/${total} · 部分 ${partial} · 年频替代 ${fallback}`
  if (warnings.length) return `${windowLabel} · ${coverageLabel} · ${warnings.join('，')}`
  return `${windowLabel} · ${coverageLabel} · 实时数据库`
})

async function refreshSystemStatus({ refreshCatalog = false, includeReadiness = true } = {}) {
  const sequence = ++statusRequestSequence
  statusLoading.value = true
  const catalogPromise = refreshCatalog ? loadCommodityOptions({ refresh: true }) : null
  const readinessPromise = includeReadiness
    ? fetchDashboardReadiness({
      commodity: filters.commodity,
      year: filters.time,
      ids: dashboardSnapshotChartIds,
      scope: filters.scope,
    })
    : Promise.resolve(null)
  const runtimePromise = fetchDataStatus()
  const [health, readiness, _catalog, runtime] = await Promise.all([
    fetchHealthStatus(),
    readinessPromise,
    catalogPromise,
    runtimePromise,
  ])
  if (sequence !== statusRequestSequence) return
  healthRequestFailed.value = !health
  if (includeReadiness) readinessRequestFailed.value = !readiness
  if (health) systemHealth.value = health
  if (runtime) dataRuntimeStatus.value = runtime
  if (readiness) {
    dataReadiness.value = readiness
    if (readiness.summary?.latestAvailableDate) lastUpdate.value = `截至 ${readiness.summary.latestAvailableDate}`
  }
  statusLoading.value = false
}

function retrySystemStatus() {
  void reloadDashboardCharts()
  // A user-initiated retry is the one case where the complete readiness
  // summary is useful immediately. Periodic checks below stay lightweight.
  void refreshSystemStatus({ refreshCatalog: true, includeReadiness: true })
}

function scheduleSystemStatusRefresh({ delay = 900, includeReadiness = false } = {}) {
  clearTimeout(statusRefreshTimer)
  statusRefreshTimer = window.setTimeout(() => {
    statusRefreshTimer = null
    if (isWorkbench.value || isChartDetail.value || document.visibilityState === 'hidden') return
    if (dashboardChartState.loading || dashboardChartState.refreshing) {
      scheduleSystemStatusRefresh({ delay: 700, includeReadiness })
      return
    }
    void refreshSystemStatus({ includeReadiness })
  }, Math.max(0, Number(delay) || 0))
}

function startMapResourceLoad() {
  if (mapReady.value) return
  if (mapLoadIdleId !== null && typeof window !== 'undefined') window.cancelIdleCallback?.(mapLoadIdleId)
  if (mapLoadTimer !== null && typeof window !== 'undefined') window.clearTimeout(mapLoadTimer)
  mapLoadIdleId = null
  mapLoadTimer = null
  mapReady.value = true
}

function scheduleMapResourceLoad() {
  if (mapReady.value || mapLoadIdleId !== null || mapLoadTimer !== null) return
  // Chart-first startup: let the first visible chart claim the main thread,
  // but always release the map after 700ms when the chart request fails.
  mapLoadTimer = window.setTimeout(startMapResourceLoad, 700)
}

function handleHomepageChartRendered() {
  if (!mapReady.value) startMapResourceLoad()
}

let detailMotionTimer = null
let controlRingsTimer = null
let panelMotionTimer = null
let globeMeasureFrame = null
let globeReadyLayoutTimer = null
const MODE_TRANSITION_MS = 540
const MAP_LAYOUT_SETTLE_MS = 280
const DETAIL_TRANSITION_MS = 850
const DETAIL_CLOSE_TRANSITION_MS = DETAIL_TRANSITION_MS
const DETAIL_PANEL_REVEAL_MS = 220
const GLOBE_RING_REFERENCE_RADIUS = 365

const {
  timeControlOptions,
  timeControlValues,
  timeControlIndex,
  timeControlSlots,
  timeControlMoving,
  timeControlGhosts,
  commodityOptions,
  commodityIndex,
  commoditySlots,
  commodityMoving,
  commodityGhosts,
  getArcButtonPosition,
  selectControlTime,
  selectControlCommodity,
} = useArcControls({
  timeOptions: sharedTimeOptions,
  commodityOptions: sharedCommodityOptions,
  selectedTime,
  selectedCommodity,
  setTime,
  setCommodity,
  isTimeAvailable,
})

useStarfield(starsCanvas)

const globeRingStyle = computed(() => {
  const radius = globeBounds.value.radius || GLOBE_RING_REFERENCE_RADIUS
  // Do not clamp this scale: the globe is rendered in a full-screen canvas and
  // can be much larger/smaller on different resolutions or in detail mode.
  const scale = radius / GLOBE_RING_REFERENCE_RADIUS
  return {
    '--globe-center-x': `${globeBounds.value.centerX}px`,
    '--globe-center-y': `${globeBounds.value.centerY}px`,
    '--globe-radius': `${radius}px`,
    '--globe-ring-scale': String(scale),
    '--globe-ring-compact-scale': '0.96',
    // Pull both side rings slightly toward the globe while keeping the
    // measured-radius scaling and the existing button motion unchanged.
    '--globe-ring-edge-offset': '16px',
  }
})

function preloadWorkbench() {
  void loadAdminWorkspace()
}

function preloadChinaMode() {
  globeMapRef.value?.preloadChinaMode?.()
}

function prefetchTimeOption(valueOrLabel) {
  const value = String(valueOrLabel || '').replace('年', '')
  if (!value || !isTimeAvailable(value)) return
  // All years are carried by one bundle; hovering a year never needs a
  // speculative network request.
}

function prefetchCommodityIndex(index) {
  const option = sharedCommodityOptions.value[index]
  if (!option?.value) return
  void scheduleDashboardBundlePrefetch({
    commodity: option.value,
    scope: filters.scope,
  }, { ids: dashboardSnapshotChartIds, delay: PREFETCH_INTENT_DELAY_MS })
}

function refreshGlobeBounds(nextBounds = null) {
  const bounds = nextBounds || globeMapRef.value?.getGlobeBounds?.()
  if (!bounds || !Number.isFinite(bounds.centerX) || !Number.isFinite(bounds.centerY) || !Number.isFinite(bounds.radius) || bounds.radius <= 0) {
    globeBoundsReady.value = false
    return false
  }
  globeBounds.value = bounds
  globeBoundsReady.value = true
  return true
}

function getAdaptiveGlobeRadius(bounds) {
  const viewportWidth = document.documentElement.clientWidth || window.innerWidth
  const viewportHeight = document.documentElement.clientHeight || window.innerHeight
  const panelGap = Math.min(24, Math.max(14, viewportWidth * 0.012))
  const outerMargin = Math.min(24, Math.max(12, viewportWidth * 0.01))
  const headerBottom = headerRef.value?.getBoundingClientRect?.().bottom || 54
  const leftRect = leftPanelGroupRef.value?.getBoundingClientRect?.()
  const rightRect = rightPanelsRef.value?.getBoundingClientRect?.()

  // Use the real panel edges instead of a hard-coded screen ratio. This also
  // follows the responsive breakpoints where the side charts are hidden.
  const leftBoundary = leftRect?.width > 1 ? leftRect.right : outerMargin
  const rightBoundary = rightRect?.width > 1 ? rightRect.left : viewportWidth - outerMargin
  const horizontalRadius = Math.min(
    bounds.centerX - leftBoundary,
    rightBoundary - bounds.centerX,
  ) - panelGap
  const verticalRadius = Math.min(
    bounds.centerY - (headerBottom + panelGap),
    viewportHeight - outerMargin - bounds.centerY,
  )

  return Math.max(72, Math.min(horizontalRadius, verticalRadius))
}

function fitGlobeToViewport(initialBounds = null) {
  const resizedBounds = globeMapRef.value?.resizeGlobeRenderer?.()
  const bounds = resizedBounds || initialBounds || globeMapRef.value?.getGlobeBounds?.()
  if (!bounds) return refreshGlobeBounds(bounds)

  // In briefing mode the intentional 2x CSS transform controls the globe.
  // Update the base scale only on the dashboard, where panel overlap matters.
  if (showDetail.value) return refreshGlobeBounds(bounds)
  const fittedBounds = globeMapRef.value?.fitGlobeToRadius?.(getAdaptiveGlobeRadius(bounds)) || bounds
  return refreshGlobeBounds(fittedBounds)
}

function handleGlobeReady(bounds) {
  // The child emits ready only after Cesium's morph has completed. Commit the
  // surrounding layout now, then wait for its short bottom transition before
  // resizing the renderer once against the final canvas dimensions.
  globeLayoutMode.value = globeMode.value
  if (globeReadyLayoutTimer !== null) window.clearTimeout(globeReadyLayoutTimer)
  globeReadyLayoutTimer = window.setTimeout(() => {
    globeReadyLayoutTimer = null
    if (!mapReady.value || globeMode.value !== globeLayoutMode.value) return
    scheduleControlRings(globeMode.value, 0)
    fitGlobeToViewport(bounds)
  }, MAP_LAYOUT_SETTLE_MS)
}

function scheduleGlobeBoundsRefresh() {
  if (globeMeasureFrame !== null) cancelAnimationFrame(globeMeasureFrame)
  globeMeasureFrame = requestAnimationFrame(() => {
    globeMeasureFrame = null
    if (!showDetail.value) fitGlobeToViewport()
    else refreshGlobeBounds()
  })
}

function revealControlRingsWhenReady(delay, attempt = 0) {
  clearTimeout(controlRingsTimer)
  controlRingsHidden.value = true
  controlRingsTimer = window.setTimeout(() => {
    const ready = refreshGlobeBounds()
    if (ready) {
      controlRingsHidden.value = false
      controlRingsTimer = null
      return
    }
    if (attempt < 8) {
      revealControlRingsWhenReady(80, attempt + 1)
      return
    }
    controlRingsTimer = null
  }, delay)
}

function waitForGlobeTransformToSettle(timeout = DETAIL_CLOSE_TRANSITION_MS + 240) {
  return new Promise((resolve) => {
    const startedAt = performance.now()
    const check = () => {
      const globeArea = document.querySelector('.globe-area')
      const transform = globeArea ? getComputedStyle(globeArea).transform : 'none'
      const identity = transform === 'none' || /^matrix\(1,\s*0,\s*0,\s*1,\s*0,\s*0\)$/.test(transform)
      if (identity || performance.now() - startedAt >= timeout) {
        resolve()
        return
      }
      requestAnimationFrame(check)
    }
    requestAnimationFrame(check)
  })
}

function scheduleControlRings(mode, delay = MODE_TRANSITION_MS) {
  clearTimeout(controlRingsTimer)
  if (mode === '2d') {
    controlRingsHidden.value = true
    globeBoundsReady.value = false
    controlRingsTimer = null
    return
  }
  controlRingsHidden.value = true
  globeBoundsReady.value = false
  controlRingsTimer = window.setTimeout(() => {
    controlRingsTimer = null
    // A ready event normally performed the final resize already. Keep this
    // fallback for initialisation/races, but never resize twice in one frame.
    if (!globeBoundsReady.value) fitGlobeToViewport()
    revealControlRingsWhenReady(0)
  }, Math.max(0, Number(delay) || 0))
}

function hideControlRingsDuringModeTransition() {
  clearTimeout(controlRingsTimer)
  controlRingsTimer = null
  controlRingsHidden.value = true
  globeBoundsReady.value = false
}

function handleMapModeChange(mode) {
  if (mode === globeMode.value) return
  startPanelMotion(mode)
  hideControlRingsDuringModeTransition()
  // A projection switch can unmount the resident sheet while a pointer is
  // still active. Do not carry the no-transition drag class into the next
  // 2D session.
  newsSheetDragging.value = false
  globeMode.value = mode
  setMapMode(mode)
}

function handleNewsFeedLayout(layout) {
  const mode = layout?.mode || globeMode.value
  const is2dSheet = mode === '2d' && layout?.visible
  newsSheetDragging.value = Boolean(is2dSheet && layout?.dragging)
  const height = is2dSheet ? Math.max(0, Number(layout.height) || 0) : 0
  // Updating the custom property directly avoids re-rendering the whole App
  // tree for every pointermove. The drawer and map can therefore share the
  // same frame without Vue scheduling work for all dashboard children.
  appRootRef.value?.style.setProperty('--news-sheet-height', `${height}px`)
}

function startPanelMotion(mode) {
  // Preserve the original China-mode motion: 2D expands the map area and 3D
  // restores the dashboard panels. The Cesium viewer itself is not remounted.
  clearTimeout(panelMotionTimer)
  panelsHidden.value = false
  panelMotionEnabled.value = true
  panelMotionPhase.value = mode === '2d' ? 'collapse' : 'expand'
  panelMotionTimer = window.setTimeout(() => {
    panelsHidden.value = mode === '2d'
    panelMotionEnabled.value = false
    panelMotionPhase.value = ''
    panelMotionTimer = null
  }, MODE_TRANSITION_MS)
}

function stopPanelMotion() {
  clearTimeout(panelMotionTimer)
  panelMotionEnabled.value = false
  panelMotionPhase.value = ''
  panelMotionTimer = null
}

function setGlobeMode(mode, { animatePanels = true } = {}) {
  if (mode === globeMode.value) return
  if (animatePanels) startPanelMotion(mode)
  else {
    stopPanelMotion()
    panelsHidden.value = mode === '2d'
  }
  hideControlRingsDuringModeTransition()
  newsSheetDragging.value = false
  globeMode.value = mode
  setMapMode(mode)
  // MapChart observes the shared map mode. Keeping the transition request in
  // shared state avoids calling an unready async component ref when a user
  // clicks 2D before the Cesium wrapper has finished resolving.
}

function openWorkbench() {
  closeCountryOverview()
  cancelDashboardPrefetches()
  showDetail.value = false
  detailMotionPhase.value = ''
  detailContentVisible.value = false
  rightPanelsHidden.value = false
  stopPanelMotion()
  clearTimeout(detailMotionTimer)
  clearTimeout(controlRingsTimer)
  controlRingsHidden.value = false
  globeBoundsReady.value = false
  navigateTo('/workbench')
}

function openChartDetail(chartId) {
  const normalized = String(chartId || '').trim().toUpperCase()
  if (!normalized) return
  closeCountryOverview()
  cancelDashboardPrefetches()
  const commodity = encodeURIComponent(filters.commodity || selectedCommodity.value?.value || 'corn')
  navigateTo(`/charts/${encodeURIComponent(normalized)}?commodity=${commodity}`)
}

function backFromChartDetail() {
  navigateTo('/screen')
}

function openScreen() {
  closeCountryOverview()
  showDetail.value = false
  detailMotionPhase.value = ''
  detailContentVisible.value = false
  rightPanelsHidden.value = false
  stopPanelMotion()
  clearTimeout(detailMotionTimer)
  clearTimeout(controlRingsTimer)
  controlRingsHidden.value = false
  globeBoundsReady.value = false
  setGlobeMode('3d', { animatePanels: false })
  navigateTo('/screen')
}

function openBriefing() {
  closeCountryOverview()
  showDetail.value = true
  detailContentVisible.value = false
  rightPanelsHidden.value = true
  detailMotionPhase.value = 'opening'
  clearTimeout(controlRingsTimer)
  controlRingsHidden.value = true
  clearTimeout(detailMotionTimer)
  detailMotionTimer = window.setTimeout(() => {
    detailMotionPhase.value = ''
    detailContentVisible.value = true
    detailMotionTimer = null
  }, DETAIL_TRANSITION_MS)
  stopPanelMotion()
  navigateTo('/screen')
}

async function toggleDetail() {
  if (detailMotionPhase.value) return
  const nextShowDetail = !showDetail.value
  if (nextShowDetail) closeCountryOverview()
  stopPanelMotion()
  clearTimeout(detailMotionTimer)
  clearTimeout(controlRingsTimer)
  controlRingsHidden.value = true
  if (!nextShowDetail) {
    detailMotionPhase.value = 'closing'
    detailContentVisible.value = true
    rightPanelsHidden.value = true
    await nextTick()
    detailMotionTimer = window.setTimeout(async () => {
      // Keep the briefing mounted for the whole reverse animation. Only after
      // the globe is centered and the panel has retracted do the charts return.
      showDetail.value = false
      detailMotionPhase.value = 'settling'
      detailContentVisible.value = false
      rightPanelsHidden.value = false
      detailMotionTimer = null
      await nextTick()

      // The side charts resize through their ResizeObservers. Avoid a global
      // resize here because it also forces the globe renderer to recalculate
      // on the last animation frame and can create a visible flash.
      if (globeMode.value === '3d' || globeMode.value === '2d') {
        await waitForGlobeTransformToSettle()
        fitGlobeToViewport()
        revealControlRingsWhenReady(34)
      }

      // Keep the restored side-panel geometry stable while their contents fade
      // back in. This avoids a hard paint/layout jump on the last frame.
      detailMotionTimer = window.setTimeout(() => {
        detailMotionPhase.value = ''
        detailMotionTimer = null
      }, DETAIL_PANEL_REVEAL_MS)
    }, DETAIL_CLOSE_TRANSITION_MS)
    return
  }

  detailMotionPhase.value = 'opening'
  detailContentVisible.value = false
  rightPanelsHidden.value = true
  showDetail.value = true
  await nextTick()
  const detailDuration = DETAIL_TRANSITION_MS
  detailMotionTimer = window.setTimeout(() => {
    detailMotionPhase.value = ''
    detailContentVisible.value = nextShowDetail
    rightPanelsHidden.value = false
    detailMotionTimer = null
  }, detailDuration)
}

function updateTime() {
  const now = new Date()
  const pad = (n) => String(n).padStart(2, '0')
  currentTime.value = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`
}

let timer
let globeResizeHandler = null

onMounted(() => {
  // TIME is the only user-facing temporal control. The internal chart
  // request keeps its compatibility cadence while each source reports the
  // effective frequency in the returned metadata.
  scheduleMapResourceLoad()
  // Health is cheap and can be checked immediately. Readiness is deliberately
  // deferred until the visible chart batch settles so its all-chart summary
  // cannot compete with the first paint.
  void refreshSystemStatus({ includeReadiness: false })
  void loadCommodityOptions().then(() => {
    if (!isWorkbench.value && !isChartDetail.value) {
      // Run the one full readiness summary after the visible six-chart batch
      // settles; the scheduler defers while that batch is still active.
      scheduleSystemStatusRefresh({ delay: 1200, includeReadiness: true })
    }
  })
  updateTime()
  lastUpdate.value = currentTime.value
  timer = setInterval(updateTime, 1000)
  statusAuditTimer = window.setInterval(() => {
    if (isWorkbench.value || isChartDetail.value || statusLoading.value || document.visibilityState === 'hidden') return
    if (dashboardChartState.loading || dashboardChartState.refreshing) return
    // Periodic monitoring only needs the cheap health/runtime endpoints. The
    // full readiness summary is reserved for initial load and manual retry.
    scheduleSystemStatusRefresh({ delay: 0, includeReadiness: false })
  }, STATUS_AUDIT_INTERVAL_MS)
  globeResizeHandler = () => {
    scheduleGlobeBoundsRefresh()
  }
  window.addEventListener('resize', globeResizeHandler)
  scheduleGlobeBoundsRefresh()
})

onUnmounted(() => {
  clearInterval(timer)
  if (globeResizeHandler) window.removeEventListener('resize', globeResizeHandler)
  if (globeMeasureFrame !== null) cancelAnimationFrame(globeMeasureFrame)
  clearTimeout(detailMotionTimer)
  clearTimeout(controlRingsTimer)
  clearTimeout(panelMotionTimer)
  clearTimeout(globeReadyLayoutTimer)
  if (mapLoadIdleId !== null) window.cancelIdleCallback?.(mapLoadIdleId)
  if (mapLoadTimer !== null) window.clearTimeout(mapLoadTimer)
  clearTimeout(statusRefreshTimer)
  if (statusAuditTimer !== null) window.clearInterval(statusAuditTimer)
  statusRequestSequence += 1
})
</script>

<style scoped>
.stars-canvas {
  position: fixed;
  inset: 0;
  z-index: 0;
  pointer-events: none;
}

.app-root {
  width: 100vw;
  height: 100vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: radial-gradient(ellipse at 50% 50%, rgba(0, 80, 160, 0.06) 0%, transparent 70%);
  position: relative;
  z-index: 1;
}

.header {
  height: 54px;
  min-height: 54px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
  background: transparent;
  flex-shrink: 0;
  z-index: 10;
  position: relative;
}
.header::after {
  content: '';
  position: absolute;
  bottom: 0;
  left: 5%;
  right: 5%;
  height: 1px;
  background: linear-gradient(90deg, transparent, rgba(0, 200, 255, 0.3), rgba(0, 229, 255, 0.5), rgba(0, 200, 255, 0.3), transparent);
}
.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 180px;
}
.header-left::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #00e5ff;
  box-shadow: 0 0 8px rgba(0, 229, 255, 0.6);
}
.datetime {
  font-size: 13px;
  color: #a0b8cc;
  font-family: 'Consolas', 'Courier New', monospace;
  letter-spacing: 1px;
}
.header-title-block {
  position: absolute;
  left: 50%;
  transform: translateX(-50%);
  background: linear-gradient(180deg, rgba(0, 200, 255, 0.12) 0%, rgba(0, 150, 220, 0.06) 100%);
  padding: 10px 44px;
  backdrop-filter: blur(8px);
  clip-path: polygon(0% 0%, 100% 0%, 95% 100%, 5% 100%);
  transition: left 0.85s cubic-bezier(0.4, 0, 0.2, 1),
              transform 0.85s cubic-bezier(0.4, 0, 0.2, 1);
}
.header-title-block.shift-left {
  left: 24px;
  transform: translateX(0);
}
.header-title-block::before {
  content: '';
  position: absolute;
  top: 0;
  left: 5%;
  right: 5%;
  height: 1px;
  background: linear-gradient(90deg, transparent, rgba(0, 229, 255, 0.92), transparent);
  box-shadow: 0 0 8px rgba(0, 229, 255, 0.7);
}
.main-title {
  font-size: 20px;
  font-weight: 600;
  color: #b3e5fc;
  letter-spacing: 5px;
  margin: 0;
  text-shadow: 0 0 18px rgba(0, 229, 255, 0.35), 0 0 36px rgba(0, 180, 255, 0.15);
  white-space: nowrap;
}
.header-right {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #78909c;
  min-width: 180px;
  justify-content: flex-end;
}
.runtime-status-strip {
  position: relative;
  z-index: 9;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  min-height: 24px;
  padding: 3px 12px;
  border-bottom: 1px solid rgba(80, 180, 210, 0.14);
  background: rgba(3, 15, 32, 0.72);
  color: #9ab7c4;
  font-size: 10px;
  cursor: pointer;
}
.runtime-status-main { color: #c5edf3; white-space: nowrap; }
.runtime-status-detail { max-width: min(72vw, 980px); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #7596a4; }
.runtime-status-warning .runtime-status-main { color: #ffcf8d; }
.runtime-status-error .runtime-status-main { color: #ff9c9c; }
.runtime-status-ok .runtime-status-main { color: #9de8c0; }
.runtime-status-strip:hover { background: rgba(8, 35, 57, 0.88); }
.config-trigger {
  margin-left: 6px;
  min-height: var(--control-height);
  padding: 0 11px;
  border: 1px solid var(--brand-primary-border);
  border-radius: var(--control-radius);
  background: var(--brand-primary-soft);
  color: #aeeaf5;
  display: inline-flex;
  align-items: center;
  font: inherit;
  font-size: 11px;
  cursor: pointer;
  white-space: nowrap;
}
.config-trigger span { color: var(--brand-primary); font-family: 'Consolas', monospace; }
.config-trigger:hover { border-color: var(--brand-primary-hover); background: rgba(0, 229, 255, 0.18); color: #fff; }
.mode-switch {
  min-height: var(--control-height);
  padding: 0 11px;
  border: 1px solid var(--brand-primary-border);
  border-radius: var(--control-radius);
  background: var(--brand-primary-soft);
  color: #aeeaf5;
  display: inline-flex;
  align-items: center;
  font: inherit;
  font-size: 11px;
  cursor: pointer;
  white-space: nowrap;
}
.mode-switch:hover { border-color: var(--brand-primary-hover); background: rgba(0, 229, 255, 0.18); color: #fff; }
.main-stage {
  flex: 1;
  position: relative;
  display: flex;
  padding: 8px 10px 10px;
  gap: 0;
  min-height: 0;
}

.map-loading-shell {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: #7d9cac;
  font-size: 12px;
  background: radial-gradient(circle at center, rgba(0, 99, 158, 0.12), transparent 62%);
}

.left-panel-group {
  width: 29%;
  position: relative;
  flex-shrink: 0;
  min-width: 0;
  z-index: 5;
  pointer-events: auto;
}
.left-panel-group > .side-panels {
  width: 100%;
  height: 100%;
}
.left-panel-group.mode-switching {
  overflow: visible;
  pointer-events: none;
  will-change: transform;
}
.left-panel-group.detail-hidden {
  opacity: 0;
  width: 0;
  overflow: hidden;
  pointer-events: none;
}
.left-panel-group.panel-collapsing {
  animation: panel-collapse-left 0.54s ease-in-out both;
}
.left-panel-group.panel-collapsing > .left-panels {
  animation: panel-content-fade-out 0.54s ease-in-out both;
}
.left-panel-group.panel-expanding {
  animation: panel-expand-left 0.54s ease-in-out both;
}
.left-panel-group.panel-expanding > .left-panels {
  animation: panel-content-fade-in 0.54s ease-in-out both;
}
.left-panel-group.panels-hidden .mode-toggle {
  left: 0;
  transform: translate(0, -50%);
  pointer-events: auto;
}
.left-panel-group.panels-hidden {
  pointer-events: none;
}
.left-panel-group.panels-hidden > .side-panels {
  pointer-events: none;
}

.side-panels {
  width: 29%;
  display: flex;
  flex-direction: column;
  gap: 7px;
  transition: none;
  flex-shrink: 0;
  z-index: 5;
  pointer-events: auto;
  will-change: auto;
}
.side-panels.mode-switching {
  overflow: visible;
  pointer-events: none;
  will-change: transform, opacity;
}
.left-panels { transform-origin: left center; }
.right-panels { transform-origin: right center; }
.side-panels.hide {
  opacity: 0;
  width: 0;
  transform: scaleX(0.035);
  overflow: hidden;
  pointer-events: none;
}
.right-panels.panel-collapsing {
  animation: panel-collapse-right 0.54s ease-in-out both;
}
.right-panels.panel-expanding {
  animation: panel-expand-right 0.54s ease-in-out both;
}
@keyframes panel-collapse-left {
  from { transform: translateX(0); }
  to { transform: translateX(-100%); }
}
@keyframes panel-collapse-right {
  from { transform: translateX(0); opacity: 1; }
  to { transform: translateX(100%); opacity: 0; }
}
@keyframes panel-expand-left {
  from { transform: translateX(-100%); }
  to { transform: translateX(0); }
}
@keyframes panel-content-fade-out {
  from { opacity: 1; }
  to { opacity: 0; }
}
@keyframes panel-content-fade-in {
  from { opacity: 0; }
  to { opacity: 1; }
}
@keyframes panel-expand-right {
  from { transform: translateX(100%); opacity: 0; }
  to { transform: translateX(0); opacity: 1; }
}
.panel-slot { flex: 1; min-height: 0; }

.flying-panel { will-change: transform; }

.globe-area {
  position: fixed;
  top: -20px;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 2;
  transition: bottom 0.26s ease, transform 0.85s cubic-bezier(0.4, 0, 0.2, 1);
}
.app-root.flat-mode .globe-area { bottom: var(--news-sheet-height, 0px); }
.app-root.flat-mode.news-sheet-dragging .globe-area {
  /* Keep the Cesium viewport dimensions stable during pointermove. Clipping
     the lower edge is compositor-friendly and avoids a layout/resize loop;
     the normal bottom transition resumes once the drag settles. */
  bottom: 0;
  clip-path: inset(0 0 var(--news-sheet-height, 0px) 0);
  transition: bottom 0s linear, clip-path 0s linear, transform 0.85s cubic-bezier(0.4, 0, 0.2, 1);
}
.globe-area.globe-left {
  transform: translateX(-40%) scale(2);
}
.globe-spacer {
  flex: 1;
  min-width: 0;
  pointer-events: none;
  position: relative;
  z-index: 3;
}

.globe-control-rings {
  position: fixed;
  inset: 0;
  z-index: 4;
  pointer-events: none;
  transition: none;
  --globe-ring-responsive-scale: 1;
}
.globe-control-rings.hidden {
  opacity: 0;
  pointer-events: none;
  visibility: hidden;
}
.globe-control-rings.hidden .arc-button {
  pointer-events: none;
}
.control-ring {
  position: absolute;
  top: var(--globe-center-y, 50vh);
  width: 240px;
  height: 520px;
  transform: translateY(-50%) scale(calc(var(--globe-ring-scale, 1) * var(--globe-ring-compact-scale, 1) * var(--globe-ring-responsive-scale, 1)));
  pointer-events: none;
  isolation: isolate;
  color: #b8f5ff;
  filter: drop-shadow(0 0 8px rgba(0, 190, 255, 0.16));
}
.time-ring {
  left: calc(var(--globe-center-x, 50vw) - var(--globe-radius, 365px) + var(--globe-ring-edge-offset, 4px));
  transform-origin: left center;
}
.commodity-ring {
  left: calc(var(--globe-center-x, 50vw) + var(--globe-radius, 365px) - 240px - var(--globe-ring-edge-offset, 4px));
  transform-origin: right center;
}
.ring-svg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  overflow: visible;
  z-index: 1;
  pointer-events: none;
}
.ring-button-rail {
  position: absolute;
  inset: 0;
  z-index: 2;
  overflow: hidden;
  pointer-events: none;
}
.arc-button {
  position: absolute;
  width: 64px;
  height: 38px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: 12px;
  color: rgba(195, 246, 255, 0.88);
  background: transparent;
  box-shadow: none;
  box-sizing: border-box;
  transform: translate(-50%, -50%) scale(var(--arc-scale, 1));
  transition: none;
  pointer-events: auto;
  cursor: pointer;
  font-family: 'Consolas', 'Microsoft YaHei', sans-serif;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.5px;
  white-space: nowrap;
  text-shadow: 0 0 8px rgba(53, 203, 255, 0.5);
  will-change: left, top, transform, opacity;
}
.ring-button-rail.is-moving .arc-button {
  transition: left 0.56s cubic-bezier(0.22, 1, 0.36, 1),
              top 0.56s cubic-bezier(0.22, 1, 0.36, 1),
              transform 0.56s cubic-bezier(0.22, 1, 0.36, 1),
              color 0.28s ease, text-shadow 0.28s ease, opacity 0.42s ease,
              background-color 0.2s ease, border-color 0.2s ease;
}
.arc-button.active {
  color: #effeff;
  font-weight: 700;
  border-color: transparent;
  background: transparent;
  box-shadow: none;
  text-shadow: 0 0 12px rgba(91, 226, 255, 0.95), 0 0 24px rgba(0, 181, 255, 0.55);
}
.arc-ghost {
  pointer-events: none;
  user-select: none;
  opacity: 0.28 !important;
  color: rgba(174, 235, 248, 0.56);
  text-shadow: 0 0 5px rgba(53, 203, 255, 0.28);
}
.arc-button.active::before {
  content: '';
  position: absolute;
  inset: -5px -8px;
  z-index: -1;
  border-radius: 50%;
  background: radial-gradient(ellipse, rgba(47, 202, 255, 0.14), transparent 70%);
  filter: blur(2px);
}
.arc-button:hover {
  color: #fff;
  background: rgba(17, 145, 178, 0.08);
  text-shadow: 0 0 14px rgba(126, 237, 255, 1);
}
.arc-button:disabled,
.arc-button.unavailable {
  color: rgba(138, 177, 193, 0.3);
  opacity: 0.28 !important;
  cursor: not-allowed;
  text-shadow: none;
}
.commodity-button {
  width: 80px;
  padding-inline: 5px;
  font-family: 'Microsoft YaHei', 'PingFang SC', sans-serif;
  font-size: 18px;
}
.time-button {
  width: 102px;
  font-family: 'Microsoft YaHei', 'PingFang SC', sans-serif;
  font-size: 18px;
}
.ring-path {
  fill: none;
  stroke-linecap: round;
  vector-effect: non-scaling-stroke;
}
.ring-path-soft {
  stroke: rgba(83, 203, 255, 0.18);
  stroke-width: 1.2;
}
.ring-path-main {
  stroke: rgba(163, 244, 255, 0.84);
  stroke-width: 2.2;
  filter: drop-shadow(0 0 4px rgba(54, 202, 255, 0.58));
}
.ring-path-dash {
  stroke: rgba(94, 214, 255, 0.24);
  stroke-width: 1;
  stroke-dasharray: 2 7;
}
.mode-toggle {
  position: absolute;
  top: 50%;
  /* Keep the mode rail outside the left chart boundary. */
  left: 100%;
  right: auto;
  width: 36px;
  transform: translate(0, -50%);
  z-index: 15;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  background: transparent;
  border: 1px solid rgba(0, 180, 255, 0.2);
  border-left: none;
  border-radius: 0 8px 8px 0;
  overflow: hidden;
  pointer-events: auto;
}
.toggle-btn {
  writing-mode: vertical-rl;
  text-orientation: mixed;
  padding: 16px 10px;
  font-size: 12px;
  letter-spacing: 2px;
  color: #00e5ff;
  background: transparent;
  border: none;
  cursor: pointer;
  transition: all 0.25s ease;
  font-family: inherit;
  white-space: nowrap;
}
.toggle-btn:hover {
  color: #fff;
  background: rgba(0, 180, 255, 0.1);
  text-shadow: 0 0 8px rgba(0, 229, 255, 0.5);
}
.toggle-btn.active {
  color: #00e5ff;
  background: rgba(0, 180, 255, 0.1);
  box-shadow: inset -2px 0 #00e5ff;
  text-shadow: 0 0 8px rgba(0, 229, 255, 0.5);
}
.toggle-btn + .toggle-btn {
  border-top: 1px solid rgba(0, 180, 255, 0.12);
}

.detail-tables {
  position: absolute;
  top: 0;
  right: 8px;
  bottom: 0;
  left: 33.333%;
  --briefing-start-left: 71%;
  width: auto;
  overflow: visible;
  opacity: 1;
  z-index: 5;
  pointer-events: none;
  visibility: hidden;
  transition: visibility 0s linear 0s;
  will-change: left;
}
.detail-tables.show {
  opacity: 1;
  z-index: 10;
  overflow: visible;
  pointer-events: auto;
  visibility: visible;
  transition: visibility 0s linear 0s;
}
.detail-tables.show.content-ready {
  opacity: 1;
  pointer-events: auto;
}
.app-root.detail-opening .detail-tables {
  animation: briefing-panel-expand 0.85s cubic-bezier(0.4, 0, 0.2, 1) both;
}
.app-root.detail-closing .detail-tables {
  animation: briefing-panel-close 0.85s cubic-bezier(0.4, 0, 0.2, 1) both;
  pointer-events: none;
}
.app-root.detail-closing .header-title-block {
  animation: header-title-return 0.85s cubic-bezier(0.4, 0, 0.2, 1) both;
  transition: none;
}
.app-root.detail-closing .globe-area {
  animation: globe-return 0.85s cubic-bezier(0.4, 0, 0.2, 1) both;
  transition: none;
}

/* Restore the dashboard's flex geometry before the reverse motion ends, but
   keep the chart contents hidden until the globe has settled. */
.app-root.detail-closing .left-panel-group.detail-hidden {
  width: 29%;
  overflow: visible;
}
.app-root.detail-closing .left-panel-group.detail-hidden > .left-panels.hide {
  width: 100%;
  opacity: 0;
  transform: none;
  overflow: hidden;
}
.app-root.detail-closing .right-panels.hide {
  width: 29%;
  opacity: 0;
  transform: none;
  overflow: hidden;
}
.app-root.detail-settling .left-panels,
.app-root.detail-settling .right-panels {
  animation: dashboard-panel-reveal 0.22s ease-out both;
}
@keyframes dashboard-panel-reveal {
  from { opacity: 0; }
  to { opacity: 1; }
}
@keyframes briefing-panel-expand {
  from { left: var(--briefing-start-left); }
  to { left: 33.333%; }
}
@keyframes briefing-panel-close {
  from { left: 33.333%; }
  to { left: var(--briefing-start-left); }
}
@keyframes header-title-return {
  from { left: 24px; transform: translateX(0); }
  to { left: 50%; transform: translateX(-50%); }
}
@keyframes globe-return {
  from { transform: translateX(-40%) scale(2); }
  to { transform: none; }
}

.detail-back-btn {
  position: absolute;
  left: -30px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 15;
  writing-mode: vertical-rl;
  text-orientation: mixed;
  padding: 16px 10px;
  font-size: 12px;
  letter-spacing: 2px;
  color: #00e5ff;
  background: transparent;
  border: 1px solid rgba(0, 180, 255, 0.2);
  border-right: none;
  border-radius: 8px 0 0 8px;
  cursor: pointer;
  transition: all 0.25s ease;
  font-family: inherit;
  white-space: nowrap;
}
.detail-back-btn:hover {
  color: #fff;
  background: rgba(0, 180, 255, 0.1);
  border-color: rgba(0, 229, 255, 0.4);
  text-shadow: 0 0 8px rgba(0, 229, 255, 0.5);
}
.detail-back-btn:disabled {
  cursor: default;
  pointer-events: none;
}

.detail-tables :deep(.briefing-stream) {
  height: calc(100% - 12px);
  margin: 6px;
}

.right-panels {
  position: relative;
}
.briefing-toggle-tab {
  position: absolute;
  left: -37px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 15;
  background: transparent;
  border: 1px solid rgba(0, 180, 255, 0.2);
  border-right: none;
  border-radius: 8px 0 0 8px;
}
.bt-btn {
  writing-mode: vertical-rl;
  padding: 16px 10px;
  font-size: 12px;
  letter-spacing: 2px;
  color: #00e5ff;
  background: transparent;
  border: none;
  cursor: pointer;
  transition: all 0.25s ease;
  font-family: inherit;
  white-space: nowrap;
}
.bt-btn:hover {
  color: #fff;
  background: rgba(0, 180, 255, 0.1);
  text-shadow: 0 0 8px rgba(0, 229, 255, 0.5);
}

button:focus-visible, select:focus-visible {
  outline: 2px solid var(--brand-primary);
  outline-offset: 2px;
}

@media (max-width: 1500px), (max-height: 820px) {
  .header { padding-inline: 16px; }
  .header-title-block { padding: 9px 30px; }
  .main-title { font-size: 18px; letter-spacing: 4px; }
  .left-panel-group { width: 29%; }
  .side-panels { width: 29%; }
  .detail-tables { --briefing-start-left: 71%; }
  .main-stage { padding: 6px 8px 8px; }
  .side-panels { gap: 5px; }
}

@media (max-width: 1180px) {
  /* Keep the decorative arcs inside the narrower map column while the side
     charts are still visible; otherwise their labels paint over chart edges. */
  .globe-control-rings {
    --globe-ring-responsive-scale: 0.72;
    --globe-ring-edge-offset: 80px !important;
  }
  .arc-button { font-size: 12px; }
  .commodity-button, .time-button { font-size: 16px; }
  .header-right { display: flex; min-width: auto; }
  .header-right > span { display: none; }
  .config-trigger { margin-left: 0; }
  .header-title-block {
    left: 50%;
    right: auto;
    transform: translateX(-50%);
    max-width: min(42vw, 360px);
    padding-inline: 18px;
  }
  .main-title {
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .main-title { font-size: 16px; letter-spacing: 2px; }
  .left-panel-group { width: 29%; }
  .side-panels { width: 29%; }
  .detail-tables { left: 33.333%; --briefing-start-left: 71%; }
}

@media (max-width: 900px) {
  .globe-control-rings {
    --globe-ring-responsive-scale: 0.86;
    --globe-ring-edge-offset: 16px !important;
  }
  .arc-button { font-size: 11px; }
  .commodity-button, .time-button { font-size: 15px; }
  .header { height: 48px; min-height: 48px; }
  .header-left { min-width: 150px; }
  .datetime { font-size: 11px; letter-spacing: 0; }
  .main-title { font-size: 14px; }
  .left-panel-group { width: 0; flex-basis: 0; overflow: visible; }
  .left-panel-group > .side-panels { display: none; }
  .right-panels { width: 0; flex-basis: 0; overflow: visible; }
  .right-panels > .panel-slot { display: none; }
  .mode-toggle { left: 0; transform: translate(0, -50%); }
  .detail-tables { left: 0; right: 0; --briefing-start-left: 100%; }
  .detail-back-btn { left: 0; }
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { scroll-behavior: auto !important; animation-duration: 0.01ms !important; animation-iteration-count: 1 !important; transition-duration: 0.01ms !important; }
}

</style>
