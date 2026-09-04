<template>
  <div
    class="panel dashboard-chart-slot is-detail-entry"
    :data-density="visualDensity"
    role="link"
    tabindex="0"
    :aria-label="`查看${panelTitle}介绍和全部数据库数据`"
    @click="handleCardClick"
    @keydown.enter.prevent="handleCardKeydown"
    @keydown.space.prevent="handleCardKeydown"
  >
    <div class="panel-heading">
      <div class="panel-title" :title="panelTitle">
        <span v-if="props.showId" class="chart-id">{{ chartMeta.id }}</span>{{ panelTitle }}
        <span
          v-if="props.replacementFrom"
          class="replacement-badge"
          :title="props.replacementReason || '当前首页自动选择兼容图表'"
        >兼容</span>
      </div>
      <div class="panel-actions">
        <div class="panel-action-row panel-action-row-main">
          <div v-if="props.chartId === 'C07' && !backendData?.summaryRows?.length" class="chart-tabs" role="group" aria-label="贸易排名类型">
            <button type="button" :class="{ active: rankingMode === 'import' }" @click="rankingMode = 'import'">进口来源</button>
            <button type="button" :class="{ active: rankingMode === 'export' }" @click="rankingMode = 'export'">出口目的</button>
          </div>
          <button v-else-if="props.chartId === 'C14'" type="button" class="detail-toggle" @click="deviationDetail = !deviationDetail">
            {{ deviationDetail ? '返回偏离度' : '查看布林带' }}
          </button>
          <div v-if="sourceDetails.length" class="source-info">
            <button
              type="button"
              class="source-badge"
              :title="sourceLabel"
              :aria-expanded="sourcePopoverOpen"
              :aria-controls="`source-details-${props.chartId}`"
              @click.stop="toggleSourcePopover"
            >
              <span class="source-badge-dot" aria-hidden="true"></span>{{ sourceLabel }} · 详情
            </button>
            <div
              v-if="sourcePopoverOpen"
              :id="`source-details-${props.chartId}`"
              class="source-popover"
              role="dialog"
              aria-label="图表数据来源详情"
              tabindex="-1"
              @keydown.esc="sourcePopoverOpen = false"
            >
              <div class="source-popover-heading">
                <strong>数据来源详情</strong>
                <button type="button" class="source-close" aria-label="关闭来源详情" @click="sourcePopoverOpen = false">×</button>
              </div>
              <p v-if="cacheLabel" class="source-cache-status">{{ cacheLabel }}</p>
              <div v-for="source in sourceDetails" :key="source.id" class="source-record">
                <div class="source-record-title">
                  <a v-if="source.url" :href="source.url" target="_blank" rel="noopener noreferrer">{{ source.label }} ↗</a>
                  <span v-else>{{ source.label }}</span>
                  <small>{{ source.type || '数据源' }}</small>
                </div>
                <dl class="source-record-grid">
                  <div><dt>数据截至</dt><dd>{{ source.dataAsOf || '—' }}</dd></div>
                  <div><dt>采集时间</dt><dd>{{ formatSourceDate(source.retrievedAt) }}</dd></div>
                  <div><dt>频率 / 单位</dt><dd>{{ source.frequency || '—' }} / {{ source.unit || chartUnit }}</dd></div>
                  <div><dt>覆盖状态</dt><dd>{{ source.coverage || coverageLabel || '—' }}</dd></div>
                  <div v-if="source.qualityStatus"><dt>质量状态</dt><dd :class="source.qualityStatus === 'invalid' ? 'source-quality-invalid' : source.qualityStatus === 'warning' ? 'source-quality-warning' : ''">{{ source.qualityStatus }}</dd></div>
                  <div v-if="source.geoScope"><dt>地域口径</dt><dd>{{ source.geoScope }}</dd></div>
                  <div v-if="source.releaseDate"><dt>发布日期</dt><dd>{{ source.releaseDate }}</dd></div>
                  <div><dt>记录类型</dt><dd>{{ sourceRecordType(source) }}</dd></div>
                  <div v-if="source.formula"><dt>衍生公式</dt><dd>{{ source.formula }}</dd></div>
                  <div v-if="source.fileHash" class="source-hash"><dt>文件 SHA-256</dt><dd>{{ source.fileHash }}</dd></div>
                </dl>
                <p v-if="source.methodology" class="source-methodology">{{ source.methodology }}</p>
                <p v-if="source.qualityIssues?.length" class="source-methodology source-quality-message">
                  {{ source.qualityIssues.map(issue => issue.message).filter(Boolean).join('；') }}
                </p>
              </div>
              <div class="source-evidence">
                <span>Evidence ID（{{ evidenceCount }}）</span>
                <code>{{ evidenceLabel }}</code>
                <span v-if="traceLoading" class="source-trace-status">正在读取完整溯源…</span>
                <span v-else-if="traceError" class="source-trace-status source-trace-error">
                  完整溯源读取失败，当前保留摘要。
                  <button type="button" @click="retryTrace">重试</button>
                </span>
                <details v-else-if="traceDetails" class="source-trace-full">
                  <summary>查看完整溯源（{{ evidenceCount }} 条 Evidence / {{ sourceRecordCount }} 条记录）</summary>
                  <label>
                    Evidence ID
                    <textarea readonly :value="fullEvidenceLabel" rows="4"></textarea>
                  </label>
                  <label>
                    Source Record ID
                    <textarea readonly :value="fullSourceRecordLabel" rows="4"></textarea>
                  </label>
                </details>
              </div>
            </div>
          </div>
        </div>
        <div class="panel-action-row panel-action-row-meta">
          <span v-if="offlineLabel" class="panel-meta panel-meta-warning">{{ offlineLabel }}</span>
          <span class="panel-meta panel-meta-summary">{{ timeLabel }} · {{ selectedCommodity.label }} · {{ scopeLabel }}<template v-if="frequencyLabel"> · {{ frequencyLabel }}</template><template v-if="coverageLabel"> · {{ coverageLabel }}</template><template v-if="asOfLabel"> · 截至 {{ asOfLabel }}</template></span>
          <span v-if="snapshotLabel" :class="['panel-meta', 'panel-meta-warning', snapshotWarningClass]">{{ snapshotLabel }}</span>
          <span v-if="stalenessLabel" class="panel-meta panel-meta-warning">{{ stalenessLabel }}</span>
          <button
            v-if="dashboardChartState.error && !dashboardChartState.loading"
            type="button"
            class="chart-retry-button"
            @click.stop="retryCurrentCharts"
          >重试</button>
          <button
            v-if="qualityStatus === 'invalid' || qualityStatus === 'warning'"
            type="button"
            :class="['quality-chip', qualityStatus === 'invalid' ? 'quality-chip-invalid' : 'quality-chip-warning']"
            :title="qualityIssueText || '点击查看数据来源详情'"
            @click.stop="toggleSourcePopover"
          >{{ qualityStatus === 'invalid' ? '质量阻断' : '质量提示' }}</button>
        </div>
      </div>
    </div>
    <div class="chart-body-wrap">
      <div ref="chartRef" class="chart-body" role="img" tabindex="0" :aria-label="`${panelTitle}，${timeLabel}，${selectedCommodity.label}`"></div>
      <div v-if="!backendData && dashboardChartState.loading" class="chart-empty-overlay chart-empty-overlay-loading" role="status" aria-live="polite">
        <span class="loading-spinner" aria-hidden="true"></span>
        <span>正在读取后端真实数据…</span>
      </div>
      <div v-else-if="backendData?.meta?.snapshotUnavailable" class="chart-empty-overlay" role="status" aria-live="polite">
        <strong>当前图表快照版本过旧</strong>
        <span>该图表已停止使用旧计算结果，请重试或等待快照更新</span>
        <button type="button" class="chart-retry-button" @click.stop="retryCurrentCharts">重试</button>
      </div>
      <div v-else-if="!backendData && dashboardChartState.error" class="chart-empty-overlay" role="status" aria-live="polite">
        <strong>当前筛选更新失败</strong>
        <span>{{ dashboardChartState.error }}</span>
        <button type="button" class="chart-retry-button" @click.stop="retryCurrentCharts">重试</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useChart } from '../utils/useChart.js'
