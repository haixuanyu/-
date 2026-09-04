import test from 'node:test'
import assert from 'node:assert/strict'
import * as Cesium from 'cesium'
import { buildArcTransition, modulo } from '../src/utils/arcMotion.js'
import { formatNumber, formatPercent } from '../src/utils/formatters.js'
import { downsampleChartPayload, downsamplePoints, downsampleSeries } from '../src/utils/dataSampling.js'
import {
  chartOptionStructureSignature,
  clearDashboardOptionCache,
  configureDashboardChartAnimation,
  getCachedDashboardOption,
  optimizeDashboardChartOption,
} from '../src/utils/chartOptionOptimization.js'
import { enqueueChartUpdate } from '../src/utils/chartRenderQueue.js'
import { clearMapLayerCache, fetchMapLayer, fetchMapLayerCatalog } from '../src/map/mapApi.js'
import {
  getIndustryCapacityScore,
  getIndustryLocationColor,
  getDisasterRiskColor,
  isForeignPipelineNode,
  isPipelineNetworkPayload,
  MAP_LAYER_CATALOG,
  normalizePipeline,
  mergeIndustryLocationItems,
  selectMostSevereRisks,
  selectTopIndustryLocations,
  selectVisibleRoutes,
} from '../src/map/layerRegistry.js'
import {
  buildFlowTrailGeometryData,
  FLOW_TRAIL_MAX_DURATION,
  FLOW_TRAIL_MIN_DURATION,
  FLOW_TRAIL_POINT_COUNT,
  flowDurationForPositions,
  flowTrailVisualAt,
  resampleCartesianPath,
  stableRoutePhase,
} from '../src/map/flowTrailPrimitive.js'
import { CHART_HISTORY_START_YEAR, useDashboardFilters } from '../src/state/dashboardFilters.js'
import { DEFAULT_NEWS_PROVIDER_CATALOG, normalizeNewsSourceConfig, useNewsSources } from '../src/state/newsSources.js'
import { normalizeDashboardPayload, validateDashboardPayload } from '../src/utils/chartDataValidation.js'
import { evaluateDashboardPerformance, summarizeDashboardPerformance } from '../src/utils/dashboardPerformance.js'
import { buildNodeLabelText, createNodeValueScale, getNodePixelSize } from '../src/map/nodeVisuals.js'
import { flattenNewsItems, newsCardType, safeMediaUrl, trustedVideoEmbed } from '../src/utils/newsMedia.js'

function inboundRoute(id, foreignCode, amount, warehouseId = 'WH-SH') {
  return {
    id,
    from: { id: `country-${foreignCode}`, code: foreignCode, name: `节点 ${foreignCode}`, lon: -100 + Number(foreignCode.slice(-1) || 0), lat: 30 },
    to: { id: `warehouse-${warehouseId}`, warehouseId, nodeType: 'warehouse', countryCode: '156', name: warehouseId, lon: 121, lat: 31 },
    warehouseId,
    routeSource: 'warehouse',
    mappingStatus: 'warehouse-mapped',
    measureType: 'value',
    amount,
    tradeValue: amount,
    unit: 'USD',
    flows: ['imports'],
  }
}

test('map layer catalog only exposes layers with meaningful map information', () => {
  assert.deepEqual(
    MAP_LAYER_CATALOG.map(layer => layer.id),
    ['base', 'trade-route', 'risk', 'weather', 'mineral-location', 'port-location', 'news-event', 'label'],
  )
  const newsLayer = MAP_LAYER_CATALOG.find(layer => layer.id === 'news-event')
  assert.equal(newsLayer?.modes, undefined)
})

test('industry and disaster markers use disjoint semantic color palettes', () => {
  const disasterColors = new Set(['#ff5252', '#ffab40', '#ffe066', '#69f0ae'])
  const mine = getIndustryLocationColor({ locationType: 'mine', color: '#ff5252' })
  const mineArea = getIndustryLocationColor({ locationType: 'mining_area', color: '#ffab40' })
  const port = getIndustryLocationColor({ locationType: 'port', color: '#ff5252' })

  assert.equal(mine, '#b388ff')
  assert.equal(mineArea, '#9c6ade')
  assert.equal(port, '#5cc8ff')
  assert.equal([...new Set([mine, mineArea, port])].every(color => !disasterColors.has(color)), true)
  assert.equal(getDisasterRiskColor({ riskLevel: 'high', color: '#b388ff' }), '#ff5252')
  assert.equal(getDisasterRiskColor({ riskLevel: 'medium' }), '#ffab40')
})

test('risk markers keep only the most severe record for the same name', () => {
  const selected = selectMostSevereRisks([
    { id: 'shared-low', name: ' Shared storm ', riskLevel: 'green', severity: 9, value: 99 },
    { id: 'shared-red', name: 'shared storm', riskLevel: 'red', severity: 1, value: 10 },
    { id: 'shared-orange-high', name: 'shared storm', riskLevel: 'orange', severity: 20, value: 200 },
    { id: 'other', name: 'Other event', riskLevel: 'yellow', severity: 1, value: 5 },
  ])
  assert.deepEqual(selected.map(item => item.id), ['shared-red', 'other'])
  assert.deepEqual(selected[0].duplicateRecordIds, ['shared-low', 'shared-orange-high'])
})

test('natural-gas pipeline payloads normalize as grounded multi-point paths', () => {
  const payload = {
    representation: 'pipeline_network',
    items: [{
      id: 'map-pipeline-test',
      entityType: 'pipeline',
      name: '测试主干线',
      from: { name: '起点', lon: 105, lat: 37 },
      to: { name: '终点', lon: 113, lat: 30 },
      path: [
        { id: 'a', name: '起点', lon: 105, lat: 37, hub: true },
        { id: 'b', name: '枢纽', lon: 109, lat: 34, hub: true },
        { id: 'c', name: '终点', lon: 113, lat: 30, hub: true },
      ],
    }],
  }
  assert.equal(isPipelineNetworkPayload(payload), true)
  const pipeline = normalizePipeline(payload.items[0])
  assert.equal(pipeline.entityType, 'pipeline')
  assert.equal(pipeline.path.length, 3)
  assert.deepEqual([pipeline.from.lon, pipeline.from.lat], [105, 37])
  assert.deepEqual([pipeline.to.lon, pipeline.to.lat], [113, 30])
  assert.equal(JSON.stringify(pipeline).includes('WORLD'), false)
  assert.equal(isPipelineNetworkPayload({ representation: 'trade_routes', items: [] }), false)
})

