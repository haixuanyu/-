import { markRaw, shallowReactive } from 'vue'
import { dashboardRequestKey, fetchDashboardCharts, fetchDashboardChartTrace } from '../api/dashboardApi.js'
import { beginDashboardBatchAudit, markDashboardDataReady } from '../utils/dashboardPerformance.js'
import { normalizeDashboardPayload } from '../utils/chartDataValidation.js'

export const dashboardChartState = shallowReactive({
  key: '',
  data: null,
  loading: false,
  refreshing: false,
  error: null,
  errorDetail: null,
  cache: null,
  requestedIds: [],
  chartRevisions: Object.freeze({}),
  version: 0,
})

const payloadCache = new Map()
const inFlightRequests = new Map()
const traceCache = new Map()
const inFlightTraces = new Map()
const MAX_MEMORY_ENTRIES = 48
const MAX_PERSISTENT_ENTRIES = 12
const MAX_PERSISTENT_BYTES = 4 * 1024 * 1024
const CLIENT_CACHE_TTL_MS = 5 * 60 * 1000
// Keep a fresh snapshot immediately available, but periodically revalidate it
// in the background so revisiting a filter never waits for the network.
const CLIENT_REVALIDATE_AFTER_MS = 30 * 1000
const CLIENT_REVALIDATE_COOLDOWN_MS = 10 * 1000
const PERSISTENT_CACHE_MAX_AGE_MS = 24 * 60 * 60 * 1000
// C18's pressure payload changed units and scoring semantics.  Use a new
// persistent-cache namespace so an older ratio-based snapshot cannot be
// rendered as the current percentage-based payload after an upgrade.
const CACHE_DB_NAME = 'wuziditu-dashboard-cache-v4'
const CACHE_STORE_NAME = 'payloads'
let requestSequence = 0
let activeRequestKey = ''
let activeController = null
let persistentWriteHandle = null
let persistentDbPromise = null
const pendingPersistentWrites = new Map()

const scheduledPrefetches = new Map()
const prefetchQueue = []
let prefetchRunning = false

function normalizeIds(ids = []) {
  return Array.isArray(ids)
    ? [...new Set(ids.map(item => String(item).trim().toUpperCase()).filter(Boolean))].sort()
    : []
}

function cacheEntryIsFresh(entry) {
  return Boolean(entry && Number.isFinite(Number(entry.storedAt))
    && Date.now() - Number(entry.storedAt) < CLIENT_CACHE_TTL_MS)
}

function touchPayload(key, entry) {
  payloadCache.delete(key)
  payloadCache.set(key, entry)
  while (payloadCache.size > MAX_MEMORY_ENTRIES) {
    payloadCache.delete(payloadCache.keys().next().value)
  }
}

function openPersistentCache() {
  if (persistentDbPromise) return persistentDbPromise
  if (typeof indexedDB === 'undefined') return Promise.resolve(null)
  persistentDbPromise = new Promise((resolve) => {
    let request
    try {
      request = indexedDB.open(CACHE_DB_NAME, 1)
    } catch {
      resolve(null)
      return
    }
    request.onupgradeneeded = () => {
      const db = request.result
      if (!db.objectStoreNames.contains(CACHE_STORE_NAME)) {
        db.createObjectStore(CACHE_STORE_NAME, { keyPath: 'key' })
      }
    }
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => resolve(null)
    request.onblocked = () => resolve(null)
  })
  return persistentDbPromise
}

function transactPersistentCache(mode, action) {
  return openPersistentCache().then(db => new Promise((resolve) => {
    if (!db) {
      resolve(null)
      return
    }
    try {
      const transaction = db.transaction(CACHE_STORE_NAME, mode)
      const store = transaction.objectStore(CACHE_STORE_NAME)
      const result = action(store, transaction)
      transaction.oncomplete = () => resolve(result ?? true)
      transaction.onerror = () => resolve(null)
      transaction.onabort = () => resolve(null)
    } catch {
      resolve(null)
    }
  }))
}

