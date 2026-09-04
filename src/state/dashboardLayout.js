import { reactive } from 'vue'

export const SLOT_KEYS = [
  { key: 'leftTop', label: '左上' },
  { key: 'leftMiddle', label: '左中' },
  { key: 'leftBottom', label: '左下' },
  { key: 'rightTop', label: '右上' },
  { key: 'rightMiddle', label: '右中' },
  { key: 'rightBottom', label: '右下' },
]

// The detail page shows the source contract even before the all-history
// records request finishes.  Runtime source metadata still wins when it is
// available, so this catalog is a compact explanation rather than a second
// copy of the database provenance.
const SOURCE_CATALOG = Object.freeze({
  world_bank: { id: 'world_bank', label: '世界银行 Pink Sheet', url: 'https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/world-bank-commodities-price-data-the-pink-sheet' },
  eia: { id: 'eia', label: '美国能源信息署 EIA', url: 'https://www.eia.gov/opendata/documentation.php' },
  jodi: { id: 'jodi', label: 'JODI Oil/Gas World Database', url: 'https://www.jodidata.org/' },
  usda_psd: { id: 'usda_psd', label: '美国农业部 USDA PSD', url: 'https://stgapps.fas.usda.gov/opendatawebv2/' },
  usda_ers: { id: 'usda_ers', label: '美国农业部 USDA ERS 年鉴', url: 'https://www.ers.usda.gov/data-products/feed-grains-database/feed-grains-yearbook-tables' },
  usgs_mcs: { id: 'usgs_mcs', label: '美国地质调查局 USGS MCS / DS140', url: 'https://www.usgs.gov/media/files/iron-ore-historical-statistics-data-series-140' },
  comtrade: { id: 'comtrade', label: '联合国 UN Comtrade', url: 'https://comtradeapi.un.org/data/v1/get/C/M/HS' },
  customs_cn: { id: 'customs_cn', label: '中国海关总署', url: 'https://english.customs.gov.cn/' },
  nasa_power: { id: 'nasa_power', label: 'NASA POWER', url: 'https://power.larc.nasa.gov/docs/services/api/temporal/daily/' },
})

function sourceGuide(...items) {
  return items.map(([id, role]) => ({ ...SOURCE_CATALOG[id], role })).filter(item => item.id)
}

