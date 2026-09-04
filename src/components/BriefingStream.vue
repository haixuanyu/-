<template>
  <div class="briefing-stream">
    <header class="briefing-header">
      <div class="briefing-header-top">
        <div class="briefing-title-group">
          <button class="briefing-close-btn" type="button" aria-label="返回仪表盘" @click="emit('close')">←</button>
          <div class="briefing-brand">
            <span class="briefing-eyebrow">AI INTELLIGENCE</span>
            <strong class="ai-badge">AI 数据简报</strong>
          </div>
        </div>

        <div class="briefing-header-actions">
          <span :class="['briefing-status', `is-${statusState.tone}`]" aria-live="polite">
            <i aria-hidden="true"></i>
            <span>{{ statusState.label }}</span><span v-if="statusState.pending" class="dot-pulse">...</span>
          </span>
          <div class="briefing-command-group">
            <button class="briefing-command" type="button" :class="{ active: activeSource && !historyVisible }" :disabled="busy || !activeSource" @click="loadLatestFor(activeSource)">最新</button>
            <button ref="historyTriggerRef" class="briefing-command" type="button" :class="{ active: historyVisible }" :aria-pressed="historyVisible" :disabled="busy || !activeSource" @click="loadHistoryFor(activeSource)">历史</button>
            <div ref="moreMenuRef" class="more-menu">
              <button ref="moreMenuButtonRef" class="briefing-command more-menu-trigger" type="button" :aria-expanded="moreMenuVisible" aria-haspopup="menu" :disabled="busy || !activeSource" @click.stop="toggleMoreMenu">
                更多<span class="more-menu-dots" aria-hidden="true">•••</span>
              </button>
              <div v-if="moreMenuVisible" ref="moreMenuPanelRef" class="more-menu-panel" role="menu" aria-label="简报更多操作" @click.stop @keydown="handleMoreMenuKeydown">
                <button type="button" role="menuitem" :disabled="busy || !activeSource" @click="generateFromMenu">
                  <span class="menu-item-icon" aria-hidden="true">✦</span>
                  <span><strong>{{ started && generatedAt ? '重新生成简报' : '生成简报' }}</strong><small>生成后不会覆盖当前版本</small></span>
                </button>
                <button type="button" role="menuitem" :disabled="busy || exporting || !renderHtml" @click="exportWord">
                  <span class="menu-item-icon" aria-hidden="true">▤</span>
                  <span><strong>导出 Word</strong><small>保留正文、KPI、来源与图表</small></span>
                </button>
                <button type="button" role="menuitem" :disabled="busy || exporting || !renderHtml" @click="exportPdf">
                  <span class="menu-item-icon" aria-hidden="true">▥</span>
                  <span><strong>导出 PDF</strong><small>A4 高清图表，直接下载</small></span>
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <nav class="source-tabs" role="tablist" aria-label="简报数据源">
        <button
          v-for="source in REPORT_SOURCES"
          :key="source.id"
          :id="`briefing-source-tab-${source.id}`"
          class="source-tab"
          :class="{ active: activeSource === source.id }"
          type="button"
          role="tab"
          :aria-selected="activeSource === source.id"
          aria-controls="briefing-reader"
          :title="source.description"
          :disabled="generating"
          @click="selectSource(source.id)"
          @keydown="handleSourceTabKeydown($event, source.id)"
        >
          <span class="source-tab-icon" aria-hidden="true">{{ sourceGlyphs[source.icon] || '·' }}</span>
          <span class="source-tab-dot" aria-hidden="true"></span>
          <span class="source-tab-label">{{ source.label }}</span>
          <small>{{ source.id.toUpperCase() }}</small>
        </button>
      </nav>
    </header>

    <div id="briefing-reader" ref="bodyRef" class="briefing-body" role="tabpanel" tabindex="-1">
      <section v-if="!started && !loading" class="source-picker" aria-label="简报数据源">
        <div class="source-picker-copy">
          <span class="picker-kicker">BRIEFING READER</span>
          <h1>选择数据源开始阅读</h1>
          <p>选择上方标签或下方来源。进入页面不会发起请求，选定来源后才读取数据。</p>
        </div>
        <div class="source-overview">
          <button v-for="source in REPORT_SOURCES" :key="source.id" class="source-overview-item" type="button" :disabled="generating" @click="loadLatestFor(source.id)">
            <span :class="['source-overview-icon', `source-icon-${source.icon || 'default'}`]" aria-hidden="true">{{ sourceGlyphs[source.icon] || '·' }}</span>
            <span class="source-overview-code">{{ source.id.toUpperCase() }}</span>
            <span class="source-overview-text"><strong>{{ source.label }}</strong><small>{{ source.description }}</small></span>
            <span class="source-overview-arrow" aria-hidden="true">→</span>
          </button>
        </div>
      </section>

      <div v-if="started && activeReportSource" class="briefing-meta" aria-label="当前简报信息">
        <span class="meta-source">{{ activeReportSource.label }}</span>
        <span v-if="dataAsOf">数据截至 {{ dataAsOf }}</span>
        <span v-if="freshness">{{ freshness }}</span>
        <span>{{ reportContext }}</span>
        <span v-if="generatedAt">生成于 {{ generatedAt }}</span>
        <span v-if="currentReportId">版本 #{{ currentReportId }}</span>
      </div>

      <div v-if="renderHtml" class="briefing-export-toolbar" aria-label="简报导出">
        <span class="briefing-export-label">当前版本可导出</span>
        <button type="button" :disabled="busy || exporting" @click="exportWord">{{ exporting ? '正在导出…' : 'Word' }}</button>
        <button type="button" :disabled="busy || exporting" @click="exportPdf">PDF</button>
        <small v-if="exportError" class="briefing-export-error" role="status">{{ exportError }}</small>
      </div>

      <p v-if="started && (renderHtml || streamingHtml)" class="ai-reference-notice">
        <strong>AI 参考来源</strong>
        <span v-if="searchResultLinks.length">数据库数值是事实来源；Web Search 仅补充背景（{{ searchResultLinks.length }} 条可访问来源）。</span>
        <span v-else>数据库数值是事实来源；本次没有可用的 Web Search 背景来源。</span>
      </p>

      <div v-if="generating" class="generation-banner generation-banner-running" role="status" aria-live="polite">
        <span class="banner-spinner" aria-hidden="true"></span>
        <span><strong>正在生成新版简报</strong>{{ generationStage || '正在准备数据…' }}</span>
      </div>
      <div v-else-if="pendingReport && pendingReport.sourceId === activeSource" class="generation-banner generation-banner-ready" role="status" aria-live="polite">
        <span><strong>新版简报 #{{ pendingReport.reportId }} 已生成</strong><small>当前阅读内容保持不变</small></span>
        <button type="button" @click="showPendingReport">查看新版本</button>
      </div>

      <section v-if="streamingHtml" class="rendered-report streaming-report" aria-live="polite" aria-label="AI 实时输出">
        <div class="streaming-report-caption">
          <span>AI 实时输出</span>
          <small>最终版本将在校验完成后发布</small>
        </div>
        <div class="streaming-report-body" v-html="streamingHtml"></div>
      </section>

      <div v-if="(generating || loading || renderLoading) && !renderHtml && !streamingHtml" class="briefing-skeleton" aria-hidden="true">
        <span class="skeleton-heading"></span>
        <span class="skeleton-line wide"></span>
        <span class="skeleton-line"></span>
        <span class="skeleton-line short"></span>
        <span class="skeleton-chart"></span>
      </div>
      <div v-if="error && !loading" class="error-card" role="alert">
        <span class="error-icon" aria-hidden="true">!</span>
        <span>{{ error }}</span>
      </div>
      <section v-if="renderHtml" ref="renderRef" class="rendered-report" :aria-busy="busy" v-html="renderHtml"></section>
      <p v-if="renderError" class="render-error">{{ renderError }}</p>
    </div>

    <aside v-if="historyVisible" class="history-drawer" aria-label="历史简报">
      <button class="history-scrim" type="button" aria-label="关闭历史版本" @click="closeHistoryDrawer"></button>
      <section class="history-drawer-panel" role="dialog" aria-modal="true" aria-labelledby="history-drawer-title" @click.stop>
        <header class="history-drawer-header">
          <div>
            <span class="picker-kicker">BRIEFING ARCHIVE</span>
            <h2 id="history-drawer-title">{{ activeReportSource?.label }}历史版本</h2>
          </div>
          <button ref="historyCloseRef" class="history-close-btn" type="button" aria-label="关闭历史版本" @click="closeHistoryDrawer">×</button>
        </header>
        <div class="history-drawer-summary">
          <span>按数据日期排序</span>
          <strong>共 {{ historyTotal }} 份</strong>
        </div>
        <p v-if="historyError" class="history-message is-error" role="alert">{{ historyError }}</p>
        <p v-if="!historyError && historyLoading && !historyEntries.length" class="history-message">正在读取历史简报<span class="dot-pulse">...</span></p>
        <p v-if="!historyError && !historyLoading && !historyEntries.length" class="history-message">暂无历史简报。</p>
        <div v-if="historyEntries.length" class="history-list">
          <button
            v-for="entry in historyEntries"
            :key="entry.id"
            type="button"
            :class="['history-item', { 'is-selected': selectedHistoryId === entry.id }]"
            :disabled="renderLoading"
            @click="openHistoricalReport(entry)"
          >
            <span class="history-item-main">
              <strong>版本 #{{ entry.id }}</strong>
              <span>{{ formatDataAsOf(entry.data_as_of) }}</span>
            </span>
            <span class="history-item-copy">{{ historySummary(entry) }}</span>
            <span class="history-item-foot">
              <small>生成于 {{ formatGeneratedAt(entry.generated_at) }}</small>
              <span :class="['history-freshness', `is-${entry.freshness?.status || 'unknown'}`]">{{ freshnessLabel(entry.freshness) }}</span>
            </span>
            <span class="history-open" aria-hidden="true">→</span>
          </button>
        </div>
        <button v-if="historyHasMore" class="history-load-more" type="button" :disabled="historyLoading" @click="loadMoreHistory">
          {{ historyLoading ? '正在加载…' : `加载更多（已显示 ${historyEntries.length}/${historyTotal}）` }}
        </button>
      </section>
    </aside>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { echarts, ensureEchartsOption } from '../utils/echarts.js'
