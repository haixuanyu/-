# 矿产数据接入

项目把矿产导出文件解析到独立的 `mineral_facts` 表中，不会执行导出文件里的 `CREATE DATABASE`、`DROP TABLE`、`USE` 或其他 SQL 指令。

## 先校验

默认命令是只读校验，不需要数据库连接：

```powershell
.\.venv\Scripts\python.exe -m server.mineral_import "D:\downloada\fact_mineral_export (2).sql"
```

旧版 ZIP 中的矿产表可以这样校验：

```powershell
.\.venv\Scripts\python.exe -m server.mineral_import "D:\downloada\data_module.zip" --entry "data_module/fact_mineral.sql"
```

## 写入数据库

确认校验结果中的 `invalidCount` 为 0 后，再在项目 `.env` 已配置 `DATABASE_URL` 的环境中执行：

```powershell
.\.venv\Scripts\python.exe -m server.mineral_import "D:\downloada\fact_mineral_export (2).sql" --commit
```

重复执行是幂等的。项目使用 `年份 + 品种 + 国家/地区 + 指标类型` 作为统一键；更新来源时会更新已有事实，已知单位不会被 `unknown` 单位覆盖。

## API

服务启动时会自动确认 `mineral_facts` 表结构：

- `GET /api/minerals/catalog`：品种、年份范围、来源和记录数；
- `GET /api/minerals/summary?commodity=COPPER`：默认取最新年份，按生产量给国家/地区排名；
- `GET /api/minerals/summary?commodity=COPPER&metric=reserves&unit=metric%20tons`：按储量和单位筛选；
- `GET /api/minerals/records?commodity=COPPER&year=2024&limit=100`：分页明细及来源字段。

同一查询出现 `metric tons`、`thousand metric tons` 或 `unknown` 时，API 会分组并返回警告，不会跨单位相加。附件中的 `mineral (2).zip` 是抓取/清洗代码包，不是 SQL 数据包，不能直接作为矿产事实导入源。
