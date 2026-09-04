export function safeExportName(value, extension) {
  const suffix = String(extension || '').replace(/^\.+/, '').toLowerCase()
  const base = String(value || 'AI数据简报')
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, '-')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 90) || 'AI数据简报'
  return suffix ? `${base}.${suffix}` : base
}

export function captureChartImages(chartInstances = []) {
  const images = new Map()
  const errors = []
  chartInstances.forEach((chart, index) => {
    try {
      if (typeof chart?.getDataURL !== 'function') return
      const dataUrl = chart.getDataURL({ type: 'png', pixelRatio: 3, backgroundColor: '#ffffff' })
      if (dataUrl) images.set(chart.getDom?.()?.id || String(index), dataUrl)
    } catch (exception) {
      errors.push({ index, message: exception?.message || '未知图表错误' })
    }
  })
  return { images, errors }
}

function imageFromDataUrl(dataUrl) {
  return new Promise((resolve, reject) => {
    const image = new Image()
    image.onload = () => resolve(image)
    image.onerror = () => reject(new Error('图表图片无法读取'))
    image.src = dataUrl
  })
}

function wrapText(context, text, x, y, maxWidth, lineHeight) {
  const source = String(text || '').trim()
  if (!source) return y
  const lines = []
  let line = ''
  for (const character of source) {
    const next = line + character
    if (line && context.measureText(next).width > maxWidth) {
      lines.push(line)
      line = character
    } else line = next
  }
  if (line) lines.push(line)
  lines.forEach((item) => { context.fillText(item, x, y); y += lineHeight })
  return y
}

async function renderReportCanvas(element, chartInstances) {
  if (typeof document === 'undefined') throw new Error('当前环境不支持图表导出')
  const root = element.querySelector('.report') || element
  const width = Math.max(760, Math.min(1100, Math.round(element.getBoundingClientRect().width || 860)))
  const scale = 2
  const canvas = document.createElement('canvas')
  canvas.width = width * scale
  // Keep the backing canvas under Chromium's usual 32767px dimension limit;
  // the ten-source reports fit comfortably in this logical-height budget.
  canvas.height = 16000 * scale
  const context = canvas.getContext('2d')
  context.scale(scale, scale)
  context.fillStyle = '#ffffff'
  context.fillRect(0, 0, width, 16000)
  context.font = '14px "Microsoft YaHei", "Noto Sans CJK SC", sans-serif'
  context.fillStyle = '#182838'
  const margin = 52
  const contentWidth = width - margin * 2
  let y = 54
  const chartCapture = captureChartImages(chartInstances)
  const chartErrors = [...chartCapture.errors]
  const nodes = [...root.querySelectorAll('h1, h2, h3, p, blockquote, .report-subtitle, .report-meta, .report-kpi-grid, .report-chart-section, .report-list, .report-evidence')]
  for (const node of nodes) {
    if (node.closest('.report-kpi-grid') !== node && node.matches('p')) continue
    if (node.matches('h1')) {
      context.font = '700 28px "Microsoft YaHei", sans-serif'
      context.fillStyle = '#0b5368'
      y = wrapText(context, node.textContent, margin, y, contentWidth, 38) + 16
      context.font = '14px "Microsoft YaHei", sans-serif'
      context.fillStyle = '#182838'
    } else if (node.matches('h2, h3')) {
      context.font = `700 ${node.matches('h2') ? 19 : 16}px "Microsoft YaHei", sans-serif`
      context.fillStyle = '#0b7285'
      y = wrapText(context, node.textContent, margin, y, contentWidth, 26) + 9
      context.font = '14px "Microsoft YaHei", sans-serif'
      context.fillStyle = '#182838'
    } else if (node.matches('.report-kpi-grid')) {
      const cards = [...node.querySelectorAll('.report-kpi')]
      const columns = Math.min(3, Math.max(1, cards.length))
      const cardWidth = (contentWidth - (columns - 1) * 12) / columns
      const rows = Math.ceil(cards.length / columns)
      cards.forEach((card, index) => {
        const column = index % columns
        const row = Math.floor(index / columns)
        const x = margin + column * (cardWidth + 12)
        const top = y + row * 74
        context.fillStyle = '#eff8fa'
        context.fillRect(x, top - 20, cardWidth, 62)
        context.strokeStyle = '#b8dce3'
        context.strokeRect(x, top - 20, cardWidth, 62)
        context.fillStyle = '#4a6873'
        context.font = '11px "Microsoft YaHei", sans-serif'
        context.fillText(card.querySelector('.report-kpi-label')?.textContent || '', x + 10, top - 2)
        context.fillStyle = '#122f3e'
        context.font = '700 18px "Microsoft YaHei", sans-serif'
        context.fillText(card.querySelector('.report-kpi-value')?.textContent || '', x + 10, top + 22)
      })
      y += rows * 74 + 8
    } else if (node.matches('.report-chart-section')) {
      context.fillStyle = '#f7fbfc'
      context.fillRect(margin, y - 18, contentWidth, 318)
      context.strokeStyle = '#c6e1e6'
      context.strokeRect(margin, y - 18, contentWidth, 318)
      context.fillStyle = '#214f5d'
      context.font = '700 13px "Microsoft YaHei", sans-serif'
      context.fillText(node.querySelector('.report-chart-title')?.textContent || '图表', margin + 12, y + 3)
      const chartElement = node.querySelector('.report-chart')
      const imageUrl = chartCapture.images.get(chartElement?.id)
      if (imageUrl) {
        try {
          const image = await imageFromDataUrl(imageUrl)
          context.drawImage(image, margin + 12, y + 16, contentWidth - 24, 272)
        } catch (exception) {
          chartErrors.push({ message: exception.message })
          context.fillStyle = '#a36b22'
          context.fillText('图表导出失败，正文已保留。', margin + 12, y + 150)
        }
      } else {
        chartErrors.push({ message: '图表未能导出为图片' })
        context.fillStyle = '#a36b22'
        context.fillText('图表导出失败，正文已保留。', margin + 12, y + 150)
      }
      y += 336
    } else if (node.matches('.report-evidence')) {
      context.font = '12px "Microsoft YaHei", sans-serif'
      for (const item of node.querySelectorAll('.report-source')) y = wrapText(context, `• ${item.textContent}`, margin, y, contentWidth, 21) + 2
      y += 6
    } else if (node.matches('.report-list')) {
      context.font = '14px "Microsoft YaHei", sans-serif'
      for (const item of node.querySelectorAll('li')) y = wrapText(context, `• ${item.textContent}`, margin + 12, y, contentWidth - 12, 25) + 2
      y += 6
    } else {
      context.font = '14px "Microsoft YaHei", sans-serif'
      y = wrapText(context, node.textContent, margin, y, contentWidth, 25) + 7
    }
  }
  const finalHeight = Math.min(16000, Math.max(300, Math.ceil(y + 60)))
  const cropped = document.createElement('canvas')
  cropped.width = canvas.width
  cropped.height = finalHeight * scale
  cropped.getContext('2d').drawImage(canvas, 0, 0, cropped.width, cropped.height)
  return { canvas: cropped, chartErrors }
}

