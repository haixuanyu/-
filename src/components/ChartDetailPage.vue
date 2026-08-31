<template>
  <main class="chart-detail-page">
    <header class="chart-detail-header">
      <button type="button" class="detail-back" @click="emit('back')">← 返回仪表盘</button>
      <div class="detail-breadcrumb">
        <span>图表详情</span><b>/</b><strong>{{ chartMeta?.title || '未知图表' }}</strong>
      </div>
      <span class="detail-status">全历史数据</span>
    </header>

    <section v-if="!chartMeta" class="detail-card detail-empty detail-invalid" aria-live="polite">
      <h1>图表不存在</h1>
      <p>未找到图表 {{ normalizedChartId || '—' }}，请返回仪表盘重新选择。</p>
      <button type="button" class="detail-primary-btn" @click="emit('back')">返回仪表盘</button>
    </section>

    <template v-else>
      <section class="detail-card detail-intro">
        <div class="detail-intro-heading">
          <div>
            <p class="detail-kicker">{{ chartMeta.category }} · {{ chartMeta.id }}</p>
            <h1>{{ chartMeta.title }}</h1>
          </div>
          <span class="detail-form">{{ chartMeta.form }}</span>
        </div>
        <p class="detail-question">{{ chartMeta.question }}</p>
        <p class="detail-description">{{ chartMeta.description }}</p>
        <dl class="detail-methodology">
          <div><dt>分析口径</dt><dd>{{ chartMeta.methodology }}</dd></div>
          <div><dt>当前物资</dt><dd>{{ commodityLabel }}</dd></div>
          <div><dt>时间范围</dt><dd>全部历史记录（不受首页时间筛选影响）</dd></div>
        </dl>
        <div class="detail-scope" aria-label="数据范围">
          <span class="scope-label">底层指标</span>
          <span v-for="metric in metricLabels" :key="metric" class="scope-chip">{{ metric }}</span>
          <span class="scope-label scope-commodity-label">查询物资</span>
          <span v-if="!commodityLabels.length" class="scope-chip scope-chip-muted">{{ commodityLabel }}</span>
          <span v-for="item in commodityLabels" :key="item.value" class="scope-chip scope-chip-muted">{{ item.label }}</span>
        </div>
        <div v-if="sources.length" class="detail-sources">
          <span class="scope-label">数据来源</span>
          <template v-for="source in sources" :key="`${source.name}-${source.url || ''}`">
            <a v-if="source.url" :href="source.url" target="_blank" rel="noopener noreferrer">{{ source.name }} ↗</a>
            <span v-else>{{ source.name }}</span>
          </template>
        </div>
      </section>

      <section class="detail-card evidence-card" aria-labelledby="evidence-title">
        <div class="records-heading">
          <div><p class="detail-kicker">EVIDENCE TIMELINE</p><h2 id="evidence-title">异常窗口候选驱动</h2></div>
          <span class="evidence-rule">关联分 ≥ 0.72 · 官方证据优先</span>
        </div>
        <div v-if="insightsLoading" class="detail-state evidence-state">正在比对 2021 年以来的事件证据…</div>
        <div v-else-if="!insightWindows.length" class="detail-state evidence-state">暂无足够证据解释，不生成猜测。</div>
        <div v-else class="evidence-timeline">
          <article v-for="window in insightWindows" :key="window.anomaly?.recordId || window.anomaly?.period" class="evidence-window">
            <header><time>{{ formatDate(window.anomaly?.period, true) }}</time><strong>{{ formatNumber(window.anomaly?.value) }} {{ window.anomaly?.unit || '' }}</strong><span>{{ window.anomaly?.direction === 'up' ? '上行异常' : '下行异常' }}</span></header>
            <div v-if="!window.candidateDrivers?.length" class="evidence-empty">暂无足够证据解释</div>
            <a v-for="driver in window.candidateDrivers" :key="driver.event?.eventId" class="evidence-driver" :href="driver.event?.sourceUrl || undefined" target="_blank" rel="noopener noreferrer">
              <span class="evidence-score">{{ Math.round(Number(driver.score || 0) * 100) }}</span>
              <span><strong>{{ driver.event?.title }}</strong><small>{{ formatDate(driver.event?.publishedAt, true) }} · {{ driver.event?.sourceId }} · {{ (driver.mechanisms || []).join(' / ') }}</small></span>
              <b>原始证据 ↗</b>
            </a>
          </article>
        </div>
      </section>

      <section class="detail-card records-card" aria-labelledby="records-title">
        <div class="records-heading">
          <div>
            <p class="detail-kicker">DATABASE RECORDS</p>
            <h2 id="records-title">对应数据库详细数据</h2>
          </div>
          <div class="records-summary">
            <span>共 {{ total.toLocaleString('zh-CN') }} 条</span>
            <span>第 {{ page }} / {{ totalPages }} 页</span>
          </div>
        </div>

        <div v-if="loading" class="detail-state" aria-live="polite">
          <span class="detail-spinner" aria-hidden="true"></span>正在读取全部历史记录…
        </div>
        <div v-else-if="error" class="detail-state detail-state-error" role="alert">
          <p>数据库明细暂时无法读取，请稍后重试。</p>
          <button type="button" class="detail-primary-btn" @click="loadRecords">重试</button>
        </div>
        <div v-else-if="!records.length" class="detail-state" aria-live="polite">
          当前图表依赖范围内暂无数据库记录。
        </div>
        <template v-else>
          <div class="records-table-wrap">
            <table class="records-table">
              <thead>
                <tr>
                  <th>记录编号</th><th>物资 / 分类</th><th>地区</th><th>指标</th>
                  <th>数值</th><th>单位</th><th>数据日期</th><th>来源</th>
                  <th>可信度</th><th>地域口径</th><th>环比</th><th>同比</th><th>采集时间</th><th>详情</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="record in records" :key="record.record_id">
                  <tr>
                    <td class="record-id" :title="record.record_id">{{ record.record_id || '—' }}</td>
                    <td>{{ record.sub_category || '—' }}<small>{{ record.category || '' }}</small></td>
                    <td>{{ record.region || '—' }}</td>
                    <td>{{ metricName(record.metric_type) }}</td>
                    <td class="record-number">{{ formatNumber(record.value) }}</td>
                    <td>{{ record.unit || '—' }}</td>
                    <td>{{ formatDate(record.period, true) }}</td>
                    <td>
                      <a v-if="record.source_url" :href="record.source_url" target="_blank" rel="noopener noreferrer">{{ record.source || '公开来源' }} ↗</a>
                      <span v-else>{{ record.source || '—' }}</span>
                    </td>
                    <td>{{ record.confidence || '—' }}</td>
                    <td>{{ record.geo_scale || '—' }}</td>
                    <td>{{ formatPercent(record.mom_change) }}</td>
                    <td>{{ formatPercent(record.yoy_change) }}</td>
                    <td>{{ formatDate(record.fetched_at) }}</td>
                    <td>
                      <details v-if="record.raw_metadata || record.geo_ref" class="record-json">
                        <summary>查看 JSON</summary>
                        <pre>{{ formatJson(record) }}</pre>
                      </details>
                      <span v-else>—</span>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <nav class="records-pagination" aria-label="数据库明细分页">
            <button type="button" :disabled="page <= 1 || loading" @click="changePage(page - 1)">上一页</button>
            <span>第 {{ page }} / {{ totalPages }} 页</span>
            <button type="button" :disabled="page >= totalPages || loading" @click="changePage(page + 1)">下一页</button>
          </nav>
        </template>
      </section>
    </template>
  </main>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchDashboardChartRecords, fetchEventInsights } from '../api/dashboardApi.js'