test('natural-gas pipeline payloads preserve foreign cross-border nodes', () => {
  const pipeline = normalizePipeline({
    id: 'cross-border-test',
    entityType: 'pipeline',
    path: [
      { id: 'foreign-source', name: '境外气源', lon: 80, lat: 44, countryCode: '398', countryName: '哈萨克斯坦', nodeType: 'cross-border', foreign: true },
      { id: 'china-entry', name: '新疆霍尔果斯', lon: 80.42, lat: 44.21, countryCode: '156', countryName: '中国', hub: true },
    ],
  })
  assert.equal(isForeignPipelineNode(pipeline.path[0]), true)
  assert.equal(pipeline.path[0].countryName, '哈萨克斯坦')
  assert.equal(pipeline.path[0].nodeType, 'cross-border')
  assert.equal(isForeignPipelineNode(pipeline.path[1]), false)
})

function outboundRoute(id, foreignCode, amount) {
  const route = inboundRoute(id, foreignCode, amount)
  return {
    ...route,
    from: route.to,
    to: route.from,
    flows: ['exports'],
  }
}

test('partial trade routes keep one largest inbound route per foreign node', () => {
  const routes = [
    inboundRoute('foreign-a-small', '840', 100, 'WH-SH'),
    inboundRoute('foreign-a-large', '840', 200, 'WH-GD'),
    inboundRoute('foreign-a-duplicate', '840', 150, 'WH-SH'),
    inboundRoute('foreign-b', '032', 80, 'WH-SH'),
    outboundRoute('foreign-a-export', '840', 999),
  ]

  const partial = selectVisibleRoutes(routes, 'partial')
  assert.deepEqual(partial.map(route => route.id), ['foreign-a-large', 'foreign-b'])
  assert.equal(partial.every(route => route.flows.includes('imports')), true)

  const full = selectVisibleRoutes(routes, 'full')
  assert.equal(full.length, 4)
  assert.equal(full.some(route => route.id === 'foreign-a-duplicate'), true)
  assert.equal(full.some(route => route.id === 'foreign-a-export'), true)

  const manyForeignNodes = Array.from({ length: 12 }, (_, index) => inboundRoute(
    `foreign-${index}`,
    String(840 + index),
    1_000 - index,
    `WH-${index}`,
  ))
  assert.equal(selectVisibleRoutes(manyForeignNodes, 'partial').length, 12)
})

test('flow trails assign one deterministic phase to every visible route', () => {
  assert.equal(stableRoutePhase('route-a'), stableRoutePhase('route-a'))
  assert.notEqual(stableRoutePhase('route-a'), stableRoutePhase('route-b'))
  assert.ok(stableRoutePhase('route-a') >= 0)
  assert.ok(stableRoutePhase('route-a') < 1)

  const routes = [
    {
      id: 'route-a',
      amount: 100,
      color: '#ff5252',
      positions: [new Cesium.Cartesian3(0, 0, 0), new Cesium.Cartesian3(1000, 0, 0)],
    },
    {
      id: 'route-b',
      amount: 10_000,
      color: '#69f0ae',
      positions: [new Cesium.Cartesian3(0, 1000, 0), new Cesium.Cartesian3(5000, 1000, 0)],
    },
  ]
  const data = buildFlowTrailGeometryData(routes)
  assert.equal(data.routeCount, routes.length)
  assert.equal(data.vertexCount, routes.length * FLOW_TRAIL_POINT_COUNT)
  assert.equal(data.phases[0], data.phases[FLOW_TRAIL_POINT_COUNT - 1])
  assert.equal(data.phases[FLOW_TRAIL_POINT_COUNT], data.phases[data.vertexCount - 1])
  assert.ok(data.headSizes[FLOW_TRAIL_POINT_COUNT] > data.headSizes[0])
  assert.ok(Math.abs(data.colors[0] - 1) < 1e-6)
  assert.ok(data.colors[1] > 0.3 && data.colors[1] < 0.4)
  assert.ok(data.colors[FLOW_TRAIL_POINT_COUNT * 4 + 1] > 0.9)

})

test('flow trail path sampling and visual ramp are smooth and bounded', () => {
  const start = new Cesium.Cartesian3(0, 0, 0)
  const middle = new Cesium.Cartesian3(50, 30, 0)
  const end = new Cesium.Cartesian3(100, 0, 0)
  const sampled = resampleCartesianPath([start, middle, end])
  assert.equal(sampled.length, FLOW_TRAIL_POINT_COUNT)
  assert.ok(Cesium.Cartesian3.equalsEpsilon(sampled[0], start, 0, 1e-9))
  assert.ok(Cesium.Cartesian3.equalsEpsilon(sampled.at(-1), end, 0, 1e-9))

  const tail = flowTrailVisualAt(0)
  const middleVisual = flowTrailVisualAt(0.5)
  const head = flowTrailVisualAt(1)
  assert.ok(tail.alpha < middleVisual.alpha && middleVisual.alpha < head.alpha)
  assert.ok(tail.sizeFactor < middleVisual.sizeFactor && middleVisual.sizeFactor < head.sizeFactor)
  assert.equal(tail.alpha, 0.06)
  assert.equal(head.alpha, 0.95)

  const shortDuration = flowDurationForPositions([start, end])
  const longDuration = flowDurationForPositions([start, new Cesium.Cartesian3(30_000_000, 0, 0)])
  assert.ok(shortDuration >= FLOW_TRAIL_MIN_DURATION && shortDuration < FLOW_TRAIL_MIN_DURATION + 0.01)
  assert.equal(longDuration, FLOW_TRAIL_MAX_DURATION)
})

