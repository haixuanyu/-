import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawn } from 'node:child_process'
import { createConnection } from 'node:net'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
function parsePort(rawValue, fallback, label) {
  const raw = String(rawValue ?? '').trim()
  if (!raw) return fallback
  const value = Number(raw)
  if (!Number.isInteger(value) || value < 1 || value > 65535) {
    throw new Error(`${label} 必须是 1-65535 的整数（当前 ${raw}）`)
  }
  return value
}

const host = process.env.DEMO_HOST || '127.0.0.1'
let backend = null
let frontend = null
let shuttingDown = false

function commandExists(path) {
  return existsSync(resolve(projectRoot, path))
}

function findPython() {
  const local = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python'
  if (commandExists(local)) return resolve(projectRoot, local)
  // Let the OS resolve a globally installed interpreter when no project
  // environment exists; spawn() will provide the actionable error otherwise.
  return process.platform === 'win32' ? 'python' : 'python3'
}

function portOpen(port) {
  return new Promise((resolveResult) => {
    const socket = createConnection({ host: '127.0.0.1', port })
    const finish = (value) => {
      socket.destroy()
      resolveResult(value)
    }
    socket.once('connect', () => finish(true))
    socket.once('error', () => finish(false))
    socket.setTimeout(700, () => finish(false))
  })
}

async function waitFor(url, timeoutMs, acceptedStatuses = [200]) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 1200)
    try {
      const response = await fetch(url, { signal: controller.signal, headers: { Accept: 'application/json' } })
      if (acceptedStatuses.includes(response.status)) return response
    } catch {
      // The child may still be importing dependencies or opening its socket.
    } finally {
      clearTimeout(timer)
    }
    await new Promise(resolveResult => setTimeout(resolveResult, 250))
  }
  return null
}

function stopChild(child) {
  if (!child || child.exitCode !== null) return
  if (process.platform === 'win32') {
    // npm.cmd and its Vite/Python descendants are a process tree on Windows;
    // killing only the shell can leave a port occupied after Ctrl+C.
    const killer = spawn('taskkill', ['/PID', String(child.pid), '/T', '/F'], {
      stdio: 'ignore',
      windowsHide: true,
    })
    killer.once('error', () => child.kill())
  } else {
    child.kill('SIGTERM')
  }
}

function watchSpawnErrors(child, label) {
  child.once('error', (error) => {
    if (shuttingDown) return
    console.error(`[demo] ${label} 启动失败：${error.message}`)
    shutdown(1)
  })
}

function shutdown(code = 0) {
  if (shuttingDown) return
  shuttingDown = true
  stopChild(frontend)
  stopChild(backend)
  setTimeout(() => process.exit(code), 500)
}

async function main() {
  const backendPort = parsePort(process.env.BACKEND_PORT || process.env.SERVER_PORT, 8765, '后端端口')
  const frontendPort = parsePort(process.env.FRONTEND_PORT, 3000, '前端端口')
  if (await portOpen(backendPort)) {
    throw new Error(`后端端口 ${backendPort} 已被占用；请停止旧进程后再启动演示。`)
  }
  if (await portOpen(frontendPort)) {
    throw new Error(`前端端口 ${frontendPort} 已被占用；请停止旧进程后再启动演示。`)
  }
  const python = findPython()
  if (!python) {
    throw new Error('未找到 Python。请创建 .venv 并安装 server/requirements.txt。')
  }

  console.log(`[demo] starting backend on ${host}:${backendPort}`)
  backend = spawn(python, ['-m', 'server.main'], {
    cwd: projectRoot,
    env: {
      ...process.env,
      SERVER_HOST: host,
      SERVER_PORT: String(backendPort),
    },
    stdio: 'inherit',
  })
  watchSpawnErrors(backend, '后端')
  backend.once('exit', (code, signal) => {
    if (!shuttingDown) {
      console.error(`[demo] backend exited before shutdown (code=${code ?? 'null'}, signal=${signal ?? 'none'})`)
      shutdown(code || 1)
    }
  })

  const live = await waitFor(`http://127.0.0.1:${backendPort}/api/health/live`, 20_000)
  if (!live) throw new Error('后端未能在 20 秒内就绪，请查看上方后端日志。')
  const ready = await waitFor(`http://127.0.0.1:${backendPort}/api/health/ready`, 4_000, [200, 503])
  if (!ready || ready.status === 503) {
    console.warn('[demo] 后端进程已启动，但 readiness 仍为降级；前端会显示具体原因。')
  }

  console.log(`[demo] starting frontend on ${host}:${frontendPort}`)
  const npmCommand = process.platform === 'win32' ? 'npm.cmd' : 'npm'
  frontend = spawn(npmCommand, ['run', 'dev', '--', '--host', host, '--port', String(frontendPort)], {
    cwd: projectRoot,
    env: process.env,
    shell: process.platform === 'win32',
    stdio: 'inherit',
  })
  watchSpawnErrors(frontend, '前端')
  frontend.once('exit', (code, signal) => {
    if (!shuttingDown) {
      console.error(`[demo] frontend exited (code=${code ?? 'null'}, signal=${signal ?? 'none'})`)
      shutdown(code || 1)
    }
  })
  console.log(`[demo] open http://${host}:${frontendPort}/`)
}

process.on('SIGINT', () => shutdown(0))
process.on('SIGTERM', () => shutdown(0))

main().catch((error) => {
  console.error(`[demo] ${error.message}`)
  shutdown(1)
})
