import * as Cesium from 'cesium'
import { fetchMapLayer } from './mapApi.js'
import {
  buildNodeLabelText,
  createNodeValueScale,
  getNodeNumericValue,
  getNodePixelSize,
} from './nodeVisuals.js'

export const MAP_LAYER_CATALOG = [
  { id: 'base', label: '行政边界', kind: 'polygon', group: 'base', color: '#17477c', defaultVisible: true, alwaysVisible: true },
  { id: 'trade-route', label: '贸易航线', kind: 'polyline', group: 'flow', color: '#02fff6', defaultVisible: true },
  { id: 'price', label: '价格涨跌', kind: 'surface', group: 'metric', color: '#ffab40', defaultVisible: false },
  { id: 'supply-demand', label: '供需缺口', kind: 'surface', group: 'metric', color: '#c56cff', defaultVisible: false },
  { id: 'inventory', label: '库存节点', kind: 'point', group: 'node', color: '#69f0ae', defaultVisible: true },
  { id: 'production', label: '生产能力', kind: 'point', group: 'node', color: '#8ccfff', defaultVisible: false },
  { id: 'risk', label: '灾害风险', kind: 'point', group: 'event', color: '#ff5252', defaultVisible: true },
  { id: 'weather', label: '气象洋流', kind: 'point', group: 'event', color: '#72d8ff', defaultVisible: false },
  { id: 'news-event', label: '资讯事件', kind: 'point', group: 'event', color: '#ff72b6', role: 'information', modes: ['2d'], defaultVisible: false },
  { id: 'label', label: '重点标签', kind: 'label', group: 'auxiliary', role: 'auxiliary', color: '#dffbff', defaultVisible: true },
]

const DEFAULT_VISIBLE = new Map(MAP_LAYER_CATALOG.map(layer => [layer.id, layer.defaultVisible]))
const chinaCenter = { lon: 104.2, lat: 35.8 }
// Keep the overview readable: only the strongest routes are shown, and only a
// subset of them carry animation. 2D and 3D share this renderer, so these
// limits apply consistently in both modes.
const MAX_VISIBLE_ROUTES = 10
const MAX_ANIMATED_ROUTES = 6
const MAX_FULL_FLOW_PARTICLES = 96
const DROPLET_IMAGE_CACHE = new Map()
const COMMODITY_LABELS = {
  all: '综合物资',
  crude_oil: '原油',
  soybean: '大豆',
  corn: '玉米',
  iron_ore: '铁矿石',
  natural_gas: '天然气',
}
const NATURAL_GAS_DETAIL_NOTE = '天然气管道运算无法统计详细位置'

function cssColor(value, alpha = 1) {
  return Cesium.Color.fromCssColorString(value || '#02fff6').withAlpha(alpha)
}

function dropletImage(color) {
  const normalized = /^#[0-9a-f]{6}$/i.test(String(color || '')) ? color : '#02fff6'
  const cached = DROPLET_IMAGE_CACHE.get(normalized)
  if (cached) return cached

  // A small SVG keeps the particle crisp at dashboard scale while avoiding a
  // separate raster asset for every commodity/risk colour. The lower point
  // and translucent tail make the moving marker read as a water drop instead
  // of a circular node, even when it is viewed against satellite imagery.
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="40" height="56" viewBox="0 0 40 56">
    <defs>
      <filter id="glow" x="-80%" y="-80%" width="260%" height="260%">
        <feGaussianBlur stdDeviation="2.6" result="blur"/>
        <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
      </filter>
      <linearGradient id="drop" x1="0" y1="0" x2="0.8" y2="1">
        <stop offset="0" stop-color="#ffffff" stop-opacity="0.98"/>
        <stop offset="0.18" stop-color="${normalized}" stop-opacity="0.98"/>
        <stop offset="0.78" stop-color="${normalized}" stop-opacity="0.9"/>
        <stop offset="1" stop-color="${normalized}" stop-opacity="0.28"/>
      </linearGradient>
    </defs>
    <path d="M20 4 C17 12 7 19 7 31 C7 42 12.8 49 20 52 C27.2 49 33 42 33 31 C33 19 23 12 20 4 Z"
      fill="${normalized}" fill-opacity="0.35" filter="url(#glow)"/>
    <path d="M20 4 C17 12 9 20 9 30 C9 40.4 13.8 47 20 50 C26.2 47 31 40.4 31 30 C31 20 23 12 20 4 Z"
      fill="url(#drop)" stroke="#eaffff" stroke-opacity="0.82" stroke-width="1.2"/>
    <path d="M16.2 18.5 C13.6 23.2 13 27.3 13.8 30.1 C14.4 32.2 15.6 33.1 17 33.1 C18.7 33.1 20 31.6 20 29.6 C20 26.9 18.2 22.7 16.2 18.5 Z"
      fill="#ffffff" fill-opacity="0.78"/>
    <ellipse cx="20" cy="45" rx="5.5" ry="2.1" fill="#ffffff" fill-opacity="0.18"/>
  </svg>`
  const image = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
  DROPLET_IMAGE_CACHE.set(normalized, image)
  return image
}

function number(value, fallback = 0) {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

function coordinate(...values) {
  for (const value of values) {
    if (value === null || value === undefined || String(value).trim() === '') continue
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return Number.NaN
}

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value))
}

function hexRgb(value) {
  const token = String(value || '').replace('#', '')
  if (!/^[0-9a-f]{6}$/i.test(token)) return null
  return [0, 2, 4].map(offset => parseInt(token.slice(offset, offset + 2), 16))
}

function interpolateHex(left, right, ratio) {
  const start = hexRgb(left) || [0, 0, 0]
  const end = hexRgb(right) || start
  const value = start.map((item, index) => Math.round(item + (end[index] - item) * ratio))
  return `#${value.map(item => item.toString(16).padStart(2, '0')).join('')}`
}

function weatherColor(value, metric, minimum, maximum) {
  const palette = metric === 'precipitation'
    ? ['#eff9ff', '#72d8ff', '#4169e1', '#402080']
    : ['#2d7ff9', '#72d8ff', '#ffd166', '#ff5252']
  const numeric = Number(value)
  if (!Number.isFinite(numeric)) return palette[1]
  const low = Number(minimum)
  const high = Number(maximum)
  const ratio = Number.isFinite(low) && Number.isFinite(high) && high > low
    ? clamp((numeric - low) / (high - low), 0, 1)
    : 0.5
  const position = ratio * (palette.length - 1)
  const index = Math.min(palette.length - 2, Math.floor(position))
  return interpolateHex(palette[index], palette[index + 1], position - index)
}

function entityName(entity) {
  const now = Cesium.JulianDate.now()
  return entity?.properties?.name?.getValue?.(now) || entity?.name || '未知区域'
}

