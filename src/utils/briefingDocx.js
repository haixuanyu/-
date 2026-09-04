function xmlEscape(value) {
  return String(value || '').replace(/[<>&'\"]/g, (character) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', "'": '&apos;', '"': '&quot;' })[character])
}

function safeUrl(value) {
  try {
    const url = new URL(String(value || ''))
    return ['http:', 'https:'].includes(url.protocol) ? url.href : ''
  } catch {
    return ''
  }
}

function run(text, { bold = false, italic = false, color = '', size = 22 } = {}) {
  const properties = [
    '<w:rFonts w:ascii="Microsoft YaHei" w:hAnsi="Microsoft YaHei" w:eastAsia="等线" w:cs="等线"/>',
    `<w:sz w:val="${size}"/><w:szCs w:val="${size}"/>`,
    bold ? '<w:b/><w:bCs/>' : '', italic ? '<w:i/><w:iCs/>' : '',
    color ? `<w:color w:val="${color}"/>` : '',
  ].join('')
  return `<w:r><w:rPr>${properties}</w:rPr><w:t xml:space="preserve">${xmlEscape(text)}</w:t></w:r>`
}

function paragraph(content, { style = '', align = '', before = 0, after = 100, indent = '' } = {}) {
  const properties = [style ? `<w:pStyle w:val="${style}"/>` : '', align ? `<w:jc w:val="${align}"/>` : '', `<w:spacing w:before="${before}" w:after="${after}"/>`, indent ? `<w:ind ${indent}/>` : ''].join('')
  return `<w:p><w:pPr>${properties}</w:pPr>${content}</w:p>`
}

