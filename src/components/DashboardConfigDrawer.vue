<template>
  <Teleport to="body">
    <div v-if="open" class="config-layer" @click.self="close">
      <aside class="config-drawer" role="dialog" aria-modal="true" aria-labelledby="config-title">
        <div class="config-header">
          <div>
            <h2 id="config-title">首屏图表配置</h2>
            <p>中央地球地图固定，从图表库中选择 6 个首屏图表</p>
          </div>
          <button class="icon-btn" type="button" aria-label="关闭配置" @click="close">×</button>
        </div>

        <div class="config-content">
          <section class="template-section">
            <div class="section-heading">
              <span>快速模板</span>
              <span class="selected-count">已选 {{ draftSelected.length }}/6</span>
            </div>
            <div class="template-list">
              <button
                v-for="(template, id) in templates"
                :key="id"
                type="button"
                class="template-card"
                :class="{ active: draftTemplate === id }"
                @click="selectTemplate(id)"
              >
                <strong>{{ template.label }}</strong>
                <span>{{ template.description }}</span>
              </button>
            </div>
          </section>

          <section class="chart-library-section">
            <div class="section-heading">
              <span>图表库</span>
              <span class="section-hint">点击卡片选择，最多 6 个</span>
            </div>
            <div class="chart-library">
              <button
                v-for="chart in chartRegistry"
                :key="chart.id"
                type="button"
                class="library-card"
                :class="[{ selected: draftSelected.includes(chart.id) }, `tone-${chart.tone}`]"
                :aria-pressed="draftSelected.includes(chart.id)"
                @click="toggleChart(chart.id)"
              >
                <span class="library-check">{{ draftSelected.includes(chart.id) ? '✓' : '+' }}</span>
                <span class="library-title">{{ chart.title }}</span>
                <span class="library-category">{{ chart.category }}<small v-if="chart.exclusiveLabel"> · {{ chart.exclusiveLabel }}</small></span>
                <span class="library-question">{{ chart.question }}</span>
              </button>
            </div>
          </section>

          <section class="slot-section">
            <div class="section-heading">
              <span>首屏位置</span>
              <span class="section-hint">拖拽卡片交换左右位置</span>
            </div>
            <div class="slot-preview">
              <div class="slot-column">
                <div
                  v-for="slot in slotKeys.slice(0, 3)"
                  :key="slot.key"
                  class="slot-card"
                  :class="{ dragging: draggingSlot === slot.key }"
                  draggable="true"
                  @dragstart="startDrag(slot.key)"
                  @dragend="endDrag"
                  @dragover.prevent
                  @drop.prevent="dropSlot(slot.key)"
                >
                  <span class="slot-label">{{ slot.label }}</span>
                  <span>{{ getChart(slot.key)?.title }}</span>
                </div>
              </div>
              <div class="slot-map"><span>地球</span><small>固定</small></div>
              <div class="slot-column">
                <div
                  v-for="slot in slotKeys.slice(3)"
                  :key="slot.key"
                  class="slot-card"
                  :class="{ dragging: draggingSlot === slot.key }"
                  draggable="true"
                  @dragstart="startDrag(slot.key)"
                  @dragend="endDrag"
                  @dragover.prevent
                  @drop.prevent="dropSlot(slot.key)"
                >
                  <span class="slot-label">{{ slot.label }}</span>
                  <span>{{ getChart(slot.key)?.title }}</span>
                </div>
              </div>
            </div>
          </section>
        </div>

        <div class="config-footer">
          <button class="reset-btn" type="button" @click="reset">恢复默认</button>
          <div class="footer-actions">
            <button class="cancel-btn" type="button" @click="close">取消</button>
            <button class="apply-btn" type="button" :disabled="draftSelected.length !== 6" @click="apply">应用配置</button>
          </div>
        </div>
      </aside>
    </div>
  </Teleport>
</template>

<script setup>
import { reactive, ref, watch } from 'vue'
import { useDashboardLayout } from '../state/dashboardLayout.js'

const props = defineProps({
  open: { type: Boolean, default: false },
})
const emit = defineEmits(['close'])

const { layout, chartRegistry, slotKeys, templates, applyConfig } = useDashboardLayout()
const draftSelected = ref([])
const draftTemplate = ref('overview')
const draftSlots = reactive({})
const draggingSlot = ref(null)

function syncDraft() {
  draftSelected.value = [...layout.selectedCharts]
  draftTemplate.value = layout.template
  Object.assign(draftSlots, layout.slots)
}

