import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const component = readFileSync(new URL('../src/components/BriefingStream.vue', import.meta.url), 'utf8')

function functionSource(name, nextName) {
  const start = component.indexOf(`function ${name}(`)
  const end = component.indexOf(`function ${nextName}(`, start)
  assert.notEqual(start, -1, `${name} should exist`)
  assert.notEqual(end, -1, `${nextName} should follow ${name}`)
  return component.slice(start, end)
}

test('briefing replaces cited-only evidence with all successful search links', () => {
  assert.match(component, /getSuccessfulSearchResults/)
  assert.match(component, /replaceEvidenceWithSearchResults\(container\)/)
  assert.match(component, /参考来源（Web Search 全部结果）/)
  assert.doesNotMatch(component, /evidence_ids|citedSourceIds|removeUncitedEvidence/)
})

test('search links are captured from latest JSON before rendered HTML is mounted', () => {
  const startSource = functionSource('startReportFromSaved', 'loadLatest')
  assert.match(startSource, /searchResultLinks\.value = getSuccessfulSearchResults\(savedReport\)/)
  assert.match(startSource, /void loadRenderedReport\(requestVersion, savedReport\.id \|\| null\)/)
  assert.match(component, /replaceEvidenceWithSearchResults\(container\)[\s\S]*container\.querySelectorAll\('\.report-chart'\)/)
})
