import { reactive } from 'vue'

export const SLOT_KEYS = [
  { key: 'leftTop', label: '左上' },
  { key: 'leftMiddle', label: '左中' },
  { key: 'leftBottom', label: '左下' },
  { key: 'rightTop', label: '右上' },
  { key: 'rightMiddle', label: '右中' },
  { key: 'rightBottom', label: '右下' },
]

export const CHART_REGISTRY = [
  { id: 'C01', title: '价格趋势', question: '最近怎么涨跌？', form: '折线 + MA', category: '价格分析', tone: 'cyan', requiredMetrics: ['price'], description: '按时间观察所选物资价格水平、趋势与短期均线，适合识别持续上涨、回落和趋势拐点。', methodology: '数据日期与价格值来自价格观测记录；MA 为同一序列的滚动均值。' },
  { id: 'C02', title: '全品类同比排名', question: '哪些品类同比变化最大？', form: '零基线棒棒糖排名', category: '价格分析', tone: 'orange', requiredMetrics: ['price'], description: '将各物资的同比价格变化放在同一零基线上比较，快速定位涨跌幅最大的品类。', methodology: '以各物资价格序列按相同时间口径计算同比变化，跨品类结果需要读取全部物资价格记录。' },
  { id: 'C04', title: '价格异常 Z 值', question: '当前商品是否偏离正常区间？', form: '异常 Z 值折线', category: '风险监测', tone: 'red', requiredMetrics: ['price'], description: '观察所选商品价格相对历史基线的偏离程度，快速识别持续上涨、下跌或异常波动。', methodology: 'Z 值由所选商品价格相对前 24 个月（排除当期）的滚动均值和标准差计算，|Z|≥2 标记为异常。' },
  { id: 'C05', title: '进出口镜像趋势', question: '进口与出口规模如何变化？', form: '镜像面积图', category: '贸易分析', tone: 'green', requiredMetrics: ['imports', 'exports'], description: '将进口和出口规模按相反方向排列，直观看到贸易规模、方向和阶段性变化。', methodology: '进口与出口记录按数据日期聚合；正负方向只用于视觉区分，不代表数值为负。' },
  { id: 'C06', title: '供需平衡与库存水位', question: '当前供需是否平衡、库存处于何位？', form: '子弹图 + 库存水位仪', category: '供需分析', tone: 'cyan', requiredMetrics: ['supply', 'demand', 'inventory'], description: '对照供给、需求和库存水位，判断供给盈余/短缺以及库存相对历史区间的位置。', methodology: '供给、需求和库存均来自对应指标记录；平衡量按供给−需求计算，正值为供给盈余、负值为供给短缺。' },
  { id: 'C07', title: '贸易来源 / 目的排名', question: '主要从哪里进口、出口到哪里？', form: '棒棒糖排名 + 页签', category: '贸易分析', tone: 'purple', requiredMetrics: ['trade_flow'], description: '按伙伴地区对进口来源和出口目的地排序，识别主要贸易伙伴及其规模。', methodology: '贸易流记录中的伙伴地区、方向和数值按数据日期汇总，进口与出口可分别查看。' },
  { id: 'C09', title: '市场 / 用途结构', question: '市场与用途构成如何？', form: '矩形树图', category: '结构分析', tone: 'orange', requiredMetrics: ['trade_flow', 'usage'], description: '用面积表示市场、贸易方向或用途的构成，帮助理解总量由哪些部分组成。', methodology: '结构份额由贸易流和用途记录的同口径数值计算；缺少某一结构来源时显示可用分支。' },
  { id: 'C10', title: '贸易—价格气泡联动', question: '贸易变化与价格变化是否相关？', form: '四象限气泡散点 + r / lag', category: '贸易分析', tone: 'cyan', requiredMetrics: ['price', 'imports', 'exports'], description: '把贸易变化与价格变化放入同一坐标系，呈现联动方向、强度和可能的时间滞后。', methodology: '价格、进口和出口按共同时间粒度对齐，相关系数和最佳滞后由对齐后的序列计算。' },
  { id: 'C11', title: '产品风险画像', question: '当前风险体现在哪里？', form: '雷达图', category: '风险决策', tone: 'red', requiredMetrics: ['price', 'inventory', 'imports'], description: '从价格、库存和进口依赖等维度形成产品风险画像，便于快速比较风险来源。', methodology: '各维度由底层指标标准化后合成为画像分值；原始记录可在下方明细中追溯。' },
  { id: 'C12', title: '自建复合价格指数', question: '指数如何变化、由谁贡献？', form: '指数折线 + 贡献瀑布', category: '综合分析', tone: 'purple', requiredMetrics: ['price'], description: '把多物资价格标准化并合成为复合指数，同时拆解各物资对指数变化的贡献。', methodology: '指数使用全品类价格记录按固定构造计算；贡献值与指数变化采用同一批底层观测。' },
  { id: 'C13', title: '贸易流向', question: '物资从哪里来、流向哪里？', form: '三层桑基图', category: '贸易分析', tone: 'cyan', requiredMetrics: ['trade_flow'], description: '用来源—物资—去向的流向结构展示贸易链路和主要流量节点。', methodology: '节点与连线来自贸易流记录的来源、物资、目的地和数值字段。' },
  { id: 'C14', title: '全品类偏离度', question: '哪些品类已越过异常阈值？', form: '最新偏离度点图 + 布林带下钻', category: '风险决策', tone: 'red', requiredMetrics: ['price', 'inventory', 'imports', 'supply', 'demand'], description: '比较各物资最新价格相对历史区间的偏离程度，定位已经越过异常阈值的品类。', methodology: '偏离度由价格序列相对滚动均值和波动区间计算；供需、库存和进口记录用于风险上下文。' },
  { id: 'C15', title: '能源—食品联动与时滞', question: '能源与食品价格如何联动？', form: '标准化双折线 + 波动区间', category: '风险决策', tone: 'orange', requiredMetrics: ['price'], description: '对照能源与食品价格的标准化走势，观察传导方向、同步性和滞后关系。', methodology: '能源与食品价格按同一时间轴标准化，相关性与时滞由配对序列计算。' },
  { id: 'C16', title: '代表性网格气象—价格监测', question: '代表性网格的气象异常与价格如何同步变化？', form: '正负气象柱 + 价格折线', category: '风险决策', tone: 'cyan', requiredMetrics: ['price', 'weather_temperature', 'weather_precipitation'], description: '将两个作物代表性网格点的温度、降水异常与价格放在同一时间轴，不代表完整产区，也不作因果判断。', methodology: 'NASA POWER 气象再分析与农产品价格按共同日期对齐，异常值使用固定气候基准计算。' },
  { id: 'C17', title: '环比异常热力日历', question: '异常集中发生在哪些月份？', form: '月度热力矩阵', category: '风险决策', tone: 'red', requiredMetrics: ['price'], description: '按月份和物资铺开环比异常强度，识别异常在时间和品类上的集中区域。', methodology: '环比变化由相邻价格观测计算，热力值保留对应月份和物资的底层价格记录。' },
  { id: 'C18', title: '供应链压力仪表盘', question: '供需与库存压力处于什么等级？', form: '综合 / 供需 / 库存仪表盘', category: '风险决策', tone: 'orange', requiredMetrics: ['supply', 'demand', 'inventory'], description: '综合供需缺口和库存水位，给出供应链压力的组成与等级提示。', methodology: '压力分项由供给、需求和库存的历史位置计算，综合等级仅作描述性提示。' },
]

