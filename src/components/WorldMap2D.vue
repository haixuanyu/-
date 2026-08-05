<template>
  <div class="panel map2d-panel">
    <div class="panel-title">物资态势地图</div>
    <div v-if="loading" class="loading-overlay">
      <span class="loading-spinner"></span>
    </div>
    <div ref="chartRef" class="chart-body"></div>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import earthFlyLine from 'earth-flyline'
import { feature } from 'topojson-client'
import { TOPO_URL, buildFlyLines } from '../constants/mapData.js'

const chartRef = ref(null)
const loading = ref(true)
let chart = null

const config = {
  R: 300,
  zoom: 2,
  enableZoom: false,
  earth: { color: '#0c1530' },
  bgStyle: { color: '#040D21', opacity: 0 },
  mapStyle: { areaColor: '#013e87', lineColor: '#516aaf' },
  spriteStyle: { show: false },
  pathStyle: { show: false },
  flyLineStyle: { color: '#02fff6' },
  roadStyle: {
    flyLineStyle: { color: '#02fff6' },
    pathStyle: { color: '#02fff6' },
  },
  scatterStyle: { color: '#02fff6', size: 4 },
  wallStyle: { color: '#02fff6', opacity: 0.5 },
}

function addFlyLines() {
  chart.setData('flyLine', buildFlyLines())
}

onMounted(async () => {
  try {
    const resp = await fetch(TOPO_URL)
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    const topo = await resp.json()
    const geo = feature(topo, topo.objects.countries)
    earthFlyLine.registerMap('world', geo)

    chart = earthFlyLine.init({
      dom: chartRef.value,
      map: 'world',
      autoRotate: false,
      mode: '2d',
      config,
    })
    addFlyLines()
    highlightChina()
  } catch (e) {
    console.error('2D地图初始化失败:', e)
  } finally {
    loading.value = false
  }
})

function highlightChina() {
  if (!chart?.scene) return
  chart.scene.traverse((obj) => {
    if (obj.name === 'China' && obj.material && obj.userData?.type === 'country') {
      obj.material.color?.set('#00e5ff')
      obj.material.opacity = 0.7
      obj.material.transparent = true
      obj.material.needsUpdate = true
    }
  })
}

onUnmounted(() => {
  chart?.destroy()
})
</script>

<style scoped>
.map2d-panel { width: 100%; height: 100%; position: relative; overflow: visible; }
.chart-body { width: 100%; height: 100%; }


</style>
