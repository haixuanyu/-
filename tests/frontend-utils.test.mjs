import test from 'node:test'
import assert from 'node:assert/strict'
import { buildArcTransition, modulo } from '../src/utils/arcMotion.js'
import { formatNumber, formatPercent } from '../src/utils/formatters.js'
import { downsampleChartPayload, downsamplePoints, downsampleSeries } from '../src/utils/dataSampling.js'
import { clearDashboardOptionCache, getCachedDashboardOption, optimizeDashboardChartOption } from '../src/utils/chartOptionOptimization.js'
import { enqueueChartUpdate } from '../src/utils/chartRenderQueue.js'
import { clearMapLayerCache, fetchMapLayer, fetchMapLayerCatalog } from '../src/map/mapApi.js'
import { CHART_HISTORY_START_YEAR, useDashboardFilters } from '../src/state/dashboardFilters.js'
import { DEFAULT_NEWS_PROVIDER_CATALOG, normalizeNewsSourceConfig, useNewsSources } from '../src/state/newsSources.js'
import { normalizeDashboardPayload, validateDashboardPayload } from '../src/utils/chartDataValidation.js'
import { evaluateDashboardPerformance, summarizeDashboardPerformance } from '../src/utils/dashboardPerformance.js'
import { buildNodeLabelText, createNodeValueScale, getNodePixelSize } from '../src/map/nodeVisuals.js'
import { flattenNewsItems, newsCardType, safeMediaUrl, trustedVideoEmbed } from '../src/utils/newsMedia.js'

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
      { firstChartAfterDataMs: 120, allChartsMs: 800 },
      { firstChartAfterDataMs: 240, allChartsMs: 1100 },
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
    }
    await fetchMapLayer('trade-route', filters)
    await fetchMapLayer('price', filters)
    await fetchMapLayer('news-event', filters)

    assert.match(requests[0], /commodity=iron_ore/)
    assert.match(requests[0], /measure=value/)
    assert.doesNotMatch(requests[0], /year=|country=|period=/)
    assert.doesNotMatch(requests[1], /commodity=|year=|country=/)
    assert.doesNotMatch(requests[2], /commodity=|year=|country=/)
  } finally {
    clearMapLayerCache()
    globalThis.window = previousWindow
    globalThis.fetch = previousFetch
  }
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
  assert.deepEqual(enabledProviderIds.value, ['china_rss', 'global_rss', 'bing_news'])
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
