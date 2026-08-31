export function modulo(value, length) {
  return ((value % length) + length) % length
}

export function buildArcTransition(slots, delta, labels) {
  // The arc controls keep the full filter option objects so the click handler
  // can update both label and value. Ghost buttons only need their display
  // text; passing the objects through would make Vue render JSON-like values
  // during the wrap animation instead of the label (for example, {"label":"2024"}).
  const displayLabels = labels.map((item) => {
    if (item && typeof item === 'object' && 'label' in item) return String(item.label)
    return item == null ? '' : String(item)
  })
  const count = displayLabels.length
  const rawTargets = slots.map((slot) => slot + delta)
  const finalSlots = rawTargets.map((slot) => modulo(slot, count))
  const wrappedIndexes = rawTargets
    .map((slot, itemIndex) => ({ slot, itemIndex }))
    .filter(({ slot }) => slot < 0 || slot >= count)
  const wrappedSet = new Set(wrappedIndexes.map(({ itemIndex }) => itemIndex))
  const startSlots = slots.map((slot, itemIndex) => (
    wrappedSet.has(itemIndex) ? finalSlots[itemIndex] - delta : slot
  ))
  const ghosts = wrappedIndexes.map(({ slot, itemIndex }) => ({
    label: displayLabels[itemIndex],
    slot: slots[itemIndex],
    targetSlot: slot,
  }))

  return { finalSlots, startSlots, ghosts }
}
