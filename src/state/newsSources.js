import { computed, ref } from 'vue'

export const NEWS_SOURCE_CONFIG_VERSION = 5
export const NEWS_SOURCE_STORAGE_KEY = 'material-insight-news-sources:v5'
export const LEGACY_NEWS_SOURCE_STORAGE_KEYS = Object.freeze([
  'material-insight-news-sources:v4',
  'material-insight-news-sources:v3',
  'material-insight-news-sources:v2',
  'material-insight-news-sources:v1',
])
export const NEWS_DAYS_OPTIONS = Object.freeze([
  { value: 2, label: '近 2 天' },
])

export const NEWS_SOURCE_CATEGORY_LABELS = Object.freeze({
  official: '官方机构',
  media: '财经媒体',
  industry: '行业机构',
  custom: '自定义来源',
})

const RETIRED_NEWS_DOMAINS = new Set([
  'mohrss.gov.cn', 'sastind.gov.cn',
  'ithome.com', 'solidot.org', 'oschina.net', 'sspai.com',
  'expreview.com', 'geekpark.net', 'ifanr.com', 'tmtpost.com',
  'arstechnica.com', 'cointelegraph.com', 'hackaday.com',
  'phys.org', 'sciencedaily.com', 'techcrunch.com',
  'mining.com', 'oilprice.com',
])

export const DEFAULT_NEWS_PROVIDER_CATALOG = Object.freeze([
  { id: 'china_rss', name: '中国境内直连 RSS', label: '免代理中文资讯', kind: 'free', capabilities: ['news', 'rss', 'direct'], requiresApiKey: false, defaultEnabled: true, description: '直连国家统计局和中国新闻网公开 RSS，仅保留官方统计与主流综合资讯。' },
  { id: 'global_rss', name: '国外直连 RSS', label: '国际聚合资讯', kind: 'free', capabilities: ['news', 'rss', 'direct', 'international'], requiresApiKey: false, defaultEnabled: true, description: '直连精选国际媒体、国际组织、央行、能源与公共安全机构 RSS，聚焦供应链外部风险与宏观环境。' },
  { id: 'bing_news', name: 'Bing News RSS', label: '新闻聚合检索', kind: 'free', capabilities: ['news', 'rss'], requiresApiKey: false, defaultEnabled: false, description: '可选的新闻聚合检索，获取带发布时间和原始来源链接的公开资讯。' },
  { id: 'rss', name: 'RSS / Atom', label: '网站订阅源', kind: 'free', capabilities: ['rss', 'atom'], requiresApiKey: false, defaultEnabled: false, description: '读取用户添加的公开 RSS 或 Atom 订阅。' },
  { id: 'tavily', name: 'Tavily', label: '智能资讯检索', kind: 'paid', capabilities: ['news_search'], requiresApiKey: true, defaultEnabled: false, description: '需要用户自行填写 Tavily API 密钥。' },
  { id: 'gnews', name: 'GNews', label: '新闻 API', kind: 'paid', capabilities: ['news_search'], requiresApiKey: true, defaultEnabled: false, description: '需要用户自行填写 GNews API 密钥。' },
].map(item => Object.freeze(item)))

