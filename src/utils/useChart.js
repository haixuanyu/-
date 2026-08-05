import { onMounted, onUnmounted, ref, shallowRef } from 'vue'
import * as echarts from 'echarts'

export function useChart(initOnMount = true) {
  const chartRef = ref(null)
  const chart = shallowRef(null)
  let resizeHandler = null

  function init() {
    if (!chartRef.value) return null
    const instance = echarts.init(chartRef.value)
    chart.value = instance
    return instance
  }

  function setOption(option, notMerge) {
    chart.value?.setOption(option, notMerge)
  }

  function resize() {
    chart.value?.resize()
  }

  onMounted(() => {
    if (initOnMount) init()
    resizeHandler = () => resize()
    window.addEventListener('resize', resizeHandler)
  })

  onUnmounted(() => {
    window.removeEventListener('resize', resizeHandler)
    chart.value?.dispose()
    chart.value = null
  })

  return { chartRef, chart, init, setOption, resize }
}
