# 数据渲染图表检验与优化执行说明

## 已接入的检查

- `src/utils/chartDataValidation.js` 在进入 ECharts 前检查日期顺序、时间序列长度和 `NaN/Infinity`，并把缺口归一化为 `null`；问题写入对应图表的 `meta.qualityIssues`，不会伪造数据。
- `src/utils/dashboardPerformance.js` 采集接口、首图、全图、图表构建和图表渲染耗时。长任务同时保留原始值和“与图表批次重叠”的归因值，避免把 Cesium 地图初始化误判为图表耗时。
- `src/utils/chartOptionOptimization.js` 为系列、坐标轴和 dataset 添加稳定 ID，将等长类目序列转为 dataset，并明确关闭坐标轴 tick 对齐。
- `src/components/DashboardChartSlot.vue` 通过统一渲染队列和 option 缓存，限制首屏六图的同帧工作量；审计页面会把性能结果写入 `data-dashboard-chart-audit`。
- `src/composables/useDashboardChartBatch.js` 对筛选切换执行 150ms latest-only 防抖；`src/state/dashboardChartData.js` 会静默处理主动取消，并限制预取为 250ms 悬停后单任务。
- 后端图表构建按商品—指标—时间窗口规划查询，C16 气象基线与价格/供需读取隔离；构建并发由 `CHART_BUILD_CONCURRENCY` 限制，`Server-Timing` 暴露 queue/db/build/serialize 分段。
- readiness 优先读取已缓存图表元数据，不再在筛选切换时触发全量构建；普通重试执行缓存重验证，强制重建仅由显式 `refresh=true` 运维调用触发。

## 性能门槛

| 指标 | 门槛 |
|---|---:|
| 热请求 p95 | ≤ 500 ms |
| 数据就绪后首图 p95 | ≤ 600 ms |
| 六图全部完成 p95 | ≤ 1,500 ms |
| 图表批次内最长任务 | ≤ 200 ms |

`npm run audit:charts` 还会硬性校验图表组请求 p95（默认 2,000 ms）和完整三组窗口 p95（默认 6,000 ms）。任一超标都会返回非零退出码；因此旧的约 9 秒请求 p95 不能再只凭数据契约通过。

## 执行命令

```text
npm test
npm run build
npm run test:python
npm run audit:charts
npm run check
```

`audit:charts` 覆盖 5 个品种 × 2020–2026 共 35 个窗口。每个窗口拆成 6/6/4 张图请求，避免冷启动一次构建 16 张图超过接口同步超时；结果写入 `output/chart_contract_audit.json`。

除通用日期、长度和非有限值校验外，每个年度窗口还会单独检查 C18：必须有真实日期、至少一个有限的 `supplyGap` 供需压力值、各压力数组与日期对齐，且不能处于 `unavailable`/`frequencyMismatch`。库存历史不足时允许 `composite` 保持 `null`，由前端展示真实的供需压力并明确标注“此前同频基准不足”，不以伪造库存或放大权重来填充。

浏览器回归使用 `/screen?chartAudit=1`，至少检查 1280×720、1920×1080 两个视口，并覆盖 3D、2D 和一次时间/品种切换。性能结果可直接读取页面根节点的 `data-dashboard-chart-audit` 属性。
