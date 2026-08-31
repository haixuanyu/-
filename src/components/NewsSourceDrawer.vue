<template>
  <Teleport to="body">
    <div v-if="open" class="news-source-layer" @click.self="close">
      <aside class="news-source-drawer" role="dialog" aria-modal="true" aria-labelledby="news-source-title">
        <header class="news-source-header">
          <div>
            <span class="news-source-kicker">NEWS SOURCE CONTROL</span>
            <h2 id="news-source-title">资讯源配置</h2>
            <p>网站偏好保存在当前浏览器；API 密钥仅保存到服务端操作系统凭据库。</p>
          </div>
          <button type="button" class="news-source-close" aria-label="关闭资讯源配置" @click="close">×</button>
        </header>

        <div class="news-source-body">
          <div class="news-source-summary">
            <span>已启用 {{ enabledProviderIds.length }} 个检索服务 · 来源归类不参与筛选</span>
            <button type="button" class="news-source-reset" @click="resetConfiguration">恢复全部默认</button>
          </div>

          <section class="news-source-policy">
            <div class="news-source-group-heading"><span>检索策略</span><small>免费优先</small></div>
            <label class="news-source-policy-row">
              <span>免费结果不足时补充付费源</span>
              <select :value="paidTrigger" aria-label="付费来源触发阈值" @change="setPaidTrigger(Number($event.target.value))">
                <option :value="10">不足 10 条</option>
                <option :value="15">不足 15 条</option>
                <option :value="20">不足 20 条</option>
                <option :value="30">补足至 30 条</option>
              </select>
            </label>
            <p class="news-source-note">资讯固定展示近 2 天；商品、关键词和资讯类型不参与筛选。相似报道或同来源同位置报道会聚合到同一个看板位置。</p>
          </section>

          <section v-for="group in providerGroups" :key="group.id" class="news-source-group">
            <div class="news-source-group-heading">
              <span>{{ group.label }}</span>
              <small>{{ group.providers.filter(provider => provider.enabled).length }}/{{ group.providers.length }}</small>
            </div>
            <div
              v-for="provider in group.providers"
              :key="provider.id"
              class="news-provider-item"
              :class="{ disabled: !provider.enabled }"
            >
              <button
                type="button"
                class="news-source-toggle"
                :class="{ active: provider.enabled }"
                :aria-pressed="provider.enabled"
                :aria-label="`${provider.enabled ? '停用' : '启用'}${provider.name}`"
                @click="setProviderEnabled(provider.id, !provider.enabled)"
              ><span></span></button>
              <div class="news-provider-info">
                <div class="news-provider-title"><strong>{{ provider.name }}</strong><em>{{ provider.label }}</em></div>
                <small>{{ provider.description }}</small>
                <small v-if="provider.requiresApiKey" class="news-provider-status">
                  密钥：{{ provider.configured ? '已配置' : '未配置' }} · {{ credentialSourceLabel(provider.credentialSource) }}
                  · 今日 {{ provider.dailyUsage || 0 }}/{{ provider.dailyLimit || 20 }} 次
                </small>
                <small v-else class="news-provider-status">无需密钥 · {{ providerStatusLabel(provider) }}</small>
                <button v-if="!provider.requiresApiKey" type="button" class="news-provider-test quiet" :disabled="providerBusy === provider.id" @click="testProvider(provider)">{{ providerBusy === provider.id ? '测试中' : '测试连接' }}</button>
                <div v-if="provider.requiresApiKey" class="news-provider-credential">
                  <input
                    v-model="credentialDrafts[provider.id]"
                    type="password"
                    autocomplete="new-password"
                    :placeholder="provider.configured ? '已配置，填写新密钥可覆盖' : '填写 API 密钥（不会保存到浏览器）'"
                    :aria-label="`${provider.name} API 密钥`"
                  >
                  <button type="button" :disabled="providerBusy === provider.id || !credentialDrafts[provider.id]" @click="saveCredential(provider)">{{ providerBusy === provider.id ? '保存中' : '保存密钥' }}</button>
                  <button v-if="provider.configured" type="button" class="quiet" :disabled="providerBusy === provider.id" @click="deleteCredential(provider)">删除</button>
                  <button type="button" class="quiet" :disabled="providerBusy === provider.id" @click="testProvider(provider)">测试</button>
                </div>
                <div v-if="provider.requiresApiKey" class="news-provider-quota">
                  <label>日上限 <input v-model.number="quotaDrafts[provider.id]" type="number" min="1" max="1000" /></label>
                  <button type="button" class="quiet" :disabled="providerBusy === provider.id" @click="saveQuota(provider)">保存上限</button>
                  <span v-if="providerMessage[provider.id]">{{ providerMessage[provider.id] }}</span>
                </div>
              </div>
              <div class="news-source-order">
                <button type="button" :disabled="group.providers[0]?.id === provider.id" aria-label="上移检索服务" @click="moveProvider(provider.id, 'up')">↑</button>
                <button type="button" :disabled="group.providers[group.providers.length - 1]?.id === provider.id" aria-label="下移检索服务" @click="moveProvider(provider.id, 'down')">↓</button>
              </div>
            </div>
          </section>

          <section class="news-source-group">
            <div class="news-source-group-heading"><span>网站与订阅源</span><small>来源归类</small></div>
            <div v-for="group in sourceGroups" :key="group.id" class="news-subgroup">
              <div class="news-subgroup-title"><span>{{ group.label }}</span><small>{{ group.sources.filter(source => source.enabled).length }}/{{ group.sources.length }}</small></div>
              <div v-for="(source, index) in group.sources" :key="source.id" class="news-source-item" :class="{ disabled: !source.enabled }">
                <button
                  type="button"
                  class="news-source-toggle"
                  :class="{ active: source.enabled }"
                  :aria-pressed="source.enabled"
                  :aria-label="`${source.enabled ? '停用' : '启用'}${source.name}`"
                  @click="setSourceEnabled(source.id, !source.enabled)"
                ><span></span></button>
                <div class="news-source-info">
                  <strong>{{ source.name }}</strong>
                  <small>{{ source.domain }}<em v-if="source.custom">自定义</em></small>
                  <small class="news-source-nofilter">地图点位保留同源聚合，底部资讯按单条展示</small>
                </div>
                <div class="news-source-order">
                  <button type="button" :disabled="index === 0" aria-label="上移来源" @click="moveSource(source.id, 'up')">↑</button>
                  <button type="button" :disabled="index === group.sources.length - 1" aria-label="下移来源" @click="moveSource(source.id, 'down')">↓</button>
                  <button v-if="source.custom" type="button" class="remove" aria-label="删除自定义来源" @click="removeCustomSource(source.id)">×</button>
                </div>
              </div>
            </div>
          </section>

          <section class="news-source-add">
            <div class="news-source-group-heading"><span>添加自定义网站</span><small>仅公开网站域名</small></div>
            <label>显示名称<input v-model="customName" maxlength="80" placeholder="例如：行业协会" /></label>
            <label>网站域名<input v-model="customDomain" maxlength="253" placeholder="example.org" /></label>
            <label>来源备注<input v-model="customKeywords" maxlength="320" placeholder="可选，仅作来源备注" /></label>
            <label>物资标签<input v-model="customCommodities" maxlength="240" placeholder="可选，仅作来源备注" /></label>
            <p v-if="formError" class="news-source-error" role="alert">{{ formError }}</p>
            <button type="button" class="news-source-add-button" @click="addSource">添加并启用</button>
          </section>

          <section class="news-source-add">
            <div class="news-source-group-heading"><span>添加 RSS / 视频订阅</span><small>公开标准协议</small></div>
            <label>订阅类型<select v-model="feedSourceType"><option value="rss">图文 RSS / Atom</option><option value="video-feed">视频订阅</option></select></label>
            <label v-if="feedSourceType === 'video-feed'">平台<select v-model="feedPlatform"><option value="rss">标准视频 RSS / Atom</option><option value="youtube">YouTube 频道</option></select></label>
            <label>显示名称<input v-model="feedName" maxlength="80" placeholder="例如：能源资讯" /></label>
            <label>订阅地址<input v-model="feedUrl" maxlength="1000" :placeholder="feedPlatform === 'youtube' ? 'https://www.youtube.com/channel/UC…' : 'https://example.org/feed.xml'" /></label>
            <label>来源备注<input v-model="feedKeywords" maxlength="320" placeholder="可选，仅作来源备注" /></label>
            <label>物资标签<input v-model="feedCommodities" maxlength="240" placeholder="可选，仅作来源备注" /></label>
            <p v-if="feedError" class="news-source-error" role="alert">{{ feedError }}</p>
            <button type="button" class="news-source-add-button" @click="addFeed">添加并启用订阅</button>
          </section>

          <section v-if="rssFeeds.length" class="news-source-group">
            <div class="news-source-group-heading"><span>视频订阅与 RSS</span><small>{{ rssFeeds.filter(feed => feed.enabled).length }}/{{ rssFeeds.length }}</small></div>
            <div v-for="(feed, index) in rssFeeds" :key="feed.id" class="news-rss-item" :class="{ disabled: !feed.enabled }">
              <button type="button" class="news-source-toggle" :class="{ active: feed.enabled }" :aria-pressed="feed.enabled" @click="setRssFeedEnabled(feed.id, !feed.enabled)"><span></span></button>
              <div class="news-source-info">
                <strong>{{ feed.name }} <em>{{ feed.preset ? '预置' : (feed.sourceType === 'video-feed' ? (feed.platform === 'youtube' ? 'YouTube' : '视频') : 'RSS') }}</em></strong>
                <small>{{ feed.url }}</small>
                <small class="news-source-nofilter">{{ (feed.mediaCapabilities || []).join(' · ') }} · 订阅内容只按时间过滤</small>
                <small v-if="feedMessage[feed.id]" class="news-provider-status">{{ feedMessage[feed.id] }}</small>
              </div>
              <div class="news-source-order">
                <button type="button" :disabled="index === 0" aria-label="上移订阅" @click="moveRssFeed(feed.id, 'up')">↑</button>
                <button type="button" :disabled="index === rssFeeds.length - 1" aria-label="下移订阅" @click="moveRssFeed(feed.id, 'down')">↓</button>
                <button type="button" :disabled="feedBusy === feed.id" aria-label="测试订阅" @click="testFeed(feed)">测</button>
                <button type="button" class="remove" aria-label="删除订阅" @click="removeRssFeed(feed.id)">×</button>
              </div>
            </div>
          </section>
        </div>
      </aside>
    </div>
  </Teleport>