import { useDashboardFilters } from '../state/dashboardFilters.js'
import {
  dashboardChartState,
  getDashboardChartPayload,
  getDashboardChartRevision,
  loadDashboardChartBundle,
  loadDashboardChartTrace,
} from '../state/dashboardChartData.js'
import { dashboardBundleRequestKey } from '../api/dashboardApi.js'
import { CHART_REGISTRY } from '../state/dashboardLayout.js'
import { createDashboardChartOptionBuilder } from '../charts/dashboardChartOptions.js'
import { CHART_VISUAL_VERSION, chartAnimationEnabled, enhanceChartText, resolveStableChartDensity } from '../charts/dashboardChartData.js'
import { chartPointBudget, downsampleChartPayload } from '../utils/dataSampling.js'
import {
  chartOptionStructureSignature,
  configureDashboardChartAnimation,
  getCachedDashboardOption,
  optimizeDashboardChartOption,
} from '../utils/chartOptionOptimization.js'
import { markDashboardChartRendered } from '../utils/dashboardPerformance.js'
// ECharts itself is scheduled through useChart's shared render queue.

const props = defineProps({
  chartId: { type: String, required: true },
  showId: { type: Boolean, default: true },
  requestIds: { type: Array, default: () => [] },
  replacementFrom: { type: String, default: '' },
  replacementReason: { type: String, default: '' },
  // Homepage, workbench and detail views are controlled by TIME. The
  // backend's effective source frequency, when available, is displayed
  // separately in the metadata row.
  homepage: { type: Boolean, default: false },
})
const emit = defineEmits(['open-detail', 'rendered'])

// Instance creation is queued with the first option so six slots never
// synchronously initialise six ECharts schedulers in one mount task.
const { chartRef, setOption } = useChart(false)
const { filters, selectedTime, selectedCommodity } = useDashboardFilters()
const chartMeta = computed(() => CHART_REGISTRY.find(item => item.id === props.chartId) || CHART_REGISTRY[0])
const rankingMode = ref('import')
// C09 is intentionally a usage-only structure view.  Keep the mode in the
// render key so cached options from an older session cannot bring trade tabs
// back into the card after a hot reload or payload refresh.
const structureMode = ref('usage')
const deviationDetail = ref(false)
const visualDensity = ref('compact')
const sourcePopoverOpen = ref(false)
const traceDetails = ref(null)
const traceLoading = ref(false)
const traceError = ref('')
const hasRenderedOption = ref(false)
const hasEmittedRendered = ref(false)
let traceRequestSequence = 0
let lastRenderKey = ''
let lastStructureKey = ''
let clickBoundInstance = null
let densityObserver = null
let densityTimer = null
const panelTitle = computed(() => {
  if (props.chartId === 'C09') return '用途结构'
  if (props.chartId === 'C14' && deviationDetail.value) return '布林带区间预警'
  return backendData.value?.meta?.displayTitle || chartMeta.value.title
})

const timeLabel = computed(() => {
  return filters.time === 'all' ? '总览 · 全部年份' : selectedTime.value.label
})