import { CHART_REGISTRY } from '../state/dashboardLayout.js'
import { useDashboardFilters } from '../state/dashboardFilters.js'

const props = defineProps({
  chartId: { type: String, default: '' },
  commodity: { type: String, default: '' },
})
const emit = defineEmits(['back'])

const { selectedCommodity, commodityOptions } = useDashboardFilters()
const normalizedChartId = computed(() => String(props.chartId || '').trim().toUpperCase())
const chartMeta = computed(() => CHART_REGISTRY.find(item => item.id === normalizedChartId.value) || null)
const requestedCommodity = computed(() => String(props.commodity || selectedCommodity.value?.value || 'corn').trim())
const commodityLabel = computed(() => (
  commodityOptions.value.find(item => item.value === requestedCommodity.value)?.label
  || requestedCommodity.value
  || '未指定'
))
const metricLabels = computed(() => (chartMeta.value?.requiredMetrics || []).map(metricName))
const records = ref([])
const commodityLabels = ref([])
const sources = ref([])
const total = ref(0)
const page = ref(1)
const totalPages = ref(1)
const loading = ref(false)
const error = ref(false)
const insightWindows = ref([])
const insightsLoading = ref(false)
const pageSize = 50
let requestSequence = 0
let activeController = null

function metricName(value) {
  const labels = {
    price: '价格', imports: '进口', exports: '出口', supply: '供给', demand: '需求',
    inventory: '库存', production: '产量', usage: '用途', trade_flow: '贸易流',
    weather_temperature: '温度', weather_precipitation: '降水', weather_anomaly: '气象异常',
  }
  return labels[value] || value || '—'
}

