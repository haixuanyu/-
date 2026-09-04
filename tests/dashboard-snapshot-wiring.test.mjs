import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const appSource = readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8')
const workspaceSource = readFileSync(new URL('../src/components/AdminWorkspace.vue', import.meta.url), 'utf8')
const mapLayerWorkbenchSource = readFileSync(new URL('../src/components/MapLayerWorkbench.vue', import.meta.url), 'utf8')
const mineralPanelSource = readFileSync(new URL('../src/components/MineralDataPanel.vue', import.meta.url), 'utf8')

test('homepage chart slots and batch use the stable full snapshot ids', () => {
  assert.equal(appSource.match(/:request-ids="dashboardSnapshotChartIds"/g)?.length, 2)
  assert.match(appSource, /useDashboardChartBatch\(\s*filters,\s*dashboardSnapshotChartIds,/)
  assert.doesNotMatch(appSource, /:request-ids="homepageLayout\.chartIds"/)
  assert.doesNotMatch(appSource, /computed\(\(\) => homepageLayout\.value\.chartIds\)/)
})

test('workbench group changes remain client-only and share the full snapshot', () => {
  assert.match(workspaceSource, /:request-ids="dashboardSnapshotChartIds"/)
  assert.match(workspaceSource, /useDashboardChartBatch\(filters, dashboardSnapshotChartIds\)/)
  assert.match(workspaceSource, /dashboardBundleRequestKey\(filters, dashboardSnapshotChartIds\)/)
  assert.doesNotMatch(workspaceSource, /activeRequestIds|requestIdsForGroup/)
  assert.match(workspaceSource, /function selectCategory\(categoryId\) \{\s*activeCategory\.value = categoryId\s*\}/)
})

test('workbench temporal filtering is controlled by TIME only', () => {
  assert.match(workspaceSource, /<span class="filter-label">时间<\/span>/)
  assert.match(workspaceSource, /<span class="filter-label">产品类型<\/span>/)
  assert.doesNotMatch(workspaceSource, /PERIOD|月度|季度|年度|selectPeriod|filters\.period|setPeriod/)
  assert.doesNotMatch(appSource, /setFilterPeriod|setPeriod\(/)
})

test('mineral facts use a fixed read window without a panel year switch', () => {
  assert.match(workspaceSource, /!\['news', 'mineral'\]\.includes\(activeCategory\)/)
  assert.match(workspaceSource, /group\.id === 'mineral' \? 'FIXED'/)
  assert.match(mineralPanelSource, /固定读取 2025、2026 数据年度/)
  assert.doesNotMatch(mineralPanelSource, /selectedYear|mineralYear|yearOptions/)
})

test('homepage prefetch uses the same full snapshot ids as the active bundle', () => {
  assert.doesNotMatch(appSource, /scheduleDashboardPrefetch[\s\S]*?ids: homepageLayout\.value\.chartIds/)
  assert.doesNotMatch(workspaceSource, /scheduleDashboardPrefetch[\s\S]*?ids: activeRequestIds/)
  assert.match(appSource, /scheduleDashboardBundlePrefetch\([\s\S]*?ids: dashboardSnapshotChartIds/)
  // The workbench has no speculative commodity hover path; its visible batch
  // already owns the same full bundle and group changes remain client-only.
  assert.doesNotMatch(workspaceSource, /scheduleDashboard(?:Commodity|Bundle)Prefetch/)
})

test('analysis workbench exposes each selected map layer as an independent module', () => {
  for (const [categoryId, layerId] of [
    ['map-trade-route', 'trade-route'],
    ['map-risk', 'risk'],
    ['map-mineral-location', 'mineral-location'],
    ['map-port-location', 'port-location'],
    ['map-news-event', 'news-event'],
  ]) {
    assert.match(workspaceSource, new RegExp(`id: '${categoryId}'`))
    assert.match(workspaceSource, new RegExp(`mapLayerId: '${layerId}'`))
  }
  assert.match(workspaceSource, /<MapLayerWorkbench :active="isMapLayerCategory" :layer-id="activeGroup\.mapLayerId" \/>/)
  assert.match(mapLayerWorkbenchSource, /layerId: \{ type: String, default: null \}/)
  for (const layerId of ['trade-route', 'risk', 'mineral-location', 'port-location', 'news-event']) {
    assert.match(mapLayerWorkbenchSource, new RegExp(`id: '${layerId}'`))
  }
  assert.doesNotMatch(mapLayerWorkbenchSource, /id: 'weather'/)
  assert.doesNotMatch(mapLayerWorkbenchSource, /id: 'label'/)
  assert.match(mapLayerWorkbenchSource, /fetchMapLayer\(id, requestFilters\(id\)\)/)
  assert.match(mapLayerWorkbenchSource, /查看图层明细/)
  assert.match(mapLayerWorkbenchSource, /固定 2025\/2026/)
  assert.match(mapLayerWorkbenchSource, /!isIndustryLocationLayer\(props\.layerId \|\| selectedLayerId\.value\)/)
})
