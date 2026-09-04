import { promises as fs } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createPackage } from '@electron/asar'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))
const prepackagedRoot = resolve(projectRoot, 'desktop/.build/prepackaged')
const appSource = resolve(projectRoot, 'desktop/.build/electron-app')
const resourcesSource = resolve(projectRoot, 'desktop/.build/resources')
const backendSource = resolve(projectRoot, 'desktop/.build/backend/wuziditu-backend')
const electronSource = resolve(projectRoot, 'node_modules/electron/dist')

async function mustDirectory(directory, label) {
  const stat = await fs.stat(directory).catch(() => null)
  if (!stat?.isDirectory()) throw new Error(`${label} 不存在：${directory}`)
}

await mustDirectory(electronSource, 'Electron 运行时')
await mustDirectory(resourcesSource, '桌面资源暂存目录')
await mustDirectory(backendSource, 'PyInstaller 后端')

await fs.rm(prepackagedRoot, { recursive: true, force: true })
await fs.rm(appSource, { recursive: true, force: true })
await fs.mkdir(resolve(prepackagedRoot, 'resources'), { recursive: true })
await fs.mkdir(appSource, { recursive: true })
await fs.cp(electronSource, prepackagedRoot, { recursive: true })

// electron-builder normally renames the Electron runtime during its regular
// appDir packaging step.  This project intentionally uses --prepackaged so a
// large PyInstaller sidecar and the offline seed can be staged without the
// builder's Windows temp-directory rename race.  Rename the runtime here so
// NSIS-created shortcuts and the installed executable use the product name.
const runtimeExecutable = process.platform === 'win32' ? 'electron.exe' : 'electron'
const productExecutable = process.platform === 'win32' ? '物资地图.exe' : '物资地图'
const runtimeExecutablePath = resolve(prepackagedRoot, runtimeExecutable)
const productExecutablePath = resolve(prepackagedRoot, productExecutable)
if (!(await fs.stat(runtimeExecutablePath).catch(() => null))) {
  throw new Error(`Electron 运行时缺少入口文件：${runtimeExecutablePath}`)
}
await fs.rename(runtimeExecutablePath, productExecutablePath)

const appFiles = ['package.json', 'desktop/main.mjs', 'desktop/snapshot.mjs', 'desktop/loading.html', 'desktop/icon.svg', 'desktop/icon.ico']
for (const filename of appFiles) {
  const source = resolve(projectRoot, filename)
  const destination = resolve(appSource, filename)
  await fs.mkdir(resolve(destination, '..'), { recursive: true })
  await fs.copyFile(source, destination)
}
await createPackage(appSource, resolve(prepackagedRoot, 'resources/app.asar'))
await fs.cp(resourcesSource, resolve(prepackagedRoot, 'resources/app-resources'), { recursive: true })
await fs.cp(backendSource, resolve(prepackagedRoot, 'resources/backend'), { recursive: true })
console.log(`[desktop:prepackaged] 已生成：${prepackagedRoot}`)