</template>

<script setup>
import { reactive, ref, watch } from 'vue'
import {
  deleteNewsProviderCredential,
  fetchNewsProviderCatalog,
  setNewsProviderCredential,
  setNewsProviderQuota,
  testNewsProvider,
} from '../map/mapApi.js'
import { useNewsSources } from '../state/newsSources.js'

const props = defineProps({ open: { type: Boolean, default: false } })
const emit = defineEmits(['close'])
const {
  sourceGroups,
  providers,
  providerGroups,
  enabledProviderIds,
  rssFeeds,
  paidTrigger,
  setPaidTrigger,
  setSourceEnabled,
  moveSource,
  addCustomSource: createCustomSource,
  removeCustomSource,
  resetConfiguration,
  setProviderEnabled,
  moveProvider,
  addRssFeed: createRssFeed,
  setRssFeedEnabled,
  moveRssFeed,
  removeRssFeed,
  mergeProviderCatalog,
} = useNewsSources()

const customName = ref('')
const customDomain = ref('')
const customKeywords = ref('')
const customCommodities = ref('')
const feedName = ref('')
const feedUrl = ref('')
const feedKeywords = ref('')
const feedCommodities = ref('')
const feedSourceType = ref('rss')
const feedPlatform = ref('rss')
const formError = ref('')
const feedError = ref('')
const providerBusy = ref('')
const credentialDrafts = reactive({})
const quotaDrafts = reactive({ tavily: 20, gnews: 20 })
const providerMessage = reactive({})
const feedMessage = reactive({})
const feedBusy = ref('')