export const DEFAULT_NEWS_SOURCE_CATALOG = Object.freeze([
  ['gov-cn', '中国政府网', 'gov.cn', 'official'],
  ['chinanews', '中国新闻网', 'chinanews.com.cn', 'media'],
  ['customs-gov-cn', '海关总署', 'customs.gov.cn', 'official'],
  ['mofcom-gov-cn', '商务部', 'mofcom.gov.cn', 'official'],
  ['stats-gov-cn', '国家统计局', 'stats.gov.cn', 'official'],
  ['ndrc-gov-cn', '国家发展改革委', 'ndrc.gov.cn', 'official'],
  ['nea-gov-cn', '国家能源局', 'nea.gov.cn', 'official'],
  ['cma-gov-cn', '中国气象局', 'cma.gov.cn', 'official'],
  ['mnr-gov-cn', '自然资源部', 'mnr.gov.cn', 'official'],
  ['china-daily', 'China Daily', 'chinadaily.com.cn', 'media'],
  ['france24', '法国24', 'france24.com', 'media'],
  ['aljazeera', '半岛电视台', 'aljazeera.com', 'media'],
  ['npr', 'NPR', 'npr.org', 'media'],
  ['bbc', 'BBC News', 'bbc.com', 'media'],
  ['bbc-uk', 'BBC News UK', 'bbc.co.uk', 'media'],
  ['guardian', 'The Guardian', 'theguardian.com', 'media'],
  ['dw', 'Deutsche Welle', 'dw.com', 'media'],
  ['skynews', 'Sky News', 'sky.com', 'media'],
  ['un-news', '联合国新闻', 'un.org', 'official'],
  ['anadolu', '安纳多卢通讯社', 'aa.com.tr', 'media'],
  ['iaea', '国际原子能机构', 'iaea.org', 'official'],
  ['nasa', 'NASA', 'nasa.gov', 'official'],
  ['tass', '塔斯社', 'tass.com', 'media'],
  ['abc-news', 'ABC News', 'abcnews.go.com', 'media'],
  ['cisa', 'CISA', 'cisa.gov', 'official'],
  ['ecb', '欧洲央行', 'ecb.europa.eu', 'official'],
  ['eia', '美国能源信息署', 'eia.gov', 'official'],
  ['federal-reserve', '美联储', 'federalreserve.gov', 'official'],
  ['marketwatch', 'MarketWatch', 'marketwatch.com', 'media'],
  ['sec', '美国证监会', 'sec.gov', 'official'],
  ['who', '世界卫生组织', 'who.int', 'official'],
  ['xinhuanet', '新华网', 'xinhuanet.com', 'media'],
  ['people', '人民网', 'people.com.cn', 'media'],
  ['reuters', 'Reuters', 'reuters.com', 'media'],
  ['cnbc', 'CNBC', 'cnbc.com', 'media'],
  ['ft', 'Financial Times', 'ft.com', 'media'],
  ['bloomberg', 'Bloomberg', 'bloomberg.com', 'media'],
  ['caixin', '财新', 'caixin.com', 'media'],
  ['yicai', '第一财经', 'yicai.com', 'media'],
  ['cls', '财联社', 'cls.cn', 'media'],
  ['spglobal', 'S&P Global', 'spglobal.com', 'industry'],
  ['argusmedia', 'Argus Media', 'argusmedia.com', 'industry'],
  ['opec', 'OPEC', 'opec.org', 'industry'],
  ['fao', 'FAO', 'fao.org', 'industry'],
  ['iea', 'IEA', 'iea.org', 'industry'],
  ['worldbank', '世界银行', 'worldbank.org', 'industry'],
  ['imf', 'IMF', 'imf.org', 'industry'],
].map(([id, name, domain, category]) => Object.freeze({
  id,
  name,
  domain,
  category,
  categoryLabel: NEWS_SOURCE_CATEGORY_LABELS[category],
  defaultEnabled: true,
})))

const sourceState = ref([])
const sourceCatalogState = ref([...DEFAULT_NEWS_SOURCE_CATALOG])
const providerState = ref([])
const providerCatalogState = ref([...DEFAULT_NEWS_PROVIDER_CATALOG])
const rssFeedState = ref([])
const NEWS_WINDOW_DAYS = 2
const newsDaysState = ref(NEWS_WINDOW_DAYS)
const paidTriggerState = ref(15)
const hydratedState = ref(false)

function normalizeDomain(value) {
  let text = String(value || '').trim().toLowerCase()
  if (!text) return ''
  try {
    if (text.includes('://')) {
      const parsed = new URL(text)
      if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.port) return ''
      if (parsed.pathname !== '/' || parsed.search || parsed.hash) return ''
      text = parsed.hostname
    } else {
      text = text.replace(/^\/\//, '')
      if (text.includes('/') || text.includes('?') || text.includes('#') || text.includes(':')) return ''
    }
  } catch {
    return ''
  }
  text = text.replace(/^www\./, '').replace(/\.$/, '')
  if (!text || ['localhost', 'testserver', 'testclient'].includes(text)) return ''
  if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(text) || text.includes('[')) return ''
  if (!/^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(text)) return ''
  return text
}

function normalizeFeedUrl(value) {
  const text = String(value || '').trim()
  if (!text) return ''
  try {
    const parsed = new URL(text)
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.port) return ''
    if (!parsed.hostname || ['localhost', 'testserver', 'testclient'].includes(parsed.hostname)) return ''
    if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(parsed.hostname) || parsed.hostname.includes(':')) return ''
    if (!/^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/i.test(parsed.hostname)) return ''
    parsed.hash = ''
    return parsed.toString()
  } catch {
    return ''
  }
}

