<template>
  <div class="admin-workspace">
    <aside class="admin-sidebar">
      <div class="brand-block">
        <div class="brand-mark"><span></span><span></span><span></span></div>
        <div>
          <strong>物资智览</strong>
          <small>分析工作台</small>
        </div>
      </div>

      <div class="sidebar-section-label">功能分类</div>
      <nav class="category-nav" aria-label="工作台功能分类">
        <button
          v-for="group in categoryGroups"
          :key="group.id"
          type="button"
          class="category-item"
          :class="{ active: activeCategory === group.id }"
          @pointerenter="prefetchGroup(group)"
          @focus="prefetchGroup(group)"
          @click="selectCategory(group.id)"
        >
          <span class="category-icon">{{ group.icon }}</span>
          <span>{{ group.label }}</span>
          <em>{{ group.id === 'news' ? 'LIVE' : group.mapLayerId ? 'LAYER' : group.id === 'mineral' ? 'FIXED' : group.charts.length }}</em>
        </button>
      </nav>

      <div class="sidebar-divider"></div>
      <button class="sidebar-action" type="button" @click="emit('open-config')">
        <span>▦</span> 首屏图表配置
      </button>
      <button class="sidebar-action ai-action" type="button" @click="emit('open-briefing')">
        <span>✦</span> AI 智能简报
      </button>
      <div class="sidebar-footer">
        <span class="live-dot" :class="`live-dot-${workspaceStatusTone}`"></span>
        <span>{{ activeCategory === 'news' ? '资讯链路' : '数据链路' }}：{{ workspaceDataLabel }}</span>
      </div>
    </aside>

    <main class="admin-main">
      <header class="admin-topbar">
        <div class="breadcrumb">
          <span>分析工作台</span><b>/</b><strong>{{ activeGroup.label }}</strong>
        </div>
        <div class="admin-top-actions">
          <span class="last-sync">更新于 {{ lastUpdate }}</span>
          <button class="back-screen-btn" type="button" @click="emit('back-to-screen')">返回地球大屏</button>
        </div>
      </header>

      <div class="workspace-status" :class="`workspace-status-${workspaceStatusTone}`" role="status" aria-live="polite">
        <span class="workspace-status-dot" aria-hidden="true"></span>
        <strong>{{ activeCategory === 'news' ? '资讯链路' : '数据链路' }}：{{ workspaceDataLabel }}</strong>
        <span>{{ workspaceStatusDetail }}</span>
      </div>

      <section v-if="!['news', 'mineral'].includes(activeCategory)" class="filter-toolbar">
        <div class="filter-group time-filter">
          <span class="filter-label">时间</span>
          <div class="period-switch time-switch" role="group" aria-label="选择年份">
            <button
              v-for="item in timeOptions"
              :key="item.value"
              type="button"
              :class="{ active: filters.time === item.value }"
              @pointerenter="prefetchTime(item.value)"
              @focus="prefetchTime(item.value)"
              @click="selectTime(item.value)"
            >{{ item.label }}</button>
          </div>
        </div>
        <div class="filter-separator"></div>
        <div class="filter-group product-filter">
          <span class="filter-label">产品类型</span>
          <select :value="filters.commodity" aria-label="选择物品" @change="selectCommodity($event.target.value)">
            <option v-for="item in commodityOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
          </select>
        </div>
        <div class="filter-context">
          <span class="context-dot"></span>
          <strong>{{ selectedCommodity.label }}</strong>
          <span>{{ selectedTime.label }}</span>
        </div>
      </section>

      <section class="workspace-heading">
        <div>
          <h1>{{ activeGroup.label }}</h1>
          <p>{{ activeGroup.description }}</p>
        </div>
        <div class="workspace-view-label"><span class="view-pulse"></span>{{ visualLayout.label }}</div>
      </section>

      <section v-if="!['mineral', 'news'].includes(activeCategory) && !isMapLayerCategory" class="metric-strip" aria-label="核心指标摘要">
        <article v-for="metric in metricCards" :key="metric.label" class="metric-card" :class="`metric-${metric.tone}`">
          <div class="metric-card-top"><span>{{ metric.label }}</span><b>{{ metric.icon }}</b></div>
          <strong>{{ metric.value }}</strong>
          <small>{{ metric.detail }}</small>
        </article>
      </section>

      <div v-if="activeCategory === 'news'" class="news-center-panel-host">
        <NewsFeedDrawer
          :open="true"
          :embedded="true"
          :items="newsItems"
          :loading="newsLoading"
          :days="newsDays"
          :status="newsStatus"
          :warnings="newsWarnings"
          :provider-runs="newsProviderRuns"
          :article-count="newsArticleCount"
          :cluster-count="newsClusterCount"
          :located-count="newsLocatedCount"
          :word-cloud="newsWordCloud"
          @configure="newsSourceDrawerOpen = true"
          @refresh="refreshNews"
          @select="openNewsArticle"
        />
      </div>
      <div v-else-if="isMapLayerCategory" class="map-layer-panel-host">
        <MapLayerWorkbench :active="isMapLayerCategory" :layer-id="activeGroup.mapLayerId" />
      </div>
      <div v-else-if="activeCategory === 'mineral'" class="mineral-panel-host">
        <MineralDataPanel />
      </div>
      <div v-else class="analysis-grid" :class="`mode-${visualLayout.mode}`">
        <section
          v-for="item in visualLayout.charts"
          :key="`workspace-chart-${item.id}`"
          class="analysis-cell"
          :class="`span-${item.span}`"
        >
          <DashboardChartSlot
            :chart-id="item.id"
            :request-ids="dashboardSnapshotChartIds"
            :show-id="false"
            @open-detail="emit('open-chart-detail', $event)"
          />
        </section>
      </div>
      <NewsSourceDrawer :open="newsSourceDrawerOpen" @close="newsSourceDrawerOpen = false" />
    </main>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import DashboardChartSlot from './DashboardChartSlot.vue'