const backendData = computed(() => getDashboardChartPayload(props.chartId))
const chartRevision = computed(() => getDashboardChartRevision(props.chartId))

// Snapshots written before the usage-breakdown contract was added do not
// carry `usageBreakdownAvailable`.  Detect their aggregate-only labels here so
// the compact coverage badge agrees with the no-data state produced by the
// chart option builder (and never says “用途数据” for a 100% total row).
function isLegacyAggregateUsageLabel(value) {
  const text = String(value ?? '').trim()
  if (!text) return true
  const normalized = text.toLowerCase().replace(/[\s._-]+/g, '')
  if (/(?:消费总量|消费合计|总消费|总用量|用量合计|总需求|需求合计|总量|合计|总计)$/.test(text)) return true
  if (/^(?:全球|世界|美国|中国|world|global|us|usa|unitedstates|china|0)$/.test(normalized)) return true
  if (/^(?:total|derived)?(?:domestic)?(?:consumption|use|usage|demand)$/.test(normalized)) return true
  if (/^(?:total|aggregate)?(?:global|world|us|usa|unitedstates|china)(?:total|aggregate)?(?:domestic)?(?:consumption|use|usage|demand)?$/.test(normalized)) return true
  if (/(?:consumption|use|usage|demand)(?:total|aggregate)$/.test(normalized)) return true
  return new Set([
    'totaldomesticuse',
    'deriveddomesticuse',
    'domesticuse',
    'domesticconsumption',
    'totalconsumption',
    'consumptiontotal',
    'totaluse',
    'usetotal',
    'world',
    'global',
    'us',
    'usa',
    'unitedstates',
    'china',
    '0',
    'total',
    'aggregate',
    'overall',
  ]).has(normalized)
}

function isLegacyAggregateOnlyUsage(meta, rows) {
  if (meta?.usageBreakdownAvailable != null || meta?.sectionCoverage?.usage?.breakdownAvailable != null) return false
  if (!Array.isArray(rows) || !rows.length) return false
  return rows.every(row => row?.aggregate !== false && isLegacyAggregateUsageLabel(row?.name))
}