function normalizeVideoFeedUrl(value, platform = 'rss') {
  const normalized = normalizeFeedUrl(value)
  if (!normalized) return ''
  if (platform !== 'youtube') return normalized
  const parsed = new URL(normalized)
  const channelMatch = parsed.pathname.match(/^\/channel\/(UC[A-Za-z0-9_-]{20,30})\/?$/)
  const feedChannel = parsed.hostname.endsWith('youtube.com') && parsed.pathname === '/feeds/videos.xml'
    ? parsed.searchParams.get('channel_id')
    : ''
  const channelId = channelMatch?.[1] || feedChannel
  if (!channelId || !/^UC[A-Za-z0-9_-]{20,30}$/.test(channelId)) return ''
  return `https://www.youtube.com/feeds/videos.xml?channel_id=${channelId}`
}

function normalizeList(values, max = 12) {
  if (!Array.isArray(values)) return []
  const result = []
  const seen = new Set()
  for (const value of values) {
    const text = String(value || '').replace(/\s+/g, ' ').trim().slice(0, 80)
    const key = text.toLocaleLowerCase()
    if (!text || seen.has(key)) continue
    seen.add(key)
    result.push(text)
    if (result.length >= max) break
  }
  return result
}

function sourceDefinition(value) {
  const domain = normalizeDomain(value?.domain)
  if (!domain) return null
  return {
    id: String(value.id || `custom-${domain.replace(/[^a-z0-9]+/g, '-')}`),
    name: String(value.name || domain).trim().slice(0, 80) || domain,
    domain,
    category: NEWS_SOURCE_CATEGORY_LABELS[value.category] ? value.category : 'custom',
    categoryLabel: NEWS_SOURCE_CATEGORY_LABELS[value.category] || NEWS_SOURCE_CATEGORY_LABELS.custom,
    defaultEnabled: value.defaultEnabled !== false,
  }
}

function normalizeSource(value, fallback = {}) {
  const definition = sourceDefinition({ ...fallback, ...value })
  if (!definition) return null
  return {
    ...definition,
    enabled: value?.enabled !== false,
    keywords: normalizeList(value?.keywords),
    commodities: normalizeList(value?.commodities, 8),
    custom: Boolean(value?.custom || definition.category === 'custom'),
  }
}

export const DEFAULT_VIDEO_FEED_CATALOG = Object.freeze([])

function defaultSources(catalog = sourceCatalogState.value) {
  return catalog.map((source, order) => ({
    ...source,
    enabled: source.defaultEnabled !== false,
    keywords: [],
    commodities: [],
    custom: false,
    order,
  }))
}

function normalizeProviders(rawProviders, catalog = providerCatalogState.value) {
  const byId = new Map(catalog.map(provider => [provider.id, provider]))
  const seen = new Set()
  const normalized = []
  for (const raw of Array.isArray(rawProviders) ? rawProviders : []) {
    const id = String(raw?.id || '').trim().toLowerCase()
    const fallback = byId.get(id)
    if (!fallback || seen.has(id)) continue
    seen.add(id)
    normalized.push({
      ...fallback,
      ...raw,
      id,
      enabled: raw?.enabled !== false,
      order: normalized.length,
    })
  }
  for (const provider of catalog) {
    if (seen.has(provider.id)) continue
    normalized.push({
      ...provider,
      enabled: provider.defaultEnabled === true,
      order: normalized.length,
    })
  }
  return normalized
}

function defaultProviders(catalog = providerCatalogState.value) {
  return catalog.map((provider, order) => ({
    ...provider,
    enabled: provider.defaultEnabled === true,
    order,
  }))
}