async function hydratePersistentCache() {
  const db = await openPersistentCache()
  if (!db) return
  let records = []
  try {
    records = await new Promise((resolve) => {
      const transaction = db.transaction(CACHE_STORE_NAME, 'readonly')
      const request = transaction.objectStore(CACHE_STORE_NAME).getAll()
      request.onsuccess = () => resolve(request.result || [])
      request.onerror = () => resolve([])
    })
  } catch {
    return
  }
  const now = Date.now()
  records
    .filter(record => record?.payload && Number.isFinite(Number(record.storedAt))
      && now - Number(record.storedAt) <= PERSISTENT_CACHE_MAX_AGE_MS)
    .sort((left, right) => Number(left.storedAt) - Number(right.storedAt))
    .forEach(record => touchPayload(record.key, {
      payload: markRaw(record.payload),
      storedAt: Number(record.storedAt),
      lastValidatedAt: Number(record.lastValidatedAt || record.storedAt),
      lastRevalidateAt: Number(record.lastRevalidateAt || 0),
      etag: String(record.etag || ''),
    }))
}

function encodedSize(value) {
  try {
    const serialized = JSON.stringify(value)
    return typeof TextEncoder !== 'undefined' ? new TextEncoder().encode(serialized).byteLength : serialized.length * 2
  } catch {
    return Number.POSITIVE_INFINITY
  }
}

async function flushPersistentWrites() {
  persistentWriteHandle = null
  if (!pendingPersistentWrites.size) return
  const writes = [...pendingPersistentWrites.entries()]
  pendingPersistentWrites.clear()
  await transactPersistentCache('readwrite', (store) => {
    writes.forEach(([key, entry]) => {
      const size = encodedSize(entry.payload)
      if (Number.isFinite(size) && size <= MAX_PERSISTENT_BYTES) {
        store.put({
          key,
          payload: entry.payload,
          storedAt: entry.storedAt,
          lastValidatedAt: entry.lastValidatedAt,
          lastRevalidateAt: entry.lastRevalidateAt,
          etag: entry.etag,
          size,
        })
      }
    })
  })

  const db = await openPersistentCache()
  if (!db) return
  let records = []
  try {
    records = await new Promise((resolve) => {
      const transaction = db.transaction(CACHE_STORE_NAME, 'readonly')
      const request = transaction.objectStore(CACHE_STORE_NAME).getAll()
      request.onsuccess = () => resolve(request.result || [])
      request.onerror = () => resolve([])
    })
  } catch {
    return
  }
  records.sort((left, right) => Number(right.storedAt) - Number(left.storedAt))
  let totalBytes = 0
  const deleteKeys = []
  records.forEach((record, index) => {
    totalBytes += Number(record.size) || encodedSize(record.payload)
    if (index >= MAX_PERSISTENT_ENTRIES || totalBytes > MAX_PERSISTENT_BYTES) deleteKeys.push(record.key)
  })
  if (deleteKeys.length) {
    await transactPersistentCache('readwrite', store => deleteKeys.forEach(key => store.delete(key)))
  }
}

function schedulePersistentWrite(key, entry) {
  if (typeof indexedDB === 'undefined') return
  pendingPersistentWrites.set(key, entry)
  if (persistentWriteHandle !== null) return
  const run = () => { void flushPersistentWrites() }
  if (typeof window !== 'undefined' && typeof window.requestIdleCallback === 'function') {
    persistentWriteHandle = window.requestIdleCallback(run, { timeout: 1200 })
  } else if (typeof window !== 'undefined') {
    persistentWriteHandle = window.setTimeout(run, 120)
  }
}

function savePayload(key, payload, { etag = '' } = {}) {
  const normalized = normalizeDashboardPayload(payload).payload
  const previous = payloadCache.get(key)
  const now = Date.now()
  const entry = {
    payload: markRaw(normalized),
    storedAt: now,
    lastValidatedAt: now,
    lastRevalidateAt: previous?.lastRevalidateAt || 0,
    etag: String(etag || previous?.etag || ''),
  }
  touchPayload(key, entry)
  schedulePersistentWrite(key, entry)
  return entry
}