test('arc motion wraps downward items through the opposite edge', () => {
  const result = buildArcTransition([0, 1, 2, 3, 4], 2, ['a', 'b', 'c', 'd', 'e'])
  assert.deepEqual(result.finalSlots, [2, 3, 4, 0, 1])
  assert.deepEqual(result.startSlots, [0, 1, 2, -2, -1])
  assert.deepEqual(result.ghosts.map(({ label, slot, targetSlot }) => [label, slot, targetSlot]), [
    ['d', 3, 5],
    ['e', 4, 6],
  ])
})

test('arc motion wraps upward items through the opposite edge', () => {
  const result = buildArcTransition([0, 1, 2, 3, 4], -2, ['a', 'b', 'c', 'd', 'e'])
  assert.deepEqual(result.finalSlots, [3, 4, 0, 1, 2])
  assert.equal(modulo(-2, 5), 3)
  assert.deepEqual(result.ghosts.map(({ label }) => label), ['a', 'b'])
})

test('arc motion uses option labels for ghost buttons in both directions', () => {
  const options = ['2022', '2023', '2024', '2025', '2026'].map(label => ({ label, value: label }))
  const forward = buildArcTransition([0, 1, 2, 3, 4], 2, options)
  const backward = buildArcTransition([0, 1, 2, 3, 4], -2, options)
  assert.deepEqual(forward.ghosts.map(({ label }) => label), ['2025', '2026'])
  assert.deepEqual(backward.ghosts.map(({ label }) => label), ['2022', '2023'])
})

test('dashboard time options cover the configured history and append the overview scope', () => {
  const { timeOptions } = useDashboardFilters()
  const currentYear = new Date().getFullYear()
  assert.equal(Number(timeOptions[0].value), CHART_HISTORY_START_YEAR)
  assert.equal(Number(timeOptions.at(-2).value), currentYear)
  assert.equal(timeOptions.at(-1).value, 'all')
  assert.equal(timeOptions.at(-1).label, '总览')
  assert.equal(timeOptions.length, currentYear - CHART_HISTORY_START_YEAR + 2)
})

test('dashboard period stays an internal compatibility value', () => {
  const { filters, setPeriod } = useDashboardFilters()
  const initialPeriod = filters.period
  setPeriod('quarter')
  assert.equal(filters.period, initialPeriod)
})

test('number formatters handle units and invalid values consistently', () => {
  assert.equal(formatNumber(12345), '12,345')
  assert.equal(formatNumber('bad'), '—')
  assert.equal(formatPercent(12.34, 1), '12.3%')
})

test('2D node labels keep the real value and unit visible', () => {
  assert.equal(buildNodeLabelText({ name: '美国', metric: '真实数据库节点', value: 197.5309, unit: 'USD/ton' }), '美国\n197.53 USD/ton')
  assert.equal(buildNodeLabelText({ name: '美国', entityType: 'price', metric: '197.531 USD/ton', changePct: 6.08 }), '美国\n197.531 USD/ton · ↑6.08%')
  assert.equal(buildNodeLabelText({ name: '山东省', metric: '节点汇总 275,345 metric_ton · 1 条当前可见航线' }), '山东省\n节点汇总 275,345 metric_ton · 1 条当前可见航线')
})

test('2D node sizes scale within a layer without converting missing values to zero', () => {
  const scale = createNodeValueScale([{ value: -10 }, { value: 25 }, { value: null }])
  assert.deepEqual(scale, { min: 10, max: 25 })
  assert.equal(getNodePixelSize(-10, scale, { minSize: 8, maxSize: 16 }), 8)
  assert.equal(getNodePixelSize(25, scale, { minSize: 8, maxSize: 16 }), 16)
  assert.equal(getNodePixelSize(null, scale, { minSize: 8, maxSize: 16, fallbackSize: 9 }), 9)
})

test('chart payload validation catches misaligned dates without inventing values', () => {
  const payload = {
    charts: {
      C01: {
        dates: ['2025.01', '2025.02', '2025.03'],
        values: [10, 12],
        ma: [10, 11, 12],
        meta: { coverage: 'partial' },
      },
    },
  }
  const result = validateDashboardPayload(payload)
  assert.equal(result.valid, false)
  assert.equal(result.issues[0].code, 'LENGTH_MISMATCH')
  const normalized = normalizeDashboardPayload(payload).payload
  assert.deepEqual(normalized.charts.C01.values, [10, 12, null])
  assert.equal(normalized.charts.C01.meta.qualityStatus, 'invalid')
})

test('chart payload normalization turns non-finite numbers into explicit gaps', () => {
  const payload = {
    charts: {
      C15: {
        dates: ['2025.01', '2025.02'],
        energy: [100, Number.NaN],
        food: [100, Number.POSITIVE_INFINITY],
        meta: { coverage: 'complete' },
      },
    },
  }
  const normalized = normalizeDashboardPayload(payload).payload
  assert.deepEqual(normalized.charts.C15.energy, [100, null])
  assert.deepEqual(normalized.charts.C15.food, [100, null])
  assert.equal(normalized.charts.C15.meta.qualityStatus, 'invalid')
  assert.match(normalized.charts.C15.meta.qualityIssues[0].message, /NaN\/Infinity/)
})

test('legacy partial C11 baseline blocks are downgraded and restored from dimension details', () => {
  const indicators = ['异常波动', '价格压力', '来源集中', '外部扰动', '库存脆弱', '传导风险']
  const payload = {
    charts: {
      C11: {
        indicators,
        riskValues: [],
        stateValues: [],
        previous: [],
        dimensionDetails: [
          { name: indicators[0], current: 24, previous: 20 },
          { name: indicators[1], current: 56, previous: 50 },
          ...indicators.slice(2).map(name => ({ name, current: null, previous: null })),
        ],
        meta: {
          qualityStatus: 'invalid',
          qualityIssues: [{ code: 'INSUFFICIENT_BASELINE', severity: 'error' }],
        },
      },
    },
  }

  const normalized = normalizeDashboardPayload(payload).payload
  const chart = normalized.charts.C11
  assert.equal(chart.meta.qualityStatus, 'warning')
  assert.equal(chart.meta.visualForm, 'metricCards')
  assert.equal(chart.availableDimensions, 2)
  assert.deepEqual(chart.riskValues, [24, 56, null, null, null, null])
})

