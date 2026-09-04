# 物资态势前端 API 数据需求与联调约定

> 文档版本：v1.1  
> 更新日期：2026-08-28  
> 适用范围：当前 Vue 前端首页、分析工作台、地图和 AI 数据简报  
> 依据：当前项目 `src/state/dashboardLayout.js`、`DashboardChartSlot.vue`、`AdminWorkspace.vue`、`MapChart.vue` 及后端接口逐项审计

## 1. 文档目的与真实性说明

当前图表注册表包含 16 个业务图表（C01、C02、C04–C07、C09–C18；C03/C08 未作为当前正式卡片），每个首页模板展示其中 6 张。生产图表只消费后端返回的带 `meta` 数据；缺失数据会显示明确的无数据/降级状态，不再用本地序列或固定数组冒充实时业务数据。

本文件的字段分级如下：

- **必需（后端）**：没有该字段就无法展示，或该字段属于业务事实，前端不能可靠制造。
- **条件必需（后端）**：某种展示/口径启用时必需。
- **可选（后端）**：有助于追溯、解释、扩展，但当前图形没有它也能运行。
- **前端可补全**：可由必需原始数据确定性计算或格式化，不建议后端重复生成。
- **禁止前端伪造**：进出口、供需库存、风险评分等业务事实，必须来自可信数据源或后端模型。

> 兼容说明：文中带 `/api/v1` 的“建议接口”是早期联调命名，保留用于字段约定，不代表当前路由。当前实现以 `TECHNICAL_REPORT.md` 和实际 `/api/dashboard/*`、`/api/map/*`、`/api/reports/*` 路由为准。

特别说明：仓库中保留的 `src/mock/*` 仅用于旧选项构建器的兼容测试夹具，不能视为生产数据或权威数据；生产构建不导入这些文件，也不会把它们作为运行时回退。联调时应以本文件标注的原始业务字段替换。

## 2. 当前正式数据范围

### 2.1 全局筛选值

| 参数 | 类型 | 当前值域 | 必需性 | 说明 |
|---|---|---|---|---|
| `commodity_code` | string | `crude_oil`、`soybean`、`corn`、`iron_ore`、`natural_gas` | 必需 | 必须使用稳定编码，不要使用中文名称作为主键 |
| `start_date` | string(date) | 例如 `2025-01-01` | 必需 | ISO 8601 日期 |
| `end_date` | string(date) | 例如 `2025-12-31` | 必需 | 包含结束日期；必须不早于 `start_date` |
| `granularity` | enum | `month`、`quarter`、`year` | 必需 | 当前页面支持月、季、年 |
| `geo_mode` | enum | `world`、`china` | 条件必需 | 仅地图接口使用 |
| `timezone` | string | 推荐 `Asia/Shanghai` | 可选 | 缺省按 `Asia/Shanghai` |
| `currency` | string | CNY、USD 等 ISO 4217 | 可选 | 若服务端支持币种换算可传 |

### 2.2 商品主数据

建议接口：`GET /api/v1/commodities`

必需响应字段：

| 字段 | 类型 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|---|
| `code` | string | 必需 | 否 | 稳定商品编码 |
| `name` | string | 必需 | 否 | 中文显示名 |
| `category` | string | 必需 | 否 | `energy`、`agriculture`、`metal` 等 |
| `default_unit` | string | 必需 | 否 | 例如 `元/吨`、`美元/桶` |
| `enabled` | boolean | 必需 | 否 | 是否允许前端选择 |
| `sort_order` | integer | 可选 | 是 | 缺省可按返回顺序排列 |
| `currency` | string | 条件必需 | 否 | 单位涉及货币时必需 |
| `price_type` | string | 可选 | 否 | 现货、期货结算价、月均价等 |
| `source_name` | string | 可选但强烈建议 | 否 | 数据来源名称 |

## 3. 推荐接口组织方式

首页一次最多显示 6 张图，推荐使用批量接口，减少并发请求：

`POST /api/v1/dashboard/charts/query`

请求示例：

```json
{
  "chart_ids": ["C01", "C02", "C04", "C06", "C07", "C11"],
  "commodity_code": "corn",
  "start_date": "2025-01-01",
  "end_date": "2025-12-31",
  "granularity": "month",
  "timezone": "Asia/Shanghai"
}
```

统一响应外壳：

