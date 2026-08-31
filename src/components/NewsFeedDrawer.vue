<template>
  <Teleport to="body">
    <section v-if="open" class="news-feed-drawer" role="dialog" aria-label="混合媒体资讯流">
      <div class="news-feed-controls">
        <div class="news-feed-handle" aria-hidden="true"></div>
        <header class="news-feed-header">
          <div class="news-feed-heading">
            <span class="news-feed-kicker">LIVE INFORMATION LAYER</span>
            <div class="news-feed-title-row"><h2>资讯动态</h2><span class="news-feed-status" :class="statusTone">{{ simpleStatus }}</span></div>
            <p>{{ daysLabel }}内的高质量公开资讯，按发布时间倒序展示</p>
          </div>
          <div class="news-feed-metrics" aria-label="资讯统计">
            <span><strong>{{ articleTotal }}</strong><small>报道</small></span>
            <span><strong>{{ boardItems.length }}</strong><small>看板位置</small></span>
            <span><strong>{{ locatedTotal }}</strong><small>已定位</small></span>
          </div>
          <div class="news-feed-header-actions"><button type="button" :disabled="loading" @click="$emit('refresh')">{{ loading ? '刷新中' : '刷新' }}</button><button type="button" aria-label="收起资讯列表" @click="closeDrawer">收起 ×</button></div>
        </header>
        <div class="news-feed-toolbar">
          <span>仅按近 2 天时间窗口筛选</span>
          <span class="news-feed-lazy-note">图片延迟加载 · 同源或相似报道自动聚合</span>
        </div>
        <details v-if="warnings.length || providerRuns.length" class="news-feed-diagnostics">
          <summary>来源诊断 <span>{{ providerRuns.length }} 个采集通道</span></summary>
          <div v-if="warnings.length" class="news-feed-warnings" role="status"><span v-for="warning in warnings" :key="warning">{{ warning }}</span></div>
          <div v-if="providerRuns.length" class="news-feed-provider-status" aria-label="资讯来源状态"><span v-for="run in providerRuns" :key="run.providerId || run.sourceId">{{ run.name || run.providerId || run.sourceId }}：{{ providerStatusLabel(run) }}<template v-if="run.resultCount || run.candidateCount"> · {{ run.resultCount || run.candidateCount }} 条候选</template></span></div>
        </details>
      </div>
      <div v-if="loading" class="news-feed-state">正在读取资讯…</div>
      <div v-else-if="!boardItems.length" class="news-feed-state" :class="{ warning: status !== 'empty' }">{{ emptyText }}</div>
      <div v-else class="news-feed-list">
        <article v-for="item in boardItems" :key="item.id || item.url" class="news-feed-item" :class="{ located: isLocated(item), playing: activeId === itemKey(item) }">
          <div v-if="visibleImage(item)" class="news-feed-media" :class="{ video: newsCardType(item) === 'video' }">
            <img :src="visibleImage(item)" :alt="item.title || item.name || '资讯封面'" loading="lazy" decoding="async" referrerpolicy="no-referrer" @error="markImageFailed(item)" />
            <button v-if="newsCardType(item) === 'video' && activeId !== itemKey(item)" type="button" class="news-feed-play" :aria-label="`播放：${item.title || item.name}`" @click="startPlayer(item)"><span>▶</span> 点击播放</button>
          </div>
          <button v-else-if="newsCardType(item) === 'video' && activeId !== itemKey(item)" type="button" class="news-feed-video-compact" @click="startPlayer(item)"><span>▶</span> 播放视频</button>
          <div v-else-if="activeId !== itemKey(item)" class="news-feed-placeholder" aria-hidden="true"><span>{{ sourceMark(item) }}</span><small>{{ item.source || '公开来源' }}</small></div>

          <div v-if="activeId === itemKey(item)" class="news-feed-player">
            <template v-if="!playerError">
              <iframe v-if="activeEmbed" :key="playerRevision" :src="activeEmbed" :title="item.title || item.name || '资讯视频'" allow="accelerometer; encrypted-media; picture-in-picture" allowfullscreen referrerpolicy="strict-origin-when-cross-origin" @load="playerLoaded" @error="failPlayer"></iframe>
              <video v-else-if="activeHtml5" :key="playerRevision" :src="activeHtml5" controls playsinline preload="metadata" @loadedmetadata="playerLoaded" @error="failPlayer"></video>
              <div v-if="playerLoading" class="news-feed-player-loading">正在连接视频源…</div>
            </template>
            <div v-else class="news-feed-player-error" role="status"><strong>视频暂时无法内嵌播放</strong><span>来源可能禁止第三方播放，封面和原文仍可查看。</span><div><button type="button" @click="retryPlayer(item)">重试</button><a :href="originalUrl(item)" target="_blank" rel="noopener noreferrer">原站观看 ↗</a></div></div>
            <button type="button" class="news-feed-player-close" aria-label="关闭播放器" @click="stopPlayer">×</button>
          </div>

          <button type="button" class="news-feed-item-main" @click="$emit('select', item)">
            <div class="news-feed-item-topline"><span class="news-feed-source">{{ item.source || '公开来源' }}</span><time>{{ formatDate(item.publishedAt) }}</time><span class="news-feed-location" :class="{ missing: !isLocated(item) }">{{ isLocated(item) ? '已定位' : '未定位' }}</span></div>
            <strong>{{ item.title || item.name || '未命名资讯' }}</strong><p>{{ item.summary || '暂无摘要' }}</p>
            <div v-if="item.impactHints?.length" class="news-feed-impacts">
              <span v-for="hint in item.impactHints.slice(0, 3)" :key="`${hint.commodity}-${hint.confidence}`">{{ commodityName(hint.commodity) }} {{ Math.round(Number(hint.confidence || 0) * 100) }}%</span>
            </div>
            <div v-if="Number(item.articleCount || item.clusterSize || 1) > 1" class="news-feed-group">同组 {{ item.articleCount || item.clusterSize }} 条 · {{ (item.sourceNames || []).join(' · ') || item.clusterReason || '相似或同源报道' }}</div>
          </button>
          <footer><span>{{ providerLabels(item) }}</span><a v-if="originalUrl(item)" :href="originalUrl(item)" target="_blank" rel="noopener noreferrer" @click.stop>原文 ↗</a></footer>
        </article>
      </div>
    </section>
  </Teleport>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { mediaFor, newsCardType, safeMediaUrl, trustedVideoEmbed } from '../utils/newsMedia.js'