import { REPORT_SOURCES, generateReportStream, getHistoricalReport, getHistoricalReportHtml, getHistoricalReportMarkdown, getLatestReport, getLatestReportMarkdown, getReportHistory, getReportSource, getSuccessfulSearchResults } from '../api/reports.js'
import { renderMarkdown } from '../utils/markdown.js'
import { exportBriefingToPdf, safeExportName } from '../utils/briefingExport.js'
import { exportBriefingToDocx } from '../utils/briefingDocx.js'

const props = defineProps({ active: { type: Boolean, default: false } })
const emit = defineEmits(['close'])

const activeSource = ref('')
const loading = ref(false)
const generating = ref(false)
const renderLoading = ref(false)
const finished = ref(false)
const started = ref(false)
const error = ref('')
const renderError = ref('')
const bodyRef = ref(null)
const renderRef = ref(null)
const generatedAt = ref('')
const dataAsOf = ref('')
const freshness = ref('')
const reportContext = ref('')
const generationStage = ref('')
const currentReportId = ref(null)
const streamingHtml = ref('')
const renderHtml = ref('')
const pendingReport = ref(null)
const searchResultLinks = ref([])
const historyVisible = ref(false)
const historyLoading = ref(false)
const historyError = ref('')
const historyEntries = ref([])
const historyTotal = ref(0)
const selectedHistoryId = ref(null)
const moreMenuVisible = ref(false)
const moreMenuRef = ref(null)
const moreMenuButtonRef = ref(null)
const moreMenuPanelRef = ref(null)
const historyTriggerRef = ref(null)
const historyCloseRef = ref(null)
const exporting = ref(false)
const exportError = ref('')

const sourceGlyphs = Object.freeze({
  energy: '◒', alert: '!', agriculture: '✣', weather: '◌', economy: '◇',
  shipping: '⇄', 'supply-chain': '⌁', commodity: '◈', bulk: '▥', trade: '⇆',
})

const activeReportSource = computed(() => activeSource.value ? getReportSource(activeSource.value) : null)
const busy = computed(() => generating.value || loading.value || renderLoading.value || historyLoading.value)
const historyHasMore = computed(() => historyEntries.value.length < historyTotal.value)
const statusState = computed(() => {
  if (generating.value) return { tone: 'working', label: generationStage.value || '正在生成', pending: true }
  if (loading.value || renderLoading.value) return { tone: 'working', label: '正在读取', pending: true }
  if (historyLoading.value) return { tone: 'working', label: '读取历史', pending: true }
  if (error.value || historyError.value || renderError.value) return { tone: 'error', label: '加载失败', pending: false }
  if (finished.value) return { tone: 'ready', label: reportContext.value === '刚刚生成' ? '生成完成' : '简报已就绪', pending: false }
  if (activeSource.value) return { tone: 'selected', label: '已选择数据源', pending: false }
  return { tone: 'idle', label: '等待选择', pending: false }
})

let requestVersion = 0
let streamController = null
let historyRequestVersion = 0
let historyController = null
let chartInstances = []
let chartResizeObserver = null
let lastReportPayload = null
let streamedMarkdown = ''
let streamingRenderTimer = null

function formatGeneratedAt(value) {
  const date = new Date(value)
  return !value || Number.isNaN(date.getTime()) ? String(value || '') : new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }).format(date)
}

function formatDataAsOf(value) {
  if (!value) return '未知'
  const date = new Date(`${value}T00:00:00`)
  return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(date)
}

function historySummary(entry) {
  return entry?.report?.analysis?.summary || entry?.report?.summary || '该版本已归档，点击可查看完整指标、分析与图表。'
}

function freshnessLabel(freshness) {
  if (freshness?.status === 'fresh') return '数据新鲜'
  if (freshness?.status === 'stale') return '历史数据'
  return '状态未知'
}

function applySavedReportMetadata(savedReport) {
  currentReportId.value = savedReport?.id || null
  dataAsOf.value = formatDataAsOf(savedReport?.data_as_of)
  freshness.value = freshnessLabel(savedReport?.freshness)
  generatedAt.value = formatGeneratedAt(savedReport?.generated_at)
  searchResultLinks.value = getSuccessfulSearchResults(savedReport)
}

function reportExportFilename(extension) {
  const sourceLabel = activeReportSource.value?.label || activeSource.value || 'AI数据简报'
  const reportId = currentReportId.value ? `-${currentReportId.value}` : ''
  return safeExportName(`${sourceLabel}${reportId}`, extension)
}

async function getExportPayload() {
  if (lastReportPayload?.markdown && Array.isArray(lastReportPayload.charts)) return lastReportPayload
  if (!activeSource.value) throw new Error('请先选择数据源')
  if (currentReportId.value) return getHistoricalReportMarkdown(activeSource.value, currentReportId.value)
  return getLatestReportMarkdown(activeSource.value)
}

async function exportWord() {
  if (!renderRef.value || exporting.value || !activeSource.value) return
  exporting.value = true
  exportError.value = ''
  try {
    const payload = await getExportPayload()
    const result = await exportBriefingToDocx({
      title: activeReportSource.value?.label || 'AI 数据简报',
      subtitle: `${reportContext.value || '简报'} · ${dataAsOf.value || '数据日期未知'}`,
      markdown: payload.markdown,
      charts: payload.charts,
      chartInstances,
      searchLinks: searchResultLinks.value,
      filename: reportExportFilename('docx'),
    })
    if (result.chartErrors?.length) exportError.value = `Word 已导出，${result.chartErrors.length} 张图表未能嵌入，正文已保留。`
  } catch (exception) {
    exportError.value = `Word 导出失败：${exception.message || '未知错误'}`
  } finally {
    exporting.value = false
  }
}

async function exportPdf() {
  if (!renderRef.value || exporting.value || !activeSource.value) return
  exporting.value = true
  exportError.value = ''
  try {
    const result = await exportBriefingToPdf({
      element: renderRef.value,
      chartInstances,
      filename: reportExportFilename('pdf'),
    })
    if (result.chartErrors?.length) exportError.value = `PDF 已导出，${result.chartErrors.length} 张图表使用正文回退，正文已保留。`
  } catch (exception) {
    exportError.value = `PDF 导出失败：${exception.message || '未知错误'}`
  } finally {
    exporting.value = false
  }
}

function scrollToTop() {
  nextTick(() => {
    if (bodyRef.value) bodyRef.value.scrollTop = 0
  })
}

