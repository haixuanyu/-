function canonicalNewsUrl(value) {
  try {
    const url = new URL(String(value || ''))
    if (!['http:', 'https:'].includes(url.protocol)) return ''
    url.hash = ''
    ;[...url.searchParams.keys()].forEach(key => {
      if (key.toLowerCase().startsWith('utm_') || ['fbclid', 'gclid', 'ref', 'ref_src'].includes(key.toLowerCase())) url.searchParams.delete(key)
    })
    return url.toString().replace(/\/$/, '')
  } catch {
    return ''
  }
}

export function flattenNewsItems(items) {
  const result = []
  const seenIds = new Set()
  const seenUrls = new Set()
  for (const cluster of Array.isArray(items) ? items : []) {
    const members = Array.isArray(cluster?.members) && cluster.members.length ? cluster.members : [cluster]
    for (const member of members) {
      const url = member?.url || member?.sourceUrl || ''
      const id = String(member?.id || '')
      const canonicalUrl = canonicalNewsUrl(url)
      const fallback = `${member?.title || ''}|${member?.publishedAt || ''}`
      if ((id && seenIds.has(id)) || (canonicalUrl && seenUrls.has(canonicalUrl)) || (!id && !canonicalUrl && seenIds.has(fallback))) continue
      if (id) seenIds.add(id)
      if (canonicalUrl) seenUrls.add(canonicalUrl)
      if (!id && !canonicalUrl) seenIds.add(fallback)
      result.push({
        ...cluster,
        ...member,
        aggregateId: String(cluster?.id || cluster?.url || cluster?.sourceUrl || member?.id || member?.url || ''),
        articleCount: 1,
        clusterSize: 1,
        clusterReason: undefined,
        members: undefined,
        articles: undefined,
        media: Array.isArray(member?.media) ? member.media : Array.isArray(cluster?.media) ? cluster.media : [],
        lon: member?.lon ?? member?.longitude ?? cluster?.lon ?? cluster?.longitude,
        lat: member?.lat ?? member?.latitude ?? cluster?.lat ?? cluster?.latitude,
        riskLevel: member?.riskLevel || cluster?.riskLevel,
        eventType: member?.eventType || cluster?.eventType,
        tags: member?.tags || cluster?.tags || [],
      })
    }
  }
  return result.sort((left, right) => String(right.publishedAt || '').localeCompare(String(left.publishedAt || '')))
}

export function mediaFor(item, kind) {
  return (Array.isArray(item?.media) ? item.media : []).find(media => media?.kind === kind) || null
}

export function newsCardType(item) {
  if (mediaFor(item, 'video')) return 'video'
  if (mediaFor(item, 'image')) return 'image'
  return 'text'
}

export function trustedVideoEmbed(media) {
  const provider = String(media?.provider || '')
  const videoId = String(media?.videoId || '')
  if (provider === 'youtube' && /^[A-Za-z0-9_-]{6,20}$/.test(videoId)) {
    return `https://www.youtube-nocookie.com/embed/${videoId}?autoplay=0&rel=0`
  }
  if (provider === 'bilibili' && /^(?:BV[A-Za-z0-9]{10}|av\d+)$/i.test(videoId)) {
    const parameter = /^BV/i.test(videoId) ? `bvid=${encodeURIComponent(videoId)}` : `aid=${encodeURIComponent(videoId.slice(2))}`
    return `https://player.bilibili.com/player.html?${parameter}&autoplay=0`
  }
  return ''
}

export function safeMediaUrl(value, { requireHttps = true } = {}) {
  try {
    const url = new URL(String(value || ''))
    if (requireHttps ? url.protocol !== 'https:' : !['http:', 'https:'].includes(url.protocol)) return ''
    if (url.username || url.password || url.port || ['localhost', 'testserver', 'testclient'].includes(url.hostname)) return ''
    if (/^(?:127\.|10\.|192\.168\.|169\.254\.|172\.(?:1[6-9]|2\d|3[01])\.)/.test(url.hostname)) return ''
    return url.toString()
  } catch {
    return ''
  }
}