test('chart payload validation reports out-of-order periods', () => {
  const result = validateDashboardPayload({
    charts: { C04: { dates: ['2025.03', '2025.01'], z: [1, 2] } },
  })
  assert.equal(result.valid, false)
  assert.equal(result.issues[0].code, 'DATES_NOT_MONOTONIC')
})

test('chart payload validation rejects a series without dates', () => {
  const result = validateDashboardPayload({
    charts: { C01: { values: [1, 2], meta: { coverage: 'partial' } } },
  })
  assert.equal(result.valid, false)
  assert.equal(result.issues[0].code, 'MISSING_DATES')
})

test('chart payload validation accepts monthly, quarterly, yearly and ISO dates', () => {
  const result = validateDashboardPayload({
    charts: {
      C01: { dates: ['2024', '2025-Q1', '2025-04-01T00:00:00Z'], values: [1, 2, 3] },
    },
  })
  assert.equal(result.valid, true)
})

test('dashboard performance audit summarises p95 and enforces render budgets', () => {
  const snapshot = {
    batches: [
      { firstChartAfterDataMs: 120, allChartsMs: 800, interactionToFirstChartMs: 180, interactionToAllChartsMs: 300 },
      { firstChartAfterDataMs: 240, allChartsMs: 1100, interactionToFirstChartMs: 320, interactionToAllChartsMs: 480 },
    ],
    network: [
      { cache: 'fresh', totalMs: 90 },
      { cache: 'not-modified', totalMs: 140 },
    ],
    longTasks: [{ duration: 80 }],
  }
  const summary = summarizeDashboardPerformance(snapshot)
  assert.equal(summary.p95.warmRequestMs, 140)
  assert.equal(summary.p95.firstChartAfterDataMs, 240)
  assert.equal(summary.p95.allChartsMs, 1100)
  assert.equal(summary.p95.interactionToFirstChartMs, 320)
  assert.equal(summary.p95.interactionToAllChartsMs, 480)
  const outcomeSummary = summarizeDashboardPerformance({
    batches: [],
    network: [],
    requestOutcomes: [
      { type: 'completed' },
      { type: 'aborted' },
      { type: 'http' },
      { type: 'timeout' },
    ],
  })
  assert.equal(outcomeSummary.cancellationRate, 0.25)
  assert.equal(outcomeSummary.realFailureRate, 0.5)
  assert.equal(evaluateDashboardPerformance(snapshot).pass, true)
  const failed = evaluateDashboardPerformance(snapshot, { warmRequestP95Ms: 100, firstChartAfterDataP95Ms: 600, allChartsP95Ms: 1000, longTaskMs: 200 })
  assert.equal(failed.pass, false)
  assert.deepEqual(failed.violations.map(item => item.name), ['warmRequestP95Ms', 'allChartsP95Ms'])
})

test('dashboard performance audit separates chart-overlapping long tasks', () => {
  const summary = summarizeDashboardPerformance({
    batches: [],
    network: [],
    longTasks: [{ duration: 480 }],
    chartLongTasks: [{ duration: 140 }],
  })
  assert.equal(summary.maxLongTaskMs, 140)
  assert.equal(evaluateDashboardPerformance({
    batches: [], network: [], longTasks: [{ duration: 480 }], chartLongTasks: [{ duration: 140 }],
  }).pass, true)
})

test('dashboard performance audit ignores map startup tasks before data is ready', () => {
  const summary = summarizeDashboardPerformance({
    batches: [{ startedAt: 0, dataReadyAt: 500, allChartsAt: 1500 }],
    network: [],
    longTasks: [{ startTime: 100, duration: 420 }, { startTime: 700, duration: 180 }],
    chartLongTasks: [{ startTime: 700, duration: 180 }],
  })
  assert.equal(summary.maxLongTaskMs, 180)
  assert.equal(evaluateDashboardPerformance({
    batches: [{ startedAt: 0, dataReadyAt: 500, allChartsAt: 1500 }],
    network: [],
    longTasks: [{ startTime: 100, duration: 420 }],
    chartLongTasks: [{ startTime: 700, duration: 180 }],
  }).pass, true)
})

test('large chart series are downsampled while retaining boundaries and aligned fields', () => {
  const dates = Array.from({ length: 10000 }, (_, index) => `2025-${index}`)
  const values = dates.map((_, index) => Math.sin(index / 20) * 20 + index / 100)
  const sampled = downsampleSeries({ dates, values, unit: '点' }, 500)
  assert.equal(sampled.dates.length, 500)
  assert.equal(sampled.values.length, 500)
  assert.equal(sampled.dates[0], dates[0])
  assert.equal(sampled.dates.at(-1), dates.at(-1))
  assert.equal(sampled.unit, '点')
  assert.equal(downsamplePoints(values.map((value, index) => [index, value]), 500).length, 500)
})

test('dashboard payload sampling applies one index to every aligned array', () => {
  const dates = Array.from({ length: 5000 }, (_, index) => `2025-${index}`)
  const payload = {
    dates,
    values: dates.map((_, index) => Math.sin(index / 30)),
    ma: dates.map((_, index) => index),
    lower: dates.map((_, index) => index - 1),
    upper: dates.map((_, index) => index + 1),
    meta: { sources: ['unchanged'] },
  }
  const sampled = downsampleChartPayload('C01', payload, 420)
  assert.equal(sampled.dates.length, 420)
  assert.equal(sampled.values.length, 420)
  assert.equal(sampled.ma.length, 420)
  assert.equal(sampled.dates[0], dates[0])
  assert.equal(sampled.dates.at(-1), dates.at(-1))
  assert.equal(sampled.meta, payload.meta)
})

test('dashboard options receive stable ids and aligned dataset sources', () => {
  const option = optimizeDashboardChartOption({
    xAxis: { type: 'category', data: ['一月', '二月'] },
    yAxis: { type: 'value' },
    series: [
      { name: '价格', type: 'line', data: [10, 11] },
      { name: '均线', type: 'line', data: [9, 10] },
    ],
  }, 'C01')
  assert.equal(option.xAxis.id, 'c01-xaxis-0')
  assert.equal(option.yAxis.id, 'c01-yaxis-0')
  assert.equal(option.dataset[0].id, 'c01-dataset-0')
  assert.deepEqual(option.dataset[0].source[1], ['一月', 10, 9])
  assert.equal(option.series[0].id, 'c01-series-价格-0')
  assert.equal(option.series[0].datasetId, 'c01-dataset-0')
  assert.equal('data' in option.series[0], false)
})

