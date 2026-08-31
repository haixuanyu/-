const MAX_UPDATES_PER_FRAME = 2
const IDLE_MAX_UPDATES_PER_FRAME = 3
const MAX_FRAME_BUDGET_MS = 8
const IDLE_FRAME_BUDGET_MS = 10

const queuedByOwner = new Map()
const queue = []
let frameHandle = null

function now() {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
}

function requestFrame(callback) {
  if (typeof requestAnimationFrame === 'function') return requestAnimationFrame(callback)
  return setTimeout(() => callback(now()), 0)
}

function cancelFrame(handle) {
  if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(handle)
  else clearTimeout(handle)
}

function scheduleFrame() {
  if (frameHandle !== null || !queue.length) return
  frameHandle = requestFrame(flushFrame)
}

function settle(record, value) {
  record.resolvers.splice(0).forEach(resolve => resolve(value))
}

function inputIsPending() {
  try {
    return Boolean(
      typeof navigator !== 'undefined'
      && navigator.scheduling
      && typeof navigator.scheduling.isInputPending === 'function'
      && navigator.scheduling.isInputPending({ includeContinuous: true }),
    )
  } catch {
    return false
  }
}

function frameLimits() {
  // Keep the deterministic, conservative limit outside a real browser (it is
  // also useful for SSR/tests).  A visible browser frame can safely process a
  // third light chart when there is no pending pointer/keyboard input.
  const browserFrame = typeof window !== 'undefined'
  const pending = inputIsPending()
  if (browserFrame && !pending) {
    return { maxUpdates: IDLE_MAX_UPDATES_PER_FRAME, budgetMs: IDLE_FRAME_BUDGET_MS }
  }
  return { maxUpdates: MAX_UPDATES_PER_FRAME, budgetMs: MAX_FRAME_BUDGET_MS }
}

function flushFrame() {
  frameHandle = null
  const startedAt = now()
  const { maxUpdates, budgetMs } = frameLimits()
  let completed = 0

  while (queue.length && completed < maxUpdates) {
    if (completed > 0 && now() - startedAt >= budgetMs) break
    if (completed > 0 && inputIsPending()) break
    const record = queue[0]
    if (completed > 0 && record.heavy) break
    queue.shift()
    if (queuedByOwner.get(record.owner) !== record) continue
    queuedByOwner.delete(record.owner)
    let result = null
    try {
      result = record.run()
    } catch {
      result = null
    }
    if (result && typeof result.then === 'function') {
      // Do not hold the global queue behind ECharts' next-frame promise. The
      // chart owns its own sequence guard; allowing the next light charts to
      // start now shortens the batch tail while preserving cancellation.
      Promise.resolve(result)
        .then(value => settle(record, value))
        .catch(() => settle(record, null))
      completed += 1
      if (record.heavy) break
      continue
    }
    settle(record, result)
    completed += 1
    if (record.heavy) break
  }

  scheduleFrame()
}

/**
 * Coalesce updates for one chart and spread dashboard work across frames.
 * Every caller is resolved, while only the newest pending callback executes.
 */
export function enqueueChartUpdate(owner, run, { heavy = false } = {}) {
  return new Promise((resolve) => {
    const existing = queuedByOwner.get(owner)
    if (existing) {
      existing.run = run
      existing.heavy = heavy
      existing.resolvers.push(resolve)
      return
    }
    const record = { owner, run, heavy, resolvers: [resolve] }
    queuedByOwner.set(owner, record)
    queue.push(record)
    scheduleFrame()
  })
}

export function cancelChartUpdates(owner) {
  const record = queuedByOwner.get(owner)
  if (!record) return
  queuedByOwner.delete(owner)
  settle(record, null)
  if (!queuedByOwner.size && frameHandle !== null) {
    cancelFrame(frameHandle)
    frameHandle = null
  }
}
