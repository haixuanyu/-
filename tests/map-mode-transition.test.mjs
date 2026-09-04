import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const mapChart = readFileSync(new URL('../src/components/MapChart.vue', import.meta.url), 'utf8')
const layerRegistry = readFileSync(new URL('../src/map/layerRegistry.js', import.meta.url), 'utf8')
const app = readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8')

test('3D/2D map morphs preserve Cesium camera and defer layout resize', () => {
  assert.match(mapChart, /morphTransitionResolve/)
  assert.match(mapChart, /viewer\?\.scene\?\.completeMorph\?\.\(\)/)
  assert.match(mapChart, /const completed = await transition/)
  assert.doesNotMatch(mapChart, /orient3DCameraToChina/)
  assert.match(mapChart, /Do not call setView here/)

  assert.match(app, /'flat-mode': globeLayoutMode === '2d'/)
  assert.match(app, /const MAP_LAYOUT_SETTLE_MS = 280/)
  assert.match(app, /scheduleControlRings\(globeMode\.value, 0\)/)
})

test('资讯中心常驻二维页且数据图层开关只控制资讯点位', () => {
  assert.match(mapChart, /const newsFeedPeek = computed\(\(\) => currentMode\.value === '2d' && !newsFeedOpen\.value\)/)
  assert.doesNotMatch(mapChart, /globe-news-layer-action/)
  assert.doesNotMatch(mapChart, /if \(layerId === 'news-event'\) \{[\s\S]*?newsFeedOpen\.value = false/)
  assert.match(mapChart, /const DEFAULT_2D_RISK_YEAR = 2026/)
  assert.match(mapChart, /riskYear: isFlatMap \? DEFAULT_2D_RISK_YEAR : undefined/)
  assert.match(mapChart, /if \(currentMode\.value === '2d'\) await refreshScopedLayer\('news-event'\)/)
  assert.match(layerRegistry, /currentMode === '2d' && layer\.role === 'information'/)
})

test('资讯事件图层在3D也参与数据图层刷新', () => {
  assert.match(mapChart, /layer\.id === 'news-event'[\s\S]*!layer\.modes \|\| layer\.modes\.includes\(currentMode\.value\)/)
  assert.doesNotMatch(layerRegistry, /id: 'news-event'[^\n]*modes:/)
})

test('二维工业地点在相机停止后使用防抖视口采样并丢弃过期响应', () => {
  assert.match(mapChart, /const INDUSTRY_VIEWPORT_DEBOUNCE_MS = 280/)
  assert.match(mapChart, /cameraMoveEndHandler = \(\) => \{[\s\S]*scheduleIndustryViewportRefresh\(\)/)
  assert.match(mapChart, /industrySampling: 'viewport'/)
  assert.match(mapChart, /const sequence = \+\+industryViewportSequence/)
  assert.match(mapChart, /if \(sequence !== industryViewportSequence \|\| currentMode\.value !== '2d'/)
  assert.match(mapChart, /normalizedWest \+ width > 180\.00001/)
})

test('矿产和港口地点使用独立静态小点图层并隐藏聚合数字', () => {
  assert.match(layerRegistry, /id: 'mineral-location'.*industryLocationGroup: 'mineral'/)
  assert.match(layerRegistry, /id: 'port-location'.*industryLocationGroup: 'port'/)
  assert.match(layerRegistry, /dataSource\.clustering\.enabled = false/)
  assert.doesNotMatch(layerRegistry, /dataSource\.clustering\.enabled = true/)
  assert.doesNotMatch(layerRegistry, /cluster\.label\.text = representedCount\.toLocaleString\('zh-CN'\)/)
  assert.match(layerRegistry, /INDUSTRY_LOCATION_POINT_SIZE = 4/)
  assert.match(layerRegistry, /pixelSize: layerId === 'risk'[\s\S]*INDUSTRY_LOCATION_POINT_SIZE/)
  assert.match(layerRegistry, /pulse: !isIndustryLocationLayer\(layerId\)/)
  assert.match(mapChart, /Promise\.all\(layerIds\.map\(layerId => layerRegistry\.refreshLayer/)
})

test('资讯抽屉拖动状态透传到页面以同步地图底部避让', () => {
  assert.match(mapChart, /emit\('news-layout', \{[\s\S]*?height: currentMode\.value === '2d' \? height : 0,[\s\S]*?dragging: Boolean\(layout\?\.dragging\)/)
  assert.match(mapChart, /if \(newsSheetDragging && !force\) return getGlobeBounds\(\)/)
  assert.match(mapChart, /resizeObserver = new ResizeObserver\(\(\) => \{[\s\S]*?if \(newsSheetDragging\) return[\s\S]*?resizeGlobeRenderer\(\)/)
  assert.match(mapChart, /if \(wasDragging && !newsSheetDragging\) scheduleNewsSheetResize\(\)/)
})