function normalizeFeeds(rawFeeds) {
  if (!Array.isArray(rawFeeds)) return []
  const result = []
  const seen = new Set()
  for (const raw of rawFeeds) {
    const sourceType = raw?.sourceType === 'video-feed' ? 'video-feed' : 'rss'
    const platform = sourceType === 'video-feed' && raw?.platform === 'youtube' ? 'youtube' : 'rss'
    const url = normalizeVideoFeedUrl(raw?.url, platform)
    if (!url || seen.has(url)) continue
    if (RETIRED_NEWS_DOMAINS.has(normalizeDomain(new URL(url).hostname))) continue
    seen.add(url)
    const id = String(raw?.id || `rss-${url.replace(/^https?:\/\//, '').replace(/[^a-z0-9]+/gi, '-')}`).slice(0, 120)
    result.push({
      id,
      url,
      name: String(raw?.name || new URL(url).hostname).trim().slice(0, 80),
      keywords: normalizeList(raw?.keywords),
      commodities: normalizeList(raw?.commodities, 8),
      enabled: raw?.enabled !== false,
      sourceType,
      platform,
      mediaCapabilities: normalizeList(raw?.mediaCapabilities).filter(item => ['text', 'image', 'video'].includes(item)),
      preset: Boolean(raw?.preset),
      order: result.length,
    })
    if (!result[result.length - 1].mediaCapabilities.length) {
      result[result.length - 1].mediaCapabilities = sourceType === 'video-feed' ? ['text', 'image', 'video'] : ['text', 'image']
    }
    if (result.length >= 20) break
  }
  return result
}

function mergeDefaultFeeds(rawFeeds) {
  const normalized = normalizeFeeds(rawFeeds)
  const urls = new Set(normalized.map(feed => feed.url))
  return normalizeFeeds([...normalized, ...DEFAULT_VIDEO_FEED_CATALOG.filter(feed => !urls.has(feed.url))])
}

function normalizeSources(raw, catalog = sourceCatalogState.value) {
  const validRaw = raw && typeof raw === 'object' && [1, 2, 3, 4, NEWS_SOURCE_CONFIG_VERSION].includes(raw.version)
  const rawSources = validRaw && Array.isArray(raw.sources) ? raw.sources : []
  const byDomain = new Map(catalog.map(source => [source.domain, source]))
  const normalized = []
  const seen = new Set()
  for (const rawSource of rawSources) {
    const domain = normalizeDomain(rawSource?.domain)
    if (!domain || seen.has(domain) || RETIRED_NEWS_DOMAINS.has(domain)) continue
    const fallback = byDomain.get(domain) || {
      id: rawSource?.id,
      name: rawSource?.name,
      domain,
      category: 'custom',
    }
    const source = normalizeSource(rawSource, fallback)
    if (!source) continue
    source.custom = !byDomain.has(domain) || source.custom
    source.order = normalized.length
    seen.add(domain)
    normalized.push(source)
  }
  for (const source of catalog) {
    if (seen.has(source.domain)) continue
    normalized.push({
      ...source,
      enabled: source.defaultEnabled !== false,
      keywords: [],
      commodities: [],
      custom: false,
      order: normalized.length,
    })
  }
  return normalized.length ? normalized : defaultSources(catalog)
}

export function normalizeNewsSourceConfig(raw, catalog = sourceCatalogState.value) {
  return normalizeSources(raw, catalog)
}

function readStoredConfig() {
  if (typeof window === 'undefined') return null
  for (const key of [NEWS_SOURCE_STORAGE_KEY, ...LEGACY_NEWS_SOURCE_STORAGE_KEYS]) {
    try {
      const raw = window.localStorage.getItem(key)
      if (raw) return JSON.parse(raw)
    } catch {
      // The next key is attempted, then defaults repair the configuration.
    }
  }
  return null
}

function persistConfig() {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(NEWS_SOURCE_STORAGE_KEY, JSON.stringify({
      version: NEWS_SOURCE_CONFIG_VERSION,
      newsDays: newsDaysState.value,
      paidTrigger: paidTriggerState.value,
      sources: sourceState.value,
      // Provider runtime metadata comes from the service catalog. Keep only
      // browser-owned preferences locally; this also makes it impossible for
      // a stale status response to become persisted configuration.
      providers: providerState.value.map(({ id, enabled, order }) => ({ id, enabled, order })),
      rssFeeds: rssFeedState.value,
    }))
  } catch {
    // Private browsing or storage quotas should not break the map.
  }
}

