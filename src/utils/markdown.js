const ESCAPED_TOKEN_PREFIX = '\uE000'

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  })[character])
}

function renderInlineMarkdown(value) {
  const escapedTokens = []
  const protectedValue = String(value).replace(/\\([\\*_[\]`#>])/g, (_, character) => {
    const token = `${ESCAPED_TOKEN_PREFIX}${escapedTokens.length}\uE001`
    escapedTokens.push(character)
    return token
  })

  let html = escapeHtml(protectedValue)
    .replace(/\[([^\]]+)]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')

  escapedTokens.forEach((character, index) => {
    html = html.replace(`${ESCAPED_TOKEN_PREFIX}${index}\uE001`, escapeHtml(character))
  })
  return html
}

export function renderMarkdown(markdown) {
  const html = []
  const paragraph = []
  let unorderedItems = []
  let orderedItems = []

  const flushParagraph = () => {
    if (!paragraph.length) return
    html.push(`<p>${paragraph.join('<br>')}</p>`)
    paragraph.length = 0
  }
  const flushLists = () => {
    if (unorderedItems.length) {
      html.push(`<ul>${unorderedItems.map(item => `<li>${item}</li>`).join('')}</ul>`)
      unorderedItems = []
    }
    if (orderedItems.length) {
      html.push(`<ol>${orderedItems.map(item => `<li>${item}</li>`).join('')}</ol>`)
      orderedItems = []
    }
  }
  const flushAll = () => {
    flushParagraph()
    flushLists()
  }

  String(markdown || '').split('\n').forEach((rawLine) => {
    const line = rawLine.trimEnd()
    if (!line.trim()) {
      flushAll()
    } else if (/^###\s+/.test(line)) {
      flushAll()
      html.push(`<h3>${renderInlineMarkdown(line.replace(/^###\s+/, ''))}</h3>`)
    } else if (/^##\s+/.test(line)) {
      flushAll()
      html.push(`<h2>${renderInlineMarkdown(line.replace(/^##\s+/, ''))}</h2>`)
    } else if (/^#\s+/.test(line)) {
      flushAll()
      html.push(`<h1>${renderInlineMarkdown(line.replace(/^#\s+/, ''))}</h1>`)
    } else if (/^>\s?/.test(line)) {
      flushAll()
      html.push(`<blockquote>${renderInlineMarkdown(line.replace(/^>\s?/, ''))}</blockquote>`)
    } else if (/^[-*]\s+/.test(line)) {
      flushParagraph()
      if (orderedItems.length) flushLists()
      unorderedItems.push(renderInlineMarkdown(line.replace(/^[-*]\s+/, '')))
    } else if (/^\d+[.)]\s+/.test(line)) {
      flushParagraph()
      if (unorderedItems.length) flushLists()
      orderedItems.push(renderInlineMarkdown(line.replace(/^\d+[.)]\s+/, '')))
    } else {
      flushLists()
      paragraph.push(renderInlineMarkdown(line))
    }
  })
  flushAll()
  return html.join('')
}
