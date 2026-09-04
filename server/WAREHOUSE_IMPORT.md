# 仓储节点与贸易线路导入

地图服务使用两张新增表：`warehouse_locations` 保存仓库主数据，
`trade_warehouse_allocations` 保存 `material_records.record_id` 到仓库的分配数量。
表结构可由应用启动时自动创建，也可以手工执行 `SQL/warehouses.sql`。

## 文件字段

仓储文件至少包含：

`warehouse_id,name,longitude,latitude,country_code,category`

可选字段为 `province_code,province,city,active,source,updated_at`。经纬度统一为
EPSG:4326，`active` 为空时按启用处理。

线路分配文件至少包含：

`source_record_id,warehouse_id,allocated_quantity,unit`

可选字段为 `source,updated_at,match_method,confidence,evidence_ids,review_status,reviewed_by,reviewed_at`。
由候选审核流程生成的分配必须带 `review_status=approved`；`source_record_id` 必须是
`material_records` 中的 `trade_flow` 记录（兼容使用 `record_id` 作为该列名）；同一记录可拆分到多个仓库，但分配总量不能超过贸易记录数量，且单位必须一致。

## 导入命令

```text
python -m server.warehouse_import --warehouses datasources/warehouse_locations.csv --allocations datasources/trade_warehouse_allocations.csv --dry-run
```

去掉 `--dry-run` 后提交事务。普通线路分配文件会把其中所列贸易记录视为完整快照，因此同一批次中已存在但未再次列出的分配会被删除；仓储主数据采用编号幂等更新。由下方工作表导出的行带有工作表标记，属于“补充分配”，会保留该记录已有的有效仓储分配。

## 导出未映射工作表

当地图返回未映射统计时，可先按当前商品、年份和口径导出需要业务确认的记录：

```text
python -m server.warehouse_mapping_export --commodity corn --year 2021 --measure quantity --output datasources/corn-2021-quantity-unmapped.csv
```

导出的 CSV 使用 UTF-8-SIG，可直接用 Excel 打开。每行包含真实
`source_record_id`、进出口方向、境外国家、原始数值/单位、已映射和待分配数量，
并预留 `warehouse_id`、`allocated_quantity`、`allocation_unit` 供业务填写。
填写后将该文件作为线路分配文件导入；同一记录可复制为多行拆分到多个仓库。
尚未确认的行可以保留 `warehouse_id` 和 `allocated_quantity` 为空，导入器会跳过这些待处理行；只填写其中一项仍会被拒绝。
工作表导出不会推断仓库，也不会修改数据库。若同一口径包含多个未换算单位，统计结果会按单位分别返回，不会合并成一个总数。

CSV 模板可直接用 Excel 打开编辑；命令同样支持 `.xlsx`/`.xlsm` 文件（默认读取第一张工作表，也可用 `--warehouse-sheet` 或 `--allocation-sheet` 指定工作表）。模板：

- `datasources/warehouse_locations.template.csv`
- `datasources/trade_warehouse_allocations.template.csv`
- `datasources/warehouse_source_records.template.csv`
- `datasources/trade_logistics_events.template.csv`

海关口岸明细不再写入仓库分配表，使用独立的口岸事实批次导入流程，详见
`server/CUSTOMS_PORT_IMPORT.md`。

## 外部来源暂存与候选匹配

仓库来源、WMS/ERP 收货、TMS 运输或海关明细不能直接写入正式线路。先将它们
作为可追溯证据幂等暂存到 `warehouse_source_records` 和
`trade_logistics_events`，再生成待审核的 `trade_warehouse_match_candidates`。
候选只接受以下确定性链路：明确的 `source_record_id + warehouse_id`、来源仓库
编码经仓库来源表明确映射到正式 `warehouse_id`，或商品/月份/方向/境外国家/单位
均唯一的单条凭证桥接。城市、港口、最近仓库和国家中心点不会自动生成候选。

### 1. 暂存 CSV/XLSX 来源

```text
python -m server.warehouse_source_sync --source-id wms \
  --warehouse-file wms-warehouses.xlsx \
  --event-file wms-receipts.csv --dry-run
```

