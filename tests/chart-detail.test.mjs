import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { CHART_REGISTRY } from '../src/state/dashboardLayout.js'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const detailPage = fs.readFileSync(path.join(root, 'src/components/ChartDetailPage.vue'), 'utf8')

test('every chart detail has a concise explanation, calculation and source guide', () => {
  assert.ok(CHART_REGISTRY.length > 0)
  for (const chart of CHART_REGISTRY) {
    assert.match(chart.description, /\S+/, `${chart.id} needs a description`)
    assert.match(chart.calculation, /\S+/, `${chart.id} needs a calculation`)
    assert.ok(Array.isArray(chart.sourceGuide) && chart.sourceGuide.length > 0, `${chart.id} needs source links`)
    chart.sourceGuide.forEach(source => {
      assert.match(source.label, /\S+/, `${chart.id} source label`)
      assert.match(source.url, /^https?:\/\//, `${chart.id} source URL`)
      assert.match(source.role, /\S+/, `${chart.id} source role`)
    })
  }
})

test('chart detail renders provenance and no longer requests anomaly driver evidence', () => {
  assert.match(detailPage, />图表说明</)
  assert.match(detailPage, />计算方法</)
  assert.match(detailPage, />数据来源</)
  assert.doesNotMatch(detailPage, /异常窗口候选驱动|EVIDENCE TIMELINE|fetchEventInsights|insightWindows/)
})
