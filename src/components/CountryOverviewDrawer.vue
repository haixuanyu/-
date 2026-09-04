<template>
  <Teleport to="body">
    <Transition name="country-drawer">
      <aside
        v-if="open"
        class="country-overview-drawer"
        role="dialog"
        aria-modal="false"
        aria-labelledby="country-overview-title"
      >
        <div class="country-overview-backdrop" aria-hidden="true"></div>
        <section class="country-overview-shell">
          <header class="country-overview-header">
            <div class="country-overview-heading">
              <span class="country-overview-kicker">COUNTRY OVERVIEW</span>
              <h2 id="country-overview-title">{{ displayName }}</h2>
              <p>{{ atlasName || displayName }}<span v-if="countryCode"> · M49 {{ countryCode }}</span></p>
            </div>
            <button class="country-overview-close" type="button" aria-label="关闭国家概览" @click="close">×</button>
          </header>

          <div class="country-overview-context">
            <span>贸易：{{ commodityLabel }}</span>
            <span>年份：{{ tradeYearLabel }}</span>
            <span v-if="loading" class="country-overview-refreshing" aria-live="polite">更新中…</span>
          </div>

          <div v-if="loading && !payload" class="country-overview-state" role="status" aria-live="polite">
            <span class="country-overview-spinner" aria-hidden="true"></span>
            <strong>正在读取国家信息…</strong>
            <small>四个信息区块会分别返回可用状态</small>
          </div>
          <div v-else-if="errorMessage" class="country-overview-state country-overview-state-error" role="alert">
            <strong>{{ errorMessage }}</strong>
            <small>请检查服务连接后重试，当前地图筛选不会被修改。</small>
            <button type="button" @click="loadOverview">重试</button>
          </div>
          <div v-else-if="payload" class="country-overview-content">
            <section class="country-overview-section country-overview-section-overview">
              <ModuleIntro title="概览" :status="payload.overview?.status" detail="贸易、矿产与资讯的综合状态" />
              <div class="country-overview-summary-grid">
                <article v-for="metric in overviewMetrics" :key="metric.key" class="country-overview-summary-card">
                  <span>{{ metric.label }}</span>
                  <strong>{{ formatMetricValue(metric.value, metric.unit) }}</strong>
                  <small>{{ metric.detail || '—' }}</small>
                </article>
              </div>

              <div class="country-overview-coverage">
                <div v-for="item in coverageItems" :key="item.key" class="country-overview-coverage-row">
                  <span>{{ item.label }}</span>
                  <span :class="['country-overview-status', statusClass(item.status)]">{{ statusLabel(item.status) }}</span>
                </div>
              </div>
              <WarningList :warnings="payload.warnings" />
            </section>

            <section class="country-overview-section country-overview-section-trade">
              <ModuleIntro title="贸易" :status="payload.trade?.status" :detail="tradeIntro" />
              <div v-if="isUnavailableOrEmpty(payload.trade)" class="country-overview-empty">
                {{ moduleEmptyText(payload.trade) }}
              </div>
              <template v-else>
                <div v-for="group in tradeGroups" :key="`${group.measure}-${group.unit}`" class="country-overview-trade-group">
                  <div class="country-overview-group-heading">
                    <strong>{{ group.measureLabel }}</strong>
                    <span>{{ group.unit }} · {{ formatCount(group.routeCount) }} 条线路</span>
                  </div>
                  <div class="country-overview-trade-values">
                    <div><span>进口</span><strong>{{ formatNumber(group.imports) }}</strong></div>
                    <div><span>出口</span><strong>{{ formatNumber(group.exports) }}</strong></div>
                    <div v-if="group.other !== null && group.other !== undefined"><span>其他</span><strong>{{ formatNumber(group.other) }}</strong></div>
                  </div>
                  <ul v-if="group.routes?.length" class="country-overview-route-list">
                    <li v-for="route in group.routes" :key="`${route.name}-${route.recordId || route.direction}`">
                      <span>{{ route.name }}</span><small>{{ formatNumber(route.amount) }} {{ route.unit }}</small>
                    </li>
                  </ul>
                </div>
              </template>
              <WarningList :warnings="tradeWarnings" />
            </section>

            <section class="country-overview-section country-overview-section-mineral">
              <ModuleIntro title="矿产" :status="payload.mineral?.status" detail="固定读取 2025、2026 数据年度，展示最新可用结果" />
              <div class="country-overview-segmented" role="group" aria-label="矿产指标">
                <button type="button" :class="{ active: mineralMetric === 'production' }" @click="mineralMetric = 'production'">生产量</button>
                <button type="button" :class="{ active: mineralMetric === 'reserves' }" @click="mineralMetric = 'reserves'">储量</button>
              </div>
              <div v-if="isUnavailableOrEmpty(selectedMineralMetric)" class="country-overview-empty">
                {{ moduleEmptyText(selectedMineralMetric) }}
              </div>
              <div v-else class="country-overview-mineral-groups">
                <div v-for="group in selectedMineralMetric.groups" :key="group.unit" class="country-overview-mineral-group">
                  <div class="country-overview-group-heading"><strong>{{ group.unit }}</strong><span>{{ formatCount(group.recordCount) }} 条记录</span></div>
                  <div v-for="item in group.items" :key="item.record?.recordKey || `${item.country}-${item.rank}`" class="country-overview-mineral-row">
                    <span>{{ item.country }}</span><strong>{{ formatNumber(item.value) }}</strong>
                  </div>
                </div>
              </div>
              <WarningList :warnings="mineralWarnings" />
            </section>

            <section class="country-overview-section country-overview-section-news">
              <ModuleIntro title="资讯" :status="payload.news?.status" detail="仅显示已明确定位到该国的当前资讯快照" />
              <div class="country-overview-news-note">资讯覆盖可能不完整。未能明确定位到国家的文章不会出现在这里。</div>
              <div v-if="isUnavailableOrEmpty(payload.news)" class="country-overview-empty">
                {{ moduleEmptyText(payload.news) }}
              </div>
              <div v-else class="country-overview-news-list">
                <article v-for="item in payload.news.items" :key="item.id || item.url || item.title" class="country-overview-news-item">
                  <div class="country-overview-news-meta"><span>{{ item.source || '公开来源' }}</span><time>{{ formatDate(item.publishedAt || item.period) }}</time></div>
                  <strong>{{ item.title || item.name || '未命名资讯' }}</strong>
                  <p>{{ item.summary || item.snippet || '暂无摘要' }}</p>
                  <a v-if="articleUrl(item)" :href="articleUrl(item)" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>
                </article>
              </div>
              <WarningList :warnings="newsWarnings" />
            </section>
          </div>
        </section>
      </aside>
    </Transition>
  </Teleport>
