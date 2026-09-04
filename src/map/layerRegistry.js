import * as Cesium from 'cesium'
import { fetchMapLayer } from './mapApi.js'
import {
  buildNodeLabelText,
  createNodeValueScale,
  getNodeNumericValue,
  getNodePixelSize,
} from './nodeVisuals.js'
import { createFlowTrailPrimitive, prefersReducedMotion } from './flowTrailPrimitive.js'

export const MAP_LAYER_CATALOG = [
  { id: 'base', label: '行政边界', kind: 'polygon', group: 'base', color: '#17477c', defaultVisible: true, alwaysVisible: true },
  { id: 'trade-route', label: '贸易航线', kind: 'polyline', group: 'flow', color: '#02fff6', defaultVisible: true },
  { id: 'risk', label: '灾害风险', kind: 'point', group: 'event', color: '#ff5252', defaultVisible: true },
  { id: 'weather', label: '气象洋流', kind: 'point', group: 'event', color: '#72d8ff', defaultVisible: false },
  { id: 'mineral-location', label: '矿产地点', kind: 'point', group: 'industry', color: '#b388ff', industryLocationGroup: 'mineral', defaultVisible: true },
  { id: 'port-location', label: '港口地点', kind: 'point', group: 'industry', color: '#5cc8ff', industryLocationGroup: 'port', defaultVisible: true },
  // News events are usable as map markers in both projections. The separate
  // information centre remains a 2D page surface, but the source-linked
  // event points should also be switchable on the 3D globe.
  { id: 'news-event', label: '资讯事件', kind: 'point', group: 'event', color: '#ff72b6', role: 'information', defaultVisible: true },
  { id: 'label', label: '重点标签', kind: 'label', group: 'auxiliary', role: 'auxiliary', color: '#dffbff', defaultVisible: true },
]

export const INDUSTRY_LOCATION_LAYER_IDS = Object.freeze(['mineral-location', 'port-location'])
const INDUSTRY_LOCATION_LAYER_GROUPS = Object.freeze({
  'mineral-location': 'mineral',
  'port-location': 'port',
})

export function isIndustryLocationLayer(layerId) {
  return layerId === 'industry-location' || INDUSTRY_LOCATION_LAYER_IDS.includes(layerId)
}

export function industryLocationGroupForLayer(layerId) {
  return INDUSTRY_LOCATION_LAYER_GROUPS[layerId] || null
}

const DEFAULT_VISIBLE = new Map(MAP_LAYER_CATALOG.map(layer => [layer.id, layer.defaultVisible]))
const chinaCenter = { lon: 104.2, lat: 35.8 }
// Partial mode keeps one strongest inbound route for every foreign node. The
// fallback cap is only used for aggregate sources that have no explicit China
// endpoint (for example, the country-level natural-gas summary).
const PARTIAL_ROUTE_FALLBACK_LIMIT = 10
const FLOW_ROUTE_BASE_WIDTH_MIN = 0.8
const FLOW_ROUTE_BASE_WIDTH_MAX = 1.3
const PIPELINE_BASE_WIDTH = 1.4
// Keep the transparent interval around 14px while making each visible dash
// about twice as long, so the static route reads as a clear segmented path.
const FLOW_ROUTE_DASH_LENGTH = 32
const FLOW_ROUTE_DASH_PATTERN = 0xff80
export const INDUSTRY_LOCATION_TOP_PERCENT = 0.1
// Keep industrial locations out of the disaster red/orange/yellow/green
// palette. The violet mine colors remain readable on the satellite base and
// cannot be mistaken for a risk level when both layers overlap.
export const INDUSTRY_LOCATION_COLORS = Object.freeze({
  mine: '#b388ff',
  mine_area: '#9c6ade',
  port: '#5cc8ff',
  default: '#b388ff',
})
export const INDUSTRY_LOCATION_POINT_SIZE = 4
export const DISASTER_RISK_COLORS = Object.freeze({
  red: '#ff5252',
  orange: '#ffab40',
  yellow: '#ffe066',
  green: '#69f0ae',
  default: '#ff5252',
})
const PULSE_IMAGE_CACHE = new Map()
const RIPPLE_RING_COUNT = 3
const RIPPLE_PERIOD_SECONDS = 2.6
const RIPPLE_BASE_SIZE = 46
const CHINA_NODE_CODES = new Set(['156', 'CHN', 'CHINA', '中国'])
const WORLD_NODE_CODES = new Set(['0', '000', 'WORLD', 'GLOBAL', '全球', '全球贸易总计'])
const CHINA_ROUTE_NODE_TYPES = new Set(['warehouse', 'city', 'port', 'province'])
const MINING_LOCATION_TYPES = new Set(['mine', 'mine_area', 'mining', 'mining_area', '矿区', '矿山'])
const INDUSTRY_CAPACITY_FIELDS = [
  'capacity',
  'capacity_value',
  'capacity_mt',
  'capacity_tons',
  'production_capacity',
  'annual_capacity',
  'production',
  'annual_production',
  'output',
  'annual_output',
  'throughput',
  'tonnage',
  'annual_tonnage',
  'reserves',
  'reserve',
  'resource_tonnage',
  'resource',
  'volume',
]
const INDUSTRY_CAPACITY_KEY_PATTERN = /capacity|production|output|throughput|tonnage|reserve|resource|volume/i
const INDUSTRY_AREA_KEY_PATTERN = /area|surface|hectare|acre|sq.?_?km/i
const INDUSTRY_NON_CAPACITY_KEY_PATTERN = /(?:^|[_\s-])(start|end|year|date|status|score|size|rank|latitude|longitude|lon|lat|id|code|count|percent|ratio)(?:$|[_\s-])/i
const PRODUCTION_SIZE_RANK = {
  large: 4,
  l: 4,
  y: 3,
  medium: 3,
  m: 3,
  small: 2,
  s: 2,
  n: 1,
  no: 1,
  unknown: 0,
  u: 0,
}
const ACTIVITY_STATUS_RANK = {
  producer: 4,
  producing: 4,
  active: 3,
  operating: 3,
  'past producer': 2,
  closed: 1,
  exploration: 1,
  prospect: 1,
  occurrence: 0,
  unknown: 0,
}
const RISK_LEVEL_RANK = {
  red: 4,
  critical: 4,
  high: 4,
  orange: 3,
  medium: 3,
  moderate: 3,
  yellow: 2,
  green: 1,
  low: 1,
}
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

function dashedRouteMaterial(color) {
  return new Cesium.PolylineDashMaterialProperty({
    color: cssColor(color, 1),
    gapColor: Cesium.Color.TRANSPARENT,
    dashLength: FLOW_ROUTE_DASH_LENGTH,
    dashPattern: FLOW_ROUTE_DASH_PATTERN,
  })
}

