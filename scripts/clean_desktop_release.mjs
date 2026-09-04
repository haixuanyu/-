import { promises as fs } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const releaseRoot = resolve(projectRoot, 'release')

// The release directory contains only generated installer artifacts. Remove
// it before every build so an older installer cannot be mistaken for the
// current release or accidentally handed off alongside it.
await fs.rm(releaseRoot, { recursive: true, force: true })
console.log(`[desktop:clean-release] 已清理：${releaseRoot}`)
