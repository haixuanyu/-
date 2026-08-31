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

test('opening Data Briefing resets to an idle source chooser without loading a report', () => {
  assert.match(component, /进入页面不会发起请求/)
  assert.match(component, /watch\(\(\) => props\.active, \(\) => resetWorkspace\(\), \{ immediate: true \}\)/)
  assert.doesNotMatch(component, /watch\(\(\) => props\.active[\s\S]{0,120}loadLatest/)
  assert.doesNotMatch(component, /@change="loadLatest"/)
  assert.match(component, /const activeSource = ref\(''\)/)
})

test('each source is available from the tab strip and generation is tucked into More', () => {
  assert.match(component, /class="source-tabs" role="tablist"/)
  assert.match(component, /class="briefing-command-group"/)
  assert.match(component, />最新<\/button>/)
  assert.match(component, />历史<\/button>/)
  assert.match(component, /v-for="source in REPORT_SOURCES"/)
  assert.match(component, /@click="selectSource\(source\.id\)"/)
  assert.match(component, /@keydown="handleSourceTabKeydown\(\$event, source\.id\)"/)
  assert.match(component, /@click="loadLatestFor\(source\.id\)"/)
  assert.doesNotMatch(component, /source-overview-history/)
  assert.match(component, /@click="loadHistoryFor\(activeSource\)"/)
  assert.match(component, /@click="generateFromMenu"/)
  assert.match(component, /generateReportStream\(sourceId, \{/)
  assert.match(component, /onEvent: async \(\{ event, data \}\)/)
  assert.match(component, /v-if="streamingHtml"[^>]+aria-label="AI 实时输出"/)
  assert.match(component, /streamedMarkdown \+= text/)
  assert.match(component, /renderStreamingMarkdown\(streamedMarkdown, version\)/)
  assert.match(component, /aria-label="历史简报"/)
  assert.match(component, /@click="openHistoricalReport\(entry\)"/)
})

test('history drawer paginates independently and never clears the published report', () => {
  const historySource = functionSource('loadHistoryFor', 'loadMoreHistory')
  const moreSource = functionSource('loadMoreHistory', 'openHistoricalReport')
  assert.match(component, /let historyRequestVersion = 0/)
  assert.match(component, /let historyController = null/)
  assert.match(component, /limit: 12/)
  assert.match(historySource, /historyController = new AbortController\(\)/)
  assert.doesNotMatch(historySource, /stopSession\(/)
  assert.match(moreSource, /offset: historyEntries\.value\.length/)
  assert.match(moreSource, /new Set\(historyEntries\.value\.map\(\(entry\) => String\(entry\.id\)\)\)/)
  assert.match(component, /historyEntries\.value = \[\.\.\.historyEntries\.value, \.\.\.payload\.items\.filter/)
  assert.match(component, /function closeHistoryDrawer\(\{ restoreFocus = true \} = \{\}\)/)
  assert.match(component, /historyCloseRef\.value\?\.focus\(\)/)
  assert.match(component, /historyTriggerRef\.value\?\.focus\(\)/)
})

test('the reader streams a safe preview without legacy auto-scroll controls', () => {
  assert.doesNotMatch(component, /autoScroll|scrollToBottom|handleUserScroll|resumeAutoScroll|to-bottom-btn|typingComplete|typingReportId|startTypingFromReport/)
  assert.match(component, /function renderStreamingMarkdown\(markdown, version\)/)
  assert.match(component, /function renderStreamingPlaceholder\(\)/)
  assert.match(component, /renderMarkdown\(content\)/)
  assert.match(component, /function scrollToTop\(\)/)
  assert.match(component, /scrollToTop\(\)/)
})

test('menu, drawer and outside interactions have keyboard-safe close paths', () => {
  assert.match(component, /document\.addEventListener\('keydown', handleGlobalKeydown\)/)
  assert.match(component, /document\.addEventListener\('pointerdown', handleDocumentPointerdown\)/)
  assert.match(component, /event\.key !== 'Escape'/)
  assert.match(component, /closeMoreMenu\(\)/)
  assert.match(component, /closeHistoryDrawer\(\)/)
  assert.match(component, /class="history-scrim"[^>]+@click="closeHistoryDrawer"/)
  assert.match(component, /role="menuitem"[^>]+:disabled="busy \|\| !activeSource"/)
  assert.match(component, /function handleMoreMenuKeydown\(event\)/)
})

test('generation keeps the published report until the new version is explicitly opened', () => {
  const generationSource = functionSource('generateFor', 'loadLatestFor')
  assert.match(component, /const pendingReport = ref\(null\)/)
  assert.match(component, /@click="showPendingReport"/)
  assert.match(component, /新版简报 #\{\{ pendingReport\.reportId \}\} 已生成/)
  assert.match(generationSource, /const hadCurrentReport =/)
  assert.match(generationSource, /pendingReport\.value = nextReport/)
  assert.match(generationSource, /getHistoricalReportMarkdown\(sourceId, reportId\)/)
})

test('historical selection renders the exact ID without the latest typewriter path', () => {
  const historicalSource = functionSource('openHistoricalReport', 'resetWorkspace')
  assert.match(historicalSource, /getHistoricalReportHtml\(activeSource\.value, entry\.id\)/)
  assert.match(historicalSource, /mountRenderedHtml\(html, version\)/)
  assert.doesNotMatch(historicalSource, /getLatestReport|getLatestReportHtml|startTypingFromReport/)
})
