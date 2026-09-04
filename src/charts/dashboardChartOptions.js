import {
  bestLag,
  chartBase,
  chartColors,
  chartText,
  chartVisual,
  CHART_LABEL_FONT_SIZE,
  clamp,
  densityTokens,
  directValueGraphic,
  formatChartValue,
  latestPointMark,
  normalizeIndex,
  pearson,
  tradeSeries,
  weatherSignal,
} from './dashboardChartData.js'
import { formatNumber } from '../utils/formatters.js'

function axisFor(base, data, density = 'standard', maxLabels) {
  const tokens = densityTokens(density)
  const dates = Array.isArray(data?.dates) ? data.dates : []
  const labelCount = maxLabels || tokens.maxAxisLabels
  const isOverview = data?.meta?.isOverview === true
  const hasSubYearDates = isOverview && dates.some((value) =>
    /^(\d{4})[./](\d{2}|Q[1-4])$/.test(String(value)),
  )
  const overviewFormatter = (value, index) => {
    const text = String(value ?? '')
    const match = /^(\d{4})[./](\d{2}|Q[1-4])$/.exec(text)
    if (!match) return text

    const resolvedIndex = Number.isInteger(index) ? index : dates.indexOf(value)
    const previous = resolvedIndex > 0 ? String(dates[resolvedIndex - 1] ?? '') : ''
    const previousYear = /^(\d{4})/.exec(previous)?.[1]
    return resolvedIndex <= 0 || previousYear !== match[1] ? match[1] : ''
  }
  return {
    ...base.xAxis,
    data: dates,
    axisLabel: {
      ...base.xAxis.axisLabel,
      fontSize: tokens.fontSize,
      hideOverlap: true,
      showMinLabel: true,
      showMaxLabel: true,
      formatter: hasSubYearDates
        ? overviewFormatter
        : density === 'compact'
        ? value => /^\d{4}\.\d{2}$/.test(String(value)) ? `${String(value).slice(-2)}月` : value
        : value => String(value).replace(/^(\d{4})\.(\d{2})$/, '$1.$2'),
      interval: hasSubYearDates ? 0 : Math.max(0, Math.ceil(dates.length / labelCount) - 1),
    },
  }
}

function legendFor(names, density = 'standard', extra = {}) {
  const tokens = densityTokens(density)
  return {
    data: names,
    bottom: 1,
    itemWidth: density === 'compact' ? 11 : 14,
    itemHeight: 7,
    itemGap: density === 'compact' ? 7 : 12,
    selectedMode: true,
    textStyle: { color: chartText.legend, fontSize: tokens.legendFontSize },
    ...extra,
  }
}

function directTooltip(data, options = {}) {
  const base = chartBase().tooltip
  const fallbackUnit = options.unit ?? data.unit ?? ''
  const coverageMap = {
    direct: '直接源数据',
    partial: '部分覆盖',
    frequencyFallback: '频率回退',
    snapshotFallback: '最近快照',
    annualFallback: '年度回退',
    demo: '演示数据',
  }
  const defaultFormatter = params => {
    const rows = Array.isArray(params) ? params : [params]
    if (!rows.length) return ''
    const heading = rows[0]?.axisValueLabel || rows[0]?.name || ''
    const body = rows.map(param => {
      const encodedIndex = Array.isArray(param.encode?.y) ? param.encode.y[0] : null
      const rawValue = encodedIndex != null && Array.isArray(param.value) ? param.value[encodedIndex] : param.value
      const numericValue = Array.isArray(rawValue) ? rawValue.at(-1) : rawValue
      const unit = options.units?.[param.seriesName] ?? fallbackUnit
      return `${param.marker || ''}${param.seriesName || '数值'}：${formatChartValue(numericValue, unit, options.maximumFractionDigits ?? 2)}`
    }).join('<br/>')
    const coverage = coverageMap[data.meta?.coverage] || data.meta?.coverage || ''
    const status = coverage ? `<br/><span style="color:#8faebe">数据状态：${coverage}</span>` : ''
    return `${heading ? `${heading}<br/>` : ''}${body}${status}`
  }
  return {
    ...base,
    trigger: options.trigger || 'axis',
    axisPointer: options.axisPointer || base.axisPointer,
    valueFormatter: (value, dataIndex) => {
      const unit = typeof fallbackUnit === 'function' ? fallbackUnit(dataIndex) : fallbackUnit
      return formatChartValue(value, unit, options.maximumFractionDigits ?? 2)
    },
    formatter: options.formatter || defaultFormatter,
    order: 'seriesDesc',
    className: 'dashboard-chart-tooltip',
  }
}

function directLine(name, values, color, options = {}) {
  const showSymbols = options.showSymbols ?? values.length <= 24
  return {
    name,
    type: 'line',
    data: values,
    smooth: options.smooth ?? 0.18,
    symbol: showSymbols ? 'circle' : 'none',
    symbolSize: showSymbols ? (options.symbolSize || chartVisual.symbol.normal) : 0,
    showSymbol: showSymbols,
    lineStyle: { color, width: options.width || chartVisual.line.primary, type: options.lineType || 'solid', opacity: options.opacity ?? 1 },
    itemStyle: { color },
    areaStyle: options.areaColor ? { color: options.areaColor } : undefined,
    markPoint: options.markLatest === false ? undefined : latestPointMark(values, options.unit || '', color),
    emphasis: { focus: 'series', lineStyle: { width: (options.width || chartVisual.line.primary) + 0.8 } },
  }
}

function zeroLine(label = '零线') {
  return {
    silent: true,
    symbol: 'none',
    label: { show: false, formatter: label },
    lineStyle: { color: 'rgba(207, 229, 241, 0.48)', width: 1.2 },
    data: [{ yAxis: 0 }],
  }
}

// The risk workspace uses compact small multiples. Hide the default ECharts
// value-grid lines there; otherwise its fallback light gray lines read as
// bright horizontal separators between the panels.
function hideRiskSplitLines() {
  return { show: false }
}

