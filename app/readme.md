# 报表服务说明

`app` 是报表域的实现层，由正式入口 `server.main` 挂载。它不再提供独立的 `/chat` 应用或第二个 FastAPI 进程。

## 数据流

```text
数据库记录
  → Source Repository
  → 确定性 Analytics
  → 可选模型解释 / Web Search
  → ReportResponse
  → ReportIR / HTML / Markdown / SSE
  → /api/reports/{source}/*
```

新增数据源时，在 `app/sources/{source}` 实现 repository、analytics、schemas、prompt、service 和 mapper，并在 `app/reporting/registry.py` 注册。公共的证据校验、渲染和持久化逻辑无需重复实现。

## 现用接口

```text
GET  /api/reports/{source}/latest
GET  /api/reports/{source}/history
GET  /api/reports/{source}/history/{report_id}
GET  /api/reports/{source}/history/{report_id}/render
POST /api/reports/{source}/generate
POST /api/reports/{source}/generate/stream
```

历史静态预览仍通过 `app.main` 的兼容导出访问；正式启动、调度器和数据库初始化统一由 `server.main` 管理。
