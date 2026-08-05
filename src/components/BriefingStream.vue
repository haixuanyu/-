<template>
  <div class="briefing-stream">
    <div class="briefing-header">
      <span class="ai-badge">AI 数据简报</span>
      <div class="header-right">
        <select v-model="activeCategory" class="cat-select" @change="restart">
          <option value="">综合态势</option>
          <option value="crude_oil">原油价格</option>
          <option value="food_price_index">食品价格</option>
          <option value="surface_weather">地表天气</option>
        </select>
        <span v-if="loading" class="stream-status">生成中<span class="dot-pulse">...</span></span>
        <span v-else-if="error" class="stream-status error">{{ error }}</span>
        <span v-else-if="finished" class="stream-status done">生成完毕</span>
        <button v-if="!loading" class="refresh-btn" @click="restart" title="重新生成">&#x21bb;</button>
      </div>
    </div>
    <div class="briefing-body" ref="bodyRef">
      <div v-if="!started && !loading" class="placeholder">
        选择一个物资品类，点击刷新生成 AI 简报
      </div>
      <div class="briefing-text" v-html="rendered"></div>
      <span v-if="loading" class="cursor">|</span>
    </div>
  </div>
</template>

<script setup>
import { ref, watch, onUnmounted, nextTick } from 'vue'

const props = defineProps({
  active: { type: Boolean, default: false },
})

const activeCategory = ref('')
const loading = ref(false)
const finished = ref(false)
const started = ref(false)
const error = ref('')
const rendered = ref('')
const bodyRef = ref(null)

let eventSource = null
const API_BASE = '/api/briefing'

const SECTION_LABELS = {
  title: '',
  summary: '一、总体态势',
  key_findings: '二、关键发现',
  risks: '三、风险监测',
  suggestions: '四、调度建议',
}

function parseSections(texts) {
  return texts
    .replace(/^## (.+)$/gm, '<h3 class="br-section">$1</h3>')
    .replace(/^(\d+)\.\s(.+)$/gm, '<div class="br-item"><span class="br-num">$1.</span> $2</div>')
    .replace(/\n\n/g, '</p><p>')
    .replace(/\n/g, '<br>')
}

function scrollToBottom() {
  nextTick(() => {
    if (bodyRef.value) {
      bodyRef.value.scrollTop = bodyRef.value.scrollHeight
    }
  })
}

function connectSSE() {
  stopStream()
  started.value = true
  loading.value = true
  finished.value = false

  const params = new URLSearchParams()
  params.set('query', activeCategory.value
    ? `分析 ${activeCategory.value} 最近态势，生成简报`
    : '分析当前物资态势，生成综合简报')
  if (activeCategory.value) params.set('categories', activeCategory.value)

  eventSource = new EventSource(`${API_BASE}/stream?${params.toString()}`)

  const sectionContents = {}
  let currentSection = ''

  eventSource.addEventListener('start', (e) => {
    const data = JSON.parse(e.data)
    rendered.value = `<h2 class="br-title">${data.title}</h2>`
    scrollToBottom()
  })

  eventSource.addEventListener('chunk', (e) => {
    const { field, text } = JSON.parse(e.data)
    if (field !== currentSection) {
      if (currentSection && SECTION_LABELS[currentSection]) {
        sectionContents[currentSection] = (sectionContents[currentSection] || '') + '\n'
      }
      currentSection = field
    }
    sectionContents[field] = (sectionContents[field] || '') + text

    let html = rendered.value.match(/<h2 class="br-title">.*?<\/h2>/)?.[0] || ''
    for (const [field, label] of Object.entries(SECTION_LABELS)) {
      if (sectionContents[field]) {
        if (label) html += `<h3 class="br-section">${label}</h3>`
        html += `<p>${parseSections(sectionContents[field])}</p>`
      }
    }
    rendered.value = html
    scrollToBottom()
  })

  eventSource.addEventListener('field_done', () => {
    // section complete
  })

  eventSource.addEventListener('done', () => {
    loading.value = false
    finished.value = true
    eventSource.close()
  })

  eventSource.onerror = () => {
    loading.value = false
    error.value = '连接中断，请刷新重试'
    eventSource?.close()
  }
}

function stopStream() {
  if (eventSource) {
    eventSource.close()
    eventSource = null
  }
}

function restart() {
  stopStream()
  rendered.value = ''
  started.value = false
  finished.value = false
  error.value = ''
  loading.value = false
  nextTick(() => connectSSE())
}

watch(() => props.active, (val) => {
  if (val && !started.value) connectSSE()
  else if (!val) stopStream()
}, { immediate: true })

onUnmounted(() => {
  stopStream()
})
</script>

<style scoped>
.briefing-stream {
  height: 100%;
  display: flex;
  flex-direction: column;
  background: rgba(6, 12, 36, 0.3);
  border-radius: 6px;
  border: 1px solid rgba(0, 180, 255, 0.12);
  overflow: visible;
  position: relative;
}

.briefing-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 18px;
  border-bottom: 1px solid rgba(0, 180, 255, 0.1);
  flex-shrink: 0;
  gap: 12px;
}