function normalizeRoute(item) {
  const from = item.from || item.origin
  const to = item.to || item.destination
  if (!from || !to) return null
  // A trade route is drawable only when one endpoint is an explicit enabled
  // warehouse, an approved UN/LOCODE city/port, or a confirmed province
  // endpoint.  This guard keeps an older cached or misconfigured
  // country-centre payload from reappearing in the globe.
  const warehouseId = item.warehouseId || from.warehouseId || to.warehouseId
  const hasWarehouseEndpoint = from.nodeType === 'warehouse' || to.nodeType === 'warehouse'
  const locationCode = item.locationCode || from.locationCode || to.locationCode || from.locode || to.locode
  const hasLocationEndpoint = ['city', 'port', 'province'].includes(from.nodeType) || ['city', 'port', 'province'].includes(to.nodeType)
  const isCityProvenance = item.mappingStatus === 'city-provenance' || item.locationType === 'city'
  const isNaturalGasAggregate = item.routeSource === 'natural_gas_aggregate' || item.mappingStatus === 'natural-gas-aggregate'
  if ((!hasWarehouseEndpoint && !hasLocationEndpoint && !isNaturalGasAggregate)
    || (!warehouseId && !locationCode && !isNaturalGasAggregate)
    || (isCityProvenance && !locationCode)
    || item.mappingStatus === 'country-estimate') return null
  const fromLon = coordinate(from.lon, from.longitude)
  const fromLat = coordinate(from.lat, from.latitude)
  const toLon = coordinate(to.lon, to.longitude)
  const toLat = coordinate(to.lat, to.latitude)
  if (![fromLon, fromLat, toLon, toLat].every(Number.isFinite)
    || fromLon < -180 || fromLon > 180 || toLon < -180 || toLon > 180
    || fromLat < -90 || fromLat > 90 || toLat < -90 || toLat > 90) return null
  return {
    ...item,
    commodityLabel: item.commodityLabel || COMMODITY_LABELS[item.commodity] || item.commodity || '综合物资',
    from: {
      ...from,
      id: from.id || (from.warehouseId ? `warehouse-${from.warehouseId}` : from.locationCode ? `locode-${from.locationCode}` : `origin-${from.name || from.lon}-${from.lat}`),
      lon: fromLon,
      lat: fromLat,
    },
    to: {
      ...to,
      id: to.id || (to.warehouseId ? `warehouse-${to.warehouseId}` : to.locationCode ? `locode-${to.locationCode}` : `target-${to.name || to.lon}-${to.lat}`),
      lon: toLon,
      lat: toLat,
    },
  }
}

function routeAmount(route) {
  return number(route.amount ?? route.quantity ?? route.tradeValue ?? route.volume ?? route.value)
}

function routeParticleCount(route) {
  const amount = routeAmount(route)
  if (!Number.isFinite(amount) || amount <= 0) return 1
  // Use a logarithmic scale because quantity and currency magnitudes differ
  // by orders of magnitude. The selected measure is already isolated by the
  // API, so this controls motion density without mixing USD and ton values.
  return clamp(Math.floor(Math.log10(Math.max(amount, 1)) / 3) + 1, 1, 3)
}

function routeIdentity(route) {
  const warehouseId = route.warehouseId
    || route.from?.warehouseId
    || route.to?.warehouseId
    || route.origin?.warehouseId
    || route.destination?.warehouseId
    || ''
  const locationCode = route.locationCode
    || route.from?.locationCode
    || route.to?.locationCode
    || route.from?.locode
    || route.to?.locode
    || ''
  const mappedNode = route.from?.nodeType === 'warehouse' || ['city', 'port', 'province'].includes(route.from?.nodeType)
    ? route.from
    : route.to
  const foreign = mappedNode === route.from ? route.to : route.from
  const foreignId = foreign?.code || foreign?.id || `${foreign?.lon ?? ''},${foreign?.lat ?? ''}`
  const direction = Array.isArray(route.flows) && route.flows.length
    ? route.flows.join(',')
    : route.from?.nodeType === 'warehouse' ? 'exports' : 'imports'
  return [direction, foreignId, warehouseId || locationCode, route.routeSource || route.mappingStatus || '', route.measureType || 'quantity', String(route.unit || '').toLowerCase()].join('|')
}

function selectVisibleRoutes(items, displayMode = 'partial') {
  const identities = new Set()
  const ranked = items
    .map(normalizeRoute)
    .filter(Boolean)
    .filter((route) => {
      const identity = routeIdentity(route)
      if (identities.has(identity)) return false
      identities.add(identity)
      return true
    })
    // Prefer the most important routes instead of relying on API row order.
    // The original index keeps equal-value results deterministic.
    .map((route, index) => ({ route, index }))
    .sort((left, right) => {
      // Never compare raw amounts across units. The backend normally returns
      // one standardized unit per snapshot; if legacy data contains several,
      // keep unit groups separate and only rank within each group.
      const leftUnit = String(left.route.unit || '').toLowerCase()
      const rightUnit = String(right.route.unit || '').toLowerCase()
      return leftUnit.localeCompare(rightUnit)
        || routeAmount(right.route) - routeAmount(left.route)
        || left.index - right.index
    })
    .map(entry => entry.route)
  return displayMode === 'full' ? ranked : ranked.slice(0, MAX_VISIBLE_ROUTES)
}

function endpointIdentity(node) {
  return String(
    node?.id
      || node?.warehouseId
      || node?.locationCode
      || node?.locode
      || node?.code
      || `${node?.name || 'node'}@${node?.lon},${node?.lat}`,
  )
}

function addUniqueValues(target, values) {
  for (const value of Array.isArray(values) ? values : [values]) {
    if (value === null || value === undefined || String(value).trim() === '') continue
    target.add(String(value))
  }
}

function aggregateRouteEndpoints(routes, displayMode = 'partial') {
  const buckets = new Map()
  const visibleRoutes = Array.isArray(routes) ? routes : []
  const scopeLabel = displayMode === 'full' ? '全量航线' : '当前可见航线'

  visibleRoutes.forEach((route) => {
    const amount = routeAmount(route)
    const unit = String(route.unit || '').trim()
    const endpoints = [
      { node: route.from, role: 'origin' },
      { node: route.to, role: 'destination' },
    ]
    endpoints.forEach(({ node, role }) => {
      if (!node) return
      const key = endpointIdentity(node)
      let bucket = buckets.get(key)
      if (!bucket) {
        bucket = {
          node: { ...node },
          amountsByUnit: new Map(),
          roles: new Set(),
          routeIds: new Set(),
          sourceRecordIds: new Set(),
          evidenceIds: new Set(),
          sourceBatchIds: new Set(),
          routeSources: new Set(),
          flows: new Set(),
        }
        buckets.set(key, bucket)
      }
      bucket.roles.add(role)
      if (Number.isFinite(amount)) bucket.amountsByUnit.set(unit, (bucket.amountsByUnit.get(unit) || 0) + amount)
      addUniqueValues(bucket.routeIds, route.id || route.recordId || `${route.from?.id || ''}->${route.to?.id || ''}`)
      addUniqueValues(bucket.sourceRecordIds, route.sourceRecordIds)
      addUniqueValues(bucket.sourceRecordIds, route.recordId)
      addUniqueValues(bucket.evidenceIds, route.evidenceIds)
      addUniqueValues(bucket.sourceBatchIds, route.sourceBatchIds)
      addUniqueValues(bucket.routeSources, route.routeSource)
      addUniqueValues(bucket.flows, route.flows)
    })
  })

  return [...buckets.values()].map((bucket) => {
    const node = bucket.node
    const totals = [...bucket.amountsByUnit.entries()]
    const hasSingleUnit = totals.length === 1
    const value = hasSingleUnit ? totals[0][1] : null
    const unit = hasSingleUnit ? totals[0][0] : node.unit || ''
    const routeCount = bucket.routeIds.size
    const metric = hasSingleUnit
      ? `节点汇总 ${value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })} ${unit} · ${routeCount} 条${scopeLabel}`.trim()
      : node.metric || `节点汇总 · ${routeCount} 条${scopeLabel}`
    const endpointRole = bucket.roles.size > 1
      ? 'mixed'
      : bucket.roles.has('destination') ? 'destination' : 'origin'
    return {
      ...node,
      entityType: 'node',
      metric,
      value,
      unit,
      endpointRole,
      routeCount,
      aggregationScope: scopeLabel,
      valueByUnit: Object.fromEntries(totals),
      routeIds: [...bucket.routeIds],
      sourceRecordIds: [...bucket.sourceRecordIds],
      evidenceIds: [...bucket.evidenceIds],
      sourceBatchIds: [...bucket.sourceBatchIds],
      routeSources: [...bucket.routeSources],
      flows: [...bucket.flows],
      recordId: node.recordId || [...bucket.sourceRecordIds][0],
      source: node.source || visibleRoutes.find(route => route.source)?.source,
    }
  })
}

