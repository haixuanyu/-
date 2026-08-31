import { feature } from 'topojson-client'
import worldTopology from 'world-atlas/countries-110m.json'

let worldMapPromise
let worldGeoJsonPromise
let chinaProvinceGeoJsonPromise

// Kept as a small compatibility helper for older callers. The current map
// renderer owns its Cesium registration and only needs the bundled GeoJSON.
export function loadWorldMap() {
  if (!worldMapPromise) {
    worldMapPromise = Promise.resolve(feature(worldTopology, worldTopology.objects.countries))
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
    worldGeoJsonPromise = Promise.resolve(feature(worldTopology, worldTopology.objects.countries))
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
