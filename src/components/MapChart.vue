<template>
  <div class="panel map-panel">
    <div v-if="loading" class="loading-overlay">
      <span class="loading-spinner"></span>
    </div>
    <div v-else-if="errorMessage" class="chart-state-overlay">
      <span>{{ errorMessage }}</span>
      <button type="button" @click="initializeGlobe">重新加载</button>
    </div>

    <div ref="globeRef" class="chart-body"></div>

    <div
      v-if="!loading && !errorMessage"
      :class="['globe-insight-layer', { 'is-2d': currentMode === '2d', 'has-map-legend': currentMode === '2d' && activeLegendLayers.length }]"
    >
      <div class="globe-context-stack">
        <div class="globe-context-line" aria-label="当前地图数据范围">
          <span>{{ globeSummary.title }}</span>
          <i>·</i>
          <span>{{ globeSummary.commodityLabel }}</span>
          <i>·</i>
          <span>{{ mapProjectionLabel }}</span>
          <i>·</i>
          <span>{{ visibleLayerCount }} 个图层</span>
          <i>·</i>
          <span>{{ globeSummary.metrics[0].value }}</span>
          <i>·</i>
          <span>更新至 {{ globeSummary.metrics[1].value }}</span>
          <i>·</i>
          <span class="globe-data-status" :class="`status-${dataStatusTone}`">
            <b></b>{{ dataStatusLabel }}
          </span>
        </div>

        <div v-if="routeMappingNotice" class="globe-route-mapping-alert" role="status">
          {{ routeMappingNotice }}
        </div>
      </div>

      <button
        v-if="currentMode === '3d' || currentMode === '2d'"
        type="button"
        :class="['globe-layer-trigger', { 'is-2d': currentMode === '2d' }]"
        :aria-expanded="layerPanelOpen"
        aria-controls="globe-layer-dock"
        @click.stop="toggleLayerPanel"
      >
        <span class="globe-layer-trigger-glyph" aria-hidden="true"><i></i><i></i><i></i></span>
        <span>数据图层</span>
        <small>{{ visibleLayerCount }}/{{ MAX_ACTIVE_BUSINESS_LAYERS }}</small>
        <b :class="{ expanded: layerPanelOpen }" aria-hidden="true">⌄</b>
      </button>

      <Teleport to=".app-root" :disabled="currentMode !== '3d'">
        <div
          v-if="displayedEntity"
          :class="['globe-entity-card', { 'globe-hover-entity-card': !activeEntity, 'globe-entity-card-3d': currentMode === '3d' }]"
          :style="activeEntity ? undefined : (currentMode === '3d' ? teleportedHoverPopupStyle : hoverPopupStyle)"
          role="status"
        >
          <div class="globe-entity-heading">
            <div>
              <span>{{ entityTypeLabel(displayedEntity.entityType) }}</span>
              <strong>{{ displayedEntity.name }}</strong>
              <small>{{ displayedEntity.subtitle }}</small>
            </div>
            <button v-if="activeEntity" type="button" aria-label="关闭详情" @click="clearEntity">×</button>
          </div>
          <div v-if="displayedEntity.metrics?.length" class="globe-entity-metrics">
            <span v-for="metric in displayedEntity.metrics" :key="metric.label">
              <b>{{ metric.label }}</b>
              <strong :class="`tone-${metric.tone || 'normal'}`">{{ metric.value }}</strong>
            </span>
          </div>
        </div>
      </Teleport>
    </div>

    <Teleport to=".app-root">
      <div
        v-if="!loading && !errorMessage && layerPanelOpen && (currentMode === '2d' || currentMode === '3d')"
        id="globe-layer-dock"
        :class="['globe-layer-dock', { 'is-3d': currentMode === '3d', 'is-2d-control': currentMode === '2d', 'has-map-legend': currentMode === '2d' && activeLegendLayers.length }]"
        :aria-label="currentMode === '2d' ? (isNaturalGasRoute ? '二维地图数据图层与天然气管网设置' : '二维地图数据图层与飞线设置') : '三维地图数据图层'"
        @pointerdown.stop
      >
        <div class="globe-layer-dock-heading">
          <div class="globe-layer-dock-title">数据图层</div>
          <div class="globe-layer-dock-actions">
            <small>{{ visibleLayerCount }}/{{ MAX_ACTIVE_BUSINESS_LAYERS }} 业务层</small>
            <button type="button" class="globe-layer-refresh" aria-label="刷新地图数据" @click="refreshLayers">刷新</button>
          </div>
        </div>
        <div v-if="currentMode === '2d'" class="globe-route-settings">
          <label class="globe-route-commodity-field">
            <span>{{ isNaturalGasRoute ? '切换地图物资' : '切换飞线物资' }}</span>
            <select :value="routeCommodity" @change="setRouteCommodity($event.target.value)">
              <option v-for="option in commodityOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
            </select>
          </label>
          <div v-if="!isNaturalGasRoute" class="globe-route-density" role="group" aria-label="飞线显示范围">
            <span>飞线范围</span>
            <div>
              <button
                v-for="option in ROUTE_DISPLAY_OPTIONS"
                :key="option.id"
                type="button"
                :class="{ active: routeDisplayMode === option.id }"
                :aria-pressed="routeDisplayMode === option.id"
                @click="setRouteDisplayMode(option.id)"
              >{{ option.label }}</button>
            </div>
          </div>
        </div>
        <template v-if="currentMode === '3d'">
          <div v-if="!isNaturalGasRoute" class="globe-route-density" role="group" aria-label="飞线显示范围">
            <span>飞线范围</span>
            <div>
              <button
                v-for="option in ROUTE_DISPLAY_OPTIONS"
                :key="option.id"
                type="button"
                :class="{ active: routeDisplayMode === option.id }"
                :aria-pressed="routeDisplayMode === option.id"
                @click="setRouteDisplayMode(option.id)"
              >{{ option.label }}</button>
            </div>
          </div>
        </template>
        <div v-for="layer in selectableLayers" :key="layer.id" class="globe-layer-item-row">
          <button
            type="button"
            class="globe-layer-toggle"
            :class="{ active: layer.visible, disabled: layer.availability === 'disabled' }"
            :aria-pressed="layer.visible"
            :disabled="layer.availability === 'disabled'"
            :title="layer.disabledReason || ''"
            @click="toggleLayer(layer.id)"
          >
            <span class="layer-dot" :style="{ background: layer.color }"></span>
            <span>{{ layer.id === 'trade-route' && isNaturalGasRoute ? '亚洲天然气主干管网' : layer.label }}<em v-if="layer.availability === 'disabled'">（已禁用）</em></span>
            <small>{{ layer.id === 'news-event' ? (newsClusterCount || 0) : (layer.availability === 'disabled' ? '—' : layer.count || 0) }}</small>
          </button>
        </div>
          <div v-if="layerActionMessage" class="globe-layer-action-message" role="status">{{ layerActionMessage }}</div>
          <div class="globe-layer-footnote">{{ isNaturalGasRoute ? '亚洲天然气线路：中国主干管网及跨境接入示意 · EPSG:4326' : '基线：Comtrade · 线路：仓储分配 / 海关口岸明细 / 海关注册省份汇总 / 已审核城市溯源 · EPSG:4326' }}</div>
      </div>

      <div v-if="currentMode === '2d' && activeLegendLayers.length" class="globe-map-legend" aria-label="地图图例">
        <div class="globe-map-legend-title">当前图例</div>
        <div v-for="layer in activeLegendLayers" :key="layer.id" class="globe-map-legend-item">
          <span :class="['legend-symbol', `legend-${layer.kind}`]" :style="{ '--legend-color': layer.color }"></span>
          <span>{{ layer.id === 'weather' ? (weatherMetric === 'precipitation' ? '降水（mm）' : '温度（°C）') : layer.id === 'trade-route' && isNaturalGasRoute ? '亚洲天然气主干管网' : layer.label }}</span>
        </div>
        <div v-if="activeWeatherLegend || activeLegendLayers.some(layer => layer.kind === 'surface')" class="globe-map-legend-scale">
          <template v-if="activeWeatherLegend">
            <span>{{ formatWeatherLegend(activeWeatherLegend.min) }}</span>
            <i :style="{ background: `linear-gradient(90deg, ${activeWeatherLegend.colors.join(', ')})` }"></i>
            <span>{{ formatWeatherLegend(activeWeatherLegend.max) }}</span>
          </template>
          <template v-else>
            <span>低</span><i></i><span>高</span>
          </template>
        </div>
        <div v-if="activeLegendLayers.some(layer => ['point', 'surface'].includes(layer.kind))" class="globe-map-legend-note">
          点径按当前图层真实值缩放 · 点击节点查看来源
        </div>
      </div>
    </Teleport>

    <NewsSourceDrawer :open="newsSourceDrawerOpen" @close="newsSourceDrawerOpen = false" />
      <NewsFeedDrawer
      :open="newsFeedOpen"
      :items="newsItems"
      :loading="newsLoading"
      :days="newsDays"
      :article-count="newsArticleCount"
      :cluster-count="newsClusterCount"
      :located-count="newsLocatedCount"
      :status="newsStatus"
      :warnings="newsWarnings"
      :provider-runs="newsProviderRuns"
      :word-cloud="newsWordCloud"
      :peek="newsFeedPeek"
      @close="newsFeedOpen = false"
      @expand="newsFeedOpen = true"
      @configure="openNewsSourceDrawer"
      @layout="handleNewsFeedLayout"
      @select="selectNewsItem"
      @refresh="refreshLayers"
    />

  </div>
</template>

<script setup>
import 'cesium/Build/Cesium/Widgets/widgets.css'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useDashboardFilters } from '../state/dashboardFilters.js'
import { findWorldCountryAt, loadChinaProvinceGeoJSON, loadWorldGeoJSON } from '../utils/worldMap.js'
import {
  createMapLayerRegistry,
  getPickedClusterMeta,
  getPickedEntityMeta,
  INDUSTRY_LOCATION_LAYER_IDS,
  industryLocationGroupForLayer,
  isIndustryLocationLayer,
  MAP_LAYER_CATALOG,
} from '../map/layerRegistry.js'
import { clearMapLayerCache, fetchMapLayerCatalog, fetchNewsProviderCatalog, fetchNewsSourceCatalog, requestNewsRefresh } from '../map/mapApi.js'
import NewsFeedDrawer from './NewsFeedDrawer.vue'
import NewsSourceDrawer from './NewsSourceDrawer.vue'
import { useNewsSources } from '../state/newsSources.js'

const MAX_ACTIVE_BUSINESS_LAYERS = 4
const DEFAULT_2D_RISK_YEAR = 2026
const ADMINISTRATIVE_BOUNDARY_ENTITY_TYPES = new Set(['country', 'province'])
const ROUTE_DISPLAY_OPTIONS = Object.freeze([
  { id: 'partial', label: '部分飞线' },
  { id: 'full', label: '全量飞线' },
])
const MAP_SCOPE_LABELS = Object.freeze({
  '': '全球',
  global: '全球',
  US: '美国',
  China: '中国',
  'crop-region': '作物代表区',
})

const globeRef = ref(null)
const loading = ref(true)
const errorMessage = ref('')
const currentMode = ref('3d')
const activeEntity = ref(null)
const hoverEntity = ref(null)
const hoverPopupPosition = ref({ left: 12, top: 120 })
const layerStats = ref(MAP_LAYER_CATALOG.map(layer => ({ ...layer, visible: layer.defaultVisible, count: 0 })))
const layerDataMeta = ref({})
const layerActionMessage = ref('')
const routeDisplayMode = ref('partial')
// Keep one stable route measure across projections. The backend still returns
// paired physical quantities for route hover details, but the data-layer dock
// no longer exposes a measure toggle.
const ROUTE_MEASURE = 'value'
const weatherMetric = ref('temperature')
const layerPanelOpen = ref(false)
const routeCommodity = ref('')
const routeCommodityInitialized = ref(false)
const newsSourceDrawerOpen = ref(false)
const newsFeedOpen = ref(false)
const newsItems = ref([])
const newsLoading = ref(false)
const emit = defineEmits(['mode-change', 'news-layout', 'ready', 'country-select'])
const { filters, commodityOptions } = useDashboardFilters()
const {
  newsDays,
  enabledProviderIds: newsProviderIds,
  enabledFeeds: newsFeeds,
  paidTrigger: newsPaidTrigger,
  configSignature: newsSourceConfigSignature,
  mergeCatalog: mergeNewsSourceCatalog,
  mergeProviderCatalog: mergeNewsProviderCatalog,
} = useNewsSources()

const AUTO_ROTATE_SPEED = 0.05
const AUTO_ROTATE_RESUME_DELAY = 1500
const INITIAL_GLOBE_CAMERA_HEIGHT = 22000000
const MAP_MORPH_DURATION_SECONDS = 0.8
const MAP_CAMERA_SETTLE_DURATION_SECONDS = 0.28
const MAP_MORPH_FALLBACK_MS = MAP_MORPH_DURATION_SECONDS * 1000 + 180
const INDUSTRY_OVERVIEW_LIMIT = 600
const INDUSTRY_VIEWPORT_LIMIT = 800
const INDUSTRY_VIEWPORT_DEBOUNCE_MS = 280
// Let the deployed backend fetch/cache the imagery near its faster network
// path.  The local Vite proxy forwards /api/map to the same endpoint in dev.
const SATELLITE_IMAGERY_URL = '/api/map/imagery/{z}/{y}/{x}'

let Cesium = null
let cesiumModulePromise = null

function loadCesium() {
  if (!cesiumModulePromise) {
    cesiumModulePromise = import('cesium').then((module) => {
      Cesium = module
      return module
    })
  }
  return cesiumModulePromise
}

