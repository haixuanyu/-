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

    <div v-if="!loading && !errorMessage" class="globe-insight-layer">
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

      <div class="globe-mode-badge">
        <span class="mode-badge-dot"></span>
        {{ currentMode === '3d' ? `${mapScopeLabel}三维态势` : `${mapScopeLabel}二维态势` }}
      </div>

      <button
        v-if="currentMode === '3d'"
        type="button"
        class="globe-layer-trigger"
        :aria-expanded="layerPanelOpen"
        aria-controls="globe-layer-dock"
        @click.stop="toggleLayerPanel"
      >
        <span class="globe-layer-trigger-glyph" aria-hidden="true"><i></i><i></i><i></i></span>
        <span>数据图层</span>
        <small>{{ visibleLayerCount }}/{{ MAX_ACTIVE_BUSINESS_LAYERS }}</small>
        <b :class="{ expanded: layerPanelOpen }" aria-hidden="true">⌄</b>
      </button>

      <div v-if="routeMappingNotice" class="globe-route-mapping-alert" role="status">
        {{ routeMappingNotice }}
      </div>

      <div
        v-if="hoverEntity?.entityType === 'route' && !activeEntity"
        class="globe-route-tooltip"
        :style="hoverPopupStyle"
        role="status"
      >
        <div class="globe-route-tooltip-heading">
          <strong>{{ hoverEntity.name }}</strong>
          <span>飞线</span>
        </div>
        <small>{{ hoverEntity.subtitle }}</small>
        <div class="globe-route-tooltip-metrics">
          <span v-for="metric in hoverEntity.metrics" :key="metric.label">
            <b>{{ metric.label }}</b><strong :class="`tone-${metric.tone || 'normal'}`">{{ metric.value }}</strong>
          </span>
        </div>
      </div>
      <div v-else-if="hoverEntity && !activeEntity" class="globe-hover-hint" role="status">
        <strong>{{ hoverEntity.name }}</strong><span>{{ hoverEntity.preview }}</span>
      </div>

      <div v-if="activeEntity" class="globe-entity-card" role="status">
        <div class="globe-entity-heading">
          <div>
            <span>{{ entityTypeLabel(activeEntity.entityType) }}</span>
            <strong>{{ activeEntity.name }}</strong>
            <small>{{ activeEntity.subtitle }}</small>
          </div>
          <button type="button" aria-label="关闭详情" @click="clearEntity">×</button>
        </div>
        <div v-if="activeEntity.metrics?.length" class="globe-entity-metrics">
          <span v-for="metric in activeEntity.metrics" :key="metric.label">
            <b>{{ metric.label }}</b>
            <strong :class="`tone-${metric.tone || 'normal'}`">{{ metric.value }}</strong>
          </span>
        </div>
        <div v-if="activeEntity.status" class="globe-entity-status" :class="`status-${activeEntity.tone || 'normal'}`">
          {{ activeEntity.status }}
        </div>
        <p v-if="activeEntity.summary" class="globe-entity-summary">{{ activeEntity.summary }}</p>
        <div v-if="activeEntity.sourceUrl" class="globe-entity-source">
          <span>{{ activeEntity.source || '公开来源' }} · {{ activeEntity.publishedAt || '时间未知' }}</span>
          <a :href="activeEntity.sourceUrl" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>
        </div>
        <div v-if="activeEntity.evidence" class="globe-entity-evidence">{{ activeEntity.evidence }}</div>
      </div>
    </div>

    <Teleport to=".app-root">
      <div
        v-if="!loading && !errorMessage && (currentMode === '2d' || (currentMode === '3d' && layerPanelOpen))"
        id="globe-layer-dock"
        :class="['globe-layer-dock', { 'is-3d': currentMode === '3d', 'is-2d-control': currentMode === '2d', 'has-map-legend': currentMode === '2d' && activeLegendLayers.length }]"
        :aria-label="currentMode === '2d' ? '二维地图数据图层与飞线设置' : '三维地图数据图层'"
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
            <span>切换飞线物资</span>
            <select :value="routeCommodity" @change="setRouteCommodity($event.target.value)">
              <option v-for="option in commodityOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
            </select>
          </label>
          <div class="globe-route-density" role="group" aria-label="飞线显示范围">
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
          <div class="globe-route-density" role="group" aria-label="飞线显示范围">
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
          <div class="globe-route-density" role="group" aria-label="飞线统计口径">
            <span>统计口径</span>
            <div>
              <button
                v-for="option in ROUTE_MEASURE_OPTIONS"
                :key="option.id"
                type="button"
                :class="{ active: routeMeasure === option.id }"
                :aria-pressed="routeMeasure === option.id"
                @click="setRouteMeasure(option.id)"
              >{{ option.label }}</button>
            </div>
          </div>
        </template>
          <div v-for="group in layerGroups" :key="group.id" class="globe-layer-group">
          <button type="button" class="globe-layer-group-heading" :aria-expanded="expandedLayerGroups[group.id]" @click="toggleLayerGroup(group.id)">
            <span>{{ group.label }}</span>
            <small>{{ group.activeCount }}/{{ group.layers.length }}</small>
            <b :class="{ expanded: expandedLayerGroups[group.id] }">⌄</b>
          </button>
          <div v-if="expandedLayerGroups[group.id]" class="globe-layer-group-items">
            <div v-for="layer in group.layers" :key="layer.id" class="globe-layer-item-row">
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
                <span>{{ layer.label }}<em v-if="layer.availability === 'disabled'">（已禁用）</em></span>
                <small>{{ layer.id === 'news-event' ? (newsClusterCount || 0) : (layer.availability === 'disabled' ? '—' : layer.count || 0) }}</small>
              </button>
              <template v-if="layer.id === 'news-event'">
                <button type="button" class="globe-news-layer-action" @click.stop="openNewsSourceDrawer">设置</button>
                <button v-if="layer.visible" type="button" class="globe-news-layer-action" @click.stop="toggleNewsFeed">{{ newsFeedOpen ? '收起' : '资讯' }}</button>
              </template>
            </div>
          </div>
          </div>
          <div class="globe-weather-switch" role="group" aria-label="气象指标">
          <span>气象指标</span>
          <div>
            <button type="button" :class="{ active: weatherMetric === 'temperature' }" :aria-pressed="weatherMetric === 'temperature'" @click="setWeatherMetric('temperature')">温度 °C</button>
            <button type="button" :class="{ active: weatherMetric === 'precipitation' }" :aria-pressed="weatherMetric === 'precipitation'" @click="setWeatherMetric('precipitation')">降水 mm</button>
          </div>
          </div>
          <div v-if="layerActionMessage" class="globe-layer-action-message" role="status">{{ layerActionMessage }}</div>
          <div v-if="layerDetails.length" class="globe-layer-details" aria-label="地图图层详情">
          <div class="globe-layer-details-heading">逐层数据详情</div>
          <details v-for="detail in layerDetails" :key="detail.id" class="globe-layer-detail">
            <summary><span>{{ detail.label }}</span><small>{{ detail.statusLabel }}</small></summary>
            <div class="globe-layer-detail-body">
              <span>状态：{{ detail.statusLabel }}</span>
              <span>来源：{{ detail.provider }}</span>
              <span v-if="detail.sourceProvider">原始来源：{{ detail.sourceProvider }}</span>
              <span>记录：{{ detail.count }} 条</span>
              <span>截至：{{ detail.updatedAt || '暂无' }}</span>
              <span v-if="detail.dataMode === 'local-snapshot'">快照：本机验证快照{{ detail.snapshotGeneratedAt ? ` · ${detail.snapshotGeneratedAt}` : '' }}</span>
              <span v-if="detail.warningLevel === 'warning'">陈旧提示：超过 24 小时</span>
              <span v-if="detail.warningLevel === 'critical'">陈旧提示：超过 72 小时</span>
              <span>地域：{{ detail.scope }}</span>
              <span v-if="detail.selectedMetric">指标：{{ detail.selectedMetric === 'precipitation' ? '降水（mm）' : '温度（°C）' }}</span>
              <span v-if="detail.disabledReason">原因：{{ detail.disabledReason }}</span>
              <span v-for="warning in detail.warnings" :key="warning">警告：{{ warning }}</span>
            </div>
          </details>
          </div>
          <div class="globe-layer-footnote">基线：Comtrade · 线路：仓储分配 / 海关口岸明细 / 海关注册省份汇总 / 已审核城市溯源 · EPSG:4326</div>
      </div>

      <div v-if="currentMode === '2d' && activeLegendLayers.length" class="globe-map-legend" aria-label="地图图例">
        <div class="globe-map-legend-title">当前图例</div>
        <div v-for="layer in activeLegendLayers" :key="layer.id" class="globe-map-legend-item">
          <span :class="['legend-symbol', `legend-${layer.kind}`]" :style="{ '--legend-color': layer.color }"></span>
          <span>{{ layer.id === 'weather' ? (weatherMetric === 'precipitation' ? '降水（mm）' : '温度（°C）') : layer.label }}</span>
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
      @close="newsFeedOpen = false"
      @select="selectNewsItem"
      @refresh="refreshLayers"
    />

  </div>
