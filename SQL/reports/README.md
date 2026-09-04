# 持久化简报数据

本目录的数据结构和演示数据来自 `swfsa/material-map-2` 的提交
`bd6a25c3d7e65b6cd6ffaeaed5b9e13f01c1c6e1`。

不要直接执行这些 MySQL dump。请从项目根目录运行：

```powershell
python -m server.migrate_reports
python -m server.migrate_reports --yes
```

迁移程序只连接 `.env` 中 `DATABASE_URL` 指定的数据库，移除 dump 中的数据库切换语句，
并在覆盖同名报告表前将旧表重命名为带 UTC 时间戳的备份。现有
`material_records` 不在迁移范围内。

`fact_bdi` 由 `fact_bdi.sql` 创建，按 `period` 唯一保存 BDI 日度事实。导入模板位于
`datasources/bdi.template.csv`，先预检再确认写入：

```powershell
python -m server.bdi_import datasources/bdi.template.csv --dry-run
python -m server.bdi_import datasources/bdi.template.csv --yes
```

导入只更新数据库，不直接调用模型；下一轮报告调度会按 source revision 生成 BDI 简报。

迁移完成后，如需为未预置报告的数据源生成首份报告：

```powershell
python -m server.generate_initial_reports
```