去掉 `--dry-run` 后提交。仓库来源至少提供 `external_id`（或
`warehouse_id`）以及名称/地址/坐标中的可用字段；坐标必须声明坐标系。支持
`EPSG:4326`、高德 `GCJ-02` 和百度 `BD-09`，后两者会保留原坐标并计算
WGS84 归一化坐标；未知坐标系只暂存，不会参与候选。

物流事件可提供 `source_record_id`、`warehouse_id` 或
`external_warehouse_ref`、`amount`、`unit`、`measure_type`、`commodity`、
`flow`、`foreign_country_code`、`event_time` 以及报关单/提单/订单号。数值必须
为正数，数量和金额口径、单位严格分开。

海关回填已经把可用的明细字段保存在贸易记录时，也可以直接把这些凭证复制到
事件暂存表（不会把聚合金额/数量自动拆给仓库）：

```text
python -m server.warehouse_source_sync --source-id customs_detail \
  --customs-evidence --commodity corn --year 2024 --dry-run
```

### 2. 从内部 MySQL 只读同步

```text
python -m server.warehouse_source_sync --source-id erp \
  --source-url mysql+pymysql://readonly:***@erp-host/db \
  --warehouse-query-file sql/erp_warehouses.sql \
  --event-query-file sql/erp_movements.sql --dry-run
```

外部连接只执行 `SELECT`/`WITH`，目标数据库仍使用项目 `.env` 的
`DATABASE_URL`。查询结果的列名可使用中英文别名，写入目标库前会进行完整校验。

来源仓库记录默认是 `candidate`。业务确认来源记录、补齐规范的
`warehouse_id` 后，将其状态设为 `confirmed`，再显式促进到正式仓库主数据：

```text
python -m server.warehouse_source_sync --source-id erp \
  --confirm-external-ids erp-sh --reviewer "业务审核人"
python -m server.warehouse_source_sync --source-id erp --promote-confirmed --dry-run
python -m server.warehouse_source_sync --source-id erp --promote-confirmed
```

只有 confirmed 且已归一化为 WGS84 的来源坐标会进入
`warehouse_locations`；其余记录会在结果的 `skipped` 中保留原因。

## UN/LOCODE 城市/口岸溯源

UN/LOCODE 位置主数据与贸易关联分开入库。位置主数据只说明代码、城市/口岸和
参考坐标，不会自动把国家级贸易总量分配到某个城市：

```text
python -m server.unlocode_sync --country CN --release 2025-1 --dry-run
python -m server.unlocode_sync --country CN --release 2025-1
```

默认从 UNECE/UN/CEFACT 的发布仓库读取 `CN.csv`，幂等写入
`unlocode_locations`。只有坐标有效且状态可用的地点才可作为地图端点；坐标统一
为 EPSG:4326。也可以用 `--file` 指向已下载的官方 CSV，便于离线复核。

城市/口岸关联文件使用模板
`datasources/trade_location_provenance.template.csv`，必须提供真实的
`source_record_id`、中国 UN/LOCODE、端点 `role`、与贸易记录相同的 `amount/unit`、
来源以及 `evidence_id` 或 `source_url` 凭证。导入会校验记录、方向、单位、地点状态和累计数量：

```text
python -m server.trade_location_import --file city-provenance.csv --dry-run
python -m server.trade_location_import --file city-provenance.csv \
  --review-status approved --reviewer "业务审核人"
```

如果还没有逐票口岸明细，可先导出只读工作表，里面会保留真实贸易记录 ID、方向、
原始数值和待分配余额；`locode`、`amount`、凭证字段必须由业务人员依据明细补填：

```text
python -m server.trade_location_import --export-unmapped datasources/corn-2021-city-unmapped.csv \
  --commodity corn --year 2021 --measure quantity
```

关联写入 `trade_location_provenance`。只有 `review_status=approved` 的行才会进入
`trade-route`；进口线路为“境外国家 → 中国城市/口岸”，出口线路为“中国城市/口岸
→ 境外国家”。没有城市/口岸凭证时仍保持空线路，不回退到中国中心点。若已有暂存的
物流事件带 `port_code`，可先生成待审核文件：

```text
python -m server.trade_location_import --from-events --commodity corn --year 2024 \
  --output datasources/corn-2024-city-provenance.csv
```

生成文件不会写入数据库；审核人补充或确认凭证后，再用上面的导入命令提交。

### 3. 生成并审核候选