export function parseBriefingMarkdown(markdown) {
  const blocks = []
  let kpis = []
  const flushKpis = () => { if (kpis.length) blocks.push({ type: 'kpi', items: kpis }); kpis = [] }
  String(markdown || '').split(/\r?\n/).forEach((rawLine) => {
    const line = rawLine.trim()
    if (!line) { flushKpis(); return }
    const heading = line.match(/^(#{1,3})\s+(.+)$/)
    if (heading) { flushKpis(); if (blocks.length === 0) return; blocks.push({ type: 'heading', level: heading[1].length, text: heading[2].replace(/[*_`]/g, '') }); return }
    const kpi = line.match(/^-\s+\*\*(.+?)\*\*[：:]\s*(.+)$/)
    if (kpi) { kpis.push({ label: kpi[1], value: kpi[2] }); return }
    const bullet = line.match(/^-\s+(.+)$/)
    if (bullet) { flushKpis(); blocks.push({ type: 'bullet', text: bullet[1].replace(/\*\*/g, '') }); return }
    const chart = line.match(/^>\s*图表：(.+?)(?:。|$)/)
    if (chart) { flushKpis(); blocks.push({ type: 'chart', title: chart[1] }); return }
    flushKpis(); blocks.push({ type: 'paragraph', text: line.replace(/^>\s*/, '').replace(/\*\*/g, '') })
  })
  flushKpis()
  return blocks
}

function kpiTable(items) {
  const cell = (content, header = false) => `<w:tc><w:tcPr><w:tcW w:w="4500" w:type="dxa"/></w:tcPr>${paragraph(run(content, { bold: header, color: header ? 'FFFFFF' : '182838' }), { after: 40 })}</w:tc>`
  const row = (left, right, header = false) => `<w:tr>${cell(left, header)}${cell(right, header)}</w:tr>`
  return `<w:tbl><w:tblPr><w:tblW w:w="9000" w:type="dxa"/><w:tblBorders><w:top w:val="single" w:sz="4" w:color="8ABCC6"/><w:left w:val="single" w:sz="4" w:color="8ABCC6"/><w:bottom w:val="single" w:sz="4" w:color="8ABCC6"/><w:right w:val="single" w:sz="4" w:color="8ABCC6"/><w:insideH w:val="single" w:sz="4" w:color="C9E1E5"/><w:insideV w:val="single" w:sz="4" w:color="C9E1E5"/></w:tblBorders></w:tblPr><w:tblGrid><w:gridCol w:w="4500"/><w:gridCol w:w="4500"/></w:tblGrid>${row('指标', '数值', true)}${items.map((item) => row(item.label, item.value)).join('')}</w:tbl>`
}

function dataUrlBytes(dataUrl) {
  const encoded = String(dataUrl || '').split(',')[1]
  if (!encoded) throw new Error('图表图片数据无效')
  const binary = atob(encoded)
  const bytes = new Uint8Array(binary.length)
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index)
  return bytes
}

function crc32(bytes) {
  let crc = 0xffffffff
  for (const byte of bytes) {
    crc ^= byte
    for (let bit = 0; bit < 8; bit += 1) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1))
  }
  return (crc ^ 0xffffffff) >>> 0
}

function u16(value) { return new Uint8Array([value & 255, (value >>> 8) & 255]) }
function u32(value) { return new Uint8Array([value & 255, (value >>> 8) & 255, (value >>> 16) & 255, (value >>> 24) & 255]) }
function joinBytes(...arrays) {
  const result = new Uint8Array(arrays.reduce((sum, item) => sum + item.length, 0))
  let offset = 0
  arrays.forEach((item) => { result.set(item, offset); offset += item.length })
  return result
}

function createZip(entries) {
  const encoder = new TextEncoder()
  const local = []
  const central = []
  let offset = 0
  entries.forEach(({ name, data }) => {
    const filename = encoder.encode(name)
    const checksum = crc32(data)
    const header = joinBytes(u32(0x04034b50), u16(20), u16(0), u16(0), u16(0), u16(0), u32(checksum), u32(data.length), u32(data.length), u16(filename.length), u16(0), filename, data)
    local.push(header)
    central.push({ filename, checksum, size: data.length, offset })
    offset += header.length
  })
  const centralDirectory = joinBytes(...central.map(({ filename, checksum, size, offset: entryOffset }) => joinBytes(u32(0x02014b50), u16(20), u16(20), u16(0), u16(0), u16(0), u16(0), u32(checksum), u32(size), u32(size), u16(filename.length), u16(0), u16(0), u16(0), u16(0), u32(0), u32(entryOffset), filename)))
  const end = joinBytes(u32(0x06054b50), u16(0), u16(0), u16(entries.length), u16(entries.length), u32(centralDirectory.length), u32(offset), u16(0))
  return joinBytes(...local, centralDirectory, end)
}

function imageDrawing(relationId, number) {
  const cx = 5486400
  const cy = 2377440
  return `<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"><wp:extent cx="${cx}" cy="${cy}"/><wp:docPr id="${number}" name="AI briefing chart ${number}"/><a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:nvPicPr><pic:cNvPr id="${number}" name="chart-${number}.png"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="${relationId}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="${cx}" cy="${cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>`
}

function documentXml(body) {
  return `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>${body}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr></w:body></w:document>`
}

function contentTypes() {
  return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
}

function downloadDocx(bytes, filename) {
  const blob = new Blob([bytes], { type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

export async function exportBriefingToDocx({ title = 'AI 数据简报', subtitle = '', markdown = '', charts = [], chartInstances = [], searchLinks = [], filename = 'AI数据简报.docx' } = {}) {
  const body = [paragraph(run(title, { bold: true, color: '0B5368', size: 32 }), { align: 'center', after: 80 }), subtitle ? paragraph(run(subtitle, { italic: true, color: '667788' }), { align: 'center', after: 220 }) : '']
  const media = []
  const relations = []
  let chartIndex = 0
  const chartErrors = []
  parseBriefingMarkdown(markdown).forEach((block) => {
    if (block.type === 'heading') body.push(paragraph(run(block.text, { bold: true, color: '0B7285', size: block.level === 3 ? 24 : 28 }), { before: 180, after: 90 }))
    else if (block.type === 'kpi') body.push(kpiTable(block.items))
    else if (block.type === 'bullet') body.push(paragraph(run(`• ${block.text}`), { indent: 'w:left="720" w:hanging="360"', after: 60 }))
    else if (block.type === 'chart') {
      const definition = charts[chartIndex]
      body.push(paragraph(run(definition?.title || block.title, { bold: true, color: '214F5D' }), { before: 130, after: 60 }))
      try {
        const chart = chartInstances?.[chartIndex]
        const dataUrl = chart?.getDataURL?.({ type: 'png', pixelRatio: 3, backgroundColor: '#ffffff' })
        if (!dataUrl) throw new Error('图表未能导出为图片')
        const relationId = `rId${relations.length + 1}`
        relations.push({ id: relationId, target: `media/chart-${chartIndex + 1}.png`, type: 'image' })
        media.push({ name: `word/media/chart-${chartIndex + 1}.png`, data: dataUrlBytes(dataUrl) })
        body.push(imageDrawing(relationId, chartIndex + 1))
      } catch (exception) {
        chartErrors.push({ index: chartIndex, message: exception.message || '图表导出失败' })
        body.push(paragraph(run('图表导出失败，正文已保留。', { italic: true, color: 'A36B22' }), { after: 80 }))
      }
      chartIndex += 1
    } else body.push(paragraph(run(block.text), { after: 110 }))
  })
  const links = (searchLinks || []).map((link) => ({ ...link, url: safeUrl(link.url) })).filter((link) => link.url)
  if (links.length) {
    body.push(paragraph(run('参考来源', { bold: true, color: '0B7285', size: 28 }), { before: 180, after: 90 }))
    links.forEach((link) => {
      const relationId = `rId${relations.length + 1}`
      relations.push({ id: relationId, target: link.url, type: 'hyperlink' })
      body.push(paragraph(`<w:hyperlink r:id="${relationId}">${run(`${link.title} · ${link.sourceDomain}`, { color: '0563C1' })}</w:hyperlink>`, { indent: 'w:left="720" w:hanging="360"', after: 60 }))
    })
  }
  const relationshipXml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">${relations.map((item) => `<Relationship Id="${item.id}" Type="${item.type === 'image' ? 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/image' : 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink'}" Target="${xmlEscape(item.target)}"${item.type === 'hyperlink' ? ' TargetMode="External"' : ''}/>`).join('')}</Relationships>`
  const rootRels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'
  const encoder = new TextEncoder()
  const entries = [
    { name: '[Content_Types].xml', data: encoder.encode(contentTypes()) },
    { name: '_rels/.rels', data: encoder.encode(rootRels) },
    { name: 'word/document.xml', data: encoder.encode(documentXml(body.join(''))) },
    { name: 'word/_rels/document.xml.rels', data: encoder.encode(relationshipXml) },
    ...media,
  ]
  downloadDocx(createZip(entries), filename)
  return { chartErrors }
}