export const LAYOUT_TEMPLATES = {
  overview: {
    label: '综合监测',
    description: '价格、变化、异常、供需与综合风险全景',
    selectedCharts: ['C01', 'C02', 'C04', 'C06', 'C12', 'C18'],
    slots: { leftTop: 'C01', leftMiddle: 'C04', leftBottom: 'C12', rightTop: 'C02', rightMiddle: 'C06', rightBottom: 'C18' },
  },
  trade: {
    label: '贸易分析',
    description: '聚焦进出口、贸易流向、结构与联动',
    selectedCharts: ['C05', 'C06', 'C13', 'C07', 'C09', 'C10'],
    slots: { leftTop: 'C05', leftMiddle: 'C13', leftBottom: 'C09', rightTop: 'C06', rightMiddle: 'C07', rightBottom: 'C10' },
  },
  decision: {
    label: '风险决策',
    description: '聚焦偏离、传导、气象、异常与压力',
    selectedCharts: ['C14', 'C15', 'C16', 'C17', 'C18', 'C04'],
    slots: { leftTop: 'C14', leftMiddle: 'C16', leftBottom: 'C18', rightTop: 'C15', rightMiddle: 'C17', rightBottom: 'C04' },
  },
}

const DEFAULT_CONFIG = {
  template: 'overview',
  selectedCharts: [...LAYOUT_TEMPLATES.overview.selectedCharts],
  slots: {
    leftTop: 'C01',
    leftMiddle: 'C04',
    leftBottom: 'C12',
    rightTop: 'C02',
    rightMiddle: 'C06',
    rightBottom: 'C18',
  },
}

