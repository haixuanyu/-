import { spawnSync } from 'node:child_process'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const npmCommand = process.platform === 'win32' ? 'npm.cmd' : 'npm'

function run(label, args) {
  console.log(`\n[check] ${label}`)
  const result = spawnSync(npmCommand, args, {
    cwd: projectRoot,
    stdio: 'inherit',
    env: process.env,
    shell: process.platform === 'win32',
  })
  if (result.error) {
    console.error(`[check] ${result.error.message}`)
    return 1
  }
  return result.status ?? 1
}

function runNode(label, args) {
  console.log(`\n[check] ${label}`)
  const result = spawnSync(process.execPath, args, {
    cwd: projectRoot,
    stdio: 'inherit',
    env: process.env,
  })
  if (result.error) {
    console.error(`[check] ${result.error.message}`)
    return 1
  }
  return result.status ?? 1
}

const steps = [
  ['frontend tests', ['test']],
  ['python tests', ['run', 'test:python']],
  ['production build', ['run', 'build']],
]
for (const [label, args] of steps) {
  const status = run(label, args)
  if (status !== 0) process.exit(status)
}
const staticStatus = runNode('static contract preflight', ['scripts/demo_preflight.mjs', '--static'])
if (staticStatus !== 0) process.exit(staticStatus)
console.log('\n[check] all checks passed')
