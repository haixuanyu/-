import { onMounted, onUnmounted, ref, shallowRef } from 'vue'
import { echarts, ensureEchartsOption, getEchartsModuleRegistrationVersion } from './echarts.js'
import { cancelChartUpdates, enqueueChartUpdate } from './chartRenderQueue.js'

const HEAVY_SERIES_TYPES = new Set(['graph', 'gauge', 'heatmap', 'radar', 'sankey', 'treemap'])

function optionNeedsExclusiveFrame(option, options) {
  if (!options.notMerge) return false
  const series = Array.isArray(option?.series) ? option.series : option?.series ? [option.series] : []
  if (series.some(item => HEAVY_SERIES_TYPES.has(item?.type))) return true
  const grids = Array.isArray(option?.grid) ? option.grid : option?.grid ? [option.grid] : []
  return grids.length > 2
}

export function useChart(initOnMount = true) {
  const chartRef = ref(null)
  const chart = shallowRef(null)
  let resizeObserver = null
  let resizeFrame = null
  let optionSequence = 0
  let instanceModuleVersion = -1
  let unmounted = false
  const renderOwner = Symbol('echarts-render-owner')

  function isDisposed(instance) {
    return unmounted || !instance || (typeof instance.isDisposed === 'function' && instance.isDisposed())
  }

  function init() {
    if (unmounted || !chartRef.value) return null
    const instance = echarts.getInstanceByDom(chartRef.value) || echarts.init(chartRef.value, null, {
      renderer: 'canvas',
      // Dashboard cards are frequently moved between responsive grid slots.
      // A full canvas repaint is more reliable than dirty-rectangle reuse here.
      useDirtyRect: false,
    })
    chart.value = instance
    instanceModuleVersion = getEchartsModuleRegistrationVersion()
    return instance
  }

  function setOption(option, options = {}) {
    const sequence = ++optionSequence
    return ensureEchartsOption(option)
      .catch(() => undefined)
      .then(() => {
        if (unmounted || sequence !== optionSequence) return null
        const normalizedOptions = typeof options === 'boolean'
          ? { notMerge: options }
          : options
        return enqueueChartUpdate(renderOwner, () => {
          if (unmounted || sequence !== optionSequence) return null
          // Optional legacy modules may still be registered after mount.
          if (chart.value && instanceModuleVersion !== getEchartsModuleRegistrationVersion()) {
            if (!isDisposed(chart.value)) chart.value.dispose()
            chart.value = null
          }
          const instance = chart.value || init()
          if (isDisposed(instance)) return null
          if (normalizedOptions.lazyUpdate && typeof requestAnimationFrame === 'function') {
            return new Promise((resolve) => {
              let settled = false
              const finish = () => {
                if (settled) return
                settled = true
                resolve(!isDisposed(instance) && sequence === optionSequence ? instance : null)
              }
              if (isDisposed(instance)) {
                resolve(null)
                return
              }
              // ECharts' rendered event can wait for an old animation even
              // when this option has animation disabled. That would block the
              // shared RAF queue behind one chart. lazyUpdate already queues
              // ECharts' own paint; resolving on the next frame keeps the
              // dashboard scheduler moving while preserving the update.
              instance.setOption({ aria: { enabled: true }, ...option }, normalizedOptions)
              requestAnimationFrame(() => {
                requestAnimationFrame(finish)
              })
            })
          }
          instance.setOption({ aria: { enabled: true }, ...option }, normalizedOptions)
          return instance
        }, { heavy: optionNeedsExclusiveFrame(option, normalizedOptions) })
      })
  }

  function resize() {
    if (!isDisposed(chart.value)) chart.value.resize()
  }

  onMounted(() => {
    unmounted = false
    if (initOnMount) init()
    if (chartRef.value && typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => {
        if (resizeFrame) cancelAnimationFrame(resizeFrame)
        resizeFrame = requestAnimationFrame(resize)
      })
      resizeObserver.observe(chartRef.value)
    }
  })

  onUnmounted(() => {
    optionSequence += 1
    cancelChartUpdates(renderOwner)
    resizeObserver?.disconnect()
    if (resizeFrame) cancelAnimationFrame(resizeFrame)
    if (!isDisposed(chart.value)) chart.value.dispose()
    // Flip this after the synchronous dispose.  isDisposed() also treats an
    // unmounted hook as invalid, so setting it first would skip cleanup and
    // leave the canvas instance alive.
    unmounted = true
    chart.value = null
    instanceModuleVersion = -1
  })

  return { chartRef, chart, init, setOption, resize }
}
