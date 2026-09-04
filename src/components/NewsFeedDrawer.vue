<template>
  <Teleport to="body" :disabled="embedded">
    <section
      v-if="isSheetVisible"
      ref="feedRef"
      class="news-feed-drawer"
      :class="{ 'is-peek': isPeek, 'is-dragging': isDragging, 'is-embedded': embedded }"
      :style="sheetStyle"
      :role="open && !embedded ? 'dialog' : undefined"
      :aria-label="open && !embedded ? '混合媒体资讯流' : undefined"
    >
      <div class="news-feed-controls" @pointerdown="startPeekDrag">
        <div
          class="news-feed-handle"
          role="button"
          tabindex="0"
          :aria-label="open ? '下拉收起资讯动态' : '上拉展开资讯动态'"
          :aria-expanded="open"
          @click="toggleSheet"
          @keydown.enter.prevent="toggleSheet"
          @keydown.space.prevent="toggleSheet"
        ></div>
        <button
          type="button"
          class="news-feed-sheet-toggle"
          :aria-label="open ? '收起资讯中心' : '展开资讯中心'"
          :aria-expanded="open"
          @click="toggleSheet"
        >
          <span class="news-feed-sheet-title">资讯中心</span>
          <span class="news-feed-sheet-arrow" aria-hidden="true">{{ open ? '↓' : '↑' }}</span>
        </button>
        <header class="news-feed-header">
          <div class="news-feed-heading">
            <nav class="news-feed-view-tabs" role="tablist" aria-label="资讯视图">
              <button type="button" role="tab" aria-controls="news-feed-view-feed" :aria-selected="activeView === 'feed'" :class="{ active: activeView === 'feed' }" @click="selectView('feed')">资讯动态</button>
              <button type="button" role="tab" aria-controls="news-feed-view-ai" :aria-selected="activeView === 'ai'" :class="{ active: activeView === 'ai' }" @click="selectView('ai')">AI 分析</button>
            </nav>
          </div>
          <div class="news-feed-metrics" aria-label="资讯统计">
            <span><strong>{{ articleTotal }}</strong><small>报道</small></span>
            <span><strong>{{ clusterTotal }}</strong><small>看板位置</small></span>
            <span><strong>{{ locatedTotal }}</strong><small>已定位</small></span>
          </div>
          <div class="news-feed-header-actions"><button type="button" class="primary" :disabled="loading || translationBatchRunning" @click="$emit('refresh')">{{ loading ? '刷新中…' : '刷新资讯' }}</button><button v-if="activeView === 'feed'" type="button" class="translation" :disabled="translationBatchDisabled" :aria-label="translationBatchButtonLabel" :title="translationBatchRunning ? '再次点击停止翻译（当前请求完成后生效）' : translationUnavailable ? '请配置百度翻译环境变量' : '按当前资讯视图逐条翻译外文标题和摘要'" @click="toggleTranslationBatch">{{ translationBatchButtonLabel }}</button><button type="button" class="quiet" aria-label="打开资讯源配置" @click="$emit('configure')">配置</button></div>
        </header>
      </div>
      <div v-if="activeView === 'feed'" class="news-feed-context">
        <div class="news-feed-hot-filter" aria-label="热点词筛选">
          <button
            ref="wordCloudToggleRef"
            type="button"
            class="news-feed-hot-filter-more"
            :disabled="!wordCloudTerms.length"
            :aria-expanded="wordCloudOpen"
            aria-controls="news-feed-word-cloud-popover"
            @click="toggleWordCloudPopover"
          >查看整体词云</button>
          <div class="news-feed-hot-filter-scroll">
            <template v-if="quickWordCloudTerms.length">
              <button
                v-for="term in quickWordCloudTerms"
                :key="`quick-${term.text}`"
                type="button"
                class="news-feed-hot-filter-term"
                :class="{ selected: selectedWord === term.text }"
                :aria-pressed="selectedWord === term.text"
                :title="wordCloudTermLabel(term)"
                @click="toggleWordFilter(term.text)"
              >{{ term.text }}</button>
            </template>
            <span v-else class="news-feed-hot-filter-state">{{ wordCloudEmptyText }}</span>
          </div>
          <button
            v-if="selectedWord"
            type="button"
            class="news-feed-hot-filter-clear"
            @click="clearWordFilter"
          >清除筛选</button>
        </div>
      </div>
      <section v-if="open && activeView === 'ai'" id="news-feed-view-ai" class="news-feed-view-panel news-feed-analysis-panel" aria-label="AI 资讯分析">
        <div class="news-feed-analysis-actions">
          <button type="button" :disabled="analysisLoading || !allBoardItems.length" @click="refreshNewsAnalysis">{{ analysisLoading ? '分析中…' : '重新分析' }}</button>
        </div>
        <div v-if="analysisLoading" class="news-feed-analysis-state" :class="{ 'has-stream': analysisStreamText }">
          <div class="news-feed-analysis-stream-state">
            <span>{{ analysisLoadingText }}</span>
            <p v-if="analysisStreamText" class="news-feed-analysis-stream-text" aria-live="polite">{{ analysisStreamText }}<i class="news-feed-analysis-stream-cursor" aria-hidden="true"></i></p>
          </div>
          <div v-if="!analysisStreamText" class="news-feed-analysis-skeleton" aria-hidden="true">
            <span class="news-feed-analysis-skeleton-overview"></span>
            <div class="news-feed-analysis-skeleton-cards">
              <span v-for="slot in 3" :key="`analysis-skeleton-${slot}`"></span>
            </div>
          </div>
        </div>
        <div v-else-if="analysisState.status === 'unavailable'" class="news-feed-analysis-state">{{ analysisState.message || 'AI 资讯分析未配置' }}</div>
        <div v-else-if="analysisState.status === 'error'" class="news-feed-analysis-state warning">
          <div>{{ analysisState.message || 'AI 资讯分析失败，请重试' }}</div>
          <p v-if="analysisStreamText" class="news-feed-analysis-stream-text">{{ analysisStreamText }}</p>
        </div>
        <div v-else-if="analysisState.status === 'empty'" class="news-feed-analysis-state">当前窗口暂无可分析资讯</div>
        <div v-else-if="!analysisState.analysis" class="news-feed-analysis-state">{{ analysisState.message || '当前资讯窗口尚未生成 AI 分析' }}</div>
        <div v-else class="news-feed-analysis-content news-feed-analysis-content-reveal">
          <p class="news-feed-analysis-overview">{{ analysisState.analysis.overview }}</p>
          <section v-if="analysisState.analysis.themes?.length" class="news-feed-analysis-group">
            <h4>关键主题</h4>
            <div class="news-feed-analysis-cards">
              <button v-for="theme in analysisState.analysis.themes" :key="`theme-${theme.title}`" type="button" class="news-feed-analysis-card" :class="{ selected: selectedAnalysis?.key === `theme-${theme.title}` }" @click="toggleAnalysisFilter(`theme-${theme.title}`, theme.title, theme.itemIds)">
                <strong>{{ theme.title }}</strong><span>{{ theme.summary }}</span><small>关联 {{ theme.itemIds.length }} 个看板位置 · 点击筛选</small>
              </button>
            </div>
          </section>
          <section v-if="analysisState.analysis.supplyChainImpacts?.length" class="news-feed-analysis-group">
            <h4>物资与供应链影响</h4>
            <div class="news-feed-analysis-cards">
              <button v-for="impact in analysisState.analysis.supplyChainImpacts" :key="`impact-${impact.subject}`" type="button" class="news-feed-analysis-card impact" :class="{ selected: selectedAnalysis?.key === `impact-${impact.subject}` }" @click="toggleAnalysisFilter(`impact-${impact.subject}`, impact.subject, impact.itemIds)">
                <strong>{{ impact.subject }} · {{ impact.direction }}</strong><span>{{ impact.summary }}</span><small>关联 {{ impact.itemIds.length }} 个看板位置 · 点击筛选</small>
              </button>
            </div>
          </section>
          <section v-if="analysisState.analysis.watchPoints?.length" class="news-feed-analysis-group">
            <h4>后续关注点</h4>
            <div class="news-feed-analysis-cards">
              <button v-for="point in analysisState.analysis.watchPoints" :key="`watch-${point.text}`" type="button" class="news-feed-analysis-card watch" :class="{ selected: selectedAnalysis?.key === `watch-${point.text}` }" @click="toggleAnalysisFilter(`watch-${point.text}`, point.text, point.itemIds)">
                <strong>关注</strong><span>{{ point.text }}</span><small>关联 {{ point.itemIds.length }} 个看板位置 · 点击筛选</small>
              </button>
            </div>
          </section>
          <small class="news-feed-analysis-disclaimer">AI 生成，仅基于当前资讯标题和摘要；请以原文核验。</small>
        </div>
      </section>
      <div v-else class="news-feed-feed-view">
        <aside
          v-if="wordCloudOpen && wordCloudTerms.length"
          id="news-feed-word-cloud-popover"
          ref="wordCloudPopoverRef"
          class="news-feed-word-cloud-popover"
          aria-label="整体热点词云"
        >
          <div class="news-feed-word-cloud-terms" role="list" aria-label="资讯热点词">
            <button
              v-for="term in wordCloudLayout"
              :key="term.text"
              type="button"
              class="news-feed-word-cloud-term"
              :class="{ selected: selectedWord === term.text }"
              :style="wordCloudStyle(term)"
              :aria-pressed="selectedWord === term.text"
              :aria-label="wordCloudTermLabel(term)"
              :title="wordCloudTermLabel(term)"
              @click="toggleWordFilter(term.text)">
              {{ term.text }}
            </button>
          </div>
        </aside>
        <div v-if="loading" id="news-feed-view-feed" class="news-feed-state">正在读取资讯…</div>
        <div v-else-if="!allBoardItems.length" id="news-feed-view-feed" class="news-feed-state" :class="{ warning: status !== 'empty' }">{{ emptyText }}</div>
        <div v-else-if="!boardItems.length" class="news-feed-state" id="news-feed-view-feed"><span v-if="selectedWord">没有包含“{{ selectedWord }}”的资讯</span><span v-else>没有包含“{{ selectedAnalysis?.label }}”的资讯</span></div>
        <div v-else class="news-feed-list" id="news-feed-view-feed">
        <article v-for="item in boardItems" :key="itemKey(item)" class="news-feed-item" :class="{ located: isLocated(item), 'has-image': Boolean(visibleImage(item)), 'is-textless': !hasCardText(item), 'is-no-media': !visibleImage(item) }">
          <div v-if="visibleImage(item)" class="news-feed-card-background" aria-hidden="true">
            <img :src="visibleImage(item)" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" @error="markImageFailed(item)" />
          </div>
          <div v-if="!visibleImage(item) && !hasCardText(item)" class="news-feed-placeholder" aria-hidden="true"></div>

          <button type="button" class="news-feed-item-main" @click="$emit('select', selectedItem(item))">
            <div class="news-feed-item-topline"><span class="news-feed-source">{{ item.source || '公开来源' }}</span><time>{{ formatDate(item.publishedAt) }}</time><span class="news-feed-location" :class="{ missing: !isLocated(item) }">{{ isLocated(item) ? '已定位' : '未定位' }}</span></div>
            <strong>{{ displayedTitle(item) }}</strong><p>{{ displayedSummary(item) || '暂无摘要' }}</p>
            <div v-if="item.impactHints?.length" class="news-feed-impacts">
              <span v-for="hint in item.impactHints.slice(0, 3)" :key="`${hint.commodity}-${hint.confidence}`">{{ commodityName(hint.commodity) }} {{ Math.round(Number(hint.confidence || 0) * 100) }}%</span>
            </div>
          </button>
          <footer>
            <span>{{ providerLabels(item) }}</span>
            <small v-if="translationError(item)" class="news-feed-translation-error" role="status">{{ translationError(item) }}</small>
            <div v-if="canTranslate(item) && (hasTranslation(item) || translationError(item))" class="news-feed-translation-actions">
              <button v-if="translationError(item)" type="button" :disabled="Boolean(translatingId) || translationBatchRunning || translationUnavailable" :title="translationUnavailable ? '请配置百度翻译环境变量' : undefined" @click.stop="translateItem(item)">{{ translationButtonLabel(item) }}</button>
              <button v-if="hasTranslation(item)" type="button" @click.stop="toggleTranslation(item)">{{ showingTranslation(item) ? '查看原文' : '查看译文' }}</button>
            </div>
            <a v-if="originalUrl(item)" :href="originalUrl(item)" target="_blank" rel="noopener noreferrer" @click.stop>原文 ↗</a>
          </footer>
        </article>
        </div>
      </div>
    </section>
  </Teleport>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { fetchNewsTranslationStatus, generateNewsAnalysisStream, translateNewsItem } from '../map/mapApi.js'
