# 物资态势监测系统技术摘要

## 运行链路

Vue 3 + Vite + ECharts + Cesium（地图按需加载）+ FastAPI + SQLModel/MySQL + SSE。

正式后端入口只有 `server.main`；`app.main` 只保留历史预览兼容导出，不再维护第二套启动生命周期。开发演示统一使用：

```text
npm run dev:all
  ├─ 后端 http://127.0.0.1:8765
  └─ 前端 http://127.0.0.1:3000
```

## 前端链路

- `src/App.vue` 提供 `/screen`、`/workbench` 和 `/charts/:id` 三类视图。
- 首页固定六个图表槽位；`DashboardChartSlot` 只接受带 `meta` 的后端图表响应，缺数据时显示明确的无数据状态。
- `MapChart` 使用 `/api/map` 真实图层接口，Cesium 与 GeoJSON 延迟加载；地图失败可独立重试，不阻塞首屏图表。
- 旧的本地地球、灾害、天气浮层和旧图表组件已从生产依赖图移除。保留在测试中的行情夹具仅用于选项构建兼容测试，不参与运行时数据展示。

## 核心接口

```text
GET /api/health
GET /api/health/live
GET /api/health/ready
GET /api/dashboard/readiness
GET /api/dashboard/charts
GET /api/dashboard/charts/{chart_id}/trace
GET /api/dashboard/charts/{chart_id}/records
GET /api/dashboard/commodities
GET /api/dashboard/coverage
GET /api/data/status
GET /api/map/layers/{layer_id}
GET /api/reports/{source}/latest
GET /api/reports/{source}/history
POST /api/reports/{source}/generate
POST /api/reports/{source}/generate/stream
```

健康与就绪响应都包含 `status`、`checks`、`degradedReasons` 和 `checkedAt`。图表元数据包含覆盖频率、截至日期、过期状态和降级原因；年度值不会伪装成月度值。

## 单机稳定运行

Windows 单机部署使用 `server.data_runtime` 统一执行启动检查、每日更新、快照验证和发布回滚。每次通过校验的数据发布都会生成不可变 SQLite 快照，服务读取顺序为 MySQL → 完全匹配的本机快照 → 结构化 503。快照指针以原子文件切换，更新期间继续服务旧快照；运行目录、备份、发布锁和 JSONL 日志说明见 [LOCAL_DATA_RUNTIME.md](LOCAL_DATA_RUNTIME.md)。

本机正式前端由 FastAPI 在 `LOCAL_SERVE_FRONTEND=true` 时托管；容器和 nginx 部署保持原有前后端分离配置。

## 数据与降级原则

数据库、模型和外部检索分别报告状态。新闻检索不可用时仅使用带 `isDemo`/`fallbackReason` 标记的演示结果；商品目录接口失败时显示缓存或过期状态，不伪装成实时目录。

## 验证命令

```text
npm test
npm run test:python
npm run build
npm run demo:preflight
npm run check
```