const props = defineProps({ open: { type: Boolean, default: false }, items: { type: Array, default: () => [] }, loading: { type: Boolean, default: false }, days: { type: Number, default: 2 }, status: { type: String, default: 'empty' }, warnings: { type: Array, default: () => [] }, providerRuns: { type: Array, default: () => [] } })
const emit = defineEmits(['close', 'select', 'refresh'])
const activeId = ref(''), activeEmbed = ref(''), activeHtml5 = ref(''), playerError = ref(false), playerLoading = ref(false), playerRevision = ref(0), failedImages = ref(new Set())
let playerTimer = 0
const boardItems = computed(() => [...(Array.isArray(props.items) ? props.items : [])].sort((left, right) => String(right?.publishedAt || '').localeCompare(String(left?.publishedAt || ''))))
const articleTotal = computed(() => boardItems.value.reduce((total, item) => total + Math.max(1, Number(item?.articleCount || item?.clusterSize || 1)), 0))
const locatedTotal = computed(() => boardItems.value.filter(isLocated).length)
const daysLabel = computed(() => `近 ${Math.max(1, Number(props.days) || 2)} 天`)
const emptyText = computed(() => props.status === 'unavailable' ? '资讯服务暂时不可用，请稍后重试' : props.status === 'empty' ? '当前来源和时间范围内暂无资讯' : '暂无可展示资讯')
const simpleStatus = computed(() => {
  if (!boardItems.value.length && props.status === 'warming') return '无历史数据'
  if (props.status === 'cached') return '使用缓存'
  if (props.status === 'degraded') return '部分来源降级'
  if (props.providerRuns.some(run => ['error', 'degraded', 'circuit_open'].includes(run?.status))) return '部分来源降级'
  return boardItems.value.length ? '正常' : '无历史数据'
})
const statusTone = computed(() => ['正常'].includes(simpleStatus.value) ? 'good' : ['使用缓存', '部分来源降级'].includes(simpleStatus.value) ? 'warn' : 'muted')
function itemKey(item) { return String(item?.id || item?.url || item?.sourceUrl || '') }
function sourceMark(item) { const source = String(item?.source || '公开来源').trim(); const chinese = source.match(/[\u3400-\u9fff]/g); if (chinese?.length) return chinese.slice(0, 2).join(''); return source.split(/\s+/).map(word => word[0]).join('').slice(0, 3).toUpperCase() || 'NEWS' }
function originalUrl(item) { return safeMediaUrl(item?.url || item?.sourceUrl, { requireHttps: false }) }
function visibleImage(item) { if (failedImages.value.has(itemKey(item))) return ''; const video = mediaFor(item, 'video'); return safeMediaUrl(video?.thumbnailUrl || mediaFor(item, 'image')?.url) }
function markImageFailed(item) { failedImages.value = new Set([...failedImages.value, itemKey(item)]) }
function isLocated(item) { return Number.isFinite(Number(item?.lon ?? item?.longitude)) && Number.isFinite(Number(item?.lat ?? item?.latitude)) }
function startPlayer(item) {
  stopPlayer(); const media = mediaFor(item, 'video'); activeId.value = itemKey(item); activeEmbed.value = trustedVideoEmbed(media); activeHtml5.value = media?.provider === 'html5' ? safeMediaUrl(media.url) : ''; playerError.value = !activeEmbed.value && !activeHtml5.value; playerLoading.value = !playerError.value; playerRevision.value += 1
  if (activeEmbed.value) playerTimer = window.setTimeout(() => { if (playerLoading.value) failPlayer() }, 12000)
}
function stopPlayer() { if (playerTimer) window.clearTimeout(playerTimer); playerTimer = 0; activeId.value = ''; activeEmbed.value = ''; activeHtml5.value = ''; playerError.value = false; playerLoading.value = false }
function playerLoaded() { if (playerTimer) window.clearTimeout(playerTimer); playerTimer = 0; playerLoading.value = false }
function failPlayer() { if (playerTimer) window.clearTimeout(playerTimer); playerTimer = 0; playerError.value = true; playerLoading.value = false }
function retryPlayer(item) { startPlayer(item) }
function closeDrawer() { stopPlayer(); emit('close') }
function formatDate(value) { if (!value) return '时间未知'; const date = new Date(value); return Number.isNaN(date.getTime()) ? String(value).slice(0, 16).replace('T', ' ') : date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) }
function providerStatusLabel(run) { return { normal: '正常', fresh: '正常', cached: '使用缓存', circuit_open: '熔断中', degraded: '部分降级', never: '无历史数据', available: '已获取', empty: '无结果', skipped: run.reason || '已跳过', quota: '达到日限额', error: run.reason || '连接失败' }[run.status] || run.status || '未知' }
function commodityName(value) { return { crude_oil: '原油', natural_gas: '天然气', corn: '玉米', soybean: '大豆', iron_ore: '铁矿石' }[value] || value }
function providerLabels(item) { const labels = { china_rss: '境内直连', global_rss: '国外直连', bing_news: 'Bing News', ddgs: 'DDGS', gdelt: 'GDELT', rss: 'RSS', tavily: 'Tavily', gnews: 'GNews' }; const ids = Array.isArray(item?.providerIds) && item.providerIds.length ? item.providerIds : item?.providerId ? [item.providerId] : []; return ids.map(id => labels[id] || id).join(' · ') }
watch(() => props.open, open => { if (!open) stopPlayer() }); onBeforeUnmount(stopPlayer)
</script>