let viewer = null
let layerRegistry = null
let screenHandler = null
let cameraMoveEndHandler = null
let cameraChangedHandler = null
let worldCountryGeoJson = null
let resizeObserver = null
// Resizing Cesium on every sheet pointermove blocks the same main thread that
// receives the drag. The CSS viewport can follow immediately; defer the
// renderer resize until the pointer is released and the final height settles.
let newsSheetDragging = false
let newsSheetResizeFrame = null
let naturalGasViewFitKey = ''
let hoverClearTimer = null
let hoverLayoutToken = 0
let hoverAnchorPosition = null
const HOVER_POPUP_GAP = 8
let layerRequest = 0
let layerRefreshTimer = null
let layerRefreshIdleId = null
let layerRefreshScheduleToken = 0
let scopedLayerRefreshTimer = null
let scopedLayerRefreshToken = 0
let industryViewportTimer = null
let industryViewportSequence = 0
let lastIndustryViewportKey = ''
let layerMessageTimer = null
let autoRotatePreRender = null
let autoRotateResumeTimer = null
let autoRotateLastTick = 0
let autoRotatePaused = false
let autoRotateListeners = []
let morphCompleteHandler = null
let morphFallbackTimer = null
let morphTransitionToken = 0
let morphTransitionResolve = null
let globeDestroyed = false

const hoverPopupStyle = computed(() => ({
  left: `${hoverPopupPosition.value.left}px`,
  top: `${hoverPopupPosition.value.top}px`,
}))
const teleportedHoverPopupStyle = computed(() => {
  const rect = globeRef.value?.getBoundingClientRect()
  return {
    left: `${hoverPopupPosition.value.left + (rect?.left || 0)}px`,
    top: `${hoverPopupPosition.value.top + (rect?.top || 0)}px`,
  }
})
const displayedEntity = computed(() => activeEntity.value || hoverEntity.value)
const mapScopeLabel = computed(() => MAP_SCOPE_LABELS[String(filters.scope || '')] || '全球')
const mapProjectionLabel = computed(() => currentMode.value === '3d' ? '3D 地球' : '2D 地图')
const routeCommodityLabel = computed(() => commodityOptions.value.find(option => option.value === routeCommodity.value)?.label || routeCommodity.value || '综合物资')
const isNaturalGasRoute = computed(() => {
  const selectedCommodity = currentMode.value === '2d' ? routeCommodity.value : filters.commodity
  const token = String(selectedCommodity || '').trim().toLowerCase()
  return token === 'natural_gas' || selectedCommodity === '天然气'
})

const visibleLayerCount = computed(() => selectableLayers.value.filter(layer => layer.visible && layer.role !== 'auxiliary' && layer.role !== 'information').length)
const selectableLayers = computed(() => layerStats.value.filter(layer => (
  layer.id !== 'base' && layer.id !== 'weather' && (!layer.modes || layer.modes.includes(currentMode.value))
)))
const activeDataLayers = computed(() => selectableLayers.value.filter(layer => layer.visible && layer.id !== 'base'))
const activeLegendLayers = computed(() => activeDataLayers.value.filter(layer => layer.role !== 'auxiliary'))
const activeWeatherLegend = computed(() => (
  activeDataLayers.value.some(layer => layer.id === 'weather')
    ? layerDataMeta.value.weather?.legend || null
    : null
))
const newsMeta = computed(() => layerDataMeta.value['news-event'] || {})
const newsArticleCount = computed(() => Number(newsMeta.value.totalCount ?? newsItems.value.reduce((sum, item) => sum + Number(item?.articleCount || 1), 0)))
const newsClusterCount = computed(() => Number(newsMeta.value.clusterCount ?? newsMeta.value.count ?? newsItems.value.length))
const newsLocatedCount = computed(() => Number(newsMeta.value.locatedCount ?? newsItems.value.reduce((sum, item) => sum + (Number.isFinite(Number(item?.lon ?? item?.longitude)) && Number.isFinite(Number(item?.lat ?? item?.latitude)) ? Number(item?.articleCount || 1) : 0), 0)))
const newsStatus = computed(() => newsMeta.value.status || (newsLoading.value ? 'loading' : 'empty'))
const newsWarnings = computed(() => (newsMeta.value.warnings || []).map(item => typeof item === 'string' ? item : item?.message).filter(Boolean))
const newsProviderRuns = computed(() => newsMeta.value.providerRuns || newsMeta.value.providerState?.runs || [])
const newsWordCloud = computed(() => newsMeta.value.wordCloud || { status: 'empty', documentCount: 0, terms: [] })
// The bottom news sheet belongs to the 2D page, not to the news-point layer.
// The layer switch only controls Cesium markers; the sheet remains resident
// in peek mode until the user expands it, even when those markers are hidden.
const newsFeedPeek = computed(() => currentMode.value === '2d' && !newsFeedOpen.value)
function formatWeatherLegend(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '暂无'
  return `${Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} ${weatherMetric.value === 'precipitation' ? 'mm' : '°C'}`
}
const dataStatusLabel = computed(() => {
  const visibleIds = new Set(activeDataLayers.value.map(layer => layer.id))
  const missingMetadata = [...visibleIds].some(layerId => !layerDataMeta.value[layerId])
  if (missingMetadata) return '正在读取'
  if ([...visibleIds].some(layerId => layerId === 'news-event' && layerDataMeta.value[layerId]?.status === 'unavailable')) return '资讯服务不可用'
  if ([...visibleIds].some(layerId => layerId === 'news-event' && layerDataMeta.value[layerId]?.status === 'degraded')) return '资讯部分降级'
  if ([...visibleIds].some(layerId => layerId === 'news-event' && layerDataMeta.value[layerId]?.status === 'cached')) return '资讯使用缓存'
  if ([...visibleIds].some(layerId => layerId === 'news-event' && layerDataMeta.value[layerId]?.status === 'empty')) return '暂无资讯'
  if ([...visibleIds].some(layerId => layerDataMeta.value[layerId]?.status === 'unavailable')) return '数据库不可用'
  if ([...visibleIds].some(layerId => layerDataMeta.value[layerId]?.status === 'empty')) return '暂无真实数据'
  if ([...visibleIds].some(layerId => layerDataMeta.value[layerId]?.dataMode === 'local-snapshot')) return '本机验证快照'
  if ([...visibleIds].some(layerId => Array.isArray(layerDataMeta.value[layerId]?.warnings) && layerDataMeta.value[layerId].warnings.length)) return '有数据提示'
  return '数据正常'
})
const dataStatusTone = computed(() => dataStatusLabel.value === '数据正常' ? 'good' : dataStatusLabel.value === '正在读取' ? 'loading' : 'warn')
const routeDataNotice = computed(() => {
  const routeVisible = layerStats.value.find(layer => layer.id === 'trade-route')?.visible
  if (!routeVisible && !isNaturalGasRoute.value) return ''
  const meta = layerDataMeta.value['trade-route']
  if (meta?.representation === 'pipeline_network') {
    const count = Number(meta.pipelineStats?.pipelineCount ?? meta.count ?? 0)
    const crossBorderCount = Number(meta.pipelineStats?.crossBorderPipelineCount ?? 0)
    const foreignCountries = Array.isArray(meta.pipelineStats?.foreignCountries)
      ? meta.pipelineStats.foreignCountries.filter(Boolean)
      : []
    const asOf = meta.asOf || meta.pipelineStats?.asOf
    const dateLabel = asOf ? `（资料截至 ${String(asOf).slice(0, 10)}）` : ''
    const crossBorderLabel = crossBorderCount > 0
      ? `，含 ${crossBorderCount} 条跨境接入${foreignCountries.length ? `（${foreignCountries.join('、')}）` : ''}`
      : ''
    return `天然气已切换为中国及亚洲跨境接入的已投运主干管网示意，共 ${count} 条线路${crossBorderLabel}${dateLabel}；线路为公开资料整理的主干管网示意，方向动画不代表实时输气状态或流量。`
  }
  if (isNaturalGasRoute.value) {
    return '天然气已切换为中国及亚洲跨境接入的已投运主干管网示意；线路为公开资料整理的主干管网示意，方向动画不代表实时输气状态或流量。'
  }
  const stats = meta?.mappingStats
  if (!meta || !stats) return ''
  if (stats.measureFallback) {
    const requestedLabel = stats.requestedMeasure === 'value' ? '贸易金额' : stats.requestedMeasure || '当前口径'
    const actualLabel = stats.measure === 'quantity' ? '实物数量' : stats.measure === 'value' ? '贸易金额' : stats.measure || '可用口径'
    return `本机离线快照未包含${requestedLabel}飞线，当前显示${actualLabel}飞线`
  }
  const measureLabel = stats.measure === 'value' ? '贸易金额' : '实物数量'
  const reasonMessages = {
    no_trade_records: `当前商品和年份没有可用的贸易记录（${measureLabel}）`,
    no_trade_records_for_measure: `当前商品和年份没有可用的${measureLabel}记录`,
    no_valid_trade_endpoints: '贸易记录缺少可解析的境外端点，未绘制',
    allocation_empty: '尚未导入贸易—仓储分配，飞线暂不绘制',
    location_provenance_empty: '尚未导入贸易—仓储或城市/口岸关联，飞线暂不绘制',
    warehouse_master_empty: '分配引用的仓库主数据不可用，飞线暂不绘制',
    location_master_empty: '分配引用的 UN/LOCODE 城市/口岸主数据不可用，飞线暂不绘制',
    no_valid_allocations: '没有通过校验的仓储或城市/口岸分配，飞线暂不绘制',
    no_customs_port_facts: '尚未导入已审核的海关口岸明细，飞线暂不绘制',
    customs_port_unresolved: '海关口岸代码未解析或坐标无效，飞线暂不绘制',
    port_batch_pending_review: '海关口岸导入批次待审核，审核后才会绘制飞线',
    customs_province_unresolved: '海关注册地省份无法解析，飞线暂不绘制',
    natural_gas_aggregate_no_country: '天然气国家级进出口记录缺少可解析的国家位置',
    natural_gas_aggregate_no_matching_country: '当前国家筛选下没有可用的天然气国家级进出口记录',
  }
  const recordCount = Number(stats.unmappedRecordCount || 0)
  const amount = Number(stats.unmappedAmount ?? (stats.measure === 'value' ? stats.unmappedValue : stats.unmappedQuantity))
  const formattedAmount = stats.unit === 'mixed'
    ? '，不同单位已分别统计'
    : Number.isFinite(amount) && amount > 0
      ? `，未映射 ${amount.toLocaleString('zh-CN')} ${stats.unit || ''}`.trim()
      : ''
  if (stats.routeSource === 'natural_gas_aggregate') {
    const sourceNames = Array.isArray(stats.aggregateSources) && stats.aggregateSources.length
      ? `（来源：${stats.aggregateSources.join('、')}）`
      : ''
    if (meta.status === 'empty') {
      return `${reasonMessages[stats.reasonCode] || '当前没有可用的天然气国家级进出口记录'}；天然气管道运算无法统计详细位置${sourceNames}`
    }
    return `天然气已直接按国家级进出口总量渲染；天然气管道运算无法统计详细位置，飞线仅为国家级流向示意${sourceNames}`
  }
  if (meta.status === 'empty' && reasonMessages[stats.reasonCode]) {
    return `${reasonMessages[stats.reasonCode]}${recordCount ? `（${recordCount} 条记录${formattedAmount}）` : ''}`
  }
  const sourceLabel = stats.routeSource === 'customs_port' ? '海关口岸明细' : stats.routeSource === 'customs_province' ? '海关注册省份汇总' : stats.routeSource === 'warehouse' ? '仓储分配' : stats.routeSource === 'city-provenance' ? '城市/口岸溯源' : stats.routeSource === 'natural_gas_aggregate' ? '天然气国家级流向示意' : ''
  const sourcePeriods = Array.isArray(stats.customsProvinceSourcePeriods) ? stats.customsProvinceSourcePeriods.filter(Boolean) : []
  const sourcePeriodDetail = sourcePeriods.length === 1
    ? `（原始数据期 ${sourcePeriods[0]}）`
    : sourcePeriods.length > 1
      ? `（原始数据期 ${sourcePeriods.length} 个）`
      : ''
  const allPeriodNotice = stats.sourcePeriodScope === 'all'
    ? `，CSV省份线路跨全部时段可见${sourcePeriodDetail}`
    : ''
  const coverage = Number.isFinite(Number(stats.coverageRatio)) && Number(stats.coverageRatio) > 0
    && stats.sourcePeriodScope !== 'all'
    ? `，${sourceLabel || '线路'}覆盖 ${(Number(stats.coverageRatio) * 100).toFixed(1)}%`
    : ''
  if (!recordCount) return sourceLabel ? `当前线路来源：${sourceLabel}${allPeriodNotice}${coverage}` : allPeriodNotice.replace(/^，/, '')
  return `有 ${recordCount} 条贸易记录未关联可用线路节点，未绘制${formattedAmount}${allPeriodNotice}${coverage}`
})
const routeMappingNotice = computed(() => {
  return routeDataNotice.value
})
const globeSummary = computed(() => {
  const visible = activeDataLayers.value
  const records = visible.reduce((sum, layer) => sum + Number(
    layer.id === 'news-event' || isIndustryLocationLayer(layer.id)
      ? (layerDataMeta.value[layer.id]?.totalCount || 0)
      : (layerDataMeta.value[layer.id]?.count || 0),
  ), 0)
  const latest = visible.map(layer => layerDataMeta.value[layer.id]?.updatedAt).filter(Boolean).sort().at(-1)
  const summaryCommodity = currentMode.value === '2d' ? routeCommodity.value : filters.commodity
  return {
    title: currentMode.value === '2d'
      ? (isNaturalGasRoute.value ? '二维天然气主干管网态势' : '二维物资飞线态势')
      : filters.time === 'all' ? `总览 · ${mapScopeLabel.value}物资态势` : `${filters.time} ${mapScopeLabel.value}物资态势`,
    commodityLabel: { all: '综合物资', crude_oil: '原油', soybean: '大豆', corn: '玉米', iron_ore: '铁矿石', natural_gas: '天然气' }[summaryCommodity] || summaryCommodity,
    metrics: [{ label: '真实记录', value: `${records} 条` }, { label: '更新至', value: latest ? String(latest).slice(0, 10) : '暂无' }],
  }
})

function getGlobeBounds() {
  if (!globeRef.value) return null
  const target = viewer?.canvas || globeRef.value
  const rect = target.getBoundingClientRect()
  if (!rect.width || !rect.height) return null
  return {
    centerX: rect.left + rect.width / 2,
    centerY: rect.top + rect.height / 2,
    radius: Math.max(72, Math.min(rect.width, rect.height) * (currentMode.value === '3d' ? 0.37 : 0.34)),
  }
}

