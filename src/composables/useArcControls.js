import { computed, onUnmounted, ref, unref, watch } from 'vue'
import { buildArcTransition } from '../utils/arcMotion.js'

const ARC_POSITIONS = {
  left: [
    { x: 98, y: 72 },
    { x: 65, y: 166 },
    { x: 58, y: 260 },
    { x: 65, y: 354 },
    { x: 98, y: 448 },
  ],
  right: [
    { x: 151, y: 72 },
    { x: 186, y: 166 },
    { x: 192, y: 260 },
    { x: 186, y: 354 },
    { x: 151, y: 448 },
  ],
}

function buildArcPositions(side, count) {
  if (count === 5) return ARC_POSITIONS[side]
  if (count <= 0) return []
  if (count === 1) return side === 'left' ? [{ x: 58, y: 260 }] : [{ x: 192, y: 260 }]

  const positions = []
  const startY = 72
  const endY = 448
  const centerX = side === 'left' ? 58 : 192
  const edgeX = side === 'left' ? 98 : 151
  for (let index = 0; index < count; index += 1) {
    const ratio = index / (count - 1)
    const curve = Math.abs((ratio * 2) - 1) ** 2.5
    positions.push({
      x: side === 'left' ? centerX + (edgeX - centerX) * curve : centerX - (centerX - edgeX) * curve,
      y: startY + (endY - startY) * ratio,
    })
  }
  return positions
}

function optionList(options) {
  const value = unref(options)
  return Array.isArray(value) ? value : []
}

function circularSlot(length, value) {
  return length ? ((value % length) + length) % length : 0
}