```json
{
  "code": 0,
  "message": "ok",
  "request_id": "req_20260813_xxx",
  "data": {
    "commodity": {
      "code": "corn",
      "name": "玉米"
    },
    "charts": {
      "C01": {},
      "C02": {}
    }
  },
  "meta": {
    "generated_at": "2026-08-13T12:00:00+08:00",
    "timezone": "Asia/Shanghai",
    "partial": false
  }
}
```

也可以提供调试接口：`GET /api/v1/charts/{chart_id}`，查询参数沿用全局筛选。两种路由的图表数据体应完全一致。

### 3.1 通用约束

- 数值必须返回 JSON number，禁止返回 `"1,234"`、`"23%"` 等格式化字符串。
- 日期统一返回 ISO 8601。月/季/年数据建议返回该统计期的 `period_start` 和 `period_end`。
- 缺失值返回 `null`，禁止用 `0`、`-` 或空字符串代替。
- 数组应按时间升序返回；TopN 应按值降序返回。
- 单位必须随数据返回，不允许前端仅凭商品名称猜测单位。
- `updated_at` 表示数据更新时间，`source_name` 表示来源，二者建议所有业务接口提供。
- 颜色、字体、图例位置、ECharts 配置等展示字段不属于后端 API。
- 百分比统一返回百分数值，例如 12.5 表示 12.5%，不要混用 0.125。
- 金额必须同时给 `currency`；重量/数量必须给 `unit`。

## 4. C01–C12 图表接口需求

## C01 价格趋势

用途：展示商品价格及移动平均线。

建议数据体：

```json
{
  "unit": "元/吨",
  "currency": "CNY",
  "price_type": "monthly_average_spot",
  "points": [
    { "period_start": "2025-01-01", "value": 2037.0 }
  ],
  "source_name": "数据来源名称",
  "updated_at": "2026-08-13T10:00:00+08:00"
}
```

请求参数：

| 参数 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `commodity_code` | 必需 | 否 | 商品编码 |
| `start_date`、`end_date` | 必需 | 否 | 查询范围 |
| `granularity` | 必需 | 否 | 月/季/年 |
| `price_type` | 可选 | 可使用默认值 | 现货、收盘、结算、均价等；生产环境建议明确 |
| `currency` | 可选 | 否 | 需要换算时传入 |

响应字段：

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `points[].period_start` | 必需 | 否 | 时间点 |
| `points[].value` | 必需 | 否 | 原始价格 |
| `unit` | 必需 | 否 | 价格单位 |
| `currency` | 条件必需 | 否 | 涉及货币时必需 |
| `price_type` | 可选但建议 | 否 | 防止现货/期货口径混淆 |
| `points[].ma` | 可选 | **是** | 当前前端按滚动 5 期均值计算 |
| `source_name`、`updated_at` | 可选但强烈建议 | 否 | 数据追溯 |

前端可计算：移动平均线、季度/年度均值、显示日期、千分位。后端必须保证原始价格和单位真实。

## C02 环比/同比变化

用途：展示各期环比和同比百分比。

建议数据体：

```json
{
  "unit": "%",
  "points": [
    {
      "period_start": "2025-02-01",
      "mom_pct": 2.11,
      "yoy_pct": -1.42
    }
  ]
}
```

| 字段/参数 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| 全局筛选参数 | 必需 | 否 | 同 C01 |
| `points[].period_start` | 必需 | 否 | 当前期 |
| `points[].mom_pct` | 必需字段，可为 `null` | **是** | `(本期/上期-1)×100` |
| `points[].yoy_pct` | 必需字段，可为 `null` | **是，但需上年同期原值** | `(本期/上年同期-1)×100` |
| `calculation_method` | 可选但建议 | 否 | 说明均价、期末值等口径 |

若由前端计算，C01 返回范围必须额外包含“查询开始日前 1 期”和“上年同期”，否则首期环比/同比无法计算。分母为 0 或基期缺失时必须返回 `null`。

## C03 历史波动区间（布林带）

用途：价格、移动均值、上轨、下轨。

| 字段/参数 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| C01 原始价格点 | 必需 | 否 | 最小真实数据集 |
| `window_size` | 可选 | 是 | 当前前端默认 5 期 |
| `std_multiplier` | 可选 | 是 | 当前前端默认 2 |
| `points[].middle` | 可选 | **是** | 滚动均值 |
| `points[].upper` | 可选 | **是** | `middle + k×标准差` |
| `points[].lower` | 可选 | **是** | `middle - k×标准差` |
| `std_type` | 可选但建议 | 是 | 当前前端使用总体标准差，即除以 N |

