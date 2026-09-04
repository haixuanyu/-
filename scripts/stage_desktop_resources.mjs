import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { promises as fs } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const sourceDist = resolve(projectRoot, 'dist')
const sourceSnapshots = resolve(projectRoot, 'runtime/snapshots')
const stageRoot = resolve(projectRoot, 'desktop/.build/resources')
const stagedSnapshots = resolve(stageRoot, 'seed/snapshots')

async function hashFile(filename) {
  const digest = createHash('sha256')
  for await (const chunk of createReadStream(filename)) digest.update(chunk)
  return digest.digest('hex')
}

function safeName(value, label) {
  if (typeof value !== 'string' || !value.trim() || value.includes('..') || /[\\/]/.test(value)) {
    throw new Error(`${label} 不是安全的快照文件名：${value}`)
  }
  return value
}

if (!(await fs.stat(resolve(sourceDist, 'index.html')).catch(() => null))) {
  throw new Error('找不到 dist/index.html，请先执行 npm run build。')
}

const pointerPath = resolve(sourceSnapshots, 'current.json')
let pointer
try {
  pointer = JSON.parse(await fs.readFile(pointerPath, 'utf8'))
} catch (error) {
  throw new Error(`找不到或无法读取核心快照指针：${pointerPath}（${error.message}）`)
}
const sqliteName = safeName(pointer.sqliteFile, 'sqliteFile')
const manifestName = safeName(pointer.manifestFile, 'manifestFile')
const sourceSqlite = resolve(sourceSnapshots, sqliteName)
const sourceManifest = resolve(sourceSnapshots, manifestName)
for (const [label, filename] of [['SQLite 快照', sourceSqlite], ['快照清单', sourceManifest]]) {
  if (!(await fs.stat(filename).catch(() => null))) throw new Error(`找不到${label}：${filename}`)
}
const [sqliteHash, manifestHash] = await Promise.all([hashFile(sourceSqlite), hashFile(sourceManifest)])
if (sqliteHash.toLowerCase() !== String(pointer.fileSha256 || '').toLowerCase()) {
  throw new Error('核心 SQLite 快照哈希与 current.json 不一致。')
}
if (manifestHash.toLowerCase() !== String(pointer.manifestSha256 || '').toLowerCase()) {
  throw new Error('核心快照清单哈希与 current.json 不一致。')
}
const manifest = JSON.parse(await fs.readFile(sourceManifest, 'utf8'))
if (manifest.schemaVersion !== 'runtime-snapshot-v1' || manifest.publicationSchemaVersion !== 'runtime-publication-v1') {
  throw new Error('核心快照清单版本与桌面运行时不兼容。')
}

await fs.rm(stageRoot, { recursive: true, force: true })
await fs.mkdir(stagedSnapshots, { recursive: true })
await fs.cp(sourceDist, resolve(stageRoot, 'dist'), { recursive: true })
await fs.copyFile(sourceSqlite, resolve(stagedSnapshots, sqliteName))
await fs.copyFile(sourceManifest, resolve(stagedSnapshots, manifestName))
await fs.copyFile(pointerPath, resolve(stagedSnapshots, 'current.json'))
const defaultsFile = resolve(projectRoot, '.env.bundle.example')
if (await fs.stat(defaultsFile).catch(() => null)) await fs.copyFile(defaultsFile, resolve(stageRoot, '.env.bundle.example'))

const resourceManifest = {
  schemaVersion: 'desktop-resources-v1',
  appVersion: JSON.parse(await fs.readFile(resolve(projectRoot, 'package.json'), 'utf8')).version,
  snapshotId: pointer.snapshotId || null,
  snapshotFile: sqliteName,
  snapshotSha256: sqliteHash,
  snapshotManifest: manifestName,
  snapshotManifestSha256: manifestHash,
  generatedAt: new Date().toISOString(),
}
await fs.writeFile(resolve(stageRoot, 'resource-manifest.json'), `${JSON.stringify(resourceManifest, null, 2)}\n`, 'utf8')
console.log(`[desktop:stage] 已暂存前端和核心快照：${stageRoot}`)