function close() {
  // Do not retain an unsaved secret in the component after the drawer closes.
  Object.keys(credentialDrafts).forEach(providerId => { delete credentialDrafts[providerId] })
  emit('close')
}

function splitValues(value) {
  return String(value || '').split(/[,，;；\n]/).map(item => item.trim()).filter(Boolean)
}

function addSource() {
  formError.value = ''
  const result = createCustomSource({ name: customName.value, domain: customDomain.value, keywords: splitValues(customKeywords.value), commodities: splitValues(customCommodities.value) })
  if (!result.ok) { formError.value = result.error; return }
  customName.value = ''; customDomain.value = ''; customKeywords.value = ''; customCommodities.value = ''
}

function addFeed() {
  feedError.value = ''
  const result = createRssFeed({ name: feedName.value, url: feedUrl.value, keywords: splitValues(feedKeywords.value), commodities: splitValues(feedCommodities.value), sourceType: feedSourceType.value, platform: feedSourceType.value === 'video-feed' ? feedPlatform.value : 'rss' })
  if (!result.ok) { feedError.value = result.error; return }
  feedName.value = ''; feedUrl.value = ''; feedKeywords.value = ''; feedCommodities.value = ''
}

async function testFeed(feed) {
  feedBusy.value = feed.id
  feedMessage[feed.id] = '正在连接…'
  try {
    const result = await testNewsProvider('rss', { rssFeeds: [feed] })
    feedMessage[feed.id] = result.message || (result.status === 'available' ? '连接成功' : '暂无结果')
  } catch (error) { feedMessage[feed.id] = error.message || '连接失败' } finally { feedBusy.value = '' }
}