建议后端只提供 C01 原始序列，由前端按统一公式计算；如果波动区间属于风控正式口径，则后端必须返回轨道值及算法版本。

## C04 异常监测（Z-score）

用途：按时间展示异常程度。

```json
{
  "thresholds": { "warning": 1.0, "critical": 2.0 },
  "points": [
    { "period_start": "2025-07-01", "z_score": 2.31, "level": "critical" }
  ],
  "method": "rolling_zscore",
  "window_size": 5
}
```

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `points[].period_start` | 必需 | 否 | 时间 |
| `points[].z_score` | 必需，或由 C01 计算 | **是** | 当前前端使用 5 期滚动 Z-score |
| `points[].level` | 可选 | **是** | 可根据阈值映射 |
| `thresholds` | 可选 | 是 | 当前展示临界值为绝对值 2 |
| `event_id`、`event_name` | 可选 | 否 | 对异常原因进行业务解释 |
| `method`、`window_size` | 正式风控场景建议必需 | 否 | 保证可复现 |

## C05 进出口趋势

旧版前端曾根据价格序列数学模拟进口、出口、净进口；该分支已从生产链路移除，当前接口缺少真实贸易记录时显示无数据/降级。

```json
{
  "unit": "亿美元",
  "currency": "USD",
  "points": [
    {
      "period_start": "2025-01-01",
      "import_value": 520.3,
      "export_value": 241.2,
      "net_import_value": 279.1
    }
  ]
}
```

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `points[].period_start` | 必需 | 否 | 统计期 |
| `points[].import_value` | 必需 | 否 | 真实进口额或进口量 |
| `points[].export_value` | 必需 | 否 | 真实出口额或出口量 |
| `points[].net_import_value` | 可选 | **是** | `import_value - export_value` |
| `unit` | 必需 | 否 | 同一图三条线必须同单位 |
| `currency` | 金额口径必需 | 否 | 例如 USD/CNY |
| `trade_basis` | 可选但建议 | 否 | 金额/数量、海关口径、是否含转口等 |

禁止前端补造进口/出口值。金额与数量不能在同一序列混用。

## C06 供需库存

旧版前端曾由模拟进出口值进一步生成 Supply/Demand/Stock；该分支已从生产链路移除，供需和库存缺失时不再合成数值。

```json
{
  "metric_mode": "index",
  "unit": "指数点",
  "points": [
    {
      "period_start": "2025-01-01",
      "supply": 101.2,
      "demand": 98.4,
      "stock": 93.7
    }
  ]
}
```

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `points[].period_start` | 必需 | 否 | 统计期 |
| `points[].supply` | 必需 | 否 | 供应量或供应指数 |
| `points[].demand` | 必需 | 否 | 需求量或需求指数 |
| `points[].stock` | 必需 | 否 | 期末库存或库存指数 |
| `metric_mode` | 必需 | 否 | `physical` 或 `index` |
| `unit` | 必需 | 否 | 指数模式可为“指数点” |
| `stock_to_use_ratio` | 可选 | **是，前提是口径一致** | 库存消费比 |
| `balance` | 可选 | **是** | 可按供应、需求和库存变化计算，但需后端确认公式 |

若供应、需求和库存单位不同，应分别返回 `supply_unit`、`demand_unit`、`stock_unit`，前端需要双轴或归一化后再画，不能强行使用单轴。

## C07 进口来源 Top10

```json
{
  "total_value": 580.0,
  "unit": "亿美元",
  "currency": "USD",
  "items": [
    {
      "partner_code": "BR",
      "partner_name": "巴西",
      "value": 220.0,
      "share_pct": 37.93,
      "rank": 1
    }
  ]
}
```

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `items[].partner_name` | 必需 | 否 | 来源国家/地区 |
| `items[].partner_code` | 可选但建议 | 否 | ISO 3166 或业务编码 |
| `items[].value` | 必需 | 否 | 进口额或进口量 |
| `total_value` | 必需（若未返回份额） | 否 | 全部来源合计，不只是 Top10 合计 |
| `items[].share_pct` | 必需（若未返回总值） | **是** | `value/total_value×100` |
| `items[].rank` | 可选 | **是** | 按值降序生成 |
| `unit`、`currency` | 必需/条件必需 | 否 | 业务口径 |
| `others_value` | 可选但建议 | **是，若有全量列表** | 非 Top10 合计 |

