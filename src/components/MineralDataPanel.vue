<template>
  <section class="mineral-data-panel" aria-labelledby="mineral-data-title">
    <header class="mineral-panel-heading">
      <div>
        <span class="mineral-eyebrow">SOURCE-LINKED FACTS</span>
        <h2 id="mineral-data-title">矿产资源事实</h2>
        <p>固定读取 2025、2026 数据年度，展示窗口内最新可用结果；不同单位会被分组，不跨单位相加。</p>
      </div>
      <div class="mineral-panel-count">
        <strong>{{ catalog?.totalCount ?? '—' }}</strong>
        <span>条记录</span>
      </div>
    </header>

    <div class="mineral-controls" role="group" aria-label="矿产数据筛选">
      <label>
        <span>品种</span>
        <select v-model="selectedCommodity" :disabled="loadingCatalog || !commodityOptions.length">
          <option v-for="item in commodityOptions" :key="item.id" :value="item.id">{{ item.label }}</option>
        </select>
      </label>
      <div class="mineral-metric-switch" role="group" aria-label="选择指标">
        <button type="button" :class="{ active: metric === 'production' }" @click="metric = 'production'">生产量</button>
        <button type="button" :class="{ active: metric === 'reserves' }" @click="metric = 'reserves'">储量</button>
      </div>
    </div>

    <div v-if="loadingCatalog || loadingSummary" class="mineral-state" role="status">正在读取矿产事实…</div>
    <div v-else-if="errorMessage" class="mineral-state mineral-state-error" role="alert">{{ errorMessage }}</div>
    <div v-else-if="!catalog?.totalCount" class="mineral-state">暂无已导入矿产事实。请先按项目文档执行只读校验，再使用导入命令。</div>
    <div v-else-if="!summary?.groups?.length" class="mineral-state">当前品种在固定年度窗口内没有可用的{{ metric === 'production' ? '生产量' : '储量' }}记录。</div>
    <template v-else>
      <div v-if="summary.warnings?.length" class="mineral-warnings">
        <span v-for="warning in summary.warnings" :key="warning">{{ warning }}</span>
      </div>
      <div v-for="group in summary.groups" :key="group.unit" class="mineral-group">
        <div class="mineral-group-heading">
          <strong>{{ metric === 'production' ? '生产量' : '储量' }} · {{ group.unit }}</strong>
          <span>{{ group.recordCount }} 个国家/地区 · 合计 {{ formatValue(group.total) }}</span>
        </div>
        <div class="mineral-table-wrap">
          <table>
            <thead>
              <tr><th>排名</th><th>国家/地区</th><th>数值</th><th>来源</th></tr>
            </thead>
            <tbody>
              <tr v-for="item in group.items" :key="item.record.recordKey">
                <td>{{ item.rank }}</td>
                <td>{{ item.country }}</td>
                <td>{{ formatValue(item.value) }}</td>
                <td>{{ item.record.source }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>
  </section>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'

const catalog = ref(null)
const summary = ref(null)
const selectedCommodity = ref('')
const metric = ref('production')
const loadingCatalog = ref(true)
const loadingSummary = ref(false)
const errorMessage = ref('')
let requestSequence = 0

const commodityOptions = computed(() => Array.isArray(catalog.value?.commodities) ? catalog.value.commodities : [])

function formatValue(value) {
  const number = Number(value)
  return Number.isFinite(number)
    ? number.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
    : '—'
}

async function loadSummary() {
  const commodity = selectedCommodity.value
  if (!commodity) {
    summary.value = null
    return
  }
  const sequence = ++requestSequence
  loadingSummary.value = true
  errorMessage.value = ''
  try {
    const params = new URLSearchParams({ commodity, metric: metric.value, limit: '20' })
    const response = await fetch(`/api/minerals/summary?${params}`)
    const payload = await response.json().catch(() => ({}))
    if (!response.ok) throw new Error(payload?.detail || `矿产接口 HTTP ${response.status}`)
    if (sequence === requestSequence) summary.value = payload
  } catch (error) {
    if (sequence === requestSequence) {
      summary.value = null
      errorMessage.value = error?.message || '矿产数据读取失败'
    }
  } finally {
    if (sequence === requestSequence) loadingSummary.value = false
  }
}

async function loadCatalog() {
  loadingCatalog.value = true
  errorMessage.value = ''
  try {
    const response = await fetch('/api/minerals/catalog')
    const payload = await response.json().catch(() => ({}))
    if (!response.ok) throw new Error(payload?.detail || `矿产目录 HTTP ${response.status}`)
    catalog.value = payload
    if (!selectedCommodity.value) selectedCommodity.value = commodityOptions.value[0]?.id || ''
  } catch (error) {
    errorMessage.value = error?.message || '矿产目录读取失败'
  } finally {
    loadingCatalog.value = false
  }
}

watch([selectedCommodity, metric], () => {
  void loadSummary()
})
onMounted(() => { void loadCatalog() })
</script>

<style scoped>
.mineral-data-panel { min-height: 420px; padding: 20px; border: 1px solid rgba(96, 141, 184, .18); border-radius: var(--panel-radius); background: linear-gradient(145deg, rgba(14, 43, 78, .58), rgba(6, 21, 47, .68)); box-shadow: inset 0 1px 0 rgba(0, 229, 255, .04), 0 0 22px rgba(0, 89, 201, .08); }
.mineral-panel-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 18px; }
.mineral-eyebrow { color: #6c95b9; font-size: 9px; letter-spacing: 1.8px; }
.mineral-panel-heading h2 { margin: 6px 0 0; color: #e7f5ff; font-size: 19px; font-weight: 600; letter-spacing: .8px; }
.mineral-panel-heading p { margin: 7px 0 0; color: #7895b2; font-size: 11px; }
.mineral-panel-count { display: flex; flex-direction: column; align-items: flex-end; color: #7895b2; font-size: 10px; white-space: nowrap; }
.mineral-panel-count strong { color: #b388ff; font-size: 24px; line-height: 1.1; }
.mineral-controls { display: flex; align-items: flex-end; flex-wrap: wrap; gap: 12px; margin: 20px 0 14px; padding: 12px; border: 1px solid rgba(96, 141, 184, .14); border-radius: 5px; background: rgba(3, 15, 35, .34); }
.mineral-controls label { display: flex; flex-direction: column; gap: 5px; color: #7797b8; font-size: 10px; }
.mineral-controls select { min-width: 170px; min-height: 34px; padding: 0 30px 0 10px; border: 1px solid rgba(0, 229, 255, .24); border-radius: 4px; background: #071a35; color: #dff7ff; font: inherit; font-size: 12px; }
.mineral-metric-switch { display: flex; overflow: hidden; border: 1px solid rgba(0, 229, 255, .24); border-radius: 4px; }
.mineral-metric-switch button { min-height: 34px; padding: 0 14px; border: 0; border-right: 1px solid rgba(0, 229, 255, .16); background: transparent; color: #7797b8; font: inherit; font-size: 11px; cursor: pointer; }
.mineral-metric-switch button:last-child { border-right: 0; }
.mineral-metric-switch button.active { background: rgba(0, 229, 255, .2); color: #e4fbff; }
.mineral-state { padding: 42px 12px; color: #8ba8c1; font-size: 12px; text-align: center; }
.mineral-state-error { color: #ffaaa6; }
.mineral-warnings { display: grid; gap: 5px; margin-bottom: 13px; padding: 9px 11px; border: 1px solid rgba(255, 209, 102, .25); border-radius: 4px; background: rgba(255, 171, 64, .08); color: #e7bd75; font-size: 10px; line-height: 1.5; }
.mineral-group { margin-top: 13px; border: 1px solid rgba(96, 141, 184, .13); border-radius: 5px; overflow: hidden; }
.mineral-group-heading { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 12px; background: rgba(14, 53, 88, .42); color: #dcefff; font-size: 11px; }
.mineral-group-heading span { color: #7895b2; font-size: 10px; }
.mineral-table-wrap { overflow-x: auto; }
.mineral-table-wrap table { width: 100%; border-collapse: collapse; color: #b9d2e7; font-size: 11px; }
.mineral-table-wrap th, .mineral-table-wrap td { padding: 9px 11px; border-top: 1px solid rgba(96, 141, 184, .1); text-align: left; white-space: nowrap; }
.mineral-table-wrap th { color: #6f91b1; font-size: 10px; font-weight: 600; }
.mineral-table-wrap td:first-child { width: 48px; color: #b388ff; }
.mineral-table-wrap td:nth-child(3) { color: #e3f7ff; font-variant-numeric: tabular-nums; }
@media (max-width: 580px) { .mineral-data-panel { padding: 14px; } .mineral-panel-heading { gap: 10px; } .mineral-panel-heading p { max-width: 220px; } .mineral-controls { align-items: stretch; flex-direction: column; } .mineral-controls select { width: 100%; } .mineral-metric-switch { align-self: flex-start; } .mineral-group-heading { align-items: flex-start; flex-direction: column; } }
</style>