function pulseRingImage(color) {
  const normalized = /^#[0-9a-f]{6}$/i.test(String(color || '')) ? color : '#02fff6'
  const cached = PULSE_IMAGE_CACHE.get(normalized)
  if (cached) return cached

  // Keep the endpoint ripple as an inline SVG so every route can reuse the
  // same crisp, screen-facing asset without adding a raster dependency.
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">
    <defs>
      <filter id="glow" x="-80%" y="-80%" width="260%" height="260%">
        <feGaussianBlur stdDeviation="1.2" result="blur"/>
        <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
      </filter>
    </defs>
    <circle cx="32" cy="32" r="22" fill="none" stroke="${normalized}" stroke-width="1.4" stroke-opacity="0.72" filter="url(#glow)"/>
  </svg>`
  const image = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
  PULSE_IMAGE_CACHE.set(normalized, image)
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

function entityPropertyValue(entity, key) {
  return entity?.properties?.[key]?.getValue?.(Cesium.JulianDate.now())
    ?? entity?.properties?.[key]
    ?? ''
}

function polygonFocusMeta(entity) {
  try {
    const hierarchy = entity?.polygon?.hierarchy?.getValue?.(Cesium.JulianDate.now())
    const points = []
    const collect = (value) => {
      if (!value) return
      if (Array.isArray(value)) {
        value.forEach(collect)
        return
      }
      if (Array.isArray(value.positions)) points.push(...value.positions)
      if (Array.isArray(value.holes)) value.holes.forEach(collect)
    }
    collect(hierarchy)
    if (!points.length) return {}
    // A minimum bounding sphere is a poor geographic centroid for large or
    // dateline-crossing countries (Russia can otherwise resolve near the
    // Arctic). Average unit ellipsoid vectors instead, which keeps the
    // longitude/latitude on the country and is stable for multipolygons.
    const centerVector = new Cesium.Cartesian3(0, 0, 0)
    points.forEach((point) => {
      const unitPoint = Cesium.Cartesian3.normalize(point, new Cesium.Cartesian3())
      Cesium.Cartesian3.add(centerVector, unitPoint, centerVector)
    })
    if (Cesium.Cartesian3.magnitude(centerVector) < Cesium.Math.EPSILON10) return {}
    Cesium.Cartesian3.normalize(centerVector, centerVector)
    const center = Cesium.Cartographic.fromCartesian(centerVector)
    if (!center) return {}
    return {
      lon: Cesium.Math.toDegrees(center.longitude),
      lat: Cesium.Math.toDegrees(center.latitude),
      focusHeight: 5000000,
    }
  } catch {
    return {}
  }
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

export function normalizePipeline(item) {
  if (!item || typeof item !== 'object') return null
  const rawPath = Array.isArray(item.path) ? item.path : []
  const path = rawPath
    .map((rawNode, index) => {
      const source = Array.isArray(rawNode)
        ? { lon: rawNode[0], lat: rawNode[1] }
        : rawNode && typeof rawNode === 'object' ? rawNode : {}
      const lon = coordinate(source.lon, source.longitude)
      const lat = coordinate(source.lat, source.latitude)
      if (!Number.isFinite(lon) || !Number.isFinite(lat)
        || lon < -180 || lon > 180 || lat < -90 || lat > 90) return null
      const countryCode = String(source.countryCode ?? source.country_code ?? '').trim()
      const countryName = String(source.countryName ?? source.country_name ?? '').trim()
      const rawNodeType = String(source.nodeType || '').trim()
      const foreign = Boolean(
        source.foreign
        || source.isForeign
        || rawNodeType.toLowerCase() === 'cross-border'
        || (countryCode && !CHINA_NODE_CODES.has(countryCode.toUpperCase()))
        || (countryName && !CHINA_NODE_CODES.has(countryName.toUpperCase())),
      )
      return {
        ...source,
        id: source.id || `${item.id || 'pipeline'}-node-${index}`,
        name: source.name || `管网节点 ${index + 1}`,
        nodeType: rawNodeType || (foreign ? 'cross-border' : 'pipeline-node'),
        isForeign: foreign,
        lon,
        lat,
      }
    })
    .filter(Boolean)
  if (path.length < 2) return null
  const from = { ...path[0] }
  const to = { ...path[path.length - 1] }
  return {
    ...item,
    entityType: 'pipeline',
    commodityLabel: item.commodityLabel || COMMODITY_LABELS.natural_gas,
    from,
    to,
    origin: from,
    destination: to,
    path,
  }
}

export function isForeignPipelineNode(node) {
  if (!node || typeof node !== 'object') return false
  if (node.foreign === true || node.isForeign === true) return true
  const countryCode = String(node.countryCode ?? node.country_code ?? '').trim().toUpperCase()
  const countryName = String(node.countryName ?? node.country_name ?? '').trim().toUpperCase()
  const nodeType = String(node.nodeType || '').trim().toLowerCase()
  return nodeType === 'cross-border'
    || (countryCode.length > 0 && !CHINA_NODE_CODES.has(countryCode))
    || (countryName.length > 0 && !CHINA_NODE_CODES.has(countryName))
}

export function isPipelineNetworkPayload(payload) {
  return payload?.representation === 'pipeline_network'
    || (Array.isArray(payload?.items) && payload.items.some(item => item?.entityType === 'pipeline'))
}

function routeAmount(route) {
  return number(route.amount ?? route.quantity ?? route.tradeValue ?? route.volume ?? route.value)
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

function nodeCountryCode(node) {
  return String(
    node?.countryCode
      ?? node?.country_code
      ?? node?.geoRef?.countryCode
      ?? node?.geoRef?.country_code
      ?? node?.code
      ?? '',
  ).trim().toUpperCase()
}

function isChinaRouteNode(node) {
  if (!node) return false
  const countryCode = nodeCountryCode(node)
  if (CHINA_NODE_CODES.has(countryCode)) return true
  return !countryCode && CHINA_ROUTE_NODE_TYPES.has(String(node.nodeType || '').trim().toLowerCase())
}

function isWorldRouteNode(node) {
  if (!node) return false
  const tokens = [
    node.countryCode,
    node.country_code,
    node.code,
    node.locationCode,
    node.location_code,
    node.id,
    node.name,
  ].map(value => String(value ?? '').trim().toUpperCase()).filter(Boolean)
  return tokens.some(token => WORLD_NODE_CODES.has(token) || token.includes('WORLD') || token.includes('全球'))
}

function inboundForeignNode(route) {
  const from = route.from || route.origin
  const to = route.to || route.destination
  if (!from || !to || !isChinaRouteNode(to) || isChinaRouteNode(from) || isWorldRouteNode(from)) return null
  return from
}

function compareRouteEntries(left, right) {
  // Never compare raw amounts across units for the all-route view. The
  // backend normally returns one standardized unit per snapshot; if legacy
  // data contains several, keep unit groups separate and only rank within
  // each group.
  const leftUnit = String(left.route.unit || '').toLowerCase()
  const rightUnit = String(right.route.unit || '').toLowerCase()
  return leftUnit.localeCompare(rightUnit)
    || routeAmount(right.route) - routeAmount(left.route)
    || left.index - right.index
}

function comparePartialRouteEntries(left, right) {
  // Partial mode is explicitly defined by the largest current trade amount
  // for each foreign node, so keep the selected routes in that same order for
  // stable rendering and animation priority.
  return routeAmount(right.route) - routeAmount(left.route)
    || String(left.route.unit || '').toLowerCase().localeCompare(String(right.route.unit || '').toLowerCase())
    || left.index - right.index
}

export function selectVisibleRoutes(items, displayMode = 'partial') {
  const byIdentity = new Map()
  const normalized = (Array.isArray(items) ? items : [])
    .map((item, index) => ({ route: normalizeRoute(item), index }))
    .filter(entry => entry.route)

  // Keep the largest row when a legacy/API response contains duplicate route
  // identities. The previous first-row-wins behavior could discard the actual
  // maximum before the partial foreign-node rule was applied.
  normalized.forEach((entry) => {
    const identity = routeIdentity(entry.route)
    const current = byIdentity.get(identity)
    if (!current || compareRouteEntries(entry, current) < 0) byIdentity.set(identity, entry)
  })

  const ranked = [...byIdentity.values()].sort(compareRouteEntries)
  if (displayMode === 'full') return ranked.map(entry => entry.route)

  const selectedByForeignNode = new Map()
  ranked.forEach((entry) => {
    const foreign = inboundForeignNode(entry.route)
    if (!foreign) return
    const key = endpointIdentity(foreign)
    const current = selectedByForeignNode.get(key)
    if (!current
      || routeAmount(entry.route) > routeAmount(current.route)
      || (routeAmount(entry.route) === routeAmount(current.route) && comparePartialRouteEntries(entry, current) < 0)) {
      selectedByForeignNode.set(key, entry)
    }
  })

  // Aggregate country-level routes do not have a China endpoint, so retain a
  // compact legacy view for those sources instead of rendering an empty map.
  const selected = selectedByForeignNode.size
    ? [...selectedByForeignNode.values()].sort(comparePartialRouteEntries)
    : ranked.slice(0, PARTIAL_ROUTE_FALLBACK_LIMIT)
  return selected.map(entry => entry.route)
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
          colorsByAmount: new Map(),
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
      const routeColor = getRouteColor(route)
      bucket.colorsByAmount.set(routeColor, (bucket.colorsByAmount.get(routeColor) || 0) + Math.max(Math.abs(amount), 1))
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
    const dominantColor = [...bucket.colorsByAmount.entries()]
      .sort((left, right) => right[1] - left[1])[0]?.[0]
    return {
      ...node,
      entityType: 'node',
      metric,
      value,
      unit,
      endpointRole,
      color: dominantColor || node.color || '#02fff6',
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

  for (let index = 0; index < 96; index += 1) {
    const fraction = index / 95
    const cartographic = geodesic.interpolateUsingFraction(fraction)
    const height = 12000 + Math.pow(Math.sin(Math.PI * fraction), 0.82) * maxHeight
    positions.push(Cesium.Cartesian3.fromRadians(cartographic.longitude, cartographic.latitude, height))
  }

  return positions
}

function buildPipelinePositions(pipeline, height = 0) {
  return (Array.isArray(pipeline.path) ? pipeline.path : []).map(node => (
    Cesium.Cartesian3.fromDegrees(node.lon, node.lat, height)
  ))
}

function buildPipelineParticlePositions(pipeline) {
  // A small lift keeps the moving marker legible above terrain while the
  // underlying pipeline remains a ground-clamped polyline.
  return (Array.isArray(pipeline.path) ? pipeline.path : []).map(node => (
    Cesium.Cartesian3.fromDegrees(node.lon, node.lat, 6500)
  ))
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

function normalizeIndustryPropertyKey(value) {
  return String(value ?? '')
    .replace(/([a-z])([A-Z])/g, '$1_$2')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9\u4e00-\u9fff]+/g, '_')
    .replace(/^_+|_+$/g, '')
}

function industryProperty(item, keys) {
  const wanted = keys.map(normalizeIndustryPropertyKey)
  const sources = [item, item?.rawProperties]
  for (const source of sources) {
    if (!source || typeof source !== 'object' || Array.isArray(source)) continue
    for (const wantedKey of wanted) {
      const match = Object.entries(source).find(([key]) => normalizeIndustryPropertyKey(key) === wantedKey)
      if (match) return match[1]
    }
  }
  return undefined
}

function parseIndustryCapacity(value) {
  if (typeof value === 'boolean' || value === null || value === undefined) return null
  if (typeof value === 'number') return Number.isFinite(value) && value >= 0 ? value : null
  const text = String(value).trim().replace(/,/g, '')
  if (!text || /^(?:n\/?a|na|null|none|unknown)$/i.test(text)) return null
  const match = text.match(/([-+]?(?:\d+(?:\.\d+)?|\.\d+))\s*(billion|bn|million|mn|thousand|kt|mt|kg|tonnes?|tons?|t|lb)?/i)
  if (!match) return null
  const parsed = Number(match[1])
  if (!Number.isFinite(parsed) || parsed < 0) return null
  const unit = String(match[2] || '').toLowerCase()
  if (unit === 'billion' || unit === 'bn') return parsed * 1e9
  if (unit === 'million' || unit === 'mn' || unit === 'mt') return parsed * 1e6
  if (unit === 'thousand' || unit === 'kt') return parsed * 1e3
  if (unit === 'kg') return parsed / 1000
  if (unit === 'lb') return parsed * 0.000453592
  return parsed
}

function industryPropertyEntries(item) {
  const raw = item?.rawProperties
  return raw && typeof raw === 'object' && !Array.isArray(raw)
    ? Object.entries(raw)
    : []
}

function findIndustryCapacity(item) {
  for (const field of INDUSTRY_CAPACITY_FIELDS) {
    const value = parseIndustryCapacity(industryProperty(item, [field]))
    if (value !== null) return { value, key: field, proxy: false }
  }

  const entries = [
    ...(item && typeof item === 'object' ? Object.entries(item) : []),
    ...industryPropertyEntries(item),
  ]
  const numericProperties = entries
    .filter(([key]) => {
      const normalizedKey = normalizeIndustryPropertyKey(key)
      return INDUSTRY_CAPACITY_KEY_PATTERN.test(normalizedKey)
        && !INDUSTRY_NON_CAPACITY_KEY_PATTERN.test(normalizedKey)
    })
    .map(([key, value]) => ({ value: parseIndustryCapacity(value), key, proxy: false }))
    .filter(candidate => candidate.value !== null)
    .sort((left, right) => right.value - left.value)
  if (numericProperties.length) return numericProperties[0]

  // Some source exports only expose the surveyed surface/concession area.
  // It is a weaker but still useful size proxy when no production value is
  // available, and is deliberately ranked below actual capacity evidence.
  const areaProperties = entries
    .filter(([key]) => {
      const normalizedKey = normalizeIndustryPropertyKey(key)
      return INDUSTRY_AREA_KEY_PATTERN.test(normalizedKey)
        && !INDUSTRY_NON_CAPACITY_KEY_PATTERN.test(normalizedKey)
    })
    .map(([key, value]) => ({ value: parseIndustryCapacity(value), key, proxy: true }))
    .filter(candidate => candidate.value !== null)
    .sort((left, right) => right.value - left.value)
  return areaProperties[0] || null
}

function rankIndustryText(value, ranking) {
  const normalized = String(value ?? '')
    .trim()
    .toLowerCase()
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
  if (!normalized) return 0
  if (Object.prototype.hasOwnProperty.call(ranking, normalized)) return ranking[normalized]
  return Object.entries(ranking)
    .filter(([label]) => normalized.includes(label))
    .reduce((highest, [, rank]) => Math.max(highest, rank), 0)
}

function normalizeRiskName(value) {
  return String(value ?? '')
    .trim()
    .replace(/\s+/g, ' ')
    .toLowerCase()
}

function riskSeverityKey(item) {
  const level = String(item?.riskLevel ?? item?.alertLevel ?? item?.status ?? '')
    .trim()
    .toLowerCase()
  return [
    RISK_LEVEL_RANK[level] || 0,
    number(item?.severity, Number.NEGATIVE_INFINITY),
    number(item?.value ?? item?.alertscore, Number.NEGATIVE_INFINITY),
    String(item?.period ?? item?.updatedAt ?? ''),
    String(item?.recordId ?? item?.id ?? ''),
  ]
}

function compareRiskSeverity(left, right) {
  const leftKey = riskSeverityKey(left)
  const rightKey = riskSeverityKey(right)
  for (let index = 0; index < leftKey.length; index += 1) {
    if (leftKey[index] === rightKey[index]) continue
    if (typeof leftKey[index] === 'number' && typeof rightKey[index] === 'number') {
      return leftKey[index] - rightKey[index]
    }
    return String(leftKey[index]).localeCompare(String(rightKey[index]))
  }
  return 0
}

function mergeRiskProvenance(winner, duplicate) {
  const sourceRecordIds = [
    ...(Array.isArray(winner?.sourceRecordIds) ? winner.sourceRecordIds : []),
    ...(Array.isArray(duplicate?.sourceRecordIds) ? duplicate.sourceRecordIds : []),
    winner?.recordId ?? winner?.id,
    duplicate?.recordId ?? duplicate?.id,
  ]
    .filter(value => value !== null && value !== undefined && String(value).trim())
    .map(String)
  if (sourceRecordIds.length) winner.sourceRecordIds = [...new Set(sourceRecordIds)]

  const duplicateRecordIds = [
    ...(Array.isArray(winner?.duplicateRecordIds) ? winner.duplicateRecordIds : []),
    ...(Array.isArray(duplicate?.duplicateRecordIds) ? duplicate.duplicateRecordIds : []),
    duplicate?.recordId ?? duplicate?.id,
  ]
    .filter(value => value !== null && value !== undefined && String(value).trim())
    .map(String)
  const winnerId = String(winner?.recordId ?? winner?.id ?? '')
  winner.duplicateRecordIds = [...new Set(duplicateRecordIds)].filter(value => value !== winnerId)
  winner.duplicateCount = winner.duplicateRecordIds.length
  return winner
}

export function selectMostSevereRisks(items) {
  if (!Array.isArray(items) || !items.length) return []
  const selected = new Map()
  const genericNames = new Set(['gdacs 灾害事件', 'gdacs灾害事件', '灾害风险', '风险事件'])

  items.forEach((item, index) => {
    if (!item || typeof item !== 'object') return
    const explicitName = item.eventName ?? item.eventname ?? item.riskName
    const displayName = explicitName ?? item.name
    const normalizedName = normalizeRiskName(displayName)
    const rawDisplayName = String(displayName ?? '').trim()
    const looksLikeEventType = !explicitName && /^(?:eq|tc|fl|vo|dr|wf|st|ot)$/i.test(rawDisplayName)
    const hasUsableName = normalizedName && !genericNames.has(normalizedName) && !looksLikeEventType
    const key = hasUsableName ? normalizedName : `record:${item.recordId ?? item.id ?? index}`
    const current = selected.get(key)
    if (!current) {
      selected.set(key, { item: { ...item }, index })
      return
    }
    if (compareRiskSeverity(item, current.item) > 0) {
      const winner = { ...item }
      mergeRiskProvenance(winner, current.item)
      selected.set(key, { item: winner, index: current.index })
    } else {
      mergeRiskProvenance(current.item, item)
    }
  })

  return [...selected.values()]
    .sort((left, right) => left.index - right.index)
    .map(entry => entry.item)
}

export function getIndustryCapacityScore(item) {
  const numericCapacity = findIndustryCapacity(item)
  if (numericCapacity) {
    return {
      value: numericCapacity.value,
      numeric: true,
      proxy: numericCapacity.proxy,
      source: numericCapacity.key,
    }
  }

  // MRDS-style records commonly have no tonnage column. Keep those records
  // rankable using the source's production-size and activity-status evidence.
  const productionSize = rankIndustryText(
    industryProperty(item, ['prod_size', 'production_size', 'production_scale', 'mine_size']),
    PRODUCTION_SIZE_RANK,
  )
  const activityStatus = rankIndustryText(
    industryProperty(item, ['activity_status', 'dev_stat', 'development_status', 'status']),
    ACTIVITY_STATUS_RANK,
  )
  return {
    value: activityStatus * 100 + productionSize,
    numeric: false,
    proxy: true,
    source: activityStatus || productionSize ? 'source-status' : 'unknown',
  }
}

function industryLocationType(item) {
  return normalizeIndustryPropertyKey(industryProperty(item, [
    'location_type',
    'locationType',
    'facility_type',
    'site_type',
    'type',
  ]))
}

function isMiningLocation(item) {
  const type = industryLocationType(item)
  return MINING_LOCATION_TYPES.has(type) || type.includes('mine') || type.includes('mining')
}

export function getIndustryLocationColor(item) {
  const type = industryLocationType(item)
  const compactType = type.replace(/_/g, '')
  if (type === 'port' || type.includes('port') || type.includes('harbor') || type.includes('terminal') || type.includes('港口') || type.includes('口岸')) {
    return INDUSTRY_LOCATION_COLORS.port
  }
  if (type === 'mine_area' || type === 'mining_area' || compactType === 'minearea' || compactType === 'miningarea' || type.includes('quarry') || type.includes('矿区')) {
    return INDUSTRY_LOCATION_COLORS.mine_area
  }
  return INDUSTRY_LOCATION_COLORS.mine || INDUSTRY_LOCATION_COLORS.default
}

export function mergeIndustryLocationItems(items) {
  if (!Array.isArray(items) || !items.length) return []
  const merged = new Map()
  items.forEach((item, index) => {
    if (!item || typeof item !== 'object') return
    const lon = coordinate(item.lon, item.longitude)
    const lat = coordinate(item.lat, item.latitude)
    if (!Number.isFinite(lon) || !Number.isFinite(lat)) return
    const key = `${lon.toFixed(6)}:${lat.toFixed(6)}`
    const sourceIds = [
      ...(Array.isArray(item.sourceRecordIds) ? item.sourceRecordIds : []),
      item.recordId ?? item.id ?? index,
    ].filter(value => value !== null && value !== undefined && String(value).trim()).map(String)
    const representedCount = Math.max(1, Number(item.representedCount ?? item.sourceRecordCount ?? 1) || 1)
    const typeLabels = [
      ...(Array.isArray(item.locationTypes) ? item.locationTypes : []),
      item.locationType,
    ].filter(value => value !== null && value !== undefined && String(value).trim()).map(String)
    const current = merged.get(key)
    if (!current) {
      merged.set(key, {
        ...item,
        lon,
        lat,
        sourceRecordIds: [...new Set(sourceIds)],
        representedCount,
        sourceRecordCount: representedCount,
        locationTypes: [...new Set(typeLabels)],
      })
      return
    }
    current.representedCount += representedCount
    current.sourceRecordCount = current.representedCount
    current.sourceRecordIds = [...new Set([
      ...(current.sourceRecordIds || []),
      ...sourceIds,
    ])]
    current.locationTypes = [...new Set([
      ...(current.locationTypes || []),
      ...typeLabels,
    ])]
    if (!current.subtitle && item.subtitle) current.subtitle = item.subtitle
  })
  return [...merged.values()]
}

export function getDisasterRiskColor(item) {
  const level = String(item?.riskLevel ?? item?.alertLevel ?? item?.status ?? '').trim().toLowerCase()
  const normalizedLevel = {
    high: 'red',
    critical: 'red',
    medium: 'orange',
    moderate: 'orange',
    low: 'green',
  }[level] || level
  return DISASTER_RISK_COLORS[normalizedLevel] || DISASTER_RISK_COLORS.default
}

function industryCountry(item) {
  const canonicalCountry = item?.countryKey ?? item?.country_key
  if (canonicalCountry !== null && canonicalCountry !== undefined && String(canonicalCountry).trim()) {
    return String(canonicalCountry).trim()
  }
  const value = industryProperty(item, [
    'country',
    'country_name',
    'country_or_region',
    'countryCode',
    'country_code',
  ])
  return String(value ?? '').trim()
}

function compareIndustryCapacity(left, right) {
  const leftScore = getIndustryCapacityScore(left)
  const rightScore = getIndustryCapacityScore(right)
  if (leftScore.proxy !== rightScore.proxy) return leftScore.proxy ? 1 : -1
  if (leftScore.numeric !== rightScore.numeric) return leftScore.numeric ? -1 : 1
  if (rightScore.value !== leftScore.value) return rightScore.value - leftScore.value
  const leftId = String(left?.id ?? left?.locationId ?? left?.recordId ?? left?.name ?? '')
  const rightId = String(right?.id ?? right?.locationId ?? right?.recordId ?? right?.name ?? '')
  return leftId.localeCompare(rightId)
}

export function selectTopIndustryLocations(items, topPercent = INDUSTRY_LOCATION_TOP_PERCENT) {
  if (!Array.isArray(items) || !items.length) return []
  const ratio = Number(topPercent)
  const keepRatio = Number.isFinite(ratio) ? clamp(ratio, 0, 1) : INDUSTRY_LOCATION_TOP_PERCENT
  const byCountry = new Map()

  items.forEach(item => {
    if (!isMiningLocation(item)) return
    const country = industryCountry(item)
    if (!country) return
    const key = country.toLowerCase()
    const group = byCountry.get(key) || []
    group.push(item)
    byCountry.set(key, group)
  })

  const selected = new Set()
  byCountry.forEach(group => {
    const keepCount = Math.min(group.length, Math.max(1, Math.ceil(group.length * keepRatio)))
    group.slice().sort(compareIndustryCapacity).slice(0, keepCount).forEach(item => selected.add(item))
  })

  // Keep ports and other industrial points, plus mining records without a
  // country (there is no meaningful per-country top-percent bucket for them).
  return items.filter(item => {
    if (!isMiningLocation(item)) return true
    if (!industryCountry(item)) return true
    return selected.has(item)
  })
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
    official_pipeline_reference: '官方公开主干管网示意',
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
  const pipelineLine = meta.entityType === 'pipeline'
    ? `<span>起点：${meta.from?.name || meta.origin?.name || '未注明'}</span><br>
      <span>终点：${meta.to?.name || meta.destination?.name || '未注明'}</span><br>
      ${meta.crossBorder ? `<span>跨境连接：${Array.isArray(meta.foreignCountries) && meta.foreignCountries.length ? meta.foreignCountries.join('、') : '境外气源端'}</span><br>` : ''}
      <span>投运状态：${meta.statusLabel || meta.status || '已投运'}</span><br>
      <span>管道系统：${meta.system || '中国天然气主干管网'}</span><br>
      <span>名义方向：${meta.nominalDirection || meta.direction || '未注明'}</span><br>
      <span>坐标精度：${meta.coordinateAccuracyLabel || '公开资料代表坐标（示意）'}</span><br>
      <span>资料日期：${meta.sourceDate || meta.asOf || '未知'}</span><br>
      <span>说明：${meta.detailNote || '方向动画不代表实时输气状态或流量'}</span><br>`
    : ''
  const pipelineNodeLine = meta.entityType === 'pipeline-node'
    ? `<span>关联管道：${Array.isArray(meta.pipelineNames) && meta.pipelineNames.length ? meta.pipelineNames.join('、') : '主干管网'}</span><br>
      ${meta.isForeign || meta.foreign ? `<span>节点所在：${meta.countryName || '境外'} · 跨境气源/入境节点</span><br>` : ''}
      <span>坐标精度：${meta.coordinateAccuracyLabel || '公开资料代表坐标（示意）'}</span><br>
      <span>资料日期：${meta.sourceDate || '未知'}</span><br>`
    : ''
  const industryLine = meta.entityType === 'industry-location'
    ? `<span>地点类型：${meta.locationType || '工业地点'}</span><br>
      ${Array.isArray(meta.locationTypes) && meta.locationTypes.length > 1 ? `<span>合并类型：${meta.locationTypes.join('、')}</span><br>` : ''}
      ${meta.country ? `<span>国家/地区：${meta.country}</span><br>` : ''}
      ${Number(meta.representedCount || meta.sourceRecordCount || 1) > 1 ? `<span>代表源记录：${Number(meta.representedCount || meta.sourceRecordCount).toLocaleString('zh-CN')} 条</span><br>` : ''}
      ${meta.coordinateStatus && meta.coordinateStatus !== 'valid' ? `<span>坐标质量：${meta.coordinateStatus}</span><br>` : ''}
      ${meta.sourceDetail ? `<span>来源详情：${meta.sourceDetail}</span><br>` : ''}`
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
    ${pipelineLine}
    ${pipelineNodeLine}
    ${industryLine}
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

export function getPickedClusterMeta(picked) {
  const candidates = [picked?.id, picked?.primitive?.id, picked?.primitive]
  for (const candidate of candidates) {
    if (candidate?.__mapCluster) return candidate.__mapCluster
    if (Array.isArray(candidate) && candidate.__mapCluster) return candidate.__mapCluster
  }
  return null
}

export function createMapLayerRegistry(viewer, { onLayerStats, onLayerData } = {}) {
  const dataSources = new Map()
  const visibility = new Map(DEFAULT_VISIBLE)
  const flowTrailPrimitive = createFlowTrailPrimitive(viewer)
  let currentMode = '3d'
  const loadedLayers = new Set()
  let worldDataSource = null
  let provinceDataSource = null
  let updateToken = 0
  let currentFilters = {}
  let routeDisplayMode = 'partial'
  let highlightedRouteId = null
  let latestRouteSnapshot = null
  const renderedLayerKeys = new Map()
  const layerSnapshots = new Map()
  const layerAvailability = new Map()

  function getLayerEntityCount(layerId) {
    if (layerId === 'base') {
      return (worldDataSource?.entities?.values?.length || 0) + (provinceDataSource?.entities?.values?.length || 0)
    }
    return (dataSources.get(layerId)?.entities?.values || [])
      .filter(entity => !entity.__mapRipple)
      .length
  }

  function isLayerAvailableInMode(layerId) {
    const layer = MAP_LAYER_CATALOG.find(item => item.id === layerId)
    return !layer?.modes || layer.modes.includes(currentMode)
  }

  function isLayerVisible(layerId) {
    return visibility.get(layerId) !== false && isLayerAvailableInMode(layerId)
  }

  function requestPointAnimationFrame() {
    if (prefersReducedMotion()) return
    const hasVisiblePointData = MAP_LAYER_CATALOG.some(layer => (
      layer.kind === 'point'
      && isLayerVisible(layer.id)
      && (dataSources.get(layer.id)?.entities?.values?.length || 0) > 0
    ))
    if (hasVisiblePointData) viewer.scene.requestRender?.()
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

  function attachClusterMeta(target, meta) {
    if (!target || typeof target !== 'object') return
    try {
      Object.defineProperty(target, '__mapCluster', {
        configurable: true,
        enumerable: false,
        value: meta,
        writable: true,
      })
    } catch {
      // Cesium's primitive wrappers are normally extensible. If a future
      // release freezes one, the source entities still keep their metadata.
    }
  }

  function disableIndustryClustering(dataSource) {
    if (!dataSource?.clustering) return
    dataSource.clustering.enabled = false
  }

  function getDataSource(id) {
    if (dataSources.has(id)) return dataSources.get(id)
    const dataSource = new Cesium.CustomDataSource(`material-${id}`)
    viewer.dataSources.add(dataSource)
    dataSource.show = isLayerVisible(id)
    if (isIndustryLocationLayer(id)) disableIndustryClustering(dataSource)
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
    const pulseEnabled = Boolean(options.pulse) && !prefersReducedMotion()
    const pulseEpoch = pulseEnabled ? Cesium.JulianDate.clone(viewer.clock.currentTime) : null
    const pulsePeriod = RIPPLE_PERIOD_SECONDS
    const pulsePhase = Number.isFinite(Number(options.pulsePhase)) ? Number(options.pulsePhase) : 0
    const pulseState = pulseEnabled
      ? (time) => {
          const elapsed = Cesium.JulianDate.secondsDifference(time, pulseEpoch)
          return ((elapsed / pulsePeriod + pulsePhase) % 1 + 1) % 1
        }
      : null
    const basePixelSize = number(meta.pixelSize, options.pixelSize || 7)
    const baseAlpha = clamp(number(meta.alpha, 0.92), 0, 1)
    const pulseVisible = typeof options.pulseVisible === 'function'
      ? options.pulseVisible
      : () => true
    const entity = dataSource.entities.add({
      id: meta.id || `${options.layerId || 'map'}-${meta.name}`,
      name: meta.name,
      position: Cesium.Cartesian3.fromDegrees(meta.lon, meta.lat, pointHeight),
      point: {
        // Keep the location marker stable. In 2D only the outer ripple rings
        // animate, so the map reads as a propagation effect rather than a
        // blinking point.
        pixelSize: basePixelSize,
        color: cssColor(color, baseAlpha),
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
    attachMeta(entity, meta)

    if (pulseState) {
      // Three independent billboards form a continuous outward wave in both
      // projections. The phase offset keeps one ring starting while the
      // previous rings fade, while the center point remains stable.
      for (let ringIndex = 0; ringIndex < RIPPLE_RING_COUNT; ringIndex += 1) {
        const ringPhase = (pulsePhase + ringIndex / RIPPLE_RING_COUNT) % 1
        const rippleState = (time) => {
          const elapsed = Cesium.JulianDate.secondsDifference(time, pulseEpoch)
          return ((elapsed / pulsePeriod + ringPhase) % 1 + 1) % 1
        }
        const rippleEntity = dataSource.entities.add({
          id: `${entity.id}-ripple-${ringIndex}`,
          name: meta.name,
          position: entity.position,
          billboard: {
            image: pulseRingImage(color),
            width: RIPPLE_BASE_SIZE,
            height: RIPPLE_BASE_SIZE,
            show: new Cesium.CallbackProperty(() => pulseVisible(), false),
            scale: new Cesium.CallbackProperty((time) => {
              const progress = rippleState(time)
              return 0.16 + progress * 2.05
            }, false),
            color: new Cesium.CallbackProperty((time) => {
              const progress = rippleState(time)
              return cssColor('#ffffff', 0.72 * Math.pow(1 - progress, 1.28))
            }, false),
            verticalOrigin: Cesium.VerticalOrigin.CENTER,
            horizontalOrigin: Cesium.HorizontalOrigin.CENTER,
            // The ring is a screen-facing signal in both 2D and 3D. Keep it
            // legible at the world overview while allowing it to shrink
            // naturally on zoom.
            scaleByDistance: new Cesium.NearFarScalar(1.0e5, 1.0, 1.2e7, 0.52),
            disableDepthTestDistance: 0,
          },
        })
        attachMeta(rippleEntity, meta)
        Object.defineProperty(rippleEntity, '__mapRipple', {
          configurable: true,
          enumerable: false,
          value: true,
          writable: false,
        })
      }
    }

    return entity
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

  function addRoute(dataSource, route) {
    const normalized = normalizeRoute(route)
    if (!normalized) return null
    const color = getRouteColor(normalized)
    const amount = Math.max(0, routeAmount(normalized))
    const width = clamp(
      0.8 + Math.log10(Math.max(amount, 1)) * 0.1,
      FLOW_ROUTE_BASE_WIDTH_MIN,
      FLOW_ROUTE_BASE_WIDTH_MAX,
    )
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
        // Cesium 1.144 accepts GEODESIC/RHUMB only. The sampled elevated
        // positions still preserve the existing trade-route arc profile.
        arcType: Cesium.ArcType.GEODESIC,
        material: dashedRouteMaterial(color),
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
    return { id: routeMeta.id, positions, color, amount }
  }

  function addPipeline(dataSource, pipeline) {
    const normalized = normalizePipeline(pipeline)
    if (!normalized) return null
    const color = normalized.color || '#ffab40'
    const linePositions = buildPipelinePositions(normalized)
    const particlePositions = buildPipelineParticlePositions(normalized)
    const pipelineMeta = {
      ...normalized,
      entityType: 'pipeline',
      name: normalized.name || `${normalized.from.name} → ${normalized.to.name}`,
      subtitle: normalized.subtitle || `${normalized.system || '中国天然气主干管网'} · 已投运 · 主干管网示意`,
      lon: normalized.to.lon,
      lat: normalized.to.lat,
    }
    const entity = dataSource.entities.add({
      id: normalized.id,
      name: pipelineMeta.name,
      polyline: {
        positions: linePositions,
        width: PIPELINE_BASE_WIDTH,
        // Ground-clamped trunk lines follow the supported geodesic segment
        // interpolation between each representative path node.
        arcType: Cesium.ArcType.GEODESIC,
        material: dashedRouteMaterial(color),
        clampToGround: true,
      },
      description: buildDescription(pipelineMeta),
    })
    attachMeta(entity, pipelineMeta)

    if (!pipelineMeta.nominalDirection && !pipelineMeta.direction) return null
    return {
      id: pipelineMeta.id,
      positions: particlePositions,
      color,
      amount: routeAmount(normalized),
    }
  }

  function styleCountryEntity(entity) {
    if (!entity.polygon) return
    const name = entityName(entity)
    const countryCode = String(entityPropertyValue(entity, 'countryCode') || entityPropertyValue(entity, 'country_code') || '').trim()
    const focus = polygonFocusMeta(entity)
    const isChina = /^China$/i.test(name) || /中国/.test(name)
    // Keep the fill off. Rendering all 285 country multipolygon surfaces as
    // translucent geometry can overflow Cesium's polygon worker on complex
    // borders. MapChart performs deterministic GeoJSON coordinate hit
    // testing for interior clicks, while the outline remains lightweight.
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
      atlasName: name,
      countryCode,
      ...focus,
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
    // Live database responses and older local snapshots can both contain
    // repeated GDACS names. Keep one marker per named event before any
    // Cesium entities, snapshots or layer statistics are produced.
    if (layerId === 'risk') items = selectMostSevereRisks(items)
    const dataSource = getDataSource(layerId)
    clearDataSource(layerId)

    if (layerId === 'trade-route') {
      latestRouteSnapshot = { items, filters, payload }
      flowTrailPrimitive.setRoutes([])
      const selectedCommodity = String(filters?.commodity || payload?.filters?.commodity || '').trim().toLowerCase()
      const isNaturalGasRequest = selectedCommodity === 'natural_gas' || selectedCommodity === '天然气'
      const isLegacyNaturalGasPayload = Array.isArray(items) && items.some(item => (
        item?.routeSource === 'natural_gas_aggregate' || item?.mappingStatus === 'natural-gas-aggregate'
      ))
      if (isPipelineNetworkPayload(payload)) {
        const pipelines = (Array.isArray(items) ? items : [])
          .map(normalizePipeline)
          .filter(Boolean)
        const flowRoutes = pipelines.map(pipeline => addPipeline(dataSource, pipeline)).filter(Boolean)
        const nodes = new Map()
        pipelines.forEach((pipeline) => {
          pipeline.path.forEach((node, nodeIndex) => {
            if (!node.hub && nodeIndex !== 0 && nodeIndex !== pipeline.path.length - 1) return
            const foreign = isForeignPipelineNode(node)
            const key = `${foreign ? 'foreign:' : 'china:'}${endpointIdentity(node)}`
            const current = nodes.get(key) || {
              ...node,
              entityType: 'pipeline-node',
              nodeType: foreign ? 'pipeline-border-node' : (node.nodeType || 'pipeline-node'),
              isForeign: foreign,
              name: node.name,
              metric: foreign ? '跨境气源节点' : '管网枢纽',
              subtitle: foreign ? '境外气源端/跨境入境节点 · 天然气主干管网' : '中国天然气主干管网枢纽',
              color: foreign ? '#ff8c42' : '#ffd166',
              pipelineNames: [],
              routeIds: [],
              source: pipeline.source,
              sourceUrl: pipeline.sourceUrl,
              sourceDate: pipeline.sourceDate,
              detailNote: pipeline.detailNote,
            }
            if (!current.pipelineNames.includes(pipeline.name)) current.pipelineNames.push(pipeline.name)
            if (!current.routeIds.includes(pipeline.id)) current.routeIds.push(pipeline.id)
            nodes.set(key, current)
          })
        })
        Array.from(nodes.values()).forEach((node, index) => {
          addPoint(dataSource, node, {
            layerId,
            pixelSize: 9,
            showLabel: currentMode === '2d',
            pulse: true,
            pulseVisible: () => true,
            pulsePhase: (index % 5) / 5,
            labelOffsetX: 8,
            labelOffsetY: -12 - (index % 3) * 11,
          })
        })
        flowTrailPrimitive.setRoutes(flowRoutes)
      } else if (!isNaturalGasRequest && !isLegacyNaturalGasPayload) {
        // A legacy cache or proxy must not resurrect the retired natural-gas
        // country/WORLD flylines. The API normally returns the pipeline branch;
        // if an old payload slips through, keep the layer empty until refresh.
        const visibleRoutes = selectVisibleRoutes(items, routeDisplayMode)
        const flowRoutes = visibleRoutes.map(route => addRoute(dataSource, route)).filter(Boolean)
        const endpointNodes = aggregateRouteEndpoints(visibleRoutes, routeDisplayMode)
        const endpointScale = createNodeValueScale(endpointNodes)
        endpointNodes.forEach((node, index) => {
          addPoint(dataSource, node, {
            layerId,
            pixelSize: getNodePixelSize(getNodeNumericValue(node), endpointScale, {
              minSize: 5,
              maxSize: 9,
              fallbackSize: 6,
            }),
            // In 2D the endpoint label is the visible value readout. In 3D it
            // remains available through the click/hover detail card.
            showLabel: currentMode === '2d',
            pulse: true,
            pulseVisible: () => true,
            pulsePhase: (index % 5) / 5,
            labelOffsetX: 8,
            labelOffsetY: -12 - (index % 3) * 11,
          })
        })
        flowTrailPrimitive.setRoutes(flowRoutes)
      }
      flowTrailPrimitive.setVisible(isLayerVisible('trade-route'))
    } else if (layerId === 'label') {
      items.forEach(item => addLabel(dataSource, item, { layerId }))
    } else if (layerId === 'news-event') {
      // The backend has already collapsed similar coverage into one marker.
      // Scale the marker by article count so a cluster is visible without
      // painting every duplicate article at the same coordinate.
      items
        .filter(item => hasValidCoordinates(pointMeta(item)))
        .forEach((item, index) => {
          const articleCount = Math.max(1, Number(item?.articleCount || item?.clusterSize || 1))
          const pixelSize = clamp(9 + Math.log2(articleCount + 1) * 2.4, 10, 20)
          addPoint(dataSource, item, {
            layerId,
            pixelSize,
            pulse: true,
            pulsePhase: (index % 12) / 12,
          })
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
        : layerId === 'risk'
          ? items.map(item => ({
              ...item,
              // Normalize stale/local payload colors from the risk level so a
              // disaster marker never inherits an industrial location color.
              color: getDisasterRiskColor(item),
            }))
          : isIndustryLocationLayer(layerId)
            ? items.map(item => ({
                ...item,
                // Older cached responses may contain the former amber mine
                // colors. Always apply the layer's current semantic palette.
                color: getIndustryLocationColor(item),
              }))
        : items
      const mappablePointItems = pointItems.filter(item => hasValidCoordinates(pointMeta(item)))
      const serverTopPercent = payload?.filters?.topPercent
      const industryAlreadyRanked = isIndustryLocationLayer(layerId)
        && serverTopPercent !== null
        && serverTopPercent !== undefined
        && Number.isFinite(Number(serverTopPercent))
      const industryIsBoundedPage = isIndustryLocationLayer(layerId)
        && payload?.filters
        && Object.prototype.hasOwnProperty.call(payload.filters, 'topPercent')
        && payload.filters.topPercent === null
      const industryIsSampled = isIndustryLocationLayer(layerId)
        && ['overview', 'viewport'].includes(String(payload?.filters?.sampling || '').toLowerCase())
      const validPointItems = isIndustryLocationLayer(layerId)
        ? ((industryAlreadyRanked || industryIsBoundedPage || industryIsSampled) ? mappablePointItems : selectTopIndustryLocations(mappablePointItems))
        : mappablePointItems
      const renderPointItems = isIndustryLocationLayer(layerId)
        ? mergeIndustryLocationItems(validPointItems)
        : validPointItems
      renderPointItems.forEach((item, index) => addPoint(dataSource, item, {
        layerId,
        pixelSize: layerId === 'risk'
          ? 10
          : isIndustryLocationLayer(layerId)
            ? INDUSTRY_LOCATION_POINT_SIZE
            : 8,
        // Industrial locations are static reference points. Animated rings
        // multiply every source point into four entities and make dense
        // mining regions look like a solid glow.
        pulse: !isIndustryLocationLayer(layerId),
        pulsePhase: (index % 12) / 12,
        // Risk events are intentionally kept as colour-coded markers; the
        // complete source record is shown on hover/click so 100-event views
        // do not become an unreadable wall of text.
        showLabel: currentMode === '2d' && !['risk', 'news-event'].includes(layerId) && !isIndustryLocationLayer(layerId),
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
      item?.representedCount,
      item?.sourceRecordCount,
      Array.isArray(item?.sourceRecordIds) ? item.sourceRecordIds.join(',') : item?.sourceRecordIds,
      Array.isArray(item?.locationTypes) ? item.locationTypes.join(',') : item?.locationTypes,
      item?.sampled,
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
      item?.representation,
      item?.entityType,
      item?.system,
      item?.statusCode,
      item?.nominalDirection,
      item?.coordinateAccuracy,
      item?.sourceDate,
      Array.isArray(item?.path) ? item.path.map(node => [node?.id, node?.lon ?? node?.longitude, node?.lat ?? node?.latitude]).join(',') : '',
    ].map(value => String(value ?? '')).join(':')).join('|')
    const mappingKey = layerId === 'trade-route'
      ? JSON.stringify({
        ...(payload?.mappingStats || {}),
        representation: payload?.representation,
        pipelineStats: payload?.pipelineStats,
        asOf: payload?.asOf,
      })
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
          wordCloud: payload?.wordCloud || null,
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
      if (layerId !== 'news-event' && remote?.provider && !['mysql', 'local-snapshot', 'official-reference'].includes(remote.provider)) {
        throw new Error('地图接口返回了未支持的数据源')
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

  async function update(filters = {}, { skipLayerIds = [] } = {}) {
    currentFilters = { ...currentFilters, ...filters }
    const token = ++updateToken
    const skipped = new Set(Array.isArray(skipLayerIds) ? skipLayerIds : [])
    const layerIds = MAP_LAYER_CATALOG
      .filter(layer => layer.id !== 'base')
      .filter(layer => isLayerAvailableInMode(layer.id))
      // Time-independent layers keep their accepted snapshot when the
      // dashboard year changes. If a skipped layer has not loaded yet, keep
      // its first request so a racing initial refresh cannot leave it empty.
      .filter(layer => !skipped.has(layer.id) || !loadedLayers.has(layer.id))
      // Hidden layers are intentionally not fetched, except for information
      // layers in 2D. The news centre is a resident page surface: its data
      // must stay current even when the user hides only the Cesium markers.
      .filter(layer => visibility.get(layer.id) !== false || (currentMode === '2d' && layer.role === 'information'))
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
    flowTrailPrimitive.setMode(normalized)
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
    if (layerId === 'trade-route') flowTrailPrimitive.setVisible(isLayerVisible(layerId))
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
    flowTrailPrimitive.setVisible(isLayerVisible('trade-route'))
    if (worldDataSource) worldDataSource.show = isLayerVisible('base')
    if (provinceDataSource) provinceDataSource.show = isLayerVisible('base')
    notifyStats()

    const token = ++updateToken
    const layerIdsToLoad = MAP_LAYER_CATALOG
      .filter(layer => layer.id !== 'base')
      // The information centre is independent from marker visibility. Keep
      // loading its snapshot in 2D so switching off the news points cannot
      // blank or freeze the resident centre.
      .filter(layer => (requested.has(layer.id) || (currentMode === '2d' && layer.role === 'information')) && isLayerAvailableInMode(layer.id))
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
        if (layerId === 'trade-route') {
          flowTrailPrimitive.setRoutes([])
          flowTrailPrimitive.setVisible(false)
        }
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

  function setHighlightedRoute(routeId) {
    const normalized = routeId === null || routeId === undefined || routeId === '' ? null : String(routeId)
    if (highlightedRouteId === normalized) return highlightedRouteId
    highlightedRouteId = normalized
    viewer.scene.requestRender?.()
    return highlightedRouteId
  }

  function destroy() {
    updateToken += 1
    viewer.clock.onTick.removeEventListener(requestPointAnimationFrame)
    flowTrailPrimitive.destroy()
    dataSources.forEach(dataSource => viewer.dataSources.remove(dataSource, true))
    if (worldDataSource) viewer.dataSources.remove(worldDataSource, true)
    if (provinceDataSource) viewer.dataSources.remove(provinceDataSource, true)
    dataSources.clear()
    renderedLayerKeys.clear()
    layerSnapshots.clear()
    worldDataSource = null
    provinceDataSource = null
  }

  viewer.clock.onTick.addEventListener(requestPointAnimationFrame)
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
    setHighlightedRoute,
    destroy,
  }
}