export const CHART_REGISTRY = [
  {
    id: 'C01', title: '价格趋势', question: '最近怎么涨跌？', form: '折线 + MA', category: '价格分析', tone: 'cyan', requiredMetrics: ['price'],
    description: '看所选物资价格的水平、方向和短期趋势，识别上涨、回落与拐点。',
    calculation: '按日期读取价格；MA(5)=最近 5 期价格算术平均。',
    methodology: '数据日期与价格值来自价格观测记录；MA 为同一序列的滚动均值。',
    sourceGuide: sourceGuide(['world_bank', '价格（月频）'], ['eia', '天然气价格主源']),
  },
  {
    id: 'C02', title: '全品类同比排名', question: '哪些品类同比变化最大？', form: '零基线棒棒糖排名', category: '价格分析', tone: 'orange', requiredMetrics: ['price'],
    description: '把所有物资放在同一零基线上，快速找出涨跌幅最大的品类。',
    calculation: '同比=(本期价格÷上年同期价格−1)×100%；只排有完整同期值的品类。',
    methodology: '以各物资价格序列按相同时间口径计算同比变化，跨品类结果需要读取全部物资价格记录。',
    sourceGuide: sourceGuide(['world_bank', '价格（月频）'], ['eia', '天然气价格主源']),
  },
  {
    id: 'C04', title: '价格异常 Z 值', question: '当前商品是否偏离正常区间？', form: '异常 Z 值折线', category: '风险监测', tone: 'red', requiredMetrics: ['price'],
    description: '衡量当前价格偏离自身历史基线的程度，定位异常上涨或下跌。',
    calculation: 'Z=(本期−前 24 期均值)÷前 24 期样本标准差；至少 12 个样本，|Z|≥2 为异常。',
    methodology: 'Z 值由所选商品价格相对前 24 个月（排除当期）的滚动均值和标准差计算，|Z|≥2 标记为异常。',
    sourceGuide: sourceGuide(['world_bank', '价格（月频）'], ['eia', '天然气价格主源']),
  },
  {
    id: 'C05', title: '进出口镜像趋势', question: '进口与出口规模如何变化？', form: '镜像面积图', category: '贸易分析', tone: 'green', requiredMetrics: ['imports', 'exports'],
    description: '用镜像方向比较进口、出口规模和净流向，方向只服务于阅读。',
    calculation: '同日期对齐；净流量=进口−出口；出口绘图取负，不改变原始值。',
    methodology: '进口与出口记录按数据日期聚合；正负方向只用于视觉区分，不代表数值为负。',
    sourceGuide: sourceGuide(['comtrade', '贸易主源'], ['customs_cn', '中国口径补充'], ['eia', '能源流量主源'], ['jodi', '能源补充']),
  },
  {
    id: 'C06', title: '供需平衡与库存水位', question: '当前供需是否平衡、库存处于何位？', form: '子弹图 + 库存水位仪', category: '供需分析', tone: 'cyan', requiredMetrics: ['supply', 'demand', 'inventory'],
    description: '同时看供给、需求和库存，判断盈余/短缺及库存所处历史位置。',
    calculation: '供需差=供给−需求；库存不与流量相减，改用此前同频历史百分位。',
    methodology: '供给、需求和库存均来自对应指标记录；平衡量按供给−需求计算，正值为供给盈余、负值为供给短缺。',
    sourceGuide: sourceGuide(['usda_psd', '农产品全球平衡表'], ['usda_ers', '农产品美国年鉴'], ['usgs_mcs', '铁矿石年度统计'], ['eia', '能源流量主源'], ['jodi', '能源补充']),
  },
  {
    id: 'C07', title: '贸易来源 / 目的排名', question: '主要从哪里进口、出口到哪里？', form: '棒棒糖排名 + 页签', category: '贸易分析', tone: 'purple', requiredMetrics: ['trade_flow'],
    description: '按伙伴地区分别排序进口来源和出口目的地，定位主要贸易伙伴。',
    calculation: '按伙伴地区、方向和日期汇总贸易量，再按规模降序取排名。',
    methodology: '贸易流记录中的伙伴地区、方向和数值按数据日期汇总，进口与出口可分别查看。',
    sourceGuide: sourceGuide(['comtrade', '贸易主源'], ['customs_cn', '中国口径补充'], ['eia', '能源流量主源'], ['jodi', '能源补充']),
  },
  {
    id: 'C09', title: '用途结构', question: '用途构成如何？', form: '矩形树图', category: '结构分析', tone: 'orange', requiredMetrics: ['usage'],
    description: '展示用途类别的组成；贸易段和用途段各自保留原始口径，不混成一个总量。',
    calculation: '用途占比=分类量÷同口径用途总量；贸易结构按伙伴汇总，两个分段不相加。',
    methodology: '用途份额来自同一物资、时间和地域口径下的用途记录；各分类按总用途量计算占比，不与贸易方向混合比较。',
    sourceGuide: sourceGuide(['usda_psd', '农产品用途平衡表'], ['usda_ers', '农产品美国年鉴'], ['usgs_mcs', '铁矿石年度统计'], ['eia', '能源用途流量'], ['comtrade', '贸易结构']),
  },
  {
    id: 'C10', title: '贸易—价格气泡联动', question: '贸易变化与价格变化是否相关？', form: '四象限气泡散点 + r / lag', category: '贸易分析', tone: 'cyan', requiredMetrics: ['price', 'imports', 'exports'],
    description: '把贸易规模变化与价格变化放在同一坐标系，观察方向、强度和时滞。',
    calculation: '贸易规模=进口+出口；分别算环比变化，计算 Pearson/Spearman 相关及最多 3 期滞后；相关不等于因果。',
    methodology: '价格、进口和出口按共同时间粒度对齐，相关系数和最佳滞后由对齐后的序列计算。',
    sourceGuide: sourceGuide(['world_bank', '价格（月频）'], ['eia', '能源价格/流量'], ['comtrade', '贸易主源'], ['customs_cn', '中国口径补充'], ['jodi', '能源补充']),
  },
  {
    id: 'C11', title: '产品风险画像', question: '当前风险体现在哪里？', form: '雷达图', category: '风险决策', tone: 'red', requiredMetrics: ['price', 'inventory', 'imports'],
    description: '从价格、库存、进口集中度和传导等六个维度展示风险来源。',
    calculation: '各维度先转为 0–100 风险分：Z/历史百分位、HHI 集中度及滚动相关，再分别取当前值。',
    methodology: '各维度由底层指标标准化后合成为画像分值；原始记录可在下方明细中追溯。',
    sourceGuide: sourceGuide(['world_bank', '价格（月频）'], ['eia', '能源指标'], ['usda_psd', '农产品平衡表'], ['usda_ers', '农产品美国年鉴'], ['usgs_mcs', '铁矿石年度统计'], ['comtrade', '进口结构']),
  },
  {
    id: 'C12', title: '自建复合价格指数', question: '指数如何变化？', form: '指数折线', category: '综合分析', tone: 'purple', requiredMetrics: ['price'],
    description: '把能源、金属和农产品价格合成为一个基期指数，观察整体价格趋势。',
    calculation: '各价格以 2020-01=100；指数=能源×46%+金属×29%+农产品×25%，组内等权。',
    methodology: '指数使用全品类价格记录按固定构造计算；基期固定为 2020-01，不随查询窗口变化。',
    sourceGuide: sourceGuide(['world_bank', '金属/农产品价格'], ['eia', '能源价格']),
  },
  {
    id: 'C13', title: '贸易流向', question: '物资从哪里来、流向哪里？', form: '三层桑基图', category: '贸易分析', tone: 'cyan', requiredMetrics: ['trade_flow'],
    description: '用来源—物资—去向三层结构展示主要贸易链路和节点。',
    calculation: '按来源、物资、目的地汇总；进口/出口分别取 Top 6，其余合并为“其他”。',
    methodology: '节点与连线来自贸易流记录的来源、物资、目的地和数值字段。',
    sourceGuide: sourceGuide(['comtrade', '贸易主源'], ['customs_cn', '中国口径补充'], ['eia', '能源流量主源'], ['jodi', '能源补充']),
  },
  {
    id: 'C14', title: '全品类偏离度', question: '哪些品类已越过异常阈值？', form: '最新偏离度点图 + 布林带下钻', category: '风险决策', tone: 'red', requiredMetrics: ['price', 'inventory', 'imports', 'supply', 'demand'],
    description: '在同一比较期对照各物资的价格、库存、进口和供需偏离，定位越过阈值的品类。',
    calculation: '各序列用前 24 个同频观测算 Z 值；供需偏离先算供给−需求再标准化，至少 12 个样本。',
    methodology: '偏离度由价格序列相对滚动均值和波动区间计算；供需、库存和进口记录用于风险上下文。',
    sourceGuide: sourceGuide(['world_bank', '价格（月频）'], ['eia', '能源指标'], ['usda_psd', '农产品平衡表'], ['usda_ers', '农产品美国年鉴'], ['usgs_mcs', '铁矿石年度统计'], ['comtrade', '进口主源']),
  },
  {
    id: 'C15', title: '能源—食品联动与时滞', question: '能源与食品价格如何联动？', form: '标准化双折线 + 波动区间', category: '风险决策', tone: 'orange', requiredMetrics: ['price'],
    description: '比较能源和食品价格指数的同步变化、领先关系与波动区间。',
    calculation: '各组以 2020-01=100；能源=原油68%+天然气32%，食品=玉米57%+大豆43%；对最近36个月对数收益做相关/滞后。',
    methodology: '能源与食品价格按同一时间轴标准化，相关性与时滞由配对序列计算。',
    sourceGuide: sourceGuide(['world_bank', '食品/原油价格'], ['eia', '天然气价格']),
  },
  {
    id: 'C16', title: '代表性网格气象—价格监测', question: '代表性网格的气象异常与价格如何同步变化？', form: '正负气象柱 + 价格折线', category: '风险决策', tone: 'cyan', requiredMetrics: ['price', 'weather_temperature', 'weather_precipitation'],
    description: '将两个作物代表性网格的温度、降水异常与价格同轴展示；不代表完整产区，也不作因果判断。',
    calculation: '气温/降水 Z=(当日值−1991–2020 同期均值)÷同期标准差；|Z|≥2 标记异常。',
    methodology: 'NASA POWER 气象再分析与农产品价格按共同日期对齐，异常值使用固定气候基准计算。',
    sourceGuide: sourceGuide(['nasa_power', '代表性网格天气'], ['world_bank', '农产品价格']),
  },
  {
    id: 'C17', title: '环比异常热力日历', question: '异常集中发生在哪些月份？', form: '月度热力矩阵', category: '风险决策', tone: 'red', requiredMetrics: ['price'],
    description: '按月份和物资铺开价格环比异常，识别异常集中发生的时间与品类。',
    calculation: '环比=(本月价格÷上月价格−1)×100%；再用前 24 个环比观测算 Z 值，至少 12 个样本。',
    methodology: '环比变化由相邻价格观测计算，热力值保留对应月份和物资的底层价格记录。',
    sourceGuide: sourceGuide(['world_bank', '价格（月频）'], ['eia', '天然气价格主源']),
  },
  {
    id: 'C18', title: '供应链压力仪表盘', question: '供需与库存压力处于什么等级？', form: '综合 / 供需 / 库存仪表盘', category: '风险决策', tone: 'orange', requiredMetrics: ['supply', 'demand', 'inventory'],
    description: '把供需缺口与库存压力合成 0–100 分，提供可追溯的描述性压力等级。',
    calculation: '供需压力×58%+库存压力×42%；资产负债表源用库存下降/需求，能源流量源用(供给+进口−出口−需求)/需求；库存压力=1−此前同频百分位。',
    methodology: 'USDA PSD/ERS 等资产负债表型来源不直接相减总供给与总消费，而使用相邻期末库存下降相对需求的压力；同单位库存用库存/消费比的此前同频历史百分位，其余来源保留相对供需缺口并显式标注。综合等级仅作描述性提示。',
    sourceGuide: sourceGuide(['usda_psd', '农产品全球平衡表'], ['usda_ers', '农产品美国年鉴'], ['usgs_mcs', '铁矿石年度统计'], ['eia', '能源流量主源'], ['jodi', '能源补充']),
  },
]

// Dashboard summaries are fetched as one stable snapshot per data filter.
// Visible slots and workbench groups only choose charts from this payload and
// must never become part of the backend request key.
export const dashboardSnapshotChartIds = Object.freeze(CHART_REGISTRY.map(chart => chart.id))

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