import { flattenNewsItems, mediaFor, safeMediaUrl } from '../utils/newsMedia.js'
import { layoutNewsWordCloud } from '../utils/wordCloudLayout.js'

const props = defineProps({ open: { type: Boolean, default: false }, peek: { type: Boolean, default: false }, embedded: { type: Boolean, default: false }, items: { type: Array, default: () => [] }, loading: { type: Boolean, default: false }, days: { type: Number, default: 2 }, status: { type: String, default: 'empty' }, warnings: { type: Array, default: () => [] }, providerRuns: { type: Array, default: () => [] }, articleCount: { type: Number, default: null }, clusterCount: { type: Number, default: null }, locatedCount: { type: Number, default: null }, wordCloud: { type: Object, default: () => ({ status: 'empty', documentCount: 0, terms: [] }) } })
const emit = defineEmits(['close', 'configure', 'expand', 'layout', 'select', 'refresh'])
const feedRef = ref(null)
const wordCloudPopoverRef = ref(null)
const wordCloudToggleRef = ref(null)
const failedImages = ref(new Set())
const translationStatus = ref(null)
const translations = ref(new Map())
const translationErrors = ref(new Map())
const translatingId = ref('')
const translationBatchRunning = ref(false)
const translationBatchTotal = ref(0)
const translationBatchCompleted = ref(0)
const translationBatchFailed = ref(0)
const translationBatchMessage = ref('')
const translationBatchStopRequested = ref(false)
const wordCloudOpen = ref(false)
const selectedWord = ref('')
const activeView = ref('feed')
const analysisState = ref({ status: 'missing', documentCount: 0, analysis: null, message: '当前资讯窗口尚未生成 AI 分析' })
const analysisLoading = ref(false)
const analysisLoadingText = ref('正在检查分析缓存…')
const analysisStreamText = ref('')
const analysisError = ref('')
// Keep a completed result across feed/AI tab switches. The signature guards
// against reusing it after the news snapshot or time window changes.
const analysisLoadedSignature = ref('')
const analysisActiveSignature = ref('')
const selectedAnalysis = ref(null)
const shownTranslations = ref(new Set())
// Keep the resident/peek state to a compact control strip. The full drawer
// still grows from its measured content when opened or dragged.
const PEEK_SHEET_HEIGHT = 72
const PEEK_TABLET_HEIGHT = 72
const PEEK_MOBILE_HEIGHT = 72
const MAX_SHEET_HEIGHT = 780
const WORD_CLOUD_CANVAS_SIZE = 280
const WORD_CLOUD_PADDING = 10
const ANALYSIS_MAX_DOCUMENTS = 16
const dragHeight = ref(null)
const isDragging = ref(false)
let peekDragStartY = null
let peekDragStartHeight = PEEK_SHEET_HEIGHT
let peekDragTargetHeight = PEEK_SHEET_HEIGHT
let peekDragPointerId = null
let peekDragListening = false
let peekDragMoved = false
let peekDragFinishTimer = 0
let suppressClickTimer = 0
let suppressNextSheetClick = false
let feedResizeObserver = null
let analysisRequestRevision = 0
let analysisStreamController = null
let analysisWarmTimer = 0
let analysisStreamFlushTimer = 0
let analysisStreamPendingText = ''
function currentPeekHeight() {
  if (typeof window === 'undefined') return PEEK_SHEET_HEIGHT
  if (window.innerWidth <= 680) return PEEK_MOBILE_HEIGHT
  if (window.innerWidth <= 980) return PEEK_TABLET_HEIGHT
  return PEEK_SHEET_HEIGHT
}
const allBoardItems = computed(() => flattenNewsItems(props.items))
const analysisDatasetSignature = computed(() => allBoardItems.value
  .slice(0, ANALYSIS_MAX_DOCUMENTS)
  .map(item => `${itemKey(item)}\u0000${cardTitle(item).replace(/\s+/g, ' ').slice(0, 140)}\u0000${cardSummary(item).replace(/\s+/g, ' ').slice(0, 180)}`)
  .join('\u0001'))
function finiteCount(value, fallback) {
  const count = Number(value)
  return Number.isFinite(count) ? Math.max(0, count) : fallback
}
const articleTotal = computed(() => props.articleCount == null
  ? allBoardItems.value.length
  : finiteCount(props.articleCount, 0))