</template>

<script setup>
import { computed, h, onBeforeUnmount, ref, watch } from 'vue'
import { fetchCountryOverview } from '../map/mapApi.js'
import { safeMediaUrl } from '../utils/newsMedia.js'

const props = defineProps({
  open: { type: Boolean, default: false },
  country: { type: Object, default: null },
  commodity: { type: [String, Number], default: 'corn' },
  year: { type: [String, Number], default: null },
  newsDays: { type: [String, Number], default: 2 },
})
const emit = defineEmits(['close'])

const payload = ref(null)
const loading = ref(false)
const errorMessage = ref('')
const mineralMetric = ref('production')
let requestController = null
let requestSequence = 0

const countryCode = computed(() => String(props.country?.countryCode || '').trim())
const atlasName = computed(() => String(props.country?.atlasName || '').trim())
const displayName = computed(() => payload.value?.country?.name || atlasName.value || countryCode.value || '未知国家')
const commodityLabel = computed(() => String(props.commodity || 'corn'))
const tradeYearLabel = computed(() => {
  const value = String(props.year ?? '').trim()
  return value && !['all', '总览'].includes(value.toLowerCase()) ? value : '最新可用'
})
const overviewMetrics = computed(() => Array.isArray(payload.value?.overview?.metrics) ? payload.value.overview.metrics : [])
const coverageItems = computed(() => [
  { key: 'trade', label: '贸易模块', status: payload.value?.trade?.status },
  { key: 'mineral', label: '矿产模块', status: payload.value?.mineral?.status },
  { key: 'news', label: '资讯模块', status: payload.value?.news?.status },
])
const tradeGroups = computed(() => Array.isArray(payload.value?.trade?.measureGroups) ? payload.value.trade.measureGroups : [])
const selectedMineralMetric = computed(() => payload.value?.mineral?.[mineralMetric.value] || { status: 'empty', groups: [], items: [], warnings: [] })
const tradeWarnings = computed(() => [
  ...(payload.value?.trade?.warnings || []),
  ...(payload.value?.trade?.measureStatuses || []).flatMap(item => item?.warnings || []),
])
const mineralWarnings = computed(() => [
  ...(payload.value?.mineral?.warnings || []),
  ...(selectedMineralMetric.value?.warnings || []),
])
const newsWarnings = computed(() => payload.value?.news?.warnings || [])
const tradeIntro = computed(() => {
  const query = payload.value?.trade?.query || {}
  return `${query.commodity || commodityLabel.value} · ${query.year || tradeYearLabel.value}；数量和金额按各自单位展示`
})

