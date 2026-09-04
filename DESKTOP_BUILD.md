# Windows 桌面版构建说明

桌面版使用 Electron + PyInstaller，最终用户不需要安装 Node.js、Python 或 MySQL。

## 构建环境

- Windows x64
- Node.js 22+
- Python 3.12（项目 `.venv`）
- 已安装 `server/requirements.txt` 和 `desktop/requirements-build.txt`
- `runtime/snapshots/current.json` 指向一份通过校验的核心快照

首次准备 Python 构建依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -r server\requirements.txt -r desktop\requirements-build.txt
```

## 构建命令

```powershell
npm install
npm run desktop:dist
```

流程会依次清理旧发布目录、构建 Vue 前端、封装 Python 后端、暂存生产资源，并生成未签名的 NSIS 安装器。产物位于 `release/`：

- `物资地图-Setup-1.0.1-x64.exe`
- 同名 `.sha256` 校验文件
- `安装说明.txt`

本次发布仅支持手动安装，不提供自动更新元数据。安装器未进行代码签名，首次启动时可能出现 Windows SmartScreen 提示。

只验证资源和后端而不生成安装器时，可运行：

```powershell
npm run desktop:stage
npm run desktop:verify
```

## 运行时数据

安装程序只读资源位于安装目录，用户数据位于 `%APPDATA%\物资地图\`。卸载不会删除该目录，因此重新安装后仍会保留快照、资讯库、日志和配置。

桌面版首次启动会校验并复制核心 SQLite 快照；复制过程可在启动窗口中看到进度。事件资讯库不随安装器提供，联网后由后台调度器生成。

### 资讯翻译配置

资讯卡片的按需翻译使用百度通用翻译标准版。需要翻译时，在启动桌面的环境配置中填写 `BAIDU_TRANSLATE_APP_ID` 和 `BAIDU_TRANSLATE_SECRET`；未填写时资讯仍可正常浏览，只是不显示可用的翻译服务。标准版每月免费 5 万字符、QPS 为 1，译文会持久缓存在 `EVENT_STORE_PATH` 对应的 SQLite 库中。

## 开发启动

```powershell
npm run desktop:dev
```

开发启动使用项目 `.venv` 的 Python 和工作区 `runtime/snapshots`，不会使用 PyInstaller 后端。