test('dashboard options disable merged axis tick alignment', () => {
  const option = optimizeDashboardChartOption({
    xAxis: [{ type: 'value', min: 0, max: 100 }, { type: 'value', min: 0, max: 100 }],
    yAxis: { type: 'value', min: 0, max: 100 },
    series: [],
  }, 'C18')
  assert.ok(option.xAxis.every(axis => axis.alignTicks === false))
  assert.equal(option.yAxis.alignTicks, false)
})

test('dashboard option structure signatures ignore value changes but detect incompatible shapes', () => {
  const makeOption = (type = 'line', values = [10, 11]) => optimizeDashboardChartOption({
    xAxis: { type: 'category', data: ['一月', '二月'] },
    yAxis: { type: 'value' },
    series: [{ name: '价格', type, data: values }],
  }, 'C01')
  const first = chartOptionStructureSignature(makeOption('line', [10, 11]))
  const updated = chartOptionStructureSignature(makeOption('line', [18, 21]))
  const empty = chartOptionStructureSignature(makeOption('line', [null, null]))
  const changedType = chartOptionStructureSignature(makeOption('bar', [18, 21]))
  const changedSeries = chartOptionStructureSignature(optimizeDashboardChartOption({
    xAxis: { type: 'category', data: ['一月', '二月'] },
    yAxis: { type: 'value' },
    series: [
      { name: '价格', type: 'line', data: [18, 21] },
      { name: '均线', type: 'line', data: [17, 20] },
    ],
  }, 'C01'))
  assert.equal(first, updated)
  assert.notEqual(first, empty)
  assert.notEqual(first, changedType)
  assert.notEqual(first, changedSeries)
})

test('homepage chart animation interpolates scalar labels and gauges but not array coordinates', () => {
  const option = {
    series: [
      { type: 'bar', label: { show: true }, data: [1, 2] },
      { type: 'line', endLabel: { show: true }, data: [2, 3] },
      { type: 'gauge', detail: { show: true, valueAnimation: false }, data: [{ value: 42 }] },
      { type: 'scatter', label: { show: true }, data: [[1, 2]] },
    ],
  }
  configureDashboardChartAnimation(option, { enabled: true, duration: 180 })
  assert.equal(option.animation, true)
  assert.equal(option.animationDurationUpdate, 180)
  assert.equal(option.series[0].label.valueAnimation, true)
  assert.equal(option.series[1].endLabel.valueAnimation, true)
  assert.equal(option.series[2].detail.valueAnimation, true)
  assert.equal('valueAnimation' in option.series[3].label, false)

  configureDashboardChartAnimation(option, { enabled: false, duration: 180 })
  assert.equal(option.animation, false)
  assert.equal(option.animationDuration, 0)
  assert.equal(option.series[0].label.valueAnimation, false)
  assert.equal(option.series[2].detail.valueAnimation, false)
  assert.equal('valueAnimation' in option.series[3].label, false)
})

test('dashboard option cache reuses a normalized option by drawing key', () => {
  clearDashboardOptionCache()
  let builds = 0
  const first = getCachedDashboardOption('C01|revision-1|summary', () => {
    builds += 1
    return { series: [{ type: 'line', data: [1] }] }
  })
  const second = getCachedDashboardOption('C01|revision-1|summary', () => {
    builds += 1
    return { series: [{ type: 'line', data: [2] }] }
  })
  assert.equal(first, second)
  assert.equal(builds, 1)
  clearDashboardOptionCache()
})

test('shared chart render queue coalesces updates and runs at most two per frame', async () => {
  const previousRequestAnimationFrame = globalThis.requestAnimationFrame
  const frames = []
  const calls = []
  globalThis.requestAnimationFrame = callback => {
    frames.push(callback)
    return frames.length
  }
  try {
    const firstOwner = {}
    const promises = [
      enqueueChartUpdate(firstOwner, () => calls.push('superseded')),
      enqueueChartUpdate(firstOwner, () => calls.push('latest')),
      enqueueChartUpdate({}, () => calls.push('second')),
      enqueueChartUpdate({}, () => calls.push('third')),
    ]
    assert.equal(frames.length, 1)
    frames.shift()(0)
    assert.deepEqual(calls, ['latest', 'second'])
    assert.equal(frames.length, 1)
    frames.shift()(16)
    await Promise.all(promises)
    assert.deepEqual(calls, ['latest', 'second', 'third'])
  } finally {
    globalThis.requestAnimationFrame = previousRequestAnimationFrame
  }
})

test('news requests use a fixed latest window and merge identical in-flight calls', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requests.push(url)
    return {
      ok: true,
      async json() {
        return { items: [{ id: 'news-test' }], provider: 'tavily' }
      },
    }
  }

  try {
    const filters = {
      commodity: 'corn',
      time: '2025',
      country: 'US',
      bbox: '-10,-10,10,10',
      riskLevel: 'high',
      newsDays: 30,
      newsLimit: 8,
      newsSourceDomains: ['reuters.com', 'caixin.com'],
      newsKeywords: ['港口', '供应'],
      newsProviderIds: ['ddgs', 'gdelt', 'tavily'],
      newsFeeds: [{ id: 'rss-a', name: 'Example', url: 'https://example.org/feed.xml', keywords: ['港口'], commodities: ['corn'] }],
      newsPaidTrigger: 15,
    }
    const [first, second] = await Promise.all([
      fetchMapLayer('news-event', filters),
      fetchMapLayer('news-event', filters),
    ])
    assert.equal(requests.length, 1)
    assert.match(requests[0], /days=30/)
    assert.match(requests[0], /limit=8/)
    assert.doesNotMatch(requests[0], /source_domain=/)
    assert.doesNotMatch(requests[0], /keyword=/)
    assert.doesNotMatch(requests[0], /commodity=corn/)
    assert.doesNotMatch(requests[0], /country=|bbox=|risk_level=/)
    assert.match(requests[0], /provider=ddgs.*provider=gdelt.*provider=tavily/)
    assert.match(requests[0], /rss_feed=%7B%22id%22%3A%22rss-a%22/)
    assert.match(requests[0], /paid_trigger=15/)
    assert.doesNotMatch(requests[0], /period=/)
    assert.deepEqual(first, second)
  } finally {
    globalThis.window = previousWindow
    globalThis.fetch = previousFetch
  }
})

