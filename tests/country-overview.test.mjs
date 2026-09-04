import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { feature } from 'topojson-client'

import { fetchCountryOverview } from '../src/map/mapApi.js'
import { findWorldCountryFeatureAt } from '../src/utils/worldGeometry.js'

const appSource = readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8')
const mapSource = readFileSync(new URL('../src/components/MapChart.vue', import.meta.url), 'utf8')
const drawerSource = readFileSync(new URL('../src/components/CountryOverviewDrawer.vue', import.meta.url), 'utf8')
const worldMapSource = readFileSync(new URL('../src/utils/worldMap.js', import.meta.url), 'utf8')
const worldTopology = JSON.parse(readFileSync(new URL('../node_modules/world-atlas/countries-110m.json', import.meta.url), 'utf8'))
const worldGeoJson = feature(worldTopology, worldTopology.objects.countries)

test('country overview client builds the unified endpoint query', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  let requestedUrl = ''
  globalThis.window = { setTimeout, clearTimeout }
  globalThis.fetch = async (url) => {
    requestedUrl = String(url)
    return new Response(JSON.stringify({ country: {}, overview: {}, trade: {}, mineral: {}, news: {}, status: 'empty', warnings: [] }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    })
  }
  try {
    await fetchCountryOverview('840', {
      commodity: 'corn',
      year: 2026,
      mineralCommodity: 'COPPER',
      mineralYear: 2024,
      newsDays: 2,
      newsLimit: 8,
    })
    const query = new URL(requestedUrl, 'http://testserver').searchParams
    assert.equal(new URL(requestedUrl, 'http://testserver').pathname, '/api/countries/840/overview')
    assert.equal(query.get('commodity'), 'corn')
    assert.equal(query.get('year'), '2026')
    assert.equal(query.get('mineralCommodity'), 'COPPER')
    assert.equal(query.get('mineralYear'), '2024')
    assert.equal(query.get('newsDays'), '2')
    assert.equal(query.get('newsLimit'), '8')
  } finally {
    globalThis.window = previousWindow
    globalThis.fetch = previousFetch
  }
})

test('map country click emits M49 identity and clears the old node detail', () => {
  assert.match(mapSource, /defineEmits\(\['mode-change', 'news-layout', 'ready', 'country-select'\]\)/)
  assert.match(mapSource, /const clickedCountryMeta = !pickedMeta \|\| pickedMeta\.entityType === 'country'/)
  assert.match(mapSource, /if \(meta\.entityType === 'country'\) \{\s+clearEntity\(\)\s+focusCountry\(meta\.name, \{/s)
  assert.match(mapSource, /lon: clickedCountryMeta\?\.clickLon \?\? meta\.lon/)
  assert.match(mapSource, /emit\('country-select', \{\s+countryCode: meta\.countryCode/s)
  assert.match(appSource, /@country-select="handleCountrySelect"/)
  assert.match(appSource, /countryOverviewOpen\.value = true/)
})

test('world boundary enrichment carries the atlas feature id as countryCode', () => {
  assert.match(worldMapSource, /const countryCode = normalizeWorldCountryCode\(item\?\.properties\?\.countryCode \?\? item\?\.id/s)
  assert.match(worldMapSource, /properties: \{\s+\.\.\.\(item\?\.properties \|\| \{\}\),\s+\.\.\.\(countryCode \? \{ countryCode \} : \{\}\)/s)
  assert.match(worldMapSource, /export function findWorldCountryAt\(/)
})

test('world country hit testing keeps interior coordinates in their actual countries', () => {
  const points = [
    ['新疆', 87.6168, 43.8256, '156', 'China'],
    ['印度', 77.209, 28.6139, '356', 'India'],
    ['哈萨克斯坦', 76.886, 43.2389, '398', 'Kazakhstan'],
    ['蒙古', 106.9057, 47.8864, '496', 'Mongolia'],
    ['美国', -74.006, 40.7128, '840', 'United States of America'],
    ['俄罗斯', 37.6173, 55.7558, '643', 'Russia'],
    ['澳大利亚', 149.13, -35.28, '036', 'Australia'],
    ['巴西', -47.8825, -15.7942, '076', 'Brazil'],
    ['斐济', 178.065, -17.713, '242', 'Fiji'],
  ]
  for (const [label, longitude, latitude, countryCode, atlasName] of points) {
    const result = findWorldCountryFeatureAt(worldGeoJson, longitude, latitude)
    assert.equal(result?.countryCode, countryCode, `${label} country code mismatch`)
    assert.equal(result?.atlasName, atlasName, `${label} atlas name mismatch`)
  }
})

test('country drawer renders one continuous page with all information sections', () => {
  assert.doesNotMatch(drawerSource, /country-overview-tabs/)
  assert.doesNotMatch(drawerSource, /activeTab/)
  assert.doesNotMatch(drawerSource, /role="tablist"/)
  assert.match(drawerSource, /<section class="country-overview-section country-overview-section-overview">/)
  assert.match(drawerSource, /<section class="country-overview-section country-overview-section-trade">/)
  assert.match(drawerSource, /<section class="country-overview-section country-overview-section-mineral">/)
  assert.match(drawerSource, /<section class="country-overview-section country-overview-section-news">/)
  for (const label of ['概览', '贸易', '矿产', '资讯']) {
    assert.match(drawerSource, new RegExp(`ModuleIntro title="${label}"`))
  }
  assert.doesNotMatch(drawerSource, /v-model="mineralCommodity"/)
  assert.doesNotMatch(drawerSource, /<label>品种/)
  assert.match(drawerSource, /固定读取 2025、2026 数据年度/)
  assert.doesNotMatch(drawerSource, /mineralYear|数据年度[\s\S]*<select/)
  assert.match(drawerSource, /正在读取国家信息/)
  assert.match(drawerSource, /当前筛选下暂无可用数据/)
  assert.match(drawerSource, /国家概览加载失败/)
  assert.match(drawerSource, /country-overview-section \+ \.country-overview-section/)
  assert.match(drawerSource, /mineralMetric === 'production'/)
  assert.match(drawerSource, /event\.key === 'Escape'/)
  assert.match(drawerSource, /width: 100%/)
})