function resizeGlobeRenderer({ force = false } = {}) {
  if (newsSheetDragging && !force) return getGlobeBounds()
  viewer?.resize?.()
  syncPerspectiveFrustumAspect()
  viewer?.scene?.requestRender?.()
  return getGlobeBounds()
}

function scheduleNewsSheetResize() {
  if (newsSheetResizeFrame !== null) {
    window.cancelAnimationFrame?.(newsSheetResizeFrame)
    window.clearTimeout(newsSheetResizeFrame)
    newsSheetResizeFrame = null
  }
  const resize = () => {
    newsSheetResizeFrame = null
    if (newsSheetDragging) return
    resizeGlobeRenderer({ force: true })
  }
  if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
    newsSheetResizeFrame = window.requestAnimationFrame(resize)
  } else if (typeof window !== 'undefined') {
    newsSheetResizeFrame = window.setTimeout(resize, 0)
  }
}

function fitGlobeToRadius() {
  return getGlobeBounds()
}

function syncPerspectiveFrustumAspect() {
  if (!viewer?.scene || currentMode.value !== '3d') return
  const frustum = viewer.camera?.frustum
  const width = viewer.scene.drawingBufferWidth || viewer.canvas?.clientWidth
  const height = viewer.scene.drawingBufferHeight || viewer.canvas?.clientHeight
  if (!frustum || !Number.isFinite(width) || !Number.isFinite(height) || height <= 0) return
  if ('aspectRatio' in frustum) frustum.aspectRatio = width / height
}

function setInitial3DCamera(height = INITIAL_GLOBE_CAMERA_HEIGHT) {
  if (!viewer?.camera || !Cesium) return
  viewer.camera.cancelFlight?.()
  // Cesium's 2D controller can leave a projection-local camera transform
  // behind after morphing. Reset it to the world frame before applying the
  // perspective view, otherwise the returned globe can show a skewed black
  // ellipse around the ellipsoid even when its altitude is correct.
  viewer.camera.lookAtTransform?.(Cesium.Matrix4.IDENTITY)
  viewer.camera.setView({
    destination: Cesium.Cartesian3.fromDegrees(105, 26, height),
    orientation: {
      heading: 0,
      // Keep the 3D globe upright after Cesium converts the 2D map camera
      // back into a perspective camera. A 2D camera carries a different
      // frustum and can otherwise leave a small, oblique globe on return.
      pitch: Cesium.Math.toRadians(-90),
      roll: 0,
    },
  })
}

function readCameraCenter() {
  try {
    const cartographic = viewer?.camera?.positionCartographic
    const longitude = Number(cartographic?.longitude)
    const latitude = Number(cartographic?.latitude)
    return Number.isFinite(longitude) && Number.isFinite(latitude)
      ? { longitude, latitude }
      : null
  } catch {
    return null
  }
}

function readIndustryViewport() {
  if (!viewer?.camera || currentMode.value !== '2d' || !Cesium) return null
  try {
    const rectangle = viewer.camera.computeViewRectangle?.(viewer.scene?.globe?.ellipsoid || Cesium.Ellipsoid.WGS84)
    if (!rectangle) {
      return null
    }
    const west = Cesium.Math.toDegrees(rectangle.west)
    const east = Cesium.Math.toDegrees(rectangle.east)
    const south = Math.max(-90, Cesium.Math.toDegrees(rectangle.south))
    const north = Math.min(90, Cesium.Math.toDegrees(rectangle.north))
    let width = east - west
    if (width < 0) width += 360
    const height = north - south
    // The sampler intentionally has one non-wrapping bbox contract. Keep the
    // overview when the camera sees almost the entire world or crosses the
    // antimeridian instead of requesting a misleading narrow rectangle. Cesium
    // can report a wrapped rectangle as west=143°, east=-143°; after adding
    // 360° that view ends beyond +180°, so clamping it would silently discard
    // the Pacific half and replace the global snapshot with a false partial.
    if (
      !Number.isFinite(width)
      || !Number.isFinite(height)
      || width > 300
      || height > 160
      || north <= south
    ) {
      return null
    }
    const normalizedWest = Math.max(-180, Math.min(180, west))
    if (normalizedWest + width > 180.00001) {
      return null
    }
    const normalizedEast = Math.min(180, normalizedWest + width)
    if (normalizedEast <= normalizedWest) return null
    const zoom = Math.max(0, Math.min(18, Math.log2(360 / Math.max(width, 0.25))))
    const bbox = [normalizedWest, south, normalizedEast, north]
      .map(value => Number(value.toFixed(5)))
      .join(',')
    return { bbox, zoom, west: normalizedWest, east: normalizedEast, south, north }
  } catch {
    return null
  }
}

function invalidateIndustryViewportSampling() {
  industryViewportSequence += 1
  if (industryViewportTimer !== null) {
    window.clearTimeout(industryViewportTimer)
    industryViewportTimer = null
  }
  lastIndustryViewportKey = ''
}

function scheduleIndustryViewportRefresh() {
  if (currentMode.value !== '2d' || !layerRegistry || !viewer) return
  const layerIds = INDUSTRY_LOCATION_LAYER_IDS.filter(layerId => {
    const layer = layerStats.value.find(item => item.id === layerId)
    return !layer || layer.visible !== false
  })
  if (!layerIds.length) return
  if (industryViewportTimer !== null) window.clearTimeout(industryViewportTimer)
  const sequence = ++industryViewportSequence
  industryViewportTimer = window.setTimeout(async () => {
    industryViewportTimer = null
    if (sequence !== industryViewportSequence || currentMode.value !== '2d' || globeDestroyed) return
    const viewport = readIndustryViewport()
    if (!viewport) return
    const key = `${viewport.bbox}|${viewport.zoom.toFixed(2)}`
    if (key === lastIndustryViewportKey) return
    lastIndustryViewportKey = key
    const results = await Promise.all(layerIds.map(layerId => layerRegistry.refreshLayer(layerId, currentMapFilters({
      bbox: viewport.bbox,
      industryLocationGroup: industryLocationGroupForLayer(layerId),
      industrySampling: 'viewport',
      industryLimit: INDUSTRY_VIEWPORT_LIMIT,
      industryZoom: viewport.zoom,
    }))))
    if (sequence !== industryViewportSequence || currentMode.value !== '2d' || globeDestroyed) return
    if (!results.some(Boolean)) lastIndustryViewportKey = ''
    layerStats.value = layerRegistry.getCatalog()
  }, INDUSTRY_VIEWPORT_DEBOUNCE_MS)
}

function industryClusterRepresentative(cluster) {
  const representatives = Array.isArray(cluster?.representatives) ? cluster.representatives : []
  return representatives[0] || null
}

function industryLayerLabel(layerId) {
  return layerId === 'port-location' ? '港口地点' : layerId === 'mineral-location' ? '矿产地点' : '矿产/港口地点'
}

function industryClusterIsSingleLocation(cluster) {
  const coordinates = new Set((cluster?.representatives || []).map(item => {
    const lon = Number(item?.lon ?? item?.longitude)
    const lat = Number(item?.lat ?? item?.latitude)
    return Number.isFinite(lon) && Number.isFinite(lat) ? `${lon.toFixed(6)}:${lat.toFixed(6)}` : ''
  }).filter(Boolean))
  return coordinates.size <= 1
}

function handleIndustryClusterClick(cluster) {
  const representative = industryClusterRepresentative(cluster)
  if (!representative || !viewer || !Cesium) return
  if (industryClusterIsSingleLocation(cluster)) {
    clearHoverPreview()
    activeEntity.value = buildEntityInsight({
      ...representative,
      entityType: 'industry-location',
      representedCount: Number(cluster.representedCount || representative.representedCount || 1),
      sourceRecordCount: Number(cluster.representedCount || representative.sourceRecordCount || 1),
      sourceRecordIds: cluster.sourceRecordIds?.length ? cluster.sourceRecordIds : representative.sourceRecordIds,
    })
    return
  }
  const position = cluster.position
  const cartographic = position ? Cesium.Cartographic.fromCartesian(position) : null
  const longitude = Number(cartographic?.longitude)
  const latitude = Number(cartographic?.latitude)
  if (!Number.isFinite(longitude) || !Number.isFinite(latitude)) return
  const currentHeight = Number(viewer.camera.positionCartographic?.height)
  const targetHeight = Math.max(180000, Math.min(
    Number.isFinite(currentHeight) ? currentHeight * 0.42 : 2500000,
    5000000,
  ))
  try {
    viewer.camera.cancelFlight?.()
    viewer.camera.flyTo({
      destination: Cesium.Cartesian3.fromRadians(longitude, latitude, targetHeight),
      duration: 0.65,
      complete: () => {
        if (currentMode.value === '2d') scheduleIndustryViewportRefresh()
      },
    })
  } catch (error) {
    console.warn('工业地点聚合缩放失败:', error)
  }
}

function fitNaturalGasPipelineNetwork(items, payload) {
  if (!viewer?.camera || !Cesium || !Array.isArray(items) || !items.length) return
  const fitKey = `${String(payload?.version || 'pipeline-network')}:${currentMode.value}`
  if (fitKey === naturalGasViewFitKey) return
  // The 3D globe keeps its current zoom level when switching projections.
  // The Asia extent is useful for the flat map, but must not zoom the globe
  // away from the user's existing view.
  if (currentMode.value !== '2d') {
    naturalGasViewFitKey = fitKey
    return
  }
  const coordinates = items.flatMap(item => (Array.isArray(item?.path) ? item.path : []))
    .map(node => {
      const source = Array.isArray(node) ? { lon: node[0], lat: node[1] } : node || {}
      const lon = Number(source.lon ?? source.longitude)
      const lat = Number(source.lat ?? source.latitude)
      return Number.isFinite(lon) && Number.isFinite(lat) ? { lon, lat } : null
    })
    .filter(Boolean)
  if (coordinates.length < 2) return
  const longitudes = coordinates.map(point => point.lon)
  const latitudes = coordinates.map(point => point.lat)
  const lonRange = Math.max(...longitudes) - Math.min(...longitudes)
  const latRange = Math.max(...latitudes) - Math.min(...latitudes)
  const lonPadding = Math.max(5, lonRange * 0.08)
  const latPadding = Math.max(4, latRange * 0.1)
  const rectangle = Cesium.Rectangle.fromDegrees(
    Math.max(-180, Math.min(...longitudes) - lonPadding),
    Math.max(-90, Math.min(...latitudes) - latPadding),
    Math.min(180, Math.max(...longitudes) + lonPadding),
    Math.min(90, Math.max(...latitudes) + latPadding),
  )
  naturalGasViewFitKey = fitKey
  try {
    viewer.camera.cancelFlight?.()
    viewer.camera.flyTo({ destination: rectangle, duration: 0.85 })
  } catch (error) {
    // A camera transition must never prevent the pipeline layer from rendering.
    naturalGasViewFitKey = ''
    console.warn('亚洲天然气管网视野调整失败:', error)
  }
}

function detachMorphCompletion() {
  if (morphCompleteHandler && viewer?.scene?.morphComplete) {
    viewer.scene.morphComplete.removeEventListener(morphCompleteHandler)
  }
  morphCompleteHandler = null
  if (morphFallbackTimer !== null) {
    window.clearTimeout(morphFallbackTimer)
    morphFallbackTimer = null
  }
}

function cancelSceneMorph() {
  morphTransitionToken += 1
  detachMorphCompletion()
  viewer?.camera?.cancelFlight?.()
  // Cesium keeps its own tween alive after our listener is detached. Complete
  // that tween before installing the next listener; otherwise the completion
  // event from the old morph could be mistaken for the new one.
  viewer?.scene?.completeMorph?.()
  const resolve = morphTransitionResolve
  morphTransitionResolve = null
  resolve?.(false)
}

function transitionSceneToMode(mode) {
  if (!viewer?.scene) return Promise.resolve(false)
  const scene = viewer.scene
  // Cesium's animated 2D -> 3D path uses a neutral world-centre camera while
  // morphing. Remember the map centre so the final perspective correction can
  // glide back to the user's location instead of snapping to a new one.
  const preservedCenter = mode === '3d' ? readCameraCenter() : null
  cancelSceneMorph()
  stopAutoRotation()
  const token = morphTransitionToken
  return new Promise((resolve) => {
    let settled = false
    let finished = false
    morphTransitionResolve = resolve
    const finish = (completed) => {
      if (finished || token !== morphTransitionToken || globeDestroyed || !viewer) return
      finished = true
      if (morphTransitionResolve === resolve) morphTransitionResolve = null
      scene.requestRender?.()
      if (completed && mode === '3d' && currentMode.value === '3d') startAutoRotation()
      resolve(completed)
    }
    const settle = (completed = true) => {
      if (settled || token !== morphTransitionToken) return
      settled = true
      detachMorphCompletion()

      // Cesium already interpolates the camera pose and frustum as part of
      // morphTo2D/morphTo3D. Do not call setView here: an instant camera reset
      // at the end of the tween is the visible “bounce” when returning to 3D.
      // The parent resizes the renderer once the surrounding CSS transition
      // has settled, so resizing during the morph cannot perturb its camera.
      if (completed && mode === '3d' && preservedCenter && viewer.camera?.flyTo) {
        try {
          viewer.camera.flyTo({
            destination: Cesium.Cartesian3.fromRadians(
              preservedCenter.longitude,
              preservedCenter.latitude,
              INITIAL_GLOBE_CAMERA_HEIGHT,
            ),
            orientation: {
              heading: 0,
              pitch: Cesium.Math.toRadians(-90),
              roll: 0,
            },
            duration: MAP_CAMERA_SETTLE_DURATION_SECONDS,
            complete: () => {
              syncPerspectiveFrustumAspect()
              finish(true)
            },
            cancel: () => finish(true),
          })
          scene.requestRender?.()
          return
        } catch (error) {
          console.warn('地图相机平滑归位失败:', error)
        }
      }
      if (mode === '3d') syncPerspectiveFrustumAspect()
      finish(completed)
    }

    if (scene.morphComplete?.addEventListener) {
      morphCompleteHandler = () => settle(true)
      scene.morphComplete.addEventListener(morphCompleteHandler)
    }
    morphFallbackTimer = window.setTimeout(() => settle(true), MAP_MORPH_FALLBACK_MS)
    try {
      if (mode === '2d') scene.morphTo2D(MAP_MORPH_DURATION_SECONDS)
      else scene.morphTo3D(MAP_MORPH_DURATION_SECONDS)
      scene.requestRender?.()
    } catch (error) {
      console.warn('地图投影切换失败:', error)
      settle(false)
    }
  })
}