import MineralDataPanel from './MineralDataPanel.vue'
import MapLayerWorkbench from './MapLayerWorkbench.vue'
import NewsFeedDrawer from './NewsFeedDrawer.vue'
import NewsSourceDrawer from './NewsSourceDrawer.vue'
import { useDashboardFilters } from '../state/dashboardFilters.js'
import { dashboardSnapshotChartIds } from '../state/dashboardLayout.js'
import { cancelDashboardPrefetches, dashboardChartState, getDashboardChartPayload } from '../state/dashboardChartData.js'
import { dashboardBundleRequestKey } from '../api/dashboardApi.js'
import { useDashboardChartBatch } from '../composables/useDashboardChartBatch.js'
import { clearMapLayerCache, fetchMapLayer, requestNewsRefresh } from '../map/mapApi.js'
import { useNewsSources } from '../state/newsSources.js'

const emit = defineEmits(['back-to-screen', 'open-config', 'open-briefing', 'export-data', 'open-chart-detail'])
const { filters, timeOptions, selectedTime, selectedCommodity, commodityOptions, setTime: setFilterTime, setCommodity: setFilterCommodity } = useDashboardFilters()
const activeCategory = ref('overview')
const lastUpdate = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit' }).format(new Date())
const newsItems = ref([])
const newsMeta = ref({ status: 'empty', warnings: [], providerRuns: [], wordCloud: { status: 'empty', documentCount: 0, terms: [] } })
const newsLoading = ref(false)
const newsSourceDrawerOpen = ref(false)
let newsRequestSequence = 0
const {
  newsDays,
  enabledProviderIds: newsProviderIds,
  enabledFeeds: newsFeeds,
  paidTrigger: newsPaidTrigger,
  configSignature: newsSourceConfigSignature,
} = useNewsSources()

const categoryGroups = [
  { id: 'overview', label: '综合监测', icon: '⌂', description: '快速掌握价格、变化、异常、供需与综合风险', charts: ['C01', 'C02', 'C04', 'C06', 'C11', 'C12'] },
  { id: 'trade', label: '贸易分析', icon: '⇄', description: '分析进出口、贸易流向、来源结构与外部联动', charts: ['C05', 'C06', 'C13', 'C07', 'C09', 'C10'] },
  { id: 'risk', label: '风险决策', icon: '◌', description: '识别历史偏离、价格传导、气象影响与供需压力', charts: ['C14', 'C15', 'C16', 'C17', 'C18', 'C11'] },
  { id: 'map-trade-route', label: '贸易航线', icon: '⇄', description: '查看来源、目的地、贸易金额和实物数量的空间流向', charts: [], mapLayerId: 'trade-route' },
  { id: 'map-risk', label: '灾害风险', icon: '◌', description: '查看 GDACS 灾害事件、风险等级和告警分数', charts: [], mapLayerId: 'risk' },
  { id: 'map-mineral-location', label: '矿产地点', icon: '◇', description: '查看来源可追溯的矿山和矿区地点', charts: [], mapLayerId: 'mineral-location' },
  { id: 'map-port-location', label: '港口地点', icon: '⚓', description: '查看来源可追溯的港口地点', charts: [], mapLayerId: 'port-location' },
  { id: 'map-news-event', label: '资讯事件', icon: '▤', description: '查看资讯聚合事件、文章数量、定位范围和来源', charts: [], mapLayerId: 'news-event' },
  { id: 'news', label: '资讯中心', icon: '▤', description: '汇聚全球资讯、热点词云与 AI 研判，追踪供应链外部变化', charts: [] },
  { id: 'mineral', label: '矿产资源', icon: '◇', description: '查看矿产生产量、储量、国家排名与来源质量', charts: [] },
]