const sourceDetails = computed(() => {
  const meta = traceDetails.value?.sources?.length
    ? { ...(backendData.value?.meta || {}), sources: traceDetails.value.sources }
    : backendData.value?.meta
  if (!meta) return []
  if (Array.isArray(meta.sources) && meta.sources.length) {
    return meta.sources.map(source => ({
      ...source,
      methodology: [source.methodology, meta.methodology].filter(Boolean).join('；'),
    }))
  }
  if (!meta.source || meta.source === 'unavailable') return []
  return String(meta.source).split(',').map((source, index) => ({
    id: source,
    label: source,
    url: meta.sourceUrls?.[index] || meta.sourceUrls?.[0] || null,
    type: '数据源',
    frequency: meta.frequency,
    unit: backendData.value?.unit || '',
    dataAsOf: meta.latestAvailableDate,
    retrievedAt: meta.retrievedAt,
    coverage: meta.coverage,
    qualityStatus: meta.qualityStatus,
    qualityIssues: meta.qualityIssues,
    methodology: meta.methodology,
  }))
})
const sourceLabel = computed(() => {
  if (!sourceDetails.value.length) return ''
  if (sourceDetails.value.length > 1) return `综合计算 · ${sourceDetails.value.length} 个来源`
  const source = sourceDetails.value[0]
  return source.label || source.id
})
const cacheLabel = computed(() => {
  // `cache.refreshing` means the backend is refreshing its shared cache in
  // the background.  The payload is already usable, so only the active
  // browser request should block the chart status.
  if (dashboardChartState.loading) return '更新中'
  const cache = dashboardChartState.cache
  const snapshot = backendData.value?.meta?.dataMode === 'local-snapshot'
    ? backendData.value?.meta
    : dashboardChartState.data?.dataMode === 'local-snapshot'
      ? dashboardChartState.data
      : cache?.dataMode === 'local-snapshot' ? cache : null
  if (snapshot) {
    const generatedAt = snapshot.snapshotGeneratedAt ? formatSourceDate(snapshot.snapshotGeneratedAt) : '时间未知'
    const warning = snapshot.warningLevel === 'critical' ? ' · 超过 72 小时' : snapshot.warningLevel === 'warning' ? ' · 超过 24 小时' : ''
    return `本机验证快照 · ${generatedAt}${warning}`
  }
  if (!cache || ![
    'fresh',
    'shared',
    'stale',
    'shared-stale',
    'refreshing',
    'summary-memory',
    'summary-db',
    'summary-fallback',
    'summary-refreshed',
    'bundle-memory',
    'bundle-summary',
    'bundle-built',
    'bundle-refreshed',
    'bundle-stale',
    'disk-snapshot',
  ].includes(cache.status)) return ''
  const generatedAt = cache.generatedAt ? formatSourceDate(cache.generatedAt) : '刚刚'
  return `缓存 · 截至 ${generatedAt}`
})
const snapshotDetails = computed(() => {
  const meta = backendData.value?.meta
  if (meta?.dataMode === 'local-snapshot') return meta
  if (dashboardChartState.data?.dataMode === 'local-snapshot') return dashboardChartState.data
  if (dashboardChartState.cache?.dataMode === 'local-snapshot') return dashboardChartState.cache
  return null
})
const snapshotWarningClass = computed(() => snapshotDetails.value?.warningLevel === 'critical' ? 'snapshot-stale-critical' : 'snapshot-stale-warning')
const snapshotLabel = computed(() => {
  const snapshot = snapshotDetails.value
  if (!snapshot) return ''
  const generatedAt = snapshot.snapshotGeneratedAt ? formatSourceDate(snapshot.snapshotGeneratedAt) : '时间未知'
  if (snapshot.warningLevel === 'critical') return `本机验证快照 · ${generatedAt} · 已超过 72 小时`
  if (snapshot.warningLevel === 'warning') return `本机验证快照 · ${generatedAt} · 已超过 24 小时`
  return `本机验证快照 · ${generatedAt}`
})
const summaryTrace = computed(() => backendData.value?.meta?.trace || {})
const evidencePreview = computed(() => (
  traceDetails.value?.evidenceIds
  || backendData.value?.meta?.evidenceIds
  || summaryTrace.value.evidencePreview
  || []
))
const evidenceCount = computed(() => (
  traceDetails.value?.evidenceIds?.length
  ?? summaryTrace.value.evidenceCount
  ?? backendData.value?.meta?.evidenceIds?.length
  ?? 0
))
const sourceRecordCount = computed(() => (
  traceDetails.value?.sourceRecordIds?.length
  ?? summaryTrace.value.sourceRecordCount
  ?? backendData.value?.meta?.sourceRecordIds?.length
  ?? 0
))
const evidenceLabel = computed(() => evidencePreview.value.slice(0, 5).join(', ') || '无')
const fullEvidenceLabel = computed(() => traceDetails.value?.evidenceIds?.join('\n') || '无')
const fullSourceRecordLabel = computed(() => traceDetails.value?.sourceRecordIds?.join('\n') || '无')
const chartUnit = computed(() => backendData.value?.unit || '—')
const qualityStatus = computed(() => backendData.value?.meta?.qualityStatus || 'valid')
const qualityIssues = computed(() => Array.isArray(backendData.value?.meta?.qualityIssues) ? backendData.value.meta.qualityIssues : [])
const qualityIssueText = computed(() => qualityIssues.value.map(issue => {
  if (!issue?.message) return ''
  const source = Array.isArray(issue.sourceIds) && issue.sourceIds.length ? `来源：${issue.sourceIds.join('、')}` : ''
  const metric = Array.isArray(issue.metricIds) && issue.metricIds.length ? `指标：${issue.metricIds.join('、')}` : ''
  const scope = [source, metric].filter(Boolean).join('，')
  return scope ? `${issue.message}（${scope}）` : issue.message
}).filter(Boolean).slice(0, 2).join('；'))
const frequencyLabel = computed(() => {
  const meta = backendData.value?.meta || {}
  const value = props.chartId === 'C14' && !deviationDetail.value
    ? meta.categoryFrequency || meta.effectiveFrequency || meta.frequency
    : meta.effectiveFrequency || meta.frequency
  if (!value) return ''
  return value === 'monthly' ? '月频' : value === 'quarterly' ? '季度' : value === 'annual' ? '年频' : value
})
const scopeLabel = computed(() => {
  const value = backendData.value?.meta?.selectedScope || filters.scope
  return {
    US: '美国口径',
    global: '全球口径',
    China: '中国口径',
    'crop-region': '作物代表区',
    independent_sections: '气象代表区 + 全球价格',
  }[value] || '图表默认口径'
})
const asOfLabel = computed(() => backendData.value?.meta?.latestAvailableDate || sourceDetails.value[0]?.dataAsOf || '')
const stalenessLabel = computed(() => {
  const staleness = backendData.value?.meta?.staleness
  if (!staleness || staleness.status !== 'stale') return ''
  const age = Number(staleness.ageDays)
  return Number.isFinite(age) && age > 0 ? `数据已滞后 ${age} 天` : '数据可能已滞后'
})
const coverageLabel = computed(() => {
  const meta = backendData.value?.meta
  if (!meta) return ''
  if (meta.isDemo || meta.coverage === 'demo') return '演示数据'
  if (meta.coverage === 'notApplicable') return '不适用'
  if (props.chartId === 'C09') {
    const sectionKey = structureMode.value === 'usage' ? 'usage' : 'trade'
    const section = meta.sectionCoverage?.[sectionKey]
    const breakdownAvailable = section?.breakdownAvailable ?? meta.usageBreakdownAvailable
    const legacyAggregateOnly = sectionKey === 'usage'
      && isLegacyAggregateOnlyUsage(meta, backendData.value?.usageParts)
    if (sectionKey === 'usage' && (breakdownAvailable === false || legacyAggregateOnly)) return '用途分类不足'
    if (section?.available) {
      const label = sectionKey === 'usage' ? '用途数据' : '贸易数据'
      const cadence = section.effectiveFrequency === 'annual' ? '年频' : section.effectiveFrequency === 'quarterly' ? '季度' : '月频'
      const fallback = section.coverage === 'frequencyFallback' ? ' · 年频替代' : ''
      const measure = section.tradeMeasure ? ` · ${section.tradeMeasure === 'value' ? '金额口径' : section.tradeMeasure === 'quantity' ? '数量口径' : section.tradeMeasure}` : ''
      return `${label} · ${cadence}${fallback}${measure}`
    }
  }
  // The homepage already shows the effective source cadence beside the
  // time label. Keep the warning chip/source details for transparency, but
  // avoid repeating a contradictory “月度 · 年频替代” string in every card.
  if (meta.coverage === 'frequencyFallback') return props.homepage ? '' : '年频替代'
  if (meta.coverage === 'snapshotFallback') {
    const snapshot = meta.snapshotYear || String(meta.effectiveDataPeriod || '').slice(0, 4)
    return snapshot ? `最近真实快照（${snapshot}）` : '最近真实快照'
  }
  const missing = Array.isArray(meta.missingMetrics) && meta.missingMetrics.length ? ` · 缺失 ${meta.missingMetrics.join('、')}` : ''
  if (meta.coverage === 'frequencyMismatch') return `频率不匹配${missing}`
  if (meta.coverage === 'unavailable') {
    return Array.isArray(meta.missingMetrics) && meta.missingMetrics.length
      ? `暂无数据 · 缺失 ${meta.missingMetrics.join('、')}`
      : '暂无数据'
  }
  if (meta.coverage === 'partial' || meta.isPartial) {
    const sectionFallback = Object.values(meta.sectionCoverage || {}).some(section => section?.coverage === 'frequencyFallback')
    if (sectionFallback && !missing) return '用途年频替代'
    return `部分覆盖${missing}`
  }
  return ''
})
const offlineLabel = computed(() => {
  if (dashboardChartState.loading && !backendData.value) return '正在读取后端数据…'
  const type = dashboardChartState.errorDetail?.type
  if (type === 'timeout') return '请求超时 · 可重试'
  if (type === 'http') return '接口暂不可用 · 可重试'
  if (type === 'parse') return '响应格式无效 · 可重试'
  if (type === 'offline') return '网络不可用 · 可重试'
  if (dashboardChartState.error) return '图表加载失败 · 可重试'
  return ''
})

