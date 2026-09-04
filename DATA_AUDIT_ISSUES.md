# 数据源与图表真实性 / 合理性审计台账

审计日期：2026-08-30  
审计状态：已完成当前代码、现有数据库与官方网页定义/接口限制的全量遍历；可安全修复项已直接修复，外部数据补录、口径选择或需要回测的项目列入“暂缓问题”。本台账不替代数据回补审批，也没有在本轮直接改写生产数据库。

## 1. 范围与证据

- 商品：原油、大豆、玉米、铁矿石、天然气；年份：2020—2026；图表：C01、C02、C04、C05、C06、C07、C09、C10、C11、C12、C13、C14、C15、C16、C17、C18，共 16 张。
- 首页明细审计：5 个商品 × 7 个年份 × 16 张图表 = 560 个组合，只读当前 `material_records`，不抓取、不写库、不用演示值替换真实缺口。
- 地图审计：5 个商品 × 7 个年份 × 8 个数据层 = 280 个请求；记录层数据、空结果、警告、单位、坐标和筛选口径。
- `npm run check`：前端 89、服务端 206、简报应用 50 项测试通过；生产构建与静态接口契约通过。
- `npm run audit:charts`：35/35 窗口通过，0 个问题，接口请求 p95 58.29 ms。
- 明细结果见 [首页逐图覆盖审计](output/homepage_echarts_coverage_detailed.md)，最新结果为：328 direct、83 partial、54 annualFallback、46 snapshotFallback、21 replacement、0 unresolved、0 shapeErrors、39 qualityIssues。

## 2. 已直接修复

| 问题 | 修复位置 | 处理结果 |
|---|---|---|
| USDA PSD 把 beginning stocks 当成库存、把 TY 贸易行与 MY 行叠加 | `server/dashboard_data.py` 的 `_fetch_usda_psd_rest` / `_fetch_usda_psd_soap` | 只保留正确的 MY 供需、期末库存和贸易行；开端库存不再作为第二条库存，TY 不再与 MY 双计。 |
| JODI 油气流量含义混用 | `server/dashboard_data.py:_fetch_jodi` | 油使用生产、直接用途、观察到的总需求、期末库存、进出口；气使用生产、观察到的总交付、期末库存、进出口；不再把炼厂投入或 calculated deliveries 当作重复需求。每条记录保留 definition、单位和国家口径。 |
| 年度聚合把日均率相加 | `server/dashboard_data.py:_aggregate` | 生产/供需/用途及贸易期间量求和；EIA 的 `MBBL/D`、`/DAY` 等率按平均；库存取期末值；降水日量求和。 |
| C02 缺月时把两个非相邻月份相连，且首月无法比较窗口外上一期 | `server/dashboard_data.py:_changes` | 按真实相邻月/季/年查找上一期；跨缺口保留 `null`；允许首个可见月与窗口外真实上一期比较。 |
| C06 供需正负含义不清 | `server/dashboard_data.py` C06 元数据、`src/charts/dashboardChartOptions.js` | 正值明确为供给盈余，负值明确为供给短缺；库存只以存量单位的历史百分位展示，不与流量相加。 |
| 海关无总行时合计被误看成原始总量 | `server/source_manifest.py:parse_customs_rows` | 合作方明细求和生成总行时，写入 `derived=true` 与 `formula=sum_partner_rows`。 |
| C07/C13 固定写“金额/总额”，但部分来源是吨数 | `server/dashboard_data.py:_trade_flow_data`、`src/charts/dashboardChartOptions.js:rankingOptions` | 根据 `tradeMeasure` 动态显示“数量/金额/贸易量”；全球汇总保留真实单位。 |
| C10 固定写“贸易量/贸易总额” | `server/dashboard_data.py` C10、`src/charts/dashboardChartOptions.js:correlationOptions` | 根据金额/数量动态命名轴、气泡、提示和方法说明；缺元数据时以 USD、吨、kg 等单位做保守推断，显式元数据优先。 |
| NASA POWER、Open-Meteo 再分析值被显示成站点观测 | `server/dashboard_data.py`、`server/map_data.py`、`src/charts/dashboardChartOptions.js`、`src/components/DashboardChartSlot.vue` | 明确标注 MERRA-2/GEOS-IT、ERA5/ERA5-Land 再分析或海洋模式值；C16 标题使用“再分析期”；来源详情区分“源提供的再分析/模式值”和“原始观测”。 |
| 地图 GDACS 超过显示上限却无提示，地图警告不显示 | `server/map_data.py:_risk`、`src/components/MapChart.vue` | 返回按风险排序前 100 条并提示截断；任一可见层有 warning 时，地图状态显示“有数据提示”。 |
| C15 标题低报相关性样本数 | `src/charts/dashboardChartOptions.js:buildEnergyFoodChart` | 优先显示后端传入的最近 36 个共同月度样本数，而非当前年份可视点数。 |
| NASA POWER 日界线与元数据不一致 | `server/dashboard_data.py:_fetch_nasa_power` | 按 NASA Daily API 显式请求 `time-standard=UTC`，使存储日期、异常基准和来源说明使用同一日界线。 |
| FAOSTAT 通用适配器可能把未知元素/货值当成数量 | `server/dashboard_data.py:_fetch_fao` | 只接受明确元素和可识别物理单位；拒绝金额、库存变动等不匹配记录，并保留单位换算与跳过警告。 |
| 无 key 的 Comtrade 预览被环境变量误标为月度 | `server/dashboard_data.py:_fetch_comtrade` | 无 key 强制走官方年度 preview；只有有 key 时才按配置请求月度 final endpoint，避免把年度响应伪装成月度。 |
| World Bank 铁矿石价格单位过于笼统 | `server/dashboard_data.py` World Bank 适配器 | Pink Sheet 铁矿石记录使用 `USD/dmt`，并保留 `$/dmt` 的原始单位定义；其他品类保持现有兼容显示单位。 |
| Yahoo 公共行情源默认启用且授权边界不清 | `server/dashboard_data.py:_fetch_market_price`、`.env.example` | Yahoo fallback 默认关闭，只有运营者显式设置 `MARKET_PRICE_PROVIDER=yahoo` 才抓取；官方条款/再分发限制仍保留在 D20。 |