const activeGroup = computed(() => categoryGroups.find(group => group.id === activeCategory.value) || categoryGroups[0])
const isMapLayerCategory = computed(() => Boolean(activeGroup.value.mapLayerId))
// The metric strip and every group read from the same full real-data snapshot.
// Changing the visible group is therefore a client-only operation.
const activeRequestKey = computed(() => dashboardBundleRequestKey(filters, dashboardSnapshotChartIds))
useDashboardChartBatch(filters, dashboardSnapshotChartIds)

function selectCategory(categoryId) {
  activeCategory.value = categoryId
}

function selectTime(value) {
  setFilterTime(value)
  cancelDashboardPrefetches({ preserveKey: dashboardBundleRequestKey(filters, dashboardSnapshotChartIds) })
}

function selectCommodity(value) {
  setFilterCommodity(value)
  cancelDashboardPrefetches({ preserveKey: dashboardBundleRequestKey(filters, dashboardSnapshotChartIds) })
}

function prefetchTime(value) {
  // The active bundle already contains every year. Keep the hook for the
  // selector's pointer/focus events, but deliberately issue no request.
  void value
}

function prefetchGroup(group) {
  // Group/template changes only select cards from the full in-memory payload.
  void group
}

const layoutRecipes = {
  overview: {
    mode: 'overview',
    label: '六图联动 · 综合态势',
    charts: [
      { id: 'C01', span: 7 }, { id: 'C02', span: 5 },
      { id: 'C04', span: 5 }, { id: 'C06', span: 7 },
      { id: 'C11', span: 5 }, { id: 'C12', span: 7 },
    ],
  },
  trade: {
    mode: 'trade',
    label: '六图联动 · 贸易全景',
    charts: [
      { id: 'C05', span: 7 }, { id: 'C06', span: 5 },
      { id: 'C13', span: 8 }, { id: 'C07', span: 4 },
      { id: 'C09', span: 5 }, { id: 'C10', span: 7 },
    ],
  },
  risk: {
    mode: 'risk',
    label: '六图联动 · 风险研判',
    charts: [
      { id: 'C14', span: 8 }, { id: 'C11', span: 4 },
      { id: 'C15', span: 6 }, { id: 'C16', span: 6 },
      { id: 'C17', span: 7 }, { id: 'C18', span: 5 },
    ],
  },
  'map-trade-route': {
    mode: 'map',
    label: '图层模块 · 贸易航线',
    charts: [],
  },
  'map-risk': {
    mode: 'map',
    label: '图层模块 · 灾害风险',
    charts: [],
  },
  'map-mineral-location': {
    mode: 'map',
    label: '图层模块 · 矿产地点',
    charts: [],
  },
  'map-port-location': {
    mode: 'map',
    label: '图层模块 · 港口地点',
    charts: [],
  },
  'map-news-event': {
    mode: 'map',
    label: '图层模块 · 资讯事件',
    charts: [],
  },
  mineral: {
    mode: 'mineral',
    label: '矿产事实 · 来源可追溯',
    charts: [],
  },
  news: {
    mode: 'news',
    label: '资讯流 · AI 分析联动',
    charts: [],
  },
}

const visualLayout = computed(() => {
  return layoutRecipes[activeCategory.value] || layoutRecipes.overview
})