function retryCurrentCharts() {
  void loadDashboardChartBundle(filters, { ids: props.requestIds })
}
function formatSourceDate(value) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('zh-CN', { hour12: false })
}

function sourceRecordType(source) {
  if (source?.derived) return '透明推导值'
  const sourceId = String(source?.id || '').toLowerCase()
  if (sourceId.includes('nasa') || sourceId.includes('open_meteo') || sourceId.includes('openmeteo')) {
    return '源提供的再分析/模式值'
  }
  return '原始观测'
}

function closeSourcePopover(event) {
  if (!event.target?.closest?.('.source-info')) sourcePopoverOpen.value = false
}

async function fetchFullTrace(refresh = false) {
  const sequence = ++traceRequestSequence
  traceLoading.value = true
  traceError.value = ''
  const requestKey = `${props.chartId}|${filters.commodity}|${filters.time}|${filters.scope || ''}`
  const payload = await loadDashboardChartTrace(props.chartId, filters, { refresh })
  const currentKey = `${props.chartId}|${filters.commodity}|${filters.time}|${filters.scope || ''}`
  if (sequence !== traceRequestSequence || requestKey !== currentKey) return
  traceLoading.value = false
  if (payload) traceDetails.value = payload
  else traceError.value = 'trace-unavailable'
}

function toggleSourcePopover() {
  sourcePopoverOpen.value = !sourcePopoverOpen.value
  if (sourcePopoverOpen.value && !traceDetails.value && !traceLoading.value) void fetchFullTrace(false)
}

function retryTrace() {
  void fetchFullTrace(true)
}

function selectedData() {
  if (backendData.value) {
    return downsampleChartPayload(props.chartId, backendData.value, chartPointBudget(chartRef.value))
  }
  return {
    dates: [],
    values: [],
    calendar: [],
    links: [],
    nodes: [],
    meta: {
      source: 'backend',
      isDemo: false,
      coverage: dashboardChartState.loading ? 'loading' : 'unavailable',
    },
  }
}

function autoSelectAvailableTab() {
  const data = backendData.value
  if (!data) return
  if (props.chartId === 'C07') {
    if (rankingMode.value === 'import' && !data.importRows?.length && data.exportRows?.length) rankingMode.value = 'export'
    else if (rankingMode.value === 'export' && !data.exportRows?.length && data.importRows?.length) rankingMode.value = 'import'
  }
  if (props.chartId === 'C09') {
    // Trade totals and partner rows are retained in the backend payload for
    // compatibility with other consumers, but this card only renders usage
    // categories.  If usage is unavailable, structureOptions will show its
    // explicit no-data state instead of silently switching to a trade view.
    structureMode.value = 'usage'
  }
}

const buildChartOption = createDashboardChartOptionBuilder({
  filters,
  selectedCommodity,
})