function toggleMoreMenu() {
  moreMenuVisible.value = !moreMenuVisible.value
  if (moreMenuVisible.value) nextTick(() => moreMenuPanelRef.value?.querySelector('[role="menuitem"]')?.focus())
}

function closeMoreMenu({ restoreFocus = true } = {}) {
  if (!moreMenuVisible.value) return
  moreMenuVisible.value = false
  if (restoreFocus) nextTick(() => moreMenuButtonRef.value?.focus())
}

function generateFromMenu() {
  closeMoreMenu({ restoreFocus: false })
  void generateFor(activeSource.value)
}

function cancelHistoryRequest() {
  historyRequestVersion += 1
  historyController?.abort()
  historyController = null
  historyLoading.value = false
}

function closeHistoryDrawer({ restoreFocus = true } = {}) {
  if (!historyVisible.value) return
  cancelHistoryRequest()
  historyVisible.value = false
  if (restoreFocus) nextTick(() => historyTriggerRef.value?.focus())
}

function handleGlobalKeydown(event) {
  if (event.key !== 'Escape') return
  if (moreMenuVisible.value) {
    event.preventDefault()
    closeMoreMenu()
  } else if (historyVisible.value) {
    event.preventDefault()
    closeHistoryDrawer()
  }
}

function handleDocumentPointerdown(event) {
  if (moreMenuVisible.value && moreMenuRef.value && !moreMenuRef.value.contains(event.target)) closeMoreMenu({ restoreFocus: false })
}

function handleMoreMenuKeydown(event) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
  const items = [...(moreMenuPanelRef.value?.querySelectorAll('[role="menuitem"]') || [])]
  if (!items.length) return
  event.preventDefault()
  const currentIndex = Math.max(0, items.indexOf(document.activeElement))
  const nextIndex = event.key === 'Home'
    ? 0
    : event.key === 'End'
      ? items.length - 1
      : (currentIndex + (event.key === 'ArrowUp' ? -1 : 1) + items.length) % items.length
  items[nextIndex]?.focus()
}