function formatNumber(value) {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  return Number.isFinite(number) ? number.toLocaleString('zh-CN', { maximumFractionDigits: 6 }) : String(value)
}

function formatPercent(value) {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return String(value)
  return `${number.toLocaleString('zh-CN', { maximumFractionDigits: 4 })}%`
}

function formatDate(value, dateOnly = false) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return dateOnly
    ? date.toLocaleDateString('zh-CN')
    : date.toLocaleString('zh-CN', { hour12: false })
}

function formatJson(record) {
  return JSON.stringify({ raw_metadata: record.raw_metadata || null, geo_ref: record.geo_ref || null }, null, 2)
}

async function loadRecords() {
  if (!chartMeta.value) return
  const sequence = ++requestSequence
  activeController?.abort()
  activeController = typeof AbortController !== 'undefined' ? new AbortController() : null
  loading.value = true
  insightsLoading.value = true
  error.value = false
  const [payload, insightPayload] = await Promise.all([
    fetchDashboardChartRecords(normalizedChartId.value, {
      commodity: requestedCommodity.value, page: page.value, pageSize, signal: activeController?.signal,
    }),
    fetchEventInsights({
      commodity: requestedCommodity.value,
      metric: chartMeta.value?.requiredMetrics?.[0] || 'price',
      signal: activeController?.signal,
    }),
  ])
  if (sequence !== requestSequence) return
  loading.value = false
  insightsLoading.value = false
  insightWindows.value = Array.isArray(insightPayload?.anomalies) ? insightPayload.anomalies : []
  if (!payload) {
    error.value = true
    return
  }
  records.value = Array.isArray(payload.records) ? payload.records : []
  commodityLabels.value = Array.isArray(payload.commodities) ? payload.commodities : [{ value: requestedCommodity.value, label: commodityLabel.value }]
  sources.value = Array.isArray(payload.sources)
    ? payload.sources
    : [...new Map(records.value.filter(item => item.source).map(item => [item.source, { name: item.source, url: item.source_url }])).values()]
  total.value = Number(payload.total) || 0
  page.value = Number(payload.page) || page.value
  totalPages.value = Math.max(1, Number(payload.totalPages) || 1)
}

function changePage(nextPage) {
  const normalized = Math.max(1, Math.min(totalPages.value, Number(nextPage) || 1))
  if (normalized === page.value) return
  page.value = normalized
  void loadRecords()
}

watch(() => [normalizedChartId.value, requestedCommodity.value], () => {
  page.value = 1
  void loadRecords()
})

onMounted(loadRecords)
onUnmounted(() => {
  requestSequence += 1
  activeController?.abort()
})
</script>