</template>

<script setup>
import 'cesium/Build/Cesium/Widgets/widgets.css'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useDashboardFilters } from '../state/dashboardFilters.js'
import { loadChinaProvinceGeoJSON, loadWorldGeoJSON } from '../utils/worldMap.js'
import { createMapLayerRegistry, getPickedEntityMeta, MAP_LAYER_CATALOG } from '../map/layerRegistry.js'
import { clearMapLayerCache, fetchMapLayerCatalog, fetchNewsProviderCatalog, fetchNewsSourceCatalog, requestNewsRefresh } from '../map/mapApi.js'
import NewsFeedDrawer from './NewsFeedDrawer.vue'
import NewsSourceDrawer from './NewsSourceDrawer.vue'
import { useNewsSources } from '../state/newsSources.js'

const MAP_LAYER_GROUPS = Object.freeze([
  { id: 'flow', label: '流向与物流', layerIds: ['trade-route'] },
  { id: 'metric', label: '指标面', layerIds: ['price', 'supply-demand'] },
  { id: 'node', label: '产业节点', layerIds: ['inventory', 'production'] },
  { id: 'event', label: '事件与环境', layerIds: ['risk', 'weather', 'news-event'] },
  { id: 'auxiliary', label: '辅助信息', layerIds: ['label'] },
])

