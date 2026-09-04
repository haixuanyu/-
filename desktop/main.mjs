import { app, BrowserWindow, Menu, dialog, shell } from 'electron'
import { createWriteStream } from 'node:fs'
import { promises as fs } from 'node:fs'
import { execFile, spawn } from 'node:child_process'
import { once } from 'node:events'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { copySnapshotSeed } from './snapshot.mjs'

const __dirname = dirname(fileURLToPath(import.meta.url))
const projectRoot = resolve(__dirname, '..')
const isPackaged = app.isPackaged
const appName = '物资地图'
app.setName(appName)
if (process.platform === 'win32') app.setAppUserModelId('com.wuziditu.desktop')
const forwardedEnvironmentKeys = [
  'PATH', 'Path', 'SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE',
  'LOCALAPPDATA', 'APPDATA', 'PROGRAMDATA', 'PATHEXT', 'COMSPEC',
  'PYTHONPATH', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
  'SSL_CERT_FILE', 'SSL_CERT_DIR', 'LANG', 'TZ',
  'DATABASE_URL', 'DATABASE_CONNECT_TIMEOUT', 'DEEPSEEK_API_KEY',
  'DEEPSEEK_MODEL', 'AGENT_PROTOCOL', 'AGENT_MODEL',
  'TAVILY_API_KEY', 'GNEWS_API_KEY', 'NWS_USER_AGENT', 'NEWS_PROXY',
  'DDGS_PROXY', 'NEWS_CA_BUNDLE', 'UCDP_CSV_URL', 'UCDP_TOKEN',
  'BAIDU_TRANSLATE_APP_ID', 'BAIDU_TRANSLATE_SECRET',
  'BAIDU_TRANSLATE_TIMEOUT', 'BAIDU_TRANSLATE_MIN_INTERVAL',
  'LOG_LEVEL',
]

let mainWindow = null
let backendProcess = null
let backendPort = null
let localOrigin = null
let quitting = false
let bootstrapping = false
let backendReady = false

const sleep = (milliseconds) => new Promise((resolvePromise) => setTimeout(resolvePromise, milliseconds))

function packagedResourceRoot() {
  return isPackaged
    ? join(process.resourcesPath, 'app-resources')
    : projectRoot
}

function backendExecutable() {
  if (!isPackaged) return null
  return join(process.resourcesPath, 'backend', 'wuziditu-backend.exe')
}

function developmentPython() {
  const configured = String(process.env.WUZIDITU_PYTHON || '').trim()
  if (configured) return configured
  return join(projectRoot, '.venv', 'Scripts', 'python.exe')
}

function userDataPaths() {
  const userData = app.getPath('userData')
  return {
    userData,
    runtime: join(userData, 'runtime'),
    snapshots: join(userData, 'runtime', 'snapshots'),
    data: join(userData, 'data'),
    logs: join(userData, 'runtime', 'logs'),
    eventStore: join(userData, 'data', 'event_intelligence.sqlite3'),
    newsProviderState: join(userData, 'data', 'news_provider_state.sqlite3'),
  }
}

async function updateLoadingStatus(message) {
  if (!mainWindow || mainWindow.isDestroyed()) return
  const serialized = JSON.stringify(String(message))
  try {
    await mainWindow.webContents.executeJavaScript(`window.setStatus && window.setStatus(${serialized})`, true)
  } catch {
    // The loading document may not have completed its first paint yet.
  }
}

async function appendDesktopLog(paths, level, message) {
  if (!paths?.logs) return
  const safeMessage = String(message || '').replace(/[\r\n]+/g, ' ').slice(0, 4000)
  try {
    await fs.mkdir(paths.logs, { recursive: true })
    await fs.appendFile(
      join(paths.logs, 'desktop-main.log'),
      `${new Date().toISOString()} [${level}] ${safeMessage}\n`,
      'utf8',
    )
  } catch {
    // Logging must never prevent the app from showing a diagnostic dialog.
  }
}

async function stageSnapshotSeed(paths) {
  const resourceRoot = packagedResourceRoot()
  const seedRoot = isPackaged
    ? join(resourceRoot, 'seed', 'snapshots')
    : join(projectRoot, 'runtime', 'snapshots')
  await updateLoadingStatus('正在复制核心数据（首次启动需要几分钟）… 0%')
  let lastProgress = -1
  let lastProgressAt = 0
  await copySnapshotSeed({
    seedRoot,
    targetRoot: paths.snapshots,
    onProgress: (fraction) => {
      const percent = Math.round(fraction * 100)
      const now = Date.now()
      if (percent === 100 || percent >= lastProgress + 1 || now - lastProgressAt >= 300) {
        lastProgress = percent
        lastProgressAt = now
        void updateLoadingStatus(`正在复制核心数据（首次启动需要几分钟）… ${percent}%`)
      }
    },
  })
}

