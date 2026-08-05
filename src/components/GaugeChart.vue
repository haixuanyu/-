<template>
  <div ref="chartRef" class="gauge-item"></div>
</template>

<script setup>
import { onMounted } from 'vue'
import { useChart } from '../utils/useChart.js'

const props = defineProps({
  metric: { type: Object, required: true },
})

const { chartRef, setOption } = useChart()

function buildOption(metric) {
  const val = metric.inverse ? metric.max - metric.value : metric.value
  return {
    series: [
      {
        type: 'gauge',
        startAngle: 210,
        endAngle: -30,
        min: metric.min,
        max: metric.max,
        center: ['50%', '50%'],
        radius: '65%',
        axisLine: {
          lineStyle: {
            width: 6,
            color: [
              [0.3, '#ff5252'],
              [0.7, '#ffab40'],
              [1, '#00e676'],
            ],
          },
        },
        pointer: {
          length: '55%',
          width: 3,
          itemStyle: { color: metric.color },
        },
        axisTick: { show: false },
        splitLine: { show: false },
        axisLabel: {
          color: '#a0b8cc',
          fontSize: 10,
          fontWeight: 'bold',
          distance: 16,
          formatter: (v) => (metric.inverse ? metric.max - v : v),
        },
        detail: {
          valueAnimation: true,
          formatter: '{value}' + metric.unit,
          color: '#e0f0ff',
          fontSize: 14,
          fontWeight: 'bold',
          offsetCenter: [0, '70%'],
        },
        title: {
          color: '#a0b8cc',
          fontSize: 11,
          fontWeight: 'bold',
          offsetCenter: [0, '115%'],
        },
        data: [{ value: val, name: metric.name }],
      },
    ],
  }
}

onMounted(() => {
  setOption(buildOption(props.metric))
})
</script>

<style scoped>
.gauge-item { width: 100%; height: 100%; min-height: 100px; }
</style>
