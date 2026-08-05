<template>
  <div class="panel gis-panel">
    <div class="panel-title">GIS 灾害-物资打点分布</div>
    <div ref="chartRef" class="chart-body"></div>
  </div>
</template>

<script setup>
import { onMounted } from 'vue'
import * as echarts from 'echarts'
import { disasterEvents, supplyPoints } from '../mock/disaster.js'
import chinaGeo from '../mock/china.json'
import { useChart } from '../utils/useChart.js'
import { DISASTER_COLORS, disasterTooltipHTML, supplyTooltipHTML } from '../constants/mapData.js'


const { chartRef, setOption } = useChart()

function buildOption(geo) {
  echarts.registerMap('china', geo)
  return {
    tooltip: {
      trigger: 'item',
      backgroundColor: 'rgba(6,12,36,0.85)',
      borderColor: 'rgba(0,180,255,0.4)',
      textStyle: { color: '#e0f0ff', fontSize: 12 },
      formatter: (p) => {
        const d = p.data
        if (p.seriesName === '灾害事件') return disasterTooltipHTML(d)
        if (p.seriesName === '物资储备库') return supplyTooltipHTML(d)
        return p.name
      },
    },
    geo: {
      map: 'china',
      roam: true,
      zoom: 1.1,
      center: [104.5, 36],
      itemStyle: {
        areaColor: 'rgba(10,30,60,0.85)',
        borderColor: 'rgba(0,180,255,0.4)',
        borderWidth: 0.8,
      },
      emphasis: {
        itemStyle: {
          areaColor: 'rgba(20,60,100,0.7)',
          borderColor: '#00e5ff',
          borderWidth: 1.5,
        },
      },
    },
    series: [
      {
        name: '灾害事件',
        type: 'scatter',
        coordinateSystem: 'geo',
        data: disasterEvents.map(d => ({
          name: d.name,
          value: d.value,
          type: d.type,
          level: d.level,
          time: d.time,
        })),
        symbolSize: (val) => Math.sqrt(val[2]) * 6,
        itemStyle: {
          borderColor: '#fff',
          borderWidth: 1,
          shadowBlur: 10,
          shadowColor: 'rgba(255,0,0,0.5)',
        },
        label: {
          show: true,
          formatter: '{b}',
          position: 'right',
          color: '#c0d0e0',
          fontSize: 10,
        },
        encode: { tooltip: [1, 2, 3] },
      },
      {
        name: '物资储备库',
        type: 'scatter',
        coordinateSystem: 'geo',
        data: supplyPoints.map(d => ({
          name: d.name,
          value: d.value,
          category: d.category,
          status: d.status,
        })),
        symbolSize: (val) => Math.sqrt(val[2]) / 5,
        symbol: 'pin',
        itemStyle: {
          color: '#00e676',
          borderColor: '#fff',
          borderWidth: 1,
          shadowBlur: 8,
          shadowColor: 'rgba(0,230,118,0.5)',
        },
        label: {
          show: true,
          formatter: '{b}',
          position: 'bottom',
          color: '#69f0ae',
          fontSize: 10,
        },
      },
    ],
  }
}

onMounted(() => {
  setOption(buildOption(chinaGeo))
})
</script>

<style scoped>
.gis-panel { grid-area: gis; width: 100%; height: 100%; display: flex; flex-direction: column; }
.chart-body { width: 100%; flex: 1; min-height: 0; }
</style>