async function findFreePort() {
  const net = await import('node:net')
  const server = net.createServer()
  await new Promise((resolvePromise, reject) => {
    server.once('error', reject)
    server.listen({ host: '127.0.0.1', port: 0 }, resolvePromise)
  })
  const address = server.address()
  const port = typeof address === 'object' && address ? address.port : null
  await new Promise((resolvePromise, reject) => server.close((error) => error ? reject(error) : resolvePromise()))
  if (!port) throw new Error('无法分配本地服务端口。')
  return port
}

function backendEnvironment(paths, port) {
  const environment = {}
  for (const key of forwardedEnvironmentKeys) {
    if (process.env[key] !== undefined) environment[key] = process.env[key]
  }
  const resourceRoot = packagedResourceRoot()
  Object.assign(environment, {
    LOCAL_SERVE_FRONTEND: 'true',
    SERVER_HOST: '127.0.0.1',
    SERVER_PORT: String(port),
    WUZIDITU_RESOURCE_DIR: resourceRoot,
    WUZIDITU_RUNTIME_DIR: paths.runtime,
    EVENT_STORE_PATH: paths.eventStore,
    NEWS_PROVIDER_STATE_PATH: paths.newsProviderState,
    RUNTIME_SNAPSHOT_ENABLED: 'true',
    RUNTIME_STARTUP_DB_TIMEOUT_SECONDS: '3',
    REPORT_SCHEDULER_ENABLED: 'true',
    PYDANTIC_DISABLE_PLUGINS: 'true',
    PYTHONIOENCODING: 'utf-8',
  })
  return environment
}

async function startBackend(paths, port) {
  await fs.mkdir(paths.logs, { recursive: true })
  const timestamp = new Date().toISOString().replace(/[:.]/g, '-')
  const stdout = createWriteStream(join(paths.logs, `desktop-backend-${timestamp}.stdout.log`), { flags: 'a' })
  const stderr = createWriteStream(join(paths.logs, `desktop-backend-${timestamp}.stderr.log`), { flags: 'a' })
  const executable = isPackaged ? backendExecutable() : developmentPython()
  const args = isPackaged ? [] : ['-m', 'desktop.backend_entry']
  if (!isPackaged) {
    try {
      await fs.access(executable)
    } catch {
      throw new Error(`未找到项目 Python：${executable}。请先创建 .venv 并安装 server/requirements.txt。`)
    }
  } else {
    try {
      await fs.access(executable)
    } catch {
      throw new Error(`安装包缺少后端运行文件：${executable}`)
    }
  }

  const child = spawn(executable, args, {
    cwd: isPackaged ? dirname(executable) : projectRoot,
    env: backendEnvironment(paths, port),
    // A newly-created WriteStream has fd=null until its asynchronous open
    // event fires, which Electron/Node rejects when passed directly as a
    // child_process stdio entry. Pipe the child first, then persist both
    // streams to the per-user log files.
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  })
  child.stdout?.pipe(stdout)
  child.stderr?.pipe(stderr)
  backendProcess = child
  child.once('error', (error) => {
    if (!quitting) {
      console.error(`[desktop] 后端启动失败：${error.message}`)
      void appendDesktopLog(paths, 'error', `后端启动失败：${error.message}`)
    }
  })
  child.once('exit', (code, signal) => {
    void appendDesktopLog(paths, backendReady ? 'error' : 'warning', `后端退出：code=${code ?? 'none'} signal=${signal ?? 'none'}`)
    if (backendReady && !quitting && mainWindow && !mainWindow.isDestroyed()) {
      void dialog.showMessageBox(mainWindow, {
        type: 'error',
        title: appName,
        message: '本地数据服务已停止。',
        detail: `退出码：${code ?? '无'}，信号：${signal ?? '无'}\n日志目录：${paths.logs}`,
        buttons: ['退出'],
      }).then(() => app.quit())
    }
  })
  return child
}

async function waitForBackend(port, timeoutMs = 120000) {
  const deadline = Date.now() + timeoutMs
  const healthUrl = `http://127.0.0.1:${port}/api/health/live`
  while (Date.now() < deadline) {
    if (backendProcess && backendProcess.exitCode !== null) {
      throw new Error(`本地数据服务提前退出（退出码 ${backendProcess.exitCode ?? '无'}）。`)
    }
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 1500)
    try {
      const response = await fetch(healthUrl, { signal: controller.signal, headers: { Accept: 'application/json' } })
      if (response.status === 200) return
    } catch {
      // Dependency import, snapshot opening and a cold SQLite cache can take a
      // little while on the first launch.
    } finally {
      clearTimeout(timer)
    }
    await sleep(250)
  }
  throw new Error(`本地数据服务在 ${Math.round(timeoutMs / 1000)} 秒内未就绪。`)
}

