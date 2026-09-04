import { feature } from 'topojson-client'
import worldTopology from 'world-atlas/countries-110m.json'
import { findWorldCountryFeatureAt, normalizeWorldCountryCode } from './worldGeometry.js'

let worldMapPromise
let worldGeoJsonPromise
let chinaProvinceGeoJsonPromise

function enrichWorldGeoJSON(geoJson) {
  if (!geoJson || !Array.isArray(geoJson.features)) return geoJson
  return {
    ...geoJson,
    features: geoJson.features.map((item) => {
      const countryCode = normalizeWorldCountryCode(item?.properties?.countryCode ?? item?.id ?? '')
      return {
        ...item,
        properties: {
          ...(item?.properties || {}),
          ...(countryCode ? { countryCode } : {}),
        },
      }
    }),
  }
}

/**
 * Resolve a screen-picked WGS84 coordinate to the bundled world-atlas
 * country. Cesium's transparent polygon pick pass is not consistent across
 * renderers, so MapChart uses this as a deterministic fallback for interior
 * clicks while keeping regular entity picking for nodes and routes.
 */
export function findWorldCountryAt(geoJson, longitude, latitude) {
  return findWorldCountryFeatureAt(geoJson, longitude, latitude)
}

// Kept as a small compatibility helper for older callers. The current map
// renderer owns its Cesium registration and only needs the bundled GeoJSON.
export function loadWorldMap() {
  if (!worldMapPromise) {
    worldMapPromise = Promise.resolve(enrichWorldGeoJSON(feature(worldTopology, worldTopology.objects.countries)))
      .catch((error) => {
        worldMapPromise = null
        throw error
      })
  }
  return worldMapPromise
}

export function loadWorldGeoJSON() {
  if (!worldGeoJsonPromise) {
    // Keep the world boundary inside the frontend bundle. The previous CDN
    // request made the whole boundary layer disappear on offline networks.
    worldGeoJsonPromise = Promise.resolve(enrichWorldGeoJSON(feature(worldTopology, worldTopology.objects.countries)))
      .catch((error) => {
        worldGeoJsonPromise = null
        throw error
      })
  }
  return worldGeoJsonPromise
}

export function loadChinaProvinceGeoJSON() {
  if (!chinaProvinceGeoJsonPromise) {
    chinaProvinceGeoJsonPromise = fetch('/geojson/100000.json')
      .then(async (response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        return response.json()
      })
      .catch((error) => {
        chinaProvinceGeoJsonPromise = null
        throw error
      })
  }
  return chinaProvinceGeoJsonPromise
}