onMounted(() => {
  const updateVisualDensity = () => {
    const element = chartRef.value
    if (!element) return
    const nextDensity = resolveStableChartDensity(
      { width: element.clientWidth, height: element.clientHeight },
      visualDensity.value,
    )
    if (nextDensity !== visualDensity.value) visualDensity.value = nextDensity
  }

  const render = () => {
    const requestKey = dashboardBundleRequestKey(filters, props.requestIds)
    const hasCurrentPayload = dashboardChartState.key === requestKey && Boolean(backendData.value)
    if (!hasCurrentPayload) return

    autoSelectAvailableTab()
    const modeKey = `${CHART_VISUAL_VERSION}|${visualDensity.value}|${rankingMode.value}|${structureMode.value}|${deviationDetail.value ? 'detail' : 'summary'}`
    // The selected scope is always part of the render key. A commodity switch
    // can legitimately produce the same numeric revision, so omitting it here
    // would skip the update and leave the previous curve on the ECharts
    // instance. Homepage structural compatibility is decided separately from
    // the option shape below so a compatible filter change can animate.
    const scopeKey = `${filters.commodity}|${filters.time}|${filters.scope || ''}`
    const renderKey = `${props.chartId}|${scopeKey}|${chartRevision.value}|${modeKey}`
    if (renderKey === lastRenderKey) {
      markDashboardChartRendered(requestKey, props.chartId)
      return
    }
    // A blocked chart has a fundamentally different option shape (notably an
    // empty series/legend). Include that state in the render context so a
    // normal merge cannot retain legends from the previous commodity or
    // frequency.
    const coverage = backendData.value?.meta?.coverage || ''
    const blockedCoverage = ['loading', 'unavailable', 'frequencyMismatch', 'notApplicable'].includes(coverage)
      ? coverage
      : ''
    const blockedQuality = qualityStatus.value === 'invalid' ? 'invalid' : ''
    // Homepage filters normally keep the same visual option shape. Do not put
    // commodity/year/period into its structural key: those are the numeric
    // updates that should be interpolated. Detail/workbench cards retain the
    // previous scope-sensitive behavior.
    const renderContextKey = `${props.chartId}|${props.homepage ? '' : scopeKey}|${visualDensity.value}|${props.chartId === 'C09' ? structureMode.value : ''}|${props.chartId === 'C14' ? deviationDetail.value : ''}|${blockedCoverage}|${blockedQuality}`
    const firstRender = !hasRenderedOption.value
    lastRenderKey = renderKey
    const optionCacheKey = `${renderKey}|${renderContextKey}`
    const optionBuildStartedAt = typeof performance !== 'undefined' && typeof performance.now === 'function'
      ? performance.now()
      : Date.now()
    const nextOption = getCachedDashboardOption(optionCacheKey, () => {
      const option = buildChartOption(props.chartId, selectedData(), {
        rankingMode: rankingMode.value,
        structureMode: structureMode.value,
        deviationDetail: deviationDetail.value,
        visualDensity: visualDensity.value,
      })
      return optimizeDashboardChartOption(enhanceChartText(option), props.chartId)
    })
    const optionStructureKey = props.homepage ? chartOptionStructureSignature(nextOption) : ''
    const structureKey = props.homepage
      ? `${renderContextKey}|${optionStructureKey}`
      : renderContextKey
    const replaceStructure = firstRender || structureKey !== lastStructureKey
    hasRenderedOption.value = true
    lastStructureKey = structureKey
    const optionBuildFinishedAt = typeof performance !== 'undefined' && typeof performance.now === 'function'
      ? performance.now()
      : Date.now()
    const optionBuildMs = optionBuildFinishedAt - optionBuildStartedAt
    // Keep the transition short enough for a dashboard card while honoring
    // the system-level reduced-motion preference. Reapply the values here
    // because the cached option object is shared by later renders.
    const prefersReducedMotion = typeof window !== 'undefined'
      && typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const animateTransition = chartAnimationEnabled({ prefersReducedMotion, structuralChange: replaceStructure })
    if (props.homepage) {
      configureDashboardChartAnimation(nextOption, { enabled: animateTransition, duration: 180 })
    } else {
      nextOption.animation = animateTransition
      nextOption.animationDuration = animateTransition
        ? Math.min(Math.max(Number(nextOption.animationDuration) || 220, 120), 240)
        : 0
      nextOption.animationDurationUpdate = animateTransition
        ? Math.min(Math.max(Number(nextOption.animationDurationUpdate) || 140, 80), 180)
        : 0
    }
    const renderStartedAt = typeof performance !== 'undefined' && typeof performance.now === 'function'
      ? performance.now()
      : Date.now()
    const replaceMerge = nextOption.dataset ? ['dataset'] : []
    const incrementalOptions = { notMerge: false, lazyUpdate: true, silent: true }
    if (replaceMerge.length) incrementalOptions.replaceMerge = replaceMerge
    void setOption(nextOption, replaceStructure
      ? { notMerge: true, lazyUpdate: !firstRender, silent: true }
      : incrementalOptions)
      .then((instance) => {
        if (!instance) return
        if (clickBoundInstance !== instance) {
          if (clickBoundInstance) clickBoundInstance.off('click', handleChartClick)
          instance.on('click', handleChartClick)
          clickBoundInstance = instance
        }
        const renderFinishedAt = typeof performance !== 'undefined' && typeof performance.now === 'function'
          ? performance.now()
          : Date.now()
        markDashboardChartRendered(requestKey, props.chartId, renderFinishedAt - renderStartedAt, { buildMs: optionBuildMs })
        if (!hasEmittedRendered.value) {
          hasEmittedRendered.value = true
          emit('rendered')
        }
      })
  }

  // A payload may already be available from the client/session cache.  Draw
  // it immediately; otherwise wait for the first completed request instead
  // of rendering an empty placeholder and animating it again with real data.
  updateVisualDensity()
  render()
  watch(() => [
    props.chartId,
    filters.commodity,
    filters.time,
    filters.scope,
    visualDensity.value,
    rankingMode.value,
    structureMode.value,
    deviationDetail.value,
    chartRevision.value,
    dashboardChartState.key,
  ], render)
  watch(() => [props.chartId, filters.time, filters.commodity, filters.scope], () => {
    traceRequestSequence += 1
    traceDetails.value = null
    traceLoading.value = false
    traceError.value = ''
    sourcePopoverOpen.value = false
  })
  document.addEventListener('click', closeSourcePopover)
  if (chartRef.value && typeof ResizeObserver !== 'undefined') {
    densityObserver = new ResizeObserver(() => {
      if (densityTimer !== null) window.clearTimeout(densityTimer)
      // Grid columns settle over several layout passes when switching chart
      // groups.  Measure once after that short burst instead of rebuilding at
      // every intermediate width (compact -> standard -> expanded).
      densityTimer = window.setTimeout(() => {
        densityTimer = null
        updateVisualDensity()
      }, 80)
    })
    densityObserver.observe(chartRef.value)
  }
})

function handleCardKeydown(event) {
  handleCardClick(event)
}

function handleCardClick(event) {
  // Controls inside a card retain their own interaction.  This also keeps
  // source links and expandable trace content from navigating away.
  if (event?.target?.closest?.('button, a, input, select, textarea, details, summary, [role="tab"]')) return
  emit('open-detail', props.chartId)
}