function markPayloadNotModified(key, entry, etag = '') {
  if (!entry) return null
  const now = Date.now()
  entry.storedAt = now
  entry.lastValidatedAt = now
  entry.lastRevalidateAt = now
  if (etag) entry.etag = String(etag)
  touchPayload(key, entry)
  schedulePersistentWrite(key, entry)
  return entry
}

function cacheNeedsRevalidation(entry) {
  if (!cacheEntryIsFresh(entry)) return false
  const now = Date.now()
  const lastValidatedAt = Number(entry.lastValidatedAt || entry.storedAt || 0)
  const lastRevalidateAt = Number(entry.lastRevalidateAt || 0)
  return now - lastValidatedAt >= CLIENT_REVALIDATE_AFTER_MS
    && now - lastRevalidateAt >= CLIENT_REVALIDATE_COOLDOWN_MS
}

function chartRevisionMap(payload, key, fallbackVersion) {
  return Object.freeze(Object.fromEntries(Object.entries(payload?.charts || {}).map(([chartId, chart]) => [
    chartId,
    chart?.revision || `${key}:${fallbackVersion}:${chartId}`,
  ])))
}

function abortActiveRequest(nextKey, { force = false } = {}) {
  if (activeController && (force || activeRequestKey !== nextKey)) activeController.abort()
  requestSequence += 1
  activeRequestKey = nextKey
  activeController = null
}

function cancelLowPriorityRequests(activeKey = '') {
  // A browser abort cannot stop a Python thread that is already inside the
  // synchronous database builder, but it does prevent its result from being
  // committed and releases the browser-side connection immediately. Keep an
  // in-flight request for the exact active key so a prefetched snapshot can
  // still be promoted without a duplicate fetch.
  inFlightRequests.forEach((entry, key) => {
    if (entry.prefetch && key !== activeKey) {
      entry.controller.abort()
      if (inFlightRequests.get(key) === entry) inFlightRequests.delete(key)
    }
  })
}

function applyPayloadSnapshot(key, requestedIds, payload) {
  const normalizedPayload = normalizeDashboardPayload(payload).payload
  const nextVersion = dashboardChartState.version + 1
  dashboardChartState.key = key
  dashboardChartState.data = markRaw(normalizedPayload)
  dashboardChartState.cache = normalizedPayload?.cache || null
  dashboardChartState.requestedIds = requestedIds
  dashboardChartState.chartRevisions = chartRevisionMap(normalizedPayload, key, nextVersion)
  dashboardChartState.error = null
  dashboardChartState.errorDetail = null
  // A payload is renderable as soon as it is committed.  Clearing this here
  // prevents a fast response from leaving the loading label visible until a
  // later Vue flush, and also makes cache-only snapshots deterministic.
  dashboardChartState.loading = false
  dashboardChartState.version = nextVersion
  markDashboardDataReady(key)
}

function beginPayloadTransition(key, requestedIds) {
  dashboardChartState.key = key
  dashboardChartState.data = null
  dashboardChartState.cache = null
  dashboardChartState.requestedIds = requestedIds
  dashboardChartState.chartRevisions = Object.freeze({})
  dashboardChartState.error = null
  dashboardChartState.errorDetail = null
  dashboardChartState.loading = true
  dashboardChartState.refreshing = true
  dashboardChartState.version += 1
}

