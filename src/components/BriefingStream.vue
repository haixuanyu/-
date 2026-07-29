<template>
  <div class="briefing-stream">
    <div class="briefing-header">
      <span class="ai-badge">AI 数据简报</span>
      <span v-if="!finished" class="stream-status">生成中<span class="dot-pulse">...</span></span>
      <span v-else class="stream-status done">生成完毕</span>
    </div>
    <div class="briefing-body" ref="bodyRef">
      <div class="briefing-text" v-html="rendered"></div>
      <span v-if="!finished" class="cursor">|</span>
    </div>
  </div>
</template>

<script setup>
import { ref, watch, onUnmounted } from 'vue'

const props = defineProps({
  active: { type: Boolean, default: false },
})

const finished = ref(false)
const rendered = ref('')
const bodyRef = ref(null)

const FULL_TEXT = `## 一、总体态势

截至当前统计周期，全国物资调度系统运行平稳，关键物资库存覆盖率保持在安全阈值以上。能源板块布林带收窄，价格波动趋于稳定；农产品双轴数据显示大豆与玉米价格-产量剪刀差较上期收窄 3.2 个百分点，供应链压力有所缓解。

## 二、风险监测

日历热力图显示，本季度高风险天数占比 12%，主要集中在沿海台风多发区域。GIS 灾害打点中，地震与洪水事件较去年同期下降 8%，但滑坡事件在西南山区呈上升趋势，建议提前调配应急物资预置。

## 三、物资进口

桑基图数据显示，中国关键物资进口结构中，能源类（原油、天然气）占比 47%，矿产类（铁矿石、铜精矿）占比 28%，农产品类（大豆、玉米）占比 18%，其他品类 7%。大宗商品联动网络表明，原油-化工-塑料产业链关联度最高（关联系数 89%），其次为铁矿石-钢铁-建材（关联系数 76%）。

## 四、调度建议

1. 西南地区滑坡风险上升，建议向成都、昆明储备库增配帐篷及医疗物资各 500 吨。
2. 能源进口依存度仍处高位，建议关注中东航线稳定性，必要时启动战略石油储备释放预案。
3. 农产品方面，大豆进口集中度较高（巴西占比 62%），建议拓展阿根廷及非洲替代来源。
4. 系统运行指标正常，各仪表盘参数均在绿色区间，可维持当前调度节奏。`

const PARAGRAPH_DELAY = 180  // ms between paragraphs
const CHAR_INTERVAL = 38     // ms per character (simulates streaming)
const CHUNK_SIZE = 4         // chars per tick

function parseMarkdown(text) {
  return text
    .replace(/^## (.+)$/gm, '<h3 class="br-section">$1</h3>')
    .replace(/^(\d+)\.\s(.+)$/gm, '<div class="br-item"><span class="br-num">$1.</span> $2</div>')
    .replace(/\n\n/g, '</p><p>')
    .replace(/\n/g, '<br>')
}

let timer = null
let pos = 0

function stopStream() {
  clearTimeout(timer)
  timer = null
}

function startStream() {
  stopStream()
  pos = 0
  rendered.value = ''
  finished.value = false
  timer = setTimeout(typeNext, 300)
}

function typeNext() {
  if (pos >= FULL_TEXT.length) {
    finished.value = true
    return
  }

  const chunk = FULL_TEXT.slice(pos, pos + CHUNK_SIZE)
  pos += CHUNK_SIZE

  const nextDelay = FULL_TEXT.slice(pos - CHUNK_SIZE, pos).includes('\n\n')
    ? PARAGRAPH_DELAY
    : CHAR_INTERVAL

  rendered.value = parseMarkdown(FULL_TEXT.slice(0, pos))

  if (bodyRef.value) {
    bodyRef.value.scrollTop = bodyRef.value.scrollHeight
  }

  timer = setTimeout(typeNext, nextDelay)
}

watch(() => props.active, (val) => {
  if (val) startStream()
  else stopStream()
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
}

.ai-badge {
  font-size: 14px;
  font-weight: 700;
  color: #00e5ff;
  letter-spacing: 3px;
  text-shadow: 0 0 10px rgba(0, 229, 255, 0.4);
}

.stream-status {
  font-size: 11px;
  color: #ffab40;
  display: flex;
  align-items: center;
  gap: 2px;
}

.stream-status.done {
  color: #69f0ae;
}

.dot-pulse {
  animation: dotBlink 0.6s steps(1) infinite;
}

@keyframes dotBlink {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.2; }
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
