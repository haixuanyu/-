import assert from 'node:assert/strict'
import { test } from 'node:test'

import { exportBriefingToPdf } from '../src/utils/briefingExport.js'
import { exportBriefingToDocx, parseBriefingMarkdown } from '../src/utils/briefingDocx.js'

function decodeStoredZip(blob) {
  return blob.arrayBuffer().then((buffer) => {
    const bytes = new Uint8Array(buffer)
    const view = new DataView(buffer)
    const entries = new Map()
    let offset = 0
    while (offset + 4 <= bytes.length && view.getUint32(offset, true) === 0x04034b50) {
      const compressedSize = view.getUint32(offset + 18, true)
      const nameLength = view.getUint16(offset + 26, true)
      const extraLength = view.getUint16(offset + 28, true)
      const name = new TextDecoder().decode(bytes.slice(offset + 30, offset + 30 + nameLength))
      const dataStart = offset + 30 + nameLength + extraLength
      entries.set(name, bytes.slice(dataStart, dataStart + compressedSize))
      offset = dataStart + compressedSize
    }
    return entries
  })
}

function installDownloadStubs() {
  const previousDocument = globalThis.document
  const previousCreateObjectURL = globalThis.URL.createObjectURL
  const previousRevokeObjectURL = globalThis.URL.revokeObjectURL
  const downloads = []
  const jpeg = 'data:image/jpeg;base64,' + Buffer.from('jpeg').toString('base64')

  const context = {
    fillStyle: '',
    strokeStyle: '',
    font: '',
    scale() {},
    fillRect() {},
    strokeRect() {},
    fillText() {},
    drawImage() {},
    measureText(value) { return { width: String(value || '').length * 7 } },
  }
  const makeCanvas = () => ({
    width: 0,
    height: 0,
    getContext() { return context },
    toDataURL() { return jpeg },
  })
  globalThis.document = {
    createElement(tag) {
      if (tag === 'canvas') return makeCanvas()
      if (tag === 'a') return { click() {} }
      throw new Error(`unexpected element: ${tag}`)
    },
  }
  globalThis.URL.createObjectURL = (blob) => {
    downloads.push(blob)
    return 'blob:test'
  }
  globalThis.URL.revokeObjectURL = () => {}

  return {
    downloads,
    restore() {
      globalThis.document = previousDocument
      globalThis.URL.createObjectURL = previousCreateObjectURL
      globalThis.URL.revokeObjectURL = previousRevokeObjectURL
    },
  }
}

test('Word export creates real A4 OOXML with KPI table, chart media and safe hyperlink', async () => {
  const stubs = installDownloadStubs()
  try {
    const chartPng = 'data:image/png;base64,' + Buffer.from('png').toString('base64')
    const result = await exportBriefingToDocx({
      title: 'World Bank 商品价格',
      markdown: '# World Bank 商品价格\n\n## 核心指标\n\n- **玉米**：220 USD/ton\n\n> 图表：玉米价格趋势。将在 Markdown 正文播放完成后加载。\n',
      charts: [{ title: '玉米价格趋势' }],
      chartInstances: [{ getDataURL: () => chartPng }],
      searchLinks: [{ title: '资料页', sourceDomain: 'example.com', url: 'https://example.com/report?a=1&b=2' }],
    })
    assert.equal(result.chartErrors.length, 0)
    assert.equal(stubs.downloads.length, 1)
    const entries = await decodeStoredZip(stubs.downloads[0])
    const documentXml = new TextDecoder().decode(entries.get('word/document.xml'))
    const relationships = new TextDecoder().decode(entries.get('word/_rels/document.xml.rels'))
    assert.ok(entries.has('[Content_Types].xml'))
    assert.ok(entries.has('word/media/chart-1.png'))
    assert.match(documentXml, /w:pgSz w:w="11906" w:h="16838"/)
    assert.match(documentXml, /<w:tbl>/)
    assert.match(documentXml, /w:sz w:val="22"/)
    assert.match(documentXml, /r:embed="rId1"/)
    assert.match(relationships, /relationships\/image/)
    assert.match(relationships, /TargetMode="External"/)

    const failed = await exportBriefingToDocx({
      markdown: '> 图表：无法读取。',
      charts: [{ title: '无法读取' }],
      chartInstances: [{ getDataURL: () => { throw new Error('跨域画布') } }],
    })
    assert.equal(failed.chartErrors.length, 1)
    assert.equal(stubs.downloads.length, 2)
  } finally {
    stubs.restore()
  }
})

test('PDF export creates a directly downloadable PDF signature and keeps chart failures non-blocking', async () => {
  const stubs = installDownloadStubs()
  try {
    const element = {
      querySelector: () => null,
      querySelectorAll: () => [],
      getBoundingClientRect: () => ({ width: 860 }),
    }
    const result = await exportBriefingToPdf({ element })
    assert.deepEqual(result.chartErrors, [])
    assert.equal(stubs.downloads.length, 1)
    const bytes = new Uint8Array(await stubs.downloads[0].arrayBuffer())
    assert.equal(new TextDecoder().decode(bytes.slice(0, 8)), '%PDF-1.4')
    assert.ok(new TextDecoder().decode(bytes).includes('/Type /Page'))

    const failed = await exportBriefingToPdf({
      element,
      chartInstances: [{ getDataURL: () => { throw new Error('跨域画布') } }],
    })
    assert.equal(failed.chartErrors.length, 1)
    assert.equal(stubs.downloads.length, 2)
  } finally {
    stubs.restore()
  }
})

test('Word parser preserves headings, KPI groups, bullets and chart placeholders', () => {
  const blocks = parseBriefingMarkdown('# 标题\n\n## 指标\n\n- **最新值**：100\n- 观察\n\n> 图表：趋势。将在 Markdown 正文播放完成后加载。')
  assert.deepEqual(blocks.map((block) => block.type), ['kpi', 'bullet', 'chart'])
  assert.equal(blocks[0].items[0].value, '100')
  assert.equal(blocks[2].title, '趋势')
})
