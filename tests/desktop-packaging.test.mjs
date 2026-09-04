import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { promises as fs, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { copySnapshotSeed, safeChild, verifySnapshot } from '../desktop/snapshot.mjs'

const desktopMain = readFileSync(new URL('../desktop/main.mjs', import.meta.url), 'utf8')
const backendSpec = readFileSync(new URL('../desktop/backend.spec', import.meta.url), 'utf8')
const desktopVerify = readFileSync(new URL('../scripts/verify_desktop_bundle.mjs', import.meta.url), 'utf8')
const packageJson = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))

async function hash(value) {
  return createHash('sha256').update(value).digest('hex')
}

async function makeSeed() {
  const root = await fs.mkdtemp(join(tmpdir(), 'wuziditu-desktop-'))
  const sqlite = Buffer.from('verified sqlite snapshot')
  const manifest = Buffer.from('{"schemaVersion":"runtime-snapshot-v1","publicationSchemaVersion":"runtime-publication-v1"}\n')
  await fs.writeFile(join(root, 'snapshot.sqlite3'), sqlite)
  await fs.writeFile(join(root, 'snapshot.manifest.json'), manifest)
  await fs.writeFile(join(root, 'current.json'), `${JSON.stringify({
    snapshotId: 'test-snapshot',
    sqliteFile: 'snapshot.sqlite3',
    manifestFile: 'snapshot.manifest.json',
    fileSha256: await hash(sqlite),
    manifestSha256: await hash(manifest),
  })}\n`)
  return root
}

test('snapshot seed is copied with verification and progress reporting', async () => {
  const seed = await makeSeed()
  const target = await fs.mkdtemp(join(tmpdir(), 'wuziditu-user-'))
  try {
    const progress = []
    const result = await copySnapshotSeed({ seedRoot: seed, targetRoot: target, onProgress: (value) => progress.push(value) })
    assert.equal(result.copied, true)
    assert.equal(await verifySnapshot(target), true)
    assert.ok(progress.length > 0)
    assert.equal(JSON.parse(await fs.readFile(join(target, 'current.json'), 'utf8')).snapshotId, 'test-snapshot')
  } finally {
    await fs.rm(seed, { recursive: true, force: true })
    await fs.rm(target, { recursive: true, force: true })
  }
})

test('a valid user snapshot is reused without rewriting it', async () => {
  const seed = await makeSeed()
  const target = await fs.mkdtemp(join(tmpdir(), 'wuziditu-user-'))
  try {
    await copySnapshotSeed({ seedRoot: seed, targetRoot: target })
    const before = await fs.stat(join(target, 'snapshot.sqlite3'))
    const result = await copySnapshotSeed({ seedRoot: seed, targetRoot: target })
    const after = await fs.stat(join(target, 'snapshot.sqlite3'))
    assert.equal(result.copied, false)
    assert.equal(after.mtimeMs, before.mtimeMs)
  } finally {
    await fs.rm(seed, { recursive: true, force: true })
    await fs.rm(target, { recursive: true, force: true })
  }
})

test('a tampered user snapshot is preserved and repaired from the seed', async () => {
  const seed = await makeSeed()
  const target = await fs.mkdtemp(join(tmpdir(), 'wuziditu-user-'))
  try {
    await copySnapshotSeed({ seedRoot: seed, targetRoot: target })
    await fs.writeFile(join(target, 'snapshot.sqlite3'), 'tampered')
    await copySnapshotSeed({ seedRoot: seed, targetRoot: target })
    assert.equal(await verifySnapshot(target), true)
    const backups = (await fs.readdir(target)).filter((name) => name.includes('.invalid-'))
    assert.ok(backups.length >= 1)
  } finally {
    await fs.rm(seed, { recursive: true, force: true })
    await fs.rm(target, { recursive: true, force: true })
  }
})

test('a hash-valid but incompatible snapshot is replaced by the supported seed', async () => {
  const seed = await makeSeed()
  const target = await fs.mkdtemp(join(tmpdir(), 'wuziditu-user-'))
  try {
    await copySnapshotSeed({ seedRoot: seed, targetRoot: target })
    const incompatible = Buffer.from('{"schemaVersion":"runtime-snapshot-v0","publicationSchemaVersion":"runtime-publication-v0"}\n')
    await fs.writeFile(join(target, 'snapshot.manifest.json'), incompatible)
    const pointerPath = join(target, 'current.json')
    const pointer = JSON.parse(await fs.readFile(pointerPath, 'utf8'))
    pointer.manifestSha256 = await hash(incompatible)
    await fs.writeFile(pointerPath, JSON.stringify(pointer))
    assert.equal(await verifySnapshot(target), true)
    const result = await copySnapshotSeed({ seedRoot: seed, targetRoot: target })
    assert.equal(result.copied, true)
    assert.equal(await verifySnapshot(target), true)
  } finally {
    await fs.rm(seed, { recursive: true, force: true })
    await fs.rm(target, { recursive: true, force: true })
  }
})

test('a bad seed hash fails before changing the target', async () => {
  const seed = await makeSeed()
  const target = await fs.mkdtemp(join(tmpdir(), 'wuziditu-user-'))
  try {
    const pointerPath = join(seed, 'current.json')
    const pointer = JSON.parse(await fs.readFile(pointerPath, 'utf8'))
    pointer.fileSha256 = '0'.repeat(64)
    await fs.writeFile(pointerPath, JSON.stringify(pointer))
    await assert.rejects(copySnapshotSeed({ seedRoot: seed, targetRoot: target }), /完整性校验失败/)
    assert.deepEqual(await fs.readdir(target), [])
  } finally {
    await fs.rm(seed, { recursive: true, force: true })
    await fs.rm(target, { recursive: true, force: true })
  }
})

test('snapshot file names cannot escape their root', () => {
  assert.throws(() => safeChild('C:/Users/test/runtime', '../secrets.sqlite3'), /路径越界/)
})

test('desktop backend forwards Baidu translation configuration', () => {
  assert.match(desktopMain, /'BAIDU_TRANSLATE_APP_ID'/)
  assert.match(desktopMain, /'BAIDU_TRANSLATE_SECRET'/)
  assert.match(desktopMain, /'BAIDU_TRANSLATE_TIMEOUT'/)
  assert.match(desktopMain, /'BAIDU_TRANSLATE_MIN_INTERVAL'/)
})

test('desktop backend collects offline bilingual stopword resources', () => {
  for (const filename of [
    'zh.txt', 'en.txt', 'countries_zh.txt', 'countries_en.txt',
    'NOTICE.md', 'LICENSE-zh.txt', 'LICENSE-en.txt', 'LICENSE-country-list.txt',
  ]) {
    assert.match(backendSpec, new RegExp(`server/resources/stopwords/${filename.replace('.', '\\.')}`))
  }
  assert.match(backendSpec, /collect_data_files\(package, include_py_files=False\)/)
})

test('desktop release metadata is versioned and manual-install only', () => {
  assert.equal(packageJson.version, '1.0.1')
  assert.match(packageJson.scripts['desktop:dist'], /--publish never/)
  assert.match(desktopVerify, /const expectedInstallerName = `物资地图-Setup-\$\{appVersion\}-x64\.exe`/)
  assert.match(desktopVerify, /latest\.yml/)
  assert.match(desktopVerify, /安装器未进行代码签名/)
  assert.doesNotMatch(desktopVerify, /1\.0\.0/)
})