<style scoped>
.news-feed-drawer {
  position: fixed;
  z-index: 110;
  right: 0;
  bottom: 0;
  left: 0;
  max-height: min(72vh, 780px);
  overflow: auto;
  border-top: 1px solid rgba(0, 229, 255, .5);
  color: #dff8ff;
  background: linear-gradient(180deg, rgba(4, 19, 43, .985), rgba(2, 9, 26, .998));
  box-shadow: 0 -18px 52px rgba(0, 28, 70, .46);
  backdrop-filter: blur(14px);
  scrollbar-width: thin;
  scrollbar-color: rgba(0, 213, 255, .38) transparent;
}
.news-feed-controls {
  position: sticky;
  z-index: 4;
  top: 0;
  padding: 9px clamp(16px, 3vw, 48px) 8px;
  border-bottom: 1px solid rgba(105, 177, 202, .12);
  background: linear-gradient(180deg, rgba(4, 19, 43, .998) 72%, rgba(4, 19, 43, .96));
  box-shadow: 0 10px 24px rgba(0, 10, 28, .2);
}
.news-feed-handle { width: 42px; height: 3px; margin: 0 auto 8px; border-radius: 3px; background: rgba(105, 177, 202, .42); }
.news-feed-header, .news-feed-toolbar, .news-feed-warnings, .news-feed-provider-status, .news-feed-diagnostics, .news-feed-list, .news-feed-state { max-width: 1420px; margin-inline: auto; }
.news-feed-header { display: grid; grid-template-columns: minmax(280px, 1fr) auto auto; align-items: center; gap: 22px; }
.news-feed-heading { min-width: 0; }
.news-feed-kicker { color: #56e1f2; font: 9px Consolas, monospace; letter-spacing: 1.45px; }
.news-feed-title-row { display: flex; align-items: center; gap: 10px; margin-top: 3px; }
.news-feed-header h2 { margin: 0; color: #effdff; font-size: 19px; line-height: 1.25; letter-spacing: 1.4px; }
.news-feed-header p { margin: 4px 0 0; overflow: hidden; color: #789dab; font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.news-feed-status { padding: 3px 7px; border: 1px solid rgba(105, 177, 202, .24); border-radius: 999px; color: #87aeb8; background: rgba(0, 33, 65, .52); font-size: 9px; }
.news-feed-status.good { border-color: rgba(105, 240, 174, .3); color: #79edb2; background: rgba(39, 144, 99, .09); }
.news-feed-status.warn { border-color: rgba(255, 189, 114, .32); color: #ffc27d; background: rgba(177, 95, 20, .1); }
.news-feed-metrics { display: grid; grid-auto-flow: column; gap: 7px; }
.news-feed-metrics > span { display: grid; min-width: 62px; padding: 6px 9px; border: 1px solid rgba(105, 177, 202, .15); border-radius: 6px; text-align: center; background: rgba(0, 36, 70, .38); }
.news-feed-metrics strong { color: #c9f8ff; font: 600 13px Consolas, monospace; }
.news-feed-metrics small { margin-top: 1px; color: #668e9e; font-size: 8px; }
.news-feed-header-actions { display: flex; gap: 7px; }
.news-feed-header-actions button, .news-feed-player-error button { min-height: 30px; padding: 6px 11px; border: 1px solid rgba(105, 177, 202, .28); border-radius: 5px; color: #a9d1da; background: rgba(0, 35, 70, .58); font: 10px 'Microsoft YaHei', sans-serif; cursor: pointer; }
.news-feed-header-actions button:hover:not(:disabled) { color: #fff; border-color: #56e1f2; background: rgba(0, 91, 130, .35); }
.news-feed-header-actions button:disabled { opacity: .55; cursor: wait; }
.news-feed-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-top: 7px; color: #6f96a4; font-size: 9px; }
.news-feed-lazy-note { color: #577b88; }
.news-feed-diagnostics { margin-top: 5px; color: #78bdc8; font-size: 9px; }
.news-feed-diagnostics summary { width: max-content; padding: 2px 0; color: #668e9e; cursor: pointer; }
.news-feed-diagnostics summary span { margin-left: 5px; color: #4f7583; }
.news-feed-diagnostics[open] summary { margin-bottom: 5px; color: #9bd7df; }
.news-feed-warnings, .news-feed-provider-status { display: flex; flex-wrap: wrap; gap: 5px 12px; margin-bottom: 5px; }
.news-feed-warnings { color: #ffbd72; }
.news-feed-provider-status { color: #78bdc8; }
.news-feed-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); grid-auto-rows: 304px; align-items: stretch; gap: 12px; padding: 14px clamp(16px, 3vw, 48px) 26px; }
.news-feed-state { margin-top: 14px; padding: 24px; border: 1px dashed rgba(105, 177, 202, .24); border-radius: 7px; color: #87adba; text-align: center; font-size: 12px; }
.news-feed-state.warning { color: #ffbd72; }
.news-feed-item { position: relative; display: flex; height: 100%; min-width: 0; min-height: 0; flex-direction: column; overflow: hidden; border: 1px solid rgba(105, 177, 202, .2); border-radius: 9px; background: linear-gradient(160deg, rgba(5, 35, 69, .84), rgba(1, 20, 43, .76)); box-shadow: inset 0 1px rgba(255, 255, 255, .015); transition: border-color .18s, transform .18s, box-shadow .18s; }
.news-feed-item::before { position: absolute; z-index: 2; top: 0; bottom: 0; left: 0; width: 2px; content: ''; background: linear-gradient(180deg, #48dcea, rgba(72, 220, 234, 0)); opacity: .45; }
.news-feed-item:hover { transform: translateY(-2px); border-color: rgba(86, 225, 242, .45); box-shadow: 0 10px 24px rgba(0, 12, 32, .3); }
.news-feed-item.located { border-color: rgba(86, 225, 242, .3); }
.news-feed-item.playing { border-color: rgba(86, 225, 242, .68); }
.news-feed-media, .news-feed-placeholder { position: relative; height: 88px; flex: none; overflow: hidden; background: #061326; }
.news-feed-media img { width: 100%; height: 100%; object-fit: cover; transition: transform .25s; }
.news-feed-media::after { position: absolute; right: 0; bottom: 0; left: 0; height: 34px; content: ''; background: linear-gradient(transparent, rgba(2, 16, 35, .72)); pointer-events: none; }
.news-feed-item:hover .news-feed-media img { transform: scale(1.025); }
.news-feed-placeholder { display: flex; align-items: center; gap: 11px; padding: 0 16px; border-bottom: 1px solid rgba(105, 177, 202, .11); background: radial-gradient(circle at 18% 10%, rgba(47, 198, 220, .17), transparent 34%), linear-gradient(135deg, rgba(9, 49, 83, .94), rgba(3, 24, 52, .88)); }
.news-feed-placeholder::after { position: absolute; right: -20px; width: 110px; height: 110px; border: 1px solid rgba(86, 225, 242, .08); border-radius: 50%; content: ''; }
.news-feed-placeholder span { display: grid; width: 42px; height: 42px; flex: none; place-items: center; border: 1px solid rgba(86, 225, 242, .3); border-radius: 50%; color: #b8f6fb; background: rgba(0, 40, 72, .7); font-size: 13px; font-weight: 700; letter-spacing: .5px; }
.news-feed-placeholder small { position: relative; z-index: 1; overflow: hidden; color: #7facb7; font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.news-feed-play { position: absolute; z-index: 1; inset: 0; display: grid; place-content: center; gap: 5px; border: 0; color: #fff; background: linear-gradient(transparent, rgba(0, 0, 0, .58)); font: 10px 'Microsoft YaHei', sans-serif; cursor: pointer; text-shadow: 0 2px 8px #000; }
.news-feed-play span { display: grid; width: 36px; height: 36px; margin: auto; place-items: center; border: 1px solid rgba(255, 255, 255, .75); border-radius: 50%; background: rgba(0, 16, 33, .64); }
.news-feed-video-compact { height: 58px; margin: 10px 10px 0; flex: none; border: 1px dashed rgba(86, 225, 242, .3); border-radius: 6px; color: #a9edf3; background: rgba(0, 180, 255, .07); cursor: pointer; }
.news-feed-video-compact span { margin-right: 6px; }
.news-feed-player { position: relative; height: 112px; flex: none; background: #000; }
.news-feed-player iframe, .news-feed-player video { width: 100%; height: 100%; border: 0; }
.news-feed-player-loading { position: absolute; inset: 0; display: grid; place-items: center; color: #9cc8d2; background: #061326; font-size: 11px; }
.news-feed-player-error { position: absolute; inset: 0; display: grid; place-content: center; gap: 7px; padding: 16px; text-align: center; background: linear-gradient(145deg, #081b32, #050b17); }
.news-feed-player-error span { color: #7899a4; font-size: 10px; }
.news-feed-player-error div { display: flex; justify-content: center; gap: 7px; }
.news-feed-player-error a { padding: 6px 10px; color: #72d8ff; font-size: 10px; text-decoration: none; }
.news-feed-player-close { position: absolute; z-index: 2; top: 7px; right: 7px; width: 28px; height: 28px; border: 1px solid rgba(255, 255, 255, .4); border-radius: 50%; color: #fff; background: rgba(0, 0, 0, .65); cursor: pointer; }
.news-feed-item-main { display: flex; min-width: 0; min-height: 0; flex: 1; flex-direction: column; overflow: hidden; padding: 11px 13px 8px; border: 0; color: inherit; text-align: left; background: transparent; cursor: pointer; }
.news-feed-item-main:hover { background: rgba(0, 180, 255, .045); }
.news-feed-item-topline { display: flex; align-items: center; flex: none; gap: 7px; margin-bottom: 7px; color: #7398a5; font-size: 9px; }
.news-feed-source { max-width: 45%; overflow: hidden; color: #94cbd4; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.news-feed-item-topline time { font-family: Consolas, monospace; }
.news-feed-location { margin-left: auto; color: #69f0ae; }
.news-feed-location.missing { color: #8396a0; }
.news-feed-item-main strong { display: -webkit-box; overflow: hidden; flex: none; color: #e5fbff; font-size: 13px; line-height: 1.45; -webkit-box-orient: vertical; -webkit-line-clamp: 2; }
.news-feed-item-main p { display: -webkit-box; overflow: hidden; margin: 7px 0 5px; color: #93b5be; font-size: 10.5px; line-height: 1.55; -webkit-box-orient: vertical; -webkit-line-clamp: 3; }
.news-feed-group { overflow: hidden; margin-top: auto; padding-top: 5px; color: #72d8ff; font-size: 9px; text-overflow: ellipsis; white-space: nowrap; }
.news-feed-item footer { display: flex; min-height: 29px; flex: none; align-items: center; justify-content: space-between; gap: 8px; padding: 0 13px 9px; color: #5f8793; font-size: 9px; }
.news-feed-item footer a { color: #72d8ff; text-decoration: none; }
.news-feed-item footer a:hover { color: #fff; text-decoration: underline; }
.news-feed-impacts { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 2px; }
.news-feed-impacts span { padding: 3px 6px; border: 1px solid rgba(255, 189, 114, .25); border-radius: 10px; color: #ffc98b; background: rgba(177, 95, 20, .09); font-size: 8px; }
@media (max-width: 980px) {
  .news-feed-header { grid-template-columns: minmax(240px, 1fr) auto; gap: 10px 16px; }
  .news-feed-metrics { grid-row: 2; grid-column: 1 / -1; justify-content: start; }
  .news-feed-list { grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); }
}
@media (max-width: 680px) {
  .news-feed-drawer { max-height: 80vh; }
  .news-feed-controls { padding: 8px 12px 7px; }
  .news-feed-header { grid-template-columns: 1fr auto; align-items: start; gap: 9px; }
  .news-feed-header p { white-space: normal; }
  .news-feed-metrics { width: 100%; grid-auto-columns: 1fr; }
  .news-feed-metrics > span { min-width: 0; }
  .news-feed-header-actions { flex-direction: column; }
  .news-feed-toolbar { align-items: flex-start; flex-direction: column; gap: 2px; }
  .news-feed-lazy-note { display: none; }
  .news-feed-list { grid-template-columns: 1fr; grid-auto-rows: 286px; gap: 10px; padding: 11px 12px 20px; }
  .news-feed-media, .news-feed-placeholder { height: 76px; }
  .news-feed-item-main strong { font-size: 12px; }
}
</style>
