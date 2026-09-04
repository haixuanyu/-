import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const mapChart = readFileSync(new URL('../src/components/MapChart.vue', import.meta.url), 'utf8')

test('map hover popup stays anchored near the pointer and flips at viewport edges', () => {
  assert.match(mapChart, /const HOVER_POPUP_GAP = 8/)
  assert.match(mapChart, /const rightLeft = pointerX \+ HOVER_POPUP_GAP/)
  assert.match(mapChart, /const leftLeft = pointerX - popupWidth - HOVER_POPUP_GAP/)
  assert.match(mapChart, /const centeredTop = pointerY - popupHeight \/ 2/)
  assert.match(mapChart, /const left = rightFits \? rightLeft : leftLeft/)
  assert.match(mapChart, /const top = Math\.max\(usableTop, Math\.min\(centeredTop, viewportBottom\)\)/)
})