const clusterTotal = computed(() => props.clusterCount == null ? new Set(allBoardItems.value.map(aggregateKey)).size : finiteCount(props.clusterCount, allBoardItems.value.length))
const locatedTotal = computed(() => props.locatedCount == null ? allBoardItems.value.filter(isLocated).length : finiteCount(props.locatedCount, 0))
const daysLabel = computed(() => `近 ${Math.max(1, Number(props.days) || 2)} 天`)
const wordCloudTerms = computed(() => {
  const terms = Array.isArray(props.wordCloud?.terms) ? props.wordCloud.terms : []
  return terms
    .map(term => ({
      text: String(term?.text || '').trim(),
      count: Math.max(0, Number(term?.count) || 0),
      itemIds: Array.isArray(term?.itemIds) ? term.itemIds.map(value => String(value || '')).filter(Boolean) : [],
      articleIds: Array.isArray(term?.articleIds) ? term.articleIds.map(value => String(value || '')).filter(Boolean) : [],
    }))
    .filter(term => term.text && term.count > 0)
})
const quickWordCloudTerms = computed(() => wordCloudTerms.value.slice(0, 18))
const wordCloudMinCount = computed(() => {
  const counts = wordCloudTerms.value.map(term => term.count).filter(count => count > 0)
  return counts.length ? Math.min(...counts) : 0
})
const wordCloudMaxCount = computed(() => Math.max(1, ...wordCloudTerms.value.map(term => term.count)))
function wordCloudWeight(term) {
  const min = wordCloudMinCount.value
  const max = wordCloudMaxCount.value
  if (max <= min) return 0.5
  return Math.min(1, Math.max(0, (Math.log1p(term.count) - Math.log1p(min)) / (Math.log1p(max) - Math.log1p(min))))
}
function estimateWordCloudWidth(text, fontSize) {
  const units = [...String(text || '')].reduce((total, character) => {
    if (/[㐀-䶿一-鿿豈-﫿]/.test(character)) return total + 1
    if (/[A-Za-z0-9]/.test(character)) return total + 0.56
    return total + 0.42
  }, 0)
  // Keep a small safety room for the real font metrics and button padding.
  // Overestimating English glyphs by too much makes the spiral look sparse
  // and pushes otherwise placeable terms into the scroll-only overflow area.
  return Math.min(WORD_CLOUD_CANVAS_SIZE - WORD_CLOUD_PADDING * 2, Math.max(24, units * fontSize * 1.02 + 12))
}
function rectanglesOverlap(first, second, gap = 2) {
  return !(first.right + gap <= second.left || second.right + gap <= first.left || first.bottom + gap <= second.top || second.bottom + gap <= first.top)
}
function wordCloudHash(value, index) {
  let hash = 2166136261 ^ index
  for (const character of String(value || '')) {
    hash ^= character.codePointAt(0)
    hash = Math.imul(hash, 16777619)
  }
  return (hash >>> 0) / 4294967296
}
function isWordCloudCandidateFree(candidate, placed) {
  return !placed.some(existing => rectanglesOverlap(candidate, existing))
}
function buildWordCloudLayout(terms) {
  if (!terms.length) return []

  // Keep the API's frequency order. The first (largest) word starts in the
  // visual centre, then later words spiral outward with a small deterministic
  // jitter. This keeps the hierarchy obvious while packing the terms into a
  // compact, cloud-like cluster instead of a loose column.
  const prepared = terms.map((term, index) => {
    const weight = wordCloudWeight(term)
    return {
      ...term,
      weight,
      baseDesktopSize: 12 + weight * 24,
      baseMobileSize: 11 + weight * 19,
      jitter: wordCloudHash(term.text, index),
    }
  })
  const estimatedArea = prepared.reduce((total, term) => {
    const width = estimateWordCloudWidth(term.text, term.baseDesktopSize)
    const height = term.baseDesktopSize * 1.32 + 8
    return total + width * height
  }, 0)
  const availableArea = (WORD_CLOUD_CANVAS_SIZE - WORD_CLOUD_PADDING * 2) ** 2
  // Busy feeds keep the 12–36px hierarchy but scale the whole set together,
  // preserving strict frequency ordering while leaving enough room to place
  // every term without collisions.
  const sizeScale = Math.max(0.66, Math.min(1, Math.sqrt((availableArea * 0.9) / Math.max(1, estimatedArea))))
  const placed = []
  const placementGap = 2
  const cloudCenter = WORD_CLOUD_CANVAS_SIZE / 2

  return prepared.map(term => {
    const desktopSize = 12 + (term.baseDesktopSize - 12) * sizeScale
    const mobileSize = 11 + (term.baseMobileSize - 11) * sizeScale
    const width = estimateWordCloudWidth(term.text, desktopSize)
    const height = desktopSize * 1.28 + 3
    const halfWidth = width / 2
    const halfHeight = height / 2
    const jitterAngle = (term.jitter - 0.5) * 0.22
    const jitterRadius = (term.jitter - 0.5) * 3
    let rectangle = null

    // First use an edge-anchor packer. It proposes positions immediately
    // beside rectangles already placed, then keeps the candidate nearest the
    // centre. This fills internal holes better than a sparse spiral while
    // retaining deterministic, slightly irregular placement.
    const anchorCandidates = [{ x: cloudCenter, y: cloudCenter, order: 0 }]
    for (const existing of placed) {
      const xOffsets = [
        existing.left - placementGap - halfWidth,
        existing.right + placementGap + halfWidth,
        existing.left - placementGap - halfWidth,
        existing.right + placementGap + halfWidth,
        existing.left + halfWidth,
        existing.right - halfWidth,
        existing.left + halfWidth,
        existing.right - halfWidth,
      ]
      const yOffsets = [
        existing.top - placementGap - halfHeight,
        existing.top - placementGap - halfHeight,
        existing.bottom + placementGap + halfHeight,
        existing.bottom + placementGap + halfHeight,
        existing.top - placementGap - halfHeight,
        existing.top - placementGap - halfHeight,
        existing.bottom + placementGap + halfHeight,
        existing.bottom + placementGap + halfHeight,
      ]
      for (let index = 0; index < xOffsets.length; index += 1) {
        anchorCandidates.push({ x: xOffsets[index], y: yOffsets[index], order: index })
      }
    }
    anchorCandidates
      .sort((first, second) => {
        const firstDistance = Math.hypot(first.x - cloudCenter, first.y - cloudCenter)
        const secondDistance = Math.hypot(second.x - cloudCenter, second.y - cloudCenter)
        return firstDistance - secondDistance || first.order - second.order || term.jitter - 0.5
      })
      .some(candidateCenter => {
        const candidate = {
          left: candidateCenter.x - halfWidth,
          top: candidateCenter.y - halfHeight,
          right: candidateCenter.x + halfWidth,
          bottom: candidateCenter.y + halfHeight,
        }
        if (candidate.left < WORD_CLOUD_PADDING || candidate.right > WORD_CLOUD_CANVAS_SIZE - WORD_CLOUD_PADDING) return false
        if (candidate.top < WORD_CLOUD_PADDING || candidate.bottom > WORD_CLOUD_CANVAS_SIZE - WORD_CLOUD_PADDING) return false
        if (!isWordCloudCandidateFree(candidate, placed)) return false
        rectangle = candidate
        return true
      })

    // If anchors cannot place a long or unusually shaped term, fall back to a
    // compact centre-out spiral before using the scroll-only grid.
    for (let step = 0; step < 2600 && !rectangle; step += 1) {
      const angle = step * 0.49 + jitterAngle
      const radius = step === 0 ? 0 : 2.15 * Math.sqrt(step) + jitterRadius
      const originX = Math.max(WORD_CLOUD_PADDING + halfWidth, Math.min(WORD_CLOUD_CANVAS_SIZE - WORD_CLOUD_PADDING - halfWidth, cloudCenter))
      const originY = Math.max(WORD_CLOUD_PADDING + halfHeight, Math.min(WORD_CLOUD_CANVAS_SIZE - WORD_CLOUD_PADDING - halfHeight, cloudCenter))
      const centerX = originX + radius * Math.cos(angle)
      const centerY = originY + radius * Math.sin(angle)
      const candidate = {
        left: centerX - halfWidth,
        top: centerY - halfHeight,
        right: centerX + halfWidth,
        bottom: centerY + halfHeight,
      }
      if (candidate.left < WORD_CLOUD_PADDING || candidate.right > WORD_CLOUD_CANVAS_SIZE - WORD_CLOUD_PADDING) continue
      if (candidate.top < WORD_CLOUD_PADDING || candidate.bottom > WORD_CLOUD_CANVAS_SIZE - WORD_CLOUD_PADDING) continue
      if (isWordCloudCandidateFree(candidate, placed)) rectangle = candidate
    }

    // A dense or unusually long result may exceed the first viewport. Search
    // a deterministic row/grid below it so the container can scroll while the
    // no-overlap guarantee remains intact. This is a real placement, never a
    // duplicated centre fallback.
    if (!rectangle) {
      const gridStep = 6
      const virtualBottom = WORD_CLOUD_CANVAS_SIZE * 4
      for (let top = WORD_CLOUD_PADDING; top <= virtualBottom - height - WORD_CLOUD_PADDING && !rectangle; top += gridStep) {
        for (let left = WORD_CLOUD_PADDING; left <= WORD_CLOUD_CANVAS_SIZE - width - WORD_CLOUD_PADDING; left += gridStep) {
          const candidate = { left, top, right: left + width, bottom: top + height }
          if (isWordCloudCandidateFree(candidate, placed)) {
            rectangle = candidate
            break
          }
        }
      }
    }

    // The virtual grid is intentionally generous. This guard only protects
    // against malformed font metrics; it creates a unique row, so it still
    // cannot place two buttons over one another.
    if (!rectangle) {
      const rowTop = placed.reduce(
        (bottom, existing) => Math.max(bottom, existing.bottom + 8),
        WORD_CLOUD_CANVAS_SIZE * 4,
      )
      rectangle = {
        left: WORD_CLOUD_PADDING,
        top: rowTop,
        right: WORD_CLOUD_PADDING + width,
        bottom: rowTop + height,
      }
    }
    placed.push(rectangle)
    return {
      text: term.text,
      count: term.count,
      itemIds: term.itemIds,
      articleIds: term.articleIds,
      weight: term.weight,
      desktopSize,
      mobileSize,
      left: ((rectangle.left + rectangle.right) / 2 / WORD_CLOUD_CANVAS_SIZE) * 100,
      top: ((rectangle.top + rectangle.bottom) / 2 / WORD_CLOUD_CANVAS_SIZE) * 100,
    }
  })
}
const wordCloudLayout = ref([])
let wordCloudLayoutRevision = 0
async function refreshWordCloudLayout(terms) {
  const revision = ++wordCloudLayoutRevision
  const fallback = buildWordCloudLayout(terms)
  wordCloudLayout.value = fallback
  if (!terms.length) return
  const laidOut = await layoutNewsWordCloud(terms, { size: WORD_CLOUD_CANVAS_SIZE })
  if (revision !== wordCloudLayoutRevision || !laidOut.length) return
  wordCloudLayout.value = laidOut
}
const selectedWordTerm = computed(() => wordCloudTerms.value.find(term => term.text === selectedWord.value) || null)
const boardItems = computed(() => {
  const exactArticleIds = selectedWord.value && selectedWordTerm.value?.articleIds?.length
    ? new Set(selectedWordTerm.value.articleIds)
    : null
  const ids = selectedWord.value
    ? new Set(selectedWordTerm.value?.itemIds || [])
    : selectedAnalysis.value
      ? new Set(selectedAnalysis.value.itemIds || [])
      : null
  if (exactArticleIds) return allBoardItems.value.filter(item => exactArticleIds.has(itemKey(item)))
  if (!ids) return allBoardItems.value
  return allBoardItems.value.filter(item => ids.has(itemKey(item)) || ids.has(aggregateKey(item)))
})
const pendingTranslations = computed(() => boardItems.value.filter(item => canTranslate(item) && !hasTranslation(item)))
const wordCloudEmptyText = computed(() => {
  if (props.status === 'unavailable') return '资讯服务不可用，暂时无法计算热点'
  if (props.status === 'warming' || props.loading) return '资讯加载后将自动生成热点词云'
  return '当前窗口内暂无足够文本可提取热点'
})
const emptyText = computed(() => props.status === 'unavailable' ? '资讯服务暂时不可用，请稍后重试' : props.status === 'empty' ? '当前来源和时间范围内暂无资讯' : '暂无可展示资讯')
const isSheetVisible = computed(() => Boolean(props.open || props.peek || isDragging.value))
const isPeek = computed(() => Boolean(props.peek && !props.open && !isDragging.value))
const sheetStyle = computed(() => dragHeight.value === null ? undefined : {
  height: `${dragHeight.value}px`,
  maxHeight: `${dragHeight.value}px`,
  overflow: 'hidden',
})
function cardTitle(item) { return String(item?.title || item?.name || '').trim() }
function cardSummary(item) { return String(item?.summary || '').trim() }
function wordCloudStyle(term) {
  const weight = Number.isFinite(term.weight) ? term.weight : wordCloudWeight(term)
  const desktopSize = Number.isFinite(term.desktopSize) ? term.desktopSize : 12 + weight * 24
  const mobileSize = Number.isFinite(term.mobileSize) ? term.mobileSize : 11 + weight * 19
  return {
    '--word-cloud-size': `${desktopSize.toFixed(4)}px`,
    '--word-cloud-size-mobile': `${mobileSize.toFixed(4)}px`,
    left: `${Number.isFinite(term.left) ? term.left.toFixed(3) : 50}%`,
    top: `${Number.isFinite(term.top) ? term.top.toFixed(3) : 50}%`,
    fontWeight: String(Math.round(420 + weight * 260)),
    opacity: `${(0.56 + weight * 0.42).toFixed(2)}`,
  }
}
function wordCloudTermLabel(term) {
  return `${term.text}：${term.count} 篇报道，${term.itemIds.length} 个看板位置`
}
function selectView(view) {
  if (!['feed', 'ai'].includes(view)) return
  wordCloudOpen.value = false
  activeView.value = view
}
function toggleWordFilter(text) {
  if (!wordCloudTerms.value.some(term => term.text === text)) return
  selectedAnalysis.value = null
  selectedWord.value = selectedWord.value === text ? '' : text
  wordCloudOpen.value = false
  activeView.value = 'feed'
}
function clearWordFilter() { selectedWord.value = ''; wordCloudOpen.value = false }
function toggleWordCloudPopover() {
  if (!wordCloudTerms.value.length) return
  wordCloudOpen.value = !wordCloudOpen.value
}
function handleWordCloudOutsidePointer(event) {
  if (!wordCloudOpen.value) return
  const target = event.target
  if (wordCloudPopoverRef.value?.contains(target) || wordCloudToggleRef.value?.contains(target)) return
  wordCloudOpen.value = false
}
function handleWordCloudEscape(event) {
  if (event.key !== 'Escape' || !wordCloudOpen.value) return
  wordCloudOpen.value = false
  wordCloudToggleRef.value?.focus()
}
function toggleAnalysisFilter(key, label, itemIds) {
  const ids = Array.isArray(itemIds) ? itemIds.map(value => String(value || '')).filter(Boolean) : []
  if (!ids.length) return
  selectedWord.value = ''
  selectedAnalysis.value = selectedAnalysis.value?.key === key ? null : { key, label, itemIds: ids }
  activeView.value = 'feed'
}
function clearAnalysisFilter() { selectedAnalysis.value = null }
function resetAnalysisStreamText() {
  if (analysisStreamFlushTimer) window.clearTimeout(analysisStreamFlushTimer)
  analysisStreamFlushTimer = 0
  analysisStreamPendingText = ''
  analysisStreamText.value = ''
}
function flushAnalysisStreamText() {
  if (analysisStreamFlushTimer) window.clearTimeout(analysisStreamFlushTimer)
  analysisStreamFlushTimer = 0
  if (!analysisStreamPendingText) return
  analysisStreamText.value += analysisStreamPendingText
  analysisStreamPendingText = ''
}
function scheduleAnalysisStreamText(text) {
  analysisStreamPendingText += String(text || '')
  if (analysisStreamFlushTimer || !analysisStreamPendingText) return
  analysisStreamFlushTimer = window.setTimeout(flushAnalysisStreamText, 32)
}
function handleAnalysisStreamEvent(event) {
  if (event?.event === 'status') {
    if (event.data?.message) analysisLoadingText.value = String(event.data.message)
    else {
      const phaseMessages = { cache_lookup: '正在检查分析缓存…', queued: '正在生成 AI 资讯分析', streaming: 'AI 正在输出分析', complete: '分析完成，正在整理结果' }
      if (phaseMessages[event.data?.phase]) analysisLoadingText.value = phaseMessages[event.data.phase]
    }
  }
  if (event?.event !== 'token') return
  const text = typeof event.data === 'object' ? event.data?.text : event.data
  if (text) scheduleAnalysisStreamText(text)
}
function applyAnalysisPayload(payload) {
  const next = payload && typeof payload === 'object' ? payload : { status: 'error', message: 'AI 资讯分析返回格式无效' }
  const analysis = next.analysis && typeof next.analysis === 'object'
    ? {
        overview: String(next.analysis.overview || '').trim(),
        themes: Array.isArray(next.analysis.themes) ? next.analysis.themes.map(row => ({ title: String(row?.title || '').trim(), summary: String(row?.summary || '').trim(), itemIds: Array.isArray(row?.itemIds) ? row.itemIds.map(value => String(value || '')).filter(Boolean) : [] })).filter(row => row.title && row.summary && row.itemIds.length) : [],
        supplyChainImpacts: Array.isArray(next.analysis.supplyChainImpacts) ? next.analysis.supplyChainImpacts.map(row => ({ subject: String(row?.subject || '').trim(), direction: String(row?.direction || '不确定'), summary: String(row?.summary || '').trim(), itemIds: Array.isArray(row?.itemIds) ? row.itemIds.map(value => String(value || '')).filter(Boolean) : [] })).filter(row => row.subject && row.summary && row.itemIds.length) : [],
        watchPoints: Array.isArray(next.analysis.watchPoints) ? next.analysis.watchPoints.map(row => ({ text: String(row?.text || '').trim(), itemIds: Array.isArray(row?.itemIds) ? row.itemIds.map(value => String(value || '')).filter(Boolean) : [] })).filter(row => row.text && row.itemIds.length) : [],
      }
    : null
  analysisState.value = { ...next, analysis }
  if (selectedAnalysis.value) {
    const validIds = new Set(allBoardItems.value.flatMap(item => [itemKey(item), aggregateKey(item)]))
    const availableKeys = analysis
      ? new Set([
          ...analysis.themes.map(row => `theme-${row.title}`),
          ...analysis.supplyChainImpacts.map(row => `impact-${row.subject}`),
          ...analysis.watchPoints.map(row => `watch-${row.text}`),
        ])
      : new Set()
    if (!availableKeys.has(selectedAnalysis.value.key) || !selectedAnalysis.value.itemIds.some(id => validIds.has(id))) clearAnalysisFilter()
  }
}
function cancelNewsAnalysis() {
  if (analysisWarmTimer) window.clearTimeout(analysisWarmTimer)
  analysisWarmTimer = 0
  analysisRequestRevision += 1
  analysisStreamController?.abort()
  analysisStreamController = null
  analysisActiveSignature.value = ''
  analysisLoading.value = false
  flushAnalysisStreamText()
}
function scheduleNewsAnalysis(force = false) {
  if (analysisWarmTimer) window.clearTimeout(analysisWarmTimer)
  analysisWarmTimer = 0
  if (force) {
    void loadNewsAnalysis(true)
    return
  }
  if (!(props.open || props.peek) || props.loading || !allBoardItems.value.length) return
  // Let the news snapshot settle before starting a model request. A feed
  // refresh often updates loading/items in separate reactive ticks.
  analysisWarmTimer = window.setTimeout(() => {
    analysisWarmTimer = 0
    if (props.open && allBoardItems.value.length) void loadNewsAnalysis(false)
    else if (props.peek && allBoardItems.value.length) void loadNewsAnalysis(false)
  }, 300)
}
async function loadNewsAnalysis(force = false) {
  const analysisResident = props.open || props.peek
  if (!analysisResident || props.loading || !allBoardItems.value.length) {
    if (!analysisResident || props.loading) cancelNewsAnalysis()
    if (!allBoardItems.value.length) {
      cancelNewsAnalysis()
      applyAnalysisPayload({ status: 'empty', documentCount: 0, analysis: null, message: '当前窗口暂无可分析资讯' })
    }
    return
  }
  if (!force
    && analysisState.value?.status === 'available'
    && analysisState.value?.analysis
    && analysisLoadedSignature.value === analysisDatasetSignature.value) return
  if (!force && analysisLoading.value && analysisActiveSignature.value === analysisDatasetSignature.value) return
  analysisStreamController?.abort()
  analysisStreamController = null
  const revision = ++analysisRequestRevision
  const requestSignature = analysisDatasetSignature.value
  analysisActiveSignature.value = requestSignature
  analysisLoading.value = true
  analysisLoadingText.value = force ? '正在重新分析当前资讯…' : '正在读取缓存或生成分析…'
  resetAnalysisStreamText()
  analysisError.value = ''
  const limit = Math.min(ANALYSIS_MAX_DOCUMENTS, Math.max(1, allBoardItems.value.length))
  let streamController = null
  try {
    let payload
    streamController = new AbortController()
    analysisStreamController = streamController
    payload = await generateNewsAnalysisStream(props.days, limit, force, {
      signal: streamController.signal,
      onEvent: handleAnalysisStreamEvent,
    })
    if (revision !== analysisRequestRevision) return
    applyAnalysisPayload(payload)
    if (payload?.status === 'available') analysisLoadedSignature.value = requestSignature
  } catch (error) {
    if (revision !== analysisRequestRevision) return
    analysisError.value = String(error?.message || 'AI 资讯分析失败，请稍后重试')
    applyAnalysisPayload({ status: 'error', documentCount: allBoardItems.value.length, analysis: null, message: analysisError.value })
  } finally {
    flushAnalysisStreamText()
    if (revision === analysisRequestRevision) {
      analysisLoading.value = false
      analysisActiveSignature.value = ''
    }
    if (analysisStreamController === streamController) analysisStreamController = null
  }
}
function refreshNewsAnalysis() { scheduleNewsAnalysis(true) }
function itemKey(item) {
  const explicitKey = item?.id || item?.url || item?.sourceUrl
  if (explicitKey) return String(explicitKey)
  return `${cardTitle(item)}\u0000${cardSummary(item)}`
}
function aggregateKey(item) { return String(item?.aggregateId || itemKey(item)) }
function isLikelyChinese(text) {
  const value = String(text || '')
  const han = (value.match(/[\u3400-\u9fff]/g) || []).length
  const latin = (value.match(/[A-Za-zÀ-ÖØ-öø-ÿ]/g) || []).length
  return han >= 2 && han >= Math.max(1, latin * 2)
}
function canTranslate(item) {
  return Boolean(cardTitle(item) || cardSummary(item)) && !isLikelyChinese(`${cardTitle(item)} ${cardSummary(item)}`)
}
function translationFor(item) {
  const translation = translations.value.get(itemKey(item))
  if (!translation) return null
  return translation.sourceTitle === cardTitle(item) && translation.sourceSummary === cardSummary(item)
    ? translation
    : null
}
function hasTranslation(item) { return Boolean(translationFor(item)) }
function showingTranslation(item) { return shownTranslations.value.has(itemKey(item)) && hasTranslation(item) }
function translationPending(item) { return translatingId.value === itemKey(item) }
function translationError(item) { return translationErrors.value.get(itemKey(item)) || '' }
function displayedTitle(item) {
  const translation = translationFor(item)
  return showingTranslation(item) && translation?.title ? translation.title : (cardTitle(item) || '未命名资讯')
}
function displayedSummary(item) {
  const translation = translationFor(item)
  return showingTranslation(item) && translation?.summary ? translation.summary : cardSummary(item)
}
function translationButtonLabel(item) {
  if (translationPending(item)) return '翻译中…'
  if (translationError(item)) return '重试翻译'
  return '翻译'
}
const translationUnavailable = computed(() => translationStatus.value?.configured === false)
const translationStatusPending = computed(() => translationStatus.value === null)
const translationBatchButtonLabel = computed(() => {
  if (translationStatusPending.value) return '检查翻译…'
  if (translationBatchRunning.value) return `${translationBatchStopRequested.value ? '停止中' : '翻译中'} ${translationBatchCompleted.value}/${translationBatchTotal.value}`
  if (translationUnavailable.value) return '翻译未配置'
  const count = pendingTranslations.value.length
  return count ? `翻译外文（${count}）` : '无待翻译'
})
const translationBatchDisabled = computed(() => props.loading || translationStatusPending.value || translationUnavailable.value || translationBatchStopRequested.value || (!translationBatchRunning.value && !pendingTranslations.value.length))
function selectedItem(item) {
  const translation = translationFor(item)
  if (!translation || !showingTranslation(item)) return item
  return {
    ...item,
    title: translation.title || cardTitle(item),
    name: translation.title || cardTitle(item),
    summary: translation.summary || cardSummary(item),
    originalTitle: cardTitle(item),
    originalSummary: cardSummary(item),
    translationProvider: translation.provider || null,
    translationSourceLanguage: translation.sourceLanguage || null,
  }
}
async function translateItem(item) {
  const key = itemKey(item)
  if (!key || !canTranslate(item) || translatingId.value || translationUnavailable.value) return false
  translatingId.value = key
  const nextErrors = new Map(translationErrors.value)
  nextErrors.delete(key)
  translationErrors.value = nextErrors
  try {
    const result = await translateNewsItem(cardTitle(item), cardSummary(item))
    const nextTranslations = new Map(translations.value)
    nextTranslations.set(key, {
      title: String(result?.translatedTitle || cardTitle(item)).trim(),
      summary: String(result?.translatedSummary || cardSummary(item)).trim(),
      sourceTitle: cardTitle(item),
      sourceSummary: cardSummary(item),
      provider: result?.provider || null,
      sourceLanguage: result?.sourceLanguage || null,
      cacheHit: Boolean(result?.cacheHit),
    })
    translations.value = nextTranslations
    const nextShown = new Set(shownTranslations.value)
    nextShown.add(key)
    shownTranslations.value = nextShown
    return true
  } catch (error) {
    const message = String(error?.message || '翻译失败，请稍后重试')
    const failed = new Map(translationErrors.value)
    failed.set(key, message)
    translationErrors.value = failed
    return false
  } finally {
    if (translatingId.value === key) translatingId.value = ''
  }
}
async function translateAllNews() {
  if (translationBatchDisabled.value) return
  const queue = pendingTranslations.value.slice()
  if (!queue.length) return
  translationBatchRunning.value = true
  translationBatchTotal.value = queue.length
  translationBatchCompleted.value = 0
  translationBatchFailed.value = 0
  translationBatchMessage.value = ''
  translationBatchStopRequested.value = false
  try {
    for (const item of queue) {
      if (translationBatchStopRequested.value) break
      const translated = await translateItem(item)
      translationBatchCompleted.value += 1
      if (!translated) translationBatchFailed.value += 1
    }
    const translatedCount = translationBatchCompleted.value - translationBatchFailed.value
    const stopped = translationBatchStopRequested.value && translationBatchCompleted.value < translationBatchTotal.value
    translationBatchMessage.value = stopped
      ? `已停止，已翻译 ${translatedCount} 条，剩余 ${translationBatchTotal.value - translationBatchCompleted.value} 条`
      : translationBatchFailed.value
      ? `已翻译 ${translatedCount} 条，${translationBatchFailed.value} 条失败，可重试`
      : `已完成 ${translatedCount} 条外文翻译`
  } finally {
    translationBatchRunning.value = false
    translationBatchStopRequested.value = false
  }
}
function toggleTranslationBatch() {
  if (translationBatchRunning.value) {
    stopTranslationBatch()
    return
  }
  void translateAllNews()
}
function stopTranslationBatch() {
  if (!translationBatchRunning.value) return
  translationBatchStopRequested.value = true
}
function toggleTranslation(item) {
  const key = itemKey(item)
  if (!hasTranslation(item)) return
  const nextShown = new Set(shownTranslations.value)
  if (nextShown.has(key)) nextShown.delete(key)
  else nextShown.add(key)
  shownTranslations.value = nextShown
}
function hasCardText(item) {
  const hasImpactHints = Array.isArray(item?.impactHints) && item.impactHints.length > 0
  return Boolean(cardTitle(item) || cardSummary(item) || hasImpactHints)
}
function originalUrl(item) { return safeMediaUrl(item?.url || item?.sourceUrl, { requireHttps: false }) }
function visibleImage(item) { if (failedImages.value.has(itemKey(item))) return ''; const video = mediaFor(item, 'video'); return safeMediaUrl(video?.thumbnailUrl || mediaFor(item, 'image')?.url) }
function markImageFailed(item) { failedImages.value = new Set([...failedImages.value, itemKey(item)]) }
function isLocated(item) { return Number.isFinite(Number(item?.lon ?? item?.longitude)) && Number.isFinite(Number(item?.lat ?? item?.latitude)) }
function closeDrawer() { activeView.value = 'feed'; wordCloudOpen.value = false; emit('close') }
function expandDrawer() { emit('expand') }
function toggleSheet() {
  if (suppressNextSheetClick) {
    suppressNextSheetClick = false
    return
  }
  if (props.open) closeDrawer()
  else expandDrawer()
}
function viewportSheetMaxHeight() {
  const viewportHeight = typeof window === 'undefined' ? 900 : Number(window.innerHeight) || 900
  return Math.max(currentPeekHeight(), Math.min(MAX_SHEET_HEIGHT, viewportHeight * .72))
}
function naturalSheetHeight() {
  const scrollHeight = Number(feedRef.value?.scrollHeight)
  if (!Number.isFinite(scrollHeight) || scrollHeight <= 0) return viewportSheetMaxHeight()
  return Math.max(currentPeekHeight(), Math.min(viewportSheetMaxHeight(), scrollHeight))
}
function detachPeekDragListeners() {
  if (!peekDragListening) return
  document.removeEventListener('pointermove', handlePeekDrag)
  document.removeEventListener('pointerup', handlePeekDragEnd)
  document.removeEventListener('pointercancel', handlePeekDragCancel)
  peekDragListening = false
}
function stopPeekDrag() {
  if (peekDragFinishTimer) window.clearTimeout(peekDragFinishTimer)
  if (suppressClickTimer) window.clearTimeout(suppressClickTimer)
  peekDragFinishTimer = 0
  suppressClickTimer = 0
  detachPeekDragListeners()
  peekDragStartY = null
  peekDragStartHeight = PEEK_SHEET_HEIGHT
  peekDragTargetHeight = PEEK_SHEET_HEIGHT
  peekDragPointerId = null
  peekDragMoved = false
  suppressNextSheetClick = false
  isDragging.value = false
  dragHeight.value = null
  // Clear the live-drag flag even when the pointer moved less than the
  // threshold (or was cancelled). ResizeObserver may not fire because the
  // sheet height did not change, so explicitly publish the settled state.
  reportLayout()
}
function handlePeekDrag(event) {
  if (peekDragStartY === null || !isDragging.value || (peekDragPointerId !== null && event.pointerId !== peekDragPointerId)) return
  const delta = peekDragStartY - event.clientY
  if (Math.abs(delta) > 3) {
    peekDragMoved = true
    suppressNextSheetClick = true
  }
  dragHeight.value = Math.max(PEEK_SHEET_HEIGHT, Math.min(peekDragTargetHeight, peekDragStartHeight + delta))
  dragHeight.value = Math.max(currentPeekHeight(), dragHeight.value)
  reportLayout()
  event.preventDefault()
}
function handlePeekDragEnd(event) {
  if (peekDragPointerId !== null && event.pointerId !== peekDragPointerId) return
  if (peekDragStartY === null) return
  if (!peekDragMoved) {
    stopPeekDrag()
    return
  }
  const peekHeight = currentPeekHeight()
  const midpoint = PEEK_SHEET_HEIGHT + (peekDragTargetHeight - PEEK_SHEET_HEIGHT) / 2
  const responsiveMidpoint = peekHeight + (peekDragTargetHeight - peekHeight) / 2
  const shouldOpen = dragHeight.value >= (peekHeight === PEEK_SHEET_HEIGHT ? midpoint : responsiveMidpoint)
  const finalHeight = shouldOpen ? peekDragTargetHeight : peekHeight
  dragHeight.value = finalHeight
  reportLayout()
  suppressNextSheetClick = true
  detachPeekDragListeners()
  if (shouldOpen) emit('expand')
  else emit('close')
  if (suppressClickTimer) window.clearTimeout(suppressClickTimer)
  suppressClickTimer = window.setTimeout(() => {
    suppressClickTimer = 0
    suppressNextSheetClick = false
  }, 0)
  if (peekDragFinishTimer) window.clearTimeout(peekDragFinishTimer)
  peekDragFinishTimer = window.setTimeout(() => {
    peekDragFinishTimer = 0
    isDragging.value = false
    dragHeight.value = null
    peekDragStartY = null
    peekDragPointerId = null
    peekDragMoved = false
  }, 0)
}
function handlePeekDragCancel(event) {
  if (peekDragPointerId !== null && event.pointerId !== peekDragPointerId) return
  stopPeekDrag()
}
function startPeekDrag(event) {
  if (!(props.peek || props.open) || (event.pointerType === 'mouse' && event.button !== 0) || peekDragListening) return
  if (props.embedded) return
  // Keep the whole top control strip draggable while preserving normal
  // interaction for tabs, refresh/configuration actions and the title toggle.
  // The centre handle is a role=button div rather than a native button, so it
  // intentionally remains a valid drag target.
  const target = event.target
  // The sheet title is itself a button, but it must remain draggable in peek
  // mode because it occupies the whole visible strip. Keep only controls
  // whose click action should never be interpreted as a resize gesture out of
  // the drag path; a click without movement still reaches the title toggle.
  if (target?.closest?.('.news-feed-header-actions button, a, input, select, textarea, [role="tab"]')) return
  const rect = feedRef.value?.getBoundingClientRect()
  peekDragStartY = Number(event.clientY)
  peekDragStartHeight = Number.isFinite(rect?.height) && rect.height > 0
    ? rect.height
    : (props.open ? naturalSheetHeight() : currentPeekHeight())
  peekDragTargetHeight = Math.max(peekDragStartHeight, props.open ? naturalSheetHeight() : viewportSheetMaxHeight(), currentPeekHeight())
  peekDragPointerId = event.pointerId ?? null
  peekDragMoved = false
  isDragging.value = true
  dragHeight.value = Math.max(currentPeekHeight(), Math.min(peekDragTargetHeight, peekDragStartHeight))
  reportLayout()
  document.addEventListener('pointermove', handlePeekDrag, { passive: false })
  document.addEventListener('pointerup', handlePeekDragEnd)
  document.addEventListener('pointercancel', handlePeekDragCancel)
  peekDragListening = true
  void nextTick(() => {
    if (!isDragging.value || peekDragStartY === null) return
    peekDragTargetHeight = Math.max(peekDragStartHeight, naturalSheetHeight(), currentPeekHeight())
  })
}
function reportLayout() {
  const rect = feedRef.value?.getBoundingClientRect()
  const height = isDragging.value && Number.isFinite(Number(dragHeight.value))
    ? Number(dragHeight.value)
    : rect?.height || 0
  emit('layout', { visible: isSheetVisible.value, height, dragging: isDragging.value })
}
function observeLayout() {
  feedResizeObserver?.disconnect()
  feedResizeObserver = null
  reportLayout()
  if (!feedRef.value || typeof ResizeObserver === 'undefined') return
  feedResizeObserver = new ResizeObserver(reportLayout)
  feedResizeObserver.observe(feedRef.value)
}
function formatDate(value) { if (!value) return '时间未知'; const date = new Date(value); return Number.isNaN(date.getTime()) ? String(value).slice(0, 16).replace('T', ' ') : date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) }
function commodityName(value) { return { crude_oil: '原油', natural_gas: '天然气', corn: '玉米', soybean: '大豆', iron_ore: '铁矿石' }[value] || value }
function providerLabels(item) { const labels = { china_rss: '境内直连', global_rss: '国外直连', bing_news: 'Bing News', ddgs: 'DDGS', gdelt: 'GDELT', rss: 'RSS', tavily: 'Tavily', gnews: 'GNews' }; const ids = Array.isArray(item?.providerIds) && item.providerIds.length ? item.providerIds : item?.providerId ? [item.providerId] : []; return ids.map(id => labels[id] || id).join(' · ') }
onMounted(async () => {
  document.addEventListener('pointerdown', handleWordCloudOutsidePointer)
  document.addEventListener('keydown', handleWordCloudEscape)
  translationStatus.value = await fetchNewsTranslationStatus()
})
function syncAnalysisWindow() {
  const analysisResident = props.open || props.peek
  if (!analysisResident) {
    activeView.value = 'feed'
    wordCloudOpen.value = false
    cancelNewsAnalysis()
    return
  }
  if (props.loading) {
    wordCloudOpen.value = false
    analysisLoadedSignature.value = ''
    cancelNewsAnalysis()
    if (allBoardItems.value.length) applyAnalysisPayload({ status: 'missing', documentCount: allBoardItems.value.length, analysis: null, message: '资讯刷新后将重新分析当前窗口' })
    else applyAnalysisPayload({ status: 'empty', documentCount: 0, analysis: null, message: '当前窗口暂无可分析资讯' })
    return
  }
  // Warm the analysis as soon as the drawer has a stable news snapshot. The
  // AI tab can then show cached or already-streaming content immediately.
  if (analysisResident && allBoardItems.value.length) scheduleNewsAnalysis(false)
  else if (!allBoardItems.value.length) applyAnalysisPayload({ status: 'empty', documentCount: 0, analysis: null, message: '当前窗口暂无可分析资讯' })
}
watch(() => [props.open, props.loading, props.days, analysisDatasetSignature.value], syncAnalysisWindow, { immediate: true })
watch(() => props.peek, syncAnalysisWindow, { immediate: true })
watch(activeView, view => {
  if (view === 'ai') {
    if ((props.open || props.peek) && !props.loading && allBoardItems.value.length) scheduleNewsAnalysis(false)
  }
})
watch(() => [props.open, props.peek, isDragging.value], () => {
  if (!isDragging.value && !props.open && !props.peek) stopPeekDrag()
  nextTick(observeLayout)
}, { immediate: true })
watch(wordCloudTerms, terms => {
  void refreshWordCloudLayout(terms)
  if (!terms.length) wordCloudOpen.value = false
  if (selectedWord.value && !terms.some(term => term.text === selectedWord.value)) clearWordFilter()
}, { immediate: true })
watch(() => props.items, () => {
  const validIds = new Set(allBoardItems.value.flatMap(item => [itemKey(item), aggregateKey(item)]))
  if (selectedAnalysis.value && !selectedAnalysis.value.itemIds.some(id => validIds.has(id))) clearAnalysisFilter()
  if (!translationBatchRunning.value) translationBatchMessage.value = ''
}, { deep: false })
watch(() => props.open, open => { if (!open && !isDragging.value) stopPeekDrag() })
onBeforeUnmount(() => { cancelNewsAnalysis(); resetAnalysisStreamText(); document.removeEventListener('pointerdown', handleWordCloudOutsidePointer); document.removeEventListener('keydown', handleWordCloudEscape); stopPeekDrag(); feedResizeObserver?.disconnect() })
</script>