<style scoped>
.chart-detail-page { width: 100%; height: 100%; overflow: auto; box-sizing: border-box; padding: 20px clamp(16px, 4vw, 64px) 48px; color: #d0e8ff; background: radial-gradient(circle at 50% 0%, rgba(0, 108, 180, 0.16), transparent 52%); }
.chart-detail-header { max-width: 1500px; margin: 0 auto 18px; display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 16px; min-height: 42px; border-bottom: 1px solid rgba(0, 200, 255, 0.2); }
.detail-back, .detail-primary-btn, .records-pagination button { border: 1px solid rgba(0, 229, 255, 0.3); border-radius: 4px; background: rgba(0, 120, 190, 0.12); color: #9feef7; font: inherit; cursor: pointer; }
.detail-back { justify-self: start; padding: 7px 12px; font-size: 12px; }
.detail-back:hover, .detail-primary-btn:hover, .records-pagination button:not(:disabled):hover { border-color: rgba(0, 229, 255, 0.75); color: #fff; background: rgba(0, 180, 255, 0.2); }
.detail-breadcrumb { display: flex; align-items: center; gap: 8px; color: #6e9aaa; font-size: 11px; white-space: nowrap; }
.detail-breadcrumb strong { color: #e0ffff; font-size: 14px; }
.detail-status { justify-self: end; color: #69f0ae; font-size: 10px; letter-spacing: 1px; }
.detail-card { max-width: 1500px; margin: 0 auto 18px; border: 1px solid rgba(0, 180, 255, 0.2); border-radius: 7px; background: linear-gradient(145deg, rgba(8, 27, 57, 0.82), rgba(3, 14, 34, 0.84)); box-shadow: inset 0 0 30px rgba(0, 80, 160, 0.08); }
.detail-intro { padding: clamp(18px, 3vw, 32px); }
.detail-intro-heading, .records-heading { display: flex; justify-content: space-between; align-items: flex-start; gap: 18px; }
.detail-kicker { margin: 0 0 7px; color: #59d8e8; font: 10px/1.2 Consolas, monospace; letter-spacing: 1.5px; }
h1, h2 { margin: 0; color: #e7ffff; font-weight: 600; }
h1 { font-size: clamp(22px, 3vw, 34px); letter-spacing: 2px; }
h2 { font-size: 20px; letter-spacing: 1px; }
.detail-form { padding: 7px 10px; border: 1px solid rgba(197, 108, 255, 0.35); border-radius: 4px; color: #d8a7ff; font-size: 11px; white-space: nowrap; }
.detail-question { margin: 17px 0 6px; color: #ffbd75; font-size: 14px; }
.detail-description { max-width: 900px; margin: 0; color: #b5cfde; font-size: 13px; line-height: 1.7; }
.detail-methodology { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 13px; margin: 22px 0 0; }
.detail-methodology div { min-width: 0; padding: 11px 12px; border-left: 2px solid rgba(0, 229, 255, 0.46); background: rgba(0, 94, 145, 0.09); }
.detail-methodology dt { color: #6c9aaa; font-size: 10px; }
.detail-methodology dd { margin: 5px 0 0; color: #d3eef3; font-size: 11px; line-height: 1.5; }
.detail-scope { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-top: 18px; }
.scope-label { color: #6c9aaa; font-size: 10px; margin-right: 2px; }
.scope-commodity-label { margin-left: 14px; }
.scope-chip { padding: 4px 8px; border: 1px solid rgba(0, 229, 255, 0.3); border-radius: 12px; color: #bdf6fa; background: rgba(0, 180, 255, 0.1); font-size: 10px; }
.scope-chip-muted { border-color: rgba(105, 240, 174, 0.26); color: #a8e8cb; background: rgba(52, 154, 106, 0.1); }
.detail-sources { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 14px; color: #9ab9c5; font-size: 10px; }
.detail-sources a { color: #72e5f0; text-decoration: none; }
.detail-sources a:hover { text-decoration: underline; }
.records-card { padding: clamp(16px, 2.4vw, 26px); }
.evidence-card { padding: clamp(16px, 2.4vw, 26px); }
.evidence-rule { color: #ffbd75; font: 10px/1.4 Consolas, monospace; }
.evidence-state { min-height: 90px; }
.evidence-timeline { display: grid; gap: 12px; margin-top: 18px; }
.evidence-window { padding: 12px; border-left: 2px solid rgba(255,189,117,.65); background: rgba(91,55,12,.1); }
.evidence-window > header { display: flex; align-items: center; gap: 12px; margin-bottom: 9px; color: #86aebe; font-size: 10px; }
.evidence-window > header strong { color: #f5d58b; font: 12px Consolas, monospace; }
.evidence-window > header span { margin-left: auto; color: #ffbd75; }
.evidence-driver { display: grid; grid-template-columns: 38px 1fr auto; align-items: center; gap: 10px; margin-top: 6px; padding: 9px; border: 1px solid rgba(0,229,255,.13); color: #d4eff4; text-decoration: none; background: rgba(0,90,140,.08); }
.evidence-driver:hover { border-color: rgba(0,229,255,.42); }
.evidence-driver > span:not(.evidence-score) { min-width: 0; }
.evidence-driver strong { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 11px; }
.evidence-driver small { display: block; margin-top: 4px; color: #719aa7; font-size: 9px; }
.evidence-driver b { color: #72e5f0; font-size: 9px; font-weight: 400; }
.evidence-score { display: grid; width: 32px; height: 32px; place-items: center; border: 1px solid rgba(105,240,174,.4); border-radius: 50%; color: #8ef0bd; font: 10px Consolas, monospace; }
.evidence-empty { color: #7899a4; font-size: 10px; }
.records-summary { display: flex; gap: 12px; color: #86aebe; font-size: 11px; white-space: nowrap; }
.records-table-wrap { overflow: auto; margin-top: 18px; border: 1px solid rgba(0, 180, 255, 0.14); border-radius: 4px; }
.records-table { width: 100%; min-width: 1420px; border-collapse: collapse; font-size: 10px; }
.records-table th { position: sticky; top: 0; z-index: 1; padding: 10px 8px; background: #0a2746; color: #78c5d4; text-align: left; font-weight: 500; white-space: nowrap; }
.records-table td { max-width: 190px; padding: 9px 8px; border-top: 1px solid rgba(110, 181, 207, 0.1); color: #c8e1e8; vertical-align: top; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.records-table tr:hover td { background: rgba(0, 180, 255, 0.06); }
.records-table td small { display: block; margin-top: 3px; color: #718f9f; font-size: 9px; }
.records-table a { color: #72e5f0; text-decoration: none; }
.records-table a:hover { text-decoration: underline; }
.record-id { max-width: 170px !important; color: #9adbe5 !important; font-family: Consolas, monospace; }
.record-number { color: #f5d58b !important; font-family: Consolas, monospace; }
.record-json { max-width: 170px; white-space: normal; }
.record-json summary { color: #72e5f0; cursor: pointer; }
.record-json pre { max-width: 330px; max-height: 220px; overflow: auto; margin: 7px 0 0; padding: 8px; border: 1px solid rgba(0, 180, 255, 0.16); background: rgba(1, 10, 25, 0.8); color: #b9dce6; font: 9px/1.45 Consolas, monospace; white-space: pre-wrap; overflow-wrap: anywhere; }
.records-pagination { display: flex; align-items: center; justify-content: center; gap: 16px; margin-top: 18px; color: #9ab9c5; font-size: 11px; }
.records-pagination button { padding: 6px 12px; font-size: 11px; }
.records-pagination button:disabled { opacity: 0.4; cursor: not-allowed; }
.detail-state { display: flex; min-height: 180px; align-items: center; justify-content: center; gap: 10px; color: #91b4c0; font-size: 12px; }
.detail-state-error { flex-direction: column; color: #ffbf73; }
.detail-state-error p { margin: 0; }
.detail-spinner { width: 18px; height: 18px; border: 2px solid rgba(0, 229, 255, 0.18); border-top-color: #00e5ff; border-radius: 50%; animation: detail-spin 0.8s linear infinite; }
@keyframes detail-spin { to { transform: rotate(360deg); } }
.detail-primary-btn { padding: 7px 14px; font-size: 11px; }
.detail-empty { min-height: 300px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 13px; text-align: center; }
.detail-empty p { margin: 0; color: #9ab9c5; font-size: 12px; }
.detail-invalid h1 { color: #ffbf73; }
@media (max-width: 800px) {
  .chart-detail-header { grid-template-columns: 1fr auto; }
  .detail-breadcrumb { grid-column: 1 / -1; grid-row: 1; justify-self: center; }
  .detail-back { grid-row: 2; }
  .detail-status { grid-row: 2; }
  .detail-methodology { grid-template-columns: 1fr; }
  .detail-intro-heading { flex-direction: column; }
  .records-heading { flex-direction: column; gap: 8px; }
}
@media (prefers-reduced-motion: reduce) { .detail-spinner { animation: none; } }
</style>
