<template>
  <div class="panel dash-panel">
    <div class="panel-title">综合仪表盘</div>
    <div class="dash-grid">
      <!-- 指标卡片 -->
      <div class="stat-cards">
        <div v-for="(card, idx) in statCards" :key="card.label" class="stat-card">
          <div class="stat-label">{{ card.label }}</div>
          <div class="stat-value">{{ animatedValues[idx] }}</div>
          <div
            class="stat-trend"
            :class="{
              'trend-up': card.trendUp === true,
              'trend-down': card.trendUp === false,
            }"
          >
            {{ card.trend }}
          </div>
        </div>
      </div>
      <!-- 仪表盘 -->
      <div class="gauges">
        <GaugeChart v-for="g in gaugeMetrics" :key="g.name" :metric="g" />
      </div>
      <!-- 物资柱状图 -->
      <div ref="barRef" class="bar-chart"></div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import * as echarts from 'echarts'
import { gaugeMetrics, statCards, barData } from '../mock/dashboard.js'
import GaugeChart from './GaugeChart.vue'
import { useChart } from '../utils/useChart.js'

const { chartRef: barRef, setOption: setBarOption } = useChart()

// Count-up animation
const animatedValues = ref(statCards.map(() => '0'))

function parseNum(str) {
  return parseFloat(String(str).replace(/,/g, '')) || 0
}

function formatNum(num, template) {
  if (String(template).includes(',')) {
    return num.toLocaleString('en-US')
  }
  return String(Math.round(num))
}

let countUpAnimIds = []

function startCountUp() {
  countUpAnimIds.forEach(id => cancelAnimationFrame(id))
  countUpAnimIds = []

  statCards.forEach((card, idx) => {
    const target = parseNum(card.value)
    const start = performance.now()
    const duration = 1200

    function easeOutCubic(t) {
      return 1 - Math.pow(1 - t, 3)
    }

    function tick(now) {
      const elapsed = now - start
      const progress = Math.min(elapsed / duration, 1)
      const current = Math.round(target * easeOutCubic(progress))
      animatedValues.value[idx] = formatNum(current, card.value)
      if (progress < 1) {
        countUpAnimIds.push(requestAnimationFrame(tick))
      }
    }

    countUpAnimIds.push(requestAnimationFrame(tick))
  })
}

function buildBarOption() {
  return {
    tooltip: {
      trigger: 'axis',
      backgroundColor: 'rgba(6,12,36,0.85)',
      borderColor: 'rgba(0,180,255,0.4)',
      textStyle: { color: '#e0f0ff', fontSize: 11 },
    },
    legend: {
      data: ['库存', '已调拨'],
      bottom: 0,
      textStyle: { color: '#a0b8cc', fontSize: 10 },
      itemWidth: 12,
      itemHeight: 7,
    },
    grid: { top: 8, right: 16, bottom: 28, left: 40 },
    xAxis: {
      type: 'category',
      data: barData.categories,
      axisLabel: { color: '#a0b8cc', fontSize: 10, rotate: 30, fontWeight: 'bold' },
      axisLine: { lineStyle: { color: 'rgba(255,255,255,0.1)' } },
    },
    yAxis: {
      type: 'value',
      name: '吨',
      nameTextStyle: { color: '#a0b8cc', fontSize: 10, fontWeight: 'bold' },
      splitLine: { lineStyle: { color: 'rgba(255,255,255,0.05)' } },
      axisLabel: { color: '#a0b8cc', fontSize: 10, fontWeight: 'bold' },
    },
    series: [
      {
        name: '库存',
        type: 'bar',
        data: barData.stock,
        barWidth: 10,
        itemStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: '#448aff' },
            { offset: 1, color: 'rgba(68,138,255,0.2)' },
          ]),
          borderRadius: [2, 2, 0, 0],
        },
      },
      {
        name: '已调拨',
        type: 'bar',
        data: barData.allocated,
        barWidth: 10,
        itemStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: '#ffab40' },
            { offset: 1, color: 'rgba(255,171,64,0.2)' },
          ]),
          borderRadius: [2, 2, 0, 0],
        },
      },
    ],
  }
}

onMounted(() => {
  startCountUp()
  setBarOption(buildBarOption())
})

onUnmounted(() => {
  countUpAnimIds.forEach(id => cancelAnimationFrame(id))
})
</script>

<style scoped>
.dash-panel { grid-area: dash; width: 100%; height: 100%; display: flex; flex-direction: column; }
.dash-grid {
  flex: 1;
  display: grid;
  grid-template-columns: 1fr 1fr;
  grid-template-rows: auto 1fr;
  gap: 4px;
  padding: 4px 8px 6px;
  overflow: hidden;
}
.stat-cards {
  grid-column: 1 / -1;
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
}
.stat-card {
  background: rgba(0,180,255,0.05);
  border: 1px solid rgba(0,180,255,0.1);
  border-radius: 3px;
  padding: 6px 10px;
  transition: all 0.25s ease;
  cursor: default;
}
.stat-card:hover {
  border-color: rgba(0,180,255,0.3);
  background: rgba(0,180,255,0.1);
  box-shadow: 0 0 12px rgba(0,180,255,0.08);
  transform: translateY(-1px);
}
.stat-label { font-size: 11px; color: #90a4ae; letter-spacing: 1px; margin-bottom: 2px; }
.stat-value { font-size: 22px; font-weight: 700; color: #e0f0ff; line-height: 1.2; }
.stat-trend { font-size: 11px; margin-top: 1px; }
.trend-up { color: #ff5252; }
.trend-down { color: #00e676; }
.gauges {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 4px;
}
.gauge-item { width: 100%; height: 100%; min-height: 100px; }
.bar-chart { width: 100%; height: 100%; min-height: 100px; }</style>