function setCesiumSceneStyle() {
  if (!viewer) return
  const scene = viewer.scene
  scene.backgroundColor = Cesium.Color.fromCssColorString('#040d21')
  scene.skyBox = undefined
  if (scene.skyAtmosphere) {
    scene.skyAtmosphere.show = true
    scene.skyAtmosphere.hueShift = -0.04
    scene.skyAtmosphere.saturationShift = 0.15
    scene.skyAtmosphere.brightnessShift = -0.25
    // Per-fragment atmosphere is visually subtle on this satellite globe but
    // adds a full-screen cost on every animated frame.
    scene.skyAtmosphere.perFragmentAtmosphere = false
  }
  if (scene.fog) scene.fog.enabled = false
  if (scene.globe) {
    scene.globe.baseColor = Cesium.Color.fromCssColorString('#061935')
    scene.globe.enableLighting = false
    scene.globe.depthTestAgainstTerrain = true
    scene.globe.showGroundAtmosphere = true
  }
  if (scene.screenSpaceCameraController) scene.screenSpaceCameraController.enableCollisionDetection = false
  if (scene.postProcessStages?.fxaa) scene.postProcessStages.fxaa.enabled = true
  setScenePostProcessForMode(currentMode.value)
  viewer.resolutionScale = Math.min(window.devicePixelRatio || 1, 1.5)
}

function setScenePostProcessForMode(mode) {
  if (!viewer) return
  const scene = viewer.scene
  const isGlobe = mode !== '2d'
  // Cesium's HDR/bloom color transform is tuned for the 3D globe. In 2D it
  // can posterize satellite imagery into false colors, so keep only FXAA.
  scene.highDynamicRange = isGlobe
  if (scene.skyAtmosphere) scene.skyAtmosphere.show = isGlobe
  const bloom = scene.postProcessStages?.bloom
  if (bloom) {
    // The soft particle shader already provides the local halo. The built-in
    // full-screen bloom is redundant for the thicker routes and costs a
    // second blur pass over the satellite texture.
    bloom.enabled = false
    bloom.uniforms.glowOnly = false
    bloom.uniforms.contrast = 180
    bloom.uniforms.brightness = -0.6
    bloom.uniforms.delta = 1
    bloom.uniforms.sigma = 2
    bloom.uniforms.stepSize = 1
  }
  scene.requestRender?.()
}

function addSatelliteImagery() {
  if (!viewer) return null
  const provider = new Cesium.UrlTemplateImageryProvider({
    url: SATELLITE_IMAGERY_URL,
    credit: new Cesium.Credit('Esri, Maxar, Earthstar Geographics, and the GIS User Community'),
    maximumLevel: 19,
    enablePickFeatures: false,
  })
  const layer = viewer.imageryLayers.addImageryProvider(provider)
  // Keep the satellite texture readable beneath the cyan HUD layers and
  // transparent administrative boundaries.
  layer.alpha = 0.9
  layer.brightness = 0.72
  layer.contrast = 1.16
  layer.saturation = 0.62
  provider.errorEvent.addEventListener((error) => {
    console.warn('卫星底图瓦片加载失败:', error)
  })
  return layer
}

function createViewer() {
  stopAutoRotation()
  viewer?.destroy?.()
  viewer = new Cesium.Viewer(globeRef.value, {
    animation: false,
    baseLayer: false,
    baseLayerPicker: false,
    fullscreenButton: false,
    geocoder: false,
    homeButton: false,
    infoBox: false,
    navigationHelpButton: false,
    sceneModePicker: false,
    selectionIndicator: false,
    timeline: false,
    vrButton: false,
    skyBox: false,
    scene3DOnly: false,
    shouldAnimate: true,
    requestRenderMode: true,
    maximumRenderTimeChange: Number.POSITIVE_INFINITY,
    msaaSamples: 1,
    contextOptions: {
      webgl: {
        alpha: false,
        antialias: false,
        powerPreference: 'high-performance',
      },
    },
  })
  addSatelliteImagery()
  setCesiumSceneStyle()
  setInitial3DCamera()
  startAutoRotation()
}

function clearAutoRotateResumeTimer() {
  if (autoRotateResumeTimer) {
    window.clearTimeout(autoRotateResumeTimer)
    autoRotateResumeTimer = null
  }
}

function pauseAutoRotation() {
  autoRotatePaused = true
  clearAutoRotateResumeTimer()
}

function resumeAutoRotationSoon() {
  clearAutoRotateResumeTimer()
  autoRotateResumeTimer = window.setTimeout(() => {
    autoRotatePaused = false
    autoRotateLastTick = performance.now()
    viewer?.scene?.requestRender?.()
  }, AUTO_ROTATE_RESUME_DELAY)
}

function bindAutoRotateInteraction() {
  const canvas = viewer?.canvas
  if (!canvas) return
  const pauseEvents = ['pointerdown', 'touchstart']
  const resumeEvents = ['pointerup', 'pointercancel', 'touchend', 'mouseleave']
  const pause = () => pauseAutoRotation()
  const resume = () => resumeAutoRotationSoon()
  const wheel = () => {
    pauseAutoRotation()
    resumeAutoRotationSoon()
  }
  pauseEvents.forEach(type => canvas.addEventListener(type, pause, { passive: true }))
  canvas.addEventListener('wheel', wheel, { passive: true })
  resumeEvents.forEach(type => canvas.addEventListener(type, resume, { passive: true }))
  autoRotateListeners = [
    ...pauseEvents.map(type => [type, pause]),
    ['wheel', wheel],
    ...resumeEvents.map(type => [type, resume]),
  ]
}

function unbindAutoRotateInteraction() {
  const canvas = viewer?.canvas
  if (canvas) {
    autoRotateListeners.forEach(([type, handler]) => canvas.removeEventListener(type, handler))
  }
  autoRotateListeners = []
}

function startAutoRotation() {
  if (!viewer?.scene) return
  autoRotatePaused = false
  autoRotateLastTick = performance.now()
  autoRotatePreRender = () => {
    if (!viewer || currentMode.value !== '3d' || viewer.scene.mode !== Cesium.SceneMode.SCENE3D || autoRotatePaused) {
      autoRotateLastTick = performance.now()
      return
    }
    const now = performance.now()
    const elapsed = Math.min(Math.max((now - autoRotateLastTick) / 1000, 0), 0.05)
    autoRotateLastTick = now
    if (elapsed > 0) viewer.camera.rotate(Cesium.Cartesian3.UNIT_Z, AUTO_ROTATE_SPEED * elapsed)
    viewer.scene.requestRender()
  }
  viewer.scene.preRender.addEventListener(autoRotatePreRender)
  bindAutoRotateInteraction()
  viewer.scene.requestRender()
}

function stopAutoRotation() {
  clearAutoRotateResumeTimer()
  unbindAutoRotateInteraction()
  if (autoRotatePreRender && viewer?.scene?.preRender) {
    viewer.scene.preRender.removeEventListener(autoRotatePreRender)
  }
  autoRotatePreRender = null
  autoRotateLastTick = 0
  autoRotatePaused = true
}

function setupInteraction() {
  if (!viewer) return
  screenHandler?.destroy?.()
  if (cameraMoveEndHandler && viewer.camera?.moveEnd) {
    viewer.camera.moveEnd.removeEventListener(cameraMoveEndHandler)
  }
  if (cameraChangedHandler && viewer.camera?.changed) {
    viewer.camera.changed.removeEventListener(cameraChangedHandler)
  }
  screenHandler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas)
  screenHandler.setInputAction((movement) => {
    const picked = viewer.scene.pick(movement.position)
    const pickedCluster = getPickedClusterMeta(picked)
    if (pickedCluster?.entityType === 'industry-cluster') {
      handleIndustryClusterClick(pickedCluster)
      return
    }
    const pickedMeta = getPickedEntityMeta(picked)
    const clickedCountryMeta = !pickedMeta || pickedMeta.entityType === 'country'
      ? getCountryMetaAtScreenPosition(movement.position)
      : null
    const meta = pickedMeta || clickedCountryMeta
    if (!meta) {
      clearEntity()
      return
    }
    if (meta.entityType === 'country') {
      clearEntity()
      focusCountry(meta.name, {
        ...meta,
        lon: clickedCountryMeta?.clickLon ?? meta.lon,
        lat: clickedCountryMeta?.clickLat ?? meta.lat,
      })
      const mapSelection = currentMapFilters()
      emit('country-select', {
        countryCode: meta.countryCode || '',
        atlasName: meta.atlasName || meta.name || '',
        commodity: mapSelection.commodity || filters.commodity,
        year: mapSelection.routeCommodityOnly ? null : (mapSelection.time ?? filters.time ?? null),
      })
      return
    }
    if (isAdministrativeBoundaryEntity(meta)) return
    const insight = buildEntityInsight(meta)
    if (!insight) return
    clearHoverPreview()
    activeEntity.value = insight
    layerRegistry?.setHighlightedRoute?.(['route', 'pipeline'].includes(meta.entityType) ? meta.id : null)
  }, Cesium.ScreenSpaceEventType.LEFT_CLICK)
  screenHandler.setInputAction((movement) => {
    const picked = viewer.scene.pick(movement.endPosition)
      const cluster = getPickedClusterMeta(picked)
      const meta = cluster?.entityType === 'industry-cluster'
        ? {
          ...(industryClusterRepresentative(cluster) || {}),
          entityType: 'industry-location',
          name: `${industryLayerLabel(cluster.layerId || industryClusterRepresentative(cluster)?.layerId)}聚合点`,
          subtitle: `${industryLayerLabel(cluster.layerId || industryClusterRepresentative(cluster)?.layerId)}聚合点`,
          representedCount: cluster.representedCount,
          sourceRecordCount: cluster.representedCount,
          sourceRecordIds: cluster.sourceRecordIds,
        }
      : getPickedEntityMeta(picked)
    if (!meta || activeEntity.value) {
      scheduleHoverClose()
      return
    }
    if (isAdministrativeBoundaryEntity(meta)) {
      clearHoverPreview()
      return
    }
    cancelHoverClose()
    const insight = buildEntityInsight(meta)
    if (!insight) {
      scheduleHoverClose()
      return
    }
    hoverAnchorPosition = { x: movement.endPosition.x, y: movement.endPosition.y }
    updateHoverPopupPosition(hoverAnchorPosition)
    hoverEntity.value = insight
    layerRegistry?.setHighlightedRoute?.(['route', 'pipeline'].includes(meta.entityType) ? meta.id : null)
    const layoutToken = ++hoverLayoutToken
    void nextTick(() => {
      if (layoutToken !== hoverLayoutToken || activeEntity.value || hoverEntity.value !== insight || !hoverAnchorPosition) return
      const card = document.querySelector('.globe-hover-entity-card')
      updateHoverPopupPosition(hoverAnchorPosition, card?.getBoundingClientRect().height)
    })
  }, Cesium.ScreenSpaceEventType.MOUSE_MOVE)
  cameraMoveEndHandler = () => {
    if (currentMode.value === '2d') scheduleIndustryViewportRefresh()
  }
  // Some Cesium 2D controller paths (notably wheel zoom near the edge of the
  // orthographic map) emit `changed` without a matching `moveEnd`. The same
  // debounced, sequence-guarded scheduler makes this a safe compatibility
  // fallback rather than a second request per movement.
  cameraChangedHandler = () => {
    if (currentMode.value === '2d') scheduleIndustryViewportRefresh()
  }
  viewer.camera?.moveEnd?.addEventListener?.(cameraMoveEndHandler)
  viewer.camera?.changed?.addEventListener?.(cameraChangedHandler)
}

function updateHoverPopupPosition(screenPosition, measuredHeight) {
  if (!globeRef.value || !screenPosition) return
  const rect = globeRef.value.getBoundingClientRect()
  const popupWidth = Math.min(300, Math.max(0, rect.width - 16))
  const popupHeight = Number.isFinite(Number(measuredHeight)) ? Number(measuredHeight) : 190
  const legendReserve = currentMode.value === '2d' && activeLegendLayers.value.length
    ? (window.matchMedia('(max-width: 900px)').matches ? 144 : 110)
    : 0
  const legendRect = currentMode.value === '2d' ? document.querySelector('.globe-map-legend')?.getBoundingClientRect() : null
  const legendBottom = legendRect ? legendRect.top - rect.top - 16 : null
  const usableBottom = Math.max(8, Math.min(rect.height - 8, legendBottom ?? (rect.height - legendReserve)))
  const usableTop = Math.max(8, -rect.top + 8)
  const pointerX = screenPosition.x
  const pointerY = screenPosition.y
  const viewportRight = Math.max(8, rect.width - popupWidth - 8)
  const viewportBottom = Math.max(usableTop, usableBottom - popupHeight - 8)
  // Keep the card attached to the pointer. Prefer the right side and align
  // its vertical centre with the pointer so a tall card does not look as if
  // it has drifted far above or below the hovered feature.
  const rightLeft = pointerX + HOVER_POPUP_GAP
  const leftLeft = pointerX - popupWidth - HOVER_POPUP_GAP
  const rightFits = rightLeft <= viewportRight
  const left = rightFits ? rightLeft : leftLeft
  const centeredTop = pointerY - popupHeight / 2
  const top = Math.max(usableTop, Math.min(centeredTop, viewportBottom))
  hoverPopupPosition.value = {
    left: Math.max(8, Math.min(left, viewportRight)),
    top: Math.max(usableTop, Math.min(top, viewportBottom)),
  }
}

function cancelHoverClose() {
  if (hoverClearTimer) {
    window.clearTimeout(hoverClearTimer)
    hoverClearTimer = null
  }
}

