/**
 * 能源价格布林带数据 — 基于真实月度价格
 * WTI 原油: 2024.01-2026.07 (31 个月)
 * 天然气 HH: 季度数据插值
 * 动力煤: 秦皇岛 Q5500 平仓价
 */

// 生成月份标签
function genMonths(startYear, startMonth, count) {
  const arr = []
  for (let i = 0; i < count; i++) {
    const y = startYear + Math.floor((startMonth - 1 + i) / 12)
    const m = String(((startMonth - 1 + i) % 12) + 1).padStart(2, '0')
    arr.push(`${y}.${m}`)
  }
  return arr
}

// WTI 原油现货月均价 (美元/桶) — 来源: EIA STEO / YCharts / IndexMundi
const wtiRaw = [
  // 2024 (EIA 月均)
  73.55, 76.87, 80.58, 84.54, 79.15, 78.89,
  80.62, 74.83, 69.45, 71.25, 69.87, 70.12,
  // 2025 (YCharts/IndexMundi 月均)
  75.65, 71.54, 68.24, 63.61, 62.20, 67.49,
  68.38, 64.86, 63.98, 60.85, 60.04, 58.04,
  // 2026 (Macrotrends/YCharts)
  60.28, 64.57, 91.38, 100.90, 97.62, 70.56, 79.20,
]

// 天然气 Henry Hub 月均价估算 ($/MMBtu) — 基于 EIA STEO 季度数据
const ngRaw = [
  // 2024
  3.18, 2.62, 1.95, 1.85, 2.12, 2.54,
  2.30, 2.15, 2.38, 2.52, 2.81, 3.07,
  // 2025
  4.30, 4.20, 3.95, 3.30, 3.15, 3.12,
  3.00, 3.05, 3.04, 3.60, 3.75, 4.26,
  // 2026 (EIA Jan 2026 STEO: 年均 $3.46)
  3.50, 3.40, 3.48, 3.30, 3.25, 3.35, 3.40,
]

// 动力煤 秦皇岛 Q5500 平仓价 (元/吨)
const coalRaw = [
  // 2024
  920, 930, 880, 820, 860, 870,
  850, 840, 860, 870, 840, 800,
  // 2025
  760, 740, 720, 690, 650, 620,
  650, 700, 760, 800, 832, 690,
  // 2026
  680, 706, 750, 820, 848, 860, 835,
]

const oilMonths = genMonths(2024, 1, wtiRaw.length)

// 布林带计算
function bollinger(raw, dates, period = 5) {
  const ma = []
  const upper = []
  const lower = []
  for (let i = 0; i < raw.length; i++) {
    const start = Math.max(0, i - period + 1)
    const slice = raw.slice(start, i + 1)
    const avg = slice.reduce((a, b) => a + b, 0) / slice.length
    const std = Math.sqrt(slice.reduce((s, v) => s + (v - avg) ** 2, 0) / slice.length)
    ma.push(+avg.toFixed(2))
    upper.push(+(avg + 2 * std).toFixed(2))
    lower.push(+(avg - 2 * std).toFixed(2))
  }
  return { dates, values: raw.map(v => +v.toFixed(2)), ma, upper, lower }
}

export const crudeOil = {
  name: '原油 (WTI)',
  unit: '美元/桶',
  ...bollinger(wtiRaw, oilMonths),
}

export const naturalGas = {
  name: '天然气 (HH)',
  unit: '美元/百万英热',
  ...bollinger(ngRaw, oilMonths),
}

export const coal = {
  name: '动力煤 (秦皇岛)',
  unit: '元/吨',
  ...bollinger(coalRaw, oilMonths),
}