旧版固定国家列表/估算桑基数据已从生产链路移除；当前 C07/C08 只能使用后端贸易流记录，缺失时显示无数据或降级标记。

## C08 出口目的 Top10

字段结构与 C07 相同，将来源方语义改为出口目的地。请求可增加 `trade_direction=export`，响应中使用同一组 `partner_*` 字段。

**真实性要求：目的地排名必须由后端真实贸易流记录提供；前端只负责排序、Top10 截取和在总量齐全时计算份额。**

前端可补全：排序、Top10 截取、份额、其他项；前提是后端提供全量目的地金额/数量及总量。

## C09 市场结构

当前展示的是商品用途/消费结构。生产接口必须明确 `structure_type`，避免“用途结构”“来源结构”“品类结构”混淆。

```json
{
  "structure_type": "end_use",
  "as_of": "2025-12-31",
  "unit": "万吨",
  "total_value": 10000,
  "segments": [
    {
      "segment_code": "feed_processing",
      "segment_name": "饲料加工",
      "value": 4500,
      "share_pct": 45.0
    }
  ]
}
```

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `structure_type` | 必需 | 否 | 当前建议 `end_use` |
| `as_of` 或统计区间 | 必需 | 否 | 结构对应时间 |
| `segments[].segment_name` | 必需 | 否 | 结构项名称 |
| `segments[].value` | 必需，或以份额替代 | 否 | 业务值 |
| `segments[].share_pct` | 必需，或以 value+total 替代 | **是** | 占比 |
| `total_value`、`unit` | 条件必需 | 否 | 返回业务值时必需 |

旧版各商品结构比例来自前端固定数组；该分支已从生产链路移除，当前 C09 只接受后端结构记录。

## C10 贸易—价格联动分析

当前图形为“贸易变化 × 商品价格”的气泡联动。真实接口必须返回同频、同时间对齐的价格与进出口观测值。

```json
{
  "factor": {
    "code": "trade_change",
    "name": "贸易总额变化",
    "unit": "业务单位"
  },
  "target": {
    "code": "commodity_price",
    "unit": "元/吨"
  },
  "observations": [
    {
      "period_start": "2025-01-01",
      "factor_value": 1.1,
      "target_value": 2037.0
    }
  ],
  "statistics": {
    "correlation": 0.63,
    "slope": 42.1,
    "intercept": 2180.0,
    "lag_periods": 0,
    "sample_size": 12
  }
}
```

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `factor.code/name/unit` | 必需 | 否 | 解释横轴（当前为贸易变化）含义 |
| `target.unit` | 必需 | 否 | 解释纵轴 |
| `observations[].period_start` | 必需 | 否 | 对齐依据 |
| `factor_value` | 必需 | 否 | 真实贸易总额变化 |
| `target_value` | 必需 | 否 | 真实商品指标值 |
| `correlation` | 可选 | **是** | 前端可计算 Pearson r |
| `slope`、`intercept` | 可选 | **是** | 前端可做一元线性回归 |
| `lag_periods` | 可选/正式分析建议后端提供 | 部分可计算 | 滞后期需有明确选择算法 |
| `sample_size` | 可选 | **是** | 有效配对数量 |

旧版 `weatherZ` 固定数组已不再进入生产图表；若后续新增气象联动，必须另接真实气象接口。

## C11 产品风险画像

旧版五维风险值曾由价格、模拟来源份额、年份和数据长度拼装；该分支已从生产链路移除，当前风险图只接受后端 `riskValues` 及其模型元数据。

```json
{
  "model_code": "commodity_risk_v1",
  "model_version": "1.0.0",
  "as_of": "2025-12-31",
  "dimensions": [
    {
      "code": "abnormal_volatility",
      "name": "异常波动",
      "score": 62.0,
      "max_score": 100,
      "weight": 0.2,
      "level": "medium"
    }
  ],
  "overall_score": 58.4
}
```

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `dimensions[].code` | 必需 | 否 | 稳定维度编码 |
| `dimensions[].name` | 必需 | 否 | 当前五维：异常波动、价格压力、来源集中、外部扰动、库存脆弱 |
| `dimensions[].score` | 必需 | **仅部分维度可算** | 0–max_score |
| `dimensions[].max_score` | 必需 | 可默认 100，但建议后端给 | 雷达轴上限 |
| `model_code`、`model_version` | 正式场景必需 | 否 | 风险结果必须可追溯 |
| `weight` | 可选/综合分必需 | 否 | 综合评分权重 |
| `overall_score` | 可选 | 是，若权重齐全 | 综合风险分 |
| `level`、`explanation` | 可选 | level 可映射 | 风险等级和解释 |