function buildArcPositions(route) {
  const start = Cesium.Cartographic.fromDegrees(route.from.lon, route.from.lat)
  const end = Cesium.Cartographic.fromDegrees(route.to.lon, route.to.lat)
  const geodesic = new Cesium.EllipsoidGeodesic(start, end)
  const distance = number(geodesic.surfaceDistance, 1000000)
  const maxHeight = clamp(distance * 0.14, 180000, 2600000)
  const positions = []

  for (let index = 0; index <= 48; index += 1) {
    const fraction = index / 48
    const cartographic = geodesic.interpolateUsingFraction(fraction)
    const height = 12000 + Math.pow(Math.sin(Math.PI * fraction), 0.82) * maxHeight
    positions.push(Cesium.Cartesian3.fromRadians(cartographic.longitude, cartographic.latitude, height))
  }

  return positions
}

function interpolateArcPosition(positions, fraction, result) {
  if (!positions.length) return result
  if (positions.length === 1) return Cesium.Cartesian3.clone(positions[0], result)
  const scaled = fraction * (positions.length - 1)
  const segment = Math.min(Math.floor(scaled), positions.length - 2)
  const localFraction = scaled - segment
  return Cesium.Cartesian3.lerp(positions[segment], positions[segment + 1], localFraction, result)
}

function pointMeta(item, defaults = {}) {
  const source = item && typeof item === 'object' ? item : {}
  const fallback = defaults && typeof defaults === 'object' ? defaults : {}
  return {
    ...fallback,
    ...source,
    entityType: source.entityType || fallback.entityType || 'node',
    id: source.id ?? fallback.id,
    name: source.name || fallback.name || '未命名节点',
    subtitle: source.subtitle || fallback.subtitle || '地图节点',
    // A missing coordinate must stay missing.  Converting it to (0, 0)
    // would create a fake node in the Gulf of Guinea.
    lon: coordinate(source.lon, source.longitude, fallback.lon, fallback.longitude),
    lat: coordinate(source.lat, source.latitude, fallback.lat, fallback.latitude),
    metric: source.metric ?? fallback.metric,
    status: source.status ?? fallback.status,
    source: source.source ?? fallback.source,
    sourceRecordIds: Array.isArray(source.sourceRecordIds)
      ? source.sourceRecordIds
      : Array.isArray(fallback.sourceRecordIds) ? fallback.sourceRecordIds : [],
    evidenceIds: Array.isArray(source.evidenceIds)
      ? source.evidenceIds
      : Array.isArray(fallback.evidenceIds) ? fallback.evidenceIds : [],
    recordId: source.recordId ?? fallback.recordId,
    unit: source.unit ?? fallback.unit,
    sourceUrl: source.sourceUrl || source.source_url || source.url || fallback.sourceUrl,
    geoRef: source.geoRef || source.geo_ref || fallback.geoRef || fallback.geo_ref || {},
  }
}

function hasValidCoordinates(meta) {
  return Number.isFinite(meta?.lon)
    && Number.isFinite(meta?.lat)
    && meta.lon >= -180
    && meta.lon <= 180
    && meta.lat >= -90
    && meta.lat <= 90
}

function getRouteColor(route) {
  if (route.color) return route.color
  if (route.transportStatus === '计划延迟') return '#ff5252'
  if (route.transportStatus === '港口拥堵') return '#ffab40'
  if (route.riskLevel === 'high' || route.risk === '关注') return '#ff5252'
  if (route.riskLevel === 'medium' || route.risk === '观察') return '#ffab40'
  if (route.commodity === 'iron_ore') return '#5cc8ff'
  if (route.commodity === 'soybean' || route.commodity === 'corn') return '#69f0ae'
  if (route.commodity === 'crude_oil' || route.commodity === 'natural_gas') return '#ffab40'
  return '#02fff6'
}

function routeSourceLabel(routeSource) {
  return {
    customs_port: '海关口岸明细',
    customs_province: '海关注册省份汇总',
    warehouse: '仓储分配',
    'city-provenance': '城市/口岸溯源',
    natural_gas_aggregate: '天然气国家级流向示意',
  }[routeSource] || '城市/口岸溯源'
}