async function killBackendTree() {
  const child = backendProcess
  backendProcess = null
  if (!child || child.exitCode !== null) return
  child.kill()
  const exited = await Promise.race([
    once(child, 'exit').then(() => true),
    sleep(3000).then(() => false),
  ])
  if (exited || child.exitCode !== null || process.platform !== 'win32') return
  await new Promise((resolvePromise) => {
    execFile('taskkill', ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true }, () => resolvePromise())
  })
}

function openExternalUrl(rawUrl) {
  try {
    const url = new URL(rawUrl)
    if (url.protocol === 'https:' || url.protocol === 'http:') {
      void shell.openExternal(url.toString()).catch(() => {})
    }
  } catch {
    // Invalid and non-web protocols are deliberately ignored.
  }
}

function installNavigationGuards(window) {
  window.webContents.setWindowOpenHandler(({ url }) => {
    if (!localOrigin || !url.startsWith(`${localOrigin}/`)) openExternalUrl(url)
    return { action: 'deny' }
  })
  window.webContents.on('will-navigate', (event, url) => {
    if (localOrigin && url.startsWith(`${localOrigin}/`)) return
    event.preventDefault()
    openExternalUrl(url)
  })
}

function createMainWindow() {
  const icon = join(__dirname, 'icon.ico')
  const window = new BrowserWindow({
    width: 1600,
    height: 1000,
    minWidth: 1024,
    minHeight: 700,
    show: false,
    backgroundColor: '#03070d',
    icon,
    title: appName,
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
      webSecurity: true,
    },
  })
  installNavigationGuards(window)
  window.once('ready-to-show', () => window.show())
  window.on('closed', () => {
    if (mainWindow === window) mainWindow = null
  })
  return window
}

async function bootstrap() {
  if (bootstrapping || quitting) return
  bootstrapping = true
  let paths = null
  try {
    paths = userDataPaths()
    await fs.mkdir(paths.logs, { recursive: true })
    await appendDesktopLog(paths, 'info', '开始初始化桌面应用')
    await fs.mkdir(paths.data, { recursive: true })
    await fs.mkdir(paths.runtime, { recursive: true })
    await stageSnapshotSeed(paths)
    await updateLoadingStatus('正在启动本地数据服务…')
    backendPort = await findFreePort()
    localOrigin = `http://127.0.0.1:${backendPort}`
    await startBackend(paths, backendPort)
    await waitForBackend(backendPort)
    backendReady = true
    await appendDesktopLog(paths, 'info', `本地数据服务已就绪：127.0.0.1:${backendPort}`)
    await updateLoadingStatus('正在打开物资地图…')
    await mainWindow.loadURL(`${localOrigin}/`)
  } catch (error) {
    backendReady = false
    await appendDesktopLog(paths || userDataPaths(), 'error', `启动失败：${error?.message || error}`)
    await killBackendTree()
    const result = await dialog.showMessageBox(mainWindow, {
      type: 'error',
      title: appName,
      message: '物资地图启动失败',
      detail: `${error?.message || error}\n\n请查看用户数据目录中的 runtime\\logs。`,
      buttons: ['重试', '退出'],
      defaultId: 0,
      cancelId: 1,
    })
    if (result.response === 0 && !quitting) {
      bootstrapping = false
      await bootstrap()
      return
    }
    app.quit()
  } finally {
    bootstrapping = false
  }
}

async function shutdown() {
  if (quitting) return
  quitting = true
  backendReady = false
  await killBackendTree()
}

const hasLock = app.requestSingleInstanceLock()
if (!hasLock) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return
    if (mainWindow.isMinimized()) mainWindow.restore()
    mainWindow.show()
    mainWindow.focus()
  })

  app.whenReady().then(async () => {
    // The desktop build is a focused single-window dashboard. Remove
    // Electron's default File/Edit/View/Window/Help menu instead of exposing
    // controls that are not part of the product UI.
    Menu.setApplicationMenu(null)
    mainWindow = createMainWindow()
    await mainWindow.loadFile(join(__dirname, 'loading.html'))
    await bootstrap()
  }).catch(async (error) => {
    console.error(`[desktop] 初始化失败：${error?.stack || error}`)
    await shutdown()
    app.exit(1)
  })

  app.on('before-quit', (event) => {
    if (quitting) return
    event.preventDefault()
    void shutdown().finally(() => app.exit(0))
  })

  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin') app.quit()
  })
}

export {
  findFreePort,
  packagedResourceRoot,
  stageSnapshotSeed,
}
