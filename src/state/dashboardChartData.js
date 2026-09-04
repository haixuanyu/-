import { markRaw, shallowReactive } from 'vue'
import { dashboardBundleRequestKey, dashboardRequestKey, fetchDashboardChartBundle, fetchDashboardCharts, fetchDashboardChartTrace } from '../api/dashboardApi.js'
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
// One entry contains every selectable year plus the overview for a single
// commodity/frequency pair.  Visible chart groups only slice this object.
const bundleCache = new Map()
const inFlightRequests = new Map()
const inFlightBundles = new Map()
const traceCache = new Map()
const inFlightTraces = new Map()
const MAX_MEMORY_ENTRIES = 48
const MAX_PERSISTENT_ENTRIES = 12
const MAX_PERSISTENT_BYTES = 4 * 1024 * 1024
// Dashboard source data changes at monthly/annual cadence. Keep a warm
// snapshot available through normal navigation and revalidate it in the
// background only after a meaningful interval; manual retry remains available
// when an operator has just imported new data.
const CLIENT_CACHE_TTL_MS = 15 * 60 * 1000
const CLIENT_REVALIDATE_AFTER_MS = 5 * 60 * 1000
const CLIENT_REVALIDATE_COOLDOWN_MS = 60 * 1000
const PERSISTENT_CACHE_MAX_AGE_MS = 24 * 60 * 60 * 1000
// C18's pressure payload now includes same-source net trade. Use a new
// persistent-cache namespace so an older production-minus-demand snapshot
// cannot be rendered after the calculation upgrade.
// C11 now keeps independently calculable dimensions as a warning-level
// partial profile.  Bump the client cache namespace so a persisted v6 bundle
// cannot resurrect the old invalid/cleared C11 payload after deployment.
const CACHE_DB_NAME = 'wuziditu-dashboard-cache-v7'
const CACHE_STORE_NAME = 'payloads'
let requestSequence = 0
let activeRequestKey = ''
let activeController = null
let bundleRequestSequence = 0
let activeBundleKey = ''
let activeBundleController = null
// A response for the same logical bundle can finish out of order when a
// manual refresh overlaps a background revalidation.  Keep a local issuance
// order so an older response can never replace the newer in-memory/IDB entry.
let bundleResponseOrder = 0
let persistentWriteHandle = null
let persistentDbPromise = null
const pendingPersistentWrites = new Map()
let persistentCacheGeneration = 0

const scheduledPrefetches = new Map()
const scheduledBundlePrefetches = new Map()
const prefetchQueue = []
let prefetchRunning = false
// A commodity switch warms every selectable year/frequency for the currently
// visible chart layout after the visible batch settles.  Keep this queue
// separate from pointer-intent prefetches so it can retain all windows while
// still sharing the same one-request-at-a-time network guard.
const COMMODITY_PREFETCH_DEFAULT_DELAY_MS = 750
const COMMODITY_PREFETCH_RETRY_DELAY_MS = 450
const COMMODITY_PREFETCH_HIDDEN_RETRY_DELAY_MS = 2000
const COMMODITY_PREFETCH_GAP_MS = 0
let commodityPrefetchTimer = null
let commodityPrefetchRunning = false
let commodityPrefetchGeneration = 0
let commodityPrefetchQueue = []
let commodityPrefetchResolve = null
let commodityPrefetchStats = null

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

