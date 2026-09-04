# 海关线路明细导入

海关口岸明细只接受官方平台人工导出的 CSV/XLSX，不执行验证码绕过或自动爬取。导入会先写入 `pending` 批次；只有审核后才会进入贸易飞线。

## 只有注册地/伙伴汇总的 CSV

部分海关导出只有商品、注册地、贸易伙伴、贸易方式、数量和人民币金额，
没有进出境口岸或 UN/LOCODE。这类文件默认先作为可追溯证据暂存到
`trade_logistics_events`。如果业务口径明确要求飞到注册地省份，可使用
`--province-route`；系统会把中国省级行政区代表点作为终点，并在地图上标为
“海关注册省份汇总”，不会把它显示成口岸：

```powershell
python -m server.customs_csv_stage --file "D:\downloada\数据导出 (1).csv" --dry-run
python -m server.customs_csv_stage --file "D:\downloada\数据导出 (1).csv"
python -m server.customs_csv_stage --file "D:\downloada\数据导出 (1).csv" --province-route
```

命令优先读取 Windows 下载元数据中的统计期和进出口方向；没有元数据时，显式补充
`--period YYYY-MM --flow imports`。每个来源行分别暂存数量和金额，重复执行不会重复
写入。`--province-route` 产生的是省级汇总线路，不代表真实进出境口岸；要绘制
真实口岸飞线，仍需重新导出包含 `进出境口岸代码/名称` 或 UN/LOCODE 的明细，
之后再使用下面的口岸导入命令。已审核的省级汇总线路在地图上跨所有时间筛选可见，
线路会保留 CSV 的原始统计期，不会把它误标为当前所选年份。

```powershell
# 先校验，不提交
python -m server.customs_port_import --file datasources/trade_route_facts.template.csv --dry-run

# 正式导入（批次仍为待审核）
python -m server.customs_port_import --file customs-2021-10.csv --source-url https://online.customs.gov.cn/ocportal/mySearch/

# 审核批次后才绘制
python -m server.customs_port_import --approve-batch customs-customs_port-<文件哈希前24位> --reviewer "审核人姓名"

# 维护海关代码/名称到中国 UN/LOCODE 的别名
python -m server.customs_port_import --alias-file datasources/trade_location_aliases.template.csv --review-status pending
```

必填维度为月份、进出口方向、HS 编码、伙伴国和口岸代码/名称；数量统一为 `metric_ton`，金额保留原币种。一个来源行同时提供数量和金额时会生成两个独立事实，USD、CNY 等币种不会混合汇总。未知或歧义口岸、无效坐标、重复来源行、累计值、非正数和单位冲突会让整批回滚。

模板：

- `datasources/trade_route_facts.template.csv`
- `datasources/trade_location_aliases.template.csv`
