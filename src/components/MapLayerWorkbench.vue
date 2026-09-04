<template>
  <section class="map-layer-workbench" aria-labelledby="map-layer-workbench-title">
    <header class="map-layer-heading">
      <div>
        <span class="map-layer-eyebrow">MAP DATA LAYERS</span>
        <h2 id="map-layer-workbench-title">{{ workbenchTitle }}</h2>
        <p>{{ workbenchDescription }}</p>
      </div>
      <div class="map-layer-total">
        <strong>{{ formatCount(totalLayerObjects) }}</strong>
        <span>当前图层对象</span>
      </div>
    </header>

    <div class="map-layer-toolbar">
      <div v-if="!layerId" class="map-layer-tabs" role="tablist" aria-label="地图数据图层">
        <button
          type="button"
          role="tab"
          :aria-selected="selectedLayerId === 'all'"
          :class="{ active: selectedLayerId === 'all' }"
          @click="selectLayer('all')"
        >全部图层</button>
        <button
          v-for="layer in layerStates"
          :key="layer.id"
          type="button"
          role="tab"
          :aria-selected="selectedLayerId === layer.id"
          :class="{ active: selectedLayerId === layer.id }"
          @click="selectLayer(layer.id)"
        >
          <i class="map-layer-tab-dot" :style="{ background: layer.color }"></i>
          <span>{{ layer.label }}</span>
          <em>{{ layer.id === 'base' ? '参照' : formatCount(layer.count) }}</em>
        </button>
      </div>
      <div class="map-layer-toolbar-actions">
        <span class="map-layer-toolbar-context">{{ selectedCommodityLabel }} · {{ selectedYearLabel }}</span>
        <span class="map-layer-last-loaded">更新 {{ lastLoadedLabel }}</span>
        <button type="button" class="map-layer-refresh" :disabled="loading" @click="refreshLayers">
          {{ loading ? '读取中…' : '刷新图层' }}
        </button>
      </div>
    </div>

    <div v-if="globalWarnings.length" class="map-layer-warnings" role="status">
      <span v-for="warning in globalWarnings" :key="warning">{{ warning }}</span>
    </div>

    <div v-if="loading && !hasLoaded" class="map-layer-state" role="status">
      <span class="map-layer-loading-orb"></span>
      <strong>正在并行读取地图数据图层…</strong>
      <small>贸易、风险、工业地点和资讯将使用当前工作台筛选条件。</small>
    </div>

    <template v-else-if="selectedLayerId === 'all'">
      <div class="map-layer-card-grid">
        <article
          v-for="layer in layerStates"
          :key="`map-layer-card-${layer.id}`"
          class="map-layer-card"
          :class="[`map-layer-card-${layer.id}`, { 'is-error': layer.state === 'error', 'is-empty': layer.state === 'empty' }]"
        >
          <header class="map-layer-card-heading">
            <div class="map-layer-card-title">
              <span class="map-layer-card-icon" :style="{ color: layer.color, borderColor: `${layer.color}66` }">{{ layer.icon }}</span>
              <div>
                <h3>{{ layer.label }}</h3>
                <p>{{ layer.description }}</p>
              </div>
            </div>
            <span class="map-layer-status" :class="`status-${layer.state}`">{{ layer.stateLabel }}</span>
          </header>

          <div class="map-layer-card-count">
            <strong>{{ layer.id === 'base' ? '空间参照' : formatCount(layer.count) }}</strong>
            <span>{{ layer.countLabel }}</span>
          </div>

          <div class="map-layer-metrics">
            <span v-for="metric in layer.metrics" :key="`${layer.id}-${metric.label}`">
              <b>{{ metric.label }}</b>
              <strong>{{ metric.value }}</strong>
            </span>
          </div>

          <div v-if="layer.topItems.length" class="map-layer-top-items">
            <div class="map-layer-subheading"><span>代表性记录</span><small>TOP {{ layer.topItems.length }}</small></div>
            <button
              v-for="item in layer.topItems"
              :key="`${layer.id}-${item.key}`"
              type="button"
              class="map-layer-top-item"
              @click="selectLayer(layer.id)"
            >
              <span class="map-layer-item-name">{{ item.name }}</span>
              <small>{{ item.detail }}</small>
            </button>
          </div>
          <div v-else class="map-layer-card-empty">{{ layer.emptyLabel }}</div>

          <button type="button" class="map-layer-detail-link" @click="selectLayer(layer.id)">
            {{ layer.id === 'base' ? '查看图层说明' : '查看图层明细' }} <span aria-hidden="true">→</span>
          </button>
        </article>
      </div>
    </template>

    <article v-else-if="activeLayer" class="map-layer-detail-panel" :class="`map-layer-detail-${activeLayer.id}`">
      <header class="map-layer-detail-heading">
        <div class="map-layer-card-title">
          <span class="map-layer-card-icon" :style="{ color: activeLayer.color, borderColor: `${activeLayer.color}66` }">{{ activeLayer.icon }}</span>
          <div>
            <span class="map-layer-eyebrow">{{ activeLayer.id.toUpperCase() }}</span>
            <h2>{{ activeLayer.label }}</h2>
            <p>{{ activeLayer.description }}</p>
          </div>
        </div>
        <div class="map-layer-detail-actions">
          <span class="map-layer-status" :class="`status-${activeLayer.state}`">{{ activeLayer.stateLabel }}</span>
          <button v-if="!layerId" type="button" class="map-layer-back" @click="selectLayer('all')">← 全部图层</button>
        </div>
      </header>

      <div class="map-layer-detail-metrics">
        <div class="map-layer-detail-total">
          <strong>{{ activeLayer.id === 'base' ? '—' : formatCount(activeLayer.count) }}</strong>
          <span>{{ activeLayer.countLabel }}</span>
        </div>
        <span v-for="metric in activeLayer.metrics" :key="`detail-${activeLayer.id}-${metric.label}`">
          <b>{{ metric.label }}</b>
          <strong>{{ metric.value }}</strong>
        </span>
      </div>

      <div v-if="activeLayer.id === 'base'" class="map-layer-reference-note">
        <span class="map-layer-reference-glyph">⌖</span>
        <div>
          <strong>行政边界是空间参照层</strong>
          <p>它不产生独立的业务记录或统计数量，负责为贸易、风险、工业地点和资讯提供地理背景。</p>
        </div>
      </div>
      <div v-else-if="activeLayer.error" class="map-layer-state map-layer-state-inline" role="alert">
        <strong>{{ activeLayer.error }}</strong>
        <button type="button" @click="refreshLayer(activeLayer.id)">重试</button>
      </div>
      <div v-else-if="!activeLayer.items.length" class="map-layer-state map-layer-state-inline">
        <strong>{{ activeLayer.emptyLabel }}</strong>
        <small>当前筛选下接口没有返回可展示记录。</small>
      </div>
      <div v-else class="map-layer-table-wrap">
          <div class="map-layer-table-caption">
          <span>明细记录</span>
          <small v-if="isIndustryLocationLayer(activeLayer.id)">显示前 {{ detailItems.length }} 个代表点 · 覆盖 {{ formatCount(activeLayer.payload?.representedCount || 0) }} 条源记录</small>
          <small v-else>显示前 {{ detailItems.length }} 条 · 坐标和来源字段沿用地图数据接口</small>
        </div>
        <table class="map-layer-table">
          <thead>
            <tr><th>#</th><th>名称</th><th>位置 / 范围</th><th>指标 / 状态</th><th>来源</th></tr>
          </thead>
          <tbody>
            <tr v-for="(item, index) in detailItems" :key="`${activeLayer.id}-${item.id || item.recordId || index}`">
              <td>{{ index + 1 }}</td>
              <td><strong>{{ itemName(activeLayer.id, item) }}</strong></td>
              <td>{{ itemLocation(activeLayer.id, item) }}</td>
              <td><span class="map-layer-table-value">{{ itemValue(activeLayer.id, item) }}</span></td>
              <td>{{ itemSource(item) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="activeLayer.payload?.warnings?.length" class="map-layer-detail-warnings">
        <span v-for="warning in activeLayer.payload.warnings" :key="warning">{{ warning }}</span>
      </div>
    </article>
  </section>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { clearMapLayerCache, fetchMapLayer } from '../map/mapApi.js'
import { industryLocationGroupForLayer, isIndustryLocationLayer } from '../map/layerRegistry.js'
import { useDashboardFilters } from '../state/dashboardFilters.js'
import { useNewsSources } from '../state/newsSources.js'

const props = defineProps({
  active: { type: Boolean, default: false },
  layerId: { type: String, default: null },
})

const { filters, selectedCommodity } = useDashboardFilters()
const {
  newsDays,
  enabledProviderIds: newsProviderIds,
  enabledFeeds: newsFeeds,
  paidTrigger: newsPaidTrigger,
} = useNewsSources()
const selectedLayerId = ref(props.layerId || 'all')
const payloads = ref({})
const errors = ref({})
const loading = ref(false)
const hasLoaded = ref(false)
const lastLoadedAt = ref(null)
let requestSequence = 0

const LAYER_DEFINITIONS = Object.freeze([
  { id: 'base', label: '行政边界', icon: '⌖', color: '#17477c', description: '提供国家和区域边界，用于空间定位和范围参照。', countLabel: '空间参照层', emptyLabel: '行政边界不产生独立业务记录。', reference: true },
  { id: 'trade-route', label: '贸易航线', icon: '⇄', color: '#02fff6', description: '查看物资来源、目的地、贸易金额和实物数量。', countLabel: '条航线', emptyLabel: '当前年份和物资没有可定位的贸易航线。' },
  { id: 'risk', label: '灾害风险', icon: '◌', color: '#ff5252', description: '查看 GDACS 灾害事件、风险等级和告警分数。', countLabel: '个风险事件', emptyLabel: '当前风险窗口没有可定位的灾害事件。' },
  { id: 'mineral-location', label: '矿产地点', icon: '◇', color: '#b388ff', description: '查看来源可追溯的矿山和矿区地点。', countLabel: '条源记录', emptyLabel: '当前没有已导入且可定位的矿产地点。' },
  { id: 'port-location', label: '港口地点', icon: '⚓', color: '#5cc8ff', description: '查看来源可追溯的港口地点。', countLabel: '条源记录', emptyLabel: '当前没有已导入且可定位的港口地点。' },
  { id: 'news-event', label: '资讯事件', icon: '▤', color: '#ff72b6', description: '查看资讯聚合事件、文章数量、定位范围和来源。', countLabel: '个资讯位置', emptyLabel: '当前资讯窗口没有可展示的事件。' },
])

const selectedYear = computed(() => {
  const value = String(filters.time || '')
  const year = Number(value)
  return Number.isFinite(year) && year >= 1900 ? year : new Date().getFullYear()
})
const selectedYearLabel = computed(() => {
  if (isIndustryLocationLayer(props.layerId || selectedLayerId.value)) return '固定 2025/2026'
  return String(filters.time || '').toLowerCase() === 'all' ? '最新年份' : `${selectedYear.value}年`
})
const selectedCommodityLabel = computed(() => selectedCommodity.value?.label || filters.commodity || '综合物资')

function layerItems(payload) {
  return Array.isArray(payload?.items) ? payload.items : []
}

function finiteValues(items, getter) {
  return items.map(getter).map(Number).filter(Number.isFinite)
}

function sumValues(values) {
  return values.reduce((sum, value) => sum + value, 0)
}

function formatCount(value) {
  const numeric = Number(value)
  return Number.isFinite(numeric) ? numeric.toLocaleString('zh-CN', { maximumFractionDigits: 0 }) : '—'
}

function formatNumber(value) {
  const numeric = Number(value)
  return Number.isFinite(numeric)
    ? numeric.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
    : '暂无'
}

function formatMetric(value, unit = '') {
  if (value === null || value === undefined || value === '') return '暂无'
  const numeric = Number(value)
  const formatted = Number.isFinite(numeric) ? formatNumber(numeric) : String(value)
  return `${formatted}${unit ? ` ${unit}` : ''}`.trim()
}

function riskLevelLabel(value) {
  return {
    red: '红色',
    orange: '橙色',
    yellow: '黄色',
    green: '绿色',
    high: '高风险',
    medium: '中风险',
    low: '低风险',
  }[String(value || '').toLowerCase()] || value || '未分级'
}

function routeValue(item, field, fallbackFields = []) {
  const value = item?.[field] ?? fallbackFields.map(key => item?.[key]).find(candidate => candidate !== null && candidate !== undefined)
  return Number(value)
}

function layerCount(definition, payload, items) {
  if (definition.reference) return 0
  if (definition.id === 'trade-route' && payload?.representation === 'pipeline_network') {
    return Number(payload.pipelineStats?.pipelineCount ?? items.length)
  }
  if (isIndustryLocationLayer(definition.id)) {
    // The workbench headline is the complete source catalogue. The metrics
    // below separately expose the bounded representative-point sample.
    return Number(payload?.totalCount ?? items.length)
  }
  if (definition.id === 'news-event') return Number(payload?.clusterCount ?? payload?.count ?? items.length)
  return items.length
}

function layerMetrics(definition, payload, items) {
  if (definition.reference) return [{ label: '用途', value: '空间参照' }]

  if (definition.id === 'trade-route') {
    if (payload?.representation === 'pipeline_network') {
      return [
        { label: '管线', value: formatCount(payload.pipelineStats?.pipelineCount ?? items.length) },
        { label: '节点', value: formatCount(payload.pipelineStats?.nodeCount) },
        { label: '跨境管线', value: formatCount(payload.pipelineStats?.crossBorderPipelineCount) },
      ]
    }
    const quantities = finiteValues(items, item => routeValue(item, 'quantity', ['amount', 'value']))
    const values = finiteValues(items, item => routeValue(item, 'tradeValue', ['amount', 'value']))
    const quantityUnit = items.find(item => item?.quantityUnit || item?.unit)?.quantityUnit || items.find(item => item?.unit)?.unit || ''
    const valueUnit = items.find(item => item?.tradeValueUnit || item?.unit)?.tradeValueUnit || items.find(item => item?.unit)?.unit || ''
    return [
      { label: '航线', value: formatCount(items.length) },
      { label: '贸易金额', value: values.length ? formatMetric(sumValues(values), valueUnit) : '暂无' },
      { label: '实物量', value: quantities.length ? formatMetric(sumValues(quantities), quantityUnit) : '暂无' },
    ]
  }

  if (definition.id === 'risk') {
    const counts = ['red', 'orange', 'yellow', 'green'].map(level => ({ label: riskLevelLabel(level), value: formatCount(items.filter(item => String(item?.riskLevel || '').toLowerCase() === level).length) }))
    return [{ label: '总计', value: formatCount(items.length) }, ...counts.slice(0, 2)]
  }

  if (isIndustryLocationLayer(definition.id)) {
    const representedCount = Number(payload?.representedCount ?? items.reduce((sum, item) => sum + Number(item?.representedCount || 1), 0))
    return [
      { label: '代表点', value: formatCount(items.length) },
      { label: '覆盖源记录', value: formatCount(representedCount) },
      { label: '已定位', value: formatCount(payload?.locatedCount ?? items.filter(item => item?.lon != null && item?.lat != null).length) },
      { label: '来源', value: formatCount(new Set(items.map(item => item?.source).filter(Boolean)).size) },
    ]
  }

  if (definition.id === 'news-event') {
    const articleCount = Number(payload?.totalCount ?? items.reduce((sum, item) => sum + Number(item?.articleCount || 1), 0))
    return [
      { label: '文章', value: formatCount(articleCount) },
      { label: '聚合位置', value: formatCount(payload?.clusterCount ?? items.length) },
      { label: '已定位', value: formatCount(payload?.locatedCount ?? items.filter(item => item?.lon != null && item?.lat != null).length) },
    ]
  }

  return []
}

function itemName(layerId, item) {
  if (layerId === 'news-event') return item?.title || item?.name || '未命名资讯'
  if (layerId === 'trade-route' && !item?.name) return `${item?.from?.name || '来源'} → ${item?.to?.name || '目的地'}`
  return item?.name || item?.locationName || item?.regionName || '未命名记录'
}

function itemLocation(layerId, item) {
  if (layerId === 'trade-route') return [item?.from?.name, item?.to?.name].filter(Boolean).join(' → ') || item?.subtitle || '空间位置未注明'
  if (isIndustryLocationLayer(layerId)) return [item?.country, item?.locationType].filter(Boolean).join(' · ') || '位置未注明'
  if (layerId === 'news-event') return item?.regionName || item?.country || item?.location || '未识别位置'
  if (layerId === 'risk') return item?.subtitle || item?.country || item?.iso3 || '全球'
  return item?.regionName || item?.country || item?.subtitle || '全球'
}

function itemValue(layerId, item) {
  if (layerId === 'trade-route') {
    if (item?.entityType === 'pipeline') return item?.status || '官方主干管网示意'
    const value = routeValue(item, 'tradeValue', ['amount', 'value'])
    return Number.isFinite(value) ? formatMetric(value, item?.tradeValueUnit || item?.unit) : item?.status || '暂无'
  }
  if (layerId === 'risk') return `${riskLevelLabel(item?.riskLevel || item?.status)} · ${item?.metric || '风险事件'}`
  if (isIndustryLocationLayer(layerId)) {
    const representedCount = Number(item?.representedCount ?? item?.sourceRecordCount ?? 1)
    return `${item?.locationType || item?.metric || '工业地点'} · 代表 ${formatCount(representedCount)} 条源记录`
  }
  if (layerId === 'news-event') return `${formatCount(item?.articleCount || item?.clusterSize || 1)} 篇 · ${item?.publishedAt ? String(item.publishedAt).slice(0, 10) : '时间未知'}`
  return item?.metric || item?.status || '空间记录'
}

function itemSource(item) {
  return item?.source || item?.provider || item?.sourceTable || '公开来源'
}

function topItemsFor(definition, payload, items) {
  if (definition.reference) return []
  let ranked = items.slice()
  if (definition.id === 'risk') {
    const rank = { red: 4, orange: 3, yellow: 2, green: 1 }
    ranked.sort((left, right) => (rank[String(right?.riskLevel || '').toLowerCase()] || 0) - (rank[String(left?.riskLevel || '').toLowerCase()] || 0) || Number(right?.value || 0) - Number(left?.value || 0))
  } else if (definition.id === 'trade-route' && payload?.representation !== 'pipeline_network') {
    ranked.sort((left, right) => routeValue(right, 'tradeValue', ['amount', 'value']) - routeValue(left, 'tradeValue', ['amount', 'value']))
  }
  return ranked.slice(0, 4).map((item, index) => ({
    key: item?.id || item?.recordId || index,
    name: itemName(definition.id, item),
    detail: `${itemLocation(definition.id, item)} · ${itemValue(definition.id, item)}`,
  }))
}

function stateFor(definition, payload, error) {
  if (error) return { state: 'error', stateLabel: '读取失败' }
  if (!payload && loading.value) return { state: 'loading', stateLabel: '读取中' }
  if (definition.reference) return { state: 'reference', stateLabel: '空间参照' }
  if (!payload || payload.status === 'empty') return { state: 'empty', stateLabel: '暂无数据' }
  if (payload.status === 'unavailable') return { state: 'error', stateLabel: '服务不可用' }
  if (['cached', 'degraded', 'warming'].includes(payload.status)) return { state: 'warning', stateLabel: '部分可用' }
  return { state: 'available', stateLabel: '已加载' }
}

const layerStates = computed(() => LAYER_DEFINITIONS.map(definition => {
  const payload = definition.reference ? null : payloads.value[definition.id]
  const error = errors.value[definition.id] || ''
  const items = layerItems(payload)
  return {
    ...definition,
    payload,
    items,
    error,
    count: layerCount(definition, payload, items),
    metrics: layerMetrics(definition, payload, items),
    topItems: topItemsFor(definition, payload, items),
    ...stateFor(definition, payload, error),
  }
}))

const activeLayer = computed(() => layerStates.value.find(layer => layer.id === selectedLayerId.value) || null)
const workbenchTitle = computed(() => activeLayer.value ? `${activeLayer.value.label}分析` : '地图数据图层')
const workbenchDescription = computed(() => activeLayer.value?.description || '按图层查看数量、结构、来源和代表性记录。')
const detailItems = computed(() => activeLayer.value?.items.slice(0, 80) || [])
const totalLayerObjects = computed(() => layerStates.value.reduce((sum, layer) => sum + Number(layer.count || 0), 0))
const globalWarnings = computed(() => [...new Set(layerStates.value.flatMap(layer => Array.isArray(layer.payload?.warnings) ? layer.payload.warnings : []))].slice(0, 5))
const lastLoadedLabel = computed(() => lastLoadedAt.value ? new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit' }).format(lastLoadedAt.value) : '尚未读取')

function requestFilters(layerId) {
  return {
    commodity: filters.commodity,
    year: selectedYear.value,
    riskYear: selectedYear.value,
    measure: 'value',
    includeRouteMetrics: true,
    // A workbench refresh should remain interactive. Full-table country
    // ranking of the 344k-row source exceeds the map request timeout, while
    // the API's totalCount still reports the complete catalogue size.
    industryTopPercent: false,
    industryLocationGroup: industryLocationGroupForLayer(layerId),
    industrySampling: 'overview',
    industryLimit: 600,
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
    layerId,
  }
}

async function loadLayers({ force = false, layerId = null } = {}) {
  const requestedLayerId = layerId || props.layerId || null
  if (!props.active && !requestedLayerId) return
  if (force) clearMapLayerCache()
  const ids = requestedLayerId
    ? [requestedLayerId]
    : LAYER_DEFINITIONS.filter(layer => !layer.reference).map(layer => layer.id)
  const sequence = ++requestSequence
  loading.value = true
  const results = await Promise.allSettled(ids.map(id => fetchMapLayer(id, requestFilters(id))))
  if (sequence !== requestSequence) return

  const nextPayloads = { ...payloads.value }
  const nextErrors = { ...errors.value }
  results.forEach((result, index) => {
    const id = ids[index]
    if (result.status === 'fulfilled') {
      nextPayloads[id] = result.value
      delete nextErrors[id]
    } else {
      nextErrors[id] = String(result.reason?.message || '地图图层读取失败')
    }
  })
  payloads.value = nextPayloads
  errors.value = nextErrors
  loading.value = false
  hasLoaded.value = true
  lastLoadedAt.value = new Date()
}

function selectLayer(layerId) {
  if (props.layerId && layerId !== props.layerId) return
  selectedLayerId.value = layerId
  if (layerId !== 'all' && layerId !== 'base' && !payloads.value[layerId] && !loading.value) {
    void loadLayers({ layerId })
  }
}

function refreshLayers() {
  void loadLayers({ force: true })
}

function refreshLayer(layerId) {
  void loadLayers({ force: true, layerId })
}

watch(() => [filters.time, filters.commodity], () => {
  if (props.active && !isIndustryLocationLayer(props.layerId || selectedLayerId.value)) void loadLayers({ force: true })
})

watch(() => props.layerId, layerId => {
  selectedLayerId.value = layerId || 'all'
  payloads.value = {}
  errors.value = {}
  hasLoaded.value = false
  lastLoadedAt.value = null
  if (props.active) void loadLayers({ force: true, layerId })
})

onMounted(() => {
  if (props.active) void loadLayers()
})
</script>

<style scoped>
.map-layer-workbench { min-width: 0; padding-bottom: 24px; }
.map-layer-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; padding: 3px 0 16px; }
.map-layer-eyebrow { display: block; color: #6c95b9; font-size: 9px; letter-spacing: 1.8px; }
.map-layer-heading h2, .map-layer-detail-heading h2 { margin: 6px 0 0; color: #e7f5ff; font-size: 19px; font-weight: 600; letter-spacing: .8px; }
.map-layer-heading p, .map-layer-detail-heading p { max-width: 760px; margin: 7px 0 0; color: #7895b2; font-size: 11px; line-height: 1.6; }
.map-layer-total { display: flex; min-width: 130px; flex-direction: column; align-items: flex-end; color: #7895b2; font-size: 10px; white-space: nowrap; }
.map-layer-total strong { color: #56e1f2; font-size: 25px; line-height: 1.1; font-variant-numeric: tabular-nums; }
.map-layer-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 14px; padding: 9px; border: 1px solid rgba(96, 141, 184, .16); border-radius: 5px; background: rgba(3, 15, 35, .38); }
.map-layer-tabs { display: flex; min-width: 0; flex-wrap: wrap; gap: 5px; }
.map-layer-tabs button { display: inline-flex; min-height: 29px; align-items: center; gap: 6px; padding: 0 9px; border: 1px solid transparent; border-radius: 4px; background: transparent; color: #7e9bb8; font: inherit; font-size: 10px; cursor: pointer; }
.map-layer-tabs button:hover { border-color: rgba(0, 229, 255, .28); color: #dffaff; }
.map-layer-tabs button.active { border-color: rgba(0, 229, 255, .44); background: rgba(0, 170, 220, .16); color: #e5fbff; box-shadow: inset 0 0 12px rgba(0, 229, 255, .06); }
.map-layer-tabs em { color: #527795; font-size: 9px; font-style: normal; }
.map-layer-tab-dot { width: 6px; height: 6px; border-radius: 50%; box-shadow: 0 0 6px currentColor; }
.map-layer-toolbar-actions { display: flex; flex: 0 0 auto; align-items: center; gap: 10px; }
.map-layer-toolbar-context { color: #6685a2; font-size: 10px; white-space: nowrap; }
.map-layer-last-loaded { color: #5d7b97; font-size: 9px; white-space: nowrap; }
.map-layer-refresh, .map-layer-back { min-height: 29px; padding: 0 10px; border: 1px solid rgba(0, 229, 255, .32); border-radius: 4px; background: rgba(0, 75, 116, .22); color: #8edfea; font: inherit; font-size: 10px; cursor: pointer; }
.map-layer-refresh:hover:not(:disabled), .map-layer-back:hover { border-color: rgba(0, 229, 255, .72); color: #f0feff; }
.map-layer-refresh:disabled { opacity: .58; cursor: wait; }
.map-layer-warnings, .map-layer-detail-warnings { display: grid; gap: 4px; margin-bottom: 13px; padding: 8px 10px; border: 1px solid rgba(255, 209, 102, .24); border-radius: 4px; background: rgba(255, 171, 64, .07); color: #dcb776; font-size: 10px; line-height: 1.45; }
.map-layer-state { display: flex; min-height: 260px; align-items: center; justify-content: center; gap: 8px; flex-direction: column; padding: 35px 18px; border: 1px solid rgba(96, 141, 184, .16); border-radius: 6px; background: linear-gradient(145deg, rgba(14, 43, 78, .48), rgba(6, 21, 47, .64)); color: #8ba8c1; text-align: center; }
.map-layer-state strong { color: #cbeaf3; font-size: 12px; font-weight: 500; }
.map-layer-state small { color: #6686a3; font-size: 10px; }
.map-layer-loading-orb { width: 20px; height: 20px; border: 2px solid rgba(86, 225, 242, .22); border-top-color: #56e1f2; border-radius: 50%; animation: map-layer-spin .9s linear infinite; }
@keyframes map-layer-spin { to { transform: rotate(360deg); } }
.map-layer-card-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.map-layer-card, .map-layer-detail-panel { min-width: 0; padding: 16px; border: 1px solid rgba(96, 141, 184, .16); border-radius: 6px; background: linear-gradient(145deg, rgba(14, 43, 78, .54), rgba(6, 21, 47, .68)); box-shadow: inset 0 1px 0 rgba(0, 229, 255, .035), 0 0 19px rgba(0, 89, 201, .06); }
.map-layer-card:hover { border-color: rgba(86, 225, 242, .28); }
.map-layer-card-base { grid-column: 1 / -1; padding-block: 12px; background: rgba(7, 25, 51, .52); }
.map-layer-card-heading, .map-layer-detail-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.map-layer-card-title { display: flex; min-width: 0; align-items: flex-start; gap: 10px; }
.map-layer-card-icon { display: inline-flex; width: 27px; height: 27px; flex: 0 0 27px; align-items: center; justify-content: center; border: 1px solid; border-radius: 5px; background: rgba(0, 35, 70, .5); font-size: 16px; }
.map-layer-card-title h3 { margin: 0; color: #e2f4ff; font-size: 13px; font-weight: 600; }
.map-layer-card-title p { max-width: 440px; margin: 4px 0 0; color: #718da9; font-size: 10px; line-height: 1.5; }
.map-layer-status { display: inline-flex; flex: 0 0 auto; min-height: 20px; align-items: center; padding: 0 7px; border: 1px solid rgba(105, 177, 202, .18); border-radius: 12px; color: #86acbb; font-size: 9px; white-space: nowrap; }
.map-layer-status::before { width: 5px; height: 5px; margin-right: 5px; border-radius: 50%; background: currentColor; content: ''; }
.status-available { border-color: rgba(105, 240, 174, .3); color: #69f0ae; }
.status-warning { border-color: rgba(255, 171, 64, .32); color: #ffbd72; }
.status-error { border-color: rgba(255, 82, 82, .34); color: #ff9696; }
.status-empty, .status-reference { color: #7590aa; }
.status-loading { color: #72d8ff; }
.map-layer-card-count { display: flex; align-items: baseline; gap: 6px; margin: 15px 0 9px; }
.map-layer-card-count strong { color: #dffaff; font-size: 22px; font-weight: 600; font-variant-numeric: tabular-nums; }
.map-layer-card-count span { color: #6f8da9; font-size: 10px; }
.map-layer-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 5px; margin-bottom: 13px; }
.map-layer-metrics span { display: flex; min-width: 0; flex-direction: column; gap: 4px; padding: 7px 8px; border: 1px solid rgba(96, 141, 184, .1); border-radius: 4px; background: rgba(3, 15, 35, .28); }
.map-layer-metrics b, .map-layer-detail-metrics b { color: #62829f; font-size: 9px; font-weight: 500; }
.map-layer-metrics strong, .map-layer-detail-metrics strong { overflow: hidden; color: #ccecf5; font-size: 11px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; font-variant-numeric: tabular-nums; }
.map-layer-subheading, .map-layer-table-caption { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 5px; color: #86adc2; font-size: 9px; letter-spacing: .5px; }
.map-layer-subheading small, .map-layer-table-caption small { color: #5c7d99; font-size: 9px; letter-spacing: 0; }
.map-layer-top-items { display: grid; gap: 2px; }
.map-layer-top-item { display: flex; min-width: 0; align-items: center; justify-content: space-between; gap: 9px; padding: 6px 5px; border: 0; border-bottom: 1px solid rgba(96, 141, 184, .08); background: transparent; color: #aac8d8; text-align: left; cursor: pointer; }
.map-layer-top-item:hover { background: rgba(0, 180, 255, .08); color: #effcff; }
.map-layer-item-name { overflow: hidden; color: #b9d9e7; font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.map-layer-top-item small { overflow: hidden; flex: 0 0 52%; color: #6989a2; font-size: 9px; text-align: right; text-overflow: ellipsis; white-space: nowrap; }
.map-layer-card-empty { min-height: 57px; padding: 16px 6px; color: #627f9a; font-size: 10px; line-height: 1.5; }
.map-layer-detail-link { margin-top: 11px; padding: 0; border: 0; background: transparent; color: #6fcbd8; font: inherit; font-size: 10px; cursor: pointer; }
.map-layer-detail-link:hover { color: #e6fdff; }
.map-layer-detail-heading { padding-bottom: 15px; border-bottom: 1px solid rgba(96, 141, 184, .12); }
.map-layer-detail-heading .map-layer-eyebrow { margin-bottom: 2px; }
.map-layer-detail-actions { display: flex; align-items: center; gap: 9px; }
.map-layer-detail-metrics { display: flex; align-items: stretch; gap: 8px; padding: 14px 0; }
.map-layer-detail-total { min-width: 140px; padding-right: 14px; border-right: 1px solid rgba(96, 141, 184, .14); }
.map-layer-detail-total strong { display: block; color: #56e1f2; font-size: 25px; font-weight: 600; font-variant-numeric: tabular-nums; }
.map-layer-detail-total span { color: #6c8ba5; font-size: 10px; }
.map-layer-detail-metrics > span { display: flex; min-width: 110px; flex-direction: column; justify-content: center; gap: 5px; padding: 0 11px; border-right: 1px solid rgba(96, 141, 184, .1); }
.map-layer-reference-note { display: flex; align-items: flex-start; gap: 12px; padding: 20px 15px; border: 1px solid rgba(23, 71, 124, .35); border-radius: 5px; background: rgba(23, 71, 124, .12); }
.map-layer-reference-glyph { color: #72a4d2; font-size: 22px; }
.map-layer-reference-note strong { color: #cde8fa; font-size: 12px; }
.map-layer-reference-note p { margin: 6px 0 0; color: #7898b5; font-size: 10px; line-height: 1.65; }
.map-layer-state-inline { min-height: 150px; }
.map-layer-state-inline button { min-height: 27px; padding: 0 10px; border: 1px solid rgba(255, 171, 64, .34); border-radius: 4px; background: rgba(116, 66, 12, .16); color: #ffca83; font: inherit; font-size: 10px; cursor: pointer; }
.map-layer-table-wrap { overflow-x: auto; }
.map-layer-table { width: 100%; border-collapse: collapse; color: #aac7da; font-size: 10px; }
.map-layer-table th, .map-layer-table td { max-width: 270px; padding: 9px 8px; border-top: 1px solid rgba(96, 141, 184, .1); text-align: left; vertical-align: top; }
.map-layer-table th { color: #6686a3; font-size: 9px; font-weight: 500; white-space: nowrap; }
.map-layer-table td:first-child { width: 35px; color: #557693; font-variant-numeric: tabular-nums; }
.map-layer-table td strong { display: block; overflow: hidden; color: #d2edf5; font-size: 10px; font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.map-layer-table-value { color: #94d4dc; line-height: 1.45; }
.map-layer-detail-warnings { margin-top: 13px; margin-bottom: 0; }
@media (max-width: 1080px) {
  .map-layer-toolbar { align-items: stretch; flex-direction: column; }
  .map-layer-toolbar-actions { justify-content: space-between; }
}
@media (max-width: 680px) {
  .map-layer-heading { gap: 10px; }
  .map-layer-heading p { max-width: 240px; }
  .map-layer-total { min-width: 85px; }
  .map-layer-total strong { font-size: 20px; }
  .map-layer-toolbar-actions { align-items: flex-start; flex-wrap: wrap; }
  .map-layer-toolbar-context { width: 100%; }
  .map-layer-card-grid { grid-template-columns: 1fr; }
  .map-layer-card-base { grid-column: auto; }
  .map-layer-detail-heading { gap: 10px; flex-direction: column; }
  .map-layer-detail-actions { justify-content: space-between; width: 100%; }
  .map-layer-detail-metrics { overflow-x: auto; }
  .map-layer-detail-total { min-width: 115px; }
  .map-layer-detail-metrics > span { min-width: 95px; }
  .map-layer-table th, .map-layer-table td { padding-inline: 6px; }
}
</style>
