/**
 * 综合仪表盘数据 — 基于 2025-2026 真实灾情统计
 * 2025 全年: 6703万人次受灾, 763人死亡失踪, 直接经济损失2416亿元
 * 2026 H1: 1727.6万人次受灾, 155人死亡失踪, 直接经济损失421.4亿元
 * 洪涝和地质灾害占死亡失踪74%、经济损失69%
 */

export const gaugeMetrics = [
  { name: '物资覆盖率', value: 85.3, min: 0, max: 100, unit: '%', color: '#00e676' },
  { name: '响应时效', value: 3.8, min: 0, max: 24, unit: 'h', color: '#ffab40', inverse: true },
  { name: '库存储备率', value: 75.6, min: 0, max: 100, unit: '%', color: '#448aff' },
  { name: '运输完成率', value: 95.2, min: 0, max: 100, unit: '%', color: '#00e5ff' },
]

export const statCards = [
  { label: '年度灾害事件', value: '314', trend: '较上年+12%', trendUp: true },
  { label: '活跃物资调拨', value: 156, trend: '+18', trendUp: true },
  { label: '在途运输批次', value: 92, trend: '-5', trendUp: false },
  { label: '年度经济损失(亿)', value: '2,416', trend: '+31.2%', trendUp: true },
  { label: '预警信息', value: 11, trend: '+3', trendUp: true },
  { label: '受灾人口(万)', value: '6,703', trend: '+8.7%', trendUp: true },
]

export const barData = {
  categories: ['帐篷', '食品', '饮用水', '医疗', '棉被', '发电机', '救生衣', '冲锋舟'],
  stock: [15800, 11200, 19200, 5600, 12400, 2800, 7200, 520],
  allocated: [10200, 8500, 13800, 3900, 7200, 1600, 4600, 280],
}