function ensureHydrated() {
  if (hydratedState.value) return
  const stored = readStoredConfig()
  const storedDays = Number(stored?.newsDays)
  const storedTrigger = Number(stored?.paidTrigger)
  newsDaysState.value = NEWS_DAYS_OPTIONS.some(option => option.value === storedDays) ? storedDays : NEWS_WINDOW_DAYS
  paidTriggerState.value = Number.isFinite(storedTrigger) ? Math.max(1, Math.min(30, storedTrigger)) : 15
  sourceState.value = normalizeSources(stored)
  providerState.value = normalizeProviders(stored?.providers)
  if (Number(stored?.version || 0) < NEWS_SOURCE_CONFIG_VERSION) {
    providerState.value = providerState.value.map(provider => (
      provider.id === 'bing_news' ? { ...provider, enabled: false } : provider
    ))
  }
  rssFeedState.value = mergeDefaultFeeds(stored?.rssFeeds)
  hydratedState.value = true
  persistConfig()
}

function commitSources(nextSources) {
  sourceState.value = nextSources.map((source, order) => ({ ...source, order }))
  persistConfig()
}

function commitProviders(nextProviders) {
  providerState.value = nextProviders.map((provider, order) => ({ ...provider, order }))
  persistConfig()
}

function commitFeeds(nextFeeds) {
  rssFeedState.value = normalizeFeeds(nextFeeds)
  persistConfig()
}

