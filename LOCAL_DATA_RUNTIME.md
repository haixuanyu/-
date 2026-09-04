# 单机数据运行说明

本机正式运行由一个 FastAPI 服务托管已构建的前端。核心图表、图表详情和地图图层优先读取 MySQL；数据库不可用、数据发布中或查询超时时，服务只读取最近一次通过完整性和契约检查的 SQLite 快照。快照不生成模拟值，也不跨商品、年份、频率或地域口径借用数据。

## 首次启动

在项目根目录执行：

```powershell
npm run build
.\.venv\Scripts\python.exe -m server.data_runtime startup-check
.\scripts\start_local_app.ps1
```

浏览器访问 `http://127.0.0.1:8765/`。正式前端由 FastAPI 托管，不需要长期运行 Vite 开发服务。

`startup-check` 会先验证当前快照；只有快照不存在或损坏时，才从当前已审计 MySQL 生成完整初始快照。快照发布前不会改变 `current.json`，生成过程崩溃也不会暴露半成品。

## 日常维护

```powershell
# 只采集、校验并生成预检报告，不写数据库、不发布
.\scripts\run_data_maintenance.ps1 -Mode daily-update -Preflight

# 备份、批次更新、摘要重建、全量快照审计并原子发布
.\scripts\run_data_maintenance.ps1 -Mode daily-update

# 查看数据库、快照、最近失败、备份数量和下一次任务时间
.\scripts\run_data_maintenance.ps1 -Mode status

# 验证当前快照文件、SQLite 完整性和每条响应哈希
.\scripts\run_data_maintenance.ps1 -Mode verify-snapshot

# 按发布运行编号回滚原始批次、摘要批次和旧快照指针
.\scripts\run_data_maintenance.ps1 -Mode rollback-publication -RunId <发布运行编号>
```

更新期间核心读取固定使用旧快照；硬校验、覆盖审计或发布后健康检查失败时，旧指针保持不变，已发布批次按发布运行编号逆序补偿回滚。

## 任务计划

先预览，不会修改 Windows 任务：

```powershell
.\scripts\install_local_tasks.ps1 -Action Preview
```

确认后安装：

```powershell
.\scripts\install_local_tasks.ps1 -Action Install
.\scripts\install_local_tasks.ps1 -Action Status
```

任务包括：用户登录启动正式服务、每天北京时间 03:30 更新、登录后约 2 分钟启动检查。任务设置为错过后补跑、同名任务不并行、失败后每分钟重试最多五次，且不唤醒电脑。卸载只移除这三个同名任务，不删除数据、快照或备份：

```powershell
.\scripts\install_local_tasks.ps1 -Action Uninstall
```

## 状态含义

- `live`：当前请求来自 MySQL。
- `local-snapshot` / `snapshot-read-only`：当前请求来自本机验证快照，同时保留 `sourceProvider=mysql` 作为原始来源说明。
- 快照年龄超过 24 小时显示黄色提示，超过 72 小时显示红色提示；数据仍可查看。
- 没有完全匹配的快照时返回结构化 503，不用其他地域、年份、商品或气象指标替代。

网页中的核心数据状态条和逐层地图详情会显示来源、快照生成时间、陈旧等级、记录数、截至时间、地域口径及警告。`GET /api/data/status` 提供同一运行时的脱敏状态。

## 资讯与事件证据仓库

资讯看板读取 `tmp/event_intelligence.sqlite3` 中最近一次成功快照，后台调度器每 10 分钟刷新资讯、每 5/10/30 分钟刷新灾害/事件/政策来源。单独来源失败只会进入熔断和诊断，不会清空其他来源。

首次部署或需要补齐 2021 年以来的官方事件时，可手动运行：

```powershell
& .venv\Scripts\python.exe -m server.event_intelligence backfill --start 2021-01-01 --end (Get-Date -Format yyyy-MM-dd) --sources gdacs,usgs_earthquake
```

需要冲突/黑海候选证据时，可额外执行一次 `--sources ucdp`。该命令使用 UCDP 官方 GED 25.1 版本化压缩包并只写入 2021 年以来的行；未设置令牌或 `UCDP_CSV_URL` 时，定时任务不会重复下载完整压缩包：

```powershell
& .venv\Scripts\python.exe -m server.event_intelligence backfill --start 2021-01-01 --end (Get-Date -Format yyyy-MM-dd) --sources ucdp
```

重复运行使用 `sourceId + externalId + contentHash` 幂等写入，并保留修订记录。`GET /api/events` 查询事件仓库，`GET /api/event-insights` 返回达到证据门槛的异常窗口候选驱动；接口不会把不足证据的事件写成因果结论。

## 文件位置与保留

- 快照：`runtime/snapshots/`，当前指针为 `current.json`。
- 运行状态与发布日志：`runtime/state/`、`runtime/logs/`。
- MySQL 压缩备份：`runtime/backups/`。
- 保留最近 30 天且至少最近 12 个成功快照；当前快照和上一快照不会自动清理。

`runtime/` 已加入 Git 忽略规则。连接密码不写入备份报告、运行日志或命令行；备份子进程只通过环境传递密码。
