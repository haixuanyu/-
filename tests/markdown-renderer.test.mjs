import test from 'node:test'
import assert from 'node:assert/strict'
import { renderMarkdown } from '../src/utils/markdown.js'

test('Markdown renderer supports report blocks and safe links', () => {
  const html = renderMarkdown([
    '# 标题',
    '',
    '> 核心判断',
    '',
    '## 指标',
    '- **价格**：100',
    '1. 第一项',
    '2. 第二项',
    '',
    '[来源](https://example.com/report)',
    '`EIA`',
  ].join('\n'))

  assert.match(html, /<h1>标题<\/h1>/)
  assert.match(html, /<blockquote>核心判断<\/blockquote>/)
  assert.match(html, /<strong>价格<\/strong>/)
  assert.match(html, /<ol><li>第一项<\/li><li>第二项<\/li><\/ol>/)
  assert.match(html, /href="https:\/\/example\.com\/report" target="_blank" rel="noopener noreferrer"/)
  assert.match(html, /<code>EIA<\/code>/)
})

test('Markdown renderer escapes raw HTML and disallows unsafe links', () => {
  const html = renderMarkdown('<script>alert(1)</script>\n\n[javascript](javascript:alert(1))\n\\*literal\\*')

  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/)
  assert.doesNotMatch(html, /<script>/)
  assert.doesNotMatch(html, /href=/)
  assert.match(html, /\*literal\*/)
})