async function refreshProviderCatalog() {
  const payload = await fetchNewsProviderCatalog()
  if (payload) mergeProviderCatalog(payload)
}

function credentialSourceLabel(source) {
  return source === 'secure_store' ? '安全存储' : source === 'environment' ? '环境变量' : source === 'unavailable' ? '安全存储不可用' : '未设置'
}

function providerStatusLabel(provider) {
  return provider.status === 'ready' ? '可用' : provider.status === 'unavailable' ? '不可用' : '待连接'
}

async function saveCredential(provider) {
  const value = String(credentialDrafts[provider.id] || '').trim()
  if (!value) return
  providerBusy.value = provider.id
  providerMessage[provider.id] = ''
  try {
    await setNewsProviderCredential(provider.id, value)
    credentialDrafts[provider.id] = ''
    providerMessage[provider.id] = '已保存到服务端安全存储'
    await refreshProviderCatalog()
  } catch (error) {
    providerMessage[provider.id] = error.message || '保存失败'
  } finally { providerBusy.value = '' }
}

async function deleteCredential(provider) {
  providerBusy.value = provider.id
  try {
    await deleteNewsProviderCredential(provider.id)
    providerMessage[provider.id] = '已删除，若有环境变量将继续使用环境变量'
    await refreshProviderCatalog()
  } catch (error) { providerMessage[provider.id] = error.message || '删除失败' } finally { providerBusy.value = '' }
}

async function testProvider(provider) {
  providerBusy.value = provider.id
  try {
    const result = await testNewsProvider(provider.id, provider.id === 'rss' ? { rssFeeds: rssFeeds.value } : undefined)
    providerMessage[provider.id] = result.message || (result.status === 'available' ? '连接成功' : '暂无结果')
    await refreshProviderCatalog()
  } catch (error) { providerMessage[provider.id] = error.message || '测试失败' } finally { providerBusy.value = '' }
}

async function saveQuota(provider) {
  providerBusy.value = provider.id
  try {
    await setNewsProviderQuota(provider.id, quotaDrafts[provider.id] || 20)
    providerMessage[provider.id] = '日上限已更新'
    await refreshProviderCatalog()
  } catch (error) { providerMessage[provider.id] = error.message || '更新失败' } finally { providerBusy.value = '' }
}

watch(() => providers.value, (next) => {
  next.forEach(provider => { quotaDrafts[provider.id] = provider.dailyLimit || quotaDrafts[provider.id] || 20 })
}, { immediate: true })

watch(() => props.open, (open) => {
  if (open) void refreshProviderCatalog()
})

</script>