test('2D route-only filters send commodity only to trade routes', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requests.push(url)
    return {
      ok: true,
      async json() {
        return { items: [{ id: requests.length }], provider: 'mysql' }
      },
    }
  }

  try {
    const filters = {
      commodity: 'iron_ore',
      time: '2025',
      period: 'year',
      country: 'China',
      routeCommodityOnly: true,
      measure: 'value',
      newsDays: 30,
      riskYear: 2026,
    }
    await fetchMapLayer('trade-route', filters)
    await fetchMapLayer('price', filters)
    await fetchMapLayer('news-event', filters)
    await fetchMapLayer('risk', filters)

    assert.match(requests[0], /commodity=iron_ore/)
    assert.match(requests[0], /measure=value/)
    assert.doesNotMatch(requests[0], /year=|country=|period=/)
    assert.doesNotMatch(requests[1], /commodity=|year=|country=/)
    assert.doesNotMatch(requests[2], /commodity=|year=|country=/)
    assert.match(requests[3], /year=2026/)
    assert.doesNotMatch(requests[3], /commodity=|country=|period=/)
  } finally {
    clearMapLayerCache()
    globalThis.window = previousWindow
    globalThis.fetch = previousFetch
  }
})

test('industry location requests use the dedicated source-linked endpoint', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requests.push(url)
    return { ok: true, async json() { return { layerId: 'industry-location', items: [] } } }
  }

  try {
    clearMapLayerCache()
    await fetchMapLayer('industry-location', {
      commodity: 'corn',
      industryCommodity: 'Copper',
      industryLocationType: 'mine',
      time: '2025',
      country: 'Chile',
      bbox: '-80,-40,-60,0',
    })
    assert.equal(requests.length, 1)
    assert.match(requests[0], /^\/api\/industry-locations\?/)
    assert.match(requests[0], /commodity=Copper/)
    assert.match(requests[0], /locationType=mine/)
    assert.match(requests[0], /country=Chile/)
    assert.match(requests[0], /bbox=-80%2C-40%2C-60%2C0/)
    assert.match(requests[0], /sampling=overview/)
    assert.match(requests[0], /limit=600/)
    assert.doesNotMatch(requests[0], /topPercent=/)
    assert.doesNotMatch(requests[0], /year=2025/)
  } finally {
    clearMapLayerCache()
    globalThis.fetch = previousFetch
    globalThis.window = previousWindow
  }
})

test('mineral and port location layers request separate source groups', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requests.push(url)
    return { ok: true, async json() { return { layerId: 'industry-location', items: [] } } }
  }

  try {
    clearMapLayerCache()
    await fetchMapLayer('mineral-location', { time: '2024', industryLimit: 600 })
    await fetchMapLayer('port-location', { time: '2026', industryLimit: 600 })
    assert.equal(requests.length, 2)
    assert.match(requests[0], /^\/api\/industry-locations\?/)
    assert.match(requests[0], /locationGroup=mineral/)
    assert.doesNotMatch(requests[0], /year=2024/)
    assert.match(requests[1], /locationGroup=port/)
    assert.doesNotMatch(requests[1], /year=2026/)
  } finally {
    clearMapLayerCache()
    globalThis.fetch = previousFetch
    globalThis.window = previousWindow
  }
})

test('industry viewport requests carry the bounded sample envelope', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requests.push(url)
    return { ok: true, async json() { return { layerId: 'industry-location', items: [] } } }
  }

  try {
    clearMapLayerCache()
    await fetchMapLayer('industry-location', {
      industrySampling: 'viewport',
      industryLimit: 800,
      industryZoom: 7.5,
      bbox: '73,18,135,54',
      industryTopPercent: false,
    })
    assert.equal(requests.length, 1)
    assert.match(requests[0], /sampling=viewport/)
    assert.match(requests[0], /zoom=7\.5/)
    assert.match(requests[0], /bbox=73%2C18%2C135%2C54/)
    assert.match(requests[0], /limit=800/)
    assert.doesNotMatch(requests[0], /topPercent=/)
  } finally {
    clearMapLayerCache()
    globalThis.fetch = previousFetch
    globalThis.window = previousWindow
  }
})

test('industry representative points merge source records at one coordinate', () => {
  const merged = mergeIndustryLocationItems([
    { id: 'mine-a', locationType: 'mine', lon: 110, lat: 30, representedCount: 4, sourceRecordIds: ['mine-a', 'mine-b'] },
    { id: 'port-a', locationType: 'port', lon: 110, lat: 30, representedCount: 2, sourceRecordIds: ['port-a'] },
    { id: 'area-a', locationType: 'mine_area', lon: 115, lat: 35, representedCount: 1 },
  ])
  assert.equal(merged.length, 2)
  assert.equal(merged[0].representedCount, 6)
  assert.deepEqual(merged[0].locationTypes, ['mine', 'port'])
  assert.deepEqual(merged[0].sourceRecordIds, ['mine-a', 'mine-b', 'port-a'])
})

test('industry locations keep the top ten percent of mines per country and preserve ports', () => {
  const items = [
    ...Array.from({ length: 20 }, (_, index) => ({
      id: `chile-mine-${index + 1}`,
      locationType: 'mine',
      country: 'Chile',
      capacity: index + 1,
    })),
    ...Array.from({ length: 10 }, (_, index) => ({
      id: `peru-mine-${index + 1}`,
      locationType: 'mine_area',
      country: 'Peru',
      capacity: index + 1,
    })),
    { id: 'chile-port', locationType: 'port', country: 'Chile', capacity: 1 },
  ]

  const selected = selectTopIndustryLocations(items)
  const chileMines = selected.filter(item => item.country === 'Chile' && item.locationType === 'mine')
  const peruMines = selected.filter(item => item.country === 'Peru')

  assert.deepEqual(chileMines.map(item => item.id), ['chile-mine-19', 'chile-mine-20'])
  assert.deepEqual(peruMines.map(item => item.id), ['peru-mine-10'])
  assert.equal(selected.some(item => item.id === 'chile-port'), true)
})

