import { existsSync } from 'node:fs'
import { promises as fs } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawnSync } from 'node:child_process'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const python = process.env.WUZIDITU_PYTHON
  ? resolve(process.env.WUZIDITU_PYTHON)
  : resolve(projectRoot, process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python')
const buildRoot = resolve(projectRoot, 'desktop/.build')
const distPath = resolve(buildRoot, 'backend')
const workPath = resolve(buildRoot, 'pyinstaller-work')

if (!existsSync(python)) {
  console.error(`[desktop:backend] 未找到 Python：${python}`)
  console.error('[desktop:backend] 请先创建 .venv，并执行：python -m pip install -r server/requirements.txt -r desktop/requirements-build.txt')
  process.exit(1)
}

await fs.rm(distPath, { recursive: true, force: true })
await fs.rm(workPath, { recursive: true, force: true })
await fs.mkdir(distPath, { recursive: true })
await fs.mkdir(workPath, { recursive: true })

const result = spawnSync(
  python,
  [
    '-m', 'PyInstaller',
    resolve(projectRoot, 'desktop/backend.spec'),
    '--noconfirm',
    '--clean',
    '--log-level', 'WARN',
    '--distpath', distPath,
    '--workpath', workPath,
  ],
  { cwd: projectRoot, stdio: 'inherit', env: process.env, windowsHide: true },
)
if (result.error) {
  console.error(`[desktop:backend] PyInstaller 启动失败：${result.error.message}`)
  process.exit(1)
}
if (result.status !== 0) process.exit(result.status ?? 1)

const executable = resolve(distPath, 'wuziditu-backend/wuziditu-backend.exe')
if (!existsSync(executable)) {
  console.error(`[desktop:backend] 构建完成但未找到：${executable}`)
  process.exit(1)
}
console.log(`[desktop:backend] 后端已生成：${executable}`)