function scheduleHoverClose() {
  cancelHoverClose()
  hoverLayoutToken += 1
  hoverClearTimer = window.setTimeout(() => {
    hoverClearTimer = null
    hoverEntity.value = null
    hoverAnchorPosition = null
  }, 900)
}

function clearHoverPreview() {
  cancelHoverClose()
  hoverLayoutToken += 1
  hoverEntity.value = null
  hoverAnchorPosition = null
  layerRegistry?.setHighlightedRoute?.(
    ['route', 'pipeline'].includes(activeEntity.value?.entityType) ? activeEntity.value.id : null,
  )
}

function clearEntity() {
  activeEntity.value = null
  clearHoverPreview()
}

function toggleLayerPanel() {
  layerPanelOpen.value = !layerPanelOpen.value
}

function showLayerActionMessage(message) {
  layerActionMessage.value = message
  if (layerMessageTimer) window.clearTimeout(layerMessageTimer)
  layerMessageTimer = window.setTimeout(() => {
    layerActionMessage.value = ''
    layerMessageTimer = null
  }, 2600)
}

function setRouteCommodity(value) {
  const normalized = String(value || '')
  if (!commodityOptions.value.some(option => option.value === normalized)) return
  if (routeCommodity.value === normalized) return
  routeCommodity.value = normalized
  routeCommodityInitialized.value = true
  clearEntity()
  if (currentMode.value === '2d') {
    showLayerActionMessage(isNaturalGasRoute.value
      ? '已切换为中国及亚洲跨境接入的天然气主干管网'
      : `已切换飞线物资：${routeCommodityLabel.value}`)
  }
}

function openNewsSourceDrawer() {
  newsSourceDrawerOpen.value = true
}

function handleNewsFeedLayout(layout) {
  const height = Math.max(0, Number(layout?.height) || 0)
  const wasDragging = newsSheetDragging
  newsSheetDragging = Boolean(layout?.dragging)
  if (wasDragging && !newsSheetDragging) scheduleNewsSheetResize()
  emit('news-layout', {
    mode: currentMode.value,
    visible: currentMode.value === '2d' && height > 0,
    height: currentMode.value === '2d' ? height : 0,
    // Preserve the drawer's live drag state so App can temporarily disable
    // its bottom transition and keep the map edge under the pointer. Without
    // forwarding this flag, the map would ease behind the sheet while it is
    // being dragged and only catch up after release.
    dragging: Boolean(layout?.dragging),
  })
}

function ensureRouteCommodity() {
  if (routeCommodityInitialized.value) return
  const fallback = commodityOptions.value.find(option => option.value === filters.commodity)?.value
    || commodityOptions.value[0]?.value
    || 'corn'
  routeCommodity.value = fallback
  routeCommodityInitialized.value = true
}

function currentMapFilters(overrides = {}) {
  // "全球" and "作物代表区" are view scopes, not country codes. Only send
  // an explicit country restriction when the user selected one; otherwise
  // the database-backed layer can return every coordinate-bearing record.
  const scope = String(filters.scope || '')
  const country = ['US', 'China'].includes(scope) ? scope : undefined
  const isFlatMap = currentMode.value === '2d'
  if (isFlatMap) ensureRouteCommodity()
  return {
    // 2D controls are deliberately local to the trade-route layer. The
    // API client uses routeCommodityOnly to omit this material from every
    // other layer request, and undefined values clear the registry's
    // previous 3D filter envelope when projections are switched.
    commodity: isFlatMap ? routeCommodity.value : filters.commodity,
    routeCommodityOnly: isFlatMap,
    time: isFlatMap ? undefined : filters.time,
    period: isFlatMap ? undefined : filters.period,
    // 2D disaster points use a stable current operational window. This is
    // deliberately separate from the local trade-route commodity selector.
    riskYear: isFlatMap ? DEFAULT_2D_RISK_YEAR : undefined,
    country: isFlatMap ? undefined : country,
    province: undefined,
    bbox: undefined,
    riskLevel: undefined,
    measure: ROUTE_MEASURE,
    includeRouteMetrics: isFlatMap,
    weatherMetric: weatherMetric.value,
    // Industrial locations use a stratified global overview. The 2D camera
    // replaces this envelope with a viewport sample after moveEnd; 3D keeps
    // the overview stable while the globe rotates.
    industryTopPercent: false,
    industrySampling: 'overview',
    industryLimit: INDUSTRY_OVERVIEW_LIMIT,
    industryZoom: undefined,
    newsDays: newsDays.value,
    newsLimit: 120,
    newsProviderIds: [...newsProviderIds.value],
    newsFeeds: newsFeeds.value.map(feed => ({
      id: feed.id,
      url: feed.url,
      name: feed.name,
      sourceType: feed.sourceType,
      platform: feed.platform,
      mediaCapabilities: feed.mediaCapabilities,
      keywords: feed.keywords,
      commodities: feed.commodities,
    })),
    newsPaidTrigger: newsPaidTrigger.value,
    ...overrides,
  }
}

function entityTypeLabel(type) {
  return {
    route: '航线详情',
    pipeline: '天然气管道详情',
    'pipeline-node': '天然气管网枢纽',
    node: '节点详情',
    warehouse: '仓储节点',
    city: '城市溯源节点',
    port: '口岸溯源节点',
    country: '国家概览',
    province: '省级区域',
    risk: '风险事件',
    weather: '气象信息',
    'industry-location': '矿产/港口地点',
    'news-event': '资讯事件',
  }[type] || '态势详情'
}

function isAdministrativeBoundaryEntity(meta) {
  if (!meta) return false
  if (ADMINISTRATIVE_BOUNDARY_ENTITY_TYPES.has(String(meta.entityType || '').toLowerCase())) return true
  return /行政边界/.test([meta.metric, meta.source, meta.subtitle].filter(Boolean).join(' '))
}

function buildEntityInsight(entity) {
  if (!entity) return null
  if (entity.entityType === 'news-event') {
    const location = entity.regionName ? `已定位 · ${entity.regionName}` : '未识别到地图位置'
    const articleCount = Math.max(1, Number(entity.articleCount || entity.clusterSize || 1))
    const sourceNames = Array.isArray(entity.sourceNames) && entity.sourceNames.length
      ? entity.sourceNames
      : [entity.source || '公开来源']
    const providerIds = Array.isArray(entity.providerIds) && entity.providerIds.length
      ? entity.providerIds
      : entity.providerId ? [entity.providerId] : []
    return {
      entityType: 'news-event',
      name: entity.title || entity.name || '未命名资讯',
      subtitle: entity.subtitle || (articleCount > 1
        ? `聚合资讯 · ${articleCount} 条 · ${sourceNames.length} 个来源`
        : `公开资讯 · ${entity.source || '公开来源'}`),
      metrics: [
        { label: '来源', value: sourceNames.join(' · ') },
        ...(articleCount > 1 ? [{ label: '同组资讯', value: `${articleCount} 条` }, { label: '来源数', value: `${sourceNames.length} 个` }] : []),
        ...(providerIds.length ? [{ label: '检索服务', value: providerIds.map(newsProviderLabel).join(' · ') }] : []),
        { label: '位置', value: location },
        { label: '时间', value: entity.publishedAt ? String(entity.publishedAt).slice(0, 16).replace('T', ' ') : '时间未知' },
      ],
      status: entity.status || '已收录',
      tone: 'good',
      summary: entity.summary,
      originalTitle: entity.originalTitle,
      originalSummary: entity.originalSummary,
      translationProvider: entity.translationProvider,
      translationSourceLanguage: entity.translationSourceLanguage,
      source: entity.source,
      sourceUrl: entity.sourceUrl || entity.source_url || entity.url,
      publishedAt: entity.publishedAt,
      evidence: entity.evidenceIds?.length ? `证据 ID：${entity.evidenceIds.join('、')}` : '暂无证据 ID',
    }
  }
  if (entity.entityType === 'pipeline') {
    const fromName = entity.from?.name || entity.origin?.name || '起点未注明'
    const toName = entity.to?.name || entity.destination?.name || '终点未注明'
    return {
      id: entity.id,
      entityType: 'pipeline',
      name: entity.name || entity.pipelineName || `${fromName} → ${toName}`,
      subtitle: entity.subtitle || `${entity.system || '中国天然气主干管网'} · 主干管网示意`,
      metrics: [
        { label: '管道系统', value: entity.system || '中国天然气主干管网' },
        { label: '起点', value: fromName },
        { label: '终点', value: toName },
        ...(entity.crossBorder ? [{ label: '跨境连接', value: Array.isArray(entity.foreignCountries) && entity.foreignCountries.length ? entity.foreignCountries.join('、') : '境外气源端' }] : []),
        { label: '投运状态', value: entity.status || '已投运' },
        { label: '名义方向', value: entity.nominalDirection || entity.direction || '未注明' },
        { label: '坐标精度', value: entity.coordinateAccuracyLabel || '公开资料代表坐标（示意）' },
        { label: '资料日期', value: entity.sourceDate || entity.asOf || '未知' },
        { label: '来源', value: entity.source || '国家管网公开资料' },
      ],
      status: entity.detailNote || '方向动画不代表实时输气状态或流量',
      tone: 'good',
      source: entity.source,
      sourceUrl: entity.sourceUrl,
      evidence: '基础设施参考数据，无对应贸易记录',
    }
  }
  if (entity.entityType === 'pipeline-node') {
    return {
      entityType: 'pipeline-node',
      name: entity.name || '天然气管网枢纽',
      subtitle: entity.subtitle || '中国天然气主干管网枢纽',
      metrics: [
        { label: '关联管道', value: Array.isArray(entity.pipelineNames) && entity.pipelineNames.length ? entity.pipelineNames.join('、') : '主干管网' },
        ...(entity.isForeign || entity.foreign ? [
          { label: '所在国家/地区', value: entity.countryName || '境外' },
          { label: '节点类型', value: '境外气源端/跨境入境节点' },
        ] : []),
        { label: '坐标精度', value: entity.coordinateAccuracyLabel || '公开资料代表坐标（示意）' },
        { label: '资料日期', value: entity.sourceDate || '未知' },
        { label: '来源', value: entity.source || '国家管网公开资料' },
      ],
      status: entity.isForeign || entity.foreign ? '境外气源端/跨境入境节点' : '主干管网关键枢纽',
      tone: 'good',
      source: entity.source,
      sourceUrl: entity.sourceUrl,
      evidence: '基础设施参考数据，无对应贸易记录',
    }
  }
  if (entity.entityType === 'industry-location') {
    const representedCount = Math.max(1, Number(entity.representedCount ?? entity.sourceRecordCount ?? 1) || 1)
    const industryLabel = industryLayerLabel(entity.layerId)
    return {
      entityType: 'industry-location',
      name: entity.name || '工业地点',
      subtitle: entity.subtitle || industryLabel,
      metrics: [
        { label: '地点类型', value: entity.locationType || '—' },
        ...(Array.isArray(entity.locationTypes) && entity.locationTypes.length > 1
          ? [{ label: '合并类型', value: entity.locationTypes.join('、') }]
          : []),
        { label: '国家/地区', value: entity.country || '—' },
        { label: '商品', value: entity.commodity || '—' },
        ...(representedCount > 1 ? [{ label: '代表源记录', value: `${representedCount.toLocaleString('zh-CN')} 条` }] : []),
        { label: '来源', value: entity.source || '—' },
        ...(entity.coordinateStatus && entity.coordinateStatus !== 'valid'
          ? [{ label: '坐标质量', value: entity.coordinateStatus }]
          : []),
      ],
      status: entity.isMappable === false ? '保留但不建议制图' : '真实来源地点',
      tone: entity.isMappable === false ? 'warn' : 'good',
      source: entity.source,
      sourceUrl: entity.sourceUrl || entity.sourceDetail,
      evidence: entity.locationId
        ? `地点 ID：${entity.locationId}${representedCount > 1 ? ` · 代表 ${representedCount.toLocaleString('zh-CN')} 条源记录` : ''}`
        : '地点 ID：暂无',
    }
  }
  if (entity.entityType === 'route') {
    const routeMetrics = entity.routeMetrics || {}
    let quantity = entity.quantity ?? routeMetrics.quantity
    let quantityUnit = entity.quantityUnit ?? routeMetrics.quantityUnit
    let tradeValue = entity.tradeValue ?? routeMetrics.tradeValue
    let tradeValueUnit = entity.tradeValueUnit ?? routeMetrics.tradeValueUnit
    if (entity.measureType === 'quantity' && quantity == null) {
      quantity = entity.amount ?? entity.value ?? entity.volume
      quantityUnit = quantityUnit || entity.unit
    }
    if (entity.measureType === 'value' && tradeValue == null) {
      tradeValue = entity.amount ?? entity.value
      tradeValueUnit = tradeValueUnit || entity.unit
    }
    const formatRouteMetric = (value, unit) => {
      const numeric = Number(value)
      return Number.isFinite(numeric)
        ? `${numeric.toLocaleString('zh-CN', { maximumFractionDigits: 2 })} ${unit || ''}`.trim()
        : '暂无'
    }
    const warehouse = [entity.to, entity.from].find(node => node?.nodeType === 'warehouse')
    const cityPort = [entity.to, entity.from].find(node => ['city', 'port', 'province'].includes(node?.nodeType))
    const periodValue = entity.periodScope === 'all'
      ? `全时段可见${entity.sourcePeriodLabel ? ` · 数据期 ${entity.sourcePeriodLabel}` : ''}`
      : entity.period || (currentMode.value === '2d' ? '最新可用' : filters.time)
    return {
      id: entity.id,
      entityType: 'route',
      name: entity.name || `${entity.from?.name || '来源'} → ${entity.to?.name || '目的地'}`,
      subtitle: entity.subtitle || `${entity.commodityLabel || routeCommodityLabel.value} · ${currentMode.value === '2d' ? '最新可用' : filters.time}`,
      metrics: [
        { label: '实物数量', value: formatRouteMetric(quantity, quantityUnit) },
        { label: '贸易金额', value: formatRouteMetric(tradeValue, tradeValueUnit) },
        { label: '状态', value: entity.status || '稳定' },
        ...(entity.mappingLabel ? [{ label: '定位口径', value: entity.mappingLabel }] : []),
        ...(entity.routeSource ? [{ label: '线路来源', value: entity.routeSource === 'customs_port' ? '海关口岸明细' : entity.routeSource === 'customs_province' ? '海关注册省份汇总' : entity.routeSource === 'warehouse' ? '仓储分配' : entity.routeSource === 'natural_gas_aggregate' ? '天然气国家级流向示意' : entity.routeSource === 'official_pipeline_reference' ? '官方公开主干管网示意' : '城市/口岸溯源' }] : []),
        ...(entity.detailUnavailable ? [{ label: '定位说明', value: entity.detailNote || '天然气管道运算无法统计详细位置' }] : []),
        { label: '来源', value: entity.source || 'MySQL' },
        { label: '期间', value: periodValue },
        ...(warehouse ? [{ label: '仓储', value: `${warehouse.name || warehouse.warehouseId}${warehouse.category ? ` · ${warehouse.category}` : ''}` }] : []),
        ...(cityPort ? [{ label: cityPort.nodeType === 'port' ? '口岸' : cityPort.nodeType === 'province' ? '省份' : '城市', value: `${cityPort.name || cityPort.locationCode}${cityPort.locationCode ? ` · ${cityPort.locationCode}` : ''}` }] : []),
      ],
      status: entity.status || '真实数据库记录',
      source: entity.source,
      sourceUrl: entity.sourceUrl,
      evidence: entity.sourceRecordIds?.length ? `数据记录 ID：${entity.sourceRecordIds.join('、')}` : '数据记录 ID：暂无',
    }
  }
  const temporalValue = entity.period || (currentMode.value === '2d' ? '最新可用' : filters.time)
  const warehouseMetrics = entity.nodeType === 'warehouse'
    ? [
      { label: '仓库编号', value: entity.warehouseId || entity.code || '—' },
      { label: '仓储类别', value: entity.category || '—' },
      { label: '省市', value: [entity.province, entity.city].filter(Boolean).join(' · ') || '—' },
    ]
    : []
  const cityPortMetrics = ['city', 'port', 'province'].includes(entity.nodeType)
    ? [
      { label: entity.nodeType === 'port' ? '口岸编号' : entity.nodeType === 'province' ? '省份编码' : '城市编号', value: entity.locationCode || entity.locode || entity.code || '—' },
      { label: '省市', value: [entity.province, entity.city].filter(Boolean).join(' · ') || '—' },
      { label: '溯源', value: entity.source || 'UN/LOCODE' },
    ]
    : []
  return {
    entityType: entity.nodeType === 'warehouse' || ['city', 'port', 'province'].includes(entity.nodeType) ? entity.nodeType : entity.entityType || 'node',
    name: entity.name,
    subtitle: entity.subtitle,
    metrics: [
      { label: '指标', value: entity.metric || '—' },
      { label: '单位', value: entity.unit || '—' },
      ...(entity.aggregationScope ? [{ label: '聚合口径', value: entity.aggregationScope }] : []),
      ...(entity.routeCount ? [{ label: '关联航线', value: `${entity.routeCount} 条` }] : []),
      ...(entity.routeSources?.length ? [{ label: '线路来源', value: entity.routeSources.join('、') }] : []),
      { label: '来源', value: entity.source || 'MySQL' },
      { label: '时间', value: temporalValue },
      { label: '物资', value: globeSummary.value.commodityLabel },
      ...warehouseMetrics,
      ...cityPortMetrics,
    ],
    status: entity.status || '真实数据库记录',
    source: entity.source,
    sourceUrl: entity.sourceUrl,
    evidence: entity.sourceRecordIds?.length ? `数据记录 ID：${entity.sourceRecordIds.join('、')}` : '数据记录 ID：暂无',
  }
}