const newsStatus = computed(() => newsMeta.value.status || (newsLoading.value ? 'loading' : 'empty'))
const newsArticleCount = computed(() => Number(newsMeta.value.totalCount ?? newsItems.value.reduce((sum, item) => sum + Number(item?.articleCount || 1), 0)))
const newsClusterCount = computed(() => Number(newsMeta.value.clusterCount ?? newsItems.value.length))
const newsLocatedCount = computed(() => Number(newsMeta.value.locatedCount ?? newsItems.value.reduce((sum, item) => sum + (Number.isFinite(Number(item?.lon ?? item?.longitude)) && Number.isFinite(Number(item?.lat ?? item?.latitude)) ? Number(item?.articleCount || 1) : 0), 0)))
const newsWarnings = computed(() => (Array.isArray(newsMeta.value.warnings) ? newsMeta.value.warnings : []).map(item => typeof item === 'string' ? item : item?.message).filter(Boolean))
const newsProviderRuns = computed(() => newsMeta.value.providerRuns || newsMeta.value.providerState?.runs || [])
const newsWordCloud = computed(() => newsMeta.value.wordCloud || { status: 'empty', documentCount: 0, terms: [] })
const newsDataLabel = computed(() => {
  if (newsLoading.value && !newsItems.value.length) return '正在读取资讯'
  return {
    available: '实时资讯快照',
    cached: '缓存资讯快照',
    degraded: '资讯部分降级',
    warming: '正在采集资讯',
    unavailable: '资讯接口不可用',
    empty: '暂无资讯',
  }[newsStatus.value] || '等待资讯服务确认'
})
const newsStatusTone = computed(() => {
  if (newsLoading.value && !newsItems.value.length) return 'loading'
  if (newsStatus.value === 'unavailable') return 'error'
  if (['cached', 'degraded', 'warming'].includes(newsStatus.value)) return 'warning'
  return 'ok'
})
const newsStatusDetail = computed(() => {
  if (newsLoading.value) return `近 ${newsDays.value} 天 · 正在读取资讯快照`
  if (newsStatus.value === 'unavailable') return newsWarnings.value[0] || '资讯服务暂时不可用，请稍后重试'
  if (newsStatus.value === 'warming') return newsWarnings.value[0] || '首次采集完成后将自动显示资讯'
  const count = newsArticleCount.value
  const windowLabel = `近 ${newsDays.value} 天`
  if (!count) return `${windowLabel} · 当前来源暂未返回可展示报道`
  return `${windowLabel} · ${count} 篇报道 · ${newsClusterCount.value} 个看板位置`
})