const WarningList = (props) => {
  const warnings = [...new Set((props.warnings || []).filter(Boolean).map(String))]
  if (!warnings.length) return null
  return h('ul', { class: 'country-overview-warnings' }, warnings.map((warning) => h('li', { key: warning }, warning)))
}
const ModuleIntro = (props) => h('div', { class: 'country-overview-module-intro' }, [
  h('div', [h('strong', props.title), h('span', { class: ['country-overview-status', statusClass(props.status)] }, statusLabel(props.status))]),
  h('small', props.detail || ''),
])

function close() {
  emit('close')
}

function isUnavailableOrEmpty(module) {
  return !module || ['empty', 'unavailable'].includes(String(module.status || 'empty'))
}

function moduleEmptyText(module) {
  return String(module?.status || '') === 'unavailable' ? '该模块暂时不可用' : '当前筛选下暂无可用数据'
}

function statusLabel(status) {
  return { available: '可用', partial: '部分可用', empty: '暂无数据', unavailable: '不可用' }[String(status || '').toLowerCase()] || '未知'
}

function statusClass(status) {
  return `is-${String(status || 'unknown').toLowerCase()}`
}

function formatNumber(value) {
  const number = Number(value)
  return Number.isFinite(number) ? number.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) : '暂无'
}

function formatCount(value) {
  return value === null || value === undefined || value === '' ? '暂无' : formatNumber(value)
}

function formatMetricValue(value, unit) {
  if (value === null || value === undefined || value === '') return '暂无'
  return `${formatNumber(value)}${unit ? ` ${unit}` : ''}`
}

function formatDate(value) {
  if (!value) return '时间未知'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value).slice(0, 16)
  return date.toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })
}

function articleUrl(item) {
  return safeMediaUrl(item?.sourceUrl || item?.url)
}

function abortRequest() {
  requestController?.abort?.()
  requestController = null
}

async function loadOverview() {
  if (!props.open) return
  if (!countryCode.value) {
    payload.value = null
    errorMessage.value = '当前国家没有可用的 M49 国家代码'
    loading.value = false
    return
  }
  abortRequest()
  const sequence = ++requestSequence
  const controller = new AbortController()
  requestController = controller
  loading.value = true
  errorMessage.value = ''
  try {
    const result = await fetchCountryOverview(countryCode.value, {
      commodity: props.commodity,
      year: props.year,
      newsDays: props.newsDays,
      newsLimit: 8,
    }, { signal: controller.signal })
    if (sequence !== requestSequence || controller.signal.aborted) return
    payload.value = result
  } catch (error) {
    if (sequence !== requestSequence || controller.signal.aborted || error?.name === 'AbortError') return
    errorMessage.value = error?.message || '国家概览加载失败'
  } finally {
    if (sequence === requestSequence) {
      loading.value = false
      if (requestController === controller) requestController = null
    }
  }
}

watch(
  () => [props.open, props.country?.countryCode, props.country?.atlasName, props.commodity, props.year, props.newsDays],
  ([open, code, name], previous) => {
    if (!open) {
      abortRequest()
      return
    }
    const countryChanged = !previous || code !== previous[1] || name !== previous[2]
    if (countryChanged) {
      payload.value = null
    }
    void loadOverview()
  },
  { immediate: true },
)

function onKeydown(event) {
  if (props.open && event.key === 'Escape') close()
}

window.addEventListener('keydown', onKeydown)
onBeforeUnmount(() => {
  abortRequest()
  window.removeEventListener('keydown', onKeydown)
})
</script>