function newsProviderLabel(providerId) {
  return { china_rss: '境内直连 RSS', global_rss: '国外直连 RSS', bing_news: 'Bing News RSS', ddgs: 'DDGS', gdelt: 'GDELT', rss: 'RSS / Atom', tavily: 'Tavily', gnews: 'GNews' }[providerId] || providerId
}

function getCartographicAtScreenPosition(position) {
  if (!viewer?.camera || !position || !Cesium) return null
  try {
    const ellipsoid = viewer.scene?.globe?.ellipsoid || Cesium.Ellipsoid.WGS84
    const cartesian = viewer.camera.pickEllipsoid(position, ellipsoid)
    if (!cartesian) return null
    const cartographic = Cesium.Cartographic.fromCartesian(cartesian)
    if (!cartographic) return null
    return {
      lon: Cesium.Math.toDegrees(cartographic.longitude),
      lat: Cesium.Math.toDegrees(cartographic.latitude),
    }
  } catch {
    return null
  }
}

function getCountryMetaAtScreenPosition(position) {
  if (!worldCountryGeoJson) return null
  const coordinates = getCartographicAtScreenPosition(position)
  if (!coordinates) return null
  try {
    const { lon, lat } = coordinates
    const country = findWorldCountryAt(worldCountryGeoJson, lon, lat)
    if (!country) return null
    const baseMeta = viewer.dataSources?.get?.(0)?.entities?.values?.find(entity => (
      entity?.__mapMeta?.entityType === 'country'
      && entity.__mapMeta.countryCode === country.countryCode
    ))?.__mapMeta || {}
    const name = baseMeta.name || country.atlasName || '未知国家/地区'
    return {
      ...baseMeta,
      entityType: 'country',
      id: baseMeta.id || `country-${country.countryCode || name}`,
      name,
      atlasName: baseMeta.atlasName || country.atlasName || name,
      countryCode: baseMeta.countryCode || country.countryCode,
      lon: Number.isFinite(Number(baseMeta.lon)) ? Number(baseMeta.lon) : lon,
      lat: Number.isFinite(Number(baseMeta.lat)) ? Number(baseMeta.lat) : lat,
      clickLon: lon,
      clickLat: lat,
      focusHeight: Number(baseMeta.focusHeight) || 5000000,
      subtitle: baseMeta.subtitle || '国家行政区域',
      metric: baseMeta.metric || '行政边界',
      source: baseMeta.source || '行政边界底图',
    }
  } catch {
    return null
  }
}

function focusCountry(name, meta = {}) {
  if (!viewer || !name) return
  const isChina = /中国|China/i.test(name)
  const lon = Number(meta.lon)
  const lat = Number(meta.lat)
  const destination = Number.isFinite(lon) && Number.isFinite(lat)
    ? Cesium.Cartesian3.fromDegrees(lon, lat, Number(meta.focusHeight) || (isChina ? 5200000 : 5000000))
    : isChina
      ? Cesium.Cartesian3.fromDegrees(104.2, 35.8, 5200000)
      : Cesium.Cartesian3.fromDegrees(0, 25, 18000000)
  viewer.camera.flyTo({ destination, duration: 0.85 })
}

function selectNewsItem(item) {
  const insight = buildEntityInsight({ ...item, entityType: 'news-event' })
  if (!insight) return
  clearHoverPreview()
  activeEntity.value = insight
  const lon = Number(item?.lon ?? item?.longitude)
  const lat = Number(item?.lat ?? item?.latitude)
  if (viewer && Number.isFinite(lon) && Number.isFinite(lat)) {
    const height = currentMode.value === '2d' ? 2600000 : 4200000
    viewer.camera.flyTo({
      destination: Cesium.Cartesian3.fromDegrees(lon, lat, height),
      duration: 0.85,
    })
  }
}

async function toggleLayer(layerId) {
  const target = layerStats.value.find(layer => layer.id === layerId)
  try {
    if (!target || !layerRegistry) return
    if (isIndustryLocationLayer(layerId)) invalidateIndustryViewportSampling()
    const visibleIds = selectableLayers.value.filter(layer => layer.visible).map(layer => layer.id)
    const nextVisibleIds = target.visible
      ? visibleIds.filter(id => id !== layerId)
      : [...visibleIds, layerId]
    if (layerId === 'news-event') newsLoading.value = !target.visible
    if (!target.visible && target.role !== 'auxiliary' && target.role !== 'information') {
      const nextBusinessLayers = selectableLayers.value.filter(layer => nextVisibleIds.includes(layer.id) && layer.role !== 'auxiliary' && layer.role !== 'information')
      if (nextBusinessLayers.length > MAX_ACTIVE_BUSINESS_LAYERS) {
        const candidate = nextBusinessLayers.find(layer => layer.id !== layerId && layer.group === target.group)
          || nextBusinessLayers.find(layer => layer.id !== layerId)
        if (candidate) {
          const candidateIndex = nextVisibleIds.indexOf(candidate.id)
          if (candidateIndex >= 0) nextVisibleIds.splice(candidateIndex, 1)
          showLayerActionMessage(`已关闭“${candidate.label}”，最多同时显示 ${MAX_ACTIVE_BUSINESS_LAYERS} 个业务层`)
        }
      }
    }
    await layerRegistry.setVisibleLayers(nextVisibleIds, {
      ...currentMapFilters(),
    })
    layerStats.value = layerRegistry?.getCatalog?.() || layerStats.value
    if (layerId === 'news-event') newsLoading.value = false
  } catch (error) {
    if (layerId === 'news-event') newsLoading.value = false
    console.warn('地图图层切换失败:', error)
  }
}

function setRouteDisplayMode(mode) {
  const normalized = mode === 'full' ? 'full' : 'partial'
  if (routeDisplayMode.value === normalized) return
  routeDisplayMode.value = normalized
  layerRegistry?.setRouteDisplayMode?.(normalized)
  layerStats.value = layerRegistry?.getCatalog?.() || layerStats.value
  clearEntity()
  showLayerActionMessage(normalized === 'full' ? '已显示全部贸易飞线' : '每个国外节点保留贸易额度最大的 1 条入华飞线')
}

function setWeatherMetric(metric) {
  const normalized = metric === 'precipitation' ? 'precipitation' : 'temperature'
  if (weatherMetric.value === normalized) return
  weatherMetric.value = normalized
  clearEntity()
  clearMapLayerCache()
  if (layerStats.value.find(layer => layer.id === 'weather')?.visible) {
    void layerRegistry?.refreshLayer?.('weather', currentMapFilters())
  }
  showLayerActionMessage(normalized === 'precipitation' ? '已切换到降水（mm）' : '已切换到温度（°C）')
}

async function refreshLayers({ preserveIndustry = false } = {}) {
  if (!layerRegistry) return
  if (layerRefreshTimer !== null) {
    window.clearTimeout(layerRefreshTimer)
    layerRefreshTimer = null
  }
  if (layerRefreshIdleId !== null && typeof window.cancelIdleCallback === 'function') {
    window.cancelIdleCallback(layerRefreshIdleId)
    layerRefreshIdleId = null
  }
  const requestId = ++layerRequest
  invalidateIndustryViewportSampling()
  const newsPointsVisible = layerStats.value.some(layer => (
    layer.id === 'news-event'
      && layer.visible
      && (!layer.modes || layer.modes.includes(currentMode.value))
  ))
  // In 2D the resident centre refreshes even when its map markers are hidden.
  if (currentMode.value === '2d' || newsPointsVisible) newsLoading.value = true
  try {
    // A manual/filter refresh is also the hand-off point after a warehouse
    // spreadsheet import; discard the short-lived snapshot cache so a changed
    // warehouse coordinate or allocation becomes visible immediately.
    clearMapLayerCache()
    const catalog = await fetchMapLayerCatalog(currentMode.value === '2d'
      ? { commodity: routeCommodity.value }
      : { commodity: filters.commodity, year: filters.time })
    if (requestId === layerRequest && catalog && layerRegistry?.applyCatalog) {
      layerStats.value = layerRegistry.applyCatalog(catalog)
    }
    await layerRegistry.update(currentMapFilters(), {
      skipLayerIds: preserveIndustry ? INDUSTRY_LOCATION_LAYER_IDS : [],
    })
    if (requestId === layerRequest) layerStats.value = layerRegistry.getCatalog()
  } catch (error) {
    console.warn('地图真实数据刷新失败:', error)
  } finally {
    if (requestId === layerRequest) newsLoading.value = false
  }
}

async function refreshIndustryOverview() {
  if (!layerRegistry) return
  invalidateIndustryViewportSampling()
  const layerIds = INDUSTRY_LOCATION_LAYER_IDS.filter(layerId => {
    const layer = layerStats.value.find(item => item.id === layerId)
    return !layer || layer.visible !== false
  })
  const results = await Promise.all(layerIds.map(layerId => layerRegistry.refreshLayer(layerId, currentMapFilters({
    bbox: undefined,
    industryLocationGroup: industryLocationGroupForLayer(layerId),
    industrySampling: 'overview',
    industryLimit: INDUSTRY_OVERVIEW_LIMIT,
    industryZoom: undefined,
  }))))
  if (results.some(Boolean) && !globeDestroyed) layerStats.value = layerRegistry.getCatalog()
}

async function refreshScopedLayer(layerId) {
  if (!layerRegistry || currentMode.value !== '2d') return
  const requestId = ++layerRequest
  if (layerId === 'news-event') newsLoading.value = true
  try {
    clearMapLayerCache()
    if (layerId === 'news-event') await requestNewsRefresh()
    await layerRegistry.refreshLayer(layerId, currentMapFilters())
    if (requestId === layerRequest) layerStats.value = layerRegistry.getCatalog()
  } catch (error) {
    console.warn(`地图图层 ${layerId} 刷新失败:`, error)
  } finally {
    if (requestId === layerRequest && layerId === 'news-event') newsLoading.value = false
  }
}

function scheduleRefreshScopedLayer(layerId) {
  const scheduleToken = ++scopedLayerRefreshToken
  if (scopedLayerRefreshTimer !== null) window.clearTimeout(scopedLayerRefreshTimer)
  scopedLayerRefreshTimer = window.setTimeout(() => {
    scopedLayerRefreshTimer = null
    if (scheduleToken !== scopedLayerRefreshToken) return
    void refreshScopedLayer(layerId)
  }, 150)
}

async function refresh2DVisibleLayers() {
  await refreshScopedLayer('trade-route')
  // The resident information centre is independent from marker visibility;
  // refresh its data whenever 2D becomes active, even when news points are
  // hidden in the data-layer dock.
  if (currentMode.value === '2d') await refreshScopedLayer('news-event')
}