前端可从 C01/C04 派生价格波动，从 C07 派生来源集中度（如 HHI）；“外部扰动”和“库存脆弱”缺少真实原始数据时不能补造。

## C12 综合指标 / 贡献

当前图表优先读取后端返回的 `index` 与三组 contribution 数组；任一必需数组缺失时显示无数据。历史的单品归一化分支仅保留在兼容选项构建器测试中，不等同于正式综合指数。

```json
{
  "index_code": "commodity_situation_index",
  "index_name": "物资综合态势指数",
  "base_period": "2025-01-01",
  "base_value": 100,
  "points": [
    {
      "period_start": "2025-02-01",
      "index_value": 102.4,
      "period_change": 2.4,
      "contributions": [
        { "component_code": "price", "component_name": "价格", "value": 1.2 }
      ]
    }
  ],
  "methodology_version": "1.0.0"
}
```

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `index_code`、`index_name` | 正式综合指数必需 | 否 | 指数身份 |
| `base_period`、`base_value` | 必需 | 简单单品指数可默认首期=100 | 基期定义 |
| `points[].period_start` | 必需 | 否 | 统计期 |
| `points[].index_value` | 必需 | 单品价格指数可由 C01 计算 | 综合指数必须后端计算 |
| `points[].period_change` | 可选 | **是** | 当前期指数减上期指数 |
| `contributions[]` | 正式多因子贡献图条件必需 | 否 | 各分项对总指数的贡献 |
| `methodology_version` | 正式综合指数必需 | 否 | 算法版本 |

如果后端暂时没有综合指数，可明确返回 `index_type=single_price_normalized`，前端继续使用单品价格归一化，但页面文案不应称为多因素综合指数。

## 5. 首页地图与附属信息接口

## M01 世界贸易/运输飞线

**贸易飞线必须使用贸易记录关联的真实仓储节点，不得把中国国家中心点当作目的地。**

建议接口：`GET /api/v1/map/routes`

当前页面使用的等价数据库接口为
`GET /api/map/layers/trade-route?commodity={commodity}&year={year}&measure=quantity`；其中
`measure` 可选 `quantity`（默认）或 `value`，它保留
`items`、`warnings`、`sourceRecordIds` 兼容字段，并在每条路线的 `origin`/`destination`
（同时提供 `from`/`to`）节点对象中返回仓储主数据字段。

请求必需：`commodity_code`、`start_date`、`end_date`；可选 `direction`、`limit`。

```json
{
  "unit": "万吨",
  "routes": [
    {
      "origin_code": "BR",
      "origin_name": "巴西",
      "origin_longitude": -47.9,
      "origin_latitude": -15.8,
      "destination_code": "CN-SH",
      "destination_name": "上海",
      "destination_longitude": 121.47,
      "destination_latitude": 31.23,
      "destination_node_type": "warehouse",
      "warehouse_id": "WH-CN-SH-001",
      "value": 125.6
    }
  ],
  "mappingStats": {
    "measure": "quantity",
    "mappedRecordCount": 1,
    "unmappedRecordCount": 0,
    "mappedAmount": 125.6,
    "unmappedAmount": 0,
    "unmappedQuantity": 0,
    "unmappedValue": 0,
    "unit": "万吨",
    "reasonCode": "available"
  }
}
```

必需字段：起点经纬度、终点经纬度。真实业务展示还应提供 `value` 和 `unit`。名称、编码、运输方式、占比可选。中国侧端点若为仓储，必须提供 `warehouse_id`/`warehouseId`、仓储类别和 `nodeType=warehouse`。颜色和飞线速度由前端补全。没有仓储关联的贸易记录不应回退到中国中心点。

路线项目同时返回 `measureType`、`amount` 和 `unit`；数量模式返回 `quantity`/`volume`，金额模式返回 `tradeValue`，不同单位不得混合汇总。空结果时，`mappingStats.reasonCode` 用于区分无贸易记录、无仓库分配、仓库主数据不可用和分配校验失败。若当前口径包含多个未换算单位，`mappedAmount`/`unmappedAmount` 置为 `null`，并通过 `mappedAmountByUnit`/`unmappedAmountByUnit` 分别返回各单位统计，前端不得把这些数值合并排名。

