import { createHash } from 'node:crypto'
import { constants as fsConstants, createReadStream, createWriteStream } from 'node:fs'
import { promises as fs } from 'node:fs'
import { dirname, resolve, sep } from 'node:path'
import { pipeline } from 'node:stream/promises'
import { Transform } from 'node:stream'

function safeChild(root, value) {
  const base = resolve(root)
  const candidate = resolve(base, value)
  if (candidate !== base && !candidate.startsWith(`${base}${sep}`)) {
    throw new Error(`资源路径越界：${value}`)
  }
  return candidate
}

async function sha256File(filename) {
  const digest = createHash('sha256')
  for await (const chunk of createReadStream(filename)) digest.update(chunk)
  return digest.digest('hex')
}

async function readPointer(root) {
  try {
    const pointer = JSON.parse(await fs.readFile(safeChild(root, 'current.json'), 'utf8'))
    if (!pointer || typeof pointer !== 'object') return null
    if (typeof pointer.sqliteFile !== 'string' || typeof pointer.manifestFile !== 'string') return null
    if (typeof pointer.fileSha256 !== 'string' || typeof pointer.manifestSha256 !== 'string') return null
    return pointer
  } catch {
    return null
  }
}

function pointerFiles(root, pointer) {
  if (!pointer) return null
  return {
    sqlite: safeChild(root, pointer.sqliteFile),
    manifest: safeChild(root, pointer.manifestFile),
  }
}

async function verifySnapshot(root, { compatible = false } = {}) {
  const pointer = await readPointer(root)
  const files = pointerFiles(root, pointer)
  if (!files) return false
  try {
    const [sqliteStat, manifestStat] = await Promise.all([fs.stat(files.sqlite), fs.stat(files.manifest)])
    if (!sqliteStat.isFile() || !manifestStat.isFile()) return false
    const [sqliteHash, manifestHash] = await Promise.all([
      sha256File(files.sqlite),
      sha256File(files.manifest),
    ])
    const hashesMatch = sqliteHash.toLowerCase() === pointer.fileSha256.toLowerCase()
      && manifestHash.toLowerCase() === pointer.manifestSha256.toLowerCase()
    if (!hashesMatch || !compatible) return hashesMatch
    const manifest = JSON.parse(await fs.readFile(files.manifest, 'utf8'))
    return manifest.schemaVersion === 'runtime-snapshot-v1'
      && manifest.publicationSchemaVersion === 'runtime-publication-v1'
  } catch {
    return false
  }
}

async function copyAndHash(source, destination, onProgress) {
  const stat = await fs.stat(source)
  const digest = createHash('sha256')
  let copied = 0
  const hashingTransform = new Transform({
    transform(chunk, _encoding, callback) {
      digest.update(chunk)
      copied += chunk.length
      if (onProgress && stat.size > 0) onProgress(copied / stat.size)
      callback(null, chunk)
    },
  })
  await pipeline(createReadStream(source), hashingTransform, createWriteStream(destination, { flags: 'wx' }))
  return { sha256: digest.digest('hex'), size: copied }
}

async function copySnapshotSeed({ seedRoot, targetRoot, onProgress } = {}) {
  const seedPointer = await readPointer(seedRoot)
  const seedFiles = pointerFiles(seedRoot, seedPointer)
  if (!seedFiles || !(await verifySnapshot(seedRoot, { compatible: true }))) {
    throw new Error('核心快照完整性校验失败，请重新下载或重新构建安装包。')
  }
  await fs.mkdir(targetRoot, { recursive: true })
  if (await verifySnapshot(targetRoot, { compatible: true })) return { copied: false, pointer: seedPointer }

  const existingPointer = safeChild(targetRoot, 'current.json')
  try {
    await fs.rename(existingPointer, `${existingPointer}.invalid-${Date.now()}`)
  } catch (error) {
    if (error.code !== 'ENOENT') throw error
  }

  const temporaryRoot = safeChild(targetRoot, `.seed-${process.pid}-${Date.now()}-${Math.random().toString(16).slice(2)}`)
  await fs.mkdir(temporaryRoot, { recursive: true })
  try {
    const sqliteTarget = safeChild(temporaryRoot, seedPointer.sqliteFile)
    const manifestTarget = safeChild(temporaryRoot, seedPointer.manifestFile)
    await fs.mkdir(dirname(sqliteTarget), { recursive: true })
    await fs.mkdir(dirname(manifestTarget), { recursive: true })
    const copyResult = await copyAndHash(seedFiles.sqlite, sqliteTarget, onProgress)
    if (copyResult.sha256.toLowerCase() !== seedPointer.fileSha256.toLowerCase()) throw new Error('核心 SQLite 快照校验失败。')
    await fs.copyFile(seedFiles.manifest, manifestTarget, fsConstants.COPYFILE_EXCL)
    const manifestHash = await sha256File(manifestTarget)
    if (manifestHash.toLowerCase() !== seedPointer.manifestSha256.toLowerCase()) throw new Error('核心快照清单校验失败。')

    for (const filename of [seedPointer.sqliteFile, seedPointer.manifestFile]) {
      const source = safeChild(temporaryRoot, filename)
      const target = safeChild(targetRoot, filename)
      await fs.mkdir(dirname(target), { recursive: true })
      try {
        await fs.rename(target, `${target}.invalid-${Date.now()}`)
      } catch (error) {
        if (error.code !== 'ENOENT') throw error
      }
      await fs.rename(source, target)
    }
    const pointerTarget = safeChild(temporaryRoot, 'current.json')
    await fs.writeFile(pointerTarget, `${JSON.stringify(seedPointer)}\n`, { encoding: 'utf8', flag: 'wx' })
    await fs.rename(pointerTarget, existingPointer)
  } finally {
    await fs.rm(temporaryRoot, { recursive: true, force: true }).catch(() => {})
  }
  if (!(await verifySnapshot(targetRoot, { compatible: true }))) throw new Error('用户数据目录中的核心快照校验失败。')
  return { copied: true, pointer: seedPointer }
}

export { copyAndHash, copySnapshotSeed, safeChild, sha256File, verifySnapshot }