function handleChartClick() {
  // Keep the ECharts event as a direct fallback in case the renderer stops
  // native pointer propagation. C14's optional Bollinger-band view remains
  // available through its explicit button.
  emit('open-detail', props.chartId)
}

onUnmounted(() => {
  traceRequestSequence += 1
  densityObserver?.disconnect()
  if (densityTimer !== null) window.clearTimeout(densityTimer)
  if (clickBoundInstance && !(typeof clickBoundInstance.isDisposed === 'function' && clickBoundInstance.isDisposed())) {
    clickBoundInstance.off('click', handleChartClick)
  }
  clickBoundInstance = null
  document.removeEventListener('click', closeSourcePopover)
})
</script>

<style scoped>
.dashboard-chart-slot { width: 100%; height: 100%; display: flex; flex-direction: column; overflow: visible; }
.dashboard-chart-slot.is-detail-entry { cursor: pointer; }
.dashboard-chart-slot.is-detail-entry:hover { border-color: rgba(0, 229, 255, 0.34); box-shadow: inset 0 0 24px rgba(0, 132, 220, 0.1), 0 0 12px rgba(0, 180, 255, 0.08); }
.dashboard-chart-slot.is-detail-entry:focus-visible { outline: 1px solid rgba(0, 229, 255, 0.7); outline-offset: 2px; }
.panel-heading { display: flex; flex: none; flex-direction: column; gap: 0; min-width: 0; overflow: visible; }
.panel-title { flex: none; width: 100%; min-width: 0; box-sizing: border-box; padding: 7px 12px 3px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; line-height: 1.25; }
.replacement-badge { display: inline-block; margin-left: 6px; padding: 1px 4px; border: 1px solid rgba(255, 191, 115, 0.38); border-radius: 3px; color: #ffcf8d; background: rgba(111, 66, 20, 0.22); font-size: 8px; font-weight: 500; vertical-align: 1px; white-space: nowrap; }
.chart-id { display: inline-block; margin-right: 6px; color: #b3cfdf; font-family: 'Consolas', monospace; font-size: 11px; letter-spacing: 0.5px; }
.panel-meta { color: #b5cfde; font-size: 10px; min-width: 0; padding-right: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.panel-meta-warning { color: #ffbf73; }
.panel-meta-quality-warning { color: #ffbf73; border-left: 2px solid rgba(255,171,64,.55); padding-left: 6px; }
.panel-meta-quality-invalid { color: #ff8d8d; border-left: 2px solid rgba(255,82,82,.72); padding-left: 6px; }
.panel-actions { display: flex; flex: none; flex-direction: column; align-items: stretch; justify-content: flex-start; gap: 2px; width: 100%; min-width: 0; padding: 0 10px 6px; overflow: visible; }
.panel-action-row { display: flex; align-items: center; gap: 6px; width: 100%; min-width: 0; }
.panel-action-row-main { flex-wrap: nowrap; }
.panel-action-row-main > .chart-tabs, .panel-action-row-main > .detail-toggle { flex: none; }
.panel-action-row-meta { flex-wrap: nowrap; align-items: center; }
.panel-action-row-meta > .panel-meta { flex: 1 1 auto; width: auto; max-width: none; line-height: 1.25; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.panel-action-row-meta > .panel-meta-warning { flex: 1 1 auto; max-width: 100%; }
.chart-retry-button { flex: none; padding: 2px 6px; border: 1px solid rgba(0, 229, 255, 0.32); border-radius: 3px; background: rgba(0, 96, 128, 0.16); color: #8feaf2; font: inherit; font-size: 9px; line-height: 1.2; cursor: pointer; white-space: nowrap; }
.chart-retry-button:hover, .chart-retry-button:focus-visible { border-color: rgba(0, 229, 255, 0.72); color: #e6ffff; outline: none; }
.panel-meta-summary { color: #9dbbca; }
.source-cache-status { margin: 7px 0 0; padding: 5px 7px; border-left: 2px solid rgba(255, 171, 64, 0.54); color: #ffcf8d; background: rgba(111, 66, 20, 0.12); font-size: 9px; line-height: 1.35; }
.snapshot-stale-warning { color: #ffcf8d; }
.snapshot-stale-critical { color: #ff8d8d; }
.quality-chip { flex: none; max-width: 92px; padding: 2px 6px; border-radius: 3px; background: transparent; font: inherit; font-size: 8px; line-height: 1.2; cursor: pointer; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.quality-chip-warning { border: 1px solid rgba(255, 171, 64, 0.42); color: #ffbf73; }
.quality-chip-invalid { border: 1px solid rgba(255, 82, 82, 0.52); color: #ff8d8d; }
.quality-chip:hover, .quality-chip:focus-visible { color: #fff; border-color: currentColor; outline: none; }
.source-info { position: relative; display: inline-flex; align-items: center; min-width: 0; max-width: 100%; }
.panel-action-row-main .source-info { margin-left: auto; flex: 1 1 auto; justify-content: flex-end; }
.source-badge { display: inline-flex; align-items: center; max-width: min(100%, 250px); min-height: 20px; padding: 2px 6px; border: 1px solid rgba(94, 177, 197, 0.24); border-radius: 3px; background: rgba(3, 28, 48, 0.48); color: #a9dbe4; font: inherit; font-size: 9px; line-height: 1.2; cursor: pointer; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.source-badge:hover, .source-badge:focus-visible { border-color: rgba(0, 229, 255, 0.65); color: #e6ffff; outline: none; }
.source-badge-dot { width: 5px; height: 5px; margin-right: 5px; border-radius: 50%; background: #69f0ae; box-shadow: 0 0 6px rgba(105, 240, 174, 0.75); flex: none; }
.source-popover { position: absolute; z-index: 30; top: calc(100% + 7px); right: 0; width: min(340px, 72vw); padding: 10px; border: 1px solid rgba(0, 229, 255, 0.28); border-radius: 5px; background: rgba(3, 14, 32, 0.97); box-shadow: 0 10px 28px rgba(0, 0, 0, 0.42), 0 0 18px rgba(0, 180, 255, 0.1); color: #cfe8f1; }
.source-popover-heading { display: flex; align-items: center; justify-content: space-between; color: #edffff; font-size: 11px; }
.source-close { border: 0; background: transparent; color: #8daebc; font-size: 17px; line-height: 1; cursor: pointer; }
.source-record { padding: 8px 0; border-bottom: 1px solid rgba(110, 181, 207, 0.12); }
.source-record:last-of-type { border-bottom: 0; }
.source-record-title { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 10px; }
.source-record-title a { color: #72e5f0; text-decoration: none; }
.source-record-title a:hover { text-decoration: underline; }
.source-record-title small { color: #799aaa; font-size: 9px; }
.source-record-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 5px 8px; margin: 7px 0 0; }
.source-record-grid div { min-width: 0; }
.source-record-grid dt { color: #7899aa; font-size: 8px; }
.source-record-grid dd { margin: 1px 0 0; color: #cde9f0; font-size: 9px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.source-record-grid .source-hash { grid-column: 1 / -1; }
.source-record-grid .source-hash dd { white-space: normal; overflow-wrap: anywhere; }
.source-methodology { margin: 6px 0 0; color: #91b4c0; font-size: 9px; line-height: 1.45; }
.source-quality-message { color: #ffbf73; }
.source-evidence { display: grid; gap: 3px; padding-top: 7px; color: #7899aa; font-size: 8px; }
.source-evidence code { color: #b9dce6; font: 8px/1.35 Consolas, monospace; overflow-wrap: anywhere; }
.source-trace-status { color: #8eafbd; font-size: 9px; }
.source-trace-error { color: #ffbf73; }
.source-trace-error button { margin-left: 4px; padding: 0; border: 0; background: transparent; color: #72e5f0; font: inherit; cursor: pointer; }
.source-trace-full summary { color: #72e5f0; font-size: 9px; cursor: pointer; }
.source-trace-full label { display: grid; gap: 3px; margin-top: 6px; color: #8eafbd; }
.source-trace-full textarea { width: 100%; box-sizing: border-box; resize: vertical; border: 1px solid rgba(94, 177, 197, 0.2); border-radius: 3px; background: rgba(1, 12, 28, 0.8); color: #b9dce6; font: 8px/1.4 Consolas, monospace; }
.source-quality-invalid { color: #ff8d8d !important; }
.source-quality-warning { color: #ffbf73 !important; }
.chart-tabs { display: inline-flex; overflow: hidden; border: 1px solid rgba(91, 148, 184, 0.16); border-radius: 3px; background: rgba(4, 19, 41, 0.4); }
.chart-tabs button, .detail-toggle { min-height: 24px; padding: 0 8px; border: 0; background: transparent; color: #a9c3d3; font: inherit; font-size: 9px; cursor: pointer; white-space: nowrap; }
.chart-tabs button + button { border-left: 1px solid rgba(91, 148, 184, 0.13); }
.chart-tabs button:hover, .detail-toggle:hover { color: #dffaff; background: rgba(0, 229, 255, 0.08); }
.chart-tabs button.active { color: #04172a; background: var(--brand-primary); font-weight: 700; }
.detail-toggle { margin-right: 8px; border: 1px solid rgba(0, 229, 255, 0.2); border-radius: 3px; color: #b4d6e5; }
.chart-body-wrap { position: relative; width: 100%; flex: 1 1 auto; min-height: 0; overflow: hidden; }
.chart-body { position: relative; width: 100%; height: 100%; min-height: 0; overflow: hidden; }
.chart-body:focus-visible { outline: 1px solid rgba(0, 229, 255, 0.5); outline-offset: -2px; }
.chart-empty-overlay { position: absolute; inset: 0; z-index: 4; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; padding: 16px; color: #8ea8bb; font-size: 11px; text-align: center; background: radial-gradient(circle, rgba(10, 37, 70, 0.78), rgba(4, 15, 35, 0.92)); }
.chart-empty-overlay strong { color: #d6e8f0; font-size: 12px; font-weight: 600; }
.chart-empty-overlay-loading { color: #9bc9d7; }
.dashboard-chart-slot[data-density="compact"] .panel-heading { gap: 2px 5px; }
.dashboard-chart-slot[data-density="compact"] .panel-title { font-size: 12px; line-height: 1.2; }
.dashboard-chart-slot[data-density="compact"] .panel-actions { padding: 0 7px 5px; gap: 2px; }
.dashboard-chart-slot[data-density="compact"] .panel-meta-cache { display: none; }
.dashboard-chart-slot[data-density="compact"] .source-info,
.dashboard-chart-slot[data-density="compact"] .source-badge { max-width: min(100%, 170px); font-size: 8px; }
.dashboard-chart-slot[data-density="compact"] .panel-meta { font-size: 8px; }
.dashboard-chart-slot[data-density="compact"] .chart-tabs button,
.dashboard-chart-slot[data-density="compact"] .detail-toggle { min-height: 20px; padding: 0 5px; font-size: 8px; }
.dashboard-chart-slot[data-density="compact"] .quality-chip { font-size: 8px; }
@media (prefers-reduced-motion: reduce) { .chart-body { scroll-behavior: auto; } }
</style>