## M02 中国三级下探边界

当前接口：优先读取 `/geojson/{adcode}.json`，失败后请求 `/api/geojson/areas_v3/bound/{adcode}_full.json`。

GeoJSON 最低要求：

- 根对象 `type = FeatureCollection`；
- `features[]` 必须包含 `geometry`；
- `properties.name` 必需；
- 可继续下探的区域必须有 `properties.adcode`；
- `properties.center` 或 `properties.centroid` 推荐，格式为 `[longitude, latitude]`；
- 坐标系必须明确。当前几何和业务点默认按经纬度使用，若使用 GCJ-02/BD-09 必须统一转换。

边界可作为静态资源由前端/Nginx托管，不必进入业务数据库。

## M03 灾害事件点

建议接口：`GET /api/v1/map/disasters`

请求参数：`start_date`、`end_date` 必需；`bbox`、`adcode`、`type`、`level` 可选。

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `id` | 必需 | 否 | 事件唯一标识 |
| `name` | 必需 | 否 | 事件名称 |
| `longitude`、`latitude` | 必需 | 否 | 点位 |
| `type` | 必需 | 否 | 地震、洪涝、台风、滑坡等 |
| `level` | 必需 | 否 | 业务等级 |
| `occurred_at` | 必需 | 否 | 发生时间 |
| `magnitude` 或 `severity_value` | 条件必需 | 否 | 当前点大小使用该值 |
| `materials[]` | 可选 | 否 | 需求物资 |
| `affected_population`、`economic_loss`、`note` | 可选 | 否 | 详情解释 |
| 颜色、点大小 | 不需要后端 | **是** | 前端按类型和量级映射 |

不同灾种不能都称为“震级”；建议统一使用 `severity_value` + `severity_unit`，地震可额外返回 `magnitude`。

## M04 物资储备库

建议接口：`GET /api/v1/map/warehouses`

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `id`、`name` | 必需 | 否 | 储备库身份 |
| `longitude`、`latitude` | 必需 | 否 | 点位 |
| `category` | 必需 | 否 | 中央库、省级库等 |
| `stock_quantity` | 必需 | 否 | 当前库存量 |
| `stock_unit` | 必需 | 否 | 吨、件、箱等 |
| `capacity` | 可选但建议 | 否 | 容量，用于计算储备率 |
| `status` | 可选 | **可按阈值计算** | 充足、正常、偏低 |
| `commodity_breakdown[]` | 可选 | 否 | 分商品库存 |
| `updated_at` | 强烈建议 | 否 | 库存时效非常重要 |

## M05 天气报告

建议接口：`GET /api/v1/weather/current`

请求：`latitude`、`longitude` 必需；`timezone`、`forecast_days` 可选。也可使用 `adcode` 查询，但后端仍应返回代表点坐标。

| 字段 | 必需性 | 前端可补全 | 说明 |
|---|---|---|---|
| `location.id/name/latitude/longitude` | 必需 | 否 | 地点信息 |
| `condition` | 必需 | 否 | 天气描述 |
| `temperature` | 必需 | 否 | 摄氏度 |
| `apparent_temperature` | 必需 | 否 | 体感温度 |
| `humidity_pct` | 必需 | 否 | 湿度 |
| `precipitation_mm` | 必需 | 否 | 降水 |
| `wind_speed_kmh` | 必需 | 否 | 风速 |
| `pressure_hpa` | 必需 | 否 | 气压 |
| `visibility_km` | 必需 | 否 | 能见度 |
| `wind_direction_deg` | 可选 | **可转换中文风向** | 推荐返回角度而非中文 |
| `icon_code` | 可选 | **可映射图标** | 不建议后端直接返回 emoji |
| `risk` | 可选/业务预警必需 | 部分可按阈值映射 | 正式风险应由后端规则输出 |
| `trend[]` | 必需（当前小趋势图） | 否 | 每项至少包含 `time`、`temperature` |
| `observed_at` | 必需 | 否 | 实况时间，替换当前固定更新时间 |

中国全国概览可由前端对多个站点做简单均值，但正式全国天气结论不建议用算术平均，应由后端提供区域加权结果。

## 6. 分析工作台附加数据

### 6.1 顶部四个指标卡

当前“最新值、环比变化、异常评分、数据覆盖”均可从 C01/C04 前端确定性生成，不需要单独接口：