<style scoped>
.country-overview-drawer { position: fixed; inset: 0; z-index: 600; pointer-events: none; color: #d9f6ff; font-family: inherit; }
/* Keep the dimming layer visual-only so a second country can be selected
   from the exposed map while the drawer stays open. The header close button
   and Escape remain the explicit close actions. */
.country-overview-backdrop { position: absolute; inset: 0; border: 0; padding: 0; background: rgba(1, 8, 24, 0.48); cursor: default; pointer-events: none; }
.country-overview-shell { position: absolute; top: 54px; right: 0; bottom: 0; width: min(500px, 43vw); min-width: 360px; display: flex; flex-direction: column; overflow: hidden; pointer-events: auto; background: linear-gradient(160deg, rgba(7, 24, 49, 0.98), rgba(3, 12, 31, 0.99)); border-left: 1px solid rgba(0, 229, 255, 0.42); box-shadow: -18px 0 46px rgba(0, 0, 0, 0.42), inset 1px 0 rgba(125, 225, 255, 0.08); }
.country-drawer-enter-active .country-overview-shell, .country-drawer-leave-active .country-overview-shell { transition: transform .28s cubic-bezier(.22, .8, .25, 1); }
.country-drawer-enter-from .country-overview-shell, .country-drawer-leave-to .country-overview-shell { transform: translateX(100%); }
.country-overview-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 22px 22px 16px; border-bottom: 1px solid rgba(87, 177, 218, 0.2); }
.country-overview-kicker { display: block; color: #00e5ff; font: 11px/1.2 'Consolas', monospace; letter-spacing: 2px; }
.country-overview-heading h2 { margin: 7px 0 4px; color: #fff; font-size: 26px; font-weight: 600; letter-spacing: 1px; }
.country-overview-heading p { margin: 0; color: #91b9cc; font-size: 12px; }
.country-overview-close { flex: 0 0 auto; width: 34px; height: 34px; border: 1px solid rgba(0, 229, 255, 0.25); border-radius: 8px; color: #9cd6e9; background: rgba(0, 128, 190, 0.1); cursor: pointer; font-size: 25px; line-height: 1; }
.country-overview-close:hover { color: #fff; border-color: rgba(0, 229, 255, 0.7); background: rgba(0, 180, 255, 0.2); }
.country-overview-context { display: flex; flex-wrap: wrap; gap: 8px 14px; padding: 11px 22px; color: #9abaca; font-size: 11px; border-bottom: 1px solid rgba(87, 177, 218, 0.12); }
.country-overview-refreshing { color: #00e5ff; }
.country-overview-content { flex: 1; overflow: auto; padding: 18px 22px 30px; }
.country-overview-section { display: flex; flex-direction: column; gap: 14px; }
.country-overview-section + .country-overview-section { margin-top: 24px; padding-top: 22px; border-top: 1px solid rgba(87, 177, 218, 0.2); }
.country-overview-summary-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.country-overview-summary-card { min-width: 0; padding: 13px 12px; border: 1px solid rgba(74, 173, 211, 0.2); border-radius: 8px; background: rgba(8, 55, 82, 0.25); }
.country-overview-summary-card span, .country-overview-summary-card small { display: block; color: #82aec0; font-size: 11px; }
.country-overview-summary-card strong { display: block; margin: 8px 0 5px; overflow: hidden; color: #fff; font-size: 19px; text-overflow: ellipsis; white-space: nowrap; }
.country-overview-coverage { padding: 4px 0; border-top: 1px solid rgba(87, 177, 218, 0.16); border-bottom: 1px solid rgba(87, 177, 218, 0.16); }
.country-overview-coverage-row { display: flex; align-items: center; justify-content: space-between; padding: 10px 2px; color: #c0dce6; font-size: 12px; }
.country-overview-status { display: inline-flex; align-items: center; gap: 5px; padding: 3px 7px; border: 1px solid currentColor; border-radius: 999px; font-size: 10px; }
.country-overview-status.is-available { color: #63e6be; }.country-overview-status.is-empty { color: #9bb0ba; }.country-overview-status.is-unavailable { color: #ff9b9b; }.country-overview-status.is-partial { color: #ffd166; }
.country-overview-module-intro { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding-bottom: 12px; border-bottom: 1px solid rgba(87, 177, 218, 0.16); }
.country-overview-module-intro > div { display: flex; align-items: center; gap: 10px; }.country-overview-module-intro strong { color: #fff; font-size: 17px; }.country-overview-module-intro small { color: #8badbb; font-size: 11px; text-align: right; }
.country-overview-empty, .country-overview-news-note { padding: 16px; border: 1px dashed rgba(119, 177, 197, 0.3); border-radius: 8px; color: #99b8c3; background: rgba(20, 66, 88, 0.16); font-size: 12px; line-height: 1.7; }
.country-overview-news-note { padding: 10px 12px; color: #ffd166; border-color: rgba(255, 209, 102, 0.3); background: rgba(121, 85, 25, 0.12); }
.country-overview-group-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; margin-bottom: 10px; }.country-overview-group-heading strong { color: #dff9ff; font-size: 13px; }.country-overview-group-heading span { color: #7fa7b5; font-size: 11px; }
.country-overview-trade-group, .country-overview-mineral-group { padding: 13px; border: 1px solid rgba(74, 173, 211, 0.18); border-radius: 8px; background: rgba(8, 55, 82, 0.2); }
.country-overview-trade-values { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }.country-overview-trade-values div { padding: 9px; border-radius: 6px; background: rgba(0, 175, 215, 0.08); }.country-overview-trade-values span { display: block; color: #83acba; font-size: 10px; }.country-overview-trade-values strong { display: block; margin-top: 5px; color: #fff; font-size: 15px; }
.country-overview-route-list { display: flex; flex-direction: column; gap: 5px; margin: 11px 0 0; padding: 0; list-style: none; }.country-overview-route-list li { display: flex; justify-content: space-between; gap: 10px; color: #bdd6de; font-size: 11px; }.country-overview-route-list li span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }.country-overview-route-list small { flex: 0 0 auto; color: #7ecfe3; }
.country-overview-segmented { display: flex; gap: 5px; }.country-overview-segmented button { flex: 1; padding: 8px; border: 1px solid rgba(94, 184, 219, 0.25); border-radius: 6px; color: #87afbd; background: transparent; cursor: pointer; font: inherit; font-size: 12px; }.country-overview-segmented button.active { color: #061b2e; border-color: #00e5ff; background: #00d5e8; }
.country-overview-mineral-groups { display: flex; flex-direction: column; gap: 9px; }.country-overview-mineral-row { display: flex; justify-content: space-between; gap: 10px; padding: 8px 0; border-top: 1px solid rgba(87, 177, 218, 0.1); color: #bcd5dd; font-size: 12px; }.country-overview-mineral-row strong { color: #fff; }
.country-overview-news-list { display: flex; flex-direction: column; gap: 9px; }.country-overview-news-item { padding: 13px; border: 1px solid rgba(74, 173, 211, 0.18); border-radius: 8px; background: rgba(8, 55, 82, 0.2); }.country-overview-news-meta { display: flex; justify-content: space-between; gap: 10px; margin-bottom: 8px; color: #74bfd0; font-size: 10px; }.country-overview-news-item strong { display: block; color: #eaffff; font-size: 13px; line-height: 1.5; }.country-overview-news-item p { margin: 7px 0; color: #9bb9c4; font-size: 11px; line-height: 1.6; }.country-overview-news-item a { color: #00d9f5; font-size: 11px; text-decoration: none; }.country-overview-news-item a:hover { text-decoration: underline; }
.country-overview-warnings { margin: 0; padding: 10px 12px 10px 27px; border-left: 2px solid rgba(255, 209, 102, 0.62); color: #d5bd7a; background: rgba(124, 93, 34, 0.1); font-size: 11px; line-height: 1.65; }.country-overview-warnings li + li { margin-top: 4px; }
.country-overview-state { display: flex; flex: 1; flex-direction: column; align-items: center; justify-content: center; gap: 9px; padding: 40px 26px; color: #cbeaf2; text-align: center; }.country-overview-state strong { color: #fff; font-size: 14px; }.country-overview-state small { color: #86aeba; font-size: 11px; line-height: 1.6; }.country-overview-state button { margin-top: 5px; padding: 7px 16px; border: 1px solid rgba(0, 229, 255, 0.45); border-radius: 6px; color: #00e5ff; background: rgba(0, 180, 255, 0.1); cursor: pointer; font: inherit; font-size: 12px; }.country-overview-state-error { color: #ffb6b6; }.country-overview-spinner { width: 25px; height: 25px; border: 2px solid rgba(0, 229, 255, 0.2); border-top-color: #00e5ff; border-radius: 50%; animation: country-overview-spin .8s linear infinite; }
@keyframes country-overview-spin { to { transform: rotate(360deg); } }
@media (max-width: 680px) { .country-overview-shell { top: 48px; width: 100%; min-width: 0; border-left: 0; }.country-overview-header { padding-inline: 16px; }.country-overview-context, .country-overview-content { padding-inline: 16px; }.country-overview-summary-grid { grid-template-columns: 1fr; }.country-overview-summary-card strong { font-size: 17px; }.country-overview-module-intro { align-items: flex-start; flex-direction: column; }.country-overview-module-intro small { text-align: left; } }
@media (prefers-reduced-motion: reduce) { .country-overview-spinner { animation: none; }.country-drawer-enter-active .country-overview-shell, .country-drawer-leave-active .country-overview-shell { transition-duration: .01ms; } }
</style>
