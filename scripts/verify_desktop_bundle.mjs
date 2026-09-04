import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { promises as fs } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const packageJson = JSON.parse(await fs.readFile(resolve(projectRoot, 'package.json'), 'utf8'))
const appVersion = String(packageJson.version || '').trim()
if (!/^\d+\.\d+\.\d+(?:[-+].*)?$/.test(appVersion)) throw new Error(`package.json 版本号无效：${appVersion}`)
const expectedInstallerName = `物资地图-Setup-${appVersion}-x64.exe`
const resourceRoot = resolve(projectRoot, 'desktop/.build/resources')
const snapshotRoot = resolve(resourceRoot, 'seed/snapshots')
const backend = resolve(projectRoot, 'desktop/.build/backend/wuziditu-backend/wuziditu-backend.exe')
const prepackagedRoot = resolve(projectRoot, 'desktop/.build/prepackaged')

async function hashFile(filename) {
  const digest = createHash('sha256')
  for await (const chunk of createReadStream(filename)) digest.update(chunk)
  return digest.digest('hex')
}

async function mustFile(filename, label) {
  const stat = await fs.stat(filename).catch(() => null)
  if (!stat?.isFile()) throw new Error(`${label} 不存在：${filename}`)
}

await mustFile(resolve(resourceRoot, 'dist/index.html'), '生产前端')
await mustFile(resolve(snapshotRoot, 'current.json'), '核心快照指针')
await mustFile(backend, '封装后端')
const resourceManifest = JSON.parse(await fs.readFile(resolve(resourceRoot, 'resource-manifest.json'), 'utf8'))
if (resourceManifest.appVersion !== appVersion) {
  throw new Error(`桌面资源版本 ${resourceManifest.appVersion} 与应用版本 ${appVersion} 不一致。`)
}
if (await fs.stat(prepackagedRoot).catch(() => null)) {
  await mustFile(resolve(prepackagedRoot, '物资地图.exe'), '预打包桌面入口')
  if (await fs.stat(resolve(prepackagedRoot, 'electron.exe')).catch(() => null)) {
    throw new Error('预打包目录仍保留 electron.exe，快捷方式入口名称不一致。')
  }
}
const pointer = JSON.parse(await fs.readFile(resolve(snapshotRoot, 'current.json'), 'utf8'))
for (const [field, label] of [['sqliteFile', 'SQLite 快照'], ['manifestFile', '快照清单']]) {
  if (typeof pointer[field] !== 'string' || pointer[field].includes('..') || /[\\/]/.test(pointer[field])) {
    throw new Error(`${label} 文件名无效。`)
  }
  await mustFile(resolve(snapshotRoot, pointer[field]), label)
}
const [sqliteHash, manifestHash] = await Promise.all([
  hashFile(resolve(snapshotRoot, pointer.sqliteFile)),
  hashFile(resolve(snapshotRoot, pointer.manifestFile)),
])
if (sqliteHash.toLowerCase() !== String(pointer.fileSha256 || '').toLowerCase()) throw new Error('SQLite 快照哈希校验失败。')
if (manifestHash.toLowerCase() !== String(pointer.manifestSha256 || '').toLowerCase()) throw new Error('快照清单哈希校验失败。')
const manifest = JSON.parse(await fs.readFile(resolve(snapshotRoot, pointer.manifestFile), 'utf8'))
if (manifest.schemaVersion !== 'runtime-snapshot-v1' || manifest.publicationSchemaVersion !== 'runtime-publication-v1') throw new Error('快照清单版本与桌面运行时不兼容。')

const releaseRoot = resolve(projectRoot, 'release')
const releaseFiles = (await fs.readdir(releaseRoot).catch(() => [])).filter((name) => name.toLowerCase().endsWith('.exe'))
const installerFiles = releaseFiles.filter((name) => /-Setup-[^\\/]+\.exe$/i.test(name))
if (installerFiles.length !== 1 || installerFiles[0] !== expectedInstallerName) {
  throw new Error(`发布目录必须且只能包含当前安装器 ${expectedInstallerName}，实际：${installerFiles.join(', ') || '无'}`)
}
const installerPath = resolve(releaseRoot, expectedInstallerName)
const installerDigest = await hashFile(installerPath)
await fs.writeFile(`${installerPath}.sha256`, `${installerDigest}  ${expectedInstallerName}\n`, 'utf8')
console.log(`[desktop:verify] ${expectedInstallerName}: ${installerDigest}`)

// electron-builder may emit update-oriented metadata even with publishing
// disabled. This release is manual-install only, so keep those by-products
// out of the handoff directory and do not advertise them as supported.
for (const filename of [
  'latest.yml',
  'builder-debug.yml',
  '.icon-ico',
  `${expectedInstallerName}.blockmap`,
]) {
  await fs.rm(resolve(releaseRoot, filename), { recursive: true, force: true })
}

if (releaseFiles.length) {
  await fs.writeFile(
    resolve(releaseRoot, '安装说明.txt'),
    [
      `物资地图 Windows x64 安装说明（${appVersion}）`,
      '',
      `双击“${expectedInstallerName}”即可安装；安装器按当前用户安装，不需要管理员权限。`,
      '安装完成后可从桌面或开始菜单的“物资地图”快捷方式启动。',
      '',
      '首次启动会复制并校验核心离线快照，可能需要几分钟；事件资讯库联网后逐步生成。',
      '用户数据目录：%APPDATA%\\物资地图\\（卸载时默认保留，便于升级或重装继续使用）。',
      '',
      '本安装器未进行代码签名，首次启动时可能出现 Windows SmartScreen 提示。',
      '本版本仅支持手动下载安装，不提供自动更新。',
      '',
      '本版本仅支持 Windows x64；更新请手动下载安装新版。',
    ].join('\n') + '\n',
    'utf8',
  )
}
console.log(`[desktop:verify] 资源、后端和${releaseFiles.length ? '安装程序哈希' : '构建目录'}校验通过。`)