function touchBundle(key, entry) {
  bundleCache.delete(key)
  bundleCache.set(key, entry)
  while (bundleCache.size > MAX_MEMORY_ENTRIES) {
    bundleCache.delete(bundleCache.keys().next().value)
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
  const generation = persistentCacheGeneration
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
  // A cache clear or a newer active response may have happened while the
  // IndexedDB read was in flight. Never resurrect that stale snapshot.
  if (generation !== persistentCacheGeneration) return
  const now = Date.now()
  records
    .filter(record => record?.payload && Number.isFinite(Number(record.storedAt))
      && now - Number(record.storedAt) <= PERSISTENT_CACHE_MAX_AGE_MS)
    .sort((left, right) => Number(left.storedAt) - Number(right.storedAt))
    .forEach(record => {
      if (record?.kind === 'bundle' || String(record?.key || '').startsWith('bundle|')) {
        mergePersistentBundleRecord(record, generation)
      } else {
        mergePersistentRecord(record, generation)
      }
    })
}

function persistentRecordEntry(record) {
  if (!record?.payload || !Number.isFinite(Number(record.storedAt))) return null
  if (Date.now() - Number(record.storedAt) > PERSISTENT_CACHE_MAX_AGE_MS) return null
  return {
    payload: markRaw(record.payload),
    storedAt: Number(record.storedAt),
    lastValidatedAt: Number(record.lastValidatedAt || record.storedAt),
    lastRevalidateAt: Number(record.lastRevalidateAt || 0),
    etag: String(record.etag || ''),
    requestOrder: Number(record.requestOrder || 0),
  }
}

function mergePersistentRecord(record, generation = persistentCacheGeneration) {
  if (generation !== persistentCacheGeneration) return null
  const entry = persistentRecordEntry(record)
  if (!entry) return null
  const existing = payloadCache.get(record.key)
  // The active response wins over a slower IndexedDB read. Equal timestamps
  // are also kept in memory because they can be produced by mocked clocks.
  if (existing && Number(existing.storedAt) >= Number(entry.storedAt)) return existing
  touchPayload(record.key, entry)
  return entry
}

function mergePersistentBundleRecord(record, generation = persistentCacheGeneration) {
  if (generation !== persistentCacheGeneration) return null
  const entry = persistentRecordEntry(record)
  if (!entry || !entry.payload?.windows || typeof entry.payload.windows !== 'object') return null
  const logicalKey = String(record.key || '').startsWith('bundle|')
    ? String(record.key).slice('bundle|'.length)
    : String(record.key || '')
  const existing = bundleCache.get(logicalKey)
  if (existing && Number(existing.storedAt) >= Number(entry.storedAt)) return existing
  touchBundle(logicalKey, entry)
  return entry
}

async function restorePersistentPayload(key) {
  if (typeof indexedDB === 'undefined' || payloadCache.has(key)) return payloadCache.get(key) || null
  const generation = persistentCacheGeneration
  const db = await openPersistentCache()
  if (!db || generation !== persistentCacheGeneration) return payloadCache.get(key) || null
  try {
    const record = await new Promise((resolve) => {
      const transaction = db.transaction(CACHE_STORE_NAME, 'readonly')
      const request = transaction.objectStore(CACHE_STORE_NAME).get(key)
      request.onsuccess = () => resolve(request.result || null)
      request.onerror = () => resolve(null)
    })
    return mergePersistentRecord(record, generation)
  } catch {
    return null
  }
}

async function restorePersistentBundle(key) {
  if (typeof indexedDB === 'undefined' || bundleCache.has(key)) return bundleCache.get(key) || null
  const generation = persistentCacheGeneration
  const db = await openPersistentCache()
  if (!db || generation !== persistentCacheGeneration) return bundleCache.get(key) || null
  try {
    const record = await new Promise((resolve) => {
      const transaction = db.transaction(CACHE_STORE_NAME, 'readonly')
      const request = transaction.objectStore(CACHE_STORE_NAME).get(`bundle|${key}`)
      request.onsuccess = () => resolve(request.result || null)
      request.onerror = () => resolve(null)
    })
    return mergePersistentBundleRecord(record, generation)
  } catch {
    return null
  }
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
          kind: entry.kind || (String(key).startsWith('bundle|') ? 'bundle' : 'chart'),
          payload: entry.payload,
          storedAt: entry.storedAt,
          lastValidatedAt: entry.lastValidatedAt,
          lastRevalidateAt: entry.lastRevalidateAt,
          etag: entry.etag,
          requestOrder: Number(entry.requestOrder || 0),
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

function saveBundle(key, payload, { etag = '', requestOrder = 0 } = {}) {
  const normalized = payload && typeof payload === 'object' ? payload : null
  if (!normalized || !normalized.windows || typeof normalized.windows !== 'object') return null
  const previous = bundleCache.get(key)
  // A slower response from an earlier request must not roll back a bundle
  // that was issued later.  Persistent hydration uses order 0 and is
  // therefore safely replaced by the first live response.
  if (previous && Number(previous.requestOrder || 0) > Number(requestOrder || 0)) return previous
  const now = Date.now()
  const entry = {
    payload: markRaw(normalized),
    storedAt: now,
    lastValidatedAt: now,
    lastRevalidateAt: previous?.lastRevalidateAt || 0,
    etag: String(etag || previous?.etag || ''),
    requestOrder: Number(requestOrder || 0),
  }
  touchBundle(key, entry)
  schedulePersistentWrite(`bundle|${key}`, { ...entry, kind: 'bundle' })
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

function markBundleNotModified(key, entry, etag = '') {
  if (!entry) return null
  const now = Date.now()
  entry.storedAt = now
  entry.lastValidatedAt = now
  entry.lastRevalidateAt = now
  if (etag) entry.etag = String(etag)
  touchBundle(key, entry)
  schedulePersistentWrite(`bundle|${key}`, { ...entry, kind: 'bundle' })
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

function bundleWindowKey(filters = {}) {
  const raw = String(filters.time ?? '').trim()
  if (!raw || raw === '总览' || raw.toLowerCase() === 'all') return 'all'
  return /^\d{4}$/.test(raw) ? raw : String(new Date().getFullYear())
}

function bundleWindowPayload(bundle, filters = {}) {
  if (!bundle?.payload?.windows) return null
  const windows = bundle.payload.windows
  return windows[bundleWindowKey(filters)] || windows.all || null
}

function applyBundleWindow(key, requestedIds, bundle, filters = {}) {
  const window = bundleWindowPayload(bundle, filters)
  if (!window) return null
  const normalizedWindow = normalizeDashboardPayload(window).payload
  const nextVersion = dashboardChartState.version + 1
  dashboardChartState.key = key
  dashboardChartState.data = markRaw(normalizedWindow)
  dashboardChartState.cache = bundle.payload?.cache || normalizedWindow?.cache || null
  dashboardChartState.requestedIds = requestedIds
  dashboardChartState.chartRevisions = chartRevisionMap(normalizedWindow, `${key}|${bundleWindowKey(filters)}`, nextVersion)
  dashboardChartState.error = null
  dashboardChartState.errorDetail = null
  dashboardChartState.loading = false
  dashboardChartState.version = nextVersion
  markDashboardDataReady(key)
  return normalizedWindow
}

/** Select a loaded year/overview window without any network activity. */
export function selectDashboardChartWindow(filters = {}, { ids = [] } = {}) {
  const requestedIds = normalizeIds(ids)
  const key = dashboardBundleRequestKey(filters, requestedIds)
  const bundle = bundleCache.get(key)
  if (!bundle) return null
  return applyBundleWindow(key, requestedIds, bundle, filters)
}

function abortActiveRequest(nextKey, { force = false } = {}) {
  if (activeController && (force || activeRequestKey !== nextKey)) activeController.abort()
  requestSequence += 1
  activeRequestKey = nextKey
  activeController = null
}

function abortActiveBundle(nextKey, { force = false } = {}) {
  if (activeBundleController && (force || activeBundleKey !== nextKey)) {
    const previousKey = activeBundleKey
    activeBundleController.abort()
    // Remove an aborted active entry immediately.  If the user returns to a
    // commodity before fetch's finally callback runs, reusing that rejected
    // promise would turn the new selection into a false offline state.
    const previous = inFlightBundles.get(previousKey)
    if (previous?.controller === activeBundleController) inFlightBundles.delete(previousKey)
  }
  bundleRequestSequence += 1
  activeBundleKey = nextKey
  activeBundleController = null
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
  inFlightBundles.forEach((entry, key) => {
    if (entry.prefetch && key !== activeKey) {
      entry.controller.abort()
      if (inFlightBundles.get(key) === entry) inFlightBundles.delete(key)
    }
  })
}

function pageIsHidden() {
  return typeof document !== 'undefined' && document.visibilityState === 'hidden'
}

function settleCommodityPrefetch(generation, status = 'completed') {
  if (generation !== commodityPrefetchGeneration) return
  const stats = commodityPrefetchStats || { total: 0, completed: 0, failed: 0 }
  const resolve = commodityPrefetchResolve
  commodityPrefetchResolve = null
  commodityPrefetchStats = null
  resolve?.({
    status,
    total: stats.total,
    completed: stats.completed,
    failed: stats.failed,
  })
}

function clearCommodityPrefetchWake() {
  if (commodityPrefetchTimer !== null) clearTimeout(commodityPrefetchTimer)
  commodityPrefetchTimer = null
}

function wakeCommodityPrefetch(generation, delay = COMMODITY_PREFETCH_RETRY_DELAY_MS) {
  if (generation !== commodityPrefetchGeneration || commodityPrefetchTimer !== null) return
  commodityPrefetchTimer = setTimeout(() => {
    commodityPrefetchTimer = null
    drainCommodityPrefetchQueue(generation)
  }, Math.max(0, Number(delay) || 0))
}

function cancelCommodityPrefetches() {
  commodityPrefetchGeneration += 1
  clearCommodityPrefetchWake()
  commodityPrefetchQueue = []
  const stats = commodityPrefetchStats
  const resolve = commodityPrefetchResolve
  commodityPrefetchStats = null
  commodityPrefetchResolve = null
  resolve?.({
    status: 'cancelled',
    total: stats?.total || 0,
    completed: stats?.completed || 0,
    failed: stats?.failed || 0,
  })
}

function drainCommodityPrefetchQueue(generation = commodityPrefetchGeneration) {
  if (generation !== commodityPrefetchGeneration || commodityPrefetchRunning || commodityPrefetchTimer !== null) return
  if (!commodityPrefetchQueue.length) {
    settleCommodityPrefetch(generation)
    return
  }
  if (!prefetchAllowed()) {
    commodityPrefetchQueue = []
    settleCommodityPrefetch(generation, 'skipped')
    return
  }
  // Never let the warm-up compete with the visible batch, another intent
  // prefetch, or a hidden page. The wake timer resumes it without issuing
  // network traffic while any of those conditions remain true.
  if (pageIsHidden()) {
    wakeCommodityPrefetch(generation, COMMODITY_PREFETCH_HIDDEN_RETRY_DELAY_MS)
    return
  }
  if (dashboardChartState.loading || dashboardChartState.refreshing || prefetchRunning) {
    wakeCommodityPrefetch(generation, COMMODITY_PREFETCH_RETRY_DELAY_MS)
    return
  }
  if (dashboardChartState.error && !dashboardChartState.data) {
    commodityPrefetchQueue = []
    settleCommodityPrefetch(generation, 'skipped')
    return
  }

  const item = commodityPrefetchQueue.shift()
  commodityPrefetchRunning = true
  void prefetchDashboardCharts(item.filters, { ids: item.ids })
    .then(payload => {
      if (generation !== commodityPrefetchGeneration || !commodityPrefetchStats) return
      if (payload) commodityPrefetchStats.completed += 1
      else commodityPrefetchStats.failed += 1
    })
    .catch(() => {
      if (generation === commodityPrefetchGeneration && commodityPrefetchStats) commodityPrefetchStats.failed += 1
    })
    .finally(() => {
      commodityPrefetchRunning = false
      if (generation !== commodityPrefetchGeneration) return
      if (commodityPrefetchQueue.length) {
        wakeCommodityPrefetch(generation, COMMODITY_PREFETCH_GAP_MS)
      } else {
        settleCommodityPrefetch(generation)
      }
      // Resume a pointer-intent queue that was waiting for this warm-up.
      drainPrefetchQueue()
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

function createBundleRequest(key, filters, requestedIds, { refresh = false, prefetch = false } = {}) {
  if (!refresh) {
    const existing = inFlightBundles.get(key)
    if (existing && !existing.controller?.signal?.aborted) return existing
    if (existing) inFlightBundles.delete(key)
  }
  const controller = new AbortController()
  const cached = bundleCache.get(key)
  const requestOrder = ++bundleResponseOrder
  const entry = { key, controller, promise: null, prefetch, error: null, requestOrder }
  entry.promise = fetchDashboardChartBundle(filters, {
    refresh,
    ids: requestedIds,
    signal: controller.signal,
    auditKey: key,
    etag: cached?.etag || '',
  })
    .then((result) => {
      entry.error = result?.error || null
      if (result?.notModified) return markBundleNotModified(key, bundleCache.get(key), result.etag)?.payload || null
      const payload = result?.payload || null
      if (payload) return saveBundle(key, payload, { etag: result.etag, requestOrder })?.payload || null
      return null
    })
    .catch((error) => {
      entry.error = error?.type ? error : { type: 'offline', message: '网络不可用', status: null }
      return null
    })
    .finally(() => {
      if (inFlightBundles.get(key) === entry) inFlightBundles.delete(key)
    })
  inFlightBundles.set(key, entry)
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

function beginBundleTransition(key, requestedIds) {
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

function applyBundleRequestResult(key, filters, requestedIds, entry, sequence) {
  if (entry.activeSequence === sequence && entry.activePromise) return entry.activePromise
  entry.activeSequence = sequence
  entry.activePromise = entry.promise.then((payload) => {
    if (sequence !== bundleRequestSequence || activeBundleKey !== key) return payload
    if (payload) {
      applyBundleWindow(key, requestedIds, { payload }, filters)
    } else {
      const detail = entry.error || { type: 'offline', message: '网络不可用', status: null }
      dashboardChartState.errorDetail = detail
      if (detail.type === 'aborted') {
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

function revalidateCachedBundle(key, filters, requestedIds, cached) {
  if (!cached || !cacheNeedsRevalidation(cached) || inFlightBundles.has(key)) return
  cached.lastRevalidateAt = Date.now()
  touchBundle(key, cached)
  const entry = createBundleRequest(key, filters, requestedIds, { prefetch: true })
  if (dashboardChartState.key === key) dashboardChartState.refreshing = true
  void entry.promise.then((payload) => {
    if (payload && dashboardChartState.key === key) applyBundleWindow(key, requestedIds, { payload }, filters)
    if (dashboardChartState.key === key) dashboardChartState.refreshing = false
  })
}

function prefetchAllowed() {
  if (typeof navigator === 'undefined' || !navigator.connection) return true
  const connection = navigator.connection
  if (connection.saveData) return false
  if (['slow-2g', '2g'].includes(String(connection.effectiveType || '').toLowerCase())) return false
  return !(Number.isFinite(Number(connection.downlink)) && Number(connection.downlink) <= 1)
}

function drainPrefetchQueue() {
  if (prefetchRunning || commodityPrefetchRunning || !prefetchQueue.length) return
  prefetchRunning = true
  const item = prefetchQueue.shift()
  void prefetchDashboardCharts(item.filters, { ids: item.ids })
    .then(item.resolve)
    .finally(() => {
      prefetchRunning = false
      drainPrefetchQueue()
      drainCommodityPrefetchQueue()
    })
}

function discardQueuedPrefetches({ preserveKey = '' } = {}) {
  for (const [key, item] of scheduledPrefetches) {
    clearTimeout(item.timer)
    item.resolve(null)
    scheduledPrefetches.delete(key)
  }
  for (let index = prefetchQueue.length - 1; index >= 0; index -= 1) {
    prefetchQueue[index].resolve(null)
    prefetchQueue.splice(index, 1)
  }
  const activeKey = String(preserveKey || '')
  scheduledBundlePrefetches.forEach((item, key) => {
    if (activeKey && key === activeKey) {
      clearTimeout(item.timer)
      item.resolve(null)
      scheduledBundlePrefetches.delete(key)
      return
    }
    clearTimeout(item.timer)
    item.resolve(null)
    scheduledBundlePrefetches.delete(key)
  })
}

export function cancelDashboardPrefetches({ preserveKey = '' } = {}) {
  const activeKey = String(preserveKey || '')
  cancelCommodityPrefetches()
  scheduledPrefetches.forEach(item => {
    if (activeKey && item.key === activeKey) return
    clearTimeout(item.timer)
    item.resolve(null)
    scheduledPrefetches.delete(item.key)
  })
  for (let index = prefetchQueue.length - 1; index >= 0; index -= 1) {
    if (activeKey && prefetchQueue[index].key === activeKey) continue
    prefetchQueue[index].resolve(null)
    prefetchQueue.splice(index, 1)
  }
  scheduledBundlePrefetches.forEach((item, key) => {
    if (activeKey && key === activeKey) return
    clearTimeout(item.timer)
    item.resolve(null)
    scheduledBundlePrefetches.delete(key)
  })
  // Filter handlers call this synchronously, before the 40ms batch debounce.
  // Abort an already-visible bundle for a different key immediately so its
  // late response cannot paint the previous commodity during that debounce.
  // The exact target prefetch remains untouched and can still be promoted.
  if (activeKey && activeBundleController && activeBundleKey !== activeKey) {
    abortActiveBundle(activeKey)
  }
  cancelLowPriorityRequests(activeKey)
}

// Full cache hydration is deliberately low priority. The visible request
// restores only its exact key below, so a hard refresh can reach the backend
// immediately instead of waiting for every persisted snapshot to deserialize.
if (typeof indexedDB !== 'undefined') {
  const schedule = () => { void hydratePersistentCache() }
  if (typeof window !== 'undefined' && typeof window.requestIdleCallback === 'function') {
    window.requestIdleCallback(schedule, { timeout: 1200 })
  } else if (typeof window !== 'undefined') {
    window.setTimeout(schedule, 250)
  } else {
    void hydratePersistentCache()
  }
}

export function getDashboardChartPayload(chartId) {
  return dashboardChartState.data?.charts?.[chartId] || null
}

export function getDashboardChartRevision(chartId) {
  return dashboardChartState.chartRevisions?.[chartId] || ''
}

export function clearDashboardChartCache() {
  persistentCacheGeneration += 1
  if (persistentWriteHandle !== null && typeof window !== 'undefined') {
    if (typeof window.cancelIdleCallback === 'function') window.cancelIdleCallback(persistentWriteHandle)
    else window.clearTimeout?.(persistentWriteHandle)
    persistentWriteHandle = null
  }
  pendingPersistentWrites.clear()
  cancelCommodityPrefetches()
  scheduledPrefetches.forEach(item => {
    clearTimeout(item.timer)
    item.resolve(null)
  })
  scheduledPrefetches.clear()
  scheduledBundlePrefetches.forEach(item => {
    clearTimeout(item.timer)
    item.resolve(null)
  })
  scheduledBundlePrefetches.clear()
  prefetchQueue.splice(0).forEach(item => item.resolve(null))
  inFlightRequests.forEach(entry => entry.controller.abort())
  inFlightBundles.forEach(entry => entry.controller.abort())
  inFlightTraces.forEach(entry => entry.controller.abort())
  inFlightRequests.clear()
  inFlightBundles.clear()
  inFlightTraces.clear()
  traceCache.clear()
  payloadCache.clear()
  bundleCache.clear()
  void transactPersistentCache('readwrite', store => store.clear())
  activeController = null
  activeRequestKey = ''
  requestSequence += 1
  activeBundleController = null
  activeBundleKey = ''
  bundleRequestSequence += 1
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

export function prefetchDashboardChartBundle(filters = {}, { ids = [] } = {}) {
  const requestedIds = normalizeIds(ids)
  const key = dashboardBundleRequestKey(filters, requestedIds)
  const run = () => {
    const cached = bundleCache.get(key)
    if (cacheEntryIsFresh(cached)) {
      touchBundle(key, cached)
      return cached.payload
    }
    return createBundleRequest(key, filters, requestedIds, { prefetch: true }).promise
  }
  if (typeof indexedDB === 'undefined' || bundleCache.has(key)) return Promise.resolve(run())
  return restorePersistentBundle(key).then(run)
}

export function scheduleDashboardBundlePrefetch(filters = {}, { ids = [], delay = 80 } = {}) {
  if (!prefetchAllowed()) return Promise.resolve(null)
  const requestedIds = normalizeIds(ids)
  if (!requestedIds.length) return Promise.resolve(null)
  const key = dashboardBundleRequestKey(filters, requestedIds)
  const cached = bundleCache.get(key)
  if (cacheEntryIsFresh(cached)) return Promise.resolve(cached.payload)
  const scheduled = scheduledBundlePrefetches.get(key)
  if (scheduled) return scheduled.promise
  let resolvePromise
  const promise = new Promise(resolve => { resolvePromise = resolve })
  const timer = setTimeout(() => {
    scheduledBundlePrefetches.delete(key)
    void prefetchDashboardChartBundle(filters, { ids: requestedIds })
      .then(resolvePromise)
      .catch(() => resolvePromise(null))
  }, Math.max(0, Number(delay) || 0))
  scheduledBundlePrefetches.set(key, { timer, resolve: resolvePromise, promise })
  return promise
}

export function loadDashboardChartBundle(filters = {}, { refresh = false, ids = [], auditIds = null } = {}) {
  const requestedIds = normalizeIds(ids)
  const key = dashboardBundleRequestKey(filters, requestedIds)
  const renderedIds = auditIds == null ? requestedIds : normalizeIds(auditIds)
  const restore = !refresh && typeof indexedDB !== 'undefined' && !bundleCache.has(key)
    ? restorePersistentBundle(key)
    : Promise.resolve(bundleCache.get(key) || null)
  return restore.then(() => {
    const cached = bundleCache.get(key)
    beginDashboardBatchAudit(key, renderedIds.length ? renderedIds : requestedIds, { cacheHit: cacheEntryIsFresh(cached) })
    discardQueuedPrefetches({ preserveKey: key })
    cancelLowPriorityRequests(key)

    if (!refresh && cached && dashboardChartState.key === key && dashboardChartState.data && cacheEntryIsFresh(cached)) {
      applyBundleWindow(key, requestedIds, cached, filters)
      dashboardChartState.loading = false
      dashboardChartState.refreshing = Boolean(inFlightBundles.has(key))
      revalidateCachedBundle(key, filters, requestedIds, cached)
      return cached.payload
    }

    if (!refresh && cached && dashboardChartState.key !== key) {
      abortActiveBundle(key)
      applyBundleWindow(key, requestedIds, cached, filters)
      dashboardChartState.loading = false
      dashboardChartState.refreshing = false
      if (cacheEntryIsFresh(cached)) {
        revalidateCachedBundle(key, filters, requestedIds, cached)
        return cached.payload
      }
    }

    const existing = !refresh ? inFlightBundles.get(key) : null
    if (existing) {
      if (dashboardChartState.key !== key) {
        abortActiveBundle(key)
        beginBundleTransition(key, requestedIds)
      }
      const sequence = bundleRequestSequence
      dashboardChartState.loading = !cached
      dashboardChartState.refreshing = true
      activeBundleController = existing.controller
      existing.prefetch = false
      return applyBundleRequestResult(key, filters, requestedIds, existing, sequence)
    }

    abortActiveBundle(key, { force: refresh })
    const sequence = bundleRequestSequence
    if (!cached && dashboardChartState.key !== key) {
      beginBundleTransition(key, requestedIds)
    } else {
      dashboardChartState.requestedIds = requestedIds
      dashboardChartState.error = null
      dashboardChartState.errorDetail = null
      dashboardChartState.loading = !cached
      dashboardChartState.refreshing = true
    }
    const entry = createBundleRequest(key, filters, requestedIds, { refresh })
    activeBundleController = entry.controller
    return applyBundleRequestResult(key, filters, requestedIds, entry, sequence)
  })
}

export function prefetchDashboardCharts(filters = {}, { ids = [] } = {}) {
  const requestedIds = normalizeIds(ids)
  const key = dashboardRequestKey(filters, requestedIds)
  const run = () => {
    const cached = payloadCache.get(key)
    if (cacheEntryIsFresh(cached)) {
      touchPayload(key, cached)
      return cached.payload
    }
    return createRequest(key, filters, requestedIds, { prefetch: true }).promise
  }
  if (typeof indexedDB === 'undefined' || payloadCache.has(key)) return Promise.resolve(run())
  return restorePersistentPayload(key).then(run)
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

/**
 * Warm all selectable year/frequency windows for one commodity in the
 * background. The current visible window is deliberately omitted because the
 * dashboard batch owns that request; all other windows are fetched in order
 * after the visible batch is idle and remain invisible to the active chart
 * state until a later selection promotes them from cache.
 */
export function scheduleDashboardCommodityPrefetch(filters = {}, {
  ids = [],
  years = [],
  periods = ['month', 'quarter', 'year'],
  delay = COMMODITY_PREFETCH_DEFAULT_DELAY_MS,
} = {}) {
  cancelCommodityPrefetches()
  if (!prefetchAllowed()) return Promise.resolve({ status: 'skipped', total: 0, completed: 0, failed: 0 })

  const requestedIds = normalizeIds(ids)
  if (!requestedIds.length) return Promise.resolve({ status: 'skipped', total: 0, completed: 0, failed: 0 })

  const commodity = String(filters.commodity || 'corn')
  const rawCurrentTime = String(filters.time ?? '')
  const currentTime = rawCurrentTime === '总览' ? 'all' : rawCurrentTime
  const currentPeriod = String(filters.period || 'month')
  const normalizedYears = [...new Set((Array.isArray(years) ? years : [])
    .map(value => String(value).trim())
    .map(value => value === '总览' ? 'all' : value)
    .filter(value => value === 'all' || /^\d{4}$/.test(value)))]
  const normalizedPeriods = [...new Set((Array.isArray(periods) ? periods : [])
    .map(value => String(value).trim())
    .filter(value => ['month', 'quarter', 'year'].includes(value)))]
  if (!normalizedYears.length || !normalizedPeriods.length) {
    return Promise.resolve({ status: 'skipped', total: 0, completed: 0, failed: 0 })
  }

  // Favor years closest to the currently selected year and the current
  // frequency, so the most likely follow-up interaction is warm first.
  const selectedYear = Number(currentTime)
  const orderedYears = normalizedYears.sort((left, right) => {
    if (left === 'all' && right === 'all') return 0
    if (left === 'all' && right !== 'all') return 1
    if (left !== 'all' && right === 'all') return -1
    if (!Number.isFinite(selectedYear)) return Number(right) - Number(left)
    return Math.abs(Number(left) - selectedYear) - Math.abs(Number(right) - selectedYear)
  })
  const orderedPeriods = [
    currentPeriod,
    ...normalizedPeriods.filter(period => period !== currentPeriod),
  ].filter(period => normalizedPeriods.includes(period))
  const queue = []
  orderedYears.forEach(year => {
    orderedPeriods.forEach(period => {
      if (year === currentTime && period === currentPeriod) return
      queue.push({
        filters: {
          commodity,
          time: year,
          period,
          ...(filters.scope ? { scope: String(filters.scope) } : {}),
        },
        ids: requestedIds,
      })
    })
  })
  if (!queue.length) return Promise.resolve({ status: 'completed', total: 0, completed: 0, failed: 0 })

  const generation = commodityPrefetchGeneration
  commodityPrefetchQueue = queue
  commodityPrefetchStats = { total: queue.length, completed: 0, failed: 0 }
  const promise = new Promise(resolve => { commodityPrefetchResolve = resolve })
  wakeCommodityPrefetch(generation, delay)
  return promise
}

export async function loadDashboardCharts(filters = {}, { refresh = false, ids = [] } = {}) {
  const requestedIds = normalizeIds(ids)
  const key = dashboardRequestKey(filters, requestedIds)
  // Read only the active snapshot. Full IndexedDB hydration continues in the
  // background and can never delay this request or overwrite a newer response.
  if (!refresh && typeof indexedDB !== 'undefined' && !payloadCache.has(key)) await restorePersistentPayload(key)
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