export function useNewsSources() {
  ensureHydrated()

  const sourceGroups = computed(() => {
    const groups = ['official', 'media', 'industry', 'custom']
    return groups
      .map(id => ({
        id,
        label: NEWS_SOURCE_CATEGORY_LABELS[id],
        sources: sourceState.value.filter(source => source.category === id),
      }))
      .filter(group => group.sources.length)
  })
  const providerGroups = computed(() => [
    { id: 'free', label: '免费来源', providers: providerState.value.filter(provider => provider.kind === 'free') },
    { id: 'paid', label: '付费来源', providers: providerState.value.filter(provider => provider.kind === 'paid') },
  ].filter(group => group.providers.length))
  const enabledDomains = computed(() => sourceState.value.filter(source => source.enabled).map(source => source.domain))
  const enabledKeywords = computed(() => {
    const values = sourceState.value
      .filter(source => source.enabled)
      .flatMap(source => [...source.keywords, ...source.commodities])
    return normalizeList(values)
  })
  const enabledProviderIds = computed(() => providerState.value.filter(provider => provider.enabled).map(provider => provider.id))
  const enabledFeeds = computed(() => rssFeedState.value.filter(feed => feed.enabled))
  const configSignature = computed(() => JSON.stringify({
    days: newsDaysState.value,
    paidTrigger: paidTriggerState.value,
    sources: sourceState.value,
    providers: providerState.value.map(({ id, enabled, order }) => ({ id, enabled, order })),
    rssFeeds: rssFeedState.value,
  }))

  function setNewsDays(value) {
    const normalized = Number(value)
    if (!NEWS_DAYS_OPTIONS.some(option => option.value === normalized)) return
    newsDaysState.value = normalized
    persistConfig()
  }

  function setPaidTrigger(value) {
    const normalized = Math.max(1, Math.min(30, Number(value) || 15))
    paidTriggerState.value = normalized
    persistConfig()
  }

  function setSourceEnabled(id, enabled) {
    commitSources(sourceState.value.map(source => source.id === id ? { ...source, enabled: Boolean(enabled) } : source))
  }

  function updateSource(id, patch) {
    commitSources(sourceState.value.map(source => {
      if (source.id !== id) return source
      return {
        ...source,
        ...(patch.name !== undefined ? { name: String(patch.name).trim().slice(0, 80) || source.name } : {}),
        ...(patch.keywords !== undefined ? { keywords: normalizeList(patch.keywords) } : {}),
        ...(patch.commodities !== undefined ? { commodities: normalizeList(patch.commodities, 8) } : {}),
      }
    }))
  }

  function setProviderEnabled(id, enabled) {
    commitProviders(providerState.value.map(provider => provider.id === id ? { ...provider, enabled: Boolean(enabled) } : provider))
  }

  function moveProvider(id, direction) {
    const index = providerState.value.findIndex(provider => provider.id === id)
    if (index < 0) return
    const kind = providerState.value[index].kind
    const groupPositions = providerState.value
      .map((provider, position) => provider.kind === kind ? position : -1)
      .filter(position => position >= 0)
    const groupIndex = groupPositions.indexOf(index)
    const targetGroupIndex = groupIndex + (direction === 'up' ? -1 : 1)
    if (groupIndex < 0 || targetGroupIndex < 0 || targetGroupIndex >= groupPositions.length) return
    const target = groupPositions[targetGroupIndex]
    const next = [...providerState.value]
    ;[next[index], next[target]] = [next[target], next[index]]
    commitProviders(next)
  }

  function moveSource(id, direction) {
    const index = sourceState.value.findIndex(source => source.id === id)
    if (index < 0) return
    const category = sourceState.value[index].category
    const groupPositions = sourceState.value
      .map((source, position) => source.category === category ? position : -1)
      .filter(position => position >= 0)
    const groupIndex = groupPositions.indexOf(index)
    const targetGroupIndex = groupIndex + (direction === 'up' ? -1 : 1)
    if (groupIndex < 0 || targetGroupIndex < 0 || targetGroupIndex >= groupPositions.length) return
    const target = groupPositions[targetGroupIndex]
    const next = [...sourceState.value]
    ;[next[index], next[target]] = [next[target], next[index]]
    commitSources(next)
  }

  function addCustomSource({ name, domain, keywords = [], commodities = [] } = {}) {
    const normalizedDomain = normalizeDomain(domain)
    if (!normalizedDomain) return { ok: false, error: '请输入公开网站域名，不要填写路径、端口或 IP 地址' }
    if (sourceState.value.some(source => source.domain === normalizedDomain)) return { ok: false, error: '该域名已经存在' }
    const source = normalizeSource({
      id: `custom-${normalizedDomain.replace(/[^a-z0-9]+/g, '-')}`,
      name: String(name || normalizedDomain).trim().slice(0, 80),
      domain: normalizedDomain,
      category: 'custom',
      enabled: true,
      keywords,
      commodities,
      custom: true,
    })
    if (!source) return { ok: false, error: '资讯源信息无效' }
    commitSources([...sourceState.value, source])
    return { ok: true, source }
  }

  function addRssFeed({ name, url, keywords = [], commodities = [], sourceType = 'rss', platform = 'rss' } = {}) {
    const normalizedSourceType = sourceType === 'video-feed' ? 'video-feed' : 'rss'
    const normalizedPlatform = normalizedSourceType === 'video-feed' && platform === 'youtube' ? 'youtube' : 'rss'
    const normalizedUrl = normalizeVideoFeedUrl(url, normalizedPlatform)
    if (!normalizedUrl) return { ok: false, error: normalizedPlatform === 'youtube' ? '请输入 YouTube /channel/UC… 地址或官方频道 Atom 地址' : '请输入公开 HTTP/HTTPS RSS 或 Atom 地址，不要填写凭据、端口或 IP' }
    if (rssFeedState.value.some(feed => feed.url === normalizedUrl)) return { ok: false, error: '该订阅地址已经存在' }
    const feed = normalizeFeeds([{
      name, url: normalizedUrl, keywords, commodities, enabled: true,
      sourceType: normalizedSourceType,
      platform: normalizedPlatform,
      mediaCapabilities: normalizedSourceType === 'video-feed' ? ['text', 'image', 'video'] : ['text', 'image'],
    }])[0]
    if (!feed) return { ok: false, error: '订阅地址格式无效' }
    commitFeeds([...rssFeedState.value, feed])
    setProviderEnabled('rss', true)
    return { ok: true, feed }
  }

  function updateRssFeed(id, patch) {
    commitFeeds(rssFeedState.value.map(feed => feed.id !== id ? feed : {
      ...feed,
      ...(patch.name !== undefined ? { name: String(patch.name).trim().slice(0, 80) || feed.name } : {}),
      ...(patch.keywords !== undefined ? { keywords: normalizeList(patch.keywords) } : {}),
      ...(patch.commodities !== undefined ? { commodities: normalizeList(patch.commodities, 8) } : {}),
      ...(patch.enabled !== undefined ? { enabled: Boolean(patch.enabled) } : {}),
    }))
  }

  function setRssFeedEnabled(id, enabled) {
    updateRssFeed(id, { enabled: Boolean(enabled) })
    if (enabled) setProviderEnabled('rss', true)
    else if (!rssFeedState.value.some(feed => feed.enabled)) setProviderEnabled('rss', false)
  }

  function moveRssFeed(id, direction) {
    const index = rssFeedState.value.findIndex(feed => feed.id === id)
    const target = index + (direction === 'up' ? -1 : 1)
    if (index < 0 || target < 0 || target >= rssFeedState.value.length) return
    const next = [...rssFeedState.value]
    ;[next[index], next[target]] = [next[target], next[index]]
    commitFeeds(next)
  }

  function removeRssFeed(id) {
    commitFeeds(rssFeedState.value.filter(feed => feed.id !== id))
    if (!rssFeedState.value.some(feed => feed.enabled)) setProviderEnabled('rss', false)
  }

  function removeCustomSource(id) {
    const target = sourceState.value.find(source => source.id === id)
    if (!target?.custom) return
    commitSources(sourceState.value.filter(source => source.id !== id))
  }

  function resetSources() {
    commitSources(defaultSources(sourceCatalogState.value))
  }

  function resetConfiguration() {
    commitSources(defaultSources(sourceCatalogState.value))
    commitProviders(defaultProviders(providerCatalogState.value))
    commitFeeds(DEFAULT_VIDEO_FEED_CATALOG)
    newsDaysState.value = NEWS_WINDOW_DAYS
    paidTriggerState.value = 15
    persistConfig()
  }

  function mergeCatalog(payload) {
    const catalog = Array.isArray(payload?.sources) ? payload.sources.map(sourceDefinition).filter(Boolean) : []
    if (!catalog.length) return
    const previous = sourceState.value
    sourceCatalogState.value = catalog
    const previousByDomain = new Map(previous.map(source => [source.domain, source]))
    const catalogDomains = new Set(catalog.map(source => source.domain))
    const mergeCuratedSource = (source, previousSource = {}) => ({
      ...source,
      ...previousSource,
      category: source.category,
      categoryLabel: source.categoryLabel,
      custom: false,
    })
    const next = previous
      .filter(source => catalogDomains.has(source.domain))
      .map(source => mergeCuratedSource(catalog.find(item => item.domain === source.domain), previousByDomain.get(source.domain)))
    next.push(...catalog.filter(source => !previousByDomain.has(source.domain)).map(source => mergeCuratedSource(source)))
    next.push(...previous.filter(source => source.custom && !catalogDomains.has(source.domain)))
    commitSources(next.length ? next : defaultSources(catalog))
  }

  function mergeProviderCatalog(payload) {
    const catalog = Array.isArray(payload?.providers)
      ? payload.providers.filter(item => DEFAULT_NEWS_PROVIDER_CATALOG.some(provider => provider.id === item?.id)).map(item => ({
        ...DEFAULT_NEWS_PROVIDER_CATALOG.find(provider => provider.id === item.id),
        ...item,
      }))
      : []
    if (!catalog.length) return
    const previous = new Map(providerState.value.map(provider => [provider.id, provider]))
    providerCatalogState.value = catalog
    const catalogOrder = new Map(catalog.map((provider, index) => [provider.id, index]))
    const orderedCatalog = [...catalog].sort((left, right) => (
      (previous.get(left.id)?.order ?? catalogOrder.get(left.id) ?? 0)
      - (previous.get(right.id)?.order ?? catalogOrder.get(right.id) ?? 0)
    ))
    const merged = orderedCatalog.map(provider => {
      const saved = previous.get(provider.id)
      return saved
        ? { ...provider, enabled: saved.enabled !== false }
        : { ...provider, enabled: provider.defaultEnabled === true }
    })
    commitProviders(normalizeProviders(merged, catalog))
  }

  return {
    sources: sourceState,
    sourceCatalog: sourceCatalogState,
    sourceGroups,
    providers: providerState,
    providerCatalog: providerCatalogState,
    providerGroups,
    rssFeeds: rssFeedState,
    enabledFeeds,
    newsDays: newsDaysState,
    newsDaysOptions: NEWS_DAYS_OPTIONS,
    paidTrigger: paidTriggerState,
    enabledDomains,
    enabledKeywords,
    enabledProviderIds,
    configSignature,
    setNewsDays,
    setPaidTrigger,
    setSourceEnabled,
    updateSource,
    moveSource,
    addCustomSource,
    removeCustomSource,
    resetSources,
    resetConfiguration,
    setProviderEnabled,
    moveProvider,
    addRssFeed,
    updateRssFeed,
    setRssFeedEnabled,
    moveRssFeed,
    removeRssFeed,
    mergeCatalog,
    mergeProviderCatalog,
  }
}
