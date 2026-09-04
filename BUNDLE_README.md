# 物资地图独立运行包

## 启动

解压后双击 `START.bat`。它会：

1. 使用随包的 `dist` 生产前端；
2. 优先使用已有 Python 环境，缺少依赖时创建 `.bundle-venv` 并安装后端依赖；
3. 启动单个本地服务并自动打开 `http://127.0.0.1:8765/`；
4. 读取包内的 SQLite 快照和事件数据库，不要求先配置 MySQL。

首次启动若需要安装 Python 依赖，必须可以访问 Python 包源。若已经有可用的项目 `.venv`，则不会重复安装。

命令行选项：

- `START.bat -NoBrowser`：启动但不自动打开浏览器；
- `START.bat -Build`：重新安装前端依赖（如缺少）并重新构建前端。

## 随包数据

- `runtime/snapshots/`：可直接读取的仪表盘、地图和报告运行快照；
- `tmp/event_intelligence.sqlite3`：事件与资讯证据库；
- `tmp/news_provider_state.sqlite3`：资讯源状态库；
- `tmp/material_intelligence-20260823.sql`：MySQL 数据库导出备份；
- `SQL/`、`datasources/`、`output/`：建表脚本、数据源模板和已生成数据产物。

AI 数据简报现在包含 EIA、GDACS、FAO、Open-Meteo、EPU、航运、GSCPI、World Bank、BDI
和 UN Comtrade 十个独立来源。BDI 可通过 `datasources/bdi.template.csv` 导入；导入命令支持
`--dry-run` 预检和 `--yes` 写库，写库不会直接调用模型。

压缩包不包含原工作区的 `.env`，以避免泄露数据库密码、代理地址或 API Key。第一次启动会从 `.env.bundle.example` 生成本地 `.env`；需要接入自己的 MySQL 或外部数据源时，再按 `.env.example` 补充配置。

资讯动态的按需翻译使用百度通用翻译标准版。将 `BAIDU_TRANSLATE_APP_ID` 和 `BAIDU_TRANSLATE_SECRET` 填入生成的 `.env` 后重启服务即可；标准版每月免费 5 万字符，译文会保存在事件资讯 SQLite 库中。

后端日志位于 `runtime/logs/bundle-backend.stdout.log` 和 `runtime/logs/bundle-backend.stderr.log`。
