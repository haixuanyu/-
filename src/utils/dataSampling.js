export const DEFAULT_MAX_CHART_POINTS = 1500

function finite(value) {
  return Number.isFinite(Number(value)) ? Number(value) : null
}

export function largestTriangleIndices(values, maxPoints) {
  const length = values.length
  if (length <= maxPoints || maxPoints < 3) return Array.from({ length }, (_, index) => index)

  const sampled = [0]
  const every = (length - 2) / (maxPoints - 2)
  let previousIndex = 0

  for (let bucket = 0; bucket < maxPoints - 2; bucket += 1) {
    const averageStart = Math.floor((bucket + 1) * every) + 1
    const averageEnd = Math.min(Math.floor((bucket + 2) * every) + 1, length)
    const averageRange = Math.max(averageEnd - averageStart, 1)
    let averageX = 0
    let averageY = 0
    for (let index = averageStart; index < averageEnd; index += 1) {
      averageX += index
      averageY += finite(values[index]) ?? 0
    }
    averageX /= averageRange
    averageY /= averageRange

    const rangeStart = Math.floor(bucket * every) + 1
    const rangeEnd = Math.min(Math.floor((bucket + 1) * every) + 1, length - 1)
    let maxArea = -1
    let selectedIndex = rangeStart
    const ax = previousIndex
    const ay = finite(values[previousIndex]) ?? 0
    for (let index = rangeStart; index < rangeEnd; index += 1) {
      const candidateY = finite(values[index]) ?? 0
      const area = Math.abs((ax - averageX) * (candidateY - ay) - (ax - index) * (averageY - ay)) * 0.5
      if (area > maxArea) {
        maxArea = area
        selectedIndex = index
      }
    }
    sampled.push(selectedIndex)
    previousIndex = selectedIndex
  }

  sampled.push(length - 1)
  return sampled
}

export function downsampleSeries(series, maxPoints = DEFAULT_MAX_CHART_POINTS) {
  if (!series || !Array.isArray(series.values) || series.values.length <= maxPoints) return series
  const indices = largestTriangleIndices(series.values, maxPoints)
  const sampled = { ...series }
  Object.entries(series).forEach(([key, value]) => {
    if (Array.isArray(value) && value.length === series.values.length) {
      sampled[key] = indices.map(index => value[index])
    }
  })
  return sampled
}

export function downsamplePoints(points, maxPoints = DEFAULT_MAX_CHART_POINTS) {
  if (!Array.isArray(points) || points.length <= maxPoints) return points
  const values = points.map(point => Array.isArray(point) ? point[1] : point?.value)
  return largestTriangleIndices(values, maxPoints).map(index => points[index])
}

const CHART_ANCHORS = {
  C01: ['values'],
  C02: ['values', 'mom'],
  C04: ['z'],
  C05: ['net', 'imports'],
  C06: ['supply', 'values'],
  C10: ['values', 'netImport'],
  C12: ['index', 'values'],
  C14: ['z', 'values'],
  C15: ['energy', 'food'],
  C16: ['price', 'temperatureZ', 'precipitationZ', 'weather'],
  C18: ['composite', 'values'],
}

/**
 * Sample a chart payload with one shared LTTB index so dates and every
 * aligned metric remain positionally consistent.
 */
export function downsampleChartPayload(chartId, payload, maxPoints = DEFAULT_MAX_CHART_POINTS) {
  if (!payload || !CHART_ANCHORS[chartId]) return payload
  const anchor = CHART_ANCHORS[chartId]
    .map(key => payload[key])
    .find(value => Array.isArray(value) && value.length)
  if (!anchor || anchor.length <= maxPoints) return payload

  const numericAnchor = anchor.map((value) => {
    if (Array.isArray(value)) return value[1]
    if (value && typeof value === 'object') return value.value
    return value
  })
  const indices = largestTriangleIndices(numericAnchor, maxPoints)
  const sampled = { ...payload }
  Object.entries(payload).forEach(([key, value]) => {
    if (Array.isArray(value) && value.length === anchor.length) {
      sampled[key] = indices.map(index => value[index])
    }
  })
  return sampled
}

export function chartPointBudget(element) {
  const width = Math.max(0, Number(element?.clientWidth) || 0)
  const dpr = typeof window !== 'undefined' ? Number(window.devicePixelRatio) || 1 : 1
  return Math.min(1500, Math.max(300, Math.round(width * dpr)))
}
