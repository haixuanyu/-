export function formatNumber(value, options = {}) {
  const number = Number(value)
  if (!Number.isFinite(number)) return '—'
  const {
    maximumFractionDigits = 0,
    minimumFractionDigits = 0,
    compact = false,
    unit = '',
  } = options
  const formatted = new Intl.NumberFormat('zh-CN', {
    notation: compact ? 'compact' : 'standard',
    maximumFractionDigits,
    minimumFractionDigits,
  }).format(number)
  return `${formatted}${unit}`
}

export function formatPercent(value, digits = 1) {
  return formatNumber(value, {
    maximumFractionDigits: digits,
    minimumFractionDigits: digits,
    unit: '%',
  })
}