const MAX_ACTIVE_BUSINESS_LAYERS = 3
const ROUTE_DISPLAY_OPTIONS = Object.freeze([
  { id: 'partial', label: '部分飞线' },
  { id: 'full', label: '全量飞线' },
])
const ROUTE_MEASURE_OPTIONS = Object.freeze([
  { id: 'quantity', label: '实物数量' },
  { id: 'value', label: '贸易金额' },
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
// 2D routes are always drawn with trade value as the primary measure. The
// backend also returns the paired physical quantity for route hover details;
// 3D can still switch its own display measure in the existing dock.
const routeMeasure = ref('value')
const weatherMetric = ref('temperature')
const layerPanelOpen = ref(false)
const routeCommodity = ref('')
const routeCommodityInitialized = ref(false)
const newsSourceDrawerOpen = ref(false)
const newsFeedOpen = ref(false)
const newsItems = ref([])
const newsLoading = ref(false)
const expandedLayerGroups = ref({ flow: true, metric: true, node: false, event: false, auxiliary: false })
const emit = defineEmits(['mode-change', 'ready'])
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
const LAYER_DOCK_TRANSITION_MS = 560
const INITIAL_GLOBE_CAMERA_HEIGHT = 22000000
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
let resizeObserver = null
let hoverClearTimer = null
let layerRequest = 0
let layerRefreshTimer = null
let layerRefreshIdleId = null
let layerRefreshScheduleToken = 0
let scopedLayerRefreshTimer = null
let scopedLayerRefreshToken = 0
let layerMessageTimer = null
let layerDockTransitionTimer = null
let autoRotatePreRender = null
let autoRotateResumeTimer = null
let autoRotateLastTick = 0
let autoRotatePaused = false
let autoRotateListeners = []
let globeDestroyed = false

const hoverPopupStyle = computed(() => ({
  left: `${hoverPopupPosition.value.left}px`,
  top: `${hoverPopupPosition.value.top}px`,
}))
const mapScopeLabel = computed(() => MAP_SCOPE_LABELS[String(filters.scope || '')] || '全球')
const mapProjectionLabel = computed(() => currentMode.value === '3d' ? '3D 地球' : '2D 地图')
const routeCommodityLabel = computed(() => commodityOptions.value.find(option => option.value === routeCommodity.value)?.label || routeCommodity.value || '综合物资')

const visibleLayerCount = computed(() => layerStats.value.filter(layer => layer.visible && layer.id !== 'base' && layer.role !== 'auxiliary' && layer.role !== 'information').length)
const selectableLayers = computed(() => layerStats.value.filter(layer => (
  layer.id !== 'base' && (!layer.modes || layer.modes.includes(currentMode.value))
)))
const layerGroups = computed(() => MAP_LAYER_GROUPS
  .map(group => ({
    ...group,
    layers: selectableLayers.value.filter(layer => group.layerIds.includes(layer.id)),
    activeCount: selectableLayers.value.filter(layer => group.layerIds.includes(layer.id) && layer.visible).length,
  }))
  .filter(group => group.layers.length))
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
function formatWeatherLegend(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '暂无'
  return `${Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} ${weatherMetric.value === 'precipitation' ? 'mm' : '°C'}`
}
const layerDetails = computed(() => Object.entries(layerDataMeta.value)
  .map(([id, meta]) => {
    const layer = layerStats.value.find(item => item.id === id) || MAP_LAYER_CATALOG.find(item => item.id === id)
    const status = meta?.status || 'unknown'
    return {
      id,
      label: layer?.label || id,
      statusLabel: status === 'available' ? '可用' : status === 'degraded' ? '部分来源降级' : status === 'cached' ? '使用缓存' : status === 'warming' ? '后台采集中' : status === 'disabled' ? '已禁用' : status === 'empty' ? (id === 'news-event' ? '暂无资讯' : '无真实记录') : status === 'unavailable' ? (id === 'news-event' ? '资讯服务不可用' : '数据库不可用') : status === 'no_history' ? '无历史数据' : status,
      provider: meta?.dataMode === 'local-snapshot' ? '本机验证快照' : meta?.provider || (id === 'news-event' ? '外部资讯服务' : 'MySQL'),
      sourceProvider: meta?.sourceProvider || null,
      count: Number(id === 'news-event' ? (meta?.clusterCount ?? meta?.count) : (meta?.count || 0)),
      updatedAt: meta?.updatedAt ? String(meta.updatedAt).slice(0, 19).replace('T', ' ') : null,
      dataMode: meta?.dataMode || null,
      snapshotGeneratedAt: meta?.snapshotGeneratedAt || null,
      snapshotAgeSeconds: meta?.snapshotAgeSeconds ?? null,
      warningLevel: meta?.warningLevel || null,
      scope: id === 'news-event'
        ? `近 ${newsDays.value} 天 · ${meta?.totalCount ?? 0} 条资讯 · ${meta?.clusterCount ?? 0} 个聚合位置 · 已定位 ${meta?.locatedCount ?? 0}`
        : [meta?.filters?.country ? `国家 ${meta.filters.country}` : '', meta?.filters?.province ? `省级 ${meta.filters.province}` : '', meta?.filters?.bbox ? `边界框 ${meta.filters.bbox}` : '全球/未限定'].filter(Boolean).join(' · '),
      selectedMetric: meta?.selectedMetric,
      legend: meta?.legend || null,
      disabledReason: meta?.disabledReason,
      warnings: (meta?.warningDetails || meta?.warnings || []).map(item => typeof item === 'string' ? item : item.message).filter(Boolean),
      providerRuns: meta?.providerRuns || meta?.providerState?.runs || [],
    }
  })
  .sort((left, right) => left.id.localeCompare(right.id)))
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
  if (!layerStats.value.find(layer => layer.id === 'trade-route')?.visible) return ''
  const meta = layerDataMeta.value['trade-route']
  const stats = meta?.mappingStats
  if (!meta || !stats) return ''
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
  const records = visible.reduce((sum, layer) => sum + Number(layer.id === 'news-event'
    ? (layerDataMeta.value[layer.id]?.totalCount || 0)
    : (layerDataMeta.value[layer.id]?.count || 0)), 0)
  const latest = visible.map(layer => layerDataMeta.value[layer.id]?.updatedAt).filter(Boolean).sort().at(-1)
  const summaryCommodity = currentMode.value === '2d' ? routeCommodity.value : filters.commodity
  return {
    title: currentMode.value === '2d'
      ? '二维物资飞线态势'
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

function resizeGlobeRenderer() {
  viewer?.resize?.()
  viewer?.scene?.requestRender?.()
  return getGlobeBounds()
}

function fitGlobeToRadius() {
  return getGlobeBounds()
}

function setCesiumSceneStyle() {
  if (!viewer) return
  const scene = viewer.scene
  scene.backgroundColor = Cesium.Color.fromCssColorString('#040d21')
  scene.skyBox = undefined
  if (scene.skyAtmosphere) scene.skyAtmosphere.show = false
  if (scene.fog) scene.fog.enabled = false
  if (scene.globe) {
    scene.globe.baseColor = Cesium.Color.fromCssColorString('#061935')
    scene.globe.enableLighting = false
    scene.globe.depthTestAgainstTerrain = true
  }
  if (scene.screenSpaceCameraController) scene.screenSpaceCameraController.enableCollisionDetection = false
  scene.highDynamicRange = false
  if (scene.postProcessStages?.fxaa) scene.postProcessStages.fxaa.enabled = false
  viewer.resolutionScale = Math.min(window.devicePixelRatio || 1, 1.5)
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
  layer.brightness = 0.82
  layer.contrast = 1.08
  layer.saturation = 0.82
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
    skyAtmosphere: false,
    scene3DOnly: false,
    shouldAnimate: true,
    requestRenderMode: true,
    maximumRenderTimeChange: Number.POSITIVE_INFINITY,
    msaaSamples: 1,
    contextOptions: {
      webgl: {
        alpha: false,
        antialias: false,
        powerPreference: 'low-power',
      },
    },
  })
  addSatelliteImagery()
  setCesiumSceneStyle()
  viewer.camera.setView({
    destination: Cesium.Cartesian3.fromDegrees(105, 26, INITIAL_GLOBE_CAMERA_HEIGHT),
    orientation: {
      heading: 0,
      // Keep the initial 3D view aligned with Cesium's morphTo3D result.
      // A slight -88° tilt shifts the projected globe downward on first load.
      pitch: Cesium.Math.toRadians(-90),
      roll: 0,
    },
  })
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
  screenHandler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas)
  screenHandler.setInputAction((movement) => {
  const meta = getPickedEntityMeta(viewer.scene.pick(movement.position))
    if (!meta) return
    activeEntity.value = buildEntityInsight(meta)
    hoverEntity.value = null
    if (meta.entityType === 'country') focusCountry(meta.name)
  }, Cesium.ScreenSpaceEventType.LEFT_CLICK)
  screenHandler.setInputAction((movement) => {
    const meta = getPickedEntityMeta(viewer.scene.pick(movement.endPosition))
    if (!meta || activeEntity.value) {
      scheduleHoverClose()
      return
    }
    cancelHoverClose()
    updateHoverPopupPosition(movement.endPosition)
    const insight = buildEntityInsight(meta)
    hoverEntity.value = insight
      ? { entityType: insight.entityType, name: insight.name, subtitle: insight.subtitle, metrics: insight.metrics?.slice(0, 4), preview: insight.status }
      : { entityType: meta.entityType, name: meta.name, preview: meta.metric || meta.status || '点击查看详情' }
  }, Cesium.ScreenSpaceEventType.MOUSE_MOVE)
}