function buildDescription(meta) {
  const sourceIds = meta.sourceRecordIds?.length ? meta.sourceRecordIds.join('、') : '暂无记录'
  const newsArticleCount = Number(meta.articleCount || meta.clusterSize || 1)
  const newsClusterLine = meta.entityType === 'news-event' && newsArticleCount > 1
    ? `<span>聚合：${newsArticleCount} 条资讯${meta.clusterReason ? ` · ${meta.clusterReason}` : ''}</span><br>`
    : ''
  const newsSourcesLine = meta.entityType === 'news-event' && meta.sourceNames?.length
    ? `<span>来源：${meta.sourceNames.join('、')}</span><br>`
    : ''
  const transport = meta.transportStatus
    ? `<span>运输：${meta.transportStatus}${meta.delayHours ? ` · 延迟 ${meta.delayHours} 小时` : ''}</span><br>`
    : ''
  const warehouse = meta.to?.nodeType === 'warehouse' || meta.from?.nodeType === 'warehouse'
    ? (meta.to?.nodeType === 'warehouse' ? meta.to : meta.from)
    : null
  const warehouseLine = warehouse
    ? `<span>仓储：${warehouse.name || warehouse.warehouseId || '未命名'}${warehouse.category ? ` · ${warehouse.category}` : ''}</span><br>`
    : ''
  const cityPort = ['city', 'port', 'province'].includes(meta.to?.nodeType)
    ? meta.to
    : ['city', 'port', 'province'].includes(meta.from?.nodeType)
      ? meta.from
      : null
  const cityPortLine = cityPort
    ? `<span>${cityPort.nodeType === 'port' ? '口岸' : cityPort.nodeType === 'province' ? '省份' : '城市'}：${cityPort.name || cityPort.locationCode || '未命名'}${cityPort.locationCode ? ` · ${cityPort.locationCode}` : ''}</span><br>`
    : ''
  const routeSourceLine = meta.routeSource
    ? `<span>线路来源：${routeSourceLabel(meta.routeSource)}${meta.sourceBatchIds?.length ? ` · 批次 ${meta.sourceBatchIds.join('、')}` : ''}</span><br>`
    : ''
  const detailUnavailableLine = meta.detailUnavailable
    ? `<span>定位说明：${meta.detailNote || NATURAL_GAS_DETAIL_NOTE}</span><br>`
    : ''
  const aggregationLine = meta.aggregationScope
    ? `<span>聚合口径：${meta.aggregationScope}</span><br>`
    : ''
  const routeCountLine = meta.routeCount
    ? `<span>关联航线：${meta.routeCount} 条</span><br>`
    : ''
  const routeSourcesLine = meta.routeSources?.length
    ? `<span>线路来源：${meta.routeSources.join('、')}</span><br>`
    : ''
  return `<div style="font-family:Microsoft YaHei,sans-serif;font-size:12px;line-height:1.8;color:#dffbff">
    <strong>${meta.name || '地图对象'}</strong><br>
    <span>${meta.subtitle || '物资态势节点'}</span><br>
    ${warehouseLine}
    ${cityPortLine}
    ${routeSourceLine}
    ${detailUnavailableLine}
    ${aggregationLine}
    ${routeCountLine}
    ${routeSourcesLine}
    ${newsClusterLine}
    ${newsSourcesLine}
    <span>指标：${meta.metric || meta.status || '持续监测'}</span><br>
    ${transport}
    <span>数据记录：${sourceIds}</span>
  </div>`
}

export function getPickedEntityMeta(picked) {
  const entity = picked?.id || picked?.primitive?.id || picked?.primitive
  return entity?.__mapMeta || null
}