- 最新值：C01 最后一个非空值；
- 环比：C02 的最后一期 `mom_pct`；
- 异常评分：C04 最后一期 Z-score 与阈值映射；
- 数据覆盖：有效数据点数量。

如果后端需要统一业务口径，也可在批量接口 `summary` 中直接返回，但不得与图表明细矛盾。

### 6.2 区域/指标表格

旧版表格曾将价格乘以固定区域系数和正弦扰动生成；该分支已从生产链路移除，当前工作台没有真实区域序列时显示缺失状态。

建议接口：`GET /api/v1/workbench/region-series`

```json
{
  "metric_code": "import_value",
  "unit": "亿美元",
  "periods": ["2025-08-01", "2025-09-01"],
  "rows": [
    {
      "region_code": "BR",
      "region_name": "巴西",
      "values": [42.1, 45.0],
      "mom_pct": 6.89
    }
  ]
}
```

必需：`metric_code`、`unit`、`periods[]`、`rows[].region_name`、与 periods 等长的 `values[]`。`mom_pct` 可由前端计算。区域编码、数据来源、更新时间建议提供。

## 7. AI 数据简报 SSE 接口

当前前端实际请求：

`POST /api/reports/{source}/generate/stream?force={true|false}`

其中 `{source}` 为 `eia`、`gdacs`、`fao`、`openmeteo`、`epu`、`shipping` 或 `gscpi`。普通读取使用同一前缀下的 `latest`、`history` 和 `render` 接口。

协议：Server-Sent Events，响应头至少应包含：

```text
Content-Type: text/event-stream
Cache-Control: no-cache
Connection: keep-alive
```

请求参数：

| 参数 | 必需性 | 说明 |
|---|---|---|
| `source` | 必需 | 已注册的简报数据源 |
| `force` | 可选 | `true` 时强制生成新版本；默认读取/复用最新版本 |

事件顺序及数据格式：

```text
event: status
data: {"stage":"preparing","message":"正在准备数据…"}

event: token
data: {"text":"总体价格..."}

event: meta
data: {"reportId":123,"dataAsOf":"2025-12-31"}

event: complete
data: {"result":{},"markdownLength":1234}

event: error
data: {"code":"generation_failed","message":"可显示的错误信息"}
```

实际事件为 `status`、`token`、`meta`、`complete`、`error`；`token` 携带 Markdown 增量文本，`complete` 返回已保存报告摘要，`error` 携带稳定错误码和可显示信息。历史简报通过后端 `history` 接口读取，不依赖前端 `sessionStorage`。

## 8. 已归档的未接入正式页面旧图表组件

以下组件已从当前主源码删除；本表仅保留历史接口约定，`App.vue` 和 `AdminWorkspace.vue` 当前没有引用它们。若后续重新启用，应先补齐正式接口和测试，再恢复组件：

| 旧组件 | 当前状态 | 可复用数据 |
|---|---|---|
| `EnergyPriceChart.vue` | 已归档 | C01 + 前端计算 C03/C04 |
| `DualAxisAgriChart.vue` | 已归档 | C01 + C10 因子序列 |
| `CommodityForceGraph.vue` | 已归档 | C10 多因子/商品相关关系 |
| `CommodityNetworkChart.vue` | 已归档 | 网络节点、边及相关系数；若启用需新增网络接口 |
| `CommodityDeviationCards.vue` | 已归档 | C01 + C04 |
| `DashboardPanel.vue` | 已归档 | C01、C02、C04 汇总 |
| `ImportSankeyChart.vue` | 已归档 | C07 全量来源数据，可计算份额与 HHI |
| `TradeSankeyChart.vue` | 已归档 | C07/C08 流向数据；若展示“来源→商品→用途”需新增完整流向接口 |
| `GisDisasterChart.vue` | 已归档 | M03 + M04；原功能与正式地图重复 |
| `WorldMap2D.vue` | 已归档 | M01 + 世界边界静态资源 |
| `ChinaMapView.vue` | 已归档 | 旧中国区域钻取地图；当前地图使用 `MapChart` 的 Cesium/GeoJSON 路径 |
| `CalendarHeatmap.vue` | 已归档 | 若启用需每日 `date` + `risk_score(0–100)`；旧数据含随机噪声，不能直接生产使用 |
| `GaugeChart.vue` | 已归档 | 若启用需指标 `name/value/min/max/unit`；覆盖率、响应时效等必须来自后端真实统计 |
| `BriefingPanel.vue` | 已归档 | 与 AI SSE 简报不同，属于旧事件列表展示 |