function newsRequestFilters() {
  return {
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

async function loadNews({ force = false } = {}) {
  const requestId = ++newsRequestSequence
  newsLoading.value = true
  if (force) {
    clearMapLayerCache()
    await requestNewsRefresh()
  }
  try {
    const payload = await fetchMapLayer('news-event', newsRequestFilters())
    if (requestId !== newsRequestSequence) return
    newsItems.value = Array.isArray(payload?.items) ? payload.items : []
    newsMeta.value = payload && typeof payload === 'object'
      ? payload
      : { status: 'empty', warnings: [], providerRuns: [], wordCloud: { status: 'empty', documentCount: 0, terms: [] } }
  } catch (error) {
    if (requestId !== newsRequestSequence) return
    newsItems.value = []
    newsMeta.value = {
      status: 'unavailable',
      warnings: [String(error?.message || '资讯接口请求失败')],
      providerRuns: [],
      wordCloud: { status: 'empty', documentCount: 0, terms: [] },
    }
  } finally {
    if (requestId === newsRequestSequence) newsLoading.value = false
  }
}

function refreshNews() {
  void loadNews({ force: true })
}

function openNewsArticle(item) {
  const url = String(item?.url || item?.sourceUrl || '').trim()
  if (!/^https?:\/\//i.test(url) || typeof window === 'undefined') return
  window.open(url, '_blank', 'noopener,noreferrer')
}

watch(activeCategory, categoryId => {
  if (categoryId === 'news' && !newsLoading.value) void loadNews()
})

watch(newsSourceConfigSignature, () => {
  if (activeCategory.value === 'news') void loadNews()
})

const activeSeries = computed(() => {
  if (dashboardChartState.key !== activeRequestKey.value) return null
  const payload = getDashboardChartPayload('C01')
  if (!payload || !Array.isArray(payload.values)) return null
  return payload
})
const activeValues = computed(() => (activeSeries.value?.values || []).map(Number).filter(Number.isFinite))
const latestValue = computed(() => activeValues.value.at(-1) ?? null)
const momChange = computed(() => {
  const values = activeSeries.value?.values || []
  const numeric = values.map(value => value == null || !Number.isFinite(Number(value)) ? null : Number(value))
  const latestIndex = numeric.findLastIndex(value => value != null)
  if (latestIndex < 1 || numeric[latestIndex - 1] == null || numeric[latestIndex - 1] === 0) return null
  return (numeric[latestIndex] / numeric[latestIndex - 1] - 1) * 100
})
const latestZ = computed(() => {
  const values = activeSeries.value?.z || []
  const latestIndex = values.findLastIndex(value => value != null && Number.isFinite(Number(value)))
  return latestIndex >= 0 ? Number(values[latestIndex]) : null
})
const workspaceDataLabel = computed(() => {
  if (activeCategory.value === 'news') return newsDataLabel.value
  if (activeCategory.value === 'mineral') return '固定窗口真实数据'
  if (dashboardChartState.loading && !activeSeries.value) return '正在读取真实数据'
  if (dashboardChartState.error) return '数据接口不可用'
  const meta = activeSeries.value?.meta || {}
  if (meta.isDemo || meta.coverage === 'demo') return '演示数据'
  if (meta.coverage === 'frequencyFallback') return '年频替代'
  if (meta.coverage === 'snapshotFallback') return '最近真实快照'
  if (meta.coverage === 'partial' || meta.isPartial) return '部分覆盖'
  if (meta.coverage === 'unavailable') return '暂无真实数据'
  return activeSeries.value ? '实时数据库' : '等待服务确认'
})
const workspaceStatusTone = computed(() => {
  if (activeCategory.value === 'news') return newsStatusTone.value
  if (activeCategory.value === 'mineral') return 'ok'
  if (dashboardChartState.error) return 'error'
  if (dashboardChartState.loading && !activeSeries.value) return 'loading'
  return workspaceDataLabel.value === '实时数据库' ? 'ok' : 'warning'
})
const workspaceStatusDetail = computed(() => {
  if (activeCategory.value === 'news') return newsStatusDetail.value
  if (activeCategory.value === 'mineral') return '固定读取 2025、2026 数据窗口 · 不随工作台时间选择变化'
  const date = activeSeries.value?.meta?.latestAvailableDate
  if (date) return `截至 ${date} · 当前工作台图表仍保留来源与频率标签`
  if (dashboardChartState.error) return '接口失败，未使用本地模拟值'
  if (dashboardChartState.loading) return '正在读取后端真实记录'
  return '当前筛选暂无可用真实记录'
})
const metricCards = computed(() => {
  const anomalyLevel = Math.abs(latestZ.value) >= 2 ? '高' : Math.abs(latestZ.value) >= 1 ? '中' : '低'
  if (!activeSeries.value || latestValue.value == null) {
    return [
      { label: '最新值', value: '暂无数据', detail: workspaceDataLabel.value, tone: 'neutral', icon: '—' },
      { label: '环比变化', value: '—', detail: '没有可比较的真实观测', tone: 'neutral', icon: '—' },
      { label: '异常评分', value: '—', detail: '没有可计算的真实基准', tone: 'neutral', icon: '—' },
      { label: '数据覆盖', value: '0期', detail: selectedTime.value.label, tone: 'neutral', icon: '▦' },
    ]
  }
  const coverageCount = activeSeries.value.values.filter(value => value != null && Number.isFinite(Number(value))).length
  return [
    { label: '最新值', value: formatCompact(latestValue.value), detail: activeSeries.value.unit || '当前指标', tone: 'primary', icon: '↗' },
    { label: '环比变化', value: momChange.value == null ? '—' : `${momChange.value >= 0 ? '+' : ''}${momChange.value.toFixed(1)}%`, detail: '较上一期', tone: momChange.value == null ? 'neutral' : momChange.value >= 0 ? 'positive' : 'negative', icon: momChange.value == null ? '—' : momChange.value >= 0 ? '↑' : '↓' },
    { label: '异常评分', value: latestZ.value == null ? '—' : anomalyLevel, detail: latestZ.value == null ? '没有可计算的真实基准' : `Z-score ${latestZ.value.toFixed(2)}`, tone: latestZ.value == null ? 'neutral' : anomalyLevel === '高' ? 'danger' : anomalyLevel === '中' ? 'warning' : 'neutral', icon: latestZ.value == null ? '—' : anomalyLevel === '高' ? '!' : '·' },
    { label: '数据覆盖', value: `${coverageCount}期`, detail: `${selectedTime.value.label} · ${workspaceDataLabel.value}`, tone: 'neutral', icon: '▦' },
  ]
})

function formatCompact(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return '—'
  const absolute = Math.abs(number)
  if (absolute >= 1000000) return `${(number / 1000000).toFixed(1)}M`
  if (absolute >= 1000) return `${(number / 1000).toFixed(1)}k`
  return number.toFixed(0)
}
</script>

<style scoped>
.admin-workspace { position: relative; z-index: 5; display: flex; width: 100%; height: 100%; overflow: hidden; background: var(--bg-deep); color: #d9f3ff; }
.admin-sidebar { width: 242px; flex: 0 0 242px; display: flex; flex-direction: column; padding: 18px 12px 14px; border-right: 1px solid var(--line-workbench); background: linear-gradient(180deg, #06152e, #030c20); box-shadow: 8px 0 24px rgba(0, 103, 213, 0.12); }
.brand-block { display: flex; align-items: center; gap: 12px; padding: 0 9px 23px; border-bottom: 1px solid rgba(118, 155, 203, 0.12); }
.brand-mark { display: grid; grid-template-columns: repeat(3, 8px); gap: 3px; }
.brand-mark span { display: block; width: 8px; height: 25px; border: 1px solid #6e829f; transform: skewY(-28deg); }
.brand-mark span:nth-child(2) { border-color: var(--brand-primary); transform: skewY(28deg); }
.brand-block strong { display: block; color: #e7edf6; font-size: 15px; letter-spacing: 1px; }
.brand-block small { display: block; margin-top: 5px; color: #7891ad; font-size: 10px; letter-spacing: 1px; }
.sidebar-section-label { margin: 24px 10px 9px; color: #54708f; font-size: 10px; font-weight: 700; letter-spacing: 2px; }
.category-nav { display: grid; gap: 4px; }
.category-item, .sidebar-action { width: 100%; display: flex; align-items: center; gap: 10px; padding: 11px 10px; border: none; border-radius: 4px; background: transparent; color: #8fa4bf; font: inherit; font-size: 13px; text-align: left; cursor: pointer; }
.category-item:hover, .sidebar-action:hover { background: rgba(0, 180, 255, 0.16); color: #e3faff; text-shadow: 0 0 7px rgba(0, 229, 255, 0.5); }
.category-item.active { background: linear-gradient(90deg, rgba(0, 229, 255, 0.22), rgba(0, 106, 190, 0.08)); color: var(--brand-primary); box-shadow: inset 3px 0 0 var(--brand-primary), 0 0 18px rgba(0, 180, 255, 0.12); text-shadow: 0 0 8px rgba(0, 229, 255, 0.7); }
.category-icon { width: 18px; color: #9bb2cc; font-size: 18px; text-align: center; }
.category-item.active .category-icon { color: var(--brand-primary); }
.category-item em { margin-left: auto; color: #58728f; font-size: 10px; font-style: normal; }
.sidebar-divider { height: 1px; margin: 20px 8px 11px; background: rgba(118, 155, 203, 0.12); }
.sidebar-action { margin-top: 2px; font-size: 12px; }
.sidebar-action > span { width: 18px; color: #7896b3; font-size: 16px; text-align: center; }
.ai-action > span { color: var(--brand-primary); }
.sidebar-footer { display: flex; align-items: center; gap: 8px; margin-top: auto; padding: 14px 10px 0; border-top: 1px solid rgba(118, 155, 203, 0.12); color: #5f7c9a; font-size: 10px; }
.live-dot, .context-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--brand-primary); box-shadow: 0 0 5px rgba(112, 188, 199, 0.42); }
.live-dot { background: #6db994; box-shadow: 0 0 5px rgba(109, 185, 148, 0.42); }
.live-dot-warning { background: #ffab40; box-shadow: 0 0 5px rgba(255, 171, 64, 0.48); }
.live-dot-error { background: #ff5252; box-shadow: 0 0 5px rgba(255, 82, 82, 0.48); }
.live-dot-loading, .live-dot-neutral { background: #72d8ff; box-shadow: 0 0 5px rgba(114, 216, 255, 0.48); }
.admin-main { flex: 1; min-width: 0; overflow-y: auto; padding: 0 22px 30px; background: radial-gradient(circle at 78% 12%, rgba(0, 122, 255, 0.14), transparent 34%), linear-gradient(145deg, #071a38 0%, var(--bg-deep) 55%, #030a1a 100%); }
.admin-topbar { min-height: 62px; display: flex; align-items: center; justify-content: space-between; gap: 16px; border-bottom: 1px solid rgba(118, 155, 203, 0.14); }
.workspace-status { min-height: 30px; display: flex; align-items: center; gap: 8px; margin-top: 10px; padding: 0 11px; border: 1px solid rgba(118, 155, 203, 0.16); border-radius: 5px; background: rgba(7, 26, 56, 0.78); color: #8eaac3; font-size: 10px; }
.workspace-status strong { color: #cde7f3; font-weight: 600; }
.workspace-status-dot { width: 7px; height: 7px; flex: 0 0 7px; border-radius: 50%; background: #69f0ae; box-shadow: 0 0 7px currentColor; }
.workspace-status-warning { border-color: rgba(255, 171, 64, 0.42); color: #d4ad75; }
.workspace-status-warning .workspace-status-dot { background: #ffab40; }
.workspace-status-error { border-color: rgba(255, 82, 82, 0.45); color: #efaaa7; }
.workspace-status-error .workspace-status-dot { background: #ff5252; }
.workspace-status-loading .workspace-status-dot { background: #72d8ff; animation: workspace-status-pulse 1.2s ease-in-out infinite; }
@keyframes workspace-status-pulse { 50% { opacity: .35; transform: scale(.72); } }
.breadcrumb { color: #7690ad; font-size: 12px; }
.breadcrumb b { margin: 0 10px; color: #405a78; }
.breadcrumb strong { color: #d9e5f2; font-weight: 600; }
.admin-top-actions { display: flex; align-items: center; gap: 14px; }
.last-sync { color: #5d7691; font-size: 10px; }
.back-screen-btn, .export-btn { min-height: var(--control-height); padding: 0 11px; border: 1px solid var(--brand-primary-border); border-radius: var(--control-radius); background: var(--brand-primary-soft); color: #aac1dc; display: inline-flex; align-items: center; font: inherit; font-size: 11px; cursor: pointer; }
.back-screen-btn:hover, .export-btn:hover { border-color: var(--brand-primary-hover); color: #fff; background: rgba(0, 229, 255, 0.18); }
.filter-toolbar { min-height: 64px; display: flex; align-items: center; gap: 18px; margin-top: 16px; padding: 10px 16px; border: 1px solid var(--line-workbench); border-radius: var(--panel-radius); background: var(--surface-workbench-card); }
.filter-group { display: flex; align-items: center; gap: 13px; }
.filter-label { color: #7898bb; font-size: 10px; font-weight: 700; letter-spacing: 1.6px; white-space: nowrap; }
.period-switch { display: flex; overflow: hidden; border: 1px solid var(--line-workbench); border-radius: var(--control-radius); background: #101d31; }
.period-switch button { min-width: 68px; padding: 8px 13px; border: none; border-right: 1px solid rgba(90, 130, 174, 0.16); background: transparent; color: #84a0c0; font: inherit; font-size: 12px; cursor: pointer; }
.period-switch button:last-child { border-right: none; }
.period-switch button:hover { color: #eef6ff; background: rgba(70, 114, 165, 0.15); }
.period-switch button.active { background: var(--brand-primary); color: #021126; font-weight: 700; box-shadow: 0 0 16px rgba(0, 229, 255, 0.38); }
.time-switch button { min-width: 48px; padding-inline: 7px; font-size: 11px; }
.filter-separator { width: 1px; height: 28px; background: rgba(90, 130, 174, 0.21); }
.product-filter select { min-width: 190px; min-height: var(--control-height); padding: 0 35px 0 12px; border: 1px solid var(--brand-primary-border); border-radius: var(--control-radius); outline: none; background: #071a35; color: #e5f7ff; font: inherit; font-size: 12px; box-shadow: inset 0 0 12px rgba(0, 125, 255, 0.08); }
.product-filter select:focus { border-color: var(--brand-primary-hover); box-shadow: 0 0 0 2px var(--brand-primary-soft); }
.filter-context { display: flex; align-items: center; gap: 8px; margin-left: auto; color: #6d86a2; font-size: 10px; white-space: nowrap; }
.filter-context strong { color: #dde8f3; font-size: 12px; }
.workspace-heading { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; padding: 22px 2px 14px; }
.workspace-heading h1 { margin: 0; color: #e5edf7; font-size: 20px; letter-spacing: 1px; }
.workspace-heading p { margin: 7px 0 0; color: #6f87a2; font-size: 11px; }
.workspace-view-label { display: inline-flex; align-items: center; gap: 8px; color: #8ba8c1; font-size: 11px; white-space: nowrap; }
.view-pulse { width: 7px; height: 7px; border-radius: 50%; background: var(--brand-primary); }
.metric-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 18px; }
.metric-card { min-height: 90px; display: flex; flex-direction: column; justify-content: center; gap: 4px; padding: 13px 16px; border: 1px solid var(--line-workbench); border-radius: var(--panel-radius); background: linear-gradient(145deg, #102b4e, #071a35); box-shadow: inset 0 1px 0 rgba(0, 229, 255, 0.12), 0 0 18px rgba(0, 92, 201, 0.14); }
.metric-card-top { display: flex; align-items: center; justify-content: space-between; color: #7996b2; font-size: 10px; letter-spacing: 0.6px; }
.metric-card-top b { color: var(--brand-primary); font-size: 15px; font-weight: 500; text-shadow: 0 0 8px rgba(0, 229, 255, 0.72); }
.metric-card > strong { color: #ecf7ff; font-size: 23px; line-height: 1.1; letter-spacing: 0.4px; }
.metric-card > small { color: #6f89a5; font-size: 10px; }
.metric-primary, .metric-positive, .metric-negative, .metric-danger, .metric-warning, .metric-neutral { border-top-color: var(--line-workbench); }
.metric-positive .metric-card-top b, .metric-positive > strong { color: #49d6a0; text-shadow: 0 0 8px rgba(73, 214, 160, 0.48); }
.metric-negative .metric-card-top b, .metric-negative > strong, .metric-danger .metric-card-top b, .metric-danger > strong { color: #ff5c69; text-shadow: 0 0 8px rgba(255, 92, 105, 0.46); }
.metric-warning .metric-card-top b, .metric-warning > strong { color: #ffd166; text-shadow: 0 0 8px rgba(255, 209, 102, 0.42); }
.analysis-grid { display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); gap: 14px; align-items: stretch; padding-bottom: 20px; }
.analysis-cell { min-width: 0; min-height: 286px; }
.analysis-cell.span-4 { grid-column: span 4; }
.analysis-cell.span-5 { grid-column: span 5; }
.analysis-cell.span-6 { grid-column: span 6; }
.analysis-cell.span-7 { grid-column: span 7; }
.analysis-cell.span-8 { grid-column: span 8; }
.analysis-cell :deep(.dashboard-chart-slot) { min-height: 100%; border: 1px solid rgba(96, 141, 184, 0.08); border-radius: var(--panel-radius); background: linear-gradient(145deg, rgba(14, 43, 78, 0.42), rgba(6, 21, 47, 0.46)); box-shadow: inset 0 1px 0 rgba(0, 229, 255, 0.012), 0 0 18px rgba(0, 89, 201, 0.035); }
.analysis-cell :deep(.panel-title) { color: var(--brand-primary); text-shadow: 0 0 9px rgba(0, 229, 255, 0.42); }
.analysis-cell :deep(.chart-body) { min-height: 220px; }
.news-center-panel-host { min-width: 0; margin-bottom: 20px; border: 1px solid rgba(86, 225, 242, .16); border-radius: var(--panel-radius); background: linear-gradient(160deg, rgba(5, 29, 58, .72), rgba(3, 13, 31, .72)); box-shadow: inset 0 1px 0 rgba(86, 225, 242, .04), 0 0 22px rgba(0, 89, 201, .08); overflow: hidden; }
.news-center-panel-host :deep(.news-feed-drawer.is-embedded .news-feed-controls) { background: linear-gradient(180deg, rgba(5, 29, 58, .98), rgba(5, 29, 58, .92)); }
.news-center-panel-host :deep(.news-feed-drawer.is-embedded .news-feed-header-actions .quiet) { display: inline-flex; }
.news-center-panel-host :deep(.news-feed-drawer.is-embedded .news-feed-list) { padding-bottom: 24px; }
.mineral-panel-host { padding-bottom: 20px; }
@media (max-width: 1180px) { .admin-sidebar { width: 205px; flex-basis: 205px; } .admin-main { padding-inline: 14px; } .filter-toolbar { flex-wrap: wrap; gap: 10px 12px; padding-block: 10px; } .filter-context { display: none; } .analysis-cell { grid-column: span 6 !important; } }
@media (max-width: 900px) { .admin-sidebar { width: 62px; flex-basis: 62px; padding-inline: 7px; } .brand-block { justify-content: center; padding-inline: 0; border-bottom: none; } .brand-block > div:last-child, .sidebar-section-label, .category-item > span:not(.category-icon), .category-item em, .sidebar-action > span:not(:first-child), .sidebar-footer span:last-child { display: none; } .category-item, .sidebar-action { justify-content: center; padding-inline: 7px; } .filter-toolbar { flex-wrap: wrap; padding-block: 10px; } .filter-separator { display: none; } }
@media (max-width: 580px) { .admin-main { padding-inline: 10px; } .admin-topbar { min-height: 54px; } .last-sync { display: none; } .filter-toolbar { align-items: flex-start; flex-direction: column; } .product-filter select { min-width: 180px; } }
@media (max-width: 900px) {
  .metric-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .analysis-cell { min-height: 300px; }
}
@media (max-width: 580px) {
  .workspace-heading { align-items: flex-start; flex-direction: column; }
  .metric-strip { grid-template-columns: 1fr 1fr; gap: 8px; }
  .metric-card { min-height: 82px; padding: 11px 12px; }
  .metric-card > strong { font-size: 19px; }
  .analysis-cell { grid-column: 1 / -1 !important; }
}
</style>