```text
python -m server.warehouse_match --commodity corn --year 2024 \
  --measure quantity --write-candidates --dry-run
```

确认候选后显式审核并应用：

```text
python -m server.warehouse_match --review-status approved \
  --candidate-ids 12,13 --reviewer "业务审核人"
python -m server.warehouse_match --promote-approved --candidate-ids 12,13
```

`--write-candidates` 的 JSON 返回值会列出持久化后的 `candidate_id`；只有拿到
业务确认的编号后才执行审核和应用。

应用步骤会再次调用现有 `warehouse_import` 校验未知/停用仓库、坐标、单位和超额
分配；只有应用成功的候选才标记为 `applied`。审核前的数据不会出现在飞线中。

中国海关解析器会在 `material_records.raw_metadata.logisticsEvidence` 保留报关单、
收发货企业、境内目的地/来源地、海关关区、运输方式、口岸/UNLOCODE、提单/订单号
和仓库编码等原始字段。若明细文件同时提供报关单/提单/订单号以及逐票数量，解析器
还会保留 `declaredQuantity`/`declaredUnit`；汇总行没有逐票身份时不会把顶层数量复制
到口岸或仓库。这样可以从真实明细生成可核验的物流事件，再导出城市/口岸溯源工作表：

```text
python -m server.warehouse_source_sync --source-id customs_detail \
  --customs-evidence --commodity corn --year 2021
python -m server.trade_location_import --from-events --commodity corn --year 2021 \
  --output datasources/corn-2021-city-provenance.csv
python -m server.trade_location_import --file datasources/corn-2021-city-provenance.csv \
  --review-status approved --reviewer "业务审核人"
```

第一步只会暂存有口岸/仓库凭证的明细，第二步生成待审核 CSV，第三步才写入可绘制的
城市/口岸溯源。若原始文件只有 Comtrade/海关月度汇总而没有逐票金额、数量和
`portCode`/UN/LOCODE，命令会保留证据但不会制造城市线路。

如果明细证据已经随贸易记录写在 `material_records.raw_metadata` 或 `geo_ref` 中，
可以跳过事件暂存，直接提取城市/口岸候选：

```text
python -m server.trade_location_import --from-records --commodity corn --year 2021 \
  --measure quantity --output datasources/corn-2021-embedded-provenance.csv
```

该入口只读取 `logisticsEvidence`（或等价位置证据）里的 `portCode`/UN/LOCODE、
逐票 `declaredQuantity`/`declaredValue` 和报关单/提单/订单/证据编号；不会把
`material_records.value` 这样的月度汇总值复制给口岸。生成的行仍是 `pending`，
需先复核来源和数量，再按上面的导入命令提交。当前库若没有逐票证据，输出会是
只有表头的空文件，这是“暂无可核验城市映射”的正常结果，不会生成中国中心点飞线。

当前示例库已按用户授权导入一条可复核的公开明细到
`datasources/verified-city-provenance.csv`：武汉市商务局披露的 2021-10-19
美国玉米 11,800 吨抵达武汉阳逻港，桥接到对应的 Comtrade 月度贸易记录并标记为
部分量（不是整月总量）。其余记录仍保持未映射；该文件中的 `source_url` 和
`evidence_id` 是线路追溯入口。后续新增外部事件应先补齐来源链接、事件编号和逐票
数量，再执行同样的 dry-run/正式导入流程。

## 公开数据边界

UN/LOCODE 是城市/口岸的代码和坐标主数据，不包含某一条贸易记录的实际
到货分配。海关公开在线查询按国别、商品、贸易方式和收发货人注册地等维度
汇总；注册地不等于实际入境口岸或仓库。因此这些公开汇总只能用于核对总量，
不能直接写入 `trade_location_provenance`。需要真实飞线时，应提供报关单/舱单/
提单/WMS/ERP 明细，至少带有 `source_record_id`（或可唯一桥接的商品、月份、
方向、伙伴国、单位）、口岸/UN/LOCODE 或仓库编号、逐票数量/金额和凭证。

参考：

- https://unlocode.unece.org/docs/data-attributes/
- https://www.stats.gov.cn/zs/tjws/zytjzbqs/zckze/202501/t20250121_1958385.html
- https://esmis.nal.usda.gov/sites/default/release-files/44558d29f/rx914k77h/rx914k78s/fds-21e.pdf
