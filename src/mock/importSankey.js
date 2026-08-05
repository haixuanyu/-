/**
 * 中国关键物资进口结构 — 桑基图
 * 基于 2025 年全年进口数据
 * 原油: ~$2960亿 (11.5% of total imports), 铁矿石: ~$1250亿, 大豆: ~$580亿
 * 2025 年进口总量: $2.58万亿
 * 2026 H1 进口同比 +26.6%
 * 数值单位: 亿美元 (估算, 反映相对比例)
 */

export const sankeyData = {
  nodes: [
    // 来源国
    { name: '澳大利亚', depth: 0 },
    { name: '巴西', depth: 0 },
    { name: '俄罗斯', depth: 0 },
    { name: '沙特', depth: 0 },
    { name: '美国', depth: 0 },
    { name: '印尼', depth: 0 },
    { name: '智利', depth: 0 },
    { name: '马来西亚', depth: 0 },
    { name: '伊拉克', depth: 0 },
    // 品类
    { name: '铁矿石', depth: 1 },
    { name: '原油', depth: 1 },
    { name: '大豆', depth: 1 },
    { name: '天然气', depth: 1 },
    { name: '铜矿石', depth: 1 },
    { name: '煤炭', depth: 1 },
    { name: '棕榈油', depth: 1 },
    // 用途
    { name: '钢铁冶炼', depth: 2 },
    { name: '能源化工', depth: 2 },
    { name: '食品加工', depth: 2 },
    { name: '电力供应', depth: 2 },
    { name: '电子制造', depth: 2 },
    { name: '交通运输', depth: 2 },
  ],
  links: [
    // 澳大利亚 → 铁矿石(主导, ~75%份额)、煤炭
    { source: '澳大利亚', target: '铁矿石', value: 750 },
    { source: '澳大利亚', target: '煤炭', value: 110 },
    // 巴西 → 铁矿石(~19%份额)、大豆
    { source: '巴西', target: '铁矿石', value: 240 },
    { source: '巴西', target: '大豆', value: 220 },
    // 俄罗斯 → 原油(~11%)、天然气、煤炭
    { source: '俄罗斯', target: '原油', value: 320 },
    { source: '俄罗斯', target: '天然气', value: 100 },
    { source: '俄罗斯', target: '煤炭', value: 90 },
    // 沙特 → 原油(~16%)
    { source: '沙特', target: '原油', value: 470 },
    // 伊拉克 → 原油(~11%)
    { source: '伊拉克', target: '原油', value: 320 },
    // 美国 → 大豆、天然气(LNG)
    { source: '美国', target: '大豆', value: 120 },
    { source: '美国', target: '天然气', value: 55 },
    // 印尼 → 煤炭、棕榈油
    { source: '印尼', target: '煤炭', value: 150 },
    { source: '印尼', target: '棕榈油', value: 55 },
    // 智利 → 铜矿石(~35%份额)
    { source: '智利', target: '铜矿石', value: 120 },
    // 马来西亚 → 棕榈油
    { source: '马来西亚', target: '棕榈油', value: 75 },
    // 品类 → 用途
    { source: '铁矿石', target: '钢铁冶炼', value: 970 },
    { source: '铁矿石', target: '交通运输', value: 20 },
    { source: '原油', target: '能源化工', value: 780 },
    { source: '原油', target: '交通运输', value: 330 },
    { source: '大豆', target: '食品加工', value: 280 },
    { source: '大豆', target: '能源化工', value: 60 },
    { source: '天然气', target: '能源化工', value: 80 },
    { source: '天然气', target: '电力供应', value: 55 },
    { source: '天然气', target: '食品加工', value: 20 },
    { source: '铜矿石', target: '电子制造', value: 85 },
    { source: '铜矿石', target: '交通运输', value: 22 },
    { source: '铜矿石', target: '钢铁冶炼', value: 13 },
    { source: '煤炭', target: '电力供应', value: 210 },
    { source: '煤炭', target: '钢铁冶炼', value: 110 },
    { source: '煤炭', target: '能源化工', value: 30 },
    { source: '棕榈油', target: '食品加工', value: 105 },
    { source: '棕榈油', target: '能源化工', value: 25 },
  ],
}