function updateHoverPopupPosition(screenPosition) {
  if (!globeRef.value || !screenPosition) return
  const rect = globeRef.value.getBoundingClientRect()
  const popupWidth = 286
  const popupHeight = 130
  const pointerX = screenPosition.x
  const pointerY = screenPosition.y
  const left = pointerX + popupWidth + 18 > rect.width ? pointerX - popupWidth - 14 : pointerX + 14
  const top = pointerY + popupHeight + 18 > rect.height ? pointerY - popupHeight - 14 : pointerY + 14
  hoverPopupPosition.value = {
    left: Math.max(8, Math.min(left, Math.max(8, rect.width - popupWidth - 8))),
    top: Math.max(8, Math.min(top, Math.max(8, rect.height - popupHeight - 8))),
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
  hoverClearTimer = window.setTimeout(() => {
    hoverClearTimer = null
    hoverEntity.value = null
  }, 900)
}

function clearEntity() {
  cancelHoverClose()
  activeEntity.value = null
  hoverEntity.value = null
}

function toggleLayerGroup(groupId) {
  expandedLayerGroups.value = {
    ...expandedLayerGroups.value,
    [groupId]: !expandedLayerGroups.value[groupId],
  }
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
    showLayerActionMessage(`已切换飞线物资：${routeCommodityLabel.value}`)
  }
}

