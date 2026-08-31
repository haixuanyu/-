// Compatibility fixture for standalone chart-option tests.  The production
// dashboard never imports this module; live cards require backend metadata and
// render an explicit no-data state instead of synthesizing a local series.
import { crudeOil, naturalGas, coal } from './energyPrice.js'
import { soybean, corn, months2025 } from './agriculture.js'

const ironOreValues = [
  930, 945, 910, 885, 902, 920, 960, 948, 915, 890, 875, 900,
  860, 842, 835, 810, 798, 820, 845, 870, 855, 830, 812, 840,
  860, 875, 902, 930, 918, 905, 892,
]

const ironOreDates = crudeOil.dates.slice(0, ironOreValues.length)

export const commoditySeries = {
  crude_oil: { ...crudeOil, label: '原油', unit: '美元/桶' },
  natural_gas: { ...naturalGas, label: '天然气', unit: '美元/百万英热' },
  coal: { ...coal, label: '动力煤', unit: '元/吨' },
  soybean: { dates: months2025, values: soybean.price, label: '大豆', unit: '元/吨' },
  corn: { dates: months2025, values: corn.price, label: '玉米', unit: '元/吨' },
  iron_ore: { dates: ironOreDates, values: ironOreValues, label: '铁矿石', unit: '元/吨' },
}

export function getSeries(value) {
  return commoditySeries[value] || commoditySeries.corn
}

export function getYearSlice(series, year) {
  const prefix = `${year}.`
  const indices = series.dates
    .map((date, index) => String(date).startsWith(prefix) ? index : -1)
    .filter(index => index >= 0)

  if (indices.length < 3) return { ...series, selectedYearAvailable: false }
  const start = indices[0]
  const end = indices[indices.length - 1] + 1
  const slice = {
    ...series,
    dates: series.dates.slice(start, end),
    values: series.values.slice(start, end),
    selectedYearAvailable: true,
  }
  if (series.ma) slice.ma = series.ma.slice(start, end)
  if (series.upper) slice.upper = series.upper.slice(start, end)
  if (series.lower) slice.lower = series.lower.slice(start, end)
  return slice
}

export function aggregateSeries(series, period = 'month') {
  if (period === 'month') return { ...series, dates: [...series.dates], values: [...series.values] }

  const groups = new Map()
  series.dates.forEach((date, index) => {
    const [yearText, monthText] = String(date).split('.')
    const year = Number(yearText)
    const month = Number(monthText)
    if (!Number.isFinite(year) || !Number.isFinite(month)) return
    const key = period === 'quarter'
      ? `${year}.Q${Math.ceil(month / 3)}`
      : String(year)
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(Number(series.values[index]) || 0)
  })

  const dates = [...groups.keys()]
  const values = dates.map(key => {
    const valuesForPeriod = groups.get(key)
    return valuesForPeriod.reduce((sum, value) => sum + value, 0) / Math.max(valuesForPeriod.length, 1)
  })
  const stats = rollingStats(values)
  return {
    ...series,
    dates,
    values,
    ma: stats.ma,
    upper: stats.upper,
    lower: stats.lower,
    selectedYearAvailable: true,
  }
}

export function rollingStats(values, period = 5) {
  const ma = []
  const upper = []
  const lower = []
  const z = []
  for (let i = 0; i < values.length; i += 1) {
    const start = Math.max(0, i - period + 1)
    const sample = values.slice(start, i + 1)
    const avg = sample.reduce((sum, value) => sum + value, 0) / sample.length
    const variance = sample.reduce((sum, value) => sum + (value - avg) ** 2, 0) / sample.length
    const std = Math.sqrt(variance)
    ma.push(avg)
    upper.push(avg + 2 * std)
    lower.push(avg - 2 * std)
    z.push(std > 1e-9 ? (values[i] - avg) / std : 0)
  }
  return { ma, upper, lower, z }
}

export function latestDeviation(series) {
  const stats = rollingStats(series.values)
  const latest = stats.z[stats.z.length - 1] || 0
  const windowStart = Math.max(0, stats.z.length - 6)
  const sparkline = series.values.slice(windowStart)
  return {
    ...series,
    z: latest,
    sparkline,
    abnormal: Math.abs(latest) >= 2,
    trend: series.values.length > 1 ? series.values.at(-1) - series.values.at(-2) : 0,
  }
}