## 9. 前端可补全字段总表

以下字段在原始数据充分且算法口径已确认时，可以由前端生成：

| 可补全项 | 输入依赖 | 当前算法/规则 |
|---|---|---|
| 月/季/年聚合 | 时间序列 | 当前按期内算术平均 |
| 移动平均 MA | C01 价格 | 5 期滚动均值 |
| 布林带上下轨 | C01 价格 | 5 期均值 ± 2×总体标准差 |
| Z-score | C01 价格 | 5 期滚动 `(x-mean)/std` |
| 环比 | 当前值、上期值 | `(current/previous-1)×100` |
| 同比 | 当前值、上年同期值 | `(current/last_year-1)×100` |
| 净进口 | 进口、出口同口径值 | `import-export` |
| 份额 | 分项值、完整总值 | `item/total×100` |
| 排名/Top10/其他 | 全量分项 | 值降序 |
| HHI | 来源份额 | 份额小数平方和×10000 |
| 相关系数 | 成对观测 | Pearson r |
| 一元回归线 | 成对观测 | 最小二乘 slope/intercept |
| 简单单品指数 | C01 价格 | `value/base_value×100` |
| 当前期指数变化 | 指数序列 | `current-previous` |
| 状态文字、颜色、图标 | 数值+阈值 | 纯展示映射 |
| 中文风向 | 风向角度 | 角度区间映射 |

以下数据**不应由前端补全**：真实进出口、真实供需库存、区域业务值、用途结构、灾情、仓库库存、正式风险维度、正式综合指数及分项贡献、气象观测值、AI 简报事实依据。

## 10. 错误、空数据与部分成功约定

建议 HTTP 状态：

| 状态 | 场景 |
|---|---|
| 200 | 成功；批量接口允许 `partial=true` |
| 400 | 参数格式错误 |
| 404 | 商品、图表或区域不存在 |
| 422 | 参数合法但当前口径不支持 |
| 429 | 请求过频 |
| 500 | 服务内部错误 |
| 503 | 上游数据源暂不可用 |

批量接口部分失败示例：

```json
{
  "code": 0,
  "data": {
    "charts": { "C01": { "points": [] } },
    "errors": [
      { "chart_id": "C06", "code": "DATA_SOURCE_UNAVAILABLE", "message": "供需数据暂不可用" }
    ]
  },
  "meta": { "partial": true }
}
```

空数据必须返回空数组和正常结构，不要把“无数据”作为 500。前端可显示空态；不应自动回退到其他年份的值而不提示用户。

## 11. 联调优先级

### P0：先替换虚假业务数据

1. C01 真实价格基础序列；
2. C05 真实进出口趋势；
3. C06 真实供需库存；
4. C07/C08 真实贸易伙伴排名；
5. C09 真实市场结构；
6. M03/M04 灾害和仓库；
7. 分析工作台真实区域表格。

### P1：可由基础数据派生

1. C02 环比同比；
2. C03 布林带；
3. C04 Z-score；
4. C10 相关性（后端先提供真实对齐因子）；
5. 工作台四个摘要卡。

### P2：需要业务模型确认

1. C11 风险画像模型；
2. C12 正式综合指数与贡献；
3. AI 数据简报事实数据注入和引用来源；
4. 世界真实贸易/运输飞线。

## 12. 联调验收检查表

- [ ] 当前注册表中的 16 个正式图表均有明确数据来源或明确派生关系。
- [ ] 所有数值为 number，缺失值为 null。
- [ ] 每个金额/数量字段都有单位，金额有币种。
- [ ] 月/季/年统计口径一致，日期均为 ISO 8601。
- [ ] C02 首期环比和同比能正确处理基期缺失。
- [ ] C05/C06/C08/C09/C11 和区域表格不再使用前端模拟值。
- [ ] C07/C08 的总量是全量总计，不是 Top10 自身合计。
- [ ] C10 因子与价格按相同时间粒度和时间点对齐。
- [ ] C11/C12 返回模型或算法版本。
- [ ] 地图经纬度坐标系统一。
- [ ] SSE 事件字段严格符合约定，正常结束发送 `complete`，异常发送 `error`。
- [ ] 数据源、更新时间和请求 ID 可追溯。
