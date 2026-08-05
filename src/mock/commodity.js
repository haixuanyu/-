/**
 * 大宗商品联动网络 — 反映 2026 年 7 月市场关键价格水平
 * 铜: ~105,000 元/吨 (SHFE), 铁矿石: ~740 元/吨, 碳酸锂: ~147,000 元/吨
 * WTI: ~$79, 天然气 HH: ~$3.40, 动力煤: ~835 元/吨
 * value 字段为综合重要性/影响力指数 (0-100)
 */

export const commodityNodes = [
  // 能源类
  { name: '原油', category: 0, symbolSize: 62, value: 85.2 },
  { name: '天然气', category: 0, symbolSize: 46, value: 62.8 },
  { name: '煤炭', category: 0, symbolSize: 44, value: 60.5 },
  { name: '成品油', category: 0, symbolSize: 36, value: 46.3 },
  // 金属类
  { name: '铁矿石', category: 1, symbolSize: 50, value: 68.7 },
  { name: '铜', category: 1, symbolSize: 48, value: 65.4 },
  { name: '铝', category: 1, symbolSize: 38, value: 50.1 },
  { name: '镍', category: 1, symbolSize: 30, value: 37.2 },
  { name: '锂', category: 1, symbolSize: 34, value: 44.8 },
  { name: '稀土', category: 1, symbolSize: 28, value: 36.5 },
  // 农产品类
  { name: '大豆', category: 2, symbolSize: 48, value: 64.9 },
  { name: '玉米', category: 2, symbolSize: 42, value: 57.8 },
  { name: '小麦', category: 2, symbolSize: 36, value: 49.2 },
  { name: '棕榈油', category: 2, symbolSize: 30, value: 40.1 },
  { name: '天然橡胶', category: 2, symbolSize: 26, value: 35.8 },
  // 化工类
  { name: '乙烯', category: 3, symbolSize: 22, value: 30.5 },
  { name: 'PX', category: 3, symbolSize: 20, value: 27.8 },
  { name: '甲醇', category: 3, symbolSize: 18, value: 24.2 },
]

export const commodityLinks = [
  // 原油关联
  { source: '原油', target: '成品油', value: 0.86 },
  { source: '原油', target: '乙烯', value: 0.63 },
  { source: '原油', target: 'PX', value: 0.56 },
  { source: '原油', target: '天然气', value: 0.50 },
  // 天然气关联
  { source: '天然气', target: '甲醇', value: 0.72 },
  { source: '天然气', target: '乙烯', value: 0.39 },
  { source: '天然气', target: '煤炭', value: 0.36 },
  // 煤炭关联
  { source: '煤炭', target: '铁矿石', value: 0.54 },
  { source: '煤炭', target: '铝', value: 0.45 },
  { source: '煤炭', target: '甲醇', value: 0.42 },
  // 铁矿石关联
  { source: '铁矿石', target: '铜', value: 0.39 },
  { source: '铁矿石', target: '镍', value: 0.34 },
  // 铜镍关联
  { source: '铜', target: '铝', value: 0.59 },
  { source: '铜', target: '镍', value: 0.47 },
  { source: '镍', target: '锂', value: 0.54 },
  { source: '锂', target: '稀土', value: 0.37 },
  // 农产品关联
  { source: '大豆', target: '玉米', value: 0.67 },
  { source: '大豆', target: '棕榈油', value: 0.44 },
  { source: '玉米', target: '小麦', value: 0.74 },
  { source: '小麦', target: '天然橡胶', value: 0.26 },
  { source: '棕榈油', target: '天然橡胶', value: 0.39 },
  // 跨类关联
  { source: '原油', target: '大豆', value: 0.24 },
  { source: '铜', target: '锂', value: 0.43 },
  { source: '煤炭', target: '小麦', value: 0.19 },
  // 2026 新增关联
  { source: '锂', target: '铝', value: 0.28 },
  { source: '天然气', target: '铜', value: 0.21 },
]

export const commodityCategories = [
  { name: '能源', itemStyle: { color: '#ff6e40' } },
  { name: '金属', itemStyle: { color: '#40c4ff' } },
  { name: '农产品', itemStyle: { color: '#69f0ae' } },
  { name: '化工', itemStyle: { color: '#e040fb' } },
]
