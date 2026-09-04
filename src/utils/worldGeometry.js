function unwrapLongitude(value, reference) {
  let longitude = Number(value)
  while (longitude - reference > 180) longitude -= 360
  while (longitude - reference < -180) longitude += 360
  return longitude
}

function pointOnSegment(longitude, latitude, start, end) {
  const startLongitude = Number(start?.[0])
  const endLongitude = Number(end?.[0])
  const startLatitude = Number(start?.[1])
  const endLatitude = Number(end?.[1])
  if (![startLongitude, endLongitude, startLatitude, endLatitude].every(Number.isFinite)) return false
  const cross = (longitude - startLongitude) * (endLatitude - startLatitude)
    - (latitude - startLatitude) * (endLongitude - startLongitude)
  if (Math.abs(cross) > 1e-8) return false
  return longitude >= Math.min(startLongitude, endLongitude) - 1e-8
    && longitude <= Math.max(startLongitude, endLongitude) + 1e-8
    && latitude >= Math.min(startLatitude, endLatitude) - 1e-8
    && latitude <= Math.max(startLatitude, endLatitude) + 1e-8
}

function unwrapRing(ring) {
  const points = []
  let previousLongitude = null
  for (const point of ring || []) {
    const longitude = Number(point?.[0])
    const latitude = Number(point?.[1])
    if (![longitude, latitude].every(Number.isFinite)) {
      points.push(null)
      continue
    }
    const continuousLongitude = previousLongitude === null
      ? longitude
      : unwrapLongitude(longitude, previousLongitude)
    points.push([continuousLongitude, latitude])
    previousLongitude = continuousLongitude
  }
  return points
}

function pointInRing(longitude, latitude, ring) {
  if (!Array.isArray(ring) || ring.length < 3) return false
  const points = unwrapRing(ring)
  const firstPoint = points.find(Boolean)
  if (!firstPoint) return false
  // Use the same longitude copy as the ring's first vertex. Unwrapping each
  // vertex independently relative to the query creates artificial long edges
  // and can make Xinjiang, India, or Mongolia fall inside North America.
  const pointLongitude = unwrapLongitude(longitude, firstPoint[0])
  let inside = false
  for (let index = 0, previousIndex = points.length - 1; index < points.length; previousIndex = index++) {
    const current = points[index]
    const previous = points[previousIndex]
    if (!current || !previous) continue
    if (pointOnSegment(pointLongitude, latitude, previous, current)) return true
    const currentLatitude = current[1]
    const previousLatitude = previous[1]
    const crossesLatitude = (currentLatitude > latitude) !== (previousLatitude > latitude)
    if (crossesLatitude) {
      const crossingLongitude = previous[0]
        + ((latitude - previousLatitude) * (current[0] - previous[0]))
          / (currentLatitude - previousLatitude)
      if (pointLongitude < crossingLongitude) inside = !inside
    }
  }
  return inside
}

function geometryContainsCoordinate(geometry, longitude, latitude) {
  if (!geometry) return false
  if (geometry.type === 'Polygon') {
    const rings = Array.isArray(geometry.coordinates) ? geometry.coordinates : []
    return pointInRing(longitude, latitude, rings[0])
      && !rings.slice(1).some(ring => pointInRing(longitude, latitude, ring))
  }
  if (geometry.type === 'MultiPolygon') {
    return (Array.isArray(geometry.coordinates) ? geometry.coordinates : [])
      .some(polygon => geometryContainsCoordinate({ type: 'Polygon', coordinates: polygon }, longitude, latitude))
  }
  if (geometry.type === 'GeometryCollection') {
    return (Array.isArray(geometry.geometries) ? geometry.geometries : [])
      .some(item => geometryContainsCoordinate(item, longitude, latitude))
  }
  return false
}

export function normalizeWorldCountryCode(value) {
  const raw = String(value ?? '').trim()
  return /^\d+$/.test(raw) ? raw.padStart(3, '0') : raw
}

export function findWorldCountryFeatureAt(geoJson, longitude, latitude) {
  const lon = Number(longitude)
  const lat = Number(latitude)
  if (!Number.isFinite(lon) || !Number.isFinite(lat) || lat < -90 || lat > 90) return null
  const features = Array.isArray(geoJson?.features) ? geoJson.features : []
  for (const item of features) {
    if (!geometryContainsCoordinate(item?.geometry, lon, lat)) continue
    const countryCode = normalizeWorldCountryCode(item?.properties?.countryCode ?? item?.id ?? '')
    const atlasName = String(item?.properties?.name ?? item?.properties?.NAME ?? '').trim()
    if (!countryCode && !atlasName) continue
    return { countryCode, atlasName, feature: item }
  }
  return null
}