<style scoped>
.news-feed-drawer {
  position: fixed;
  z-index: 110;
  right: 0;
  bottom: 0;
  left: 0;
  box-sizing: border-box;
  height: min(72vh, 780px);
  max-height: min(72vh, 780px);
  overflow: auto;
  border-top: 1px solid rgba(0, 229, 255, .5);
  color: #dff8ff;
  background: linear-gradient(180deg, rgba(4, 19, 43, .985), rgba(2, 9, 26, .998));
  box-shadow: 0 -18px 52px rgba(0, 28, 70, .46);
  backdrop-filter: blur(14px);
  scrollbar-width: thin;
  scrollbar-color: rgba(0, 213, 255, .38) transparent;
  transition: height .26s ease, max-height .26s ease;
}
.news-feed-drawer.is-peek { height: 72px; max-height: 72px; overflow: hidden; }
.news-feed-drawer.is-embedded {
  position: relative;
  z-index: 1;
  width: 100%;
  height: auto;
  max-height: none;
  overflow: visible;
  border-top: 0;
  background: transparent;
  box-shadow: none;
  backdrop-filter: none;
  transition: none;
}
.news-feed-drawer.is-embedded .news-feed-handle,
.news-feed-drawer.is-embedded .news-feed-sheet-toggle { display: none; }
.news-feed-drawer.is-embedded .news-feed-controls { position: sticky; }
.news-feed-drawer.is-embedded .news-feed-list { padding-top: 14px; }
.news-feed-drawer.is-peek .news-feed-header,
.news-feed-drawer.is-peek .news-feed-context,
.news-feed-drawer.is-peek > .news-feed-view-panel,
.news-feed-drawer.is-peek > .news-feed-feed-view { display: none; }
.news-feed-drawer.is-peek .news-feed-controls { box-sizing: border-box; min-height: 72px; }
.news-feed-drawer.is-dragging { overflow: hidden; transition: none; }
.news-feed-controls {
  position: sticky;
  z-index: 4;
  top: 0;
  cursor: ns-resize;
  touch-action: none;
  user-select: none;
  padding: 3px clamp(16px, 3vw, 48px) 3px;
  border-bottom: 1px solid rgba(105, 177, 202, .12);
  background: linear-gradient(180deg, rgba(4, 19, 43, .998) 72%, rgba(4, 19, 43, .96));
  box-shadow: 0 10px 24px rgba(0, 10, 28, .2);
}
.news-feed-handle { width: 42px; height: 3px; margin: 0 auto 2px; border-radius: 3px; background: rgba(105, 177, 202, .42); cursor: ns-resize; touch-action: none; }
.news-feed-sheet-toggle { position: relative; display: flex; width: 100%; min-height: 30px; align-items: center; justify-content: center; gap: 8px; padding: 0 12px; border: 0; color: #dff8ff; background: transparent; font: 700 20px/1.15 'Microsoft YaHei', sans-serif; letter-spacing: 4px; text-indent: 4px; cursor: pointer; }
.news-feed-sheet-toggle:hover { color: #fff; }
.news-feed-sheet-toggle:focus-visible { outline: none; }
.news-feed-sheet-toggle:focus-visible .news-feed-sheet-title,
.news-feed-sheet-toggle:focus-visible .news-feed-sheet-arrow { text-decoration: underline; text-decoration-color: #56e1f2; text-decoration-thickness: 1px; text-underline-offset: 4px; }
.news-feed-sheet-title { display: inline-block; }
.news-feed-sheet-arrow { display: inline-block; min-width: 1em; color: #56e1f2; font-size: 19px; line-height: 1; letter-spacing: 0; text-indent: 0; transform: translateY(1px); }
.news-feed-header, .news-feed-context, .news-feed-hot-filter, .news-feed-list, .news-feed-state { max-width: 1420px; margin-inline: auto; }
.news-feed-header { display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr); min-width: 0; align-items: center; gap: 8px; }
.news-feed-heading { min-width: 0; }
.news-feed-metrics { display: flex; align-items: stretch; gap: 0; padding-bottom: 1px; }
.news-feed-metrics > span { position: relative; display: flex; min-width: 54px; align-items: baseline; justify-content: center; gap: 3px; padding: 3px 7px; border-left: 1px solid rgba(105, 177, 202, .14); }
.news-feed-metrics > span:last-child { border-right: 1px solid rgba(105, 177, 202, .14); }
.news-feed-metrics strong { color: #c9f8ff; font: 600 12px Consolas, monospace; }
.news-feed-metrics small { color: #668e9e; font-size: 7px; }
.news-feed-header-actions { display: flex; align-items: center; justify-self: end; gap: 4px; }
.news-feed-header-actions button { min-height: 28px; padding: 4px 7px; border: 1px solid rgba(105, 177, 202, .24); border-radius: 5px; color: #a9d1da; background: rgba(0, 35, 70, .42); font: 9px 'Microsoft YaHei', sans-serif; cursor: pointer; }
.news-feed-header-actions button.primary { border-color: rgba(86, 225, 242, .42); color: #dffcff; background: rgba(0, 132, 164, .28); }
.news-feed-header-actions button.translation { border-color: rgba(126, 221, 190, .42); color: #d9ffef; background: rgba(25, 126, 100, .23); }
.news-feed-header-actions button.translation:hover:not(:disabled) { border-color: rgba(126, 240, 203, .82); color: #fff; background: rgba(28, 145, 113, .38); }
.news-feed-header-actions button.quiet { color: #789eaa; background: transparent; }
.news-feed-header-actions button:hover:not(:disabled) { color: #fff; border-color: #56e1f2; background: rgba(0, 91, 130, .35); }
.news-feed-header-actions button:disabled { opacity: .55; cursor: wait; }
.news-feed-view-tabs { display: flex; width: max-content; max-width: 100%; min-width: 0; align-items: center; gap: 14px; }
.news-feed-view-tabs button { position: relative; min-height: 28px; padding: 2px 1px 4px; border: 0; color: #7199a7; background: transparent; font: 500 11px 'Microsoft YaHei', sans-serif; white-space: nowrap; cursor: pointer; }
.news-feed-view-tabs button::after { position: absolute; right: 50%; bottom: 0; left: 50%; height: 2px; border-radius: 2px; content: ''; background: #56e1f2; transition: right .16s, left .16s; }
.news-feed-view-tabs button.active, .news-feed-view-tabs button:hover { color: #effdff; }
.news-feed-view-tabs button.active::after { right: 0; left: 0; }
.news-feed-view-tabs button:focus-visible, .news-feed-analysis-card:focus-visible { outline: 1px solid #56e1f2; outline-offset: 2px; }
.news-feed-context { box-sizing: border-box; width: 100%; padding: 1px clamp(16px, 3vw, 48px) 1px; border-bottom: 1px solid rgba(105, 177, 202, .1); background: rgba(0, 24, 51, .34); }
.news-feed-hot-filter { display: flex; min-width: 0; min-height: 24px; align-items: center; gap: 10px; padding-top: 0; }
.news-feed-hot-filter-scroll { display: flex; min-width: 0; flex: 1; align-items: center; gap: clamp(12px, 1.6vw, 22px); overflow-x: auto; padding: 0 1px 1px; scrollbar-width: none; }
.news-feed-hot-filter-scroll::-webkit-scrollbar { display: none; }
.news-feed-hot-filter-term, .news-feed-hot-filter-more, .news-feed-hot-filter-clear { position: relative; flex: none; min-height: 24px; padding: 3px 0; border: 0; color: #7599a5; background: transparent; font: 11px 'Microsoft YaHei', sans-serif; white-space: nowrap; cursor: pointer; }
.news-feed-hot-filter-term::after, .news-feed-hot-filter-more::after, .news-feed-hot-filter-clear::after { position: absolute; right: 50%; bottom: 0; left: 50%; height: 1px; content: ''; background: #56e1f2; transition: right .16s, left .16s; }
.news-feed-hot-filter-term:hover, .news-feed-hot-filter-term:focus-visible, .news-feed-hot-filter-more:hover:not(:disabled), .news-feed-hot-filter-more:focus-visible, .news-feed-hot-filter-clear:hover, .news-feed-hot-filter-clear:focus-visible { color: #ddfbff; outline: none; }
.news-feed-hot-filter-term:hover::after, .news-feed-hot-filter-term:focus-visible::after, .news-feed-hot-filter-term.selected::after, .news-feed-hot-filter-more:hover:not(:disabled)::after, .news-feed-hot-filter-more:focus-visible::after, .news-feed-hot-filter-more[aria-expanded='true']::after, .news-feed-hot-filter-clear:hover::after, .news-feed-hot-filter-clear:focus-visible::after { right: 0; left: 0; }
.news-feed-hot-filter-term.selected, .news-feed-hot-filter-more[aria-expanded='true'] { color: #68e8f5; }
.news-feed-hot-filter-more { color: #8acbd4; }
.news-feed-hot-filter-clear { margin-left: auto; color: #8ddfe8; }
.news-feed-hot-filter-more:disabled { color: #456673; cursor: default; opacity: .55; }
.news-feed-hot-filter-state { min-width: 0; overflow: hidden; flex: 1; color: #587b87; font-size: 9px; text-overflow: ellipsis; white-space: nowrap; }
.news-feed-view-panel { box-sizing: border-box; max-width: 1420px; margin-inline: auto; border-top: 1px solid rgba(105, 177, 202, .14); background: rgba(0, 36, 70, .1); }
.news-feed-analysis-panel { padding: 13px clamp(16px, 3vw, 48px) 19px; }
.news-feed-analysis-actions { display: flex; justify-content: flex-end; margin-bottom: 2px; }
.news-feed-analysis-actions button { min-height: 25px; padding: 4px 8px; border: 1px solid rgba(105, 177, 202, .25); border-radius: 4px; color: #8ddfe8; background: rgba(0, 58, 90, .34); font: 9px 'Microsoft YaHei', sans-serif; cursor: pointer; }
.news-feed-analysis-actions button:hover:not(:disabled) { border-color: rgba(86, 225, 242, .7); color: #effdff; background: rgba(0, 138, 170, .25); }
.news-feed-analysis-actions button:disabled { opacity: .55; cursor: wait; }
.news-feed-analysis-state { display: flex; min-height: 130px; flex-direction: column; align-items: center; justify-content: center; gap: 12px; padding: 18px; color: #759aa6; font-size: 10px; text-align: center; }
.news-feed-analysis-state.has-stream { align-items: stretch; justify-content: flex-start; }
.news-feed-analysis-state.warning { color: #ffbd72; }
.news-feed-analysis-stream-state { width: min(100%, 1000px); margin-inline: auto; }
.news-feed-analysis-state.has-stream .news-feed-analysis-stream-state > span { display: block; color: #72d8e5; font-size: 9px; text-align: left; }
.news-feed-analysis-stream-text { max-height: 360px; overflow: auto; margin: 8px auto 0; padding: 8px 10px; color: #c9eef3; font-size: 12px; line-height: 1.8; text-align: left; white-space: pre-wrap; scrollbar-width: thin; }
.news-feed-analysis-stream-cursor { display: inline-block; width: 5px; height: 1em; margin-left: 3px; vertical-align: -.15em; background: #56e1f2; animation: news-analysis-cursor 1s steps(2, start) infinite; }
@keyframes news-analysis-cursor { 50% { opacity: 0; } }
.news-feed-analysis-skeleton { width: min(100%, 1000px); }
.news-feed-analysis-skeleton-overview, .news-feed-analysis-skeleton-cards span { display: block; border-radius: 4px; background: linear-gradient(90deg, rgba(105, 177, 202, .12), rgba(105, 177, 202, .28), rgba(105, 177, 202, .12)); background-size: 220% 100%; animation: news-analysis-skeleton 1.6s ease-in-out infinite; }
.news-feed-analysis-skeleton-overview { width: 72%; height: 28px; margin: 0 auto 7px; }
.news-feed-analysis-skeleton-cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
.news-feed-analysis-skeleton-cards span { height: 72px; }
@keyframes news-analysis-skeleton { 0% { background-position: 100% 0; } 100% { background-position: -100% 0; } }
.news-feed-analysis-content { padding: 1px 0 13px; }
.news-feed-analysis-content-reveal { animation: news-analysis-result-reveal .22s ease-out both; }
.news-feed-analysis-content-reveal .news-feed-analysis-overview,
.news-feed-analysis-content-reveal .news-feed-analysis-group { animation: news-analysis-section-reveal .3s ease-out both; }
.news-feed-analysis-content-reveal .news-feed-analysis-group:nth-of-type(1) { animation-delay: .05s; }
.news-feed-analysis-content-reveal .news-feed-analysis-group:nth-of-type(2) { animation-delay: .1s; }
.news-feed-analysis-content-reveal .news-feed-analysis-group:nth-of-type(3) { animation-delay: .15s; }
@keyframes news-analysis-result-reveal { from { opacity: 0; } to { opacity: 1; } }
@keyframes news-analysis-section-reveal { from { opacity: 0; transform: translateY(5px); } to { opacity: 1; transform: translateY(0); } }
.news-feed-analysis-overview { margin: 7px 0 11px; color: #d4f6fb; font-size: 11px; line-height: 1.65; }
.news-feed-analysis-group { margin-top: 9px; }
.news-feed-analysis-group h4 { margin: 0 0 5px; color: #72d8e5; font-size: 9px; font-weight: 600; letter-spacing: .7px; }
.news-feed-analysis-cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
.news-feed-analysis-card { display: flex; min-width: 0; min-height: 76px; flex-direction: column; align-items: flex-start; gap: 4px; padding: 8px; border: 1px solid rgba(105, 177, 202, .15); border-radius: 5px; color: #9ccbd3; text-align: left; background: rgba(0, 35, 70, .32); cursor: pointer; }
.news-feed-analysis-card:hover { border-color: rgba(86, 225, 242, .52); background: rgba(0, 102, 135, .22); }
.news-feed-analysis-card.selected { border-color: rgba(255, 189, 114, .62); background: rgba(177, 95, 20, .15); }
.news-feed-analysis-card strong { color: #c9f8ff; font-size: 10px; line-height: 1.35; }
.news-feed-analysis-card span { display: -webkit-box; overflow: hidden; color: #91b5bf; font-size: 9px; line-height: 1.5; -webkit-box-orient: vertical; -webkit-line-clamp: 3; }
.news-feed-analysis-card small { margin-top: auto; color: #5f909b; font-size: 8px; }
.news-feed-analysis-card.impact strong { color: #ffc98b; }
.news-feed-analysis-card.watch strong { color: #9de8bc; }
.news-feed-analysis-disclaimer { display: block; margin-top: 10px; color: #587d89; font-size: 8px; }
.news-feed-feed-view { position: relative; }
.news-feed-word-cloud-popover { position: absolute; z-index: 5; top: 10px; left: max(clamp(16px, 3vw, 48px), calc((100% - 1420px) / 2 + clamp(16px, 3vw, 48px))); width: 280px; height: 280px; overflow: hidden; border: 0; background: radial-gradient(circle at 27% 24%, rgba(0, 123, 157, .34), rgba(2, 14, 34, .94) 68%, rgba(2, 14, 34, .8)); box-shadow: 12px 14px 30px rgba(0, 8, 25, .42); backdrop-filter: blur(10px); }
.news-feed-word-cloud-terms { position: relative; box-sizing: border-box; width: 100%; height: 100%; overflow: auto; padding: 10px; scrollbar-width: thin; scrollbar-color: rgba(0, 213, 255, .28) transparent; }
.news-feed-word-cloud-term { position: absolute; display: inline-flex; align-items: center; max-width: calc(100% - 12px); padding: 1px 2px; border: 0; color: #7de4ef; background: transparent; font-family: 'Microsoft YaHei', sans-serif; font-size: var(--word-cloud-size, 18px); line-height: 1.2; transform: translate(-50%, -50%); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; cursor: pointer; transition: color .16s, text-shadow .16s, transform .16s; }
.news-feed-word-cloud-term:hover, .news-feed-word-cloud-term:focus-visible { color: #fff; text-shadow: 0 0 12px rgba(86, 225, 242, .5); transform: translate(-50%, calc(-50% - 1px)); outline: none; }
.news-feed-word-cloud-term.selected { color: #ffd18f; text-shadow: 0 0 12px rgba(255, 189, 114, .38); opacity: 1 !important; }
.news-feed-list { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); grid-auto-rows: auto; align-items: start; gap: 10px; padding: 10px clamp(16px, 3vw, 48px) 20px; border-top: 1px solid rgba(105, 177, 202, .1); }
.news-feed-state { margin-top: 14px; padding: 24px; border: 1px dashed rgba(105, 177, 202, .24); border-radius: 7px; color: #87adba; text-align: center; font-size: 12px; }
.news-feed-state.warning { color: #ffbd72; }
.news-feed-item { --news-card-height: 260px; position: relative; display: flex; height: var(--news-card-height); min-width: 0; min-height: var(--news-card-height); align-self: start; flex-direction: column; overflow: hidden; border: 1px solid rgba(105, 177, 202, .2); border-radius: 9px; background: linear-gradient(160deg, rgba(5, 35, 69, .84), rgba(1, 20, 43, .76)); box-shadow: inset 0 1px rgba(255, 255, 255, .015); transition: border-color .18s, transform .18s, box-shadow .18s; }
.news-feed-item.is-no-media, .news-feed-item.is-textless { height: var(--news-card-height); min-height: var(--news-card-height); }
.news-feed-item::before { position: absolute; z-index: 2; top: 0; bottom: 0; left: 0; width: 2px; content: ''; background: linear-gradient(180deg, #48dcea, rgba(72, 220, 234, 0)); opacity: .45; }
.news-feed-item:hover { transform: translateY(-2px); border-color: rgba(86, 225, 242, .45); box-shadow: 0 10px 24px rgba(0, 12, 32, .3); }
.news-feed-item.located { border-color: rgba(86, 225, 242, .3); }
.news-feed-item.has-image { background: transparent; }
.news-feed-card-background { position: absolute; z-index: 0; inset: 0; overflow: hidden; background: transparent; pointer-events: none; }
.news-feed-card-background img { width: 100%; height: 100%; object-fit: cover; opacity: .5; filter: saturate(.96) brightness(1); transform: scale(1.015); transition: transform .25s, opacity .25s, filter .25s; }
.news-feed-item:hover .news-feed-card-background img { opacity: .58; filter: saturate(1.02) brightness(1.04); transform: scale(1.035); }
.news-feed-item.has-image .news-feed-item-main { text-shadow: 0 1px 2px rgba(0, 5, 15, .72); }
.news-feed-item.has-image .news-feed-item-main p { color: #b3d4da; }
.news-feed-placeholder { position: absolute; z-index: 0; inset: 0; border: 0; background: transparent; pointer-events: none; }
.news-feed-item-main, .news-feed-item footer { position: relative; z-index: 1; }
.news-feed-item-main { display: flex; min-width: 0; min-height: 0; flex: 1; flex-direction: column; overflow: hidden; padding: 10px 12px 7px; border: 0; color: inherit; text-align: left; background: transparent; cursor: pointer; }
.news-feed-item-main:hover { background: rgba(0, 180, 255, .045); }
.news-feed-item-topline { display: flex; align-items: center; flex: none; gap: 7px; margin-bottom: 6px; color: #87aeb8; font-size: 10px; }
.news-feed-source { max-width: 45%; overflow: hidden; color: #94cbd4; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.news-feed-item-topline time { font-family: Consolas, monospace; }
.news-feed-location { margin-left: auto; color: #69f0ae; }
.news-feed-location.missing { color: #8396a0; }
.news-feed-item-main strong { display: -webkit-box; overflow: hidden; flex: none; color: #e5fbff; font-size: 14px; line-height: 1.38; -webkit-box-orient: vertical; -webkit-line-clamp: 2; }
.news-feed-item-main p { display: -webkit-box; overflow: hidden; margin: 6px 0 4px; color: #93b5be; font-size: 11px; line-height: 1.5; -webkit-box-orient: vertical; -webkit-line-clamp: 3; }
.news-feed-item footer { display: flex; min-height: 27px; flex: none; align-items: center; gap: 8px; padding: 0 12px 7px; color: #5f8793; font-size: 9.5px; }
.news-feed-item footer > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.news-feed-item footer > a { flex: none; }
.news-feed-item footer a { color: #72d8ff; text-decoration: none; }
.news-feed-item footer a:hover { color: #fff; text-decoration: underline; }
.news-feed-translation-actions { display: flex; flex: none; gap: 5px; margin-left: auto; }
.news-feed-translation-actions button { padding: 3px 6px; border: 1px solid rgba(86, 225, 242, .27); border-radius: 4px; color: #8ddfe8; background: rgba(0, 113, 145, .12); font: 9px 'Microsoft YaHei', sans-serif; cursor: pointer; }
.news-feed-translation-actions button:hover:not(:disabled) { border-color: rgba(86, 225, 242, .7); color: #eaffff; background: rgba(0, 138, 170, .28); }
.news-feed-translation-actions button:disabled { opacity: .55; cursor: wait; }
.news-feed-translation-error { max-width: 38%; overflow: hidden; color: #ffbd72; text-overflow: ellipsis; white-space: nowrap; }
.news-feed-impacts { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 2px; }
.news-feed-impacts span { padding: 3px 6px; border: 1px solid rgba(255, 189, 114, .25); border-radius: 10px; color: #ffc98b; background: rgba(177, 95, 20, .09); font-size: 8px; }
@media (max-width: 1179px) and (min-width: 900px) {
  .news-feed-list { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .news-feed-analysis-cards, .news-feed-analysis-skeleton-cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 899px) and (min-width: 681px) {
  .news-feed-header { grid-template-columns: minmax(0, 1fr) auto; grid-template-areas: 'heading actions' 'metrics metrics'; gap: 4px 10px; }
  .news-feed-heading { grid-area: heading; }
  .news-feed-metrics { grid-area: metrics; justify-content: flex-start; }
  .news-feed-header-actions { grid-area: actions; }
  .news-feed-list { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .news-feed-analysis-cards, .news-feed-analysis-skeleton-cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .news-feed-drawer.is-peek { height: 72px; max-height: 72px; }
}
@media (max-width: 680px) {
  .news-feed-drawer { height: 80vh; max-height: 80vh; }
  .news-feed-drawer.is-peek { height: 72px; max-height: 72px; }
  .news-feed-controls { padding: 3px 12px 3px; }
  .news-feed-header { grid-template-columns: 1fr; grid-template-areas: 'heading' 'metrics' 'actions'; align-items: center; gap: 3px; }
  .news-feed-view-tabs { width: 100%; gap: 0; }
  .news-feed-view-tabs button { flex: 1; min-height: 26px; padding-inline: 6px; font-size: 10px; }
  .news-feed-metrics { width: 100%; }
  .news-feed-metrics > span { min-width: 0; flex: 1; padding-inline: 5px; }
  .news-feed-header-actions { width: 100%; justify-content: flex-end; }
  .news-feed-header-actions button.primary { padding-inline: 8px; }
  .news-feed-header-actions button.quiet { display: none; }
  .news-feed-hot-filter { gap: 9px; }
  .news-feed-hot-filter-scroll { gap: 18px; }
  .news-feed-hot-filter-term, .news-feed-hot-filter-more, .news-feed-hot-filter-clear { font-size: 10px; }
  .news-feed-analysis-panel { padding: 10px 12px 16px; }
  .news-feed-analysis-content { padding-inline: 0; }
  .news-feed-analysis-cards, .news-feed-analysis-skeleton-cards { grid-template-columns: 1fr; }
  .news-feed-analysis-card { min-height: 62px; }
  .news-feed-analysis-stream-text { max-height: 150px; }
  .news-feed-word-cloud-popover { left: 12px; width: 240px; height: 240px; }
  .news-feed-word-cloud-term { font-size: var(--word-cloud-size-mobile, 16px); }
  .news-feed-list { grid-template-columns: 1fr; grid-auto-rows: auto; gap: 10px; padding: 11px 12px 20px; }
      .news-feed-item { --news-card-height: 260px; height: var(--news-card-height); min-height: var(--news-card-height); }
      .news-feed-item.is-no-media, .news-feed-item.is-textless { height: var(--news-card-height); min-height: var(--news-card-height); }
  .news-feed-item-main strong { font-size: 13px; }
}
</style>
