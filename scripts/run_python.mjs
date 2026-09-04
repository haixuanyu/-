import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const localPython = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python'
const python = existsSync(resolve(projectRoot, localPython))
  ? resolve(projectRoot, localPython)
  : process.platform === 'win32' ? 'python' : 'python3'
const args = process.argv.slice(2)

if (!args.length) {
  console.error('[python] missing script arguments')
  process.exit(2)
}

const result = spawnSync(python, args, {
  cwd: projectRoot,
  stdio: 'inherit',
  env: process.env,
})
if (result.error) {
  console.error(`[python] ${result.error.message}`)
  process.exit(1)
}
process.exit(result.status ?? 1)
