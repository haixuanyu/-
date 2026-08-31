import { onUnmounted, unref, watch } from 'vue'
import { loadDashboardCharts } from '../state/dashboardChartData.js'

function normalizedIds(value) {
  return Array.isArray(value)
    ? [...new Set(value.map(item => String(item).trim().toUpperCase()).filter(Boolean))].sort()
    : []
}

/**
 * Own the visible dashboard request at page level. Chart slots are renderers;
 * mounting six of them must not create six independent load/watch pipelines.
 */
export function useDashboardChartBatch(filters, idsSource, enabledSource = true, { debounceMs = 150 } = {}) {
  let debounceTimer = null
  let started = false

  const request = (refresh = false) => {
    if (!unref(enabledSource)) return Promise.resolve(null)
    const ids = normalizedIds(unref(idsSource))
    return loadDashboardCharts(filters, { ids, refresh })
  }

  const schedule = () => {
    if (!unref(enabledSource)) return
    if (!started) {
      started = true
      void request(false)
      return
    }
    if (debounceTimer !== null) clearTimeout(debounceTimer)
    debounceTimer = setTimeout(() => {
      debounceTimer = null
      void request(false)
    }, Math.max(0, Number(debounceMs) || 0))
  }

  watch(
    [
      () => filters.commodity,
      () => filters.time,
      () => filters.period,
      () => filters.scope,
      () => normalizedIds(unref(idsSource)).join(','),
      () => Boolean(unref(enabledSource)),
    ],
    () => {
      if (unref(enabledSource)) schedule()
      else if (debounceTimer !== null) {
        clearTimeout(debounceTimer)
        debounceTimer = null
      }
    },
    { immediate: true, flush: 'pre' },
  )

  onUnmounted(() => {
    if (debounceTimer !== null) clearTimeout(debounceTimer)
    debounceTimer = null
  })

  return {
    // A user-facing retry revalidates the current snapshot and can reuse the
    // client/server cache. Force rebuilding is kept as an explicit operation
    // for maintenance tooling instead of being the default button action.
    reloadDashboardCharts: () => {
      if (debounceTimer !== null) clearTimeout(debounceTimer)
      debounceTimer = null
      return request(false)
    },
    forceReloadDashboardCharts: () => {
      if (debounceTimer !== null) clearTimeout(debounceTimer)
      debounceTimer = null
      return request(true)
    },
  }
}