.ai-badge {
  font-size: 14px;
  font-weight: 700;
  color: #00e5ff;
  letter-spacing: 3px;
  text-shadow: 0 0 10px rgba(0, 229, 255, 0.4);
  white-space: nowrap;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.cat-select {
  background: rgba(6, 12, 36, 0.6);
  border: 1px solid rgba(0, 180, 255, 0.2);
  color: #b0bec5;
  font-size: 11px;
  padding: 3px 8px;
  border-radius: 3px;
  cursor: pointer;
  font-family: inherit;
  outline: none;
}
.cat-select:focus {
  border-color: rgba(0, 229, 255, 0.4);
}
.cat-select option {
  background: #0a1628;
  color: #b0bec5;
}

.stream-status {
  font-size: 11px;
  color: #ffab40;
  display: flex;
  align-items: center;
  gap: 2px;
  white-space: nowrap;
}

.stream-status.done { color: #69f0ae; }
.stream-status.error { color: #ff5252; }

.dot-pulse {
  animation: dotBlink 0.6s steps(1) infinite;
}

@keyframes dotBlink {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.2; }
}

.refresh-btn {
  background: none;
  border: 1px solid rgba(0, 180, 255, 0.15);
  color: #00e5ff;
  font-size: 16px;
  cursor: pointer;
  padding: 2px 8px;
  border-radius: 3px;
  transition: all 0.2s;
  line-height: 1;
}
.refresh-btn:hover {
  background: rgba(0, 180, 255, 0.1);
  border-color: rgba(0, 229, 255, 0.4);
}

.briefing-body {
  flex: 1;
  overflow-y: auto;
  padding: 18px 22px;
  line-height: 1.9;
  font-size: 13px;
  color: #b0bec5;
  letter-spacing: 0.5px;
}

.placeholder {
  color: #546e7a;
  text-align: center;
  padding-top: 40px;
  font-size: 13px;
  letter-spacing: 1px;
}

.briefing-text :deep(h2.br-title) {
  font-size: 18px;
  font-weight: 700;
  color: #e0f0ff;
  margin: 0 0 16px;
  letter-spacing: 2px;
  text-align: center;
  text-shadow: 0 0 12px rgba(0, 229, 255, 0.3);
}

.briefing-text :deep(p) {
  margin: 0 0 14px;
  text-indent: 2em;
}

.briefing-text :deep(h3.br-section) {
  font-size: 15px;
  font-weight: 700;
  color: #00e5ff;
  margin: 20px 0 10px;
  letter-spacing: 2px;
  text-indent: 0;
  padding-bottom: 6px;
  border-bottom: 1px solid rgba(0, 180, 255, 0.1);
}

.briefing-text :deep(h3.br-section:first-child) {
  margin-top: 0;
}

.briefing-text :deep(.br-item) {
  margin: 6px 0 6px 1em;
  line-height: 1.8;
}

.briefing-text :deep(.br-num) {
  color: #ffab40;
  font-weight: 700;
  margin-right: 4px;
}

.cursor {
  display: inline;
  color: #00e5ff;
  font-weight: 300;
  animation: blink 0.8s step-end infinite;
}

@keyframes blink {
  0%, 100% { opacity: 1; }
  50% { opacity: 0; }
}
</style>