function createRequest(key, filters, requestedIds, { refresh = false, prefetch = false } = {}) {
  if (!refresh) {
    const existing = inFlightRequests.get(key)
    if (existing) return existing
  }
  const controller = new AbortController()
  const cached = payloadCache.get(key)
  const entry = { key, controller, promise: null, prefetch, error: null }
  entry.promise = fetchDashboardCharts(filters, {
    refresh,
    ids: requestedIds,
    trace: 'summary',
    signal: controller.signal,
    auditKey: key,
    etag: cached?.etag || '',
  })
    .then((result) => {
      // Keep the structured terminal state next to the shared promise. The
      // public state continues to expose the legacy human-readable message,
      // while diagnostics and callers can distinguish cancellation, timeout,
      // HTTP and parse failures.
      entry.error = result?.error || null
      if (result?.notModified) {
        return markPayloadNotModified(key, payloadCache.get(key), result.etag)?.payload || null
      }
      const payload = result?.payload || null
      if (payload) return savePayload(key, payload, { etag: result.etag }).payload
      return null
    })
    .catch((error) => {
      entry.error = error?.type ? error : { type: 'offline', message: '网络不可用', status: null }
      return null
    })
    .finally(() => {
      if (inFlightRequests.get(key) === entry) inFlightRequests.delete(key)
    })
  inFlightRequests.set(key, entry)
  return entry
}

function revalidateCachedPayload(key, filters, requestedIds, cached) {
  if (!cached || !cacheNeedsRevalidation(cached) || inFlightRequests.has(key)) return
  cached.lastRevalidateAt = Date.now()
  touchPayload(key, cached)
  const entry = createRequest(key, filters, requestedIds, { prefetch: true })
  const isActiveSnapshot = dashboardChartState.key === key
  if (isActiveSnapshot) dashboardChartState.refreshing = true
  void entry.promise.then((payload) => {
    if (payload && dashboardChartState.key === key) applyPayloadSnapshot(key, requestedIds, payload)
    if (dashboardChartState.key === key) dashboardChartState.refreshing = false
  })
}

function applyRequestResult(key, requestedIds, entry, sequence) {
  if (entry.activeSequence === sequence && entry.activePromise) return entry.activePromise
  entry.activeSequence = sequence
  entry.activePromise = entry.promise.then((payload) => {
    if (sequence !== requestSequence || activeRequestKey !== key) return payload
    if (payload) {
      applyPayloadSnapshot(key, requestedIds, payload)
    } else {
      const detail = entry.error || { type: 'offline', message: '网络不可用', status: null }
      dashboardChartState.errorDetail = detail
      if (detail.type === 'aborted') {
        // A stale request is normally filtered by the sequence guard above;
        // this branch covers an explicit abort of the current request and is
        // intentionally silent so cancellation is never reported as failure.
        dashboardChartState.error = null
      } else if (detail.type === 'timeout') {
        dashboardChartState.error = dashboardChartState.data
          ? '图表数据请求超时，当前保留最近数据'
          : '图表数据请求超时，暂无可显示数据，请重试'
      } else if (detail.type === 'http') {
        dashboardChartState.error = dashboardChartState.data
          ? '图表数据接口暂不可用，当前保留最近数据'
          : '图表数据接口暂不可用，暂无可显示数据，请重试'
      } else if (detail.type === 'parse') {
        dashboardChartState.error = dashboardChartState.data
          ? '图表数据响应格式无效，当前保留最近数据'
          : '图表数据响应格式无效，暂无可显示数据，请重试'
      } else {
        dashboardChartState.error = dashboardChartState.data
          ? '图表数据网络不可用，当前保留最近数据'
          : '图表数据网络不可用，暂无可显示数据，请重试'
      }
      dashboardChartState.version += 1
    }
    dashboardChartState.loading = false
    dashboardChartState.refreshing = false
    dashboardChartState.requestedIds = requestedIds
    return payload
  })
  return entry.activePromise
}

function prefetchAllowed() {
  if (typeof navigator === 'undefined' || !navigator.connection) return true
  const connection = navigator.connection
  if (connection.saveData) return false
  if (['slow-2g', '2g'].includes(String(connection.effectiveType || '').toLowerCase())) return false
  return !(Number.isFinite(Number(connection.downlink)) && Number(connection.downlink) <= 1)
}

function drainPrefetchQueue() {
  if (prefetchRunning || !prefetchQueue.length) return
  prefetchRunning = true
  const item = prefetchQueue.shift()
  void prefetchDashboardCharts(item.filters, { ids: item.ids })
    .then(item.resolve)
    .finally(() => {
      prefetchRunning = false
      drainPrefetchQueue()
    })
}

