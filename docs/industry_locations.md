# 工业地点数据接入

`fact_industry_locations_export.sql` 和带 `(1)` 的文件内容相同。它们包含约 34.4 万条矿山、矿区和港口地点。项目不会直接执行其中的 `CREATE DATABASE`、`USE` 或 `DROP TABLE`，而是把数据解析到独立的 `industry_locations` 表。

## 先做小范围校验

```powershell
.\.venv\Scripts\python.exe -m server.industry_import "D:\downloada\fact_industry_locations_export.sql" --max-rows 100
```

## 全量只读校验

```powershell
.\.venv\Scripts\python.exe -m server.industry_import "D:\downloada\fact_industry_locations_export.sql"
```

## 写入数据库

确认 `invalidCount` 为 0 后执行：

```powershell
.\.venv\Scripts\python.exe -m server.industry_import "D:\downloada\fact_industry_locations_export.sql" --commit
```

导入会按 `location_id` 幂等更新，并保留 `raw_properties` 和来源链接。坐标缺失、越界或明显是说明页占位行的记录仍会保存，但 `isMappable=false`；地图查询默认排除它们。

## API

- `GET /api/industry-locations/catalog`：地点类型、来源、国家和可制图数量；
- `GET /api/industry-locations?commodity=Copper&country=Chile&locationType=mine&limit=1000`：地点列表；
- 支持 `bbox=west,south,east,north` 和 `includeUnmappable=true`；
- 返回的每个地点包含来源、原始 ID、原始属性和坐标质量状态，便于点选后的追溯。

`mineral (2).zip` 是抓取/清洗脚本包，其中没有 `fact_industry_locations` 数据表，因此不能替代上面的 SQL 导出。