function scheduleRefreshLayers(options = {}) {
  const scheduleToken = ++layerRefreshScheduleToken
  if (layerRefreshTimer !== null) window.clearTimeout(layerRefreshTimer)
  if (layerRefreshIdleId !== null && typeof window.cancelIdleCallback === 'function') {
    window.cancelIdleCallback(layerRefreshIdleId)
  }
  layerRefreshTimer = null
  layerRefreshIdleId = null

  const run = () => {
    layerRefreshTimer = null
    layerRefreshIdleId = null
    if (scheduleToken !== layerRefreshScheduleToken) return
    void refreshLayers(options)
  }
  layerRefreshTimer = window.setTimeout(() => {
    layerRefreshTimer = null
    if (typeof window.requestIdleCallback === 'function') {
      layerRefreshIdleId = window.requestIdleCallback(run, { timeout: 500 })
    } else {
      run()
    }
  }, 150)
}

async function switchMode(mode) {
  const normalized = mode === 'world' ? '3d' : mode === 'china' ? '2d' : mode
  if (!['3d', '2d'].includes(normalized) || normalized === currentMode.value) return
  invalidateIndustryViewportSampling()
  // Both projections use the same compact trigger. Reset the dock on mode
  // changes so switching to 2D does not unexpectedly cover the map.
  layerPanelOpen.value = false
  await nextTick()
  if (globeDestroyed) return
  currentMode.value = normalized
  if (normalized === '2d') ensureRouteCommodity()
  if (normalized === '3d') {
    newsFeedOpen.value = false
    newsSourceDrawerOpen.value = false
    newsSheetDragging = false
  }
  // Details belong to the layer set of the mode where they were opened;
  // otherwise a 2D-only chart card could remain floating over the 3D globe.
  clearHoverPreview()
  activeEntity.value = null
  setScenePostProcessForMode(normalized)
  layerRegistry?.setMode?.(normalized)
  if (normalized === '2d') {
    void refresh2DVisibleLayers().then(() => {
      if (currentMode.value === '2d' && !globeDestroyed) void refreshIndustryOverview()
    })
  } else {
    void refreshIndustryOverview()
  }
  // Keep the visible layer set intact across projections. Projection changes
  // do not alter the user's independently selected layer visibility.
  const transition = transitionSceneToMode(normalized)
  emit('mode-change', normalized)
  const completed = await transition
  if (!completed || globeDestroyed || currentMode.value !== normalized) return
  await nextTick()
  if (!globeDestroyed && currentMode.value === normalized) emit('ready', getGlobeBounds())
}

function preloadChinaMode() {
  // Compatibility entry retained for the existing pointerenter/focus hooks.
  return loadWorldGeoJSON().catch(() => null)
}

async function initializeGlobe() {
  globeDestroyed = false
  worldCountryGeoJson = null
  loading.value = true
  errorMessage.value = ''
  layerDataMeta.value = {}
  try {
    // Start map data requests in parallel with the Cesium module download.
    // The viewer itself is created as soon as Cesium is ready, so a slow
    // boundary file cannot delay the first usable globe frame.
    const worldPromise = loadWorldGeoJSON().catch((error) => {
      console.warn('世界行政边界加载失败:', error)
      return null
    })
    const provincePromise = loadChinaProvinceGeoJSON().catch((error) => {
      console.warn('中国省级行政边界加载失败:', error)
      return null
    })
    await loadCesium()
    if (globeDestroyed) return
    await nextTick()
    createViewer()
    if (currentMode.value === '2d') viewer.scene.morphTo2D(0)
    layerRegistry = createMapLayerRegistry(viewer, {
      onLayerStats: (stats) => { layerStats.value = stats },
      onLayerData: ({ layerId, items, payload }) => {
        const status = payload?.status || 'unavailable'
        if (layerId === 'news-event') {
          newsItems.value = Array.isArray(items) ? items : []
          newsLoading.value = false
        }
        layerDataMeta.value = {
          ...layerDataMeta.value,
          [layerId]: {
            provider: payload?.provider || 'mysql',
            sourceProvider: payload?.sourceProvider || null,
            dataMode: payload?.dataMode || null,
            snapshotId: payload?.snapshotId || null,
            snapshotGeneratedAt: payload?.snapshotGeneratedAt || null,
            snapshotAgeSeconds: payload?.snapshotAgeSeconds ?? null,
            warningLevel: payload?.warningLevel || null,
            status,
            degraded: Boolean(payload?.degraded) || ['unavailable', 'degraded', 'cached'].includes(status),
            updatedAt: payload?.updatedAt || payload?.window?.end
              || (status === 'available' && currentMode.value === '3d' && !isIndustryLocationLayer(layerId) ? filters.time : null),
            count: items?.length || 0,
            totalCount: payload?.totalCount ?? items?.length ?? 0,
            sampledCount: payload?.sampledCount ?? (payload?.filters?.sampling ? items?.length || 0 : null),
            representedCount: payload?.representedCount ?? null,
            sampledRepresentedCount: payload?.sampledRepresentedCount ?? null,
            sampling: payload?.filters?.sampling || null,
            clusterCount: payload?.clusterCount ?? (layerId === 'news-event' ? items?.length ?? 0 : null),
            locatedCount: payload?.locatedCount ?? (layerId === 'news-event' ? items?.filter(item => Number.isFinite(Number(item?.lon ?? item?.longitude)) && Number.isFinite(Number(item?.lat ?? item?.latitude))).length : items?.length ?? 0),
            locatedClusterCount: payload?.locatedClusterCount ?? (layerId === 'news-event' ? items?.filter(item => Number.isFinite(Number(item?.lon ?? item?.longitude)) && Number.isFinite(Number(item?.lat ?? item?.latitude))).length : null),
            unlocatedCount: payload?.unlocatedCount ?? 0,
            warnings: payload?.warnings || [],
            providerRuns: payload?.providerRuns || payload?.providerState?.runs || [],
            wordCloud: payload?.wordCloud || { status: 'empty', documentCount: 0, terms: [] },
            warningDetails: payload?.warningDetails || [],
            availability: payload?.availability || status,
            disabledReason: payload?.disabledReason || null,
            selectedMetric: payload?.selectedMetric || null,
            detailLevel: payload?.detailLevel || null,
            representation: payload?.representation || null,
            asOf: payload?.asOf || null,
            pipelineStats: payload?.pipelineStats || null,
            coordinateBasis: payload?.coordinateBasis || null,
            referenceNotice: payload?.referenceNotice || null,
            legend: payload?.legend || null,
            filters: payload?.filters || {},
            mappingStats: payload?.mappingStats || null,
          },
        }
        if (layerId === 'trade-route') {
          if (payload?.representation === 'pipeline_network') fitNaturalGasPipelineNetwork(items, payload)
          else naturalGasViewFitKey = ''
        }
      },
    })
    layerRegistry.setMode?.(currentMode.value)
    const [worldGeoJson, provinceGeoJson] = await Promise.all([worldPromise, provincePromise])
    if (globeDestroyed) return
    worldCountryGeoJson = worldGeoJson
    if (worldGeoJson) {
      try {
        await layerRegistry.setWorldGeoJson(worldGeoJson)
      } catch (error) {
        console.warn('世界行政边界渲染失败，将继续使用数据图层:', error)
      }
    }
    if (provinceGeoJson) {
      try {
        await layerRegistry.setProvinceGeoJson(provinceGeoJson)
      } catch (error) {
        console.warn('中国省级行政边界渲染失败，将继续使用世界边界:', error)
      }
    }
    setupInteraction()
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => {
        if (newsSheetDragging) return
        resizeGlobeRenderer()
      })
      if (globeRef.value) resizeObserver.observe(globeRef.value)
    }
    await refreshLayers()
    loading.value = false
    await nextTick()
    emit('ready', getGlobeBounds())
  } catch (error) {
    console.error('Cesium 地图初始化失败:', error)
    loading.value = false
    errorMessage.value = '全球地图加载失败，请重试'
  }
}

function destroyResources() {
  cancelHoverClose()
  cancelSceneMorph()
  stopAutoRotation()
  invalidateIndustryViewportSampling()
  if (cameraMoveEndHandler && viewer?.camera?.moveEnd) {
    viewer.camera.moveEnd.removeEventListener(cameraMoveEndHandler)
  }
  if (cameraChangedHandler && viewer?.camera?.changed) {
    viewer.camera.changed.removeEventListener(cameraChangedHandler)
  }
  cameraMoveEndHandler = null
  cameraChangedHandler = null
  naturalGasViewFitKey = ''
  screenHandler?.destroy?.()
  screenHandler = null
  resizeObserver?.disconnect?.()
  resizeObserver = null
  layerRegistry?.destroy?.()
  layerRegistry = null
  viewer?.destroy?.()
  viewer = null
}

let globeInitIdleId = null
let globeInitTimer = null

function scheduleGlobeInitialization() {
  const start = () => {
    globeInitIdleId = null
    globeInitTimer = null
    void initializeGlobe()
  }
  if (typeof window !== 'undefined' && 'requestIdleCallback' in window) {
    globeInitIdleId = window.requestIdleCallback(start, { timeout: 900 })
  } else {
    globeInitTimer = window.setTimeout(start, 80)
  }
}

onMounted(() => {
  scheduleGlobeInitialization()
  void fetchNewsSourceCatalog().then(payload => {
    if (payload) mergeNewsSourceCatalog(payload)
  })
  void fetchNewsProviderCatalog().then(payload => {
    if (payload) mergeNewsProviderCatalog(payload)
  })
  watch(() => [filters.time, filters.commodity, filters.scope], (next, previous) => {
    if (currentMode.value !== '3d') return
    const timeChanged = next[0] !== previous?.[0]
    const scopeChanged = next[2] !== previous?.[2]
    scheduleRefreshLayers({ preserveIndustry: timeChanged && !scopeChanged })
  })
  watch(() => [routeCommodity.value], () => {
    if (currentMode.value === '2d') scheduleRefreshScopedLayer('trade-route')
    else scheduleRefreshLayers()
  })
  watch(() => [newsDays.value, newsSourceConfigSignature.value], () => {
    if (currentMode.value === '2d') scheduleRefreshScopedLayer('news-event')
    else scheduleRefreshLayers()
  })
  watch(() => filters.mapMode, (mode) => {
    const normalized = mode === 'world' ? '3d' : mode === 'china' ? '2d' : mode
    if (['3d', '2d'].includes(normalized) && normalized !== currentMode.value) void switchMode(normalized)
  }, { immediate: true })
})

onUnmounted(() => {
  globeDestroyed = true
  if (globeInitIdleId !== null && typeof window.cancelIdleCallback === 'function') window.cancelIdleCallback(globeInitIdleId)
  if (globeInitTimer !== null) window.clearTimeout(globeInitTimer)
  if (layerRefreshTimer !== null) window.clearTimeout(layerRefreshTimer)
  if (layerRefreshIdleId !== null && typeof window.cancelIdleCallback === 'function') window.cancelIdleCallback(layerRefreshIdleId)
  if (scopedLayerRefreshTimer !== null) window.clearTimeout(scopedLayerRefreshTimer)
  if (industryViewportTimer !== null) window.clearTimeout(industryViewportTimer)
  if (layerMessageTimer !== null) window.clearTimeout(layerMessageTimer)
  if (newsSheetResizeFrame !== null) {
    window.cancelAnimationFrame?.(newsSheetResizeFrame)
    window.clearTimeout(newsSheetResizeFrame)
    newsSheetResizeFrame = null
  }
  destroyResources()
})

defineExpose({
  currentMode,
  switchMode,
  preloadChinaMode,
  getGlobeBounds,
  resizeGlobeRenderer,
  fitGlobeToRadius,
})
</script>

<style scoped>
.map-panel { width: 100%; height: 100%; position: relative; overflow: hidden; }
.chart-body { width: 100%; height: 100%; overflow: hidden; direction: ltr; }
.chart-body :deep(.cesium-viewer),
.chart-body :deep(.cesium-widget),
.chart-body :deep(.cesium-widget canvas) { width: 100%; height: 100%; }
.chart-body :deep(.cesium-widget-credits) { display: none; }