function discardQueuedPrefetches() {
  for (const [key, item] of scheduledPrefetches) {
    clearTimeout(item.timer)
    item.resolve(null)
    scheduledPrefetches.delete(key)
  }
  for (let index = prefetchQueue.length - 1; index >= 0; index -= 1) {
    prefetchQueue[index].resolve(null)
    prefetchQueue.splice(index, 1)
  }
}

export function cancelDashboardPrefetches() {
  scheduledPrefetches.forEach(item => {
    clearTimeout(item.timer)
    item.resolve(null)
  })
  scheduledPrefetches.clear()
  prefetchQueue.splice(0).forEach(item => item.resolve(null))
  cancelLowPriorityRequests('')
}

// The dashboard watcher is created immediately when App.vue imports this
// module.  Keep its first request behind cache hydration so a hard refresh
// does not start a cold backend build before IndexedDB has restored the last
// snapshot.
// Node-based consumers and test harnesses do not expose IndexedDB.  Keep the
// synchronous request path there; browsers still wait for hydration below.
const persistentCacheReady = typeof indexedDB === 'undefined'
  ? null
  : hydratePersistentCache()

export function getDashboardChartPayload(chartId) {
  return dashboardChartState.data?.charts?.[chartId] || null
}

export function getDashboardChartRevision(chartId) {
  return dashboardChartState.chartRevisions?.[chartId] || ''
}

export function clearDashboardChartCache() {
  if (persistentWriteHandle !== null && typeof window !== 'undefined') {
    if (typeof window.cancelIdleCallback === 'function') window.cancelIdleCallback(persistentWriteHandle)
    else window.clearTimeout?.(persistentWriteHandle)
    persistentWriteHandle = null
  }
  pendingPersistentWrites.clear()
  scheduledPrefetches.forEach(item => {
    clearTimeout(item.timer)
    item.resolve(null)
  })
  scheduledPrefetches.clear()
  prefetchQueue.splice(0).forEach(item => item.resolve(null))
  inFlightRequests.forEach(entry => entry.controller.abort())
  inFlightTraces.forEach(entry => entry.controller.abort())
  inFlightRequests.clear()
  inFlightTraces.clear()
  traceCache.clear()
  payloadCache.clear()
  void transactPersistentCache('readwrite', store => store.clear())
  activeController = null
  activeRequestKey = ''
  requestSequence += 1
  dashboardChartState.key = ''
  dashboardChartState.data = null
  dashboardChartState.loading = false
  dashboardChartState.refreshing = false
  dashboardChartState.error = null
  dashboardChartState.errorDetail = null
  dashboardChartState.cache = null
  dashboardChartState.requestedIds = []
  dashboardChartState.chartRevisions = Object.freeze({})
  dashboardChartState.version += 1
}

export function prefetchDashboardCharts(filters = {}, { ids = [] } = {}) {
  const run = () => {
    const requestedIds = normalizeIds(ids)
    const key = dashboardRequestKey(filters, requestedIds)
    const cached = payloadCache.get(key)
    if (cacheEntryIsFresh(cached)) {
      touchPayload(key, cached)
      return cached.payload
    }
    return createRequest(key, filters, requestedIds, { prefetch: true }).promise
  }
  return persistentCacheReady ? persistentCacheReady.then(run) : run()
}