test('industry location ranking falls back to source production evidence when capacity is absent', () => {
  const items = [
    { id: 'fallback-occurrence', locationType: 'mine', country: 'Peru', rawProperties: { prod_size: 'N', dev_stat: 'Occurrence' } },
    { id: 'fallback-producer', locationType: 'mine', country: 'Peru', rawProperties: { prod_size: 'Y', dev_stat: 'Producer' } },
  ]

  assert.equal(getIndustryCapacityScore(items[0]).numeric, false)
  assert.equal(getIndustryCapacityScore(items[1]).value > getIndustryCapacityScore(items[0]).value, true)
  assert.deepEqual(selectTopIndustryLocations(items).map(item => item.id), ['fallback-producer'])
})

test('news source config repairs corrupt versions and preserves custom sources', () => {
  const catalog = [
    { id: 'reuters', name: 'Reuters', domain: 'reuters.com', category: 'media', defaultEnabled: true },
  ]
  const normalized = normalizeNewsSourceConfig({
    version: 1,
    sources: [
      { id: 'custom-a', name: '自定义', domain: 'https://news.example.org/', category: 'custom', custom: true, enabled: false, keywords: ['港口', '港口'] },
      { id: 'bad', domain: 'localhost', enabled: true },
    ],
  }, catalog)
  assert.equal(normalized[0].domain, 'news.example.org')
  assert.equal(normalized[0].enabled, false)
  assert.deepEqual(normalized[0].keywords, ['港口'])
  assert.equal(normalized[1].domain, 'reuters.com')

  const repaired = normalizeNewsSourceConfig({ version: 999, sources: [] }, catalog)
  assert.equal(repaired.length, 1)
  assert.equal(repaired[0].domain, 'reuters.com')
  assert.equal(repaired[0].enabled, true)
})

test('mixed news feed expands members, deduplicates urls and classifies media cards', () => {
  const items = flattenNewsItems([
    { id: 'cluster-a', riskLevel: 'high', members: [
      { id: 'article-video', title: 'Video', url: 'https://example.org/a?utm_source=x', publishedAt: '2026-08-02', media: [{ kind: 'video', provider: 'youtube', videoId: 'dQw4w9WgXcQ', url: 'https://youtube.com/watch?v=dQw4w9WgXcQ' }] },
      { title: 'Duplicate', url: 'https://example.org/a', publishedAt: '2026-08-01' },
    ] },
    { id: 'legacy-image', title: 'Image', url: 'https://example.org/b', publishedAt: '2026-08-03', media: [{ kind: 'image', url: 'https://cdn.example.org/b.jpg' }] },
    { id: 'legacy-text', title: 'Text', url: 'https://example.org/c', publishedAt: '2026-08-01' },
  ])
  assert.equal(items.length, 3)
  assert.deepEqual(items.map(newsCardType), ['image', 'video', 'text'])
  assert.equal(items[1].riskLevel, 'high')
  assert.equal(items[1].aggregateId, 'cluster-a')
  assert.equal(items[1].articleCount, 1)
  assert.equal(items[1].clusterSize, 1)
})

test('video embeds are constructed only from trusted providers and ids', () => {
  assert.equal(trustedVideoEmbed({ provider: 'youtube', videoId: 'dQw4w9WgXcQ', url: 'https://evil.example/iframe' }), 'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?autoplay=0&rel=0')
  assert.equal(trustedVideoEmbed({ provider: 'youtube', videoId: '../secret' }), '')
  assert.equal(trustedVideoEmbed({ provider: 'unknown', videoId: 'dQw4w9WgXcQ' }), '')
  assert.equal(safeMediaUrl('http://cdn.example.org/video.mp4'), '')
  assert.equal(safeMediaUrl('https://127.0.0.1/video.mp4'), '')
})

test('news config defaults to two days without retired feed presets and normalizes custom channels', () => {
  const { rssFeeds, enabledProviderIds, newsDays, newsDaysOptions, addRssFeed, setRssFeedEnabled, resetConfiguration } = useNewsSources()
  resetConfiguration()
  assert.equal(newsDays.value, 2)
  assert.deepEqual(newsDaysOptions.map(option => option.value), [2])
  assert.equal(rssFeeds.value.some(feed => feed.preset), false)
  const retired = addRssFeed({ name: '退役来源', url: 'https://www.expreview.com/rss.php' })
  assert.equal(retired.ok, false)
  const rss = addRssFeed({ name: '图文', url: 'https://example.org/feed.xml' })
  const savedRss = rssFeeds.value.find(feed => feed.name === '图文')
  setRssFeedEnabled(savedRss.id, true)
  assert.ok(enabledProviderIds.value.includes('rss'))
  const video = addRssFeed({ name: '频道', url: 'https://www.youtube.com/channel/UC_x5XG1OV2P6uZZ5FSM9Ttw', sourceType: 'video-feed', platform: 'youtube' })
  assert.equal(rss.ok, true)
  assert.equal(video.ok, true)
  const savedVideo = rssFeeds.value.find(feed => feed.name === '频道')
  assert.equal(savedRss.sourceType, 'rss')
  assert.deepEqual(savedRss.mediaCapabilities, ['text', 'image'])
  assert.equal(savedVideo.url, 'https://www.youtube.com/feeds/videos.xml?channel_id=UC_x5XG1OV2P6uZZ5FSM9Ttw')
  assert.equal(savedVideo.platform, 'youtube')
  resetConfiguration()
})