## 3. 数据源核对结论

| 来源 | 当前用途与真实口径 | 结论 |
|---|---|---|
| [World Bank Pink Sheet](https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/world-bank-commodities-price-data-the-pink-sheet) | 国际商品价格月度序列；原油及农产品、铁矿石基准价格 | 可用；全球价格不能解释成中国现货或单一交易所价格，来源范围已保留。 |
| [EIA Open Data](https://www.eia.gov/opendata/documentation.php) | 美国能源价格、供需、库存、进出口；按供应商频率和美国地域 | 可用；不能直接当成中国或全球总量，元数据已标注 US。率单位不再做求和。 |
| [USDA PSD](https://stgapps.fas.usda.gov/opendatawebv2/) | 全球农业年度供需平衡和 MY 贸易 | 可用；年度值不扩写成月度，MY/TY 与开端库存问题已修复。 |
| [USDA ERS Feed Grains](https://ers.usda.gov/data-products/feed-grains-database/documentation)、[Oil Crops](https://www.ers.usda.gov/data-products/oil-crops-yearbook/documentation) | 玉米、大豆美国口径年度/季度营销年度表；大豆国内用途为同期期末需求减出口的透明推导 | 可用作美国口径季度补充；不能与全球 PSD 直接相加，页面保留 MY 编号、起止日期和真实季度节点。 |
| [UN Comtrade](https://comtradeapi.un.org/) | 中国报告国、伙伴国、进口/出口方向；数量单位统一为 metric_ton，年度或月度取决于真实端点 | 可用；只接受明确 kg 重量字段，缺重量不拿货值冒充数量；全球总行缺失时明示为伙伴明细求和。 |
| [中国海关](https://english.customs.gov.cn/Statistics/Statistics) | 管理员导入的月度海关详细流向；可形成口岸或注册省份线路 | 代码支持，但完整 2020—当前窗口文件尚未确认到位；现有部分省份线路跨全部原始时段，不能当选定年份覆盖率。 |
| [JODI Oil](https://www.jodidata.org/oil/support/user-guide/data-available-in-the-jodi-oil-world-database.aspx)、[JODI Gas](https://www.jodidata.org/gas/support/user-guide/data-available-in-the-jodi-gas-world-database.aspx) | 选定国家/地区的月度油气流量；保留发布单位与国家范围 | 定义已按官方字段修正；JODI 国家序列不能冒充全球序列。 |
| [USGS MCS / Iron Ore](https://www.usgs.gov/centers/national-minerals-information-center/iron-ore-statistics-and-information) | 铁矿石美国年度生产、表观消费、进出口、年末库存和单位价值 | 可用作美国年度口径；不应解释成全球铁矿石供需。 |
| [NASA POWER](https://power.larc.nasa.gov/docs/faqs/data/)、[气象方法](https://power.larc.nasa.gov/docs/methodology/meteorology/) | 固定玉米/大豆产区坐标的日度温度、降水；MERRA-2/GEOS-IT 网格再分析 | 可用；不是地面站实测。C16 使用 1991—2020 同期基准和 Z-score，来源性质已在图表和地图上显式化。 |
| [Open-Meteo Historical](https://open-meteo.com/en/docs/historical-weather-api)、[Marine](https://open-meteo.com/en/docs/marine-weather-api) | ERA5/ERA5-Land 陆地再分析与海洋模式值，用作独立质量对照或简报快照 | 可用；不与 NASA 序列按日期拼接或平均，海洋值不称为实测站值。 |
| [GDACS](https://www.gdacs.org/) | 有效时间窗内的灾害事件、风险级别和经纬度 | 可用；地图按风险排序并限制 100 条，筛选后不足或缺坐标时给出提示。 |
| Yahoo Finance fallback | 公开市场期货收盘价，仅在主价格源缺失且运营者显式启用时允许 | 数据是真实市场数据，但不是政府官方源；官方再分发/自动化采集限制已记录，默认关闭。 |

### 3.1 WebSearch 官方来源复核（2026-08-30）

本轮通过官方网页、官方 API 文档或官方数据产品说明核对了来源的发布主体、指标定义、单位、频率、地域范围、修订/缺失规则和接口限制。这里核验的是“来源及口径可追溯”；已有数据库中的每一条数值仍须在受控回补时保存响应哈希和发布日期，不能把网页定义核验等同于数据库已经回补。

| 来源 | 官方网页核验到的事实 | 对本项目的结论 |
|---|---|---|
| [World Bank Pink Sheet](https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/world-bank-commodities-price-data-the-pink-sheet) / [单位与基准说明](https://thedocs.worldbank.org/en/doc/5d903e848db1d1b83e0ec8f744e55570-0350012021/related/CMO-Pink-Sheet-September-2024.pdf) | 月度商品价格；原油平均为 Brent/Dubai/WTI 等权平均，天然气为美国 Henry Hub；大豆/玉米为 `$ /mt`，铁矿石为中国 CFR、62% Fe 的 `$ /dmt`。 | 价格源真实且可用；铁矿石已改成 `USD/dmt`，不得把基准解释成中国所有现货或单一交易所价格。 |
| [EIA API 文档](https://www.eia.gov/opendata/documentation.php) / [EIA 月度现货价格说明](https://www.eia.gov/dnav/pet/pet_pri_spt_s1_m.htm) | API 返回序列的频率、单位、周期和元数据；EIA 说明周/月/年价格由日收盘现货价不加权平均得到，库存是期末存量。 | EIA 美国口径可用；周度序列保留周频后再按图表月份平均，日均率年度不求和，库存不与流量相加。 |
| [USDA PSD Online](https://stgapps.fas.usda.gov/opendatawebv2/) / [PSD API 文档](https://apps.fas.usda.gov/PSDOnlineApi/swagger/index.html) | 记录含商品、国家、Market Year/Calendar Year、月份、属性、单位和值；全球供需表以营销年度属性为主，含进口、出口、生产、消费和期末库存等。 | 全球农业年度平衡可用；只取期末库存和明确 MY 贸易，未把 beginning stocks 作为第二个库存，也未将 TY 与 MY 相加。 |
| [USDA ERS Feed Grains](https://www.ers.usda.gov/data-products/feed-grains-database/documentation) / [Oil Crops](https://www.ers.usda.gov/data-products/oil-crops-yearbook/documentation) | 年度/季度供需统计按营销年度；大豆营销年从 9 月开始，季度为 Sep–Nov、Dec–Feb、Mar–May、Jun–Aug；总供应和消失量有明确公式，最新月份可能是 preliminary，年鉴按年更新。 | 作为美国口径季度补充可用；不能直接与全球 PSD 相加，营销年度落到日历轴的显示仍列 D04。 |
| [FAOSTAT Detailed Trade Matrix](https://data.fao.org/catalog/dataset/955a7b61-ce56-4a04-adf5-61a3012eec84) | 年度贸易矩阵；进口/出口数量单位为 Tonnes，金额为 1000 US Dollars；主要来自官方国家统计/UNSD/Eurostat，同时可能使用伙伴数据补缺并经过 FAO 处理，只覆盖正式报告国。 | 只把明确的物理数量映射为 `1000 MT`，金额和 Stock Variation 不冒充进口量或期末库存；适用范围与补缺性质保留在元数据。 |
| [UN Comtrade API 文档](https://uncomtrade.org/docs/un-comtrade-api/) / [报告国与伙伴国定义](https://uncomtrade.org/docs/reporters-and-partners/) / [数据字段说明](https://uncomtrade.org/docs/content-of-data/) | Reporter 是报告贸易的一方，Partner 是来源/去向一方；preview 是受限公开接口，final keyed endpoint 支持月度查询；数量/重量字段与货值是不同字段，公开预览每次返回量有限。 | 中国报告国、伙伴国、进口/出口方向映射合理；无 key 的 preview 强制年度，有 key 才走月度 final；缺净重不使用货值代替数量。 |
| [中国海关总署统计](https://english.customs.gov.cn/Statistics/Statistics) / [月度公报](https://english.customs.gov.cn/statics/report/monthly.html) | 月度统计包含进出口摘要、国家/地区、地点和主要商品的数量/金额；最新月度数可能在核实后修订，发布时间表也明确月度发布与修订边界。 | 可作为官方月度细节源，但当前导入文件未证明覆盖完整 2020—当前窗口；不把部分海关明细当成完整中国总量。 |
| [JODI Oil 用户指南](https://www.jodidata.org/oil/support/user-guide/data-available-in-the-jodi-oil-world-database.aspx) / [JODI Gas 用户指南](https://www.jodidata.org/gas/support/user-guide/data-available-in-the-jodi-gas-world-database.aspx) / [Gas FAQ](https://www.jodidata.org/gas/support/faqs.aspx) | 月度问卷和月度更新；JODI 不替缺失值估算，缺失/质量状态由来源标记；油气手册分别定义生产、进出口、期末库存、直接使用、观察到/计算得到的交付等字段。 | JODI 国家序列可用但不能冒充全球；保留中国地域、原始单位和 assessment code，只使用互斥的观察口径，不将 calculated 与 observed 相加。 |
| [USGS Iron Ore](https://www.usgs.gov/centers/national-minerals-information-center/iron-ore-statistics-and-information) / [历史矿产统计说明](https://www.usgs.gov/centers/national-minerals-information-center/historical-statistics-mineral-commodities-united) | 年度美国矿产统计含生产、进口、出口、库存、表观消费和单位价值；表观消费有 `Production + Imports - Exports ± Stock Change` 的定义；空白代表不可得/保密，不代表零，单位统一为公吨或美元/吨。 | 可用作美国年度口径；当前图表不把它解释为全球铁矿石平衡，也不把空白填零；生产地图没有真实节点时保持空结果。 |
| [NASA POWER FAQ](https://power.larc.nasa.gov/docs/faqs/data/) / [气象方法](https://power.larc.nasa.gov/docs/methodology/meteorology/) / [Daily API](https://power.larc.nasa.gov/docs/services/api/temporal/daily/) | 值来自 MERRA-2/GEOS-IT 同化再分析和网格平均，不是地面站实测；日值由小时数据聚合；Daily API 默认 Local Solar Time，可用 `time-standard=UTC` 指定 UTC。 | C16 与天气地图使用再分析值并已显式请求 UTC；固定点只代表网格位置，不代表完整产区或站点观测。 |
| [Open-Meteo Historical](https://open-meteo.com/en/docs/historical-weather-api) / [Marine API](https://open-meteo.com/en/docs/marine-weather-api) | 历史陆地接口使用 ERA5/ERA5-Land 等再分析；海洋接口组合波浪/海流模型，海岸精度有限且不替代航海资料。 | 仅作独立天气质量对照/简报来源；不与 NASA 按日拼接或平均，海洋模式值不称为实测。 |
| [GDACS API Quick Start](https://www.gdacs.org/Documents/2025/GDACS_API_quickstart_v2.pdf) / [Swagger](https://www.gdacs.org/gdacsapi/swagger/index.html) | 官方 API 免费，支持 GeoJSON 和按事件/日期/警报等级查询；单次最多 100 条，可通过 `pagenumber` 分页。 | 事件筛选已下推到数据库，按风险排序读取 101 条并用第 101 条作为截断哨兵；省级不支持时返回结构化提示。 |
| [Yahoo Finance 数据与延迟说明](https://help.yahoo.com/kb/finance/article-exchanges-data-delays-sln2310.html) / [Yahoo 条款](https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html) | Yahoo 明确数据仅供信息参考，并提示不要再分发；条款对自动化采集和建立竞争性数据库/数据源有约束。 | 已从官方验收和默认采集路径排除；旧 Yahoo 记录只保留审计历史，缺少合规替代源时显示缺口。 |

### 3.2 Web 证据到图表的逐图交叉核对

| 图表 | Web 核对的来源事实 | 逐图结论 |
|---|---|---|
| C01 | World Bank/EIA 的价格基准、单位和发布频率；Yahoo 仅为显式 fallback。 | 计算与单位展示合理；来源地域/官方等级差异已标出，Yahoo 默认关闭。 |
| C02 | 各价格源的真实周期和修订性质；变化率是本项目对同一来源相邻观测的计算。 | 环比/同比均基于真实相邻周期，跨缺口不补值；通过。 |
| C04 | 价格来源的历史序列作为输入，异常阈值/窗口是项目计算规则。 | 前 24 个同频历史值、最少 12 个样本、排除当期的 Z-score 可复现；通过。 |
| C05 | Comtrade/GACC 的贸易方向与重量字段；EIA/JODI 的能源流量和单位/频率。 | 同源进口/出口对齐，率按平均、期间量求和；部分海关不被拼成完整总量；通过。 |
| C06 | PSD/ERS/USGS/EIA/JODI 的供需、库存定义及地域/营销年度差异。 | `supply-demand` 只作同口径差额，库存保留期末存量；美国/全球和 MY/日历年度差异保留为条件限制。 |
| C07 | Comtrade/GACC 的 Reporter–Partner、进口/出口方向、货值/重量分离。 | 伙伴排名与单位标签真实；没有伙伴明细时不伪造 Top10；通过。 |
| C09 | 贸易数据与 PSD/ERS/JODI 用途数据的来源、地域、频率并不天然相同。 | 两个结构段只在各自集合内算百分比，不跨段相加；通过并保留不可直接比较提示。 |
| C10 | 同时核对 Comtrade/EIA/JODI 贸易量口径和 World Bank/EIA 价格周期。 | 只用共同真实日期，净进口和合计规模公式可复现；相关不解读为因果；通过。 |
| C11 | 核对各维度所依赖的价格、库存、贸易伙伴集中度和传导源的范围。 | 六维是并列风险信号而非同一统计量；跨来源/频率限制已写入元数据；条件通过。 |
| C12 | 核对 World Bank/EIA 商品价格单位、基准和月度可比性。 | 2020-01=100 的数学计算闭合；46/29/25 权重是政策参数，不是来源事实；暂缓回测。 |
| C13 | 核对 Comtrade/GACC/JODI 贸易方向、伙伴字段和国家级气体数据边界。 | 进口/出口独立 Top6 与“其他”展示合理；截断不代表贸易守恒，天然气详细线路仍受限。 |
| C14 | 核对各原始指标的同频要求、库存期末含义和缺失/空白规则。 | 各指标独立算历史 Z-score，缺失保持空白；39 个全空派生字段组合已登记，并隐藏全空序列。 |
| C15 | 核对能源价格（World Bank/EIA）和食品价格（World Bank）的月度来源及基期。 | 固定月频、共同窗口、对数收益率/一阶差分、36 点窗口、多滞后和区块自助法区间均可复现；正式平稳性/协整与回测仍待复核。 |
| C16 | NASA/Open-Meteo 官方说明明确为再分析/模式值、网格平均和时间标准。 | 天气异常算法与来源性质一致；固定代表点不能外推为整个产区或因果关系。 |
| C17 | 核对价格源真实月频和修订性质；日历热图不把月值扩写为日值。 | 只计算相邻月变化，前 24 期基准不足时留空；通过。 |
| C18 | 核对 PSD/ERS/USGS/EIA/JODI 的供需与期末库存定义。 | 缺口率、库存压力和缺失处理透明；库存不足时综合分数为 `null`，58%/42% 与 15% 封顶仍是暂定参数，待业务回测。 |

## 4. 逐图表结论

| 图表 | 数据源与计算方式 | 当前判断 / 已留问题 |
|---|---|---|
| C01 价格趋势 | 月度价格；C01 的 MA 是同一序列滚动 5 点均值，展示上下文不改变原值 | 计算合理。World Bank 国际基准、EIA 美国 Henry Hub、Yahoo fallback 的地域/官方等级差异列为暂缓。 |
| C02 环比/同比 | 环比取真实相邻周期，跨缺口不计算；同比取上年同期；全品类排名使用最新共同月份及其上年同期 | 计算合理；缺口保留 `null`。 |
| C04 价格异常 | 使用前 24 个同频历史值、排除当期、样本标准差；至少 12 个样本，`|Z|≥2` 为异常 | 计算合理；早期样本不足时空白是预期，不补值。 |
| C05 进出口趋势 | 同一贸易源的进口、出口对齐；`net=imports−exports`；期间量年度求和、日均率按平均 | 计算合理；月频海关完整性不足时使用完整 Comtrade/EIA，不与部分海关逐年拼接。 |
| C06 供需库存 | 供给、需求同流量单位；`balance=supply−demand`；库存保留存量单位，以历史百分位表示；ERS/PSD/USGS/EIA 保留自身频率 | 算术合理；美国/全球、营销年度/日历年度与库存基准的一致性仍需业务确认。 |
| C07 贸易 Top10 | 进口、出口伙伴分别排名；无伙伴明细时显示全球汇总；金额/数量标签来自真实 `tradeMeasure` | 结构和标签合理；伙伴级月频缺口列为 P0 数据补录项。 |
| C09 贸易 / 用途结构 | 贸易和用途分别在各自集合内计算百分比；两段不作跨段总量比较；页签只显示可用区段 | 计算合理；贸易与用途的来源、地域、年份或频率不一致时元数据标为不可直接比较。 |
| C10 贸易—价格联动 | 共同真实日期对齐；净进口为 `imports−exports`，气泡大小为 `imports+exports`；变化率后做 Pearson、滞后和回归；相关不代表因果 | 计算合理；样本不足不输出误导性结论，单位显示已修复。 |
| C11 产品风险画像 | 六维分别用价格、库存、进口伙伴集中度、价格/贸易变动和传导等真实历史指标；各维度按自身上一观测计算 | 算法可追溯；不同维度可能来自不同来源/频率，已明确 `crossDimensionComparable=false`，是否保留雷达横向视觉比较列为暂缓。 |
| C12 自建复合价格指数 | 各品类相对 2020-01=100；能源/金属/农产品组权重 46%/29%/25%；贡献为组权重乘组内相对变化 | 算术闭合且不补 0；权重属于政策参数，需回测或业务确认。 |
| C13 贸易流向 | 进口、出口分别 Top6，尾部各自合并“其他”；中心两侧独立截取；单位动态显示 | 结构合理且已提示截断可能不平衡；缺伙伴明细、天然气只能国家级示意列为暂缓。 |
| C14 多指标历史偏离 | 价格、库存、进口、供需各自用前 24 个同频值算 Z-score，至少 12 个样本；同一共同期的跨品类排名缺失项保留空白 | 计算合理；现有库中 39 个组合有全空派生字段（见下方），已按缺失原因透明展示，不是结构错误。 |
| C15 能源→食品传导 | 固定月频和 2020-01 基期；能源原油/天然气 68%/32%，食品玉米/大豆 57%/43%；最近 36 个共同月度收益，能源领先 0—6 月，至少 18 个样本 | 关系只在对数收益率上计算，并提供一阶差分敏感性、Pearson/Spearman、区块自助法 95% 区间和多滞后修正；相关不代表因果，正式方法复核待完成。 |
| C16 气象—农产品联动 | 仅玉米/大豆；NASA POWER 固定产区网格再分析日值聚合到图表频率；1991—2020 同期基准，温度/降水 `Z`，`|Z|≥2` 标记 | 计算合理但解释边界窄；非农商品保持 `notApplicable`，首页兼容替换不冒充天气数据。 |
| C17 环比异常日历 | 从真实月度价格记录计算相邻月变化；只有紧邻月份存在才计算；前 24 个环比样本、至少 12 个样本算异常 Z | 计算合理；月频数据不伪装成日频。 |
| C18 供需库存压力 | 供需缺口率为 `(demand−supply)/abs(demand)×100`；短缺 15% 封顶为 100；库存压力为 `100−此前同频历史百分位`；默认 58%/42% 加权 | 公式和缺失处理透明；库存缺失不放大供需权重而返回 `composite=null`，权重和封顶值需业务/回测确认。 |

### C14 / C11 派生字段缺口

审计发现的 39 个质量问题均为“派生字段全空”，没有把缺失改成 0，也没有阻止其他有数据分面出图；C14 已隐藏全空序列并列出缺失原因：

- C14/C18 的精确字段组合（包括 `z`、`inventoryZ`、`importsZ`、`balanceZ` 和 `composite`）以明细报告逐项记录；当前缺口集中在同口径库存、进口、供需历史不足，不以 C11 的旧雷达字段统计替代当前结果。

精确商品—年份—图表清单保留在 [明细审计质量问题表](output/homepage_echarts_coverage_detailed.md)；补齐前继续保留 `null` 和缺失元数据。

## 5. 地图层核对

| 地图层 | 当前真实数据与展示 | 判断 |
|---|---|---|
| base | 本地行政区 GeoJSON | 仅边界底图，不承载业务数值。 |
| trade-route | 已审核海关口岸、注册省份、仓储/城市口岸溯源；天然气国家级进出口是明确标注的例外 | 不再使用未审核的国家中心点。注册省份使用行政代表点，不称为物理港口；`sourcePeriodScope=all` 时 UI 显示跨时段提示。 |
| price | 每个区域/单位取选定年份内最新有效价格，并优先用同区域/单位的上一条记录算涨跌 | 计算合理；无可定位坐标时给警告，不静默放到地图中心。 |
| supply-demand | 只有同区域、同期间、同单位的供给与需求才算缺口 | 计算合理；口径不一致时跳过并提示。 |
| inventory / production | 每区域最新有效存量/生产记录 | 生产层当前 35 个商品—年份窗口均以 `no_geocoded_production_nodes` 明确禁用；不生成国家/省份中心估算点。 |
| risk | GDACS 有效时间窗、风险级别、经纬度；最多显示 100 条 | 国家、风险等级、边界框和时间条件在数据库筛选，按风险排序读取 101 条，以第 101 条判断是否截断；省级不支持时返回结构化提示。 |
| weather | NASA POWER 产区网格温度；无 NASA 时读取 Open-Meteo ERA5/ERA5-Land 陆地再分析，非农还可读取海洋模式值 | 支持温度/降水切换，单位分别为 °C/mm，图例、色阶和提示跟随指标；来源性质仍明确为再分析/模式值。 |
| label | 从有效贸易端点生成重点标签 | 只依赖已有端点，不额外生成地点。 |

矩阵结果见 [地图覆盖审计](output/map_coverage_audit.md) 和机器可读的 [地图覆盖 JSON](output/map_coverage_audit.json)：280/280 个请求完成，241 个 `available`、35 个生产层 `disabled`、4 个带原因的 `empty`，API 错误 0、契约问题 0。空/禁用原因是 `no_geocoded_production_nodes` 35、`invalid_coordinates` 2、`no_items` 2；请求 p95 为 606.94 ms。warning、来源、单位、坐标和天然气国家级标记均按请求写入明细。

## 6. 新闻、简报和演示边界

- `server/news_service.py` 使用白名单来源、日期窗口、去重和 Evidence ID；检索失败显示 degraded/provider state，不用演示新闻冒充真实新闻。
- 报告生成器在落库前校验 Evidence ID 与成功搜索链接；无来源时显示 unavailable，超时/失败不会拼造事实。
- 图表 API 默认数据库只读；外部适配器只在管理员回补任务中运行。演示数据仍有独立 `isDemo` / “演示数据”标记，不进入本次真实覆盖结论。

## 7. D01—D21 当前修复状态

本轮以“代码已落地”和“外部依赖已完成”分开记录状态；详细证据、模型版本、acceptedGap 和剩余依赖见 [D01—D21 修复状态](output/data_audit_repair_status.json)。本轮只读审计和测试没有改写生产数据，因此没有虚构真实导入批次号。

| 编号 | 当前状态 | 结果摘要 |
|---|---|---|
| D01 | `implemented_pending_external_data` | 中国海关严格五商品连续窗口门禁已就绪；官方完整文件未到位。 |
| D02 | `implemented_pending_source_replay` | USDA/JODI 修正适配器和来源专属批次链已就绪；待生产库重放。 |
| D03 | `implemented` | scope 参数、默认地域和按图表独立请求已接入。 |
| D04 | `implemented` | ERS 保留营销年编号、起止日期和真实季度节点。 |
| D05 | `implemented` | C06/C18 统一此前同频历史和 24/8/4 最小样本门槛。 |
| D06 | `implemented_pending_backtest` | C18 缺库存不放大权重；58/42、15% 封顶保持暂定。 |
| D07 | `implemented_pending_method_review` | C12 定义为价格监测指数并输出政策权重敏感性。 |
| D08 | `implemented_pending_method_review` | C15 使用收益率并提供一阶差分、多滞后和区块自助法区间。 |
| D09 | `implemented` | C11 按地域隔离，少于三个维度改用指标卡。 |
| D10 | `implemented_pending_authoritative_weights` | C16 明确为代表性网格气象—价格监测，未外推完整产区。 |
| D11 | `implemented` | C09 贸易/用途分区隔离，不生成跨区合计。 |
| D12 | `implemented_with_accepted_gaps` | C11/C14/C18 不补零；C14 隐藏全空序列并列原因。 |
| D13 | `implemented_with_explicit_disabled_layer` | 无真实生产坐标时生产层禁用。 |
| D14 | `implemented` | GDACS 筛选下推数据库，LIMIT 101 哨兵判断截断。 |
| D15 | `implemented` | 地图温度/降水切换、单位和图例隔离。 |
| D16 | `implemented` | 地图逐层状态、来源、截至时间、口径和 warning 可展开。 |
| D17 | `implemented` | C10 样本/方差门槛、相关、滞后、区间和多滞后修正已接入。 |
| D18 | `implemented_with_explicit_independent_topn` | C13 进口/出口独立 Top6 和“其他”，不保证守恒。 |
| D19 | `implemented_with_explicit_country_aggregate` | 天然气仅国家级方向示意，详细端点禁用。 |
| D20 | `implemented` | Yahoo 排除官方验收和默认采集，旧记录仅留审计历史。 |
| D21 | `implemented_with_reaudit_trigger` | NASA 哈希/版本变化触发 C16 重新审计提示。 |

## 7.2 原始问题清单（审计快照）

| 编号 / 优先级 | 位置 | 风险 | 下一步 |
|---|---|---|---|
| D01 / P0 | `server/source_manifest.py`、`server/dashboard_data.py` 贸易源选择；C05/C07/C09/C10/C13 | 中国海关伙伴级完整月度窗口尚未确认，Comtrade 只能作为完整替代，贸易月频和线路粒度不满足最终验收 | 获取 2020—当前可用月份的完整官方导出；先 dry-run、校验覆盖月份/单位/哈希，再导入。禁止把部分海关与旧 Comtrade 年份拼接。 |
| D02 / P1 | 既有 `material_records`；USDA/JODI 适配器变更处；`output/backfill_jodi_*.json`、`output/usda_ers_backfill.json` | 旧入库行不会因代码修订自动改变，历史错误口径可能仍在数据库中 | 运行受控、可回滚、幂等回补；完成前用 source/definition/formula 区分旧行，不能把本轮代码测试当作数据库已修复。 |
| D03 / P1 | `server/dashboard_data.py:DATA_SOURCE_RULES`、C06/C11/C14/C18 | EIA/ERS/USGS 是美国口径，PSD/World Bank 是全球口径，Comtrade 是中国报告国，JODI 默认中国，NASA 是固定产区坐标；跨图比较可能被误读 | 业务确认每张图允许的地域范围；必要时拆分 US/global/China 视图，而不是换算后混合。 |
| D04 / P1 | `server/dashboard_data.py:_ers_period` | 营销年度总量以营销年度起始年落到 1 月 1 日，季度落在 Sep/Dec/Mar/Jun；不等于自然年 | 决定页面显示“营销年度”还是“日历年度”；若要自然年，使用官方自然年序列或明确重算，禁止把季度线性插值成月度。 |
| D05 / P1 | C06 约 6405、C18 约 7058、`src/charts/dashboardChartOptions.js` C06 | C06 当前库存分位包含当前值且无同样的最小样本阈值，C18 使用此前同频百分位；两图的“库存压力”不能直接横比 | 统一基准定义（含当期或严格此前、最小样本数）后再改，保留版本号并回归历史结果。 |
| D06 / P1 | `server/dashboard_data.py` C18 约 7047—7109 | 58%/42% 权重与 15% 短缺封顶是未校准政策参数 | 用历史事件/库存告警做回测，确认权重、封顶和缺库存时只显示供需压力的策略。 |
| D07 / P2 | `server/dashboard_data.py:_portfolio_contributions` 约 7330 | C12 46%/29%/25% 为构造假设，组内品类等权且不同商品价格单位不代表经济权重 | 明确指数用途（监测还是估值），做敏感性分析后再改权重。 |
| D08 / P2 | `server/dashboard_data.py` C15 约 6860—6935 | C15 对标准化价格水平做相关，存在共同趋势导致的伪相关；权重同样是政策参数 | 增加收益率/差分或协整敏感性对照、置信区间和回测；保持“相关非因果”。 |
| D09 / P2 | `server/dashboard_data.py:_risk_dimensions` 约 7711、C11 元数据 | 六个风险维度来源、频率、地域不同；当前只能解释为并列信号，不能当统一统计量 | 决定是否接受混合雷达；若接受，增加维度级标准化、样本数和地域标签。 |
| D10 / P2 | C16 约 6930—6970、NASA 固定中心坐标 | 再分析只覆盖两个固定代表点，不是当地站点或完整产区；温度/降水与商品价格的共同日期关系不等于因果 | 如需农业决策，补充产区面积加权、站点/遥感或官方农业气象指标，并继续标注再分析性质。 |
| D11 / P1 | C09 构建约 6500—6550 | 贸易和用途可以同时有数据，但常来自不同来源、频率、地域；百分比各自内部合理，跨区段相加不合理 | 保持当前不可比较提示；确定共同口径后再提供跨区段总量。 |
| D12 / P1 | C14 约 6670—6860、C11 约 6570—6630 | 现有库中 35 个组合的库存/进口/供需派生字段全空 | 补齐同口径原始指标或接受长期部分覆盖；不得用 0、最新值或其他商品替代。 |
| D13 / P1 | `server/map_data.py:_latest_metric` 约 2482 | production 地图 35/35 窗口无可绘制节点，产业布局场景会空 | 导入带经纬度的真实生产节点/工厂或明确不提供生产地图；不使用国家中心点估算。 |
| D14 / P2 | `server/map_data.py:_risk` 约 2633—2687 | SQL 先 LIMIT 500，再按国家/省份在 Python 过滤，极端事件量大时可能漏掉筛选后事件 | 改为数据库完成筛选或分页后再截断；保留返回上限提示。 |
| D15 / P2 | `server/map_data.py:_weather`、`src/map/layerRegistry.js` | 降水随天气记录返回但当前地图主渲染温度，用户无法单独检查降水 | 增加明确的天气指标切换或单独降水图层；在此之前不要把温度图例称作综合气象。 |
| D16 / P2 | `src/components/MapChart.vue` 约 315—330 | warning 已进入状态栏，但尚无逐层 warning 展开面板，用户不一定知道哪层被截断/无坐标 | 增加按层、按来源和按记录的可展开提示；当前至少保留状态与路线专用提示。 |
| D17 / P2 | `server/dashboard_data.py` C10 约 6554、前端 C10 | Pearson、lag、回归是描述性统计，不是因果或预测；小样本仍可能看起来有强相关 | 保留样本数和“相关不代表因果”，后续增加置信区间/显著性和稳健性检查。 |
| D18 / P2 | `server/dashboard_data.py:_trade_flow_data` 约 7605—7680 | C13 进口、出口独立 Top6 + 其他，中心两侧可能不平衡；这是截断造成的，不是进出口守恒 | UI 继续显示截断说明；若要守恒，改为同一伙伴集合或提供完整流量视图。 |
| D19 / P2 | `server/map_data.py:_trade`、`src/components/MapChart.vue` | 天然气缺少详细管道位置，只能画国家级流向示意 | 若需要线路分析，补充经过审核的管道/口岸/城市端点；当前保留“无法统计详细位置”提示。 |
| D20 / P1 | `server/dashboard_data.py:DATA_SOURCE_RULES` 约 865—905、`_fetch_market_price` | Yahoo fallback 是真实市场源但官方说明限制再分发/自动化采集，严格验收时不应默认使用 | 当前已默认关闭；若必须启用，先确认授权或补官方价格序列，并继续把 Yahoo 仅作为明确的故障降级。 |
| D21 / P2 | NASA POWER C16 基准与数据版本 | 1991—2020 固定基准合理但会受供应商回溯修订影响；当前仅排除选定期，未做基准版本锁定 | 记录下载文件/响应哈希和版本日期；数据版本变化时重新生成 C16 审计。 |

## 8. 完成判定

当前已完成：560 个图表组合和 280 个地图请求实际遍历；图表 `unresolved=0`、`shapeErrors=0`，地图 API 错误和契约问题均为 0；生产层缺口已改为明确禁用，其他空结果均有原因码。全部测试、生产构建和静态契约检查通过。39 个图表全空派生字段和地图 4 个空窗口均保留在明细报告中，没有补零、插值、跨商品或跨地域借值。

尚未宣称完成的仅是第 7 节明确列出的外部依赖：官方海关完整文件、来源修复批次重放、模型回测/方法复核、权威产区权重及真实生产/天然气端点。它们不会被“可出图”状态掩盖。
