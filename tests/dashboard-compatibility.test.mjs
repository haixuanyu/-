import test from 'node:test'
import assert from 'node:assert/strict'
import { resolveHomepageLayout } from '../src/state/dashboardCompatibility.js'

const overview = {
  selectedCharts: ['C01', 'C02', 'C04', 'C06', 'C11', 'C12'],
  slots: {
    leftTop: 'C01',
    leftMiddle: 'C04',
    leftBottom: 'C11',
    rightTop: 'C02',
    rightMiddle: 'C06',
    rightBottom: 'C12',
  },
}

test('homepage resolves six unique chart ids for all five standard commodities', () => {
  for (const commodity of ['crude_oil', 'soybean', 'corn', 'iron_ore', 'natural_gas']) {
    const result = resolveHomepageLayout(overview, { commodity })
    assert.equal(result.chartIds.length, 6)
    assert.equal(new Set(result.chartIds).size, 6)
  }
})

test('iron ore keeps USGS-backed supply/risk charts without mutating the saved layout', () => {
  const saved = JSON.parse(JSON.stringify(overview))
  const result = resolveHomepageLayout(overview, { commodity: 'iron_ore' })
  assert.equal(result.slots.leftBottom.chartId, 'C11')
  assert.equal(result.slots.rightMiddle.chartId, 'C06')
  assert.equal(result.slots.leftBottom.replacementFrom, null)
  assert.deepEqual(overview, saved)
})

test('iron ore still falls back when a live catalog reports incomplete balance data', () => {
  const result = resolveHomepageLayout(overview, {
    commodity: 'iron_ore',
    catalogOptions: [{ value: 'iron_ore', availableMetrics: ['price', 'imports', 'exports', 'trade_flow'] }],
  })
  assert.equal(result.slots.leftBottom.chartId, 'C14')
  assert.equal(result.slots.leftBottom.replacementFrom, 'C11')
})

test('C16 is direct for crops and replaced for energy/metal products', () => {
  const decision = {
    slots: { leftTop: 'C14', leftMiddle: 'C16', leftBottom: 'C18', rightTop: 'C15', rightMiddle: 'C17', rightBottom: 'C11' },
  }
  assert.equal(resolveHomepageLayout(decision, { commodity: 'corn' }).slots.leftMiddle.chartId, 'C16')
  const crude = resolveHomepageLayout(decision, { commodity: 'crude_oil' }).slots.leftMiddle
  assert.equal(crude.chartId, 'C15')
  assert.equal(crude.replacementFrom, 'C16')
})