const STORAGE_KEY = 'wuziditu-dashboard-layout-v1'
const CHART_ID_MIGRATIONS = Object.freeze({ C19: 'C11' })

function migrateChartId(id) {
  return CHART_ID_MIGRATIONS[id] || id
}

function copyConfig(config) {
  return {
    template: config.template,
    selectedCharts: [...config.selectedCharts],
    slots: Object.fromEntries(SLOT_KEYS.map(({ key }) => [key, config.slots[key]])),
  }
}

function compatibleChartIds(ids) {
  const result = []
  const usedGroups = new Set()
  ids.forEach((id) => {
    if (result.includes(id)) return
    const chart = CHART_REGISTRY.find(item => item.id === id)
    if (!chart || (chart.exclusiveGroup && usedGroups.has(chart.exclusiveGroup))) return
    result.push(id)
    if (chart.exclusiveGroup) usedGroups.add(chart.exclusiveGroup)
  })
  return result
}

function normalizeConfig(candidate) {
  const validIds = new Set(CHART_REGISTRY.map(item => item.id))
  const selected = Array.isArray(candidate?.selectedCharts)
    ? candidate.selectedCharts.map(migrateChartId).filter(id => validIds.has(id)).slice(0, 6)
    : []
  const uniqueSelected = compatibleChartIds(selected)
  const slotValues = SLOT_KEYS.map(({ key }) => migrateChartId(candidate?.slots?.[key])).filter(id => validIds.has(id))
  const slotSelected = [...new Set(slotValues)].filter(id => uniqueSelected.includes(id))
  const mergedSelected = [...slotSelected, ...uniqueSelected.filter(id => !slotSelected.includes(id))].slice(0, 6)
  const slots = {}
  SLOT_KEYS.forEach(({ key }) => { slots[key] = null })
  slotSelected.forEach((id, index) => { slots[SLOT_KEYS[index].key] = id })
  mergedSelected.forEach((id) => {
    if (!Object.values(slots).includes(id)) {
      const emptyKey = SLOT_KEYS.find(({ key }) => !slots[key])?.key
      if (emptyKey) slots[emptyKey] = id
    }
  })
  while (mergedSelected.length < 6) {
    const usedGroups = new Set(
      mergedSelected
        .map(id => CHART_REGISTRY.find(item => item.id === id)?.exclusiveGroup)
        .filter(Boolean),
    )
    const next = CHART_REGISTRY.find(item => (
      !mergedSelected.includes(item.id)
      && (!item.exclusiveGroup || !usedGroups.has(item.exclusiveGroup))
    ))?.id
    if (!next) break
    mergedSelected.push(next)
    const emptyKey = SLOT_KEYS.find(({ key }) => !slots[key])?.key
    if (emptyKey) slots[emptyKey] = next
  }
  return {
    template: LAYOUT_TEMPLATES[candidate?.template] || candidate?.template === 'custom' ? candidate.template : 'overview',
    selectedCharts: mergedSelected,
    slots,
  }
}

function loadConfig() {
  if (typeof localStorage === 'undefined') return normalizeConfig(DEFAULT_CONFIG)
  try {
    const stored = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null')
    return normalizeConfig(stored || DEFAULT_CONFIG)
  } catch {
    return normalizeConfig(DEFAULT_CONFIG)
  }
}

const layout = reactive(loadConfig())

function persist() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(copyConfig(layout)))
  } catch {
    // Local storage is optional; the current session remains usable.
  }
}

export function useDashboardLayout() {
  function applyConfig(config) {
    const next = normalizeConfig(config)
    layout.template = next.template
    layout.selectedCharts = next.selectedCharts
    Object.assign(layout.slots, next.slots)
    persist()
  }

  function resetConfig() {
    applyConfig(DEFAULT_CONFIG)
  }

  return {
    layout,
    chartRegistry: CHART_REGISTRY,
    slotKeys: SLOT_KEYS,
    templates: LAYOUT_TEMPLATES,
    applyConfig,
    resetConfig,
  }
}
