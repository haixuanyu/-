import cloud from 'd3-cloud'

const DEFAULT_SIZE = 280
const DEFAULT_MIN_FONT_SIZE = 12
const DEFAULT_MAX_FONT_SIZE = 36

function termWeight(term, minCount, maxCount) {
  const count = Math.max(0, Number(term?.count) || 0)
  if (maxCount <= minCount) return 0.5
  return Math.min(1, Math.max(0, (Math.log1p(count) - Math.log1p(minCount)) / (Math.log1p(maxCount) - Math.log1p(minCount))))
}

function hashSeed(value) {
  let seed = 2166136261
  for (const character of String(value || '')) {
    seed ^= character.codePointAt(0)
    seed = Math.imul(seed, 16777619)
  }
  return seed >>> 0
}

function createDeterministicRandom(terms) {
  let seed = hashSeed(terms.map(term => term?.text).join('\u0001')) || 1
  let calls = 0
  return () => {
    // d3-cloud samples the initial x and y coordinates separately. Keep both
    // samples for the first (largest) word at the centre, then use a seeded
    // sequence for stable variation in the remaining words.
    if (calls++ < 2) return 0.5
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0
    return seed / 4294967296
  }
}

function fallbackFontSize(weight, minFontSize, maxFontSize) {
  return minFontSize + weight * (maxFontSize - minFontSize)
}

function estimateTextWidth(text, fontSize) {
  const units = [...String(text || '')].reduce((total, character) => {
    if (/[㐀-䶿一-鿿豈-﫿]/.test(character)) return total + 1
    if (/[A-Za-z0-9]/.test(character)) return total + 0.56
    return total + 0.42
  }, 0)
  return Math.max(22, units * fontSize * 1.02 + 10)
}

function resolveSizeScale(rows, minCount, maxCount, size, padding, minFontSize, maxFontSize) {
  if (rows.length < 2 || maxCount <= minCount) return 1
  const estimatedArea = rows.reduce((total, term) => {
    const weight = termWeight(term, minCount, maxCount)
    const fontSize = fallbackFontSize(weight, minFontSize, maxFontSize)
    return total + estimateTextWidth(term.text, fontSize) * (fontSize * 1.28 + padding * 2)
  }, 0)
  const availableArea = Math.max(1, size - padding * 2) ** 2
  // Keep the high/low frequency ordering while shrinking a busy result as a
  // group. The 0.66 floor preserves a clearly readable hierarchy and leaves
  // enough room for d3-cloud to pack the long tail inside the square.
  return Math.max(0.66, Math.min(1, Math.sqrt((availableArea * 0.82) / Math.max(1, estimatedArea))))
}

function overflowPosition(index, size) {
  const columns = Math.max(3, Math.floor(size / 64))
  const column = index % columns
  const row = Math.floor(index / columns)
  return {
    left: ((column + 0.5) / columns) * 100,
    top: ((size + 12 + row * 28) / size) * 100,
  }
}

/**
 * Use Jason Davies' d3-cloud sprite/collision layout while keeping the
 * existing Vue HTML buttons for keyboard access and precise filtering.
 *
 * The returned promise resolves with every input term. d3-cloud can omit a
 * term when a very large word cannot fit; those terms are appended below the
 * square's first viewport so the popover remains scrollable and complete.
 */
export function layoutNewsWordCloud(terms, {
  size = DEFAULT_SIZE,
  minFontSize = DEFAULT_MIN_FONT_SIZE,
  maxFontSize = DEFAULT_MAX_FONT_SIZE,
  // The HTML buttons add a little line-height/padding around the canvas
  // glyphs. Keep a safety buffer so the DOM rendering preserves d3-cloud's
  // collision guarantee even when a platform substitutes a nearby font.
  padding = 8,
} = {}) {
  const rows = Array.isArray(terms) ? terms.filter(term => term && term.text) : []
  if (!rows.length || typeof document === 'undefined') return Promise.resolve([])

  const counts = rows.map(term => Math.max(0, Number(term.count) || 0))
  const minCount = counts.length ? Math.min(...counts) : 0
  const maxCount = counts.length ? Math.max(...counts) : 0
  const sizeScale = resolveSizeScale(rows, minCount, maxCount, size, padding, minFontSize, maxFontSize)
  const prepared = rows.map((term, index) => {
    const weight = termWeight(term, minCount, maxCount)
    const desktopSize = minFontSize + (fallbackFontSize(weight, minFontSize, maxFontSize) - minFontSize) * sizeScale
    return {
      ...term,
      __index: index,
      __weight: weight,
      // d3-cloud rasterises an integer sprite internally, but keep the
      // normalized float for the HTML font so distinct frequencies remain
      // strictly ordered even when they land in the same sprite bucket.
      __desktopSize: desktopSize,
      __mobileSize: 11 + weight * 19 * sizeScale,
      size: Math.max(1, Math.round(desktopSize)),
    }
  })

  return new Promise(resolve => {
    let finished = false
    const finish = placedWords => {
      if (finished) return
      finished = true
      const placedByIndex = new Map((Array.isArray(placedWords) ? placedWords : [])
        .filter(word => Number.isInteger(word?.__index))
        .map(word => [word.__index, word]))
      const placedByText = new Map((Array.isArray(placedWords) ? placedWords : []).map(word => [String(word.text), word]))
      const missing = []
      const result = rows.map((term, index) => {
        const weight = prepared[index].__weight
        // Prefer the original index so duplicate labels never collapse into
        // one DOM button; the text map keeps compatibility with custom cloud
        // adapters that omit our private index marker.
        const word = placedByIndex.get(index) || placedByText.get(String(term.text))
        if (!word) {
          missing.push(index)
          const position = overflowPosition(missing.length - 1, size)
          return {
            ...term,
            weight,
            desktopSize: prepared[index].__desktopSize,
            mobileSize: prepared[index].__mobileSize,
            ...position,
          }
        }
        return {
          ...term,
          weight,
          desktopSize: prepared[index].__desktopSize,
          mobileSize: prepared[index].__mobileSize,
          left: ((size / 2 + Number(word.x || 0)) / size) * 100,
          top: ((size / 2 + Number(word.y || 0)) / size) * 100,
        }
      })
      resolve(result)
    }

    try {
      const layout = cloud()
        .size([size, size])
        .words(prepared)
        .font('Microsoft YaHei')
        .fontWeight(word => Math.round(420 + word.__weight * 260))
        .fontSize(word => word.size)
        .rotate(() => 0)
        .padding(padding)
        .random(createDeterministicRandom(rows))
        .timeInterval(16)
        .on('end', finish)
      layout.start()
    } catch {
      // Canvas is unavailable in a few embedded/SSR contexts. The caller
      // keeps its collision-safe local layout in that case.
      resolve([])
    }
  })
}

export default layoutNewsWordCloud