export function createMapLayerRegistry(viewer, { onLayerStats, onLayerData } = {}) {
  const dataSources = new Map()
  const visibility = new Map(DEFAULT_VISIBLE)
  let currentMode = '3d'
  const loadedLayers = new Set()
  let worldDataSource = null
  let provinceDataSource = null
  let updateToken = 0
  let currentFilters = {}
  let routeParticlesActive = false
  let routeDisplayMode = 'partial'
  let latestRouteSnapshot = null
  const renderedLayerKeys = new Map()
  const layerSnapshots = new Map()
  const layerAvailability = new Map()

  function requestRouteAnimationRender() {
    if (routeParticlesActive && dataSources.get('trade-route')?.show) viewer.scene.requestRender?.()
  }

  viewer.clock?.onTick?.addEventListener(requestRouteAnimationRender)

  function getLayerEntityCount(layerId) {
    if (layerId === 'base') {
      return (worldDataSource?.entities?.values?.length || 0) + (provinceDataSource?.entities?.values?.length || 0)
    }
    return dataSources.get(layerId)?.entities?.values?.length || 0
  }

  function isLayerAvailableInMode(layerId) {
    const layer = MAP_LAYER_CATALOG.find(item => item.id === layerId)
    return !layer?.modes || layer.modes.includes(currentMode)
  }

  function isLayerVisible(layerId) {
    return visibility.get(layerId) !== false && isLayerAvailableInMode(layerId)
  }

  function notifyStats() {
    const stats = [...MAP_LAYER_CATALOG].map(layer => ({
      ...layer,
      visible: isLayerVisible(layer.id),
      count: getLayerEntityCount(layer.id),
      ...(layerAvailability.get(layer.id) || {}),
    }))
    onLayerStats?.(stats)
    viewer.scene.requestRender?.()
  }

  function getDataSource(id) {
    if (dataSources.has(id)) return dataSources.get(id)
    const dataSource = new Cesium.CustomDataSource(`material-${id}`)
    viewer.dataSources.add(dataSource)
    dataSource.show = isLayerVisible(id)
    dataSources.set(id, dataSource)
    return dataSource
  }

  function clearDataSource(id) {
    const dataSource = dataSources.get(id)
    if (dataSource) dataSource.entities.removeAll()
  }

  function attachMeta(entity, meta) {
    // Keep renderer-only metadata out of Cesium's enumerable Entity fields.
    // This also avoids RangeError failures in browsers with strict property
    // enumeration limits while preserving pick support through __mapMeta.
    Object.defineProperty(entity, '__mapMeta', {
      configurable: true,
      enumerable: false,
      value: meta,
      writable: true,
    })
    return entity
  }

  function addPoint(dataSource, item, options = {}) {
    const meta = pointMeta(item, options)
    if (!hasValidCoordinates(meta)) return null
    const color = meta.color || options.color || '#02fff6'
    // Lift the sprite slightly above the ellipsoid so its outer pixels are
    // not cut by the globe at the horizon. The depth test remains enabled,
    // so points on the far side are still correctly occluded.
    const pointHeight = number(meta.height ?? options.height, 12000)
    const labelText = options.showLabel ? (meta.labelText || buildNodeLabelText(meta)) : ''
    const entity = dataSource.entities.add({
      id: meta.id || `${options.layerId || 'map'}-${meta.name}`,
      name: meta.name,
      position: Cesium.Cartesian3.fromDegrees(meta.lon, meta.lat, pointHeight),
      point: {
        pixelSize: number(meta.pixelSize, options.pixelSize || 7),
        color: cssColor(color, number(meta.alpha, 0.92)),
        outlineColor: cssColor('#e8fbff', 0.78),
        outlineWidth: 1,
        // Keep depth testing enabled so points on the globe's far side are occluded.
        disableDepthTestDistance: 0,
      },
      ...(labelText ? {
        label: {
          text: labelText,
          font: '11px Microsoft YaHei',
          fillColor: cssColor(meta.labelColor || color, 0.96),
          outlineColor: cssColor('#03132c', 0.96),
          outlineWidth: 3,
          style: Cesium.LabelStyle.FILL_AND_OUTLINE,
          show: true,
          showBackground: currentMode === '2d',
          backgroundColor: cssColor('#03132c', 0.72),
          backgroundPadding: new Cesium.Cartesian2(4, 3),
          verticalOrigin: Cesium.VerticalOrigin.BOTTOM,
          horizontalOrigin: Cesium.HorizontalOrigin.LEFT,
          pixelOffset: new Cesium.Cartesian2(
            number(options.labelOffsetX, 8),
            number(options.labelOffsetY, -12),
          ),
          // Do not fade data readouts in 2D: at the world overview camera
          // the map is already zoomed out, so a distance fade can make a
          // real value appear to be missing.
          scaleByDistance: currentMode === '2d' ? undefined : new Cesium.NearFarScalar(1.0e5, 1.05, 1.2e7, 0.38),
          translucencyByDistance: currentMode === '2d' ? undefined : new Cesium.NearFarScalar(1.0e5, 1, 1.5e7, 0.38),
          disableDepthTestDistance: 0,
        },
      } : {}),
      description: buildDescription(meta),
    })
    return attachMeta(entity, meta)
  }

  function addEllipse(dataSource, item, options = {}) {
    const meta = pointMeta(item, options)
    if (!hasValidCoordinates(meta)) return null
    const color = meta.color || options.color || '#ffab40'
    const radius = number(meta.radius, options.radius || 260000)
    const entity = dataSource.entities.add({
      id: `${meta.id || `${options.layerId || 'heatmap'}-${meta.name}`}-area`,
      name: meta.name,
      position: Cesium.Cartesian3.fromDegrees(meta.lon, meta.lat, 1000),
      ellipse: {
        semiMajorAxis: radius,
        semiMinorAxis: radius * 0.68,
        material: cssColor(color, number(meta.alpha, 0.18)),
        outline: true,
        outlineColor: cssColor(color, 0.65),
        outlineWidth: 1,
        height: 1000,
      },
      description: buildDescription(meta),
    })
    return attachMeta(entity, meta)
  }

  function addLabel(dataSource, item, options = {}) {
    const meta = pointMeta(item, options)
    if (!hasValidCoordinates(meta)) return null
    const entity = dataSource.entities.add({
      id: meta.id || `label-${meta.name}`,
      name: meta.name,
      position: Cesium.Cartesian3.fromDegrees(meta.lon, meta.lat, number(options.height, 26000)),
      label: {
        text: meta.labelText || buildNodeLabelText(meta),
        font: '12px Microsoft YaHei',
        fillColor: cssColor(meta.color || '#dffbff', 0.95),
        outlineColor: cssColor('#03132c', 0.95),
        outlineWidth: 3,
        style: Cesium.LabelStyle.FILL_AND_OUTLINE,
        verticalOrigin: Cesium.VerticalOrigin.BOTTOM,
        pixelOffset: new Cesium.Cartesian2(0, -8),
        scaleByDistance: new Cesium.NearFarScalar(1.0e5, 1.1, 1.2e7, 0.35),
        translucencyByDistance: new Cesium.NearFarScalar(1.0e5, 1, 1.5e7, 0.35),
        // Do not render labels through the globe in 3D mode.
        disableDepthTestDistance: 0,
      },
      description: buildDescription(meta),
    })
    return attachMeta(entity, meta)
  }

  function addFlowParticle(dataSource, positions, routeMeta, color, routeIndex, particleIndex) {
    const epoch = Cesium.JulianDate.clone(viewer.clock.currentTime)
    const cycleSeconds = 7.5 + (routeIndex % 5) * 0.8
    const phase = (routeIndex * 0.17 + particleIndex * 0.5) % 1
    const position = new Cesium.CallbackPositionProperty((time, result) => {
      const elapsed = Cesium.JulianDate.secondsDifference(time, epoch)
      const fraction = ((elapsed / cycleSeconds + phase) % 1 + 1) % 1
      return interpolateArcPosition(positions, fraction, result)
    }, false)
    const particle = dataSource.entities.add({
      id: `${routeMeta.id}-flow-${particleIndex}`,
      name: `${routeMeta.name} · 流向粒子`,
      position,
      billboard: {
        image: dropletImage(color),
        width: particleIndex === 0 ? 18 : 14,
        height: particleIndex === 0 ? 26 : 20,
        scaleByDistance: new Cesium.NearFarScalar(1.0e5, 1.12, 1.2e7, 0.58),
        translucencyByDistance: new Cesium.NearFarScalar(1.0e5, 1, 1.5e7, 0.52),
        verticalOrigin: Cesium.VerticalOrigin.CENTER,
        horizontalOrigin: Cesium.HorizontalOrigin.CENTER,
        color: cssColor('#ffffff', 0.98),
        // Keep the flow visible only on the front side of the globe.
        disableDepthTestDistance: 0,
      },
      description: buildDescription(routeMeta),
    })
    attachMeta(particle, routeMeta)
  }

  function addRoute(dataSource, route, routeIndex = 0) {
    const normalized = normalizeRoute(route)
    if (!normalized) return 0
    const color = getRouteColor(normalized)
    const amount = clamp(number(normalized.amount ?? normalized.quantity ?? normalized.tradeValue ?? normalized.volume ?? normalized.value, 800), 300, 5000)
    // Keep high-volume routes legible without letting them dominate the
    // satellite texture. The route color still carries the risk/commodity
    // meaning, while the dash rhythm stays consistent across routes.
    const width = clamp(1.7 + amount / 2600, 2.1, 3.4)
    const lineAlpha = normalized.riskLevel === 'high'
      ? 0.96
      : normalized.riskLevel === 'medium'
        ? 0.9
        : 0.84
    const positions = buildArcPositions(normalized)
    const routeMeta = {
      ...normalized,
      entityType: 'route',
      name: `${normalized.from.name} → ${normalized.to.name}`,
      subtitle: normalized.subtitle || `${normalized.commodityLabel || '综合物资'} · ${normalized.period || '当前周期'}`,
      lon: normalized.to.lon,
      lat: normalized.to.lat,
    }
    const entity = dataSource.entities.add({
      id: normalized.id,
      name: routeMeta.name,
      polyline: {
        positions,
        width,
        arcType: Cesium.ArcType.NONE,
        material: new Cesium.PolylineDashMaterialProperty({
          color: cssColor(color, lineAlpha),
          // Use a transparent gap so the line reads as a deliberate route,
          // rather than a dim continuous stroke over the map imagery.
          gapColor: Cesium.Color.TRANSPARENT,
          // A compact 4-on / 4-off rhythm remains visible at dashboard scale
          // and does not create oversized red blocks on long arcs.
          dashLength: 22,
          dashPattern: 0xFF00,
        }),
        clampToGround: false,
      },
      description: buildDescription({
        ...normalized,
        name: routeMeta.name,
        subtitle: routeMeta.subtitle,
        metric: `${Math.round(routeAmount(normalized)).toLocaleString('zh-CN')} ${normalized.unit || ''} · ${normalized.status || '持续监测'}`.trim(),
      }),
    })
    attachMeta(entity, routeMeta)

    const particleLimit = routeDisplayMode === 'full' ? MAX_FULL_FLOW_PARTICLES : MAX_ANIMATED_ROUTES
    const particleCount = routeIndex < particleLimit ? routeParticleCount(normalized) : 0
    for (let particleIndex = 0; particleIndex < particleCount; particleIndex += 1) {
      addFlowParticle(dataSource, positions, routeMeta, color, routeIndex, particleIndex)
    }
    return particleCount
  }

  function styleCountryEntity(entity) {
    if (!entity.polygon) return
    const name = entityName(entity)
    const isChina = /^China$/i.test(name) || /中国/.test(name)
    // Outlines carry the boundary information. Keeping the polygon fill off
    // avoids expensive translucent country geometry on low-memory GPUs.
    entity.polygon.fill = false
    entity.polygon.material = new Cesium.ColorMaterialProperty(Cesium.Color.TRANSPARENT)
    entity.polygon.outline = true
    entity.polygon.outlineColor = cssColor(isChina ? '#00e5ff' : '#6090bf', isChina ? 0.96 : 0.7)
    entity.polygon.height = 1600
    entity.polygon.extrudedHeight = 1600
    attachMeta(entity, {
      entityType: 'country',
      id: `country-${name}`,
      name,
      subtitle: isChina ? '中国 · 重点区域' : '国家行政区域',
      metric: isChina ? '重点监测区域' : '行政边界',
      source: '行政边界底图',
    })
  }

  function styleProvinceEntity(entity) {
    if (!entity.polygon) return
    const name = entityName(entity)
    entity.polygon.fill = false
    entity.polygon.material = new Cesium.ColorMaterialProperty(Cesium.Color.TRANSPARENT)
    entity.polygon.outline = true
    entity.polygon.outlineColor = cssColor('#17c9e8', 0.72)
    entity.polygon.height = 2800
    entity.polygon.extrudedHeight = 2800
    attachMeta(entity, {
      entityType: 'province',
      id: `province-${name}`,
      name,
      subtitle: '中国 · 省级行政区域',
      lon: entity.properties?.center?.getValue?.(Cesium.JulianDate.now())?.[0] || chinaCenter.lon,
      lat: entity.properties?.center?.getValue?.(Cesium.JulianDate.now())?.[1] || chinaCenter.lat,
      metric: '行政边界',
      source: '省级行政边界底图',
    })
  }

  async function setWorldGeoJson(worldGeoJson) {
    if (!worldGeoJson) return null
    if (worldDataSource) viewer.dataSources.remove(worldDataSource, true)
    worldDataSource = await Cesium.GeoJsonDataSource.load(worldGeoJson, {
      clampToGround: false,
      stroke: cssColor('#5b86bb', 0.52),
      fill: Cesium.Color.TRANSPARENT,
      strokeWidth: 1,
    })
    worldDataSource.name = 'material-base'
    await viewer.dataSources.add(worldDataSource)
    dataSources.set('base', worldDataSource)
    worldDataSource.show = isLayerVisible('base')
    worldDataSource.entities.values.forEach(styleCountryEntity)
    notifyStats()
    return worldDataSource
  }

  async function setProvinceGeoJson(provinceGeoJson) {
    if (!provinceGeoJson) return null
    if (provinceDataSource) viewer.dataSources.remove(provinceDataSource, true)
    provinceDataSource = await Cesium.GeoJsonDataSource.load(provinceGeoJson, {
      clampToGround: false,
      stroke: cssColor('#17c9e8', 0.72),
      fill: Cesium.Color.TRANSPARENT,
      strokeWidth: 1,
    })
    provinceDataSource.name = 'material-province-boundary'
    await viewer.dataSources.add(provinceDataSource)
    provinceDataSource.show = isLayerVisible('base')
    provinceDataSource.entities.values.forEach(styleProvinceEntity)
    notifyStats()
    return provinceDataSource
  }

  function renderLayer(layerId, items, filters, payload = null, { notify = true } = {}) {
    if (layerId === 'base') return
    const dataSource = getDataSource(layerId)
    clearDataSource(layerId)

    if (layerId === 'trade-route') {
      latestRouteSnapshot = { items, filters, payload }
      routeParticlesActive = false
      let particleCount = 0
      const visibleRoutes = selectVisibleRoutes(items, routeDisplayMode)
      visibleRoutes.forEach((route, routeIndex) => {
        particleCount += addRoute(dataSource, route, routeIndex)
      })
      const endpointNodes = aggregateRouteEndpoints(visibleRoutes, routeDisplayMode)
      const endpointScale = createNodeValueScale(endpointNodes)
      endpointNodes.forEach((node, index) => {
        addPoint(dataSource, {
          ...node,
          color: node.endpointRole === 'origin' ? '#69f0ae' : '#02fff6',
        }, {
          layerId,
          pixelSize: getNodePixelSize(getNodeNumericValue(node), endpointScale, {
            minSize: 8,
            maxSize: 16,
            fallbackSize: 9,
          }),
          // In 2D the endpoint label is the visible value readout. In 3D it
          // remains available through the click/hover detail card.
          showLabel: currentMode === '2d',
          labelOffsetX: 8,
          labelOffsetY: -12 - (index % 3) * 11,
        })
      })
      routeParticlesActive = particleCount > 0
    } else if (layerId === 'price' || layerId === 'supply-demand') {
      const pointItems = items.filter(item => hasValidCoordinates(pointMeta(item)))
      const valueScale = createNodeValueScale(pointItems)
      pointItems.forEach((item, index) => {
        addEllipse(dataSource, item, { layerId, radius: layerId === 'price' ? 290000 : 330000 })
        addPoint(dataSource, item, {
          layerId,
          pixelSize: getNodePixelSize(getNodeNumericValue(item), valueScale, {
            minSize: 8,
            maxSize: 16,
            fallbackSize: 9,
          }),
          showLabel: currentMode === '2d',
          // Price and gap records can share one regional coordinate. Keep
          // their readouts in separate columns so both real records remain
          // inspectable instead of painting one unreadable text cluster.
          labelOffsetX: (layerId === 'supply-demand' ? 116 : 8) + (index % 2) * 18,
          labelOffsetY: -12 - Math.floor(index / 2) * 30,
        })
      })
    } else if (layerId === 'label') {
      items.forEach(item => addLabel(dataSource, item, { layerId }))
    } else if (layerId === 'news-event') {
      // The backend has already collapsed similar coverage into one marker.
      // Scale the marker by article count so a cluster is visible without
      // painting every duplicate article at the same coordinate.
      items
        .filter(item => hasValidCoordinates(pointMeta(item)))
        .forEach(item => {
          const articleCount = Math.max(1, Number(item?.articleCount || item?.clusterSize || 1))
          const pixelSize = clamp(9 + Math.log2(articleCount + 1) * 2.4, 10, 20)
          addPoint(dataSource, item, { layerId, pixelSize })
        })
    } else {
      const pointItems = layerId === 'weather'
        ? (() => {
            const metric = payload?.selectedMetric || filters?.weatherMetric || 'temperature'
            const values = items
              .map(item => Number(item?.value))
              .filter(value => Number.isFinite(value))
            const minimum = Number.isFinite(Number(payload?.legend?.min)) ? Number(payload.legend.min) : Math.min(...values)
            const maximum = Number.isFinite(Number(payload?.legend?.max)) ? Number(payload.legend.max) : Math.max(...values)
            return items.map(item => ({
              ...item,
              color: weatherColor(item?.value, metric, minimum, maximum),
            }))
          })()
        : items
      const validPointItems = pointItems.filter(item => hasValidCoordinates(pointMeta(item)))
      const valueScale = layerId === 'weather' || layerId === 'risk'
        ? null
        : createNodeValueScale(validPointItems)
      validPointItems.forEach((item, index) => addPoint(dataSource, item, {
        layerId,
        pixelSize: layerId === 'risk'
          ? 10
          : getNodePixelSize(getNodeNumericValue(item), valueScale, {
            minSize: 8,
            maxSize: 15,
            fallbackSize: layerId === 'production' ? 9 : 8,
          }),
        // Risk events are intentionally kept as colour-coded markers; the
        // complete source record is shown on hover/click so 100-event views
        // do not become an unreadable wall of text.
        showLabel: currentMode === '2d' && !['risk', 'news-event'].includes(layerId),
        labelOffsetX: 8,
        labelOffsetY: -12 - Math.floor(index / 2) * 30,
      }))
    }

    dataSource.show = isLayerVisible(layerId)
    loadedLayers.add(layerId)
    // Keep the last database payload so a 3D ↔ 2D switch can rebuild only the
    // local Cesium entities (including projection-specific value labels)
    // without issuing another API request.
    layerSnapshots.set(layerId, { items, filters, payload })
    onLayerData?.({ layerId, items, payload })
    if (notify) notifyStats()
    return filters
  }

  function buildLayerRenderKey(layerId, items, payload) {
    const version = payload?.version || payload?.updatedAt || payload?.window?.end || ''
    const itemKey = items.map(item => [
      item?.id,
      item?.recordId,
      item?.measureType,
      item?.amount,
      item?.value,
      item?.quantity,
      item?.quantityUnit,
      item?.tradeValue,
      item?.tradeValueUnit,
      item?.routeMetrics?.quantity,
      item?.routeMetrics?.quantityUnit,
      item?.routeMetrics?.tradeValue,
      item?.routeMetrics?.tradeValueUnit,
      item?.metric,
      item?.status,
      item?.mappingStatus,
      item?.mappingLabel,
      item?.routeSource,
      item?.detailUnavailable,
      item?.detailNote,
      item?.weatherMetric,
      Array.isArray(item?.sourceBatchIds) ? item.sourceBatchIds.join(',') : item?.sourceBatchIds,
      item?.locationCode,
      item?.locationType,
      item?.period,
      item?.periodScope,
      item?.availableForAllPeriods,
      item?.sourcePeriodLabel,
      Array.isArray(item?.sourcePeriods) ? item.sourcePeriods.join(',') : item?.sourcePeriods,
      item?.updatedAt,
      item?.title,
      item?.name,
      item?.summary,
      item?.url,
      item?.publishedAt,
      item?.riskLevel,
      item?.eventType,
      item?.articleCount,
      item?.clusterReason,
      Array.isArray(item?.sourceNames) ? item.sourceNames.join(',') : item?.sourceNames,
      Array.isArray(item?.members) ? item.members.map(member => member?.id || member?.url).join(',') : '',
      // A warehouse import may change only the master coordinates/name while
      // keeping the trade quantity and record IDs stable. Include endpoint
      // identity and coordinates so clearing the client cache really causes
      // the Cesium entities to move to the newly imported node.
      item?.from?.id || item?.origin?.id,
      item?.from?.warehouseId || item?.origin?.warehouseId,
      item?.from?.locationCode || item?.origin?.locationCode,
      item?.from?.lon ?? item?.origin?.lon,
      item?.from?.lat ?? item?.origin?.lat,
      item?.to?.id || item?.destination?.id,
      item?.to?.warehouseId || item?.destination?.warehouseId,
      item?.to?.locationCode || item?.destination?.locationCode,
      item?.to?.lon ?? item?.destination?.lon,
      item?.to?.lat ?? item?.destination?.lat,
      item?.from?.name || item?.origin?.name,
      item?.from?.category || item?.origin?.category,
      item?.from?.province || item?.origin?.province,
      item?.from?.city || item?.origin?.city,
      item?.to?.name || item?.destination?.name,
      item?.to?.category || item?.destination?.category,
      item?.to?.province || item?.destination?.province,
      item?.to?.city || item?.destination?.city,
    ].map(value => String(value ?? '')).join(':')).join('|')
    const mappingKey = layerId === 'trade-route'
      ? JSON.stringify(payload?.mappingStats || {})
      : layerId === 'news-event'
        ? JSON.stringify({
          status: payload?.status,
          sourceDomains: payload?.filters?.sourceDomains || payload?.sourceDomains || [],
          keywords: payload?.filters?.keywords || payload?.keywords || [],
          totalCount: payload?.totalCount,
          locatedCount: payload?.locatedCount,
          unlocatedCount: payload?.unlocatedCount,
          providers: payload?.filters?.providers || payload?.providerState?.selectedProviders || [],
          rssFeeds: payload?.filters?.rssFeeds || [],
          paidTrigger: payload?.filters?.paidTrigger || payload?.providerState?.paidTrigger,
          providerRuns: payload?.providerRuns || payload?.providerState?.runs || [],
          warnings: payload?.warnings || [],
        })
        : ''
    // A scope change can legitimately return the same row set (for example,
    // a global snapshot containing only a US metric row). Keep the response
    // filter envelope in the key so its source/coverage metadata is refreshed
    // even when the Cesium geometry happens to stay unchanged.
    const filterKey = JSON.stringify(payload?.filters || {})
    return `${layerId}|${version}|${filterKey}|${mappingKey}|${itemKey}`
  }

  async function loadLayer(layerId, filters, token, { notify = true } = {}) {
    try {
      const remote = await fetchMapLayer(layerId, filters)
      if (token !== updateToken) return false
      if (layerId !== 'news-event' && remote?.provider && !['mysql', 'local-snapshot'].includes(remote.provider)) {
        throw new Error('地图接口返回了非 MySQL 数据源')
      }
      if (layerId !== 'news-event' && remote?.status === 'unavailable') {
        throw new Error('地图数据库不可用')
      }
      const items = Array.isArray(remote?.items) ? remote.items : []
      layerAvailability.set(layerId, {
        availability: remote?.availability || (remote?.status === 'disabled' ? 'disabled' : remote?.status === 'unavailable' ? 'unavailable' : remote?.status === 'available' ? 'available' : 'empty'),
        disabledReason: remote?.disabledReason || null,
        selectedMetric: remote?.selectedMetric || null,
        detailLevel: remote?.detailLevel || null,
        legend: remote?.legend || null,
      })
      const renderKey = buildLayerRenderKey(layerId, items, remote)
      if (renderedLayerKeys.get(layerId) === renderKey) return true
      renderedLayerKeys.set(layerId, renderKey)
      renderLayer(layerId, items, filters, remote, { notify })
      return true
    } catch (error) {
      if (token !== updateToken) return false
      console.warn(`地图图层 ${layerId} 数据库请求失败:`, error)
      clearDataSource(layerId)
      // A failed refresh clears the Cesium entities.  Drop the previous
      // render key as well; otherwise a later retry that receives the same
      // payload would be treated as already rendered and leave the layer
      // permanently empty after a transient network/DB error.
      renderedLayerKeys.delete(layerId)
      loadedLayers.delete(layerId)
      onLayerData?.({
        layerId,
        items: [],
        payload: {
          provider: layerId === 'news-event' ? 'unavailable' : 'mysql',
          status: 'unavailable',
          availability: 'unavailable',
          updatedAt: null,
          warnings: ['地图数据库暂时不可用'],
        },
        error,
      })
      if (notify) notifyStats()
      return false
    }
  }

  async function update(filters = {}) {
    currentFilters = { ...currentFilters, ...filters }
    const token = ++updateToken
    const layerIds = MAP_LAYER_CATALOG
      .filter(layer => layer.id !== 'base')
      .filter(layer => isLayerAvailableInMode(layer.id))
      // Hidden layers are intentionally not fetched. This keeps a 2D scene
      // responsive when the user switches commodity or time while retaining
      // the layer definition for a later on-demand toggle.
      .filter(layer => visibility.get(layer.id) !== false)
      .map(layer => layer.id)
    await Promise.all(layerIds.map(layerId => loadLayer(layerId, currentFilters, token, { notify: false })))
    if (token === updateToken) notifyStats()
    return token === updateToken
  }

  function setMode(mode) {
    const normalized = mode === 'world' ? '3d' : mode === 'china' ? '2d' : mode
    if (!['3d', '2d'].includes(normalized)) return currentMode
    if (currentMode === normalized) return currentMode
    currentMode = normalized
    // Labels are intentionally materialized only for the 2D projection. A
    // mode change is local work: reuse the already accepted real payloads
    // instead of refetching every layer.
    for (const layerId of loadedLayers) {
      const snapshot = layerSnapshots.get(layerId)
      if (snapshot) renderLayer(layerId, snapshot.items, snapshot.filters, snapshot.payload, { notify: false })
    }
    dataSources.forEach((dataSource, layerId) => {
      dataSource.show = isLayerVisible(layerId)
    })
    if (worldDataSource) worldDataSource.show = isLayerVisible('base')
    if (provinceDataSource) provinceDataSource.show = isLayerVisible('base')
    notifyStats()
    return currentMode
  }

  async function setVisible(layerId, visible) {
    const availability = layerAvailability.get(layerId)?.availability
    if (visible && availability === 'disabled') {
      visibility.set(layerId, false)
      notifyStats()
      return false
    }
    visibility.set(layerId, Boolean(visible))
    if (layerId === 'base') {
      if (worldDataSource) worldDataSource.show = isLayerVisible('base')
      if (provinceDataSource) provinceDataSource.show = isLayerVisible('base')
    }
    const dataSource = dataSources.get(layerId)
    if (dataSource) dataSource.show = isLayerVisible(layerId)
    notifyStats()
    // Every layer is loaded lazily on first enable, so a newly selected layer
    // uses the same database snapshot in both projections.
    if (visible && layerId !== 'base' && isLayerAvailableInMode(layerId) && !loadedLayers.has(layerId)) {
      const token = ++updateToken
      await loadLayer(layerId, currentFilters, token)
    }
  }

  async function toggle(layerId) {
    return setVisible(layerId, !(visibility.get(layerId) !== false))
  }

  async function refreshLayer(layerId, filters = {}) {
    currentFilters = { ...currentFilters, ...filters }
    const token = ++updateToken
    const result = await loadLayer(layerId, currentFilters, token, { notify: false })
    if (result && token === updateToken) notifyStats()
    return result
  }

  async function setVisibleLayers(layerIds = [], filters = {}) {
    currentFilters = {
      ...currentFilters,
      ...filters,
    }
    const requested = new Set(layerIds.filter(layerId => layerAvailability.get(layerId)?.availability !== 'disabled'))
    MAP_LAYER_CATALOG.forEach(layer => {
      if (layer.id === 'base' || layer.alwaysVisible) return
      visibility.set(layer.id, requested.has(layer.id))
    })
    dataSources.forEach((dataSource, id) => {
      dataSource.show = isLayerVisible(id)
    })
    if (worldDataSource) worldDataSource.show = isLayerVisible('base')
    if (provinceDataSource) provinceDataSource.show = isLayerVisible('base')
    notifyStats()

    const token = ++updateToken
    const layerIdsToLoad = MAP_LAYER_CATALOG
      .filter(layer => layer.id !== 'base')
      .filter(layer => requested.has(layer.id) && isLayerAvailableInMode(layer.id))
      .map(layer => layer.id)
    await Promise.all(layerIdsToLoad.map(layerId => loadLayer(layerId, currentFilters, token, { notify: false })))
    if (token === updateToken) notifyStats()
    return token === updateToken
  }

  function getLayer(layerId) {
    return MAP_LAYER_CATALOG.find(layer => layer.id === layerId) || null
  }

  function applyCatalog(remoteLayers = []) {
    if (!Array.isArray(remoteLayers)) return getCatalog()
    remoteLayers.forEach(remote => {
      const layerId = String(remote?.id || '')
      if (!MAP_LAYER_CATALOG.some(layer => layer.id === layerId)) return
      const availability = remote?.availability
        || (remote?.status === 'disabled' ? 'disabled' : remote?.status === 'unavailable' ? 'unavailable' : remote?.status === 'available' ? 'available' : 'empty')
      layerAvailability.set(layerId, {
        availability,
        disabledReason: remote?.disabledReason || null,
        selectedMetric: remote?.selectedMetric || null,
        detailLevel: remote?.detailLevel || null,
        legend: remote?.legend || null,
      })
      if (availability === 'disabled') {
        visibility.set(layerId, false)
        clearDataSource(layerId)
        loadedLayers.delete(layerId)
        renderedLayerKeys.delete(layerId)
      }
    })
    notifyStats()
    return getCatalog()
  }

  function getCatalog() {
    return MAP_LAYER_CATALOG.map(layer => ({
      ...layer,
      visible: isLayerVisible(layer.id),
      count: getLayerEntityCount(layer.id),
      ...(layerAvailability.get(layer.id) || {}),
    }))
  }

  function setRouteDisplayMode(mode) {
    const normalized = mode === 'full' ? 'full' : 'partial'
    if (routeDisplayMode === normalized) return routeDisplayMode
    routeDisplayMode = normalized
    if (latestRouteSnapshot) {
      renderLayer(
        'trade-route',
        latestRouteSnapshot.items,
        latestRouteSnapshot.filters,
        latestRouteSnapshot.payload,
      )
    }
    return routeDisplayMode
  }

  function destroy() {
    updateToken += 1
    routeParticlesActive = false
    viewer.clock?.onTick?.removeEventListener(requestRouteAnimationRender)
    dataSources.forEach(dataSource => viewer.dataSources.remove(dataSource, true))
    if (worldDataSource) viewer.dataSources.remove(worldDataSource, true)
    if (provinceDataSource) viewer.dataSources.remove(provinceDataSource, true)
    dataSources.clear()
    renderedLayerKeys.clear()
    layerSnapshots.clear()
    worldDataSource = null
    provinceDataSource = null
  }

  notifyStats()
  return {
    setWorldGeoJson,
    setProvinceGeoJson,
    update,
    setMode,
    refreshLayer,
    setVisibleLayers,
    setVisible,
    toggle,
    getLayer,
    applyCatalog,
    getCatalog,
    setRouteDisplayMode,
    destroy,
  }
}