function base64Bytes(dataUrl) {
  const value = String(dataUrl).split(',')[1] || ''
  const binary = atob(value)
  const bytes = new Uint8Array(binary.length)
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index)
  return bytes
}

function concatBytes(...arrays) {
  const total = arrays.reduce((sum, array) => sum + array.length, 0)
  const result = new Uint8Array(total)
  let offset = 0
  arrays.forEach((array) => { result.set(array, offset); offset += array.length })
  return result
}

function pdfFromJpeg(jpeg, pixelWidth, pixelHeight) {
  const encoder = new TextEncoder()
  const pageWidth = 595.28
  const pageHeight = 841.89
  const margin = 28.35
  const contentHeight = pageHeight - margin * 2
  const imageWidth = pageWidth - margin * 2
  const imageHeight = pixelHeight * imageWidth / pixelWidth
  const pageCount = Math.max(1, Math.ceil(imageHeight / contentHeight))
  const objects = []
  const add = (value) => { objects.push(typeof value === 'string' ? encoder.encode(value) : value); return objects.length }
  const catalogId = add('')
  const pagesId = add('')
  const imageId = add(concatBytes(encoder.encode(`<< /Type /XObject /Subtype /Image /Width ${pixelWidth} /Height ${pixelHeight} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${jpeg.length} >>\nstream\n`), jpeg, encoder.encode('\nendstream')))
  const pageIds = []
  for (let index = 0; index < pageCount; index += 1) {
    const offset = index * contentHeight
    const content = `q\n${imageWidth.toFixed(3)} 0 0 ${imageHeight.toFixed(3)} ${margin.toFixed(3)} ${(pageHeight - margin - imageHeight + offset).toFixed(3)} cm\n/Im0 Do\nQ\n`
    const contentId = add(`<< /Length ${encoder.encode(content).length} >>\nstream\n${content}endstream`)
    pageIds.push(add(`<< /Type /Page /Parent ${pagesId} 0 R /MediaBox [0 0 ${pageWidth} ${pageHeight}] /Resources << /XObject << /Im0 ${imageId} 0 R >> >> /Contents ${contentId} 0 R >>`))
  }
  objects[catalogId - 1] = encoder.encode(`<< /Type /Catalog /Pages ${pagesId} 0 R >>`)
  objects[pagesId - 1] = encoder.encode(`<< /Type /Pages /Kids [${pageIds.map((id) => `${id} 0 R`).join(' ')}] /Count ${pageIds.length} >>`)
  const chunks = [new Uint8Array([37, 80, 68, 70, 45, 49, 46, 52, 10, 37, 255, 255, 255, 255, 10])]
  const offsets = [0]
  let length = chunks[0].length
  objects.forEach((object, index) => {
    offsets[index + 1] = length
    const prefix = encoder.encode(`${index + 1} 0 obj\n`)
    const suffix = encoder.encode('\nendobj\n')
    chunks.push(prefix, object, suffix)
    length += prefix.length + object.length + suffix.length
  })
  const xrefOffset = length
  const xref = [`xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`]
  for (let index = 1; index <= objects.length; index += 1) xref.push(`${String(offsets[index]).padStart(10, '0')} 00000 n \n`)
  xref.push(`trailer\n<< /Size ${objects.length + 1} /Root ${catalogId} 0 R >>\nstartxref\n${xrefOffset}\n%%EOF\n`)
  chunks.push(encoder.encode(xref.join('')))
  return concatBytes(...chunks)
}

export async function exportBriefingToPdf({ element, filename = 'AI数据简报.pdf', chartInstances = [] } = {}) {
  if (!element) throw new Error('没有可导出的简报正文')
  chartInstances.forEach((chart) => chart?.resize?.())
  const { canvas, chartErrors } = await renderReportCanvas(element, chartInstances)
  const pdfBytes = pdfFromJpeg(base64Bytes(canvas.toDataURL('image/jpeg', 0.94)), canvas.width, canvas.height)
  const blob = new Blob([pdfBytes], { type: 'application/pdf' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 0)
  return { chartErrors }
}