.globe-insight-layer { --globe-bottom-overlay-offset: 0px; position: absolute; inset: 0; z-index: 5; pointer-events: none; color: #dffbff; font-family: 'Microsoft YaHei', 'PingFang SC', sans-serif; }
.globe-insight-layer.is-2d.has-map-legend { --globe-bottom-overlay-offset: 110px; }
.globe-context-stack { position: absolute; top: 76px; left: 50%; display: grid; justify-items: center; gap: 4px; width: max-content; max-width: calc(100% - 36px); transform: translateX(-50%); pointer-events: none; }
.globe-context-line { display: flex; width: max-content; max-width: 100%; align-items: center; gap: 7px; box-sizing: border-box; padding: 4px 10px; color: #8fb9c8; background: rgba(4, 18, 42, 0.46); border-bottom: 1px solid rgba(0, 213, 255, 0.18); font-size: 10px; letter-spacing: 0.4px; white-space: nowrap; backdrop-filter: blur(4px); }
.globe-context-line span:first-child { color: #e8fbff; }
.globe-context-line i { color: #3b7182; font-style: normal; }
.globe-data-status { display: inline-flex; align-items: center; gap: 4px; }
.globe-data-status b { width: 5px; height: 5px; border-radius: 50%; background: #69f0ae; box-shadow: 0 0 7px currentColor; }
.globe-data-status.status-loading b { background: #72d8ff; animation: globe-status-pulse 1.2s ease-in-out infinite; }
.globe-data-status.status-warn b { background: #ffab40; }
@keyframes globe-status-pulse { 50% { opacity: .35; transform: scale(.72); } }
.globe-route-mapping-alert { width: max-content; max-width: min(420px, 100%); box-sizing: border-box; justify-self: center; padding: 4px 8px; border: 1px solid rgba(255, 171, 64, 0.32); border-radius: 4px; color: #f1c982; background: rgba(52, 32, 9, 0.74); font-size: 10px; line-height: 1.45; text-align: center; }

.globe-layer-trigger { position: fixed; z-index: 20; top: clamp(96px, 15vh, 150px); right: 31%; display: inline-flex; align-items: center; gap: 7px; min-height: 32px; padding: 6px 8px; border: 1px solid rgba(0, 213, 255, 0.28); border-radius: 5px; color: #bfeef5; background: rgba(4, 17, 37, 0.88); box-shadow: 0 0 16px rgba(0, 174, 255, 0.12); font: inherit; font-size: 10px; letter-spacing: 0.5px; cursor: pointer; pointer-events: auto; backdrop-filter: blur(7px); transition: color 0.2s ease, border-color 0.2s ease, background 0.2s ease, box-shadow 0.2s ease; }
.globe-layer-trigger.is-2d { right: clamp(18px, 2vw, 32px); }
.globe-layer-trigger:hover, .globe-layer-trigger[aria-expanded='true'] { border-color: rgba(0, 229, 255, 0.62); color: #effeff; background: rgba(4, 24, 48, 0.94); box-shadow: 0 0 18px rgba(0, 213, 255, 0.2); }
.globe-layer-trigger-glyph { position: relative; display: inline-flex; flex-direction: column; gap: 2px; width: 13px; }
.globe-layer-trigger-glyph i { display: block; height: 1px; border-radius: 1px; background: #02fff6; box-shadow: 0 0 5px rgba(0, 229, 255, 0.65); }
.globe-layer-trigger-glyph i:nth-child(1) { width: 9px; }
.globe-layer-trigger-glyph i:nth-child(2) { width: 13px; }
.globe-layer-trigger-glyph i:nth-child(3) { width: 6px; }
.globe-layer-trigger small { color: #6d9aaa; font-family: Consolas, monospace; font-size: 9px; }
.globe-layer-trigger > b { color: #6d9aaa; font-size: 13px; font-weight: 400; line-height: 1; transform: rotate(0deg); transition: transform 0.2s ease; }
.globe-layer-trigger > b.expanded { transform: rotate(180deg); }
.globe-layer-dock { position: fixed; z-index: 20; top: clamp(96px, 15vh, 150px); right: clamp(18px, 2vw, 32px); left: auto; bottom: auto; width: 182px; max-height: min(70vh, 520px); overflow-y: auto; padding: 8px 7px 7px; border: 1px solid rgba(0, 213, 255, 0.22); border-radius: 6px; background: rgba(4, 17, 37, 0.92); box-shadow: 0 0 18px rgba(0, 174, 255, 0.12); pointer-events: auto; backdrop-filter: blur(7px); scrollbar-width: thin; scrollbar-color: rgba(0, 213, 255, 0.35) transparent; transition: right 0.56s cubic-bezier(0.4, 0, 0.2, 1), top 0.56s cubic-bezier(0.4, 0, 0.2, 1); }
/* The 3D control belongs to the centre map column while the side charts are
   visible.  In 2D, keep the expanded data-layer box at the viewport edge. */
:global(.app-root:not(.detail-mode) .globe-layer-dock.is-3d) { right: 31%; }
:global(.app-root.detail-mode .globe-layer-dock) { display: none; }
:global(.app-root.detail-mode .globe-layer-trigger) { display: none; }
.globe-layer-dock.is-3d { top: calc(clamp(96px, 15vh, 150px) + 40px); }
.globe-layer-dock.is-2d-control { top: calc(clamp(96px, 15vh, 150px) + 40px); width: 310px; max-height: min(70vh, 620px); }
.globe-layer-dock-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 6px; padding: 0 4px 6px; }
.globe-layer-dock-title { color: #8fb9c8; font-size: 10px; letter-spacing: 1px; }
.globe-layer-dock-actions { display: flex; align-items: center; gap: 5px; }
.globe-layer-dock-actions > small { color: #54788b; font-family: Consolas, monospace; font-size: 9px; }
.globe-layer-refresh { padding: 2px 4px; border: 1px solid rgba(0, 180, 255, 0.22); border-radius: 3px; color: #6faabb; background: rgba(0, 130, 180, 0.08); font: inherit; font-size: 8px; cursor: pointer; }
.globe-layer-refresh:hover { color: #e8fbff; border-color: rgba(0, 213, 255, 0.48); background: rgba(0, 180, 255, 0.15); }
.globe-route-settings { display: grid; gap: 2px; }
.globe-route-commodity-field { display: grid; gap: 5px; margin: 0 2px 6px; padding: 6px 3px; border-bottom: 1px solid rgba(0, 180, 255, 0.12); }
.globe-route-commodity-field > span { color: #6f96a8; font-size: 9px; letter-spacing: 0.5px; }
.globe-route-commodity-field select { width: 100%; height: 27px; padding: 0 22px 0 7px; border: 1px solid rgba(0, 180, 255, 0.2); border-radius: 3px; outline: none; color: #dffbff; background: rgba(0, 93, 137, 0.22); font: inherit; font-size: 10px; cursor: pointer; }
.globe-route-commodity-field select:hover, .globe-route-commodity-field select:focus { border-color: rgba(0, 229, 255, 0.6); }
.globe-route-commodity-field option { color: #dffbff; background: #071b35; }
.globe-route-density { display: grid; gap: 5px; margin: 0 2px 6px; padding: 6px 3px; border-top: 1px solid rgba(0, 180, 255, 0.12); border-bottom: 1px solid rgba(0, 180, 255, 0.12); }
.globe-route-density > span { color: #6f96a8; font-size: 9px; letter-spacing: 0.5px; }
.globe-route-density > div { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 3px; }
.globe-route-density button { padding: 4px 2px; border: 1px solid rgba(0, 180, 255, 0.16); border-radius: 3px; color: #6f91a3; background: rgba(4, 32, 61, 0.45); font: inherit; font-size: 9px; cursor: pointer; }
.globe-route-density button:hover { color: #dffbff; border-color: rgba(0, 213, 255, 0.36); }
.globe-route-density button.active { color: #e9feff; border-color: rgba(0, 229, 255, 0.55); background: rgba(0, 180, 255, 0.18); box-shadow: inset 0 0 8px rgba(0, 213, 255, 0.08); }
.globe-layer-item-row { display: flex; align-items: center; gap: 2px; }
.globe-layer-toggle { width: auto; min-width: 0; flex: 1; display: grid; grid-template-columns: 8px minmax(0, 1fr) auto; align-items: center; gap: 6px; padding: 4px; border: none; border-radius: 3px; color: #7795a9; background: transparent; font: inherit; font-size: 10px; text-align: left; cursor: pointer; }
.globe-layer-toggle:hover { color: #e8fbff; background: rgba(0, 180, 255, 0.12); }
.globe-layer-toggle.active { color: #dffbff; }
.globe-layer-toggle.disabled { color: #526a79; cursor: not-allowed; opacity: 0.78; }
.globe-layer-toggle.disabled em { color: #d9a65d; font-style: normal; font-size: 8px; }
.globe-layer-toggle small { color: #54788b; font-family: Consolas, monospace; font-size: 9px; }
.layer-dot { width: 6px; height: 6px; border-radius: 50%; opacity: 0.35; }
.globe-layer-toggle.active .layer-dot { opacity: 1; box-shadow: 0 0 8px currentColor; }
.globe-layer-action-message { margin: 5px 4px 0; padding: 5px 6px; border-left: 2px solid #ffab40; color: #d9c08c; background: rgba(255, 171, 64, 0.08); font-size: 9px; line-height: 1.45; }
.globe-layer-footnote { padding: 6px 4px 0; border-top: 1px solid rgba(0, 180, 255, 0.12); color: #527286; font-size: 8px; line-height: 1.5; }

.globe-map-legend { position: fixed; z-index: 20; left: clamp(18px, 2vw, 32px); bottom: calc(18px + var(--news-sheet-height, 0px)); display: grid; grid-template-columns: auto auto; align-items: center; gap: 5px 9px; min-width: 190px; padding: 8px 10px; border: 1px solid rgba(0, 213, 255, 0.18); border-radius: 5px; background: rgba(4, 17, 37, 0.82); color: #8fb9c8; font-size: 9px; pointer-events: none; backdrop-filter: blur(5px); }
.globe-map-legend-title { grid-column: 1 / -1; padding-bottom: 3px; border-bottom: 1px solid rgba(0, 180, 255, 0.11); color: #dffbff; font-size: 9px; letter-spacing: 1px; }
.globe-map-legend-item { display: flex; align-items: center; gap: 5px; }
.legend-symbol { display: inline-block; width: 14px; height: 7px; flex: none; }
.legend-point { width: 7px; height: 7px; border-radius: 50%; background: var(--legend-color); box-shadow: 0 0 6px var(--legend-color); }
.legend-polyline { height: 2px; margin-top: 2px; background: var(--legend-color); box-shadow: 0 0 5px var(--legend-color); }
.legend-surface { height: 7px; border-radius: 3px; background: linear-gradient(90deg, rgba(105, 240, 174, 0.85), var(--legend-color), rgba(255, 82, 82, 0.88)); }
.legend-label { width: 9px; height: 9px; border: 1px solid var(--legend-color); border-radius: 2px; }
.globe-map-legend-scale { grid-column: 1 / -1; display: flex; align-items: center; gap: 5px; color: #5e8292; font-size: 8px; }
.globe-map-legend-scale i { display: block; flex: 1; height: 4px; border-radius: 3px; background: linear-gradient(90deg, #69f0ae, #ffab40, #ff5252); }
.globe-map-legend-note { grid-column: 1 / -1; color: #5e8292; font-size: 8px; line-height: 1.4; }

.globe-route-tooltip { position: absolute; z-index: 2; width: 286px; padding: 8px 10px 9px; border: 1px solid rgba(0, 229, 255, 0.32); border-radius: 4px; background: rgba(4, 17, 37, 0.94); box-shadow: 0 0 16px rgba(0, 174, 255, 0.18), inset 0 0 12px rgba(0, 110, 190, 0.06); color: #dffbff; pointer-events: none; }
.globe-route-tooltip-heading, .globe-entity-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.globe-route-tooltip-heading strong { color: #f1ffff; font-size: 12px; }
.globe-route-tooltip-heading span { color: #55d9e7; font-size: 9px; }
.globe-route-tooltip small { display: block; margin-top: 2px; color: #83a4b4; font-size: 9px; }
.globe-route-tooltip-metrics, .globe-entity-metrics { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px 8px; margin-top: 7px; }
.globe-route-tooltip-metrics span, .globe-entity-metrics span { display: flex; justify-content: space-between; gap: 6px; color: #85a6b5; font-size: 9px; }
.globe-route-tooltip-metrics b, .globe-entity-metrics b { font-weight: 400; }
.globe-route-tooltip-metrics strong, .globe-entity-metrics strong { color: #e4fbff; font-family: Consolas, monospace; font-weight: 600; }
.globe-hover-hint { position: absolute; left: 50%; bottom: calc(18px + var(--globe-bottom-overlay-offset)); display: flex; gap: 8px; padding: 5px 9px; transform: translateX(-50%); border: 1px solid rgba(0, 213, 255, 0.2); background: rgba(4, 18, 42, 0.64); color: #a9d6df; font-size: 10px; }
.globe-hover-hint strong { color: #e8fbff; }
.globe-entity-card { position: absolute; left: 14px; bottom: calc(14px + var(--globe-bottom-overlay-offset)); width: 274px; box-sizing: border-box; padding: 10px 11px; border: 1px solid rgba(0, 229, 255, 0.34); border-radius: 5px; background: rgba(4, 17, 37, 0.94); box-shadow: 0 0 18px rgba(0, 174, 255, 0.16); pointer-events: auto; }
.globe-hover-entity-card { left: auto; bottom: auto; width: min(300px, calc(100% - 16px)); max-height: min(42vh, 320px); overflow-y: auto; pointer-events: none; scrollbar-width: thin; scrollbar-color: rgba(0, 213, 255, 0.35) transparent; }
.globe-entity-card-3d { --globe-bottom-overlay-offset: 0px; position: fixed; z-index: 60; }
.globe-entity-heading > div { display: grid; gap: 2px; }
.globe-entity-heading span { color: #55d9e7; font-size: 9px; letter-spacing: 0.5px; }
.globe-entity-heading strong { color: #f1ffff; font-size: 13px; }
.globe-entity-heading small { color: #83a4b4; font-size: 9px; }
.globe-entity-heading button { border: none; color: #6d98a8; background: transparent; font-size: 18px; line-height: 1; cursor: pointer; }
.globe-entity-heading button:hover { color: #fff; }
.tone-up { color: #ffcc66 !important; }
.tone-down { color: #6dd8ff !important; }
.tone-warn { color: #ff8a65 !important; }
.tone-good { color: #69f0ae !important; }

@media (max-width: 900px) {
  .globe-insight-layer.is-2d.has-map-legend { --globe-bottom-overlay-offset: 144px; }
  .globe-layer-trigger, .globe-layer-trigger.is-2d { top: 78px; right: 8px; }
  .globe-layer-dock { top: 78px; right: 8px; left: auto; bottom: auto; width: 150px; }
  :global(.app-root:not(.detail-mode) .globe-layer-dock) { right: 8px; }
  .globe-layer-dock.is-3d { top: 118px; }
  .globe-layer-dock.is-2d-control { top: auto; right: 8px; bottom: calc(8px + var(--news-sheet-height, 0px)); left: 8px; width: auto; max-height: min(64vh, 560px); }
  /* Keep the full-width 2D layer dock above the fixed legend on narrow
     screens. The extra clearance covers the legend's optional scale/note. */
  .globe-layer-dock.is-2d-control.has-map-legend { bottom: calc(152px + var(--news-sheet-height, 0px)); max-height: min(calc(100vh - 240px), 560px); }
  .globe-context-stack { top: 164px; max-width: calc(100% - 16px); }
  .globe-route-mapping-alert { max-width: min(320px, 100%); }
  .globe-entity-card:not(.globe-hover-entity-card) { left: 8px; bottom: calc(8px + var(--globe-bottom-overlay-offset)); width: min(274px, calc(100% - 16px)); }
  .globe-map-legend { left: 8px; bottom: 8px; min-width: 160px; }
}
</style>
