export const TOPO_URL = 'https://cdn.jsdelivr.net/npm/world-atlas@2/countries-110m.json'

export const DISASTER_COLORS = {
  '地震': '#ff5252',
  '洪水': '#448aff',
  '台风': '#ffab40',
  '滑坡': '#e040fb',
  '泥石流': '#795548',
  '洪涝': '#448aff',
}

export const FLY_TARGETS = [
  { name: '北京', lon: 116.4, lat: 39.9 },
  { name: '上海', lon: 121.5, lat: 31.2 },
  { name: '广州', lon: 113.3, lat: 23.1 },
  { name: '成都', lon: 104.1, lat: 30.6 },
  { name: '乌鲁木齐', lon: 87.6, lat: 43.8 },
]

export const FLY_ORIGINS = [
  { name: '纽约', lon: -74.0, lat: 40.7 },
  { name: '伦敦', lon: -0.1, lat: 51.5 },
  { name: '悉尼', lon: 151.2, lat: -33.9 },
  { name: '莫斯科', lon: 37.6, lat: 55.8 },
  { name: '迪拜', lon: 55.3, lat: 25.3 },
  { name: '圣保罗', lon: -46.6, lat: -23.5 },
  { name: '东京', lon: 139.7, lat: 35.7 },
  { name: '新加坡', lon: 103.8, lat: 1.4 },
]

export function buildFlyLines() {
  return FLY_ORIGINS.map((o, i) => ({
    from: { lon: o.lon, lat: o.lat },
    to: { lon: FLY_TARGETS[i % FLY_TARGETS.length].lon, lat: FLY_TARGETS[i % FLY_TARGETS.length].lat },
  }))
}

export function disasterTooltipHTML(d) {
  return `<div style="font-weight:700;color:#ff5252;margin-bottom:4px">${d.name}</div>
    <table style="font-size:11px;line-height:1.8">
      <tr><td style="color:#90a4ae;padding-right:8px">类型</td><td style="color:#ffab40">${d.type}</td></tr>
      <tr><td style="color:#90a4ae">等级</td><td style="color:#ff5252">${d.level}</td></tr>
      <tr><td style="color:#90a4ae">时间</td><td style="color:#e0f0ff">${d.time}</td></tr>
      <tr><td style="color:#90a4ae">震级/量级</td><td>${d.value[2]}级</td></tr>
    </table>`
}

export function supplyTooltipHTML(d) {
  return `<div style="font-weight:700;color:#00e676;margin-bottom:4px">${d.name}</div>
    <table style="font-size:11px;line-height:1.8">
      <tr><td style="color:#90a4ae;padding-right:8px">类别</td><td style="color:#00e5ff">${d.category}</td></tr>
      <tr><td style="color:#90a4ae">库存状态</td><td style="color:#69f0ae">${d.status}</td></tr>
      <tr><td style="color:#90a4ae">库存量</td><td style="color:#e0f0ff">${d.value[2]}吨</td></tr>
    </table>`
}