export function scheduleDashboardPrefetch(filters = {}, { ids = [], delay = 250 } = {}) {
  if (!prefetchAllowed()) return Promise.resolve(null)
  // Never let a low-priority hover/focus request compete with the visible
  // batch. The visible loader will still promote an already started request
  // for the exact same key.
  if (dashboardChartState.loading || dashboardChartState.refreshing) return Promise.resolve(null)
  const requestedIds = normalizeIds(ids)
  const key = dashboardRequestKey(filters, requestedIds)
  const cached = payloadCache.get(key)
  if (cacheEntryIsFresh(cached)) return Promise.resolve(cached.payload)
  const scheduled = scheduledPrefetches.get(key)
  if (scheduled) return scheduled.promise
  const queued = prefetchQueue.find(item => item.key === key)
  if (queued) return queued.promise

  let resolvePromise
  const promise = new Promise(resolve => { resolvePromise = resolve })
  const timer = setTimeout(() => {
    scheduledPrefetches.delete(key)
    const item = { key, filters: { ...filters }, ids: requestedIds, resolve: resolvePromise, promise }
    prefetchQueue.push(item)
    while (prefetchQueue.length > 1) prefetchQueue.shift().resolve(null)
    drainPrefetchQueue()
  }, Math.max(0, Number(delay) || 0))
  scheduledPrefetches.set(key, { timer, resolve: resolvePromise, promise })
  return promise
}

export async function loadDashboardCharts(filters = {}, { refresh = false, ids = [] } = {}) {
  if (persistentCacheReady) await persistentCacheReady
  const requestedIds = normalizeIds(ids)
  const key = dashboardRequestKey(filters, requestedIds)
  const cached = payloadCache.get(key)
  beginDashboardBatchAudit(key, requestedIds, { cacheHit: cacheEntryIsFresh(cached) })
  discardQueuedPrefetches()
  cancelLowPriorityRequests(key)

  if (!refresh && cached && dashboardChartState.key === key && dashboardChartState.data && cacheEntryIsFresh(cached)) {
    dashboardChartState.loading = false
    dashboardChartState.refreshing = Boolean(inFlightRequests.has(key))
    dashboardChartState.error = null
    dashboardChartState.errorDetail = null
    touchPayload(key, cached)
    revalidateCachedPayload(key, filters, requestedIds, cached)
    return cached.payload
  }

  if (!refresh && cached && dashboardChartState.key !== key) {
    abortActiveRequest(key)
    applyPayloadSnapshot(key, requestedIds, cached.payload)
    dashboardChartState.loading = false
    dashboardChartState.refreshing = false
    if (cacheEntryIsFresh(cached)) {
      revalidateCachedPayload(key, filters, requestedIds, cached)
      return cached.payload
    }
  }

  const existing = !refresh ? inFlightRequests.get(key) : null
  if (existing) {
    if (dashboardChartState.key !== key) {
      abortActiveRequest(key)
      beginPayloadTransition(key, requestedIds)
    }
    const sequence = requestSequence
    dashboardChartState.loading = !cached
    dashboardChartState.refreshing = true
    activeController = existing.controller
    existing.prefetch = false
    return applyRequestResult(key, requestedIds, existing, sequence)
  }

  abortActiveRequest(key, { force: refresh })
  const sequence = requestSequence
  if (!cached && dashboardChartState.key !== key) {
    beginPayloadTransition(key, requestedIds)
  } else {
    dashboardChartState.requestedIds = requestedIds
    dashboardChartState.error = null
    dashboardChartState.errorDetail = null
    dashboardChartState.loading = !cached
    dashboardChartState.refreshing = true
  }
  const entry = createRequest(key, filters, requestedIds, { refresh })
  activeController = entry.controller
  return applyRequestResult(key, requestedIds, entry, sequence)
}

export function loadDashboardChartTrace(chartId, filters = {}, { refresh = false } = {}) {
  const normalizedChartId = String(chartId || '').trim().toUpperCase()
  const key = `${dashboardRequestKey(filters)}|${normalizedChartId}`
  if (!refresh && traceCache.has(key)) return Promise.resolve(traceCache.get(key))
  if (!refresh && inFlightTraces.has(key)) return inFlightTraces.get(key).promise
  const controller = new AbortController()
  const entry = { controller, promise: null }
  entry.promise = fetchDashboardChartTrace(normalizedChartId, filters, { signal: controller.signal })
    .then((payload) => {
      if (payload) traceCache.set(key, markRaw(payload))
      return payload
    })
    .catch(() => null)
    .finally(() => {
      if (inFlightTraces.get(key) === entry) inFlightTraces.delete(key)
    })
  inFlightTraces.set(key, entry)
  return entry.promise
}