function getChart(slotKey) {
  return chartRegistry.find(chart => chart.id === draftSlots[slotKey])
}

function assignFirstEmpty(id) {
  const empty = slotKeys.find(slot => !draftSlots[slot.key])
  if (empty) draftSlots[empty.key] = id
}

function toggleChart(id) {
  const index = draftSelected.value.indexOf(id)
  if (index >= 0) {
    draftSelected.value.splice(index, 1)
    const slot = slotKeys.find(item => draftSlots[item.key] === id)
    if (slot) draftSlots[slot.key] = null
    draftTemplate.value = 'custom'
    return
  }
  const nextChart = chartRegistry.find(chart => chart.id === id)
  const conflictingId = nextChart?.exclusiveGroup
    ? draftSelected.value.find(selectedId => (
      chartRegistry.find(chart => chart.id === selectedId)?.exclusiveGroup === nextChart.exclusiveGroup
    ))
    : null
  if (conflictingId) {
    const conflictIndex = draftSelected.value.indexOf(conflictingId)
    draftSelected.value.splice(conflictIndex, 1, id)
    const occupiedSlot = slotKeys.find(item => draftSlots[item.key] === conflictingId)
    if (occupiedSlot) draftSlots[occupiedSlot.key] = id
    draftTemplate.value = 'custom'
    return
  }
  if (draftSelected.value.length >= 6) return
  draftSelected.value.push(id)
  assignFirstEmpty(id)
  draftTemplate.value = 'custom'
}

function selectTemplate(id) {
  const template = templates[id]
  if (!template) return
  draftSelected.value = [...template.selectedCharts]
  draftTemplate.value = id
  Object.keys(draftSlots).forEach(key => { draftSlots[key] = null })
  Object.assign(draftSlots, template.slots)
}

function startDrag(slotKey) {
  draggingSlot.value = slotKey
}

function endDrag() {
  draggingSlot.value = null
}

function dropSlot(targetKey) {
  const sourceKey = draggingSlot.value
  if (!sourceKey || sourceKey === targetKey) return
  const sourceValue = draftSlots[sourceKey]
  draftSlots[sourceKey] = draftSlots[targetKey]
  draftSlots[targetKey] = sourceValue
  draftTemplate.value = 'custom'
  draggingSlot.value = null
}

function reset() {
  selectTemplate('overview')
}

function close() {
  emit('close')
}

function apply() {
  if (draftSelected.value.length !== 6) return
  applyConfig({ template: draftTemplate.value, selectedCharts: draftSelected.value, slots: draftSlots })
  close()
}

watch(() => props.open, (open) => {
  if (open) syncDraft()
})
</script>