<style scoped>
.news-source-layer { position: fixed; inset: 0; z-index: 120; display: flex; justify-content: flex-end; background: rgba(1, 5, 18, .72); backdrop-filter: blur(5px); }
.news-source-drawer { width: min(650px, 96vw); height: 100%; display: flex; flex-direction: column; color: #d7eff8; background: linear-gradient(160deg, rgba(7, 31, 69, .99), rgba(2, 10, 29, .99)); border-left: 1px solid rgba(0, 229, 255, .62); box-shadow: -12px 0 46px rgba(0, 122, 255, .24); }
.news-source-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; padding: 22px 24px 16px; border-bottom: 1px solid rgba(0, 180, 255, .14); }
.news-source-kicker { color: #56e1f2; font: 9px Consolas, monospace; letter-spacing: 1.4px; }
.news-source-header h2 { margin: 6px 0 0; color: #e8f7ff; font-size: 19px; letter-spacing: 2px; }
.news-source-header p { margin: 8px 0 0; color: #78909c; font-size: 11px; }
.news-source-close { display: grid; width: 30px; height: 30px; place-items: center; flex: 0 0 auto; border: 1px solid rgba(105, 177, 202, .28); border-radius: 6px; color: #9ac3cf; background: transparent; font-size: 20px; cursor: pointer; }
.news-source-close:hover { color: #fff; border-color: rgba(86, 225, 242, .62); background: rgba(86, 225, 242, .1); }
.news-source-body { flex: 1; overflow: auto; padding: 16px 24px 26px; scrollbar-width: thin; scrollbar-color: rgba(0, 213, 255, .35) transparent; }
.news-source-summary { display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; color: #87adba; font-size: 11px; }
.news-source-reset { padding: 5px 9px; border: 1px solid rgba(0, 213, 255, .24); border-radius: 4px; color: #81c7d3; background: rgba(0, 130, 180, .08); font: inherit; cursor: pointer; }
.news-source-reset:hover { color: #fff; background: rgba(0, 180, 255, .15); }
.news-source-group { margin-bottom: 18px; }
.news-source-group-heading { display: flex; align-items: center; justify-content: space-between; margin-bottom: 7px; padding-bottom: 6px; border-bottom: 1px solid rgba(0, 180, 255, .13); color: #b6dce5; font-size: 11px; letter-spacing: .7px; }
.news-source-group-heading small, .news-subgroup-title small { color: #5e8290; font: 9px Consolas, monospace; }
.news-source-note { margin: 7px 0 0; color: #6c97a5; font-size: 10px; }
.news-source-policy { margin-bottom: 20px; padding: 12px 14px; border: 1px solid rgba(0, 213, 255, .16); border-radius: 6px; background: rgba(0, 23, 52, .34); }
.news-source-policy-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; color: #a8d6df; font-size: 11px; }
.news-source-policy-row select { padding: 5px 7px; border: 1px solid rgba(105, 177, 202, .24); border-radius: 3px; color: #dff8ff; background: rgba(1, 12, 31, .7); font: 10px 'Microsoft YaHei', sans-serif; }
.news-provider-item, .news-rss-item { display: flex; align-items: flex-start; gap: 9px; padding: 10px 6px; border-bottom: 1px solid rgba(105, 177, 202, .08); }
.news-provider-item.disabled, .news-rss-item.disabled { opacity: .52; }
.news-provider-info { min-width: 0; flex: 1; display: grid; gap: 5px; }
.news-provider-title { display: flex; align-items: center; gap: 8px; }
.news-provider-title strong, .news-rss-item strong { color: #dff8ff; font-size: 12px; }
.news-provider-title em { padding: 1px 4px; border: 1px solid rgba(86, 225, 242, .24); border-radius: 3px; color: #78cbd6; font-size: 9px; font-style: normal; }
.news-provider-info small { color: #6d94a2; font-size: 9px; }
.news-provider-status { color: #88bdc9 !important; }
.news-provider-test { justify-self: start; }
.news-provider-credential, .news-provider-quota { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; }
.news-provider-credential input { min-width: 220px; flex: 1; padding: 5px 7px; border: 1px solid rgba(105, 177, 202, .2); border-radius: 3px; outline: none; color: #dff8ff; background: rgba(1, 12, 31, .7); font: 10px Consolas, monospace; }
.news-provider-credential button, .news-provider-quota button { padding: 5px 7px; border: 1px solid rgba(86, 225, 242, .35); border-radius: 3px; color: #baf5ff; background: rgba(0, 180, 255, .1); font: 10px 'Microsoft YaHei', sans-serif; cursor: pointer; }
.news-provider-credential button.quiet, .news-provider-quota button.quiet { border-color: rgba(105, 177, 202, .22); color: #85adba; background: transparent; }
.news-provider-credential button:disabled, .news-provider-quota button:disabled { cursor: not-allowed; opacity: .45; }
.news-provider-quota { color: #6d94a2; font-size: 10px; }
.news-provider-quota label { display: inline-flex; align-items: center; gap: 5px; }
.news-provider-quota input { width: 58px; padding: 4px 5px; border: 1px solid rgba(105, 177, 202, .2); border-radius: 3px; color: #dff8ff; background: rgba(1, 12, 31, .7); font: 10px Consolas, monospace; }
.news-provider-quota span { color: #78bdc8; }
.news-source-toggle { width: 22px; height: 22px; padding: 0; border: 1px solid rgba(105, 177, 202, .42); border-radius: 50%; background: transparent; cursor: pointer; }
.news-source-toggle span { display: block; width: 8px; height: 8px; margin: 6px; border-radius: 50%; background: transparent; }
.news-source-toggle.active { border-color: #56e1f2; box-shadow: 0 0 8px rgba(86, 225, 242, .22); }
.news-source-toggle.active span { background: #56e1f2; box-shadow: 0 0 8px #56e1f2; }
.news-source-order { display: flex; gap: 4px; padding-top: 1px; }
.news-source-order button { width: 23px; height: 23px; padding: 0; border: 1px solid rgba(105, 177, 202, .2); border-radius: 3px; color: #80aebb; background: rgba(0, 20, 47, .45); cursor: pointer; }
.news-source-order button:hover:not(:disabled) { color: #fff; border-color: #56e1f2; }
.news-source-order button:disabled { cursor: not-allowed; opacity: .35; }
.news-source-order button.remove, .news-rss-remove { color: #ff9da7; }
.news-subgroup { margin: 0 0 13px; }
.news-subgroup-title { display: flex; align-items: center; justify-content: space-between; margin: 8px 0 4px; color: #8db9c4; font-size: 10px; }
.news-source-item { display: flex; align-items: flex-start; gap: 9px; padding: 8px 6px; border-bottom: 1px solid rgba(105, 177, 202, .08); }
.news-source-item.disabled { opacity: .52; }
.news-source-info { min-width: 0; flex: 1; display: grid; gap: 3px; }
.news-source-info strong { overflow: hidden; color: #dff8ff; font-size: 12px; text-overflow: ellipsis; white-space: nowrap; }
.news-source-info small { color: #6d94a2; font: 9px Consolas, monospace; overflow-wrap: anywhere; }
.news-source-info em { margin-left: 7px; padding: 1px 4px; border: 1px solid rgba(255, 171, 64, .28); border-radius: 3px; color: #ffbd72; font-style: normal; }
.news-source-keywords { width: 100%; min-width: 0; padding: 4px 6px; border: 1px solid rgba(105, 177, 202, .18); border-radius: 3px; outline: none; color: #b7dce5; background: rgba(0, 20, 47, .52); font: 10px 'Microsoft YaHei', sans-serif; }
.news-source-keywords:focus { border-color: rgba(86, 225, 242, .58); }
.news-source-keywords::placeholder { color: #4f7180; }
.news-source-nofilter { display: block; margin-top: 5px; color: #5e8290; font-size: 9px; line-height: 1.4; }
.news-source-add { display: grid; gap: 9px; margin-top: 16px; padding: 14px; border: 1px solid rgba(0, 213, 255, .18); border-radius: 6px; background: rgba(0, 23, 52, .44); }
.news-source-add label { display: grid; gap: 4px; color: #86afbc; font-size: 10px; }
.news-source-add input, .news-source-add select { padding: 7px 8px; border: 1px solid rgba(105, 177, 202, .2); border-radius: 3px; outline: none; color: #dff8ff; background: rgba(1, 12, 31, .7); font: 11px 'Microsoft YaHei', sans-serif; }
.news-source-add input:focus { border-color: rgba(86, 225, 242, .6); }
.news-source-add input::placeholder { color: #4f7180; }
.news-source-error { margin: 0; color: #ff9da7; font-size: 10px; }
.news-source-add-button { justify-self: start; padding: 7px 12px; border: 1px solid rgba(86, 225, 242, .46); border-radius: 4px; color: #baf5ff; background: rgba(0, 180, 255, .12); font: 11px 'Microsoft YaHei', sans-serif; cursor: pointer; }
.news-source-add-button:hover { background: rgba(0, 213, 255, .22); }
.news-rss-remove { align-self: flex-start; width: 25px; height: 25px; padding: 0; border: 1px solid rgba(255, 157, 167, .25); border-radius: 3px; background: transparent; cursor: pointer; }
@media (max-width: 600px) { .news-source-header { padding-inline: 16px; } .news-source-body { padding-inline: 16px; } .news-source-drawer { width: 100%; } .news-provider-credential input { min-width: 160px; } }
</style>