function toggleNewsFeed() {
  newsFeedOpen.value = !newsFeedOpen.value
}

function openNewsSourceDrawer() {
  newsSourceDrawerOpen.value = true
}

function ensureRouteCommodity() {
  if (routeCommodityInitialized.value) return
  const fallback = commodityOptions.value.find(option => option.value === filters.commodity)?.value
    || commodityOptions.value[0]?.value
    || 'corn'
  routeCommodity.value = fallback
  routeCommodityInitialized.value = true
}

function currentMapFilters() {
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
    country: isFlatMap ? undefined : country,
    province: undefined,
    bbox: undefined,
    riskLevel: undefined,
    measure: isFlatMap ? 'value' : routeMeasure.value,
    includeRouteMetrics: isFlatMap,
    weatherMetric: weatherMetric.value,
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
  }
}

function entityTypeLabel(type) {
  return {
    route: '航线详情',
    node: '节点详情',
    warehouse: '仓储节点',
    city: '城市溯源节点',
    port: '口岸溯源节点',
    country: '国家概览',
    province: '省级区域',
    risk: '风险事件',
    inventory: '库存节点',
    weather: '气象信息',
    price: '价格区域',
    'supply-demand': '供需区域',
    production: '生产能力',
    'news-event': '资讯事件',
  }[type] || '态势详情'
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
      source: entity.source,
      sourceUrl: entity.sourceUrl || entity.source_url || entity.url,
      publishedAt: entity.publishedAt,
      evidence: entity.evidenceIds?.length ? `证据 ID：${entity.evidenceIds.join('、')}` : '暂无证据 ID',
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
      entityType: 'route',
      name: entity.name || `${entity.from?.name || '来源'} → ${entity.to?.name || '目的地'}`,
      subtitle: entity.subtitle || `${entity.commodityLabel || routeCommodityLabel.value} · ${currentMode.value === '2d' ? '最新可用' : filters.time}`,
      metrics: [
        { label: '实物数量', value: formatRouteMetric(quantity, quantityUnit) },
        { label: '贸易金额', value: formatRouteMetric(tradeValue, tradeValueUnit) },
        { label: '状态', value: entity.status || '稳定' },
        ...(entity.mappingLabel ? [{ label: '定位口径', value: entity.mappingLabel }] : []),
        ...(entity.routeSource ? [{ label: '线路来源', value: entity.routeSource === 'customs_port' ? '海关口岸明细' : entity.routeSource === 'customs_province' ? '海关注册省份汇总' : entity.routeSource === 'warehouse' ? '仓储分配' : entity.routeSource === 'natural_gas_aggregate' ? '天然气国家级流向示意' : '城市/口岸溯源' }] : []),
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

function focusCountry(name) {
  if (!viewer || !name) return
  const isChina = /中国|China/i.test(name)
  const destination = isChina
    ? Cesium.Cartesian3.fromDegrees(104.2, 35.8, 5200000)
    : Cesium.Cartesian3.fromDegrees(0, 25, 18000000)
  viewer.camera.flyTo({ destination, duration: 0.85 })
}

function selectNewsItem(item) {
  const insight = buildEntityInsight({ ...item, entityType: 'news-event' })
  if (!insight) return
  activeEntity.value = insight
  hoverEntity.value = null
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
    if (layerId === 'news-event') {
      if (target.visible) newsFeedOpen.value = false
      else {
        newsFeedOpen.value = true
      }
      newsLoading.value = false
    }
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
  showLayerActionMessage(normalized === 'full' ? '已显示全部贸易飞线' : '已显示流量最大的 10 条飞线')
}

function setRouteMeasure(measure) {
  const normalized = measure === 'value' ? 'value' : 'quantity'
  if (routeMeasure.value === normalized) return
  routeMeasure.value = normalized
  clearEntity()
  clearMapLayerCache()
  showLayerActionMessage(normalized === 'value' ? '已切换到贸易金额口径' : '已切换到实物数量口径')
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

async function refreshLayers() {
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
  const newsVisible = layerStats.value.some(layer => layer.id === 'news-event' && layer.visible && layer.modes?.includes(currentMode.value))
  if (newsVisible) newsLoading.value = true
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
    await layerRegistry.update(currentMapFilters())
    if (requestId === layerRequest) layerStats.value = layerRegistry.getCatalog()
  } catch (error) {
    console.warn('地图真实数据刷新失败:', error)
  } finally {
    if (requestId === layerRequest) newsLoading.value = false
  }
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

function scheduleRefreshLayers() {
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
    void refreshLayers()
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
  if (layerDockTransitionTimer !== null) {
    window.clearTimeout(layerDockTransitionTimer)
    layerDockTransitionTimer = null
  }
  // Keep the dock mounted at the current mode's position for one render
  // before changing the mode class, so its position can animate between the
  // centre-map (3D) and viewport-edge (2D) placements.
  layerPanelOpen.value = true
  await nextTick()
  if (globeDestroyed) return
  currentMode.value = normalized
  if (normalized === '2d') ensureRouteCommodity()
  if (normalized === '3d') {
    newsFeedOpen.value = false
    newsSourceDrawerOpen.value = false
  }
  if (normalized === '3d') {
    layerDockTransitionTimer = window.setTimeout(() => {
      layerDockTransitionTimer = null
      if (currentMode.value === '3d') layerPanelOpen.value = false
    }, LAYER_DOCK_TRANSITION_MS)
  }
  // Details belong to the layer set of the mode where they were opened;
  // otherwise a 2D-only chart card could remain floating over the 3D globe.
  activeEntity.value = null
  hoverEntity.value = null
  layerRegistry?.setMode?.(normalized)
  if (normalized === '2d') void refreshScopedLayer('trade-route')
  // Keep the visible layer set intact across projections. Projection changes
  // do not alter the user's independently selected layer visibility.
  if (viewer) {
    if (normalized === '2d') viewer.scene.morphTo2D(0.8)
    else viewer.scene.morphTo3D(0.8)
    viewer.scene.requestRender?.()
  }
  emit('mode-change', normalized)
  await nextTick()
  emit('ready', getGlobeBounds())
}

function preloadChinaMode() {
  // Compatibility entry retained for the existing pointerenter/focus hooks.
  return loadWorldGeoJSON().catch(() => null)
}

async function initializeGlobe() {
  globeDestroyed = false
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
            updatedAt: payload?.updatedAt || payload?.window?.end || (status === 'available' && currentMode.value === '3d' ? filters.time : null),
            count: items?.length || 0,
            totalCount: payload?.totalCount ?? items?.length ?? 0,
            clusterCount: payload?.clusterCount ?? (layerId === 'news-event' ? items?.length ?? 0 : null),
            locatedCount: payload?.locatedCount ?? (layerId === 'news-event' ? items?.filter(item => Number.isFinite(Number(item?.lon ?? item?.longitude)) && Number.isFinite(Number(item?.lat ?? item?.latitude))).length : items?.length ?? 0),
            locatedClusterCount: payload?.locatedClusterCount ?? (layerId === 'news-event' ? items?.filter(item => Number.isFinite(Number(item?.lon ?? item?.longitude)) && Number.isFinite(Number(item?.lat ?? item?.latitude))).length : null),
            unlocatedCount: payload?.unlocatedCount ?? 0,
            warnings: payload?.warnings || [],
            providerRuns: payload?.providerRuns || payload?.providerState?.runs || [],
            warningDetails: payload?.warningDetails || [],
            availability: payload?.availability || status,
            disabledReason: payload?.disabledReason || null,
            selectedMetric: payload?.selectedMetric || null,
            detailLevel: payload?.detailLevel || null,
            legend: payload?.legend || null,
            filters: payload?.filters || {},
            mappingStats: payload?.mappingStats || null,
          },
        }
      },
    })
    layerRegistry.setMode?.(currentMode.value)
    const [worldGeoJson, provinceGeoJson] = await Promise.all([worldPromise, provincePromise])
    if (globeDestroyed) return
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
      resizeObserver = new ResizeObserver(() => resizeGlobeRenderer())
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
  stopAutoRotation()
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
  watch(() => [filters.time, filters.commodity, filters.period, filters.scope], () => {
    if (currentMode.value === '3d') scheduleRefreshLayers()
  })
  watch(() => [routeCommodity.value, routeMeasure.value], () => {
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
  if (layerMessageTimer !== null) window.clearTimeout(layerMessageTimer)
  if (layerDockTransitionTimer !== null) window.clearTimeout(layerDockTransitionTimer)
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

.globe-insight-layer { position: absolute; inset: 0; z-index: 5; pointer-events: none; color: #dffbff; font-family: 'Microsoft YaHei', 'PingFang SC', sans-serif; }
.globe-context-line { position: absolute; top: 76px; left: 50%; display: flex; align-items: center; gap: 7px; max-width: calc(100% - 36px); padding: 4px 10px; transform: translateX(-50%); color: #8fb9c8; background: rgba(4, 18, 42, 0.46); border-bottom: 1px solid rgba(0, 213, 255, 0.18); font-size: 10px; letter-spacing: 0.4px; white-space: nowrap; backdrop-filter: blur(4px); }
.globe-context-line span:first-child { color: #e8fbff; }
.globe-context-line i { color: #3b7182; font-style: normal; }
.globe-data-status { display: inline-flex; align-items: center; gap: 4px; }
.globe-data-status b { width: 5px; height: 5px; border-radius: 50%; background: #69f0ae; box-shadow: 0 0 7px currentColor; }
.globe-data-status.status-loading b { background: #72d8ff; animation: globe-status-pulse 1.2s ease-in-out infinite; }
.globe-data-status.status-warn b { background: #ffab40; }
@keyframes globe-status-pulse { 50% { opacity: .35; transform: scale(.72); } }
:global(.app-root.flat-mode .globe-context-line) { top: 112px; }
:global(.app-root.flat-mode .globe-mode-badge) { top: 144px; }
:global(.app-root.flat-mode .globe-route-mapping-alert) { top: 173px; }
.globe-mode-badge { position: absolute; top: 108px; left: 50%; transform: translateX(-50%); display: flex; align-items: center; gap: 6px; padding: 3px 9px; border: 1px solid rgba(0, 213, 255, 0.2); border-radius: 99px; color: #7fc8d5; background: rgba(4, 18, 42, 0.36); font-size: 10px; letter-spacing: 0.5px; }
.mode-badge-dot { width: 5px; height: 5px; border-radius: 50%; background: #02fff6; box-shadow: 0 0 8px #02fff6; }
.globe-route-mapping-alert { position: absolute; top: 137px; left: 50%; max-width: min(560px, calc(100% - 36px)); padding: 4px 10px; transform: translateX(-50%); border: 1px solid rgba(255, 171, 64, 0.32); border-radius: 4px; color: #f1c982; background: rgba(52, 32, 9, 0.74); font-size: 10px; line-height: 1.45; text-align: center; }

.globe-layer-trigger { position: fixed; z-index: 20; top: clamp(96px, 15vh, 150px); right: 31%; display: inline-flex; align-items: center; gap: 7px; min-height: 32px; padding: 6px 8px; border: 1px solid rgba(0, 213, 255, 0.28); border-radius: 5px; color: #bfeef5; background: rgba(4, 17, 37, 0.88); box-shadow: 0 0 16px rgba(0, 174, 255, 0.12); font: inherit; font-size: 10px; letter-spacing: 0.5px; cursor: pointer; pointer-events: auto; backdrop-filter: blur(7px); transition: color 0.2s ease, border-color 0.2s ease, background 0.2s ease, box-shadow 0.2s ease; }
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
.globe-layer-dock.is-2d-control { top: clamp(96px, 15vh, 150px); width: 310px; max-height: min(70vh, 620px); }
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
.globe-weather-switch { display: grid; gap: 5px; margin: 0 2px 6px; padding: 6px 3px; border-bottom: 1px solid rgba(0, 180, 255, 0.12); }
.globe-weather-switch > span { color: #6f96a8; font-size: 9px; letter-spacing: 0.5px; }
.globe-weather-switch > div { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 3px; }
.globe-weather-switch button { padding: 4px 2px; border: 1px solid rgba(0, 180, 255, 0.16); border-radius: 3px; color: #6f91a3; background: rgba(4, 32, 61, 0.45); font: inherit; font-size: 9px; cursor: pointer; }
.globe-weather-switch button.active { color: #e9feff; border-color: rgba(0, 229, 255, 0.55); background: rgba(0, 180, 255, 0.18); }
.globe-layer-group { border-top: 1px solid rgba(0, 180, 255, 0.1); }
.globe-layer-group:first-of-type { border-top: none; }
.globe-layer-group-heading { width: 100%; display: grid; grid-template-columns: 1fr auto 12px; align-items: center; gap: 4px; padding: 6px 4px 4px; border: none; color: #8fb9c8; background: transparent; font: inherit; font-size: 9px; text-align: left; cursor: pointer; }
.globe-layer-group-heading:hover { color: #e8fbff; }
.globe-layer-group-heading small { color: #527286; font-family: Consolas, monospace; font-size: 8px; }
.globe-layer-group-heading b { color: #527286; font-size: 12px; font-weight: 400; line-height: 1; transform: rotate(0deg); transition: transform 0.2s ease; }
.globe-layer-group-heading b.expanded { transform: rotate(180deg); }
.globe-layer-group-items { padding-bottom: 3px; }
.globe-layer-item-row { display: flex; align-items: center; gap: 2px; }
.globe-layer-toggle { width: auto; min-width: 0; flex: 1; display: grid; grid-template-columns: 8px minmax(0, 1fr) auto; align-items: center; gap: 6px; padding: 4px; border: none; border-radius: 3px; color: #7795a9; background: transparent; font: inherit; font-size: 10px; text-align: left; cursor: pointer; }
.globe-layer-toggle:hover { color: #e8fbff; background: rgba(0, 180, 255, 0.12); }
.globe-layer-toggle.active { color: #dffbff; }
.globe-layer-toggle.disabled { color: #526a79; cursor: not-allowed; opacity: 0.78; }
.globe-layer-toggle.disabled em { color: #d9a65d; font-style: normal; font-size: 8px; }
.globe-layer-toggle small { color: #54788b; font-family: Consolas, monospace; font-size: 9px; }
.globe-news-layer-action { flex: none; padding: 3px 4px; border: 1px solid rgba(86, 225, 242, .2); border-radius: 3px; color: #74b7c3; background: rgba(0, 130, 180, .08); font: inherit; font-size: 8px; cursor: pointer; }
.globe-news-layer-action:hover { color: #fff; border-color: rgba(86, 225, 242, .55); background: rgba(0, 180, 255, .16); }
.layer-dot { width: 6px; height: 6px; border-radius: 50%; opacity: 0.35; }
.globe-layer-toggle.active .layer-dot { opacity: 1; box-shadow: 0 0 8px currentColor; }
.globe-layer-action-message { margin: 5px 4px 0; padding: 5px 6px; border-left: 2px solid #ffab40; color: #d9c08c; background: rgba(255, 171, 64, 0.08); font-size: 9px; line-height: 1.45; }
.globe-layer-details { margin: 6px 2px 0; padding: 6px 3px 0; border-top: 1px solid rgba(0, 180, 255, 0.12); }
.globe-layer-details-heading { margin-bottom: 4px; color: #8fb9c8; font-size: 9px; letter-spacing: 0.5px; }
.globe-layer-detail { border-top: 1px solid rgba(0, 180, 255, 0.08); color: #7894a2; font-size: 8px; }
.globe-layer-detail summary { display: flex; justify-content: space-between; gap: 5px; padding: 4px 1px; cursor: pointer; list-style: none; }
.globe-layer-detail summary::-webkit-details-marker { display: none; }
.globe-layer-detail summary small { color: #6d9aaa; }
.globe-layer-detail-body { display: grid; gap: 3px; padding: 2px 3px 5px; color: #63808f; line-height: 1.35; }
.globe-layer-footnote { padding: 6px 4px 0; border-top: 1px solid rgba(0, 180, 255, 0.12); color: #527286; font-size: 8px; line-height: 1.5; }

.globe-map-legend { position: fixed; z-index: 20; left: clamp(18px, 2vw, 32px); bottom: 18px; display: grid; grid-template-columns: auto auto; align-items: center; gap: 5px 9px; min-width: 190px; padding: 8px 10px; border: 1px solid rgba(0, 213, 255, 0.18); border-radius: 5px; background: rgba(4, 17, 37, 0.82); color: #8fb9c8; font-size: 9px; pointer-events: none; backdrop-filter: blur(5px); }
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
.globe-hover-hint { position: absolute; left: 50%; bottom: 18px; display: flex; gap: 8px; padding: 5px 9px; transform: translateX(-50%); border: 1px solid rgba(0, 213, 255, 0.2); background: rgba(4, 18, 42, 0.64); color: #a9d6df; font-size: 10px; }
.globe-hover-hint strong { color: #e8fbff; }
.globe-entity-card { position: absolute; left: 14px; bottom: 14px; width: 274px; padding: 10px 11px; border: 1px solid rgba(0, 229, 255, 0.34); border-radius: 5px; background: rgba(4, 17, 37, 0.94); box-shadow: 0 0 18px rgba(0, 174, 255, 0.16); pointer-events: auto; }
.globe-entity-heading > div { display: grid; gap: 2px; }
.globe-entity-heading span { color: #55d9e7; font-size: 9px; letter-spacing: 0.5px; }
.globe-entity-heading strong { color: #f1ffff; font-size: 13px; }
.globe-entity-heading small { color: #83a4b4; font-size: 9px; }
.globe-entity-heading button { border: none; color: #6d98a8; background: transparent; font-size: 18px; line-height: 1; cursor: pointer; }
.globe-entity-heading button:hover { color: #fff; }
.globe-entity-status { margin-top: 8px; padding-top: 7px; border-top: 1px solid rgba(0, 180, 255, 0.12); color: #69f0ae; font-size: 10px; }
.globe-entity-summary { margin: 8px 0 0; color: #a9c6d0; font-size: 10px; line-height: 1.6; }
.globe-entity-source { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 7px; color: #6c8e9c; font-size: 9px; }
.globe-entity-source span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.globe-entity-source a { flex: none; color: #65dbe8; text-decoration: none; }
.globe-entity-source a:hover { color: #fff; text-decoration: underline; }
.globe-entity-evidence { margin-top: 6px; color: #5ca1b2; font-size: 9px; line-height: 1.5; }
.tone-up { color: #ffcc66 !important; }
.tone-down { color: #6dd8ff !important; }
.tone-warn { color: #ff8a65 !important; }
.tone-good { color: #69f0ae !important; }

@media (max-width: 900px) {
  .globe-layer-trigger { top: 78px; right: 8px; }
  .globe-layer-dock { top: 78px; right: 8px; left: auto; bottom: auto; width: 150px; }
  :global(.app-root:not(.detail-mode) .globe-layer-dock) { right: 8px; }
  .globe-layer-dock.is-3d { top: 118px; }
  .globe-layer-dock.is-2d-control { top: auto; right: 8px; bottom: 8px; left: 8px; width: auto; max-height: min(64vh, 560px); }
  .globe-layer-dock.is-2d-control.has-map-legend { bottom: 124px; max-height: min(calc(100vh - 212px), 560px); }
  .globe-context-line { top: 164px; max-width: calc(100% - 16px); }
  .globe-mode-badge { top: 196px; }
  .globe-route-mapping-alert { top: 224px; max-width: calc(100% - 16px); }
  :global(.app-root.flat-mode .globe-route-mapping-alert) { top: 253px; }
  .globe-entity-card { left: 8px; bottom: 8px; width: min(274px, calc(100% - 16px)); }
  .globe-map-legend { left: 8px; bottom: 8px; min-width: 160px; }
}
</style>