test('news source catalog refresh keeps saved order and preferences', () => {
  const catalog = [
    { id: 'reuters', name: 'Reuters', domain: 'reuters.com', category: 'media', defaultEnabled: true },
    { id: 'caixin', name: '财新', domain: 'caixin.com', category: 'media', defaultEnabled: true },
  ]
  const { sources, mergeCatalog, setSourceEnabled, updateSource, moveSource } = useNewsSources()
  mergeCatalog({ sources: catalog })
  setSourceEnabled('caixin', false)
  updateSource('caixin', { keywords: ['港口'] })
  moveSource('caixin', 'up')
  mergeCatalog({ sources: [...catalog].reverse() })
  assert.deepEqual(sources.value.map(source => source.domain), ['caixin.com', 'reuters.com'])
  assert.equal(sources.value[0].enabled, false)
  assert.deepEqual(sources.value[0].keywords, ['港口'])
})

test('news provider config defaults to free sources and preserves runtime status separately', () => {
  const {
    providers,
    enabledProviderIds,
    mergeProviderCatalog,
    moveProvider,
    setProviderEnabled,
    resetConfiguration,
  } = useNewsSources()
  resetConfiguration()
  assert.deepEqual(enabledProviderIds.value, ['china_rss', 'global_rss'])
  assert.equal(DEFAULT_NEWS_PROVIDER_CATALOG.find(provider => provider.id === 'bing_news').defaultEnabled, false)
  assert.equal(providers.value.find(provider => provider.id === 'rss').enabled, false)
  assert.equal(providers.value.find(provider => provider.id === 'tavily').enabled, false)

  setProviderEnabled('tavily', true)
  moveProvider('gnews', 'up')
  mergeProviderCatalog({ providers: DEFAULT_NEWS_PROVIDER_CATALOG.map(provider => ({
    ...provider,
    configured: provider.id === 'tavily',
    status: provider.id === 'tavily' ? 'ready' : 'unconfigured',
    dailyUsage: provider.id === 'tavily' ? 4 : 0,
    dailyLimit: provider.kind === 'paid' ? 20 : null,
  })) })
  assert.deepEqual(providers.value.filter(provider => provider.kind === 'paid').map(provider => provider.id), ['gnews', 'tavily'])
  assert.equal(providers.value.find(provider => provider.id === 'tavily').configured, true)
  assert.equal(providers.value.find(provider => provider.id === 'tavily').dailyUsage, 4)
  assert.equal(providers.value.find(provider => provider.id === 'tavily').enabled, true)
  resetConfiguration()
})

test('completed map layer responses are reused within the short cache window', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requests.push(url)
    return {
      ok: true,
      async json() {
        return { layerId: 'price', version: 'test-v1', items: [{ id: 'price-test', value: 1 }] }
      },
    }
  }

  try {
    clearMapLayerCache()
    const filters = { commodity: 'corn', time: '2024' }
    const first = await fetchMapLayer('price', filters)
    const second = await fetchMapLayer('price', filters)
    assert.equal(requests.length, 1)
    assert.deepEqual(first, second)
  } finally {
    clearMapLayerCache()
    globalThis.fetch = previousFetch
    globalThis.window = previousWindow
  }
})

test('database map requests pass the selected year and never substitute local data on errors', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requests.push(url)
    return { ok: false, status: 503, async json() { return { detail: 'offline' } } }
  }

  try {
    clearMapLayerCache()
    await assert.rejects(fetchMapLayer('inventory', { commodity: 'corn', time: '2024', period: 'month' }), error => {
      assert.equal(error.status, 503)
      return true
    })
    assert.equal(requests.length, 1)
    assert.match(requests[0], /commodity=corn/)
    assert.match(requests[0], /year=2024/)
    assert.doesNotMatch(requests[0], /period=/)
  } finally {
    clearMapLayerCache()
    globalThis.fetch = previousFetch
    globalThis.window = previousWindow
  }
})

test('map requests accept a verified local snapshot as a real source', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async () => ({
    ok: true,
    async json() {
      return {
        layerId: 'weather',
        provider: 'local-snapshot',
        sourceProvider: 'mysql',
        dataMode: 'local-snapshot',
        snapshotId: 'snapshot-test',
        items: [],
      }
    },
  })
  try {
    clearMapLayerCache()
    const payload = await fetchMapLayer('weather', { commodity: 'corn', time: '2025', weatherMetric: 'precipitation' })
    assert.equal(payload.provider, 'local-snapshot')
    assert.equal(payload.sourceProvider, 'mysql')
    assert.equal(payload.dataMode, 'local-snapshot')
  } finally {
    clearMapLayerCache()
    globalThis.fetch = previousFetch
    globalThis.window = previousWindow
  }
})

test('map layer catalog receives the selected commodity and year for availability gating', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requests.push(url)
    return { ok: true, async json() { return { layers: [{ id: 'production', availability: 'disabled', disabledReason: 'no_geocoded_production_nodes' }] } } }
  }

  try {
    const catalog = await fetchMapLayerCatalog({ commodity: 'soybean', year: '2025' })
    assert.deepEqual(catalog, [{ id: 'production', availability: 'disabled', disabledReason: 'no_geocoded_production_nodes' }])
    assert.equal(requests.length, 1)
    assert.match(requests[0], /commodity=soybean/)
    assert.match(requests[0], /year=2025/)
  } finally {
    globalThis.fetch = previousFetch
    globalThis.window = previousWindow
  }
})

test('trade-route requests keep the selected measure in the cache key and query', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const requests = []
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requests.push(url)
    return { ok: true, async json() { return { layerId: 'trade-route', items: [] } } }
  }

  try {
    clearMapLayerCache()
    await fetchMapLayer('trade-route', { commodity: 'corn', time: '2021', measure: 'quantity' })
    await fetchMapLayer('trade-route', { commodity: 'corn', time: '2021', measure: 'value' })
    await fetchMapLayer('trade-route', { commodity: 'corn', time: '2021', measure: 'value', includeRouteMetrics: true })
    assert.equal(requests.length, 3)
    assert.match(requests[0], /measure=quantity/)
    assert.match(requests[1], /measure=value/)
    assert.match(requests[2], /measure=value/)
    assert.match(requests[2], /includeRouteMetrics=true/)
    assert.match(requests[0], /includeUnmapped=false/)
    assert.match(requests[1], /includeUnmapped=false/)
  } finally {
    clearMapLayerCache()
    globalThis.fetch = previousFetch
    globalThis.window = previousWindow
  }
})