export function useArcControls({ timeOptions, commodityOptions, selectedTime, selectedCommodity, setTime, setCommodity, isTimeAvailable }) {
  const timeControlIndex = ref(0)
  const timeControlSlots = ref([])
  const timeControlMoving = ref(false)
  const timeControlGhosts = ref([])
  const timePendingIndex = ref(null)
  const commodityIndex = ref(0)
  const commoditySlots = ref([])
  const commodityMoving = ref(false)
  const commodityGhosts = ref([])
  const commodityPendingIndex = ref(null)
  const commodityLabels = computed(() => optionList(commodityOptions).map(item => item.label))
  const controlTimers = new Set()
  const controlFrames = new Set()
  let ghostId = 0
  let internalTimeSelection = null
  let internalCommoditySelection = null

  function syncTimeLayout() {
    const options = optionList(timeOptions)
    if (!options.length) {
      timeControlIndex.value = 0
      timeControlSlots.value = []
      timeControlGhosts.value = []
      return
    }
    const selectedValue = unref(selectedTime)?.value
    const selectedIndex = options.findIndex(item => item.value === selectedValue)
    const activeIndex = selectedIndex >= 0 ? selectedIndex : options.length - 1
    const centerSlot = Math.floor(options.length / 2)
    timeControlIndex.value = activeIndex
    timeControlSlots.value = options.map((_, index) => circularSlot(options.length, index - activeIndex + centerSlot))
    timeControlMoving.value = false
    timeControlGhosts.value = []
    timePendingIndex.value = null
  }

  watch(
    () => optionList(timeOptions).map(item => item.value).join('|'),
    syncTimeLayout,
    { immediate: true },
  )

  watch(() => unref(selectedTime)?.value, (value) => {
    if (internalTimeSelection === value) {
      internalTimeSelection = null
      return
    }
    if (!timeControlMoving.value) syncTimeLayout()
  })

  function syncCommodityLayout() {
    const options = optionList(commodityOptions)
    if (!options.length) {
      commodityIndex.value = 0
      commoditySlots.value = []
      commodityGhosts.value = []
      return
    }
    const selectedValue = unref(selectedCommodity)?.value
    const selectedIndex = options.findIndex(item => item.value === selectedValue)
    const activeIndex = selectedIndex >= 0 ? selectedIndex : Math.min(Math.floor(options.length / 2), options.length - 1)
    const centerSlot = Math.floor(options.length / 2)
    commodityIndex.value = activeIndex
    commoditySlots.value = options.map((_, index) => circularSlot(options.length, index - activeIndex + centerSlot))
    commodityMoving.value = false
    commodityGhosts.value = []
    commodityPendingIndex.value = null
  }

  watch(
    () => optionList(commodityOptions).map(item => item.value).join('|'),
    syncCommodityLayout,
    { immediate: true },
  )

  // Selections made in the workbench should also move the ring to the same
  // product.  Ring clicks mark their own update so the 0.56s arc animation is
  // not interrupted by this synchronisation watcher.
  watch(() => unref(selectedCommodity)?.value, (value) => {
    if (internalCommoditySelection === value) {
      internalCommoditySelection = null
      return
    }
    if (!commodityMoving.value) syncCommodityLayout()
  })

  function getArcButtonPosition(slot, side, optionCount = side === 'left' ? timeOptions.length : optionList(commodityOptions).length) {
    const positions = buildArcPositions(side, optionCount)
    if (!positions.length) return { display: 'none' }
    const centerSlot = Math.floor(positions.length / 2)
    const distanceFromCenter = Math.abs(slot - centerSlot)
    const visualStyle = {
      '--arc-scale': Math.max(0.8, 1.12 - distanceFromCenter * 0.14),
      opacity: distanceFromCenter === 0 ? 1 : Math.max(0.36, 0.66 - (distanceFromCenter - 1) * 0.22),
      zIndex: String(10 - Math.min(distanceFromCenter, 5)),
    }
    const first = positions[0]
    const second = positions[1]
    const last = positions[positions.length - 1]
    const previous = positions[positions.length - 2]

    if (slot < 0) {
      const distance = Math.abs(slot)
      return {
        ...visualStyle,
        left: `${first.x + (first.x - second.x) * distance}px`,
        top: `${first.y - (second.y - first.y) * distance}px`,
      }
    }
    if (slot >= positions.length) {
      const distance = slot - positions.length + 1
      return {
        ...visualStyle,
        left: `${last.x + (last.x - previous.x) * distance}px`,
        top: `${last.y + (last.y - previous.y) * distance}px`,
      }
    }
    return {
      ...visualStyle,
      left: `${positions[slot].x}px`,
      top: `${positions[slot].y}px`,
    }
  }

  function scheduleFrame(callback) {
    const frameId = requestAnimationFrame(() => {
      controlFrames.delete(frameId)
      callback()
    })
    controlFrames.add(frameId)
  }

  function selectControlItem(index, options, slots, activeIndex, moving, ghosts, pendingIndex) {
    if (moving.value) {
      pendingIndex.value = index
      return
    }
    const centerSlot = Math.floor(options.length / 2)
    const clickedSlot = slots.value[index]
    const delta = centerSlot - clickedSlot
    activeIndex.value = index
    if (delta === 0) return

    const transition = buildArcTransition(slots.value, delta, options)
    ghosts.value = transition.ghosts.map((ghost) => ({ ...ghost, id: ++ghostId }))
    slots.value = transition.startSlots

    scheduleFrame(() => {
      moving.value = true
      scheduleFrame(() => {
        slots.value = transition.finalSlots
        ghosts.value = ghosts.value.map((ghost) => ({ ...ghost, slot: ghost.targetSlot }))
      })
    })

    const timeoutId = window.setTimeout(() => {
      moving.value = false
      ghosts.value = []
      controlTimers.delete(timeoutId)
      const queuedIndex = pendingIndex.value
      pendingIndex.value = null
      if (queuedIndex !== null && queuedIndex !== activeIndex.value) {
        selectControlItem(queuedIndex, options, slots, activeIndex, moving, ghosts, pendingIndex)
      }
    }, 620)
    controlTimers.add(timeoutId)
  }

  function selectControlTime(index) {
    const options = optionList(timeOptions)
    if (!options.length || !options[index]) return
    if (typeof isTimeAvailable === 'function' && !isTimeAvailable(options[index].value)) return
    internalTimeSelection = options[index].value
    setTime(index)
    selectControlItem(index, options, timeControlSlots, timeControlIndex, timeControlMoving, timeControlGhosts, timePendingIndex)
  }

  function selectControlCommodity(index) {
    const options = optionList(commodityOptions)
    if (!options.length || !options[index]) return
    internalCommoditySelection = options[index].value
    setCommodity(index)
    selectControlItem(index, options, commoditySlots, commodityIndex, commodityMoving, commodityGhosts, commodityPendingIndex)
  }

  onUnmounted(() => {
    controlTimers.forEach(timerId => clearTimeout(timerId))
    controlTimers.clear()
    controlFrames.forEach(frameId => cancelAnimationFrame(frameId))
    controlFrames.clear()
  })

  return {
    timeControlOptions: timeOptions.map(item => item.label),
    timeControlValues: timeOptions.map(item => item.value),
    timeControlIndex,
    timeControlSlots,
    timeControlMoving,
    timeControlGhosts,
    commodityOptions: commodityLabels,
    commodityIndex,
    commoditySlots,
    commodityMoving,
    commodityGhosts,
    getArcButtonPosition,
    selectControlTime,
    selectControlCommodity,
  }
}