function handleSourceTabKeydown(event, sourceId) {
  if (!['ArrowRight', 'ArrowDown', 'ArrowLeft', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
  const currentIndex = REPORT_SOURCES.findIndex((source) => source.id === sourceId)
  if (currentIndex < 0) return
  event.preventDefault()
  const nextIndex = event.key === 'Home'
    ? 0
    : event.key === 'End'
      ? REPORT_SOURCES.length - 1
      : (currentIndex + (event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 1) + REPORT_SOURCES.length) % REPORT_SOURCES.length
  const nextSource = REPORT_SOURCES[nextIndex]
  selectSource(nextSource.id)
  nextTick(() => document.getElementById(`briefing-source-tab-${nextSource.id}`)?.focus())
}

function disposeCharts() {
  chartResizeObserver?.disconnect()
  chartResizeObserver = null
  chartInstances.forEach((chart) => chart.dispose())
  chartInstances = []
}

function cancelStreamingRender() {
  if (streamingRenderTimer === null) return
  clearTimeout(streamingRenderTimer)
  streamingRenderTimer = null
}

function clearStreamingPreview() {
  cancelStreamingRender()
  streamedMarkdown = ''
  streamingHtml.value = ''
}

function renderStreamingMarkdown(markdown, version) {
  if (version !== requestVersion || !props.active) return false
  const content = String(markdown || '')
  if (!content) {
    streamingHtml.value = ''
    return false
  }
  streamingHtml.value = `${renderMarkdown(content)}<span class="streaming-cursor" aria-hidden="true"></span>`
  return true
}

function renderStreamingPlaceholder() {
  streamingHtml.value = `${renderMarkdown('正在接收模型内容…')}<span class="streaming-cursor" aria-hidden="true"></span>`
}

function scheduleStreamingMarkdown(version) {
  if (streamingRenderTimer !== null) return
  streamingRenderTimer = setTimeout(() => {
    streamingRenderTimer = null
    renderStreamingMarkdown(streamedMarkdown, version)
  }, 16)
}

function replaceEvidenceWithSearchResults(container) {
  let referenceHeading = null

  container.querySelectorAll('h1, h2, h3').forEach((heading) => {
    if (!heading.textContent?.trim().startsWith('参考来源')) return
    if (!referenceHeading) referenceHeading = heading
    else heading.remove()
    let sibling = heading.nextElementSibling
    while (sibling && !/^H[1-3]$/.test(sibling.tagName)) {
      const next = sibling.nextElementSibling
      sibling.remove()
      sibling = next
    }
  })

  container.querySelectorAll('.report-evidence').forEach((element) => {
    const heading = element.previousElementSibling
    if (heading?.textContent?.trim().startsWith('参考来源')) {
      if (!referenceHeading) referenceHeading = heading
      else heading.remove()
    }
    element.remove()
  })

  if (!searchResultLinks.value.length) {
    return
  }

  const report = container.querySelector('.report') || container
  const heading = referenceHeading || document.createElement('h2')
  heading.className ||= 'report-heading'
  heading.textContent = '参考来源（Web Search 全部结果）'

  const evidence = document.createElement('div')
  evidence.className = 'report-evidence'
  searchResultLinks.value.forEach((result) => {
    const item = document.createElement('div')
    item.className = 'report-source'

    const sourceId = document.createElement('span')
    sourceId.className = 'report-source-id'
    sourceId.textContent = result.sourceId

    const link = document.createElement('a')
    link.href = result.url
    link.target = '_blank'
    link.rel = 'noopener noreferrer'
    link.textContent = result.title

    const domain = document.createElement('span')
    domain.className = 'report-source-domain'
    domain.textContent = result.sourceDomain

    item.append(sourceId, link, domain)
    evidence.append(item)
  })

  if (referenceHeading) referenceHeading.insertAdjacentElement('afterend', evidence)
  else report.append(heading, evidence)
}

async function mountChartDefinitions(container, chartDefinitions = []) {
  const report = container.querySelector('.report') || container
  for (const [index, chartDefinition] of chartDefinitions.entries()) {
    if (!chartDefinition || typeof chartDefinition !== 'object') continue
    const section = document.createElement('section')
    section.className = 'report-chart-section'
    const title = document.createElement('h3')
    title.className = 'report-chart-title'
    title.textContent = String(chartDefinition.title || `趋势图表 ${index + 1}`)
    const element = document.createElement('div')
    element.id = String(chartDefinition.chart_id || `briefing-chart-${index}`)
    element.className = 'report-chart'
    section.append(title, element)
    const placeholder = [...report.querySelectorAll('blockquote')]
      .find((candidate) => candidate.textContent?.includes(`图表：${title.textContent}`))
    if (placeholder) placeholder.replaceWith(section)
    else report.append(section)

    try {
      await ensureEchartsOption(chartDefinition.option || {})
      if (!props.active) return
      const chart = echarts.init(element)
      chart.setOption(chartDefinition.option || {})
      chartInstances.push(chart)
    } catch (exception) {
      console.warn('Markdown 图表初始化失败:', exception)
    }
  }
}

function removeReportMetaBlockquotes(container) {
  container.querySelectorAll('.markdown-report > blockquote').forEach((blockquote) => {
    if (/^(数据截至|简报生成|数据新鲜|数据已滞后|新鲜度未知)/.test(blockquote.textContent?.trim() || '')) blockquote.remove()
  })
}

async function mountMarkdownReport(payload, version) {
  if (version !== requestVersion || !props.active) return false
  disposeCharts()
  const markdown = typeof payload?.markdown === 'string' ? payload.markdown : ''
  renderHtml.value = `<section class="report markdown-report">${renderMarkdown(markdown)}</section>`
  await nextTick()
  if (version !== requestVersion || !props.active) return false
  const container = renderRef.value
  if (!container) return false
  removeReportMetaBlockquotes(container)
  replaceEvidenceWithSearchResults(container)
  await mountChartDefinitions(container, payload?.charts)
  if (version !== requestVersion || !props.active) return false
  if (chartInstances.length && typeof ResizeObserver !== 'undefined') {
    chartResizeObserver = new ResizeObserver(() => chartInstances.forEach((chart) => chart.resize()))
    chartResizeObserver.observe(container)
  }
  lastReportPayload = payload
  return true
}

async function mountRenderedHtml(html, version) {
  if (version !== requestVersion || !props.active) return false
  disposeCharts()
  renderHtml.value = html
  await nextTick()
  if (version !== requestVersion || !props.active) return false
  const container = renderRef.value
  if (!container) return false
  replaceEvidenceWithSearchResults(container)
  for (const element of container.querySelectorAll('.report-chart')) {
    try {
      const option = JSON.parse(element.dataset.chartOption || '{}')
      await ensureEchartsOption(option)
      if (version !== requestVersion || !props.active) return false
      const chart = echarts.init(element)
      chart.setOption(option)
      chartInstances.push(chart)
    } catch (exception) {
      console.warn('报告图表初始化失败:', exception)
    }
  }
  if (chartInstances.length && typeof ResizeObserver !== 'undefined') {
    chartResizeObserver = new ResizeObserver(() => chartInstances.forEach((chart) => chart.resize()))
    chartResizeObserver.observe(container)
  }
  lastReportPayload = null
  return true
}

async function loadRenderedReport(version, reportId = null) {
  renderLoading.value = true
  renderError.value = ''
  try {
    const payload = reportId
      ? await getHistoricalReportMarkdown(activeSource.value, reportId)
      : await getLatestReportMarkdown(activeSource.value)
    const mounted = await mountMarkdownReport(payload, version)
    if (mounted && version === requestVersion) {
      finished.value = true
      scrollToTop()
    }
  } catch (exception) {
    if (version === requestVersion) renderError.value = `Markdown 简报加载失败：${exception.message}`
  } finally {
    if (version === requestVersion) renderLoading.value = false
  }
}

function stopSession({ clear = false } = {}) {
  requestVersion += 1
  streamController?.abort()
  streamController = null
  cancelHistoryRequest()
  moreMenuVisible.value = false
  void clear
  disposeCharts()
  loading.value = false
  generating.value = false
  renderLoading.value = false
  finished.value = false
  generationStage.value = ''
  dataAsOf.value = ''
  freshness.value = ''
  currentReportId.value = null
  started.value = false
  clearStreamingPreview()
  renderHtml.value = ''
  pendingReport.value = null
  lastReportPayload = null
  renderError.value = ''
  searchResultLinks.value = []
  exporting.value = false
  exportError.value = ''
}

function startReportFromSaved(savedReport) {
  started.value = true
  loading.value = true
  finished.value = false
  renderHtml.value = ''
  renderError.value = ''
  dataAsOf.value = formatDataAsOf(savedReport.data_as_of)
  freshness.value = freshnessLabel(savedReport.freshness)
  generatedAt.value = formatGeneratedAt(savedReport.generated_at)
  currentReportId.value = savedReport.id || null
  reportContext.value = '最新简报'
  searchResultLinks.value = getSuccessfulSearchResults(savedReport)
  loading.value = false
  void loadRenderedReport(requestVersion, savedReport.id || null)
}

async function loadLatest() {
  if (!activeSource.value) return
  const version = ++requestVersion
  disposeCharts()
  started.value = true
  loading.value = true
  finished.value = false
  error.value = ''
  generationStage.value = ''
  pendingReport.value = null
  currentReportId.value = null
  dataAsOf.value = ''
  freshness.value = ''
  renderHtml.value = ''
  lastReportPayload = null
  renderError.value = ''
  try {
    const savedReport = await getLatestReport(activeSource.value)
    if (version === requestVersion && props.active) startReportFromSaved(savedReport)
  } catch (exception) {
    if (version === requestVersion) { loading.value = false; error.value = exception.message.includes('还没有生成过') ? '该数据源暂无可查看的简报。' : exception.message }
  }
}

async function showPendingReport() {
  const nextReport = pendingReport.value
  if (!nextReport || generating.value || nextReport.sourceId !== activeSource.value) return

  const version = ++requestVersion
  const previousLinks = searchResultLinks.value
  pendingReport.value = null
  renderLoading.value = true
  renderError.value = ''
  error.value = ''
  searchResultLinks.value = nextReport.searchResultLinks

  try {
    const mounted = await mountMarkdownReport(nextReport.payload, version)
    if (!mounted || version !== requestVersion || !props.active) {
      if (version === requestVersion && props.active) {
        searchResultLinks.value = previousLinks
        pendingReport.value = nextReport
      }
      return
    }
    applySavedReportMetadata(nextReport.savedReport)
    reportContext.value = '刚刚生成'
    generationStage.value = ''
    selectedHistoryId.value = null
    finished.value = true
    scrollToTop()
  } catch (exception) {
    if (version === requestVersion) {
      searchResultLinks.value = previousLinks
      pendingReport.value = nextReport
      renderError.value = `新版简报加载失败：${exception.message || '未知错误'}`
    }
  } finally {
    if (version === requestVersion) renderLoading.value = false
  }
}

async function generateFor(sourceId) {
  if (!sourceId || busy.value) return
  closeMoreMenu({ restoreFocus: false })
  const version = ++requestVersion
  const previousView = {
    source: activeSource.value,
    payload: lastReportPayload,
    html: renderHtml.value,
    dataAsOf: dataAsOf.value,
    freshness: freshness.value,
    generatedAt: generatedAt.value,
    reportContext: reportContext.value,
    currentReportId: currentReportId.value,
    searchResultLinks: [...searchResultLinks.value],
    finished: finished.value,
  }
  const hadCurrentReport = previousView.source === sourceId
    && Boolean(previousView.payload || previousView.html || previousView.currentReportId)
  activeSource.value = sourceId
  closeHistoryDrawer({ restoreFocus: false })
  historyEntries.value = []
  historyTotal.value = 0
  selectedHistoryId.value = null
  started.value = true
  generating.value = true
  loading.value = false
  renderLoading.value = false
  finished.value = previousView.finished
  error.value = ''
  renderError.value = ''
  pendingReport.value = null
  generationStage.value = '正在准备数据'
  clearStreamingPreview()
  renderStreamingPlaceholder()
  if (!hadCurrentReport) {
    renderHtml.value = ''
    dataAsOf.value = ''
    freshness.value = ''
    generatedAt.value = ''
    currentReportId.value = null
    reportContext.value = '正在生成简报'
    searchResultLinks.value = []
  } else {
    // Keep the currently published report visible until the new one is ready.
    reportContext.value = previousView.reportContext || '当前最新简报'
  }

  const controller = new AbortController()
  streamController = controller
  let streamedReportId = null
  try {
    const stream = await generateReportStream(sourceId, {
      force: true,
      signal: controller.signal,
      onEvent: async ({ event, data }) => {
        if (version !== requestVersion || !props.active) return
        if (event === 'status') {
          generationStage.value = data?.status === 'streaming'
            ? '正在整理正式简报'
            : data?.message || '正在生成简报'
          if (!hadCurrentReport) reportContext.value = generationStage.value
        } else if (event === 'meta') {
          streamedReportId = data?.reportId ?? streamedReportId
        } else if (event === 'token') {
          const text = typeof data?.text === 'string' ? data.text : ''
          if (!text) return
          streamedMarkdown += text
          scheduleStreamingMarkdown(version)
        }
      },
    })
    if (version !== requestVersion || !props.active) return
    const result = stream?.result
    if (result?.status === 'no_data') {
      clearStreamingPreview()
      error.value = result.message || '当前没有可用于生成简报的数据'
      generationStage.value = '没有生成新版本'
      if (!hadCurrentReport) reportContext.value = '暂无可用数据'
      finished.value = previousView.finished
      return
    }
    if (streamedReportId == null && result?.report_id == null) throw new Error('简报已生成，但未返回报告版本号')
    const reportId = streamedReportId ?? result.report_id
    const savedReport = await getHistoricalReport(sourceId, reportId)
    if (version !== requestVersion || !props.active) return
    const payload = await getHistoricalReportMarkdown(sourceId, reportId)
    if (version !== requestVersion || !props.active) return
    const nextReport = {
      sourceId,
      reportId,
      savedReport,
      payload,
      searchResultLinks: getSuccessfulSearchResults(savedReport),
    }
    if (hadCurrentReport && previousView.currentReportId === reportId) {
      clearStreamingPreview()
      generationStage.value = '当前版本已是最新'
      finished.value = true
      return
    }
    if (hadCurrentReport) {
      clearStreamingPreview()
      pendingReport.value = nextReport
      generationStage.value = '新版本已就绪'
      finished.value = true
      return
    }
    clearStreamingPreview()
    searchResultLinks.value = nextReport.searchResultLinks
    const mounted = await mountMarkdownReport(payload, version)
    if (!mounted || version !== requestVersion || !props.active) return
    applySavedReportMetadata(savedReport)
    reportContext.value = result?.status === 'skipped' ? '最新简报（源数据未更新）' : '刚刚生成'
    generationStage.value = ''
    finished.value = true
    scrollToTop()
  } catch (exception) {
    if (version === requestVersion && exception?.name !== 'AbortError') {
      clearStreamingPreview()
      loading.value = false
      error.value = exception.message || '简报生成失败'
      generationStage.value = '生成失败，已保留当前版本'
      pendingReport.value = null
      if (!hadCurrentReport) {
        renderHtml.value = ''
        dataAsOf.value = ''
        freshness.value = ''
        generatedAt.value = ''
        currentReportId.value = null
        searchResultLinks.value = []
        reportContext.value = ''
      } else {
        // The published report was never removed, so failure recovery is
        // limited to restoring its metadata and status.
        dataAsOf.value = previousView.dataAsOf
        freshness.value = previousView.freshness
        generatedAt.value = previousView.generatedAt
        currentReportId.value = previousView.currentReportId
        searchResultLinks.value = previousView.searchResultLinks
        reportContext.value = previousView.reportContext || '当前最新简报'
      }
      finished.value = previousView.finished
    }
  } finally {
    if (streamController === controller) streamController = null
    if (version === requestVersion) generating.value = false
  }
}

function loadLatestFor(sourceId) {
  if (!sourceId) return
  activeSource.value = sourceId
  pendingReport.value = null
  closeMoreMenu({ restoreFocus: false })
  closeHistoryDrawer({ restoreFocus: false })
  historyEntries.value = []
  historyTotal.value = 0
  selectedHistoryId.value = null
  void loadLatest()
}

function selectSource(sourceId) {
  if (!sourceId || sourceId === activeSource.value && started.value) return
  loadLatestFor(sourceId)
}

async function loadHistoryFor(sourceId) {
  if (!sourceId) return
  activeSource.value = sourceId
  closeMoreMenu({ restoreFocus: false })
  cancelHistoryRequest()
  const version = ++historyRequestVersion
  historyController = new AbortController()
  historyVisible.value = true
  historyLoading.value = true
  historyError.value = ''
  historyEntries.value = []
  historyTotal.value = 0
  selectedHistoryId.value = null
  error.value = ''
  nextTick(() => historyCloseRef.value?.focus())
  try {
    const payload = await getReportHistory(sourceId, { offset: 0, limit: 12, signal: historyController.signal })
    if (version !== historyRequestVersion || !props.active) return
    if (!Array.isArray(payload.items) || typeof payload.total !== 'number') throw new Error('历史简报响应格式无效')
    historyEntries.value = payload.items
    historyTotal.value = payload.total
  } catch (exception) {
    if (version === historyRequestVersion && exception?.name !== 'AbortError') historyError.value = exception.message
  } finally {
    if (version === historyRequestVersion) historyLoading.value = false
  }
}

async function loadMoreHistory() {
  if (!activeSource.value || historyLoading.value || !historyHasMore.value) return
  const version = historyRequestVersion
  if (!historyController) historyController = new AbortController()
  historyLoading.value = true
  historyError.value = ''
  try {
    const payload = await getReportHistory(activeSource.value, {
      offset: historyEntries.value.length,
      limit: 12,
      signal: historyController.signal,
    })
    if (version !== historyRequestVersion || !props.active) return
    if (!Array.isArray(payload.items) || typeof payload.total !== 'number') throw new Error('历史简报响应格式无效')
    const knownIds = new Set(historyEntries.value.map((entry) => String(entry.id)))
    historyEntries.value = [...historyEntries.value, ...payload.items.filter((entry) => !knownIds.has(String(entry.id)))]
    historyTotal.value = payload.total
  } catch (exception) {
    if (version === historyRequestVersion && exception?.name !== 'AbortError') historyError.value = exception.message
  } finally {
    if (version === historyRequestVersion) historyLoading.value = false
  }
}

function restorePublishedView(previousView) {
  renderHtml.value = previousView.html
  lastReportPayload = previousView.payload
  dataAsOf.value = previousView.dataAsOf
  freshness.value = previousView.freshness
  generatedAt.value = previousView.generatedAt
  currentReportId.value = previousView.currentReportId
  reportContext.value = previousView.reportContext
  searchResultLinks.value = previousView.searchResultLinks
  selectedHistoryId.value = previousView.selectedHistoryId
  pendingReport.value = previousView.pendingReport
  generationStage.value = previousView.generationStage
  error.value = previousView.error
  finished.value = previousView.finished
}

async function openHistoricalReport(entry) {
  closeHistoryDrawer({ restoreFocus: false })
  const version = ++requestVersion
  const previousView = {
    html: renderHtml.value,
    payload: lastReportPayload,
    dataAsOf: dataAsOf.value,
    freshness: freshness.value,
    generatedAt: generatedAt.value,
    reportContext: reportContext.value,
    currentReportId: currentReportId.value,
    searchResultLinks: [...searchResultLinks.value],
    finished: finished.value,
    selectedHistoryId: selectedHistoryId.value,
    pendingReport: pendingReport.value,
    generationStage: generationStage.value,
    error: error.value,
  }
  pendingReport.value = null
  generationStage.value = ''
  started.value = true
  loading.value = false
  renderLoading.value = true
  error.value = ''
  renderError.value = ''
  try {
    const payload = await getHistoricalReportMarkdown(activeSource.value, entry.id)
    const mounted = await mountMarkdownReport(payload, version)
    if (mounted) {
      dataAsOf.value = formatDataAsOf(entry.data_as_of)
      freshness.value = freshnessLabel(entry.freshness)
      generatedAt.value = formatGeneratedAt(entry.generated_at)
      currentReportId.value = entry.id
      reportContext.value = `历史简报 #${entry.id}`
      searchResultLinks.value = getSuccessfulSearchResults(entry)
      selectedHistoryId.value = entry.id
      finished.value = true
      scrollToTop()
    } else if (version === requestVersion && props.active) {
      restorePublishedView(previousView)
    }
  } catch (markdownException) {
    // Keep compatibility with older deployments while the historical Markdown route rolls out.
    try {
      const html = await getHistoricalReportHtml(activeSource.value, entry.id)
      const mounted = await mountRenderedHtml(html, version)
      if (mounted) {
        dataAsOf.value = formatDataAsOf(entry.data_as_of)
        freshness.value = freshnessLabel(entry.freshness)
        generatedAt.value = formatGeneratedAt(entry.generated_at)
        currentReportId.value = entry.id
        reportContext.value = `历史简报 #${entry.id}`
        searchResultLinks.value = getSuccessfulSearchResults(entry)
        selectedHistoryId.value = entry.id
        finished.value = true
        scrollToTop()
      } else if (version === requestVersion && props.active) {
        restorePublishedView(previousView)
      }
    } catch (exception) {
      if (version === requestVersion) {
        restorePublishedView(previousView)
        renderError.value = `历史简报加载失败：${exception.message || markdownException.message}`
      }
    }
  } finally {
    if (version === requestVersion) renderLoading.value = false
  }
}

function resetWorkspace() {
  stopSession({ clear: true })
  activeSource.value = ''
  generatedAt.value = ''
  dataAsOf.value = ''
  freshness.value = ''
  reportContext.value = ''
  error.value = ''
  historyVisible.value = false
  cancelHistoryRequest()
  historyLoading.value = false
  historyError.value = ''
  historyEntries.value = []
  historyTotal.value = 0
  selectedHistoryId.value = null
}

onMounted(() => {
  document.addEventListener('keydown', handleGlobalKeydown)
  document.addEventListener('pointerdown', handleDocumentPointerdown)
})
watch(() => props.active, () => resetWorkspace(), { immediate: true })
onUnmounted(() => {
  document.removeEventListener('keydown', handleGlobalKeydown)
  document.removeEventListener('pointerdown', handleDocumentPointerdown)
  stopSession({ clear: true })
})
</script>

<style scoped>
.briefing-stream {
  --briefing-bg: #061126;
  --briefing-surface: rgba(8, 25, 49, .82);
  --briefing-surface-strong: rgba(7, 22, 44, .96);
  --briefing-line: rgba(105, 177, 202, .16);
  --briefing-line-strong: rgba(76, 210, 231, .34);
  --briefing-text: #c5d8e2;
  --briefing-muted: #7695a6;
  --briefing-cyan: #56e1f2;
  --briefing-green: #79eab0;
  --briefing-amber: #ffca7d;
  position: relative;
  display: flex;
  height: 100%;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid rgba(55, 193, 222, .16);
  border-radius: 8px;
  color: var(--briefing-text);
  background: linear-gradient(150deg, rgba(7, 20, 43, .96), rgba(3, 10, 27, .96));
}

.briefing-header {
  position: relative;
  z-index: 4;
  flex: none;
  border-bottom: 1px solid var(--briefing-line);
  background: rgba(4, 14, 32, .9);
  backdrop-filter: blur(16px);
}

.briefing-header-top {
  display: flex;
  min-height: 56px;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 9px 15px;
}

.briefing-title-group,
.briefing-header-actions,
.briefing-command-group,
.briefing-brand {
  display: flex;
  align-items: center;
}

.briefing-title-group { min-width: 0; gap: 10px; }
.briefing-brand { align-items: flex-start; flex-direction: column; gap: 2px; }
.briefing-header-actions { min-width: 0; justify-content: flex-end; gap: 8px; }

.briefing-close-btn {
  display: inline-grid;
  width: 32px;
  height: 32px;
  flex: none;
  place-items: center;
  border: 1px solid rgba(85, 222, 241, .24);
  border-radius: 7px;
  color: #8beaf5;
  background: rgba(0, 180, 215, .06);
  font: 500 18px/1 system-ui, sans-serif;
  cursor: pointer;
  transition: border-color .18s ease, color .18s ease, background .18s ease;
}

.briefing-close-btn:hover,
.briefing-close-btn:focus-visible {
  border-color: rgba(85, 222, 241, .64);
  outline: none;
  color: #fff;
  background: rgba(0, 180, 215, .16);
}

.briefing-eyebrow,
.picker-kicker,
.source-tab small {
  color: var(--briefing-cyan);
  font-size: 8px;
  font-weight: 700;
  letter-spacing: 1.6px;
  text-transform: uppercase;
}

.ai-badge {
  color: #e8faff;
  font-size: 14px;
  font-weight: 680;
  letter-spacing: 1.5px;
  white-space: nowrap;
}

.briefing-status {
  display: inline-flex;
  min-width: 0;
  align-items: center;
  gap: 6px;
  color: #7f9ba7;
  font-size: 10px;
  white-space: nowrap;
}

.briefing-status i {
  width: 6px;
  height: 6px;
  flex: none;
  border-radius: 50%;
  background: currentColor;
  box-shadow: 0 0 7px currentColor;
}

.briefing-status.is-working { color: var(--briefing-amber); }
.briefing-status.is-ready { color: var(--briefing-green); }
.briefing-status.is-selected { color: var(--briefing-cyan); }
.briefing-status.is-error { color: #ff9ba6; }

.briefing-command-group {
  overflow: visible;
  border: 1px solid rgba(105, 177, 202, .18);
  border-radius: 7px;
  background: rgba(8, 25, 49, .74);
}

.briefing-command {
  height: 30px;
  padding: 0 9px;
  border: 0;
  border-right: 1px solid rgba(105, 177, 202, .14);
  color: #7594a4;
  background: transparent;
  font: inherit;
  font-size: 10px;
  cursor: pointer;
  transition: color .18s ease, background .18s ease;
}

.briefing-command:last-child { border-right: 0; }
.briefing-command:hover:not(:disabled),
.briefing-command.active {
  color: #e6fbff;
  background: rgba(65, 197, 220, .13);
}

.briefing-command:disabled { cursor: wait; opacity: .48; }

.more-menu { position: relative; }
.more-menu-trigger { display: inline-flex; align-items: center; gap: 5px; }
.more-menu-dots { color: #4eb8cc; font-size: 11px; letter-spacing: 1px; }
.more-menu-panel {
  position: absolute;
  z-index: 20;
  top: calc(100% + 8px);
  right: 0;
  width: 218px;
  padding: 5px;
  border: 1px solid rgba(85, 222, 241, .26);
  border-radius: 8px;
  background: #091b35;
  box-shadow: 0 14px 34px rgba(0, 0, 0, .35);
}

.more-menu-panel button {
  display: flex;
  width: 100%;
  align-items: center;
  gap: 9px;
  padding: 9px;
  border: 0;
  border-radius: 5px;
  color: #b9d5df;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.more-menu-panel button:hover:not(:disabled),
.more-menu-panel button:focus-visible {
  outline: none;
  color: #effcff;
  background: rgba(71, 199, 221, .13);
}

.more-menu-panel button:disabled { cursor: wait; opacity: .5; }
.more-menu-panel strong { display: block; color: #eafcff; font-size: 10px; font-weight: 600; }
.more-menu-panel small { display: block; margin-top: 3px; color: #6d8c9b; font-size: 8px; }
.menu-item-icon { color: var(--briefing-amber); font-size: 15px; }

.source-tabs {
  display: flex;
  min-height: 37px;
  gap: 2px;
  overflow-x: auto;
  padding: 0 12px;
  scrollbar-width: none;
}

.source-tabs::-webkit-scrollbar { display: none; }

.source-tab {
  display: inline-flex;
  min-width: max-content;
  height: 34px;
  align-items: center;
  gap: 6px;
  padding: 0 8px;
  border: 0;
  border-bottom: 2px solid transparent;
  color: #718f9f;
  background: transparent;
  font: inherit;
  font-size: 10px;
  cursor: pointer;
  transition: color .18s ease, border-color .18s ease, background .18s ease;
}

.source-tab:hover:not(:disabled) { color: #c9eff5; background: rgba(74, 190, 213, .06); }
.source-tab.active { border-bottom-color: var(--briefing-cyan); color: #e5fbff; }
.source-tab:focus-visible { outline: 1px solid rgba(86, 225, 242, .64); outline-offset: -2px; }
.source-tab:disabled { cursor: wait; opacity: .5; }
.source-tab-dot { width: 5px; height: 5px; flex: none; border-radius: 50%; background: #466b7b; }
.source-tab.active .source-tab-dot { background: var(--briefing-cyan); box-shadow: 0 0 7px rgba(86, 225, 242, .7); }
.source-tab-icon { color: #78b8c4; font-size: 12px; line-height: 1; }
.source-tab.active .source-tab-icon { color: var(--briefing-cyan); }
.source-tab small { margin-left: 2px; color: #4c6d7b; font: 700 8px/1 ui-monospace, SFMono-Regular, Consolas, monospace; letter-spacing: .7px; }
.source-tab.active small { color: #6fcddd; }

.briefing-body {
  position: relative;
  flex: 1;
  overflow-x: hidden;
  overflow-y: auto;
  padding: 24px clamp(17px, 3.8vw, 42px) 36px;
  scrollbar-color: rgba(86, 225, 242, .26) transparent;
  scrollbar-width: thin;
}

.briefing-body::-webkit-scrollbar { width: 6px; }
.briefing-body::-webkit-scrollbar-thumb { border-radius: 8px; background: rgba(86, 225, 242, .22); }

.source-picker,
.briefing-meta,
.generation-banner,
.briefing-skeleton,
.error-card,
.rendered-report,
.render-error {
  width: min(100%, 860px);
  margin-right: auto;
  margin-left: auto;
}

.source-picker {
  display: grid;
  grid-template-columns: minmax(0, .9fr) minmax(280px, 1.1fr);
  align-items: center;
  gap: clamp(22px, 5vw, 54px);
  min-height: 310px;
  padding: 22px 0;
}

.source-picker-copy h1 {
  margin: 7px 0 9px;
  color: #e8faff;
  font-size: clamp(21px, 2.2vw, 28px);
  font-weight: 650;
  line-height: 1.25;
}

.source-picker-copy p {
  max-width: 310px;
  margin: 0;
  color: var(--briefing-muted);
  font-size: 11px;
  line-height: 1.75;
}

.source-overview {
  display: grid;
  gap: 6px;
}

.source-overview-item {
  display: grid;
  grid-template-columns: 24px 52px minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 10px 11px;
  border: 1px solid var(--briefing-line);
  border-radius: 7px;
  color: #acc7d2;
  background: rgba(8, 26, 49, .58);
  text-align: left;
  font: inherit;
  cursor: pointer;
  transition: border-color .18s ease, background .18s ease, transform .18s ease;
}

.source-overview-item:hover,
.source-overview-item:focus-visible {
  border-color: rgba(86, 225, 242, .4);
  outline: none;
  background: rgba(24, 69, 88, .38);
  transform: translateX(2px);
}

.source-overview-item:disabled { cursor: wait; opacity: .52; }
.source-overview-icon { display: inline-grid; width: 22px; height: 22px; place-items: center; border: 1px solid rgba(86, 225, 242, .24); border-radius: 6px; color: var(--briefing-cyan); background: rgba(0, 180, 215, .08); font-size: 12px; }
.source-overview-code { color: #5cd8e8; font: 700 9px/1 ui-monospace, SFMono-Regular, Consolas, monospace; letter-spacing: .8px; }
.source-overview-text { display: flex; min-width: 0; flex-direction: column; gap: 3px; }
.source-overview-text strong { overflow: hidden; color: #dff7fb; font-size: 11px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.source-overview-text small { overflow: hidden; color: #708d9e; font-size: 9px; text-overflow: ellipsis; white-space: nowrap; }
.source-overview-arrow { color: #4d8492; font-size: 15px; text-align: right; }

.briefing-meta {
  display: flex;
  min-height: 32px;
  align-items: center;
  gap: 0;
  overflow-x: auto;
  margin-bottom: 18px;
  padding: 0 0 9px;
  border-bottom: 1px solid var(--briefing-line);
  scrollbar-width: none;
}

.briefing-meta::-webkit-scrollbar { display: none; }
.briefing-meta span { min-width: max-content; padding: 0 10px; border-right: 1px solid var(--briefing-line); color: #7895a3; font-size: 9px; }
.briefing-meta span:first-child { padding-left: 0; color: #d8f4f8; font-weight: 600; }
.briefing-meta span:last-child { border-right: 0; }

.briefing-export-toolbar {
  display: flex;
  width: min(100%, 860px);
  align-items: center;
  gap: 7px;
  margin: -8px auto 14px;
  color: var(--briefing-muted);
  font-size: 9px;
}
.briefing-export-label { margin-right: 2px; }
.briefing-export-toolbar button {
  min-width: 38px;
  height: 25px;
  padding: 0 8px;
  border: 1px solid rgba(86, 225, 242, .2);
  border-radius: 5px;
  color: #b7eaf0;
  background: rgba(0, 180, 215, .07);
  font: inherit;
  cursor: pointer;
}
.briefing-export-toolbar button:hover:not(:disabled),
.briefing-export-toolbar button:focus-visible { border-color: rgba(86, 225, 242, .6); outline: none; color: #fff; background: rgba(0, 180, 215, .16); }
.briefing-export-toolbar button:disabled { cursor: wait; opacity: .5; }
.briefing-export-error { color: var(--briefing-amber); }

.ai-reference-notice {
  display: flex;
  width: min(100%, 860px);
  gap: 7px;
  margin: 0 auto 14px;
  padding: 8px 10px;
  border-left: 2px solid rgba(255, 202, 125, .58);
  color: #9ab4bd;
  background: rgba(75, 43, 10, .16);
  font-size: 9px;
  line-height: 1.55;
}
.ai-reference-notice strong { flex: none; color: #ffca7d; font-weight: 650; }

.generation-banner {
  display: flex;
  min-height: 42px;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
  padding: 8px 11px;
  border: 1px solid rgba(255, 202, 125, .2);
  border-radius: 7px;
  color: #bd9460;
  background: rgba(75, 43, 10, .28);
  font-size: 10px;
}

.generation-banner > span:not(.banner-spinner) { display: flex; flex-direction: column; gap: 2px; }
.generation-banner strong { color: #ffeac7; font-size: 10px; font-weight: 600; }
.generation-banner small { color: #ae906c; font-size: 9px; }
.banner-spinner { width: 16px; height: 16px; flex: none; border: 2px solid rgba(255, 202, 125, .22); border-top-color: var(--briefing-amber); border-radius: 50%; animation: briefingSpin .8s linear infinite; }
.generation-banner-ready { justify-content: space-between; border-color: rgba(121, 234, 176, .24); color: #83b99c; background: rgba(13, 67, 47, .25); }
.generation-banner-ready strong { color: #d7ffea; }
.generation-banner-ready button {
  height: 28px;
  flex: none;
  margin-left: auto;
  padding: 0 9px;
  border: 1px solid rgba(121, 234, 176, .36);
  border-radius: 5px;
  color: #c3ffda;
  background: rgba(121, 234, 176, .08);
  font: inherit;
  font-size: 9px;
  cursor: pointer;
}

.streaming-report {
  margin-bottom: 14px;
  border-color: rgba(86, 225, 242, .24);
  background: rgba(4, 24, 43, .62);
}

.streaming-report-caption {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 11px;
  padding-bottom: 8px;
  border-bottom: 1px solid rgba(86, 225, 242, .12);
  color: var(--briefing-cyan);
  font-size: 10px;
  font-weight: 650;
}

.streaming-report-caption small {
  color: var(--briefing-muted);
  font-size: 9px;
  font-weight: 400;
}

.streaming-report-body {
  min-height: 42px;
}

.streaming-report-body :deep(.streaming-cursor) {
  display: inline-block;
  width: 6px;
  height: 1em;
  margin-left: 3px;
  vertical-align: -2px;
  background: var(--briefing-cyan);
  animation: briefingCursor .9s steps(1, end) infinite;
}

.briefing-skeleton { display: grid; gap: 11px; padding: 28px 0; }
.skeleton-heading, .skeleton-line, .skeleton-chart {
  display: block;
  border-radius: 7px;
  background: linear-gradient(90deg, rgba(80, 158, 180, .04), rgba(86, 225, 242, .16), rgba(80, 158, 180, .04));
  background-size: 220% 100%;
  animation: briefingSkeleton 1.45s linear infinite;
}
.skeleton-heading { width: 40%; height: 22px; margin-bottom: 6px; }
.skeleton-line { width: 80%; height: 10px; }
.skeleton-line.wide { width: 100%; }
.skeleton-line.short { width: 58%; }
.skeleton-chart { height: 150px; margin-top: 13px; }

.error-card {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 13px;
  padding: 12px;
  border: 1px solid rgba(255, 105, 119, .24);
  border-radius: 7px;
  color: #ffb0b8;
  background: rgba(99, 26, 39, .22);
  font-size: 10px;
}
.error-icon { display: inline-grid; width: 22px; height: 22px; flex: none; place-items: center; border-radius: 50%; color: #ffe3e6; background: rgba(255, 105, 119, .14); font-weight: 700; }

.render-error { margin-top: 12px; color: var(--briefing-amber); font-size: 10px; }

.rendered-report {
  padding: 22px clamp(14px, 2.8vw, 28px) 34px;
  border: 1px solid var(--briefing-line);
  border-radius: 9px;
  color: #c6d9e3;
  background: rgba(4, 16, 34, .52);
}

.rendered-report :deep(.report),
.rendered-report :deep(.markdown-report) {
  color: #c6d9e3;
  font-size: 13px;
  line-height: 1.82;
  overflow-wrap: anywhere;
}

.rendered-report :deep(.report-header) { margin-bottom: 18px; }
.rendered-report :deep(h1) { margin: 0 0 18px; color: #ecfbff; font-size: clamp(21px, 2.1vw, 27px); font-weight: 650; line-height: 1.3; }
.rendered-report :deep(h2) { margin: 27px 0 11px; padding-bottom: 7px; border-bottom: 1px solid rgba(86, 225, 242, .13); color: #6edfed; font-size: 16px; font-weight: 650; }
.rendered-report :deep(h3) { margin: 20px 0 8px; color: #dff6fb; font-size: 14px; font-weight: 600; }
.rendered-report :deep(p) { margin: 0 0 11px; }
.rendered-report :deep(ul), .rendered-report :deep(ol) { margin: 8px 0 15px; padding-left: 22px; }
.rendered-report :deep(li) { margin: 5px 0; }
.rendered-report :deep(li::marker) { color: var(--briefing-cyan); }
.rendered-report :deep(strong) { color: #eefcff; font-weight: 650; }
.rendered-report :deep(blockquote) { margin: 11px 0 18px; padding: 9px 12px; border-left: 3px solid var(--briefing-cyan); border-radius: 0 6px 6px 0; color: #d7f4f8; background: rgba(0, 180, 215, .07); }
.rendered-report :deep(code) { padding: 2px 4px; border: 1px solid rgba(86, 225, 242, .15); border-radius: 3px; color: #a4eff8; background: rgba(0, 180, 215, .08); font: .9em ui-monospace, SFMono-Regular, Consolas, monospace; }
.rendered-report :deep(a) { color: #5ddceb; text-decoration: none; }
.rendered-report :deep(a:hover) { color: #fff; text-decoration: underline; }
.rendered-report :deep(.report-meta) { display: flex; flex-wrap: wrap; gap: 6px 10px; color: #7996a4; font-size: 10px; }
.rendered-report :deep(.report-kpi-grid) { display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 8px; margin: 15px 0; }
.rendered-report :deep(.report-kpi) { padding: 10px; border: 1px solid rgba(86, 225, 242, .14); border-radius: 6px; background: rgba(0, 180, 215, .05); }
.rendered-report :deep(.report-kpi-label), .rendered-report :deep(.report-kpi-secondary), .rendered-report :deep(.report-source-domain) { color: #7695a4; font-size: 10px; }
.rendered-report :deep(.report-kpi-value) { color: #f1fcff; font-size: 18px; font-weight: 670; }
.rendered-report :deep(.report-chart-section) { margin: 20px 0 24px; padding: 12px; border: 1px solid rgba(86, 225, 242, .12); border-radius: 7px; background: rgba(3, 18, 38, .58); }
.rendered-report :deep(.report-chart-title) { margin: 0 0 9px; color: #a5e6ef; font-size: 12px; font-weight: 600; }
.rendered-report :deep(.report-chart) { width: 100%; height: 320px; }
.rendered-report :deep(.report-evidence) { display: grid; gap: 5px; margin-top: 8px; }
.rendered-report :deep(.report-source) { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 7px; align-items: baseline; margin: 0; padding: 7px 8px; border: 1px solid rgba(105, 177, 202, .1); border-radius: 5px; background: rgba(8, 25, 46, .48); font-size: 10px; }
.rendered-report :deep(.report-source-id) { color: var(--briefing-cyan); font: 700 9px ui-monospace, SFMono-Regular, Consolas, monospace; }
.rendered-report :deep(.report-source a) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rendered-report :deep(.report-source-domain) { white-space: nowrap; }

.history-drawer {
  position: absolute;
  z-index: 15;
  inset: 0;
  display: flex;
  justify-content: flex-end;
}

.history-scrim {
  position: absolute;
  inset: 0;
  width: 100%;
  border: 0;
  background: rgba(1, 7, 19, .58);
  cursor: pointer;
}

.history-drawer-panel {
  position: relative;
  z-index: 1;
  display: flex;
  width: min(390px, 92%);
  height: 100%;
  flex-direction: column;
  overflow-y: auto;
  padding: 18px 16px 20px;
  border-left: 1px solid rgba(86, 225, 242, .25);
  background: var(--briefing-surface-strong);
  box-shadow: -14px 0 36px rgba(0, 0, 0, .3);
  animation: historyDrawerIn .22s ease-out both;
}

.history-drawer-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding-bottom: 13px; border-bottom: 1px solid var(--briefing-line); }
.history-drawer-header h2 { margin: 5px 0 0; color: #e9fbff; font-size: 18px; font-weight: 650; }
.history-close-btn { display: inline-grid; width: 28px; height: 28px; place-items: center; border: 1px solid var(--briefing-line); border-radius: 6px; color: #8bb9c6; background: transparent; font-size: 19px; line-height: 1; cursor: pointer; }
.history-close-btn:hover, .history-close-btn:focus-visible { border-color: rgba(86, 225, 242, .55); outline: none; color: #fff; background: rgba(86, 225, 242, .1); }
.history-drawer-summary { display: flex; align-items: center; justify-content: space-between; padding: 11px 1px; color: #668694; font-size: 9px; }
.history-drawer-summary strong { color: #91b6c1; font-weight: 550; }
.history-message { margin: 8px 0 0; padding: 26px 14px; border: 1px dashed rgba(105, 177, 202, .2); border-radius: 7px; color: #74919f; text-align: center; font-size: 10px; }
.history-message.is-error { border-color: rgba(255, 105, 119, .25); color: #ff9da7; }
.history-list { display: grid; gap: 6px; }
.history-item { position: relative; display: grid; grid-template-columns: minmax(0, 1fr) 17px; gap: 3px 8px; padding: 11px 10px; border: 1px solid transparent; border-radius: 7px; color: #a7c2cd; background: rgba(11, 35, 59, .5); text-align: left; cursor: pointer; transition: border-color .18s ease, background .18s ease, transform .18s ease; }
.history-item:hover, .history-item.is-selected { border-color: rgba(121, 234, 176, .34); background: rgba(17, 56, 67, .7); transform: translateX(-2px); }
.history-item:focus-visible { outline: 1px solid rgba(86, 225, 242, .58); outline-offset: 1px; }
.history-item:disabled { cursor: wait; opacity: .5; }
.history-item-main { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.history-item-main strong { color: #d7edf3; font-size: 10px; font-weight: 620; }
.history-item-main span { color: #78a0ad; font-size: 9px; }
.history-item-copy { display: -webkit-box; overflow: hidden; grid-column: 1 / 2; -webkit-box-orient: vertical; -webkit-line-clamp: 2; color: #87a5b2; font-size: 9px; line-height: 1.5; }
.history-item-foot { display: flex; grid-column: 1 / 2; align-items: center; justify-content: space-between; gap: 6px; min-width: 0; }
.history-item-foot small { overflow: hidden; color: #5f7e8e; font-size: 8px; text-overflow: ellipsis; white-space: nowrap; }
.history-freshness { padding: 3px 6px; border-radius: 999px; color: var(--briefing-green); background: rgba(121, 234, 176, .08); font-size: 8px; white-space: nowrap; }
.history-freshness.is-stale { color: var(--briefing-amber); background: rgba(255, 202, 125, .08); }
.history-freshness.is-unknown { color: #7b929d; background: rgba(123, 146, 157, .08); }
.history-open { align-self: center; grid-column: 2; grid-row: 1 / 4; color: #5e8997; font-size: 14px; }
.history-load-more { min-height: 32px; margin-top: 10px; border: 1px solid rgba(86, 225, 242, .22); border-radius: 6px; color: #8edeea; background: rgba(40, 156, 179, .07); font: inherit; font-size: 9px; cursor: pointer; }
.history-load-more:hover:not(:disabled), .history-load-more:focus-visible { border-color: rgba(86, 225, 242, .54); outline: none; background: rgba(40, 156, 179, .14); }
.history-load-more:disabled { cursor: wait; opacity: .5; }

@keyframes briefingSpin { to { transform: rotate(360deg); } }
@keyframes briefingSkeleton { to { background-position: -220% 0; } }
@keyframes briefingCursor { 50% { opacity: 0; } }
@keyframes historyDrawerIn { from { opacity: .2; transform: translateX(22px); } to { opacity: 1; transform: translateX(0); } }

@media (max-width: 900px) {
  .briefing-header-top { align-items: flex-start; flex-wrap: wrap; }
  .briefing-title-group { flex: 1 1 170px; }
  .briefing-header-actions { width: 100%; justify-content: flex-start; }
  .briefing-status { margin-right: auto; }
  .source-picker { grid-template-columns: 1fr; align-items: start; gap: 20px; min-height: 0; padding: 15px 0 22px; }
  .source-picker-copy p { max-width: 500px; }
}

@media (max-width: 620px) {
  .briefing-header-top { padding: 9px 10px; }
  .briefing-body { padding: 18px 13px 30px; }
  .briefing-eyebrow { display: none; }
  .briefing-status { display: none; }
  .briefing-command { flex: 1; justify-content: center; }
  .briefing-command-group { flex: 1; }
  .source-tab { padding: 0 7px; font-size: 9px; }
  .source-tab small { display: none; }
  .source-overview-item { grid-template-columns: 24px 44px minmax(0, 1fr) 16px; }
  .briefing-export-toolbar { flex-wrap: wrap; }
  .briefing-meta span { padding-inline: 7px; }
  .rendered-report { padding: 17px 13px 28px; }
  .rendered-report :deep(.report-chart) { height: 260px; }
  .rendered-report :deep(.report-source) { grid-template-columns: auto minmax(0, 1fr); }
  .rendered-report :deep(.report-source-domain) { display: none; }
  .history-drawer-panel { width: min(390px, 94%); padding-inline: 12px; }
}

@media (prefers-reduced-motion: reduce) {
  .banner-spinner, .skeleton-heading, .skeleton-line, .skeleton-chart, .streaming-report-body :deep(.streaming-cursor) { animation: none; }
  .source-overview-item, .history-item, .briefing-close-btn { transition: none; }
}
</style>