<style scoped>
.config-layer { position: fixed; inset: 0; z-index: 100; display: flex; justify-content: flex-end; background: rgba(1, 5, 18, 0.72); backdrop-filter: blur(5px); }
.config-drawer { width: min(560px, 96vw); height: 100%; display: flex; flex-direction: column; background: linear-gradient(160deg, rgba(7, 31, 69, 0.99), rgba(2, 10, 29, 0.99)); border-left: 1px solid rgba(0, 229, 255, 0.62); box-shadow: -12px 0 46px rgba(0, 122, 255, 0.24); color: #d0e8ff; }
.config-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; padding: 22px 24px 16px; border-bottom: 1px solid rgba(0, 180, 255, 0.14); }
.config-header h2 { margin: 0; color: #e8f7ff; font-size: 19px; letter-spacing: 2px; }
.config-header p { margin: 7px 0 0; color: #78909c; font-size: 11px; }
.icon-btn { width: 30px; height: 30px; border: 1px solid rgba(0, 229, 255, 0.2); border-radius: 4px; background: transparent; color: #9bdcec; font-size: 23px; line-height: 1; cursor: pointer; }
.icon-btn:hover { color: #fff; background: rgba(0, 180, 255, 0.12); }
.config-content { flex: 1; overflow-y: auto; padding: 16px 22px 20px; }
.config-content section + section { margin-top: 20px; }
.section-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 9px; color: #b9e8f5; font-size: 13px; letter-spacing: 1px; }
.section-hint, .selected-count { color: #6e8da1; font-size: 10px; letter-spacing: 0; }
.selected-count { color: #00e5ff; text-shadow: 0 0 8px rgba(0, 229, 255, 0.7); }
.template-list { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 7px; }
.template-card { min-width: 0; padding: 9px 8px; border: 1px solid rgba(0, 180, 255, 0.14); border-radius: 5px; background: rgba(0, 180, 255, 0.04); color: #9fb8c7; text-align: left; cursor: pointer; }
.template-card:hover, .template-card.active { border-color: rgba(0, 229, 255, 0.56); background: rgba(0, 180, 255, 0.12); color: #e0f7ff; }
.template-card strong, .template-card span { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.template-card strong { color: #c6edf8; font-size: 12px; }
.template-card span { margin-top: 4px; color: #78909c; font-size: 9px; }
.chart-library { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px; }
.library-card { position: relative; min-width: 0; display: grid; grid-template-columns: 28px 1fr; grid-template-rows: auto auto auto; gap: 2px 6px; padding: 9px 9px 8px 7px; border: 1px solid rgba(0, 180, 255, 0.13); border-radius: 5px; background: rgba(0, 180, 255, 0.035); color: #a9c1d0; text-align: left; cursor: pointer; font: inherit; }
.library-card:hover { border-color: rgba(0, 229, 255, 0.42); background: rgba(0, 180, 255, 0.1); }
.library-card.selected { border-color: rgba(0, 229, 255, 0.82); background: linear-gradient(90deg, rgba(0, 229, 255, 0.18), rgba(0, 111, 205, 0.08)); box-shadow: inset 3px 0 0 #00e5ff, 0 0 16px rgba(0, 180, 255, 0.18); }
.library-check { grid-row: 1 / 4; align-self: center; width: 22px; height: 22px; border: 1px solid rgba(0, 229, 255, 0.3); border-radius: 50%; color: #00e5ff; text-align: center; line-height: 20px; font-size: 15px; }
.library-card.selected .library-check { background: rgba(0, 229, 255, 0.15); }
.library-title { color: #d6f4ff; font-size: 12px; font-weight: 600; }
.library-category { color: #00cfe9; font-size: 9px; }
.library-category small { color: #9bb1bf; font: inherit; }
.library-question { overflow: hidden; color: #9db7c6; font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.slot-preview { display: grid; grid-template-columns: minmax(0, 1fr) 72px minmax(0, 1fr); gap: 8px; align-items: stretch; padding: 10px; border: 1px solid rgba(0, 180, 255, 0.12); border-radius: 6px; background: rgba(0, 18, 44, 0.45); }
.slot-column { display: grid; gap: 6px; }
.slot-card { min-height: 45px; display: grid; grid-template-columns: 30px 1fr; column-gap: 5px; padding: 6px; border: 1px solid rgba(0, 180, 255, 0.16); border-radius: 4px; background: rgba(0, 180, 255, 0.07); cursor: grab; }
.slot-card:active { cursor: grabbing; }
.slot-card.dragging { opacity: 0.42; border-style: dashed; }
.slot-label { align-self: center; color: #5e8297; font-size: 9px; writing-mode: vertical-rl; }
.slot-card span:last-child { overflow: hidden; color: #c4e0ec; font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.slot-map { display: flex; flex-direction: column; align-items: center; justify-content: center; border: 1px dashed rgba(0, 229, 255, 0.25); border-radius: 50%; color: #00e5ff; font-size: 12px; }
.slot-map small { margin-top: 4px; color: #68869c; font-size: 9px; }
.config-footer { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 14px 22px 18px; border-top: 1px solid rgba(0, 180, 255, 0.14); }
.footer-actions { display: flex; gap: 8px; }
.reset-btn, .cancel-btn, .apply-btn { padding: 7px 15px; border-radius: 4px; font: inherit; font-size: 11px; cursor: pointer; }
.reset-btn, .cancel-btn { border: 1px solid rgba(0, 180, 255, 0.2); background: transparent; color: #8ca6ba; }
.reset-btn:hover, .cancel-btn:hover { color: #d0e8ff; border-color: rgba(0, 229, 255, 0.4); }
.apply-btn { border: 1px solid rgba(0, 229, 255, 0.5); background: rgba(0, 180, 255, 0.16); color: #c9f8ff; }
.apply-btn:hover:not(:disabled) { background: rgba(0, 229, 255, 0.24); }
.apply-btn:disabled { opacity: 0.35; cursor: not-allowed; }
@media (max-width: 520px) { .config-header { padding-inline: 16px; } .config-content, .config-footer { padding-inline: 16px; } .template-list { grid-template-columns: 1fr; } .chart-library { grid-template-columns: 1fr; } .slot-preview { grid-template-columns: 1fr 52px 1fr; gap: 5px; padding: 6px; } }
</style>
