import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const localPython = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python'
const python = existsSync(resolve(projectRoot, localPython))
  ? resolve(projectRoot, localPython)
  : process.platform === 'win32' ? 'python' : 'python3'

const ownsTestState = !String(process.env.NEWS_PROVIDER_STATE_PATH || '').trim()
const testStateDir = ownsTestState ? mkdtempSync(join(projectRoot, '.python-test-state-')) : null
const testEnvironment = ownsTestState
  ? { ...process.env, NEWS_PROVIDER_STATE_PATH: join(testStateDir, 'news-provider-state.sqlite3') }
  : process.env

function run(args) {
  const result = spawnSync(python, args, {
    cwd: projectRoot,
    stdio: 'inherit',
    env: testEnvironment,
  })
  if (result.error) {
    console.error(`[python-tests] ${result.error.message}`)
    return 1
  }
  return result.status ?? 1
}

let exitStatus = 1
try {
  const rootStatus = run(['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py'])
  exitStatus = rootStatus !== 0
    ? rootStatus
    : run(['-m', 'unittest', 'discover', '-s', 'app/tests', '-p', 'test_*.py'])
} finally {
  if (testStateDir) rmSync(testStateDir, { recursive: true, force: true })
}
process.exit(exitStatus)