export function createDashboardChartOptionBuilder({
  filters,
  selectedCommodity,
  selectedPeriod,
  getSeries,
  getYearSlice,
  aggregateSeries,
  rollingStats,
}) {
  // The production dashboard only accepts backend payloads.  The optional
  // series helpers are kept as an explicit compatibility seam for the
  // standalone option-builder tests and older integrations; the live chart
  // component deliberately does not provide them, so an incomplete payload
  // can never fall through to synthetic client-side data.
  const hasLegacySeries = [getSeries, getYearSlice, aggregateSeries, rollingStats].every(
    helper => typeof helper === 'function',
  )

  function scopedSeries(key) {
    if (!hasLegacySeries) return { dates: [], values: [] }
    const source = getSeries(key)
    const scoped = selectedPeriod.value.value === 'year' ? source : getYearSlice(source, filters.time)
    return aggregateSeries(scoped, selectedPeriod.value.value)
  }

  function isSelectedCategory(row) {
    return row?.id === selectedCommodity.value.value || row?.name === selectedCommodity.value.label
  }

  function rankWithSelectedOnTop(rows, field) {
    const sorted = [...rows].sort((left, right) => Number(left[field]) - Number(right[field]))
    const selected = sorted.find(isSelectedCategory)
    return selected ? [...sorted.filter(row => row !== selected), selected] : sorted
  }

  function changeOptions(data, density) {
    const categoryRows = rankWithSelectedOnTop((Array.isArray(data.categoryRows) ? data.categoryRows : [])
      .filter(row => Number.isFinite(Number(row?.yoy)))
      .map(row => ({ ...row, yoy: Number(row.yoy) })), 'yoy')
    if (categoryRows.length) {
      const base = chartBase()
      const values = categoryRows.map(row => row.yoy)
      const limit = Math.max(1, Math.ceil(Math.max(...values.map(value => Math.abs(value))) * 1.22))
      return {
        ...base,
        title: { text: '最新可得同比 · 单期排名', left: 8, top: 2, textStyle: { color: '#a9c3d3', fontSize: density === 'compact' ? 8 : 9, fontWeight: 500 } },
        tooltip: {
          ...directTooltip(data, { trigger: 'item', unit: '%', maximumFractionDigits: 1 }),
          formatter: params => `${params.value[2]}<br/>同比：${Number(params.value[0]) >= 0 ? '+' : ''}${Number(params.value[0]).toFixed(1)}%<br/>统计期：${params.value[3] || '—'}`,
        },
        grid: { top: 24, right: 52, bottom: 24, left: 8, containLabel: true },
        xAxis: { type: 'value', min: -limit, max: limit, name: '同比 %', nameTextStyle: { color: chartText.axisName, fontSize: 9 }, axisLabel: { color: chartText.axis, fontSize: 8, formatter: value => `${value}%` }, splitLine: { lineStyle: { color: chartColors.grid } } },
        yAxis: { type: 'category', data: categoryRows.map(row => row.name), axisLabel: { color: chartText.legend, fontSize: densityTokens(density).fontSize, interval: 0 }, axisLine: { show: false }, axisTick: { show: false } },
        series: [
          {
            name: '同比引导线', type: 'bar', data: values, barWidth: 2, silent: true,
            itemStyle: { color: params => Number(params.value) >= 0 ? 'rgba(255,171,64,.65)' : 'rgba(68,138,255,.65)' },
            markLine: { ...zeroLine(), data: [{ xAxis: 0 }] },
          },
          {
            name: '同比', type: 'scatter', symbolSize: density === 'compact' ? 8 : 11,
            data: categoryRows.map((row, index) => ({
              value: [row.yoy, index, row.name, row.yoyDate],
              symbolSize: isSelectedCategory(row) ? (density === 'compact' ? 12 : 15) : (density === 'compact' ? 8 : 11),
              itemStyle: isSelectedCategory(row) ? { color: '#ffffff', borderColor: chartColors.primary, borderWidth: 3 } : undefined,
              label: { position: row.yoy < 0 ? 'left' : 'right', align: row.yoy < 0 ? 'right' : 'left', fontWeight: isSelectedCategory(row) ? 700 : 400 },
            })),
            itemStyle: { color: params => Number(params.value[0]) >= 0 ? chartColors.secondary : chartColors.cool, borderColor: '#eafcff', borderWidth: 1 },
            label: { show: true, position: 'right', distance: 5, color: chartColors.text, fontSize: densityTokens(density).fontSize, formatter: params => `${Number(params.value[0]) >= 0 ? '+' : ''}${Number(params.value[0]).toFixed(1)}%` },
            emphasis: { focus: 'series', scale: 1.3 },
          },
        ],
      }
    }
    // A backend payload is authoritative.  If the backend supplied the
    // response metadata, never reach into the legacy client-side series to
    // manufacture a comparison baseline for an incomplete snapshot.
    const full = data?.meta
      ? {
          dates: Array.isArray(data.dates) ? data.dates : [],
          values: Array.isArray(data.values) ? data.values : [],
        }
      : getSeries(selectedCommodity.value.value)
    const byDate = new Map(full.dates.map((date, index) => [String(date), full.values[index]]))
    const mom = Array.isArray(data.mom)
      ? data.mom
      : data.values.map((value, index) => index === 0 ? null : ((value / data.values[index - 1]) - 1) * 100)
    const yoy = Array.isArray(data.yoy)
      ? data.yoy
      : data.dates.map((date, index) => {
        const [year, month] = String(date).split('.')
        const previous = byDate.get(`${Number(year) - 1}.${month}`)
        return previous ? ((data.values[index] / previous) - 1) * 100 : null
      })
    const base = chartBase()
    return {
      ...base,
      tooltip: directTooltip(data, { unit: '%', maximumFractionDigits: 1 }),
      legend: legendFor(['环比', '同比'], density),
      graphic: directValueGraphic(yoy, '%', density, { maximumFractionDigits: 1 }),
      grid: { ...base.grid, top: density === 'compact' ? 24 : 30, left: density === 'compact' ? 30 : 36, right: 22 },
      xAxis: axisFor(base, data, density),
      yAxis: { ...base.yAxis, name: '%', nameTextStyle: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE } },
      series: [
        { name: '环比', type: 'bar', data: mom, barMaxWidth: densityTokens(density).barWidth, itemStyle: { color: params => Number(params.value) >= 0 ? chartColors.primary : chartColors.secondary, borderRadius: params => Number(params.value) >= 0 ? [3, 3, 0, 0] : [0, 0, 3, 3] }, markLine: zeroLine() },
        directLine('同比', yoy, chartColors.primary, { unit: '%', width: 2.1 }),
      ],
    }
  }

  function priceOptions(data, { band = false, density = 'standard' } = {}) {
    const base = chartBase()
    const rangeValues = [...data.values, ...(band ? [...data.lower, ...data.upper] : [])].filter(value => Number.isFinite(Number(value))).map(Number)
    const low = Math.min(...rangeValues)
    const high = Math.max(...rangeValues)
    const padding = Math.max((high - low) * 0.14, Math.abs((high + low) / 2) * 0.025, 1)
    const maxMagnitude = Math.max(Math.abs(low), Math.abs(high))
    const axisStep = maxMagnitude >= 1000 ? 10 : maxMagnitude >= 100 ? 2 : maxMagnitude >= 10 ? 0.5 : 0.1
    // Decimal step multiplication can produce values such as
    // `0.6000000000000001`. Keep the numeric bounds rounded as well as the
    // labels so ECharts cannot leak the binary floating-point residue into
    // axis layout or its accessibility snapshot.
    const axisFractionDigits = axisStep < 1 ? 1 : 0
    const roundAxisValue = value => Number(Number(value).toFixed(Math.max(axisFractionDigits, 6)))
    const axisMin = Number.isFinite(low) ? roundAxisValue(Math.floor((low - padding) / axisStep) * axisStep) : undefined
    const axisMax = Number.isFinite(high) ? roundAxisValue(Math.ceil((high + padding) / axisStep) * axisStep) : undefined
    const values = Array.isArray(data.values) ? data.values : []
    const latestIndex = values.map(value => value != null && Number.isFinite(Number(value))).lastIndexOf(true)
    const latestValue = latestIndex >= 0 ? Number(values[latestIndex]) : null
    const previousValue = latestIndex > 0 ? Number(values[latestIndex - 1]) : null
    const latestChange = Number.isFinite(latestValue) && Number.isFinite(previousValue) && previousValue !== 0
      ? (latestValue / previousValue - 1) * 100
      : null
    const summaryText = !band && latestValue != null
      ? `最新 ${formatChartValue(latestValue, data.unit, 2)} · 环比 ${latestChange == null ? '—' : `${latestChange >= 0 ? '+' : ''}${latestChange.toFixed(1)}%`}`
      : ''
    const series = [directLine('价格', data.values, chartColors.primary, { unit: data.unit, width: 2.5, areaColor: 'rgba(0, 229, 255, 0.075)' })]
    if (band) {
      series.push(
        { name: '区间基线', type: 'line', data: data.lower, stack: 'band', lineStyle: { color: 'transparent' }, symbol: 'none', areaStyle: { color: 'transparent' }, tooltip: { show: false }, silent: true },
        { name: '波动区间', type: 'line', data: data.upper.map((value, index) => value == null || data.lower?.[index] == null ? null : value - data.lower[index]), stack: 'band', lineStyle: { color: 'transparent' }, symbol: 'none', areaStyle: { color: 'rgba(98, 184, 195, 0.12)' }, tooltip: { show: false }, silent: true },
        { name: '上轨', type: 'line', data: data.upper, lineStyle: { color: 'rgba(98, 184, 195, 0.55)', type: 'dashed', width: 1 }, symbol: 'none' },
        { name: '下轨', type: 'line', data: data.lower, lineStyle: { color: 'rgba(98, 184, 195, 0.55)', type: 'dashed', width: 1 }, symbol: 'none' },
      )
    } else {
      // A missing moving-average metric must not prevent the real price
      // series from rendering.  Keep the secondary line empty instead of
      // substituting a client-side synthetic series.
      const movingAverage = Array.isArray(data.ma) ? data.ma : data.values.map(() => null)
      series.push(directLine('移动平均（5期）', movingAverage, chartColors.secondary, { unit: data.unit, width: 1.35, lineType: 'dashed', showSymbols: false, markLatest: false, opacity: 0.86 }))
    }
    return {
      ...base,
      title: summaryText ? { text: summaryText, left: 8, top: 2, width: '58%', textStyle: { color: '#a9c3d3', fontSize: density === 'compact' ? 8 : 9, fontWeight: 500, overflow: 'truncate' }, ellipsis: '…' } : undefined,
      tooltip: directTooltip(data),
      graphic: band ? directValueGraphic(data.values, data.unit, density) : [],
      legend: legendFor(series.filter(item => !item.silent).map(item => item.name), density),
      grid: { ...base.grid, top: density === 'compact' ? 24 : 30, left: density === 'compact' ? 30 : 36, right: 22 },
      xAxis: axisFor(base, data, density),
      yAxis: {
        ...base.yAxis,
        scale: true,
        min: axisMin,
        max: axisMax,
        name: data.unit,
        nameLocation: 'middle',
        nameGap: 34,
        nameRotate: 90,
        nameTextStyle: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE },
        axisLabel: {
          ...base.yAxis.axisLabel,
          formatter: value => formatChartValue(value, '', axisFractionDigits),
        },
      },
      series,
    }
  }

  function anomalyOptions(data, density) {
    const base = chartBase()
    const selectedZ = (Array.isArray(data.selectedZ) ? data.selectedZ : Array.isArray(data.z) ? data.z : [])
      .map(value => value == null || !Number.isFinite(Number(value)) ? null : Number(value))
    const zValues = selectedZ.filter(value => value != null && Number.isFinite(Number(value))).map(Number)
    const limit = Math.max(3, Math.ceil(Math.max(...zValues.map(value => Math.abs(value)), 0) * 1.15))
    const points = selectedZ.map(value => {
      if (value == null || !Number.isFinite(Number(value))) return { value: null, symbolSize: 0 }
      const absolute = Math.abs(value)
      return { value: Number(value.toFixed(2)), symbolSize: absolute >= 2 ? 8 : absolute >= 1 ? 6 : 4, itemStyle: { color: absolute >= 2 ? chartColors.danger : absolute >= 1 ? chartColors.secondary : chartColors.primary } }
    })
    const latestRaw = selectedZ.at(-1)
    const latest = latestRaw == null || !Number.isFinite(Number(latestRaw)) ? null : Number(latestRaw)
    let persistentPeriods = 0
    for (let index = selectedZ.length - 1; index >= 0; index -= 1) {
      const value = Number(selectedZ[index])
      if (!Number.isFinite(value) || Math.abs(value) < 2) break
      persistentPeriods += 1
    }
    const latestText = latest == null
      ? '暂无足够历史样本'
      : Math.abs(latest) >= 2
        ? `当前异常（Z ${latest.toFixed(2)} · 连续 ${persistentPeriods} 期）`
        : `当前正常（Z ${latest.toFixed(2)}）`
    return {
      ...base,
      title: { text: latestText, left: 8, top: 2, width: '56%', textStyle: { color: latest != null && Math.abs(latest) >= 2 ? chartColors.danger : '#a9c3d3', fontSize: density === 'compact' ? 8 : 9, fontWeight: 500, overflow: 'truncate' }, ellipsis: '…' },
      tooltip: directTooltip(data, { unit: 'Z', maximumFractionDigits: 2 }),
      graphic: directValueGraphic(selectedZ, 'Z', density),
      grid: { ...base.grid, top: density === 'compact' ? 24 : 30, bottom: 26, left: density === 'compact' ? 30 : 36, right: 22 },
      xAxis: axisFor(base, data, density),
      yAxis: { ...base.yAxis, min: -limit, max: limit, interval: 1, name: 'Z-score', nameTextStyle: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE } },
      series: [{ name: `${selectedCommodity.value.label || '所选商品'} Z`, type: 'line', data: points, smooth: 0.22, lineStyle: { color: chartColors.primary, width: 2.1 }, areaStyle: { color: 'rgba(0, 229, 255, 0.055)' }, markPoint: latestPointMark(selectedZ, 'Z', chartColors.primary), markArea: { silent: true, data: [[{ yAxis: -1, itemStyle: { color: chartVisual.risk.safe } }, { yAxis: 1 }], [{ yAxis: 1, itemStyle: { color: chartVisual.risk.warning } }, { yAxis: 2 }], [{ yAxis: -2, itemStyle: { color: chartVisual.risk.warning } }, { yAxis: -1 }], [{ yAxis: 2, itemStyle: { color: chartVisual.risk.danger } }, { yAxis: limit }], [{ yAxis: -limit, itemStyle: { color: chartVisual.risk.danger } }, { yAxis: -2 }]] }, markLine: { silent: true, symbol: 'none', label: { color: '#6f899c', fontSize: 9, formatter: params => `${params.value > 0 ? '+' : ''}${params.value}` }, data: [{ yAxis: 2, lineStyle: { color: 'rgba(255, 82, 82, 0.52)', type: 'dashed' } }, { yAxis: 1, lineStyle: { color: 'rgba(255, 171, 64, 0.35)', type: 'dashed' } }, { yAxis: 0, lineStyle: { color: 'rgba(207,229,241,.28)' }, label: { show: false } }, { yAxis: -1, lineStyle: { color: 'rgba(255, 171, 64, 0.35)', type: 'dashed' } }, { yAxis: -2, lineStyle: { color: 'rgba(255, 82, 82, 0.52)', type: 'dashed' } }] } }],
    }
  }

  function tradeTrendOptions(data, density) {
    const rows = Array.isArray(data.imports) && Array.isArray(data.exports)
      ? data.imports.map((imports, index) => ({ imports, exports: data.exports[index], net: data.net?.[index] ?? imports - data.exports[index] }))
      : tradeSeries(data, selectedCommodity.value.value.length)
    const base = chartBase()
    const frequency = data.meta?.effectiveFrequency || data.meta?.frequency
    const frequencyLabel = frequency === 'annual' ? '年频' : frequency === 'quarterly' ? '季度' : frequency === 'monthly' ? '月频' : frequency || ''
    const imports = rows.map(item => Number(item.imports))
    const exports = rows.map(item => -Math.abs(Number(item.exports)))
    const net = rows.map(item => Number(item.net))
    return {
      ...base,
      title: frequencyLabel ? { text: `${frequencyLabel} · 进口向上 / 出口向下`, left: 8, top: 2, textStyle: { color: '#a9c3d3', fontSize: density === 'compact' ? 8 : 9, fontWeight: 500 } } : undefined,
      tooltip: {
        ...directTooltip(data),
        formatter: params => {
          const items = Array.isArray(params) ? params : [params]
          return `${items[0]?.axisValueLabel || ''}<br/>${items.map(item => `${item.marker}${item.seriesName}：${formatChartValue(Math.abs(Number(item.value)), data.unit)}`).join('<br/>')}`
        },
      },
      legend: legendFor(['进口', '出口'], density),
      graphic: directValueGraphic(net, data.unit || '', density),
      grid: { ...base.grid, top: density === 'compact' ? 24 : 30, left: density === 'compact' ? 30 : 36, right: 22 },
      xAxis: axisFor(base, data, density),
      yAxis: { ...base.yAxis, name: data.unit || '贸易量', nameTextStyle: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE }, axisLabel: { ...base.yAxis.axisLabel, formatter: value => formatNumber(Math.abs(value), { compact: true, maximumFractionDigits: 1 }) } },
      series: [
        { ...directLine('进口', imports, chartColors.primary, { unit: data.unit, width: 2.2, areaColor: 'rgba(0,229,255,.16)', showSymbols: false, markLatest: false }), markLine: zeroLine() },
        { ...directLine('出口', exports, chartColors.positive, { unit: data.unit, width: 2.6, areaColor: 'rgba(105,240,174,.16)', showSymbols: false, markLatest: false }), lineStyle: { color: chartColors.positive, width: 2.6, shadowBlur: 4, shadowColor: 'rgba(105,240,174,.32)' } },
      ],
    }
  }

  function supplyOptions(data, density) {
    const flowUnit = data.flowUnit || data.unit || ''
    const inventoryUnit = data.inventoryUnit || data.stockUnit || data.unit || ''
    const rows = Array.isArray(data.values) ? tradeSeries(data, 2) : []
    const supply = Array.isArray(data.supply)
      ? data.supply
      : rows.map((row, index) => Math.round(row.imports * (0.92 + (index % 4) * 0.02)))
    const demand = Array.isArray(data.demand)
      ? data.demand
      : rows.map((row, index) => Math.round(row.exports * (1.55 + (index % 3) * 0.04)))
    const stock = Array.isArray(data.stock)
      ? data.stock
      : rows.map((row, index) => Math.round(820 + row.net * 0.55 + index * 12))
    const latestSupply = Number(supply.at(-1))
    const latestDemand = Number(demand.at(-1))
    const supplyReference = Number.isFinite(Number(data.supplyReference)) ? Number(data.supplyReference) : supply.reduce((sum, value) => sum + Number(value || 0), 0) / Math.max(supply.length, 1)
    const demandReference = Number.isFinite(Number(data.demandReference)) ? Number(data.demandReference) : demand.reduce((sum, value) => sum + Number(value || 0), 0) / Math.max(demand.length, 1)
    const latestStock = Number(stock.at(-1))
    const validStock = stock.map(Number).filter(Number.isFinite)
    const inventoryPercentile = Number.isFinite(Number(data.inventoryPercentile))
      ? Number(data.inventoryPercentile)
      : validStock.length && Number.isFinite(latestStock) ? validStock.filter(value => value <= latestStock).length / validStock.length * 100 : 0
    const gap = Number.isFinite(Number(data.latestGap)) ? Number(data.latestGap) : latestSupply - latestDemand
    const balanceLabel = gap >= 0 ? '供给盈余' : '供给短缺'
    const maximum = Math.max(latestSupply, latestDemand, supplyReference, demandReference, 1) * 1.18
    const gaugeColor = inventoryPercentile >= 70 ? chartColors.danger : inventoryPercentile >= 40 ? chartColors.secondary : chartColors.positive
    const base = chartBase()
    return {
      ...base,
      title: { text: `${balanceLabel} ${gap >= 0 ? '+' : ''}${formatChartValue(gap, flowUnit, 1)}`, left: 8, top: 2, textStyle: { color: gap < 0 ? chartColors.danger : chartColors.positive, fontSize: density === 'compact' ? 8 : 9, fontWeight: 600 } },
      tooltip: {
        ...directTooltip(data, { trigger: 'item' }),
        formatter: params => {
          if (params.seriesType === 'gauge') return `库存水位<br/>历史百分位：${inventoryPercentile.toFixed(1)}%<br/>当前库存：${formatChartValue(latestStock, inventoryUnit)}`
          const index = Number(params.dataIndex) || 0
          const actual = index === 0 ? latestSupply : latestDemand
          const reference = index === 0 ? supplyReference : demandReference
          return `${params.name}<br/>当前：${formatChartValue(actual, flowUnit)}<br/>历史参考：${formatChartValue(reference, flowUnit)}`
        },
      },
      graphic: [
        { type: 'text', left: 8, bottom: 3, silent: true, style: { text: '白色刻度：历史参考', fill: chartText.muted, font: `${density === 'compact' ? 8 : 9}px sans-serif` } },
        { type: 'text', right: density === 'compact' ? '4%' : '6%', bottom: 4, silent: true, style: { text: '库存历史分位', fill: chartText.muted, font: `${density === 'compact' ? 8 : 9}px sans-serif`, textAlign: 'center' } },
      ],
      grid: { left: density === 'compact' ? 28 : 34, right: '36%', top: 34, bottom: 20, containLabel: true },
      xAxis: { type: 'value', min: 0, max: maximum, name: flowUnit, nameTextStyle: { color: chartText.axisName, fontSize: 8 }, axisLabel: { color: chartText.axis, fontSize: 8, formatter: value => formatNumber(value, { compact: true, maximumFractionDigits: 1 }) }, splitLine: { lineStyle: { color: chartColors.grid } } },
      yAxis: { type: 'category', data: ['供应', '需求'], axisLabel: { color: chartText.legend, fontSize: densityTokens(density).fontSize }, axisLine: { show: false }, axisTick: { show: false } },
      series: [
        { name: '当前水平', type: 'bar', data: [{ value: latestSupply, itemStyle: { color: chartColors.primary } }, { value: latestDemand, itemStyle: { color: '#7c9cff' } }], barWidth: density === 'compact' ? 9 : 13, showBackground: true, backgroundStyle: { color: 'rgba(163,207,224,.09)', borderRadius: 4 }, itemStyle: { borderRadius: 4 }, label: { show: true, position: 'right', color: chartColors.text, fontSize: 9, formatter: params => formatNumber(params.value, { compact: true, maximumFractionDigits: 1 }) } },
        { name: '历史参考', type: 'scatter', symbol: 'rect', symbolSize: [2, density === 'compact' ? 17 : 22], data: [[supplyReference, 0], [demandReference, 1]], itemStyle: { color: '#e9fcff' }, tooltip: { show: false }, silent: true },
        { name: '库存水位', type: 'gauge', center: ['83%', '49%'], radius: density === 'compact' ? '45%' : '51%', min: 0, max: 100, alignTicks: false, startAngle: 210, endAngle: -30, splitNumber: 4, progress: { show: true, width: density === 'compact' ? 8 : 11, itemStyle: { color: gaugeColor } }, axisLine: { lineStyle: { width: density === 'compact' ? 8 : 11, color: [[0.4, 'rgba(105,240,174,.18)'], [0.7, 'rgba(255,171,64,.22)'], [1, 'rgba(255,82,82,.22)']] } }, axisTick: { show: false }, splitLine: { show: false }, axisLabel: { show: false }, pointer: { show: false }, anchor: { show: false }, detail: { show: true, valueAnimation: false, offsetCenter: [0, '8%'], color: gaugeColor, fontSize: density === 'compact' ? 13 : 16, fontWeight: 700, formatter: value => `${Number(value).toFixed(1).replace(/\.0$/, '')}%` }, title: { show: true, offsetCenter: [0, '38%'], color: chartText.legend, fontSize: density === 'compact' ? 8 : 9 }, data: [{ value: inventoryPercentile }] },
      ],
    }
  }

  function rankingOptions(data, mode = 'import', density = 'standard') {
    const summary = Array.isArray(data.summaryRows) && data.summaryRows.length > 0
    const selectedRows = summary ? data.summaryRows : mode === 'import' ? data.importRows : data.exportRows
    if (!selectedRows?.length) {
      return noDataOptions({
        ...data,
        meta: { ...(data.meta || {}), coverage: 'unavailable', missingMetrics: [mode === 'import' ? 'imports' : 'exports'] },
      })
    }
    const rows = density === 'compact' ? selectedRows.slice(0, 5) : selectedRows
    const base = chartBase()
    const unit = summary ? data.unit || '贸易量' : '%'
    const normalizedUnit = String(unit).toLowerCase()
    const summaryMetricLabel = data.tradeMeasure === 'value'
      || (!data.tradeMeasure && /usd|dollar|人民币|美元|元/.test(normalizedUnit))
      ? '金额'
      : data.tradeMeasure === 'quantity'
        || !data.tradeMeasure
        ? '数量'
        : '贸易量'
    const valueLabel = value => summary
      ? formatNumber(value, { compact: true, maximumFractionDigits: 1 })
      : `${Number(value).toFixed(1)}%`
    const rankingSeries = {
      name: summary ? summaryMetricLabel : '占比',
      type: 'bar',
      data: rows.map(item => ({
        value: item.value,
        itemStyle: {
          color: summary ? item.direction === 'export' ? chartColors.positive : chartColors.primary : mode === 'import' ? chartColors.primary : chartColors.positive,
          borderRadius: [0, 3, 3, 0],
        },
      })).reverse(),
      barMaxWidth: densityTokens(density).barWidth,
      showBackground: true,
      backgroundStyle: { color: 'rgba(163, 207, 224, 0.055)', borderRadius: [0, 3, 3, 0] },
      label: { show: true, position: 'right', color: chartColors.text, fontSize: densityTokens(density).fontSize, formatter: params => valueLabel(params.value) },
      emphasis: { focus: 'series', itemStyle: { opacity: 1 } },
    }
    const partnerRows = summary ? (mode === 'import' ? data.importRows : data.exportRows) : []
    if (summary && density === 'expanded' && partnerRows?.length) {
      const partnerTotal = partnerRows.reduce((sum, item) => sum + Number(item.value || 0), 0) || 1
      const partnerParts = partnerRows.map(item => ({ ...item, share: Number(item.value) / partnerTotal * 100 }))
      return {
        ...base,
        tooltip: directTooltip(data, { unit, maximumFractionDigits: 2 }),
        title: [
          { text: '进出口总览', left: 8, top: 2, textStyle: { color: '#cfe5f1', fontSize: 10 } },
          { text: mode === 'import' ? '进口来源排名' : '出口目的排名', left: '43%', top: 2, textStyle: { color: '#cfe5f1', fontSize: 10 } },
        ],
        grid: [{ left: 8, top: 28, bottom: 24, width: '31%', containLabel: true }, { left: '43%', right: 58, top: 28, bottom: 20, containLabel: true }],
        xAxis: [
          { type: 'value', gridIndex: 0, name: unit, axisLabel: { color: '#9fb8ca', formatter: value => formatNumber(value, { compact: true }) }, splitLine: { lineStyle: { color: chartColors.grid } } },
          { type: 'value', gridIndex: 1, max: 100, axisLabel: { color: '#9fb8ca', formatter: value => `${value}%` }, splitLine: { lineStyle: { color: chartColors.grid } } },
        ],
        yAxis: [
          { type: 'category', gridIndex: 0, data: rows.map(item => item.name).reverse(), axisLabel: { color: '#bfd3df', interval: 0, hideOverlap: false }, axisLine: { show: false }, axisTick: { show: false } },
          { type: 'category', gridIndex: 1, data: partnerParts.map((item, index) => `${index + 1}. ${item.name}`).reverse(), axisLabel: { color: '#bfd3df', interval: 0, hideOverlap: false }, axisLine: { show: false }, axisTick: { show: false } },
        ],
        series: [rankingSeries, {
          name: mode === 'import' ? '进口来源' : '出口目的', type: 'bar', xAxisIndex: 1, yAxisIndex: 1,
          data: partnerParts.map(item => item.share).reverse(), barMaxWidth: 14, showBackground: true,
          backgroundStyle: { color: 'rgba(163, 207, 224, 0.055)' }, itemStyle: { color: mode === 'import' ? chartColors.primary : chartColors.positive, borderRadius: [0, 3, 3, 0] },
          label: { show: true, position: 'right', color: chartColors.text, formatter: params => `${Number(params.value).toFixed(1)}%` },
        }],
      }
    }
    const displayRows = [...rows].reverse()
    return {
      ...base,
      tooltip: directTooltip(data, { unit, maximumFractionDigits: summary ? 2 : 1, axisPointer: { type: 'shadow' } }),
      grid: { top: 8, right: 58, bottom: 12, left: density === 'compact' ? 12 : 18, containLabel: true },
      xAxis: { type: 'value', name: summary ? unit : '', max: summary ? undefined : Math.max(40, Math.ceil(rows[0]?.value / 10) * 10), nameTextStyle: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE }, axisLabel: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE, formatter: value => summary ? formatNumber(value, { compact: true, maximumFractionDigits: 1 }) : `${value}%` }, splitLine: { lineStyle: { color: 'rgba(255, 255, 255, 0.06)' } } },
      yAxis: { type: 'category', data: displayRows.map((item, index) => summary ? item.name : `${rows.length - index}. ${item.name}`), axisLabel: { color: '#bfd3df', fontSize: densityTokens(density).fontSize, width: density === 'compact' ? 66 : 92, overflow: 'truncate', ellipsis: '…', interval: 0, hideOverlap: false }, axisLine: { show: false }, axisTick: { show: false } },
      series: [
        { ...rankingSeries, data: displayRows.map(item => ({ value: item.value, itemStyle: { color: summary ? item.direction === 'export' ? chartColors.positive : chartColors.primary : mode === 'import' ? chartColors.primary : chartColors.positive } })), barWidth: 2, barMaxWidth: 2, showBackground: false, label: { show: false }, silent: true },
        { name: summary ? summaryMetricLabel : '占比', type: 'scatter', symbolSize: density === 'compact' ? 10 : 12, data: displayRows.map((item, index) => [item.value, index]), itemStyle: { color: mode === 'export' ? chartColors.positive : chartColors.primary, borderColor: '#e9fcff', borderWidth: 1 }, label: { show: true, position: 'right', distance: 5, color: chartText.strong, fontSize: densityTokens(density).fontSize, formatter: params => valueLabel(params.value[0]) }, emphasis: { focus: 'series', scale: 1.3 } },
      ],
    }
  }

  function isAggregateUsageLabel(value) {
    const text = String(value ?? '').trim()
    if (!text) return true
    const normalized = text.toLowerCase().replace(/[\s._-]+/g, '')
    if (/(?:消费总量|消费合计|总消费|总用量|用量合计|总需求|需求合计|总量|合计|总计)$/.test(text)) return true
    if (/^(?:全球|世界|美国|中国|world|global|us|usa|unitedstates|china|0)$/.test(normalized)) return true
    if (/^(?:total|derived)?(?:domestic)?(?:consumption|use|usage|demand)$/.test(normalized)) return true
    if (/^(?:total|aggregate)?(?:global|world|us|usa|unitedstates|china)(?:total|aggregate)?(?:domestic)?(?:consumption|use|usage|demand)?$/.test(normalized)) return true
    if (/^(?:global|world|us|usa|unitedstates|china)(?:total)?(?:consumption|use|usage|demand)$/.test(normalized)) return true
    if (/(?:consumption|use|usage|demand)(?:total|aggregate)$/.test(normalized)) return true
    return new Set([
      'totaldomesticuse',
      'deriveddomesticuse',
      'domesticuse',
      'domesticconsumption',
      'totaldomesticconsumption',
      'totalconsumption',
      'consumptiontotal',
      'totaluse',
      'usetotal',
      'totalusage',
      'usagetotal',
      'totaldemand',
      'demandtotal',
      'world',
      'global',
      'us',
      'usa',
      'unitedstates',
      'china',
      '0',
      'total',
      'aggregate',
      'overall',
    ]).has(normalized)
  }

  function usageBreakdownAvailable(data, rows) {
    if (data?.meta?.isDemo || data?.meta?.coverage === 'demo') return true
    const declared = data?.usageBreakdownAvailable
      ?? data?.meta?.usageBreakdownAvailable
      ?? data?.meta?.sectionCoverage?.usage?.breakdownAvailable
    if (declared !== undefined && declared !== null) return Boolean(declared)
    return rows.some(row => row?.aggregate === false || !isAggregateUsageLabel(row?.name))
  }

  function structureOptions(data, mode = 'import', density = 'standard') {
    const rawSelectedRows = mode === 'summary' ? data.tradeParts : mode === 'usage' ? data.usageParts : mode === 'import' ? data.importRows : data.exportRows
    // Older snapshots can contain a total row alongside real usage
    // attributes.  Remove the total before calculating percentages so it can
    // never become a misleading extra category.
    const selectedRows = mode === 'usage'
      ? (rawSelectedRows || []).filter(row => row?.aggregate !== true && !isAggregateUsageLabel(row?.name))
      : rawSelectedRows
    if (!selectedRows?.length) {
      return noDataOptions({
        ...data,
        meta: {
          ...(data.meta || {}),
          coverage: 'unavailable',
          missingMetrics: [mode === 'summary' ? 'trade_flow' : mode === 'usage' ? 'usage_breakdown' : mode === 'import' ? 'imports' : 'exports'],
          ...(mode === 'usage' && rawSelectedRows?.length
            ? { noDataReason: '暂无可计算用途结构 · 当前来源仅提供消费总量，未提供用途分类明细' }
            : {}),
        },
      })
    }
    if (mode === 'usage' && !usageBreakdownAvailable(data, rawSelectedRows)) {
      return noDataOptions({
        ...data,
        meta: {
          ...(data.meta || {}),
          coverage: 'unavailable',
          missingMetrics: [...new Set([...(data.meta?.missingMetrics || []), 'usage_breakdown'])],
          noDataReason: '暂无可计算用途结构 · 当前来源仅提供消费总量，未提供用途分类明细',
        },
      })
    }
    const rows = selectedRows
    const total = rows.reduce((sum, item) => sum + Number(item.value || 0), 0) || 1
    const parts = rows.map(item => [item.name, Number((item.value / total * 100).toFixed(1))])
    const palette = [chartColors.primary, chartColors.cool, chartColors.secondary, chartColors.positive, '#607d8b', '#8e7cc3', '#38a3a5', '#bf7b5a']
    if (mode === 'summary') {
      return {
        tooltip: { ...directTooltip(data, { trigger: 'item', unit: '%' }), formatter: params => `${params.name}<br/>占比：${Number(params.value).toFixed(1)}%` },
        graphic: [{ id: 'structure-count', type: 'text', right: 8, top: 2, silent: true, style: { text: `${parts.length} 个分类`, fill: '#a9c3d3', font: '9px sans-serif', textAlign: 'right' } }],
        series: [{ name: '市场结构', type: 'treemap', roam: false, nodeClick: false, breadcrumb: { show: false }, top: 10, right: 8, bottom: 8, left: 8, sort: 'desc', squareRatio: 1.18, label: { show: true, color: '#effbff', fontSize: densityTokens(density).fontSize, fontWeight: 600, lineHeight: 14, overflow: 'truncate', ellipsis: '…', formatter: params => Number(params.value) < 3 ? '' : `${params.name}\n${Number(params.value).toFixed(1)}%`, textBorderColor: 'rgba(0,4,12,.92)', textBorderWidth: 2 }, itemStyle: { borderColor: 'rgba(4,18,40,.82)', borderWidth: 2, gapWidth: 2 }, data: parts.map(([name, value], index) => ({ name, value, itemStyle: { color: palette[index % palette.length], opacity: Math.min(.9, .62 + index * .04) } })) }],
      }
    }
    const treemapSeries = {
        name: '结构占比',
        type: 'treemap',
        roam: false,
        nodeClick: false,
        breadcrumb: { show: false },
        top: 8,
        right: 8,
        bottom: 8,
        left: 8,
        sort: 'desc',
        squareRatio: 1.15,
        visibleMin: 0,
        label: {
          show: true,
          position: 'inside',
          align: 'center',
          verticalAlign: 'middle',
          padding: 1,
          color: '#effbff',
          fontSize: CHART_LABEL_FONT_SIZE,
          fontWeight: 600,
          lineHeight: 14,
          overflow: 'truncate',
          ellipsis: '…',
          textBorderColor: 'rgba(0, 4, 12, 0.92)',
          textBorderWidth: 2,
          textShadowBlur: 3,
          textShadowColor: 'rgba(0, 0, 0, 0.72)',
          formatter: params => Number(params.value) < 3 ? '' : `${params.name}\n${Number(params.value).toFixed(1)}%`,
        },
        upperLabel: { show: false },
        itemStyle: { borderColor: 'rgba(4, 18, 40, 0.78)', borderWidth: 2, gapWidth: 2 },
        levels: [{ itemStyle: { borderColor: 'transparent', gapWidth: 2 } }],
        data: parts.map(([name, value], index) => ({
          name,
          value,
          itemStyle: { color: palette[index % palette.length], opacity: Math.min(0.86, 0.56 + index * 0.045) },
        })),
      }
    if (density === 'compact') {
      return {
        tooltip: { ...directTooltip(data, { trigger: 'item', unit: '%' }), formatter: params => `${params.name}<br/>占比：${Number(params.value).toFixed(1)}%` },
        graphic: [{ id: 'structure-count', type: 'text', right: 8, top: 2, silent: true, style: { text: `${parts.length} 个分类`, fill: '#a9c3d3', font: '8px sans-serif', textAlign: 'right' } }],
        series: [treemapSeries],
      }
    }
    const sortedParts = [...parts].sort((left, right) => right[1] - left[1])
    const barSeries = {
      name: '占比', type: 'bar', barMaxWidth: densityTokens(density).barWidth, showBackground: true,
      backgroundStyle: { color: 'rgba(163,207,224,.055)' },
      data: sortedParts.map(([name, value], index) => ({ name, value, itemStyle: { color: palette[index % palette.length], borderRadius: [0, 3, 3, 0] } })).reverse(),
      label: { show: true, position: 'right', color: chartColors.text, formatter: params => `${Number(params.value).toFixed(1)}%` },
    }
    return {
      ...chartBase(),
      tooltip: directTooltip(data, { unit: '%', maximumFractionDigits: 1, axisPointer: { type: 'shadow' } }),
      graphic: [{ id: 'structure-count', type: 'text', right: 8, top: 2, silent: true, style: { text: `${parts.length} 个分类 · 全量展示`, fill: '#a9c3d3', font: '9px sans-serif', textAlign: 'right' } }],
      grid: { left: 8, right: 54, top: 24, bottom: 12, width: density === 'expanded' ? '52%' : undefined, containLabel: true },
      xAxis: { type: 'value', min: 0, max: 100, axisLabel: { color: '#9fb8ca', formatter: value => `${value}%` }, splitLine: { lineStyle: { color: chartColors.grid } } },
      yAxis: { type: 'category', data: sortedParts.map(([name], index) => `${index + 1}. ${name}`).reverse(), axisLabel: { color: '#bfd3df', fontSize: densityTokens(density).fontSize, interval: 0, hideOverlap: false }, axisLine: { show: false }, axisTick: { show: false } },
      series: density === 'expanded'
        ? [barSeries, { ...treemapSeries, left: '63%', right: 8, top: 25, bottom: 12 }]
        : [barSeries],
    }
  }

  function correlationOptions(data, density) {
    const trade = data?.meta ? [] : tradeSeries(data, selectedCommodity.value.value.length)
    const count = Math.min(data.values.length, data.netImport?.length || trade.length)
    const legacyX = Array.isArray(data.netImport) ? data.netImport.slice(-count) : trade.slice(-count).map(item => item.net)
    const legacyY = data.values.slice(-count)
    const rawPoints = Array.isArray(data.points) ? data.points : legacyX.map((value, index) => [value, legacyY[index]])
    const bubbleMode = rawPoints.some(point => Array.isArray(point) && point.length >= 3 && Number.isFinite(Number(point[2])))
    const points = rawPoints
      .filter(point => Array.isArray(point) && Number.isFinite(Number(point[0])) && Number.isFinite(Number(point[1])))
      .map((point, index) => [Number(point[0]), Number(point[1]), Number(point[2]) || 1, point[3] || data.dates?.[index] || `样本 ${index + 1}`])
    const x = points.map(point => point[0])
    const y = points.map(point => point[1])
    const meanX = x.reduce((sum, value) => sum + value, 0) / Math.max(points.length, 1)
    const meanY = y.reduce((sum, value) => sum + value, 0) / Math.max(points.length, 1)
    const denominator = x.reduce((sum, value) => sum + (value - meanX) ** 2, 0)
    const computedSlope = denominator ? x.reduce((sum, value, index) => sum + (value - meanX) * (y[index] - meanY), 0) / denominator : 0
    const computedIntercept = meanY - computedSlope * meanX
    const sampleCount = points.length
    const relation = { r: Number.isFinite(Number(data.correlation)) ? Number(data.correlation) : bestLag(x, y, Math.min(3, Math.max(0, count - 3))).r, lag: Number.isFinite(Number(data.lag)) ? Number(data.lag) : bestLag(x, y, Math.min(3, Math.max(0, count - 3))).lag }
    const slope = Number.isFinite(Number(data.slope)) ? Number(data.slope) : computedSlope
    const intercept = Number.isFinite(Number(data.intercept)) ? Number(data.intercept) : computedIntercept
    const tradeUnit = data.tradeUnit || '贸易量'
    const normalizedTradeUnit = String(tradeUnit).toLowerCase()
    const unitSuggestsValue = /usd|dollar|人民币|美元|元/.test(normalizedTradeUnit)
    const unitSuggestsQuantity = /ton|kg|mt|吨|千克|公斤|数量|重量/.test(normalizedTradeUnit)
    const tradeMeasureLabel = data.tradeMeasure === 'value'
      || (!data.tradeMeasure && unitSuggestsValue)
      ? '贸易金额'
      : data.tradeMeasure === 'quantity'
        || (!data.tradeMeasure && unitSuggestsQuantity)
        ? '贸易数量'
        : '贸易规模'
    const netTradeLabel = data.tradeMeasure === 'value'
      ? '净进口金额'
      : data.tradeMeasure === 'quantity'
        ? '净进口数量'
        : '净进口'
    const amounts = points.map(point => Math.max(0, Number(point[2]) || 0))
    const minAmount = amounts.length ? Math.min(...amounts) : 0
    const maxAmount = Math.max(...amounts, 1)
    const bubbleSize = value => {
      if (!bubbleMode) return density === 'compact' ? 7 : 9
      const ratio = (Math.max(0, Number(value?.[2]) || 0) - minAmount) / Math.max(maxAmount - minAmount, 1)
      return (density === 'compact' ? 7 : 9) + Math.sqrt(ratio) * (density === 'expanded' ? 20 : 12)
    }
    return {
      title: {
        text: sampleCount < 3 ? `样本 ${sampleCount} · 样本不足（至少 3 个）` : `样本 ${sampleCount} · r = ${relation.r.toFixed(2)} · lag ${relation.lag >= 0 ? '+' : ''}${relation.lag}期`,
        right: 8,
        top: 2,
        width: '58%',
        padding: 0,
        textAlign: 'right',
        overflow: 'truncate',
        ellipsis: '…',
        textStyle: {
          color: sampleCount < 3 ? '#7893a8' : Math.abs(relation.r) >= 0.55 ? chartColors.secondary : '#7893a8',
          fontSize: 10,
          lineHeight: 14,
          fontWeight: 500,
        },
      },
      tooltip: { ...directTooltip(data, { trigger: 'item' }), formatter: params => `${params.value[3] || `样本 ${params.dataIndex + 1}`}<br/>${bubbleMode ? `${tradeMeasureLabel}变化` : netTradeLabel}：${formatChartValue(params.value[0], bubbleMode ? '%' : tradeUnit, 1)}<br/>${bubbleMode ? '价格变化' : '价格'}：${formatChartValue(params.value[1], bubbleMode ? '%' : data.unit, 1)}${bubbleMode ? `<br/>${tradeMeasureLabel}：${formatChartValue(params.value[2], tradeUnit)}` : ''}<br/><span style="color:#8faebe">相关不代表因果</span>` },
      graphic: bubbleMode
        ? [{ type: 'text', left: 8, top: 2, silent: true, style: { text: `气泡大小：${tradeMeasureLabel}（${tradeUnit}）`, fill: '#7893a8', font: `${density === 'compact' ? 8 : 9}px sans-serif` } }]
        : [],
      grid: { top: 34, right: 20, bottom: 34, left: density === 'compact' ? 34 : 42, containLabel: true },
      xAxis: { type: 'value', name: bubbleMode ? `${tradeMeasureLabel}变化（%）` : `${netTradeLabel}（${tradeUnit}）`, nameLocation: 'middle', nameGap: 25, nameTextStyle: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE }, axisLabel: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE, formatter: value => bubbleMode ? `${value}%` : formatNumber(value, { compact: true, maximumFractionDigits: 1 }) }, splitLine: { lineStyle: { color: 'rgba(255, 255, 255, 0.06)' } } },
      yAxis: { type: 'value', name: bubbleMode ? '价格变化（%）' : data.unit, nameGap: 7, nameTextStyle: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE }, axisLabel: { color: '#9fb8ca', fontSize: CHART_LABEL_FONT_SIZE, formatter: value => bubbleMode ? `${value}%` : value }, splitLine: { lineStyle: { color: 'rgba(255, 255, 255, 0.06)' } } },
      series: [{ name: '观测点', type: 'scatter', data: points, symbolSize: value => bubbleSize(value), itemStyle: { color: params => Number(params.value[1]) >= 0 ? chartColors.secondary : chartColors.cool, borderColor: '#dffaff', borderWidth: 0.8, opacity: 0.82 }, label: { show: density === 'expanded', position: 'top', color: chartText.legend, fontSize: 9, formatter: params => params.value[3] }, markLine: { silent: true, symbol: 'none', label: { show: false }, lineStyle: { color: 'rgba(207,229,241,.24)', width: 1 }, data: [{ xAxis: 0 }, { yAxis: 0 }] }, emphasis: { focus: 'series', scale: 1.25 } }, ...(sampleCount >= 3 ? [{ name: '回归趋势', type: 'line', data: [[Math.min(...x), slope * Math.min(...x) + intercept], [Math.max(...x), slope * Math.max(...x) + intercept]], symbol: 'none', lineStyle: { color: chartColors.primary, width: 1.2, type: 'dashed', opacity: sampleCount < 6 ? 0.46 : 0.72 }, tooltip: { show: false }, silent: true }] : [])],
    }
  }

  function riskMetricCardOptions(data, entries, density) {
    const labels = entries.map(item => item.name).reverse()
    const values = entries.map(item => item.value).reverse()
    return {
      ...chartBase(),
      tooltip: { ...directTooltip(data, { trigger: 'item', unit: '/ 100' }), formatter: params => `${params.name}：${formatChartValue(params.value, '/ 100', 1)}<br/><span style="color:#7893a8">维度不足三个时改用指标卡</span>` },
      grid: { left: density === 'compact' ? 74 : 92, right: 24, top: 28, bottom: 24, containLabel: true },
      xAxis: { type: 'value', min: 0, max: 100, axisLabel: { color: '#9fb8ca', formatter: value => `${value}` }, splitLine: { lineStyle: { color: chartColors.grid } } },
      yAxis: { type: 'category', data: labels, axisLabel: { color: '#bfd3df', fontSize: densityTokens(density).fontSize }, axisLine: { show: false }, axisTick: { show: false } },
      series: [{ name: '风险指标', type: 'bar', data: values, barMaxWidth: 16, showBackground: true, backgroundStyle: { color: 'rgba(163,207,224,.055)' }, itemStyle: { color: chartColors.danger, borderRadius: [0, 3, 3, 0] }, label: { show: true, position: 'right', color: chartColors.text, formatter: params => Number(params.value).toFixed(1) } }],
    }
  }

  function radarOptions(data, variant = 'risk', density = 'standard') {
    const backendPayload = Boolean(data?.meta)
    const defaultIndicators = variant === 'state'
      ? ['价格强度', '供应紧张', '库存压力', '贸易依赖', '气象敏感', '异常偏离']
      : ['异常波动', '价格压力', '来源集中', '外部扰动', '库存脆弱', '传导风险']
    const indicatorsRaw = Array.isArray(data?.indicators) && data.indicators.length ? data.indicators : defaultIndicators
    const valueRaw = variant === 'state' ? data?.stateValues : data?.riskValues
    const legacyValues = Array.isArray(data?.values) ? data.values.slice(-indicatorsRaw.length) : []
    const valuesRaw = Array.isArray(valueRaw) && valueRaw.length ? valueRaw : legacyValues
    const finite = value => value != null && Number.isFinite(Number(value))
    const entries = indicatorsRaw.map((name, index) => ({
      name: String(name),
      value: finite(valuesRaw[index]) ? Number(valuesRaw[index]) : null,
      previous: finite(data?.previous?.[index]) ? Number(data.previous[index]) : null,
      detail: Array.isArray(data?.dimensionDetails) ? data.dimensionDetails[index] : null,
    })).filter(item => item.value != null)
    if (backendPayload && data.meta.qualityStatus === 'invalid') return noDataOptions(data)
    if (backendPayload && (data.meta.visualForm === 'metricCards' || entries.length < 3)) return riskMetricCardOptions(data, entries, density)
    if (!entries.length) return noDataOptions(data)
    const indicators = entries.map(item => item.name)
    const values = entries.map(item => item.value)
    const previous = entries.every(item => item.previous != null) ? entries.map(item => item.previous) : null
    const indicatorSources = entries.map(item => {
      const detail = item.detail || {}
      const formula = detail.formula || detail.method || '后端真实指标'
      const samples = Number.isFinite(Number(detail.sampleCount)) ? ` · ${detail.sampleCount}个样本` : ''
      return `${formula}${samples}`
    })
    const currentColor = variant === 'state' ? chartColors.primary : chartColors.danger
    const radarData = [{ value: values.map(value => Number(value.toFixed(1))), name: '本期', areaStyle: { color: variant === 'state' ? 'rgba(0, 229, 255, 0.13)' : 'rgba(255, 82, 82, 0.14)' }, lineStyle: { color: currentColor, width: 2.3 }, itemStyle: { color: currentColor } }]
    if (previous) radarData.push({ value: previous.map(value => Number(value.toFixed(1))), name: '上期', areaStyle: { color: 'transparent' }, lineStyle: { color: chartColors.muted, width: 1.2, type: 'dashed' }, itemStyle: { color: chartColors.muted } })
    const radarSeries = { name: '风险画像', type: 'radar', symbolSize: 4, data: radarData }
    const option = {
      tooltip: { ...directTooltip(data, { trigger: 'item', unit: '/ 100' }), formatter: params => `${params.name}<br/>${indicators.map((name, index) => `${name}：${formatChartValue(params.value[index], '/ 100', 1)}<span style="color:#7893a8">（${indicatorSources[index] || '后端真实指标'}）</span>`).join('<br/>')}` },
      legend: legendFor(previous ? ['本期', '上期'] : ['本期'], density),
      // Fix both radar bounds so ECharts does not derive a fractional
      // interval from the current sample and then warn while aligning the
      // indicator ticks.  The semantic scale is always 0–100 for risk.
      radar: { center: density === 'expanded' ? ['31%', '49%'] : ['50%', '48%'], radius: density === 'expanded' ? '51%' : '47%', splitNumber: 5, axisNameGap: 6, axisName: { color: '#b4cad7', fontSize: densityTokens(density).fontSize, width: density === 'compact' ? 52 : 72, overflow: 'truncate', ellipsis: '…' }, splitLine: { lineStyle: { color: 'rgba(112, 188, 199, 0.17)' } }, splitArea: { areaStyle: { color: ['rgba(112, 188, 199, 0.018)', 'rgba(112, 188, 199, 0.052)'] } }, axisLine: { lineStyle: { color: 'rgba(112, 188, 199, 0.2)' } }, indicator: indicators.map(name => ({ name, min: 0, max: 100 })) },
      series: [radarSeries],
    }
    if (density === 'expanded') {
      option.grid = { left: '60%', right: 35, top: 28, bottom: 26, containLabel: true }
      option.xAxis = { type: 'value', min: 0, max: 100, axisLabel: { color: '#9fb8ca', formatter: value => `${value}` }, splitLine: { lineStyle: { color: chartColors.grid } } }
      option.yAxis = { type: 'category', data: indicators.slice().reverse(), axisLabel: { color: '#bfd3df' }, axisLine: { show: false }, axisTick: { show: false } }
      option.series.push({ name: '本期对比', type: 'bar', data: values.slice().reverse(), barMaxWidth: 12, showBackground: true, backgroundStyle: { color: 'rgba(163,207,224,.055)' }, itemStyle: { color: currentColor, borderRadius: [0, 3, 3, 0] }, label: { show: true, position: 'right', color: chartColors.text, formatter: params => Number(params.value).toFixed(1) } })
    }
    return option
  }

  function indexOptions(data, density) {
    const rawValues = Array.isArray(data.values) ? data.values : []
    const toFinite = value => value == null || value === '' || !Number.isFinite(Number(value)) ? null : Number(value)
    const index = (Array.isArray(data.index) ? data.index : normalizeIndex(rawValues)).map(toFinite)
    const selectedIndex = Array.isArray(data.selectedCommodityIndex) ? data.selectedCommodityIndex.map(toFinite) : []
    const selectedIndexLabel = `${selectedCommodity.value.label || '所选商品'}定基`
    const latestIndex = index.findLastIndex(value => value != null)
    if (latestIndex < 0) return noDataOptions(data)
    const previousIndex = index.slice(0, latestIndex).findLastIndex(value => value != null)
    const previousValue = previousIndex >= 0 ? index[previousIndex] : 100
    const currentValue = index[latestIndex]
    const base = chartBase()
    const selectedLatestIndex = selectedIndex.findLastIndex(value => value != null)
    const change = currentValue - previousValue
    const indexLabel = `自建复合价格指数，当前指数 ${currentValue.toFixed(2)}，上一期 ${previousValue.toFixed(2)}，本期变动 ${change >= 0 ? '+' : ''}${change.toFixed(2)}${selectedLatestIndex >= 0 ? `，${selectedIndexLabel}当前 ${selectedIndex[selectedLatestIndex].toFixed(2)}` : ''}。`
    return {
      ...base,
      aria: { enabled: true, label: { description: indexLabel } },
      tooltip: directTooltip(data, { trigger: 'axis', unit: '指数', maximumFractionDigits: 2 }),
      graphic: [{ type: 'text', left: 8, top: 2, silent: true, style: { text: `最新 ${currentValue.toFixed(1)} · 本期变动 ${change >= 0 ? '+' : ''}${change.toFixed(1)}`, fill: chartText.muted, font: `${density === 'compact' ? 8 : 9}px sans-serif` } }],
      legend: legendFor(['复合指数', ...(selectedLatestIndex >= 0 ? [selectedIndexLabel] : [])], density, { top: 1, bottom: undefined, right: 8 }),
      grid: { top: density === 'compact' ? 32 : 36, right: 20, bottom: density === 'compact' ? 28 : 34, left: density === 'compact' ? 28 : 34, containLabel: true },
      xAxis: axisFor(base, data, density),
      yAxis: { ...base.yAxis, scale: true, splitNumber: 3, name: '基期=100', nameTextStyle: { color: '#8fa9ba', fontSize: 9 } },
      series: [
        { ...directLine('复合指数', index, chartColors.primary, { unit: '指数', areaColor: 'rgba(0,229,255,.08)' }) },
        ...(selectedLatestIndex >= 0 ? [{ ...directLine(selectedIndexLabel, selectedIndex, chartColors.secondary, { unit: '指数', width: 1.5, showSymbols: false, markLatest: true }), lineStyle: { color: chartColors.secondary, width: 1.5, type: 'dashed' } }] : []),
      ],
    }
  }

  function sankeyOptions(data, density) {
    const rawNodes = Array.isArray(data.nodes) ? data.nodes : []
    const rawLinks = Array.isArray(data.links) ? data.links : []
    const backendPayload = Boolean(data?.meta)
    let nodes = rawNodes
    let links = rawLinks
    const depthByName = new Map(rawNodes.map(node => [node.name, Number(node.depth) || 0]))
    // Formal payloads already contain independently truncated Top-N imports
    // and exports plus an explicit “其他” node.  Only legacy/demo payloads
    // need the visual compacting pass; otherwise it would merge the backend's
    // two directional “其他” nodes a second time and corrupt shares.
    if (density === 'compact' && !backendPayload) {
      const sourceTotals = new Map()
      rawLinks.forEach(link => {
        if ((depthByName.get(link.source) || 0) !== 0) return
        sourceTotals.set(link.source, (sourceTotals.get(link.source) || 0) + (Number(link.value) || 0))
      })
      const topSources = new Set([...sourceTotals.entries()].sort((left, right) => right[1] - left[1]).slice(0, 5).map(([name]) => name))
      const otherSources = new Set([...sourceTotals.keys()].filter(name => !topSources.has(name)))
      if (otherSources.size) {
        const grouped = new Map()
        rawLinks.forEach(link => {
          const source = otherSources.has(link.source) ? '其他来源' : link.source
          const key = `${source}→${link.target}`
          const previous = grouped.get(key)
          grouped.set(key, previous ? { ...previous, value: previous.value + (Number(link.value) || 0) } : { ...link, source, value: Number(link.value) || 0 })
        })
        links = [...grouped.values()]
        nodes = rawNodes.filter(node => !otherSources.has(node.name))
        const otherValue = [...sourceTotals.entries()].filter(([name]) => otherSources.has(name)).reduce((sum, [, value]) => sum + value, 0)
        nodes.push({ name: '其他来源', displayName: '其他来源', depth: 0, value: otherValue })
      } else {
        links = rawLinks.filter(link => topSources.has(link.source) || (depthByName.get(link.source) || 0) !== 0)
        nodes = rawNodes.filter(node => topSources.has(node.name) || (depthByName.get(node.name) || 0) !== 0)
      }
    }
    const selectedNode = nodes.find(node => Number(node.depth) === 1)?.name || null
    const connected = new Set(selectedNode ? [selectedNode] : [])
    const nodeLabels = new Map(nodes.map(node => [node.name, node.displayName || node.name]))
    const effectiveDepth = name => {
      if (depthByName.has(name)) return depthByName.get(name)
      return Number(nodes.find(node => node.name === name)?.depth) || 0
    }
    const importTotal = Number.isFinite(Number(data?.directionTotals?.imports))
      ? Number(data.directionTotals.imports)
      : links.reduce((sum, link) => effectiveDepth(link.source) === 0 ? sum + (Number(link.value) || 0) : sum, 0)
    const exportTotal = Number.isFinite(Number(data?.directionTotals?.exports))
      ? Number(data.directionTotals.exports)
      : links.reduce((sum, link) => effectiveDepth(link.target) === 2 ? sum + (Number(link.value) || 0) : sum, 0)
    const safeImportTotal = importTotal || 1
    const safeExportTotal = exportTotal || 1
    const nodeFlows = new Map(nodes.map(node => [node.name, { incoming: 0, outgoing: 0 }]))
    links.forEach(link => {
      const value = Number(link.value) || 0
      if (nodeFlows.has(link.source)) nodeFlows.get(link.source).outgoing += value
      if (nodeFlows.has(link.target)) nodeFlows.get(link.target).incoming += value
    })
    links.forEach(link => { if (link.source === selectedNode) connected.add(link.target); if (link.target === selectedNode) connected.add(link.source) })
    const depthColors = ['#39bff1', '#ffab40', '#69f0ae']
    const sideRatio = Math.max(safeImportTotal, safeExportTotal) / Math.max(Math.min(safeImportTotal, safeExportTotal), Number.EPSILON)
    // Independent Top-N imports/exports can differ by several orders of
    // magnitude.  Drawing those absolute values in one Sankey scale makes
    // the smaller side unreadable.  For live/backend payloads with a clear
    // imbalance, normalize each direction to its own 100-point visual scale.
    // Raw values remain attached to links and are used by the tooltip below.
    const balanceSankeySides = backendPayload
      && importTotal > 0
      && exportTotal > 0
      && sideRatio >= 1.5
    const visualSideTotal = 100
    const directionScale = {
      imports: balanceSankeySides ? visualSideTotal / safeImportTotal : 1,
      exports: balanceSankeySides ? visualSideTotal / safeExportTotal : 1,
    }
    const linkDirection = link => {
      if (effectiveDepth(link.source) === 0) return 'imports'
      if (effectiveDepth(link.target) === 2) return 'exports'
      return null
    }
    const renderLinks = links.map(link => {
      const rawValue = Number(link.value) || 0
      const direction = linkDirection(link)
      const scale = direction ? directionScale[direction] : 1
      return balanceSankeySides
        ? { ...link, value: rawValue * scale, rawValue, visualDirection: direction }
        : link
    })
    const renderNodeFlows = new Map(nodes.map(node => [node.name, { incoming: 0, outgoing: 0 }]))
    renderLinks.forEach(link => {
      const value = Number(link.value) || 0
      if (renderNodeFlows.has(link.source)) renderNodeFlows.get(link.source).outgoing += value
      if (renderNodeFlows.has(link.target)) renderNodeFlows.get(link.target).incoming += value
    })
    const rawLinkValue = link => Number.isFinite(Number(link?.rawValue)) ? Number(link.rawValue) : Number(link?.value) || 0
    const formatShare = link => {
      const total = effectiveDepth(link.source) === 0 ? safeImportTotal : safeExportTotal
      return `${(rawLinkValue(link) / total * 100).toFixed(1)}%`
    }
    const labelWidth = density === 'compact' ? 52 : density === 'expanded' ? 92 : 72
    const chartInset = density === 'compact' ? 62 : density === 'expanded' ? 106 : 86
    const sankeyModeLabel = backendPayload && data.topN
      ? `Top${data.topN} + 其他 · 双向独立截取${balanceSankeySides ? ' · 双侧独立比例化' : ''}`
      : ''
    return {
      graphic: [
        { id: 'sankey-mode', type: 'text', left: 8, top: 2, silent: true, style: { text: sankeyModeLabel, fill: '#7893a8', font: `${density === 'compact' ? 8 : 9}px sans-serif` } },
        { id: 'sankey-summary', type: 'text', right: 8, top: 2, silent: true, style: { text: `${nodes.length} 个节点 · ${links.length} 条流向`, fill: '#a9c3d3', font: `${density === 'compact' ? 8 : 9}px sans-serif`, textAlign: 'right' } },
      ],
      tooltip: {
        ...chartBase().tooltip,
        trigger: 'item',
        formatter: params => params.dataType === 'edge'
          ? `${nodeLabels.get(params.data.source) || params.data.source} → ${nodeLabels.get(params.data.target) || params.data.target}<br/>规模：${formatChartValue(rawLinkValue(params.data), data.unit || '')}<br/>${effectiveDepth(params.data.source) === 0 ? '进口来源占比' : '出口去向占比'}：${formatShare(params.data)}`
          : (() => {
              const depth = effectiveDepth(params.name)
              const flow = nodeFlows.get(params.name) || { incoming: 0, outgoing: 0 }
              if (depth === 0) return `${nodeLabels.get(params.name) || params.name}<br/>进口规模：${formatChartValue(flow.outgoing, data.unit || '')}<br/>进口来源占比：${(flow.outgoing / safeImportTotal * 100).toFixed(1)}%`
              if (depth === 2) return `${nodeLabels.get(params.name) || params.name}<br/>出口规模：${formatChartValue(flow.incoming, data.unit || '')}<br/>出口去向占比：${(flow.incoming / safeExportTotal * 100).toFixed(1)}%`
              return `${nodeLabels.get(params.name) || params.name}<br/>进口汇总：${formatChartValue(flow.incoming, data.unit || '')}<br/>出口汇总：${formatChartValue(flow.outgoing, data.unit || '')}`
            })(),
      },
      series: [{
        name: '贸易流向', type: 'sankey', left: chartInset, right: chartInset, top: density === 'compact' ? 22 : 26, bottom: 12,
        nodeWidth: density === 'compact' ? 8 : 12, nodeGap: density === 'compact' ? 8 : 12,
        nodeAlign: 'justify', layoutIterations: 0, draggable: false,
        emphasis: { focus: 'adjacency', lineStyle: { opacity: 0.72 } },
        label: { color: '#d4e8f2', fontSize: densityTokens(density).fontSize, width: labelWidth, overflow: 'truncate', ellipsis: '…', textShadowBlur: 2, textShadowColor: '#06152e' },
        lineStyle: { color: 'gradient', curveness: 0.46, opacity: 0.36 },
        data: nodes.map(node => ({
          ...node,
          value: balanceSankeySides
            ? Math.max(renderNodeFlows.get(node.name)?.incoming || 0, renderNodeFlows.get(node.name)?.outgoing || 0)
            : Number.isFinite(Number(node.value)) ? Number(node.value) : Math.max(nodeFlows.get(node.name)?.incoming || 0, nodeFlows.get(node.name)?.outgoing || 0),
          label: { ...(node.depth === 0 ? { position: 'left', align: 'right', distance: 7 } : { position: 'right', align: 'left', distance: 7 }), formatter: () => node.displayName || node.name },
          itemStyle: { color: node.name === selectedNode ? '#ffffff' : node.isOther ? '#718da1' : depthColors[node.depth] || chartColors.muted, opacity: !selectedNode || connected.has(node.name) ? 0.92 : 0.38, borderColor: node.name === selectedNode ? chartColors.primary : 'rgba(255,255,255,.24)', borderWidth: node.name === selectedNode ? 2 : 1, shadowBlur: 5, shadowColor: 'rgba(0,229,255,.16)' },
        })),
        links: renderLinks.map(link => {
          const isExportLink = effectiveDepth(link.target) === 2
          const isOtherLink = String(link.source).endsWith('·其他') || String(link.target).endsWith('·其他')
          const isConnected = !selectedNode || link.source === selectedNode || link.target === selectedNode
          return {
            ...link,
            lineStyle: {
              opacity: isConnected ? (isOtherLink ? 0.28 : isExportLink ? 0.78 : 0.36) : 0.09,
              shadowBlur: isExportLink ? 4 : 0,
              shadowColor: isExportLink ? 'rgba(105,240,174,.38)' : 'transparent',
            },
          }
        }),
      }],
    }
  }

  function deviationSmallMultiplesOptions(data, density) {
    const categoryRows = rankWithSelectedOnTop((Array.isArray(data.categoryRows) ? data.categoryRows : [])
      .filter(row => Number.isFinite(Number(row?.z)))
      .map(row => ({ ...row, z: Number(row.z) })), 'z')
    if (categoryRows.length) {
      const limit = Math.max(3, Math.ceil(Math.max(...categoryRows.map(row => Math.abs(row.z)))))
      return {
        animationDuration: chartVisual.animation.enter,
        title: { text: '最新可得 Z-score · 点击查看历史布林带', left: 8, top: 2, textStyle: { color: chartText.muted, fontSize: density === 'compact' ? 8 : 9, fontWeight: 500 } },
        tooltip: { ...chartBase().tooltip, trigger: 'item', formatter: params => `${params.value[2]}<br/>偏离度：Z ${Number(params.value[0]).toFixed(2)}<br/>统计期：${params.value[3] || '—'}<br/>阈值：|Z| ≥ 2 异常` },
        grid: { top: 26, right: 58, bottom: 22, left: 8, containLabel: true },
        xAxis: { type: 'value', min: -limit, max: limit, interval: 1, name: 'Z-score', nameTextStyle: { color: chartText.axisName, fontSize: 8 }, axisLabel: { color: chartText.axis, fontSize: 8 }, splitLine: { show: false } },
        yAxis: { type: 'category', data: categoryRows.map(row => row.name), axisLabel: { color: chartText.legend, fontSize: densityTokens(density).fontSize, interval: 0 }, axisLine: { show: false }, axisTick: { show: false } },
        series: [
          { name: '零线引导', type: 'bar', data: categoryRows.map(row => row.z), barWidth: 2, silent: true, itemStyle: { color: 'rgba(153,190,207,.32)' }, markLine: { silent: true, symbol: 'none', label: { color: chartText.muted, fontSize: 8, formatter: params => Math.abs(Number(params.value)) === 2 ? `${params.value > 0 ? '+' : ''}${params.value} 异常` : '' }, data: [{ xAxis: -2, lineStyle: { color: 'rgba(255,82,82,.55)', type: 'dashed' } }, { xAxis: 0, label: { show: false }, lineStyle: { color: 'rgba(207,229,241,.32)' } }, { xAxis: 2, lineStyle: { color: 'rgba(255,82,82,.55)', type: 'dashed' } }] } },
          { name: '最新偏离度', type: 'scatter', symbolSize: density === 'compact' ? 8 : 11, data: categoryRows.map((row, index) => ({ value: [row.z, index, row.name, row.zDate], symbolSize: isSelectedCategory(row) ? (density === 'compact' ? 12 : 15) : (density === 'compact' ? 8 : 11), itemStyle: isSelectedCategory(row) ? { color: '#ffffff', borderColor: chartColors.primary, borderWidth: 3 } : undefined, label: { position: row.z < 0 ? 'left' : 'right', align: row.z < 0 ? 'right' : 'left', fontWeight: isSelectedCategory(row) ? 700 : 400 } })), itemStyle: { color: params => Math.abs(Number(params.value[0])) >= 2 ? chartColors.danger : Math.abs(Number(params.value[0])) >= 1 ? chartColors.secondary : chartColors.primary, borderColor: '#e9fcff', borderWidth: 1 }, label: { show: true, color: chartColors.text, fontSize: densityTokens(density).fontSize, formatter: params => Number(params.value[0]).toFixed(2) }, emphasis: { focus: 'series', scale: 1.3 } },
        ],
      }
    }
    const dates = Array.isArray(data.dates) ? data.dates : []
    const normalize = values => Array.isArray(values) && values.length
      ? values.map(value => value == null ? null : Number(Number(value).toFixed(2)))
      : dates.map(() => null)
    const price = normalize(data.z)
    const inventory = normalize(data.inventoryZ)
    const imports = normalize(data.importsZ)
    const balance = normalize(data.balanceZ)
    const rowDefinitions = [
      { key: 'price', values: price, name: '价格偏离', color: chartColors.primary },
      { key: 'inventory', values: inventory, name: '库存偏离', color: chartColors.positive },
      { key: 'imports', values: imports, name: '进口偏离', color: chartColors.cool },
      { key: 'balance', values: balance, name: '供需偏离', color: chartColors.secondary },
    ]
    // A missing metric is a missing metric, not a zero line.  Do not reserve
    // an apparently populated quadrant for an all-null series; the backend
    // also exposes hiddenSeries/missingReasons for the surrounding UI.
    const rowsToRender = rowDefinitions.filter(row => (
      !Array.isArray(data.hiddenSeries) || !data.hiddenSeries.includes(row.key)
    ) && row.values.some(value => value != null))
    const visibleDefinitions = rowsToRender.length ? rowsToRender : rowDefinitions
    const rows = visibleDefinitions.map(row => row.values)
    const names = visibleDefinitions.map(row => row.name)
    const colors = visibleDefinitions.map(row => row.color)
    const maxValue = 3
    const grids = rows.length === 1
      ? [{ left: '8%', right: '5%', top: 28, bottom: 24, containLabel: true }]
      : rows.length === 2
        ? [{ left: '7%', right: '5%', top: 24, height: '29%', containLabel: true }, { left: '7%', right: '5%', bottom: 10, height: '29%', containLabel: true }]
        : [{ left: '3%', top: 25, width: '43%', height: '27%', containLabel: true }, { right: '2%', top: 25, width: '43%', height: '27%', containLabel: true }, { left: '3%', bottom: 8, width: '43%', height: '27%', containLabel: true }, { right: '2%', bottom: 8, width: '43%', height: '27%', containLabel: true }]
    return {
      animationDuration: chartVisual.animation.enter,
      tooltip: {
        ...chartBase().tooltip,
        trigger: 'axis',
        confine: true,
        valueFormatter: value => `Z ${Number(value).toFixed(2)}`,
        position(point, params, dom, rect, size) {
          const viewSize = size?.viewSize || [0, 0]
          const contentSize = size?.contentSize || [0, 0]
          const margin = 8
          const [viewWidth, viewHeight] = viewSize
          const [contentWidth, contentHeight] = contentSize
          let x = point[0] + 12
          let y = point[1] - contentHeight - 12
          if (x + contentWidth > viewWidth - margin) x = point[0] - contentWidth - 12
          if (x < margin) x = margin
          if (y < margin) y = point[1] + 12
          if (y + contentHeight > viewHeight - margin) y = Math.max(margin, viewHeight - contentHeight - margin)
          return [x, y]
        },
      },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      title: names.map((name, index) => ({ text: `${name} · ${rows[index].filter(value => value != null).length}点`, left: rows.length <= 2 ? '7%' : index % 2 ? '55%' : '7%', top: rows.length <= 2 ? (index ? '52%' : 3) : index < 2 ? 3 : '53%', textStyle: { color: '#c3dce8', fontSize: density === 'compact' ? 8 : 10, fontWeight: 500 } })),
      grid: grids,
      xAxis: rows.map((_, index) => ({ type: 'category', gridIndex: index, data: dates, boundaryGap: false, axisLabel: { show: rows.length <= 2 ? index === rows.length - 1 : index >= 2, color: '#718da1', fontSize: 8, interval: Math.max(0, Math.ceil(dates.length / 3) - 1) } })),
      yAxis: rows.map((_, index) => ({ type: 'value', gridIndex: index, min: -maxValue, max: maxValue, interval: maxValue, axisLabel: { color: '#718da1', fontSize: 8 }, splitLine: hideRiskSplitLines() })),
      series: rows.map((values, index) => ({ name: names[index], type: 'line', xAxisIndex: index, yAxisIndex: index, data: values.map(value => ({ value, itemStyle: { color: value != null && Math.abs(value) >= 2 ? chartColors.danger : colors[index] } })), symbol: 'circle', symbolSize: 3, smooth: 0.2, lineStyle: { color: colors[index], width: 1.55, opacity: values.some(value => value != null) ? 1 : 0.25 }, markArea: { silent: true, data: [[{ yAxis: -1, itemStyle: { color: chartVisual.risk.safe } }, { yAxis: 1 }], [{ yAxis: 2, itemStyle: { color: chartVisual.risk.danger } }, { yAxis: maxValue }], [{ yAxis: -maxValue, itemStyle: { color: chartVisual.risk.danger } }, { yAxis: -2 }]] }, markLine: { silent: true, symbol: 'none', label: { show: false }, lineStyle: { color: 'rgba(98, 184, 195, 0.26)', type: 'dashed', width: 1 }, data: [{ yAxis: 2 }, { yAxis: 0 }, { yAxis: -2 }] } })),
    }
  }

  function buildEnergyFoodChart(data, dates, energy, food, rollingCorrelation, relation, density) {
    const selectedIndex = Array.isArray(data.selectedCommodityIndex)
      ? data.selectedCommodityIndex.map(value => value == null || !Number.isFinite(Number(value)) ? null : Number(value))
      : []
    const selectedIndexLabel = `${selectedCommodity.value.label || '所选商品'}定基`
    const hasSelectedIndex = selectedIndex.some(value => value != null)
    const foodMean = food.map((_, index) => {
      const window = food.slice(Math.max(0, index - 5), index + 1).map(Number).filter(Number.isFinite)
      return window.length >= 3 ? window.reduce((sum, value) => sum + value, 0) / window.length : null
    })
    const foodDeviation = food.map((_, index) => {
      const window = food.slice(Math.max(0, index - 5), index + 1).map(Number).filter(Number.isFinite)
      if (window.length < 3) return null
      const mean = window.reduce((sum, value) => sum + value, 0) / window.length
      return Math.sqrt(window.reduce((sum, value) => sum + (value - mean) ** 2, 0) / Math.max(window.length - 1, 1))
    })
    const foodLower = foodMean.map((value, index) => value == null || foodDeviation[index] == null ? null : value - foodDeviation[index] * 1.5)
    const foodBand = foodMean.map((value, index) => value == null || foodDeviation[index] == null ? null : foodDeviation[index] * 3)
    const correlationSampleCount = Number.isFinite(Number(data.sampleCount)) ? Number(data.sampleCount) : dates.length
    const relationText = correlationSampleCount < 18 || relation.r == null || relation.lag == null
      ? `样本 ${correlationSampleCount} · 样本不足（至少 18 个共同月度观测）`
      : `样本 ${correlationSampleCount} · r = ${relation.r.toFixed(2)} · lag ${relation.lag >= 0 ? '+' : ''}${relation.lag} 期 · 相关非因果`
    const legendNames = ['能源指数', '食品指数', ...(hasSelectedIndex ? [selectedIndexLabel] : []), '滚动相关']
    return {
      animationDuration: chartVisual.animation.enter,
      title: { text: relationText, right: 8, top: 2, width: '52%', textAlign: 'right', textStyle: { color: dates.length >= 3 && Math.abs(relation.r) >= 0.55 ? chartColors.secondary : '#7893a8', fontSize: density === 'compact' ? 8 : 9, fontWeight: 500, overflow: 'truncate' } },
      tooltip: directTooltip(data, { maximumFractionDigits: 2, unit: '指数', units: { 滚动相关: '' } }),
      // Four labels do not fit on one row in the compact dashboard card. Keep
      // them readable and reserve a dedicated band before the two plot grids.
      legend: legendFor(legendNames, density, {
        top: 2,
        bottom: undefined,
        left: 8,
        orient: 'vertical',
        itemGap: density === 'compact' ? 3 : 6,
        width: density === 'compact' ? '42%' : '44%',
        textStyle: { color: chartText.legend, fontSize: densityTokens(density).legendFontSize, lineHeight: density === 'compact' ? 11 : 14 },
        formatter: name => {
          const shortName = name.replace('指数', '')
          return shortName.length > 6 ? `${shortName.slice(0, 6)}…` : shortName
        },
      }),
      grid: [{ left: 18, right: 18, top: density === 'compact' ? 76 : 92, height: density === 'compact' ? '29%' : '30%', containLabel: true }, { left: 8, right: 8, bottom: 8, height: '25%', containLabel: true }],
      xAxis: [{ type: 'category', gridIndex: 0, data: dates, boundaryGap: false, axisLabel: { show: false } }, { type: 'category', gridIndex: 1, data: dates, boundaryGap: false, axisLabel: { color: '#819bae', fontSize: 8, hideOverlap: true, interval: Math.max(0, Math.ceil(dates.length / densityTokens(density).maxAxisLabels) - 1) } }],
      yAxis: [{ type: 'value', gridIndex: 0, scale: true, name: '基期=100', nameTextStyle: { color: chartText.axisName, fontSize: 9 }, axisLabel: { color: '#819bae', fontSize: 9 }, splitLine: hideRiskSplitLines() }, { type: 'value', gridIndex: 1, min: -1, max: 1, alignTicks: false, interval: 1, axisLabel: { color: '#819bae', fontSize: 9 }, splitLine: hideRiskSplitLines() }],
      series: [
        { name: '食品区间基线', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: foodLower, stack: 'food-band', symbol: 'none', lineStyle: { color: 'transparent' }, areaStyle: { color: 'transparent' }, tooltip: { show: false }, silent: true },
        { name: '食品波动区间', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: foodBand, stack: 'food-band', symbol: 'none', lineStyle: { color: 'transparent' }, areaStyle: { color: 'rgba(105,240,174,.10)' }, tooltip: { show: false }, silent: true },
        { ...directLine('能源指数', energy, chartColors.secondary, { unit: '指数', showSymbols: false, markLatest: false }), xAxisIndex: 0, yAxisIndex: 0 },
        { ...directLine('食品指数', food, chartColors.positive, { unit: '指数', showSymbols: false }), xAxisIndex: 0, yAxisIndex: 0 },
        ...(hasSelectedIndex ? [{ ...directLine(selectedIndexLabel, selectedIndex, chartColors.primary, { unit: '指数', width: 1.5, showSymbols: false, markLatest: true }), xAxisIndex: 0, yAxisIndex: 0, lineStyle: { color: chartColors.primary, width: 1.5, type: 'dashed' } }] : []),
        { ...directLine('滚动相关', rollingCorrelation, chartColors.primary, { showSymbols: false, width: 1.5, areaColor: 'rgba(0,229,255,.065)' }), xAxisIndex: 1, yAxisIndex: 1, markLine: zeroLine() },
      ],
    }
  }

  function energyFoodOptions(data, density) {
    if (Array.isArray(data.energy) && Array.isArray(data.food)) {
      const relation = {
        r: Number.isFinite(Number(data.correlation)) ? Number(data.correlation) : null,
        lag: Number.isFinite(Number(data.lag)) ? Number(data.lag) : null,
      }
      return buildEnergyFoodChart(data, data.dates || [], data.energy, data.food, data.rollingCorrelation || [], relation, density)
    }
    if (data?.meta) return noDataOptions(data)
    const oil = scopedSeries('crude_oil')
    const gas = scopedSeries('natural_gas')
    const corn = scopedSeries('corn')
    const soybean = scopedSeries('soybean')
    const count = Math.min(oil.values.length, gas.values.length, corn.values.length, soybean.values.length)
    const dates = corn.dates.slice(-count)
    const energy = oil.values.slice(-count).map((value, i) => Number((normalizeIndex(oil.values.slice(-count))[i] * 0.68 + normalizeIndex(gas.values.slice(-count))[i] * 0.32).toFixed(1)))
    const food = corn.values.slice(-count).map((value, i) => Number((normalizeIndex(corn.values.slice(-count))[i] * 0.57 + normalizeIndex(soybean.values.slice(-count))[i] * 0.43).toFixed(1)))
    const relation = bestLag(energy, food, Math.min(3, Math.max(0, count - 3)))
    const rollingCorrelation = energy.map((_, index) => index < 3 ? null : Number(pearson(energy.slice(Math.max(0, index - 5), index + 1), food.slice(Math.max(0, index - 5), index + 1)).toFixed(2)))
    return buildEnergyFoodChart(data, dates, energy, food, rollingCorrelation, relation, density)
  }

  function buildWeatherChart(data, dates, temperature, precipitation, price, cropLabel, cropUnit, extremeCount, density) {
    const base = chartBase()
    const allWeather = [...(temperature || []), ...(precipitation || [])].map(Number).filter(Number.isFinite)
    const limit = Math.max(2.5, Math.ceil(Math.max(...allWeather.map(value => Math.abs(value)), 0) * 1.12 * 2) / 2)
    const threshold = 2
    const barData = values => (values || []).map(value => {
      const numeric = value == null || !Number.isFinite(Number(value)) ? null : Number(value)
      return { value: numeric, itemStyle: { color: numeric == null ? 'transparent' : Math.abs(numeric) >= threshold ? chartColors.danger : numeric >= 0 ? chartColors.primary : chartColors.cool, borderRadius: numeric == null ? 0 : numeric >= 0 ? [3, 3, 0, 0] : [0, 0, 3, 3] } }
    })
    return {
      ...base,
      title: { text: `${dates.length} 个再分析期 · 气温/降水异常 ${extremeCount} 个 · 仅作联动观察`, right: 8, top: 2, textStyle: { color: extremeCount ? chartColors.secondary : '#7893a8', fontSize: density === 'compact' ? 8 : 9, fontWeight: 500 } },
      tooltip: directTooltip(data, { units: { 气温Z: 'Z', 降水Z: 'Z', [`${cropLabel}价格`]: cropUnit } }),
      legend: legendFor(['气温Z', '降水Z', `${cropLabel}价格`], density),
      grid: [{ top: 30, right: 12, height: '34%', left: 8, containLabel: true }, { right: 12, bottom: 34, height: '29%', left: 8, containLabel: true }],
      xAxis: [{ ...axisFor(base, { dates }, density), gridIndex: 0, boundaryGap: true, axisLabel: { show: false } }, { ...axisFor(base, { dates }, density), gridIndex: 1, boundaryGap: false }],
      yAxis: [{ type: 'value', gridIndex: 0, min: -limit, max: limit, alignTicks: false, name: '气象 Z', nameTextStyle: { color: chartColors.primary, fontSize: 9 }, axisLabel: { color: '#819bae', fontSize: 9 }, splitLine: hideRiskSplitLines() }, { type: 'value', gridIndex: 1, scale: true, name: cropUnit, nameTextStyle: { color: chartColors.positive, fontSize: 9 }, axisLabel: { color: '#819bae', fontSize: 9 }, splitLine: hideRiskSplitLines() }],
      series: [
        { name: '气温Z', type: 'bar', xAxisIndex: 0, yAxisIndex: 0, barMaxWidth: densityTokens(density).barWidth, data: barData(temperature), markArea: { silent: true, data: [[{ yAxis: -threshold, itemStyle: { color: chartVisual.risk.safe } }, { yAxis: threshold }], [{ yAxis: threshold, itemStyle: { color: chartVisual.risk.danger } }, { yAxis: limit }], [{ yAxis: -limit, itemStyle: { color: chartVisual.risk.danger } }, { yAxis: -threshold }]] }, markLine: { silent: true, symbol: 'none', label: { show: false }, data: [{ yAxis: 0 }, { yAxis: threshold }, { yAxis: -threshold }], lineStyle: { color: 'rgba(207,229,241,.22)', type: 'dashed' } } },
        { name: '降水Z', type: 'bar', xAxisIndex: 0, yAxisIndex: 0, barMaxWidth: densityTokens(density).barWidth, data: barData(precipitation), itemStyle: { opacity: 0.65 } },
        { ...directLine(`${cropLabel}价格`, price, chartColors.positive, { unit: cropUnit, width: 2.2 }), xAxisIndex: 1, yAxisIndex: 1 },
      ],
    }
  }

  function weatherAgricultureOptions(data, density) {
    const hasTemperature = Array.isArray(data.temperatureZ) || Array.isArray(data.weather)
    if (hasTemperature && Array.isArray(data.price)) {
      const temperature = Array.isArray(data.temperatureZ) ? data.temperatureZ : data.weather
      const precipitation = Array.isArray(data.precipitationZ) ? data.precipitationZ : (data.dates || []).map(() => null)
      const extremeCount = Number.isFinite(Number(data.extremeCount)) ? Number(data.extremeCount) : [...temperature, ...precipitation].filter(value => Math.abs(Number(value)) >= 2).length
      return buildWeatherChart(data, data.dates, temperature, precipitation, data.price, data.cropLabel || selectedCommodity.value.label, data.cropUnit || data.unit || '', extremeCount, density)
    }
    if (data?.meta) return noDataOptions(data)
    const cropKey = ['corn', 'soybean'].includes(selectedCommodity.value.value) ? selectedCommodity.value.value : 'corn'
    const crop = scopedSeries(cropKey)
    const weather = weatherSignal(crop.values.length, Number(filters.time) % 5)
    const extremeCount = weather.filter(value => Math.abs(value) >= 2).length
    return buildWeatherChart(data, crop.dates, weather, crop.dates.map(() => null), crop.values, crop.label, crop.unit, extremeCount, density)
  }

  function noDataOptions(data) {
    const base = chartBase()
    const coverage = data?.meta?.coverage
    const qualityStatus = data?.meta?.qualityStatus
    const qualityIssues = Array.isArray(data?.meta?.qualityIssues) ? data.meta.qualityIssues : []
    const qualityMessage = qualityIssues.map(issue => {
      if (!issue?.message) return ''
      const source = Array.isArray(issue.sourceIds) && issue.sourceIds.length ? `来源：${issue.sourceIds.join('、')}` : ''
      const metric = Array.isArray(issue.metricIds) && issue.metricIds.length ? `指标：${issue.metricIds.join('、')}` : ''
      const scope = [source, metric].filter(Boolean).join('，')
      return scope ? `${issue.message}（${scope}）` : issue.message
    }).filter(Boolean).slice(0, 2).join('；')
    const scopeWarning = data?.meta?.geoScopeWarning
    const missing = Array.isArray(data?.meta?.missingMetrics) && data.meta.missingMetrics.length
      ? ` · 缺失：${data.meta.missingMetrics.join('、')}`
      : ''
    const alternative = data?.meta?.recommendedAlternative
      ? ` · 可替代：${data.meta.recommendedAlternative}`
      : ''
    const noDataReason = data?.meta?.noDataReason
    return {
      ...base,
      title: {
        text: qualityStatus === 'invalid'
          ? `数据质量阻断${qualityMessage ? ` · ${qualityMessage}` : ''}`
          : noDataReason
          ? `${noDataReason}${alternative}`
          : scopeWarning
          ? `暂无可比数据 · ${scopeWarning}`
          : coverage === 'loading'
          ? '正在加载后端数据'
          : coverage === 'notApplicable' ? '该品类不适用'
            : coverage === 'frequencyMismatch' ? `暂无同频数据${missing}${alternative}`
            : coverage === 'unavailable' ? `暂无真实数据${missing}${alternative}` : `暂无可对齐数据${missing}${alternative}`,
        left: 'center',
        top: 'middle',
        width: '80%',
        overflow: 'break',
        textStyle: { color: qualityStatus === 'invalid' ? chartColors.danger : '#7893a8', fontSize: 11, lineHeight: 17, fontWeight: 400, overflow: 'break' },
      },
      xAxis: { ...base.xAxis, data: [] },
      yAxis: { ...base.yAxis, splitLine: { show: false } },
      // Clear a previous chart's legend when a live series becomes blocked
      // (for example C16 on an energy/metal commodity).  Without an explicit
      // empty legend, ECharts keeps the merged legend names and warns that
      // those series no longer exist.
      legend: { data: [] },
      series: [],
    }
  }

  function backendNoData(data, missingMetrics = []) {
    const existing = Array.isArray(data?.meta?.missingMetrics) ? data.meta.missingMetrics : []
    const missing = [...new Set([...existing, ...missingMetrics].filter(Boolean))]
    return noDataOptions({
      ...data,
      meta: {
        ...(data?.meta || {}),
        coverage: 'unavailable',
        missingMetrics: missing,
      },
    })
  }

  function c14DeviationUnavailable(data) {
    const method = data?.meta?.method || {}
    const minSamples = Number(method.minSamples)
    const sampleCount = Number(data?.meta?.sampleCount)
    const visibleCount = Number.isFinite(sampleCount)
      ? sampleCount
      : Array.isArray(data?.dates) ? data.dates.length : 0
    const sampleHint = Number.isFinite(minSamples) && minSamples > 0 && visibleCount > 0 && visibleCount < minSamples
      ? `当前仅有 ${visibleCount} 个同频时点，无法满足至少 ${minSamples} 个历史样本基线`
      : '当前缺少足够的同频历史样本建立基线'
    return noDataOptions({
      ...data,
      meta: {
        ...(data?.meta || {}),
        coverage: 'unavailable',
        missingMetrics: [],
        noDataReason: `暂无可计算偏离度 · ${sampleHint}`,
      },
    })
  }

  function hasNumericArray(value) {
    return Array.isArray(value)
      && value.length > 0
      && value.some(item => item != null && Number.isFinite(Number(item)))
  }

  function hasPointRows(value) {
    return Array.isArray(value)
      && value.length > 0
      && value.some(item => Array.isArray(item)
        && item.length >= 2
        && Number.isFinite(Number(item[0]))
        && Number.isFinite(Number(item[1])))
  }

  function calendarAnomalyOptions(data, density) {
    if (Array.isArray(data.calendar) && data.calendar.length) {
      const months = data.calendar.map(item => String(item[0]).match(/^(\d{4})[.-](\d{2})/)?.[0] || String(item[0]).slice(0, 7))
      const rowLabel = selectedCommodity.value.label || '当前品类'
      const values = data.calendar.map((item, index) => [months[index], 0, item[1] == null ? null : Number(item[1])])
      const valid = values.map(item => item[2]).filter(value => Number.isFinite(value))
      const maximum = Math.max(3, Math.ceil(Math.max(...valid.map(value => Math.abs(value)), 0)))
      // A multi-year overview can contain 60–80 monthly cells. Rendering a
      // value label in every cell makes the heatmap unreadable (the labels
      // overlap even though the x-axis itself is sampled). Keep a small,
      // evenly spaced set of labels for dense calendars; the tooltip and
      // accessible description still expose every underlying value.
      const valueLabelLimit = density === 'compact' ? 0 : densityTokens(density).maxAxisLabels * 2
      const valueLabelInterval = valueLabelLimit > 0
        ? Math.max(1, Math.ceil(values.length / valueLabelLimit))
        : Number.POSITIVE_INFINITY
      return {
        animationDuration: chartVisual.animation.enter,
        title: { text: `${rowLabel} · ${valid.length}/${values.length} 个真实月份 · 环比 Z-score`, left: 8, top: 2, width: '54%', textStyle: { color: '#a9c3d3', fontSize: density === 'compact' ? 8 : 9, fontWeight: 500, overflow: 'truncate' }, ellipsis: '…' },
        tooltip: { ...chartBase().tooltip, trigger: 'item', formatter: params => `${params.value[0]}<br/>${rowLabel}<br/>环比 Z-score：${formatChartValue(params.value[2], 'Z', 2)}` },
        visualMap: { show: true, type: 'continuous', calculable: false, orient: 'horizontal', right: 8, top: 2, min: -maximum, max: maximum, itemWidth: density === 'compact' ? 52 : 76, itemHeight: 6, text: ['正异常', '负异常'], textGap: 3, textStyle: { color: '#a9c3d3', fontSize: 7 }, inRange: { color: ['#3978a8', '#173c59', '#0b243e', '#9d692e', '#ff5252'] } },
        grid: { left: 42, right: 14, top: '34%', bottom: '28%', containLabel: true },
        xAxis: { type: 'category', data: months, axisLabel: { color: '#a9bfce', fontSize: 8, interval: Math.max(0, Math.ceil(months.length / densityTokens(density).maxAxisLabels) - 1) }, axisLine: { lineStyle: { color: chartColors.axis } }, axisTick: { show: false } },
        yAxis: { type: 'category', data: [rowLabel], axisLabel: { color: '#c4dbe9', fontSize: 8 }, axisLine: { show: false }, axisTick: { show: false } },
        series: [{ name: '环比 Z-score', type: 'heatmap', data: values, label: { show: density !== 'compact', color: '#effbff', fontSize: 8, formatter: params => {
          const index = Number(params?.dataIndex)
          if (density === 'compact' || (Number.isFinite(index) && index % valueLabelInterval !== 0 && index !== values.length - 1)) return ''
          return params.value[2] == null ? '—' : Number(params.value[2]).toFixed(1)
        } }, itemStyle: { borderColor: 'rgba(4,18,40,.9)', borderWidth: 2 }, emphasis: { itemStyle: { borderColor: '#e9fcff', borderWidth: 1 } } }],
      }
    }
    return noDataOptions(data)
  }

  function pressureOptions(data, density) {
    const isFiniteValue = value => value != null && Number.isFinite(Number(value))
    const supplyGap = Array.isArray(data.supplyGap) ? data.supplyGap : []
    const supplyGapRate = Array.isArray(data.supplyGapRate) ? data.supplyGapRate : []
    const supplyGapScoreMethod = Array.isArray(data.supplyGapScoreMethod) ? data.supplyGapScoreMethod : []
    const inventory = Array.isArray(data.inventoryPressure) ? data.inventoryPressure : []
    const inventoryZ = Array.isArray(data.inventoryZ) ? data.inventoryZ : []
    const composite = Array.isArray(data.composite) ? data.composite : []
    const gapRateBasis = data.supplyGapRateBasis || data.meta?.method?.gapRateBasis
    const inventoryBasis = data.inventoryBasis || data.meta?.method?.inventoryBasis
    const gapRateLabel = gapRateBasis === 'ending_inventory_depletion_over_demand'
      ? '期末库存变动率（相对需求）'
      : gapRateBasis === 'supply_plus_net_trade_minus_demand'
        ? '净供给缺口率（生产+进口−出口）'
        : '供需缺口率'
    const inventoryZLabel = inventoryBasis === 'stock_to_use_ratio'
      ? '库存/消费比历史 Z-score'
      : '库存历史 Z-score'
    // A missing inventory baseline makes the weighted composite undefined,
    // but it must not hide a real supply/demand pressure component. Pick the
    // latest point available from either series and render a supply-only
    // gauge when the composite is not computable.
    const latestCompositeIndex = composite.findLastIndex((value, index) => (
      isFiniteValue(value)
      && isFiniteValue(supplyGap[index])
    ))
    const latestSupplyIndex = supplyGap.findLastIndex(isFiniteValue)
    const latestIndex = Math.max(latestCompositeIndex, latestSupplyIndex)
    if (latestIndex < 0) {
      const frequencyMismatch = data?.meta?.coverage === 'frequencyMismatch'
      return noDataOptions({
        ...data,
        meta: {
          ...(data.meta || {}),
          coverage: 'unavailable',
          missingMetrics: frequencyMismatch ? [] : ['inventory_history'],
          noDataReason: frequencyMismatch
            ? '暂无可计算压力 · 当前仅有低频真实数据或缺少此前同频基准'
            : data?.meta?.noDataReason,
        },
      })
    }
    const base = chartBase()
    const auxiliary = data.auxiliary || data.meta?.auxiliary || {}
    const auxiliaryText = ['GSCPI', 'SCFI', 'CCFI'].map(name => auxiliary[name] == null ? `${name}：辅助背景` : `${name}：${formatChartValue(auxiliary[name], '', 1)}`).join(' · ')
    const hasComposite = isFiniteValue(composite[latestIndex]) && isFiniteValue(supplyGap[latestIndex])
    const latestInventory = isFiniteValue(inventory[latestIndex]) ? Number(inventory[latestIndex]) : null
    const latestSupply = Number(supplyGap[latestIndex])
    const latestComposite = hasComposite ? Number(composite[latestIndex]) : null
    const trendValues = hasComposite ? composite : supplyGap
    const latestDisplayValue = hasComposite ? latestComposite : latestSupply
    const previousIndex = trendValues.slice(0, latestIndex).findLastIndex(isFiniteValue)
    const previousComposite = previousIndex >= 0 ? Number(trendValues[previousIndex]) : latestDisplayValue
    const latestGapRate = isFiniteValue(supplyGapRate[latestIndex]) ? Number(supplyGapRate[latestIndex]) : null
    const latestInventoryZ = isFiniteValue(inventoryZ[latestIndex]) ? Number(inventoryZ[latestIndex]) : null
    const latestGapMethod = supplyGapScoreMethod[latestIndex] || data.meta?.method?.supplyFallback || null
    const direction = latestDisplayValue > previousComposite ? '↑' : latestDisplayValue < previousComposite ? '↓' : '→'
    const riskColor = value => value >= 70 ? chartColors.danger : value >= 40 ? chartColors.secondary : chartColors.positive
    const pressureValueLabel = value => {
      const numeric = Number(value)
      if (!Number.isFinite(numeric)) return '—'
      if (numeric === 0 || numeric === 100) return String(numeric)
      return numeric.toFixed(1).replace(/\.0$/, '')
    }
    const shortageCap = Number(data.meta?.method?.shortageCap)
    const shortageCapPercent = Number.isFinite(shortageCap) ? shortageCap * 100 : null
    const cappedByShortage = latestDisplayValue === 100
      && latestGapRate != null
      && shortageCapPercent != null
      && latestGapRate >= shortageCapPercent
    const extremeLabel = latestDisplayValue === 0
      ? ' · 下限'
      : latestDisplayValue === 100
        ? cappedByShortage ? ` · 上限（缺口≥${shortageCapPercent.toFixed(0)}%）` : ' · 上限'
        : ''
    const inventoryLabel = latestInventory == null ? ' · 库存历史不足（无此前同频基准）' : ''
    const estimateLabel = latestGapMethod === 'relative_gap'
      ? ' · 供需缺口估算'
      : latestGapMethod === 'relative_gap_initial'
        ? ' · 首期估算'
        : ''
    const effectiveFrequency = data.meta?.effectiveFrequency
    const fallbackLabel = data.meta?.coverage === 'frequencyFallback' && effectiveFrequency
      ? ` · ${effectiveFrequency === 'annual' ? '年度' : effectiveFrequency === 'quarterly' ? '季度' : '低频'}发布`
      : ''
    const centers = !hasComposite
      ? [['50%', '36%']]
      : latestInventory == null
        ? [['30%', '36%'], ['70%', '36%']]
        : [['18%', '35%'], ['50%', '35%'], ['82%', '35%']]
    const gauge = (name, value, index) => ({
      name,
      type: 'gauge',
      center: centers[index],
      radius: latestInventory == null
        ? (index === 0 ? '36%' : '31%')
        : (index === 0 ? '36%' : '29%'),
      min: 0, max: 100, alignTicks: false, startAngle: 205, endAngle: -25,
      progress: { show: true, width: index === 0 ? (density === 'compact' ? 8 : 10) : (density === 'compact' ? 6 : 7), itemStyle: { color: riskColor(value) } },
      axisLine: { lineStyle: { width: index === 0 ? (density === 'compact' ? 8 : 10) : (density === 'compact' ? 6 : 7), color: [[0.4, 'rgba(105,240,174,.17)'], [0.7, 'rgba(255,171,64,.19)'], [1, 'rgba(255,82,82,.21)']] } },
      axisTick: { show: false }, splitLine: { show: false }, axisLabel: { show: false }, pointer: { show: false }, anchor: { show: false },
      title: { show: true, offsetCenter: [0, '44%'], color: chartText.legend, fontSize: density === 'compact' ? 8 : 9 },
      detail: { show: true, offsetCenter: [0, '4%'], color: riskColor(value), fontSize: density === 'compact' ? 13 : 16, fontWeight: 700, formatter: pressureValueLabel },
      data: [{ name, value }],
    })
    return {
      ...base,
      title: { text: `${hasComposite ? '压力构成 · 综合' : '供需压力 · '}${pressureValueLabel(latestDisplayValue)} ${direction}${extremeLabel}${inventoryLabel}${estimateLabel}${fallbackLabel}`, left: 8, top: 2, width: '70%', textStyle: { color: riskColor(latestDisplayValue), fontSize: density === 'compact' ? 9 : 10, fontWeight: 600, overflow: 'truncate' }, ellipsis: '…' },
      tooltip: {
        ...directTooltip(data, { trigger: 'item', unit: '/ 100', maximumFractionDigits: 1 }),
        formatter: params => {
          const detail = params.name === '供需压力' && latestGapRate != null
            ? `<br/>${gapRateLabel}：${latestGapRate >= 0 ? '+' : ''}${latestGapRate.toFixed(1)}%`
            : params.name === '库存压力' && latestInventoryZ != null
              ? `<br/>${inventoryZLabel}：${latestInventoryZ.toFixed(2)}`
              : ''
          return `${params.name}<br/>压力：${formatChartValue(params.value, '/ 100', 1)}${detail}<br/><span style="color:#7893a8">数值越高压力越大<br/>${auxiliaryText}</span>`
        },
      },
      graphic: [
        { type: 'text', right: 8, top: 3, silent: true, style: { text: `截至 ${data.meta?.latestAvailableDate || data.dates?.[latestIndex] || '—'}`, fill: chartText.muted, font: `${density === 'compact' ? 8 : 9}px sans-serif`, textAlign: 'right' } },
        { type: 'text', left: 'center', top: density === 'compact' ? '58%' : '60%', silent: true, z: 5, style: { text: '0–39 正常   40–69 关注   70–100 高压', fill: chartText.muted, font: `${density === 'compact' ? 8 : 9}px sans-serif`, textAlign: 'center' } },
        { type: 'text', left: 8, bottom: density === 'compact' ? 8 : 10, silent: true, z: 5, style: { text: `${hasComposite ? '综合压力趋势' : '供需压力趋势'} · ${pressureValueLabel(latestDisplayValue)}${extremeLabel}`, fill: riskColor(latestDisplayValue), font: `${density === 'compact' ? 8 : 9}px sans-serif` } },
      ],
      grid: { left: 8, right: 8, bottom: density === 'compact' ? 18 : 20, height: density === 'compact' ? '25%' : '28%', containLabel: false },
      xAxis: { type: 'category', data: data.dates, show: false, boundaryGap: false },
      yAxis: { type: 'value', min: 0, max: 100, alignTicks: false, show: false },
      series: [
        ...(hasComposite
          ? [
            gauge('综合压力', latestComposite, 0),
            gauge('供需压力', latestSupply, 1),
            ...(latestInventory == null ? [] : [gauge('库存压力', latestInventory, 2)]),
          ]
          : [gauge('供需压力', latestSupply, 0)]),
        {
          ...directLine(hasComposite ? '综合压力趋势' : '供需压力趋势', trendValues, riskColor(latestDisplayValue), {
            unit: '/ 100',
            width: 1.8,
            areaColor: 'rgba(255,171,64,.08)',
            showSymbols: false,
            markLatest: false,
          }),
          z: 3,
          silent: true,
          tooltip: { show: false },
        },
      ],
    }
  }

  return function buildOption(chartId, data, { rankingMode = 'import', structureMode = 'import', deviationDetail = false, visualDensity = 'standard' } = {}) {
    if (!data?.meta && !hasLegacySeries) {
      return noDataOptions({
        ...(data || {}),
        meta: { coverage: 'unavailable', isDemo: false },
      })
    }
    if (data?.meta && data.meta.qualityStatus === 'invalid') return noDataOptions(data)
    if (data?.meta && ['loading', 'unavailable', 'notApplicable'].includes(data.meta.coverage)) {
      const deviationMissing = Array.isArray(data.meta.missingMetrics) && data.meta.missingMetrics.includes('deviation')
      if (chartId === 'C14' && !deviationDetail && deviationMissing && hasNumericArray(data.values)) {
        return c14DeviationUnavailable(data)
      }
      return noDataOptions(data)
    }
    // C18 has a more specific empty-state explanation: a frequency mismatch
    // can mean that real low-frequency supply data exists, but a pressure
    // score cannot be computed without a prior same-frequency inventory
    // baseline. Let its builder express that distinction instead of showing
    // the raw metric list as if the source data were absent.
    if (data?.meta && data.meta.coverage === 'frequencyMismatch') {
      if (chartId === 'C18') return pressureOptions(data, visualDensity)
      if (chartId === 'C14' && !deviationDetail && hasNumericArray(data.values)) {
        return c14DeviationUnavailable(data)
      }
      // C11 can still contain a truthful partial risk vector when one of its
      // supporting metrics is only available at another cadence. Its own
      // renderer already reduces the vector to real dimensions and switches
      // to metric cards below three values, so do not discard those values as
      // if the whole chart were unavailable.
      if (!(chartId === 'C11' && hasNumericArray(data.riskValues))) return noDataOptions(data)
    }
    const dateRequired = !['C07', 'C09', 'C11', 'C13', 'C17'].includes(chartId)
    // C14's compact cross-category view is a valid category-only payload
    // when the selected product has no same-frequency history. It renders
    // ``categoryRows`` and deliberately has no time-series ``dates``; do not
    // turn that partial ranking into a misleading empty-state panel.
    const hasC14CategoryDeviation = chartId === 'C14'
      && !deviationDetail
      && Array.isArray(data?.categoryRows)
      && data.categoryRows.some(row => Number.isFinite(Number(row?.z)))
    if (data?.meta && dateRequired && (!Array.isArray(data.dates) || !data.dates.length) && !hasC14CategoryDeviation) return noDataOptions(data)
    // All live chart responses carry ``meta``.  Validate the fields each
    // visual actually needs before entering an option builder: otherwise a
    // partially populated response could accidentally activate one of the
    // historical mock-series branches (or throw while dereferencing a
    // missing array).  Legacy, metadata-free payloads remain supported for
    // the standalone option-builder tests and older integrations.
    if (data?.meta) {
      const missingByChart = {
        C01: [
          !hasNumericArray(data.values) && 'price',
        ],
        C02: [!hasNumericArray(data.values) && 'price'],
        C04: [
          !hasNumericArray(data.z)
            && !hasNumericArray(data.selectedZ)
            && 'anomaly',
        ],
        C05: [
          !hasNumericArray(data.imports) && 'imports',
          !hasNumericArray(data.exports) && 'exports',
        ],
        C06: [
          !hasNumericArray(data.supply) && 'supply',
          !hasNumericArray(data.demand) && 'demand',
          !hasNumericArray(data.stock) && 'inventory',
        ],
        C10: [
          !hasNumericArray(data.values) && 'price',
          !(hasPointRows(data.points) || hasNumericArray(data.netImport)) && 'net_import',
        ],
        C11: [!hasNumericArray(data.riskValues) && 'risk_dimensions'],
        C13: [
          !(Array.isArray(data.nodes) && data.nodes.length) && 'nodes',
          !(Array.isArray(data.links) && data.links.length) && 'trade_flow',
        ],
        C14: [
          ![data.z, data.inventoryZ, data.importsZ, data.balanceZ].some(hasNumericArray)
            && !(Array.isArray(data.categoryRows) && data.categoryRows.some(row => Number.isFinite(Number(row?.z))))
            && 'deviation',
          deviationDetail && !hasNumericArray(data.values) && 'price',
          deviationDetail && !hasNumericArray(data.lower) && 'lower_band',
          deviationDetail && !hasNumericArray(data.upper) && 'upper_band',
        ],
        C15: [
          !hasNumericArray(data.energy) && 'energy_index',
          !hasNumericArray(data.food) && 'food_index',
        ],
        C16: [
          !(hasNumericArray(data.temperatureZ) || hasNumericArray(data.weather)) && 'weather',
          !hasNumericArray(data.price) && 'price',
        ],
      }[chartId]
      const missing = (missingByChart || []).filter(Boolean)
      if (missing.length) {
        const deviationUnavailable = chartId === 'C14'
          && !deviationDetail
          && missing.includes('deviation')
          && hasNumericArray(data.values)
        if (deviationUnavailable) return c14DeviationUnavailable(data)
        return backendNoData(data, missing)
      }
    }
    if (data?.meta && chartId === 'C07' && !data.summaryRows?.length && !data.importRows?.length && !data.exportRows?.length) return noDataOptions(data)
    if (data?.meta && chartId === 'C09' && !data.tradeParts?.length && !data.importRows?.length && !data.exportRows?.length && !data.usageParts?.length) return noDataOptions(data)
    if (data?.meta && chartId === 'C14' && deviationDetail && !data.values?.some(value => value != null)) return noDataOptions({ ...data, meta: { ...(data.meta || {}), coverage: 'unavailable', missingMetrics: ['price'] } })
    if (data?.meta && chartId === 'C13' && !data.links?.length) return noDataOptions(data)
    if (data?.meta && chartId === 'C17' && !data.calendar?.length) return noDataOptions(data)
    switch (chartId) {
      case 'C01': return priceOptions(data, { density: visualDensity })
      case 'C02': return changeOptions(data, visualDensity)
      case 'C04': return anomalyOptions(data, visualDensity)
      case 'C05': return tradeTrendOptions(data, visualDensity)
      case 'C06': return supplyOptions(data, visualDensity)
      case 'C07': return rankingOptions(data, rankingMode, visualDensity)
      case 'C09': return structureOptions(data, structureMode, visualDensity)
      case 'C10': return correlationOptions(data, visualDensity)
      case 'C11': return radarOptions(data, 'risk', visualDensity)
      case 'C12': return indexOptions(data, visualDensity)
      case 'C13': return sankeyOptions(data, visualDensity)
      case 'C14': return deviationDetail ? priceOptions(data, { band: true, density: visualDensity }) : deviationSmallMultiplesOptions(data, visualDensity)
      case 'C15': return energyFoodOptions(data, visualDensity)
      case 'C16': return weatherAgricultureOptions(data, visualDensity)
      case 'C17': return calendarAnomalyOptions(data, visualDensity)
      case 'C18': return pressureOptions(data, visualDensity)
      default: return priceOptions(data, { density: visualDensity })
    }
  }
}
