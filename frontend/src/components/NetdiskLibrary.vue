<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  ArrowLeft,
  ArrowRight,
  Check,
  ChevronRight,
  File,
  Folder,
  FolderOpen,
  HardDrive,
  MoveRight,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sparkles,
  X,
} from 'lucide-vue-next'

const API_URL = ''

interface VersionSummary {
  label: string
  episode_count: number
  file_count: number
  episode_numbers?: number[]
  unparsed_file_count?: number
}

interface SeasonSummary {
  season_number: number | null
  season_label: string
  directory_name?: string
  episode_count: number
  video_file_count: number
  versions: VersionSummary[]
}

interface MediaSummary {
  title: string
  original_name: string
  year: number | null
  tmdb_id: number | null
  category: string | null
  status: 'recognized' | 'unrecognized' | 'in_emby' | string
  poster_url?: string
  seasons?: number | null
  episodes?: number | null
  season_summaries?: SeasonSummary[]
}

interface NetdiskItem {
  name: string
  fullPathName: string
  targetPath: string
  targetExists?: boolean
  isDirectory?: boolean
  size?: number
  fileCount?: number
  folderCount?: number
  totalSize?: number
  thumbnailUrl?: string | null
  season_number?: number | null
  season_label?: string | null
  season_directory_name?: string | null
  season_summary?: SeasonSummary | null
  media?: MediaSummary | null
}

interface LibraryResponse {
  path: string
  source_root: string
  target_root: string
  target_path: string
  view?: 'media' | 'directory'
  media?: MediaSummary | null
  season_summary?: SeasonSummary | null
  items: NetdiskItem[]
  stats: {
    items: number
    directories: number
    files: number
    total_size: number
  }
  cache?: CacheMeta
}

interface MoveResult {
  moved: number
  conflicts: number
  failed: number
  items: Array<{
    source_path: string
    target_path: string
    status: string
    message?: string | null
  }>
}

interface CacheMeta {
  from_cache: boolean
  refreshing: boolean
  stale?: boolean
  updated_at?: string | null
  last_error?: string | null
  status?: string | null
}

interface EpisodeEvidence {
  source: 'rss' | 'qb' | 'netdisk' | 'emby' | string
  title?: string
  status?: string
  decision?: string
  state?: string
  reason?: string | null
  version?: string
  progress?: number | null
}

interface CompletenessEpisode {
  episode_number: number
  name: string
  air_date?: string | null
  state: string
  reason: string
  evidence: EpisodeEvidence[]
}

interface ReleaseGroupTrack {
  version_key: string
  release_group: string
  lock_state: string
  status: string
  missing_episode_numbers: number[]
  uncovered_episode_numbers: number[]
  episodes: Array<{ episode_number: number; state: string; reason: string }>
}

interface CompletenessSource {
  available: boolean
  updated_at?: string | null
  error?: string | null
}

interface CompletenessSeason {
  season_number: number
  status: string
  expected_episode_count: number
  missing_episode_numbers: number[]
  episodes: CompletenessEpisode[]
  group_tracks: ReleaseGroupTrack[]
  sources: {
    available: boolean
    tmdb: CompletenessSource
    rss: CompletenessSource
    qb: CompletenessSource
    netdisk: CompletenessSource
    emby: CompletenessSource
  }
}

interface CompletenessResponse {
  tmdb_id: number
  status: string
  seasons: CompletenessSeason[]
  errors: string[]
  generated_at: string
}

const completenessSourceKeys = ['tmdb', 'rss', 'qb', 'netdisk', 'emby'] as const

const loading = ref(false)
const moving = ref(false)
const error = ref('')
const currentPath = ref('')
const sourceRoot = ref('')
const targetRoot = ref('')
const targetPath = ref('')
const items = ref<NetdiskItem[]>([])
const stats = ref<LibraryResponse['stats']>({ items: 0, directories: 0, files: 0, total_size: 0 })
const selectedPaths = ref<Set<string>>(new Set())
const searchQuery = ref('')
const statusFilter = ref('')
const categoryFilter = ref('')
const viewMode = ref<'media' | 'directory'>('media')
const mediaContext = ref<MediaSummary | null>(null)
const seasonContext = ref<SeasonSummary | null>(null)
const cacheMeta = ref<CacheMeta | null>(null)
const completenessVisible = ref(false)
const completenessLoading = ref(false)
const completenessError = ref('')
const completenessData = ref<CompletenessResponse | null>(null)
const completenessMedia = ref<MediaSummary | null>(null)
let completenessRequestId = 0
const backgroundRefreshing = computed(() => Boolean(cacheMeta.value?.refreshing))
const cacheUpdatedLabel = computed(() => {
  if (!cacheMeta.value?.updated_at) return '尚无持久化缓存'
  return `数据更新时间：${cacheMeta.value.updated_at.replace('T', ' ').slice(0, 19)}`
})
let refreshPollTimer: ReturnType<typeof setTimeout> | null = null
let refreshPollScheduled = false

const getErrorMessage = (err: unknown): string => {
  if (typeof err === 'object' && err !== null && 'response' in err) {
    const detail = (err as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
    if (detail) return String(detail)
  }
  return err instanceof Error ? err.message : String(err)
}

const formatBytes = (bytes: number | undefined): string => {
  const value = Number(bytes || 0)
  if (!value) return '—'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let size = value
  let index = 0
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024
    index += 1
  }
  return `${size >= 10 || index === 0 ? size.toFixed(0) : size.toFixed(1)} ${units[index]}`
}

const formatEpisodeNumbers = (numbers: number[] | undefined): string => {
  const sorted = Array.from(new Set((numbers || []).map(Number).filter(Number.isFinite))).sort((a, b) => a - b)
  if (!sorted.length) return ''
  const parts: string[] = []
  let start = sorted[0]
  let previous = sorted[0]
  const pushRange = (from: number, to: number) => {
    if (to > from) parts.push(`E${String(from).padStart(2, '0')}-E${String(to).padStart(2, '0')}`)
    else parts.push(`E${String(from).padStart(2, '0')}`)
  }
  sorted.slice(1).forEach(number => {
    if (number !== previous + 1) {
      pushRange(start, previous)
      start = number
    }
    previous = number
  })
  pushRange(start, previous)
  return parts.join('、')
}

const episodeDetail = (version: VersionSummary): string => {
  const numbers = formatEpisodeNumbers(version.episode_numbers)
  const unparsed = Number(version.unparsed_file_count || 0)
  if (numbers && unparsed) return `${numbers}；另有 ${unparsed} 个文件未识别集号`
  if (numbers) return numbers
  if (unparsed) return `${unparsed} 个文件未识别集号`
  return '集号未识别'
}

const displayName = (item: NetdiskItem): string => item.season_directory_name || item.season_label || item.media?.title || item.name

const filteredItems = computed(() => {
  const query = searchQuery.value.trim().toLowerCase()
  return [...items.value]
    .filter(item => {
      if (!query) return true
      return [item.name, item.media?.title, item.media?.original_name]
        .filter(Boolean)
        .some(value => String(value).toLowerCase().includes(query))
    })
    .filter(item => {
      if (!statusFilter.value) return true
      if (statusFilter.value === 'in_emby') return Boolean(item.targetExists)
      if (statusFilter.value === 'recognized') return item.media?.status === 'recognized'
      if (statusFilter.value === 'unrecognized') return item.media?.status === 'unrecognized'
      return true
    })
    .filter(item => !categoryFilter.value || item.media?.category === categoryFilter.value)
    .sort((a, b) => Number(Boolean(b.isDirectory)) - Number(Boolean(a.isDirectory)) || a.name.localeCompare(b.name, 'zh-CN'))
})

const categories = computed(() => Array.from(new Set(
  items.value.map(item => item.media?.category).filter((value): value is string => Boolean(value)),
)).sort((a, b) => a.localeCompare(b, 'zh-CN')))

const selectedItems = computed(() => items.value.filter(item => selectedPaths.value.has(item.fullPathName)))
const allVisibleSelected = computed({
  get: () => filteredItems.value.length > 0 && filteredItems.value.every(item => selectedPaths.value.has(item.fullPathName)),
  set: (checked: boolean) => {
    const next = new Set(selectedPaths.value)
    filteredItems.value.forEach(item => checked ? next.add(item.fullPathName) : next.delete(item.fullPathName))
    selectedPaths.value = next
  },
})

const breadcrumbs = computed(() => {
  if (!sourceRoot.value || !currentPath.value) return []
  const root = sourceRoot.value.replace(/\/$/, '')
  const relative = currentPath.value.slice(root.length).replace(/^\//, '')
  const parts = relative ? relative.split('/').filter(Boolean) : []
  const result = [{ label: '网盘库', path: sourceRoot.value }]
  let path = root
  parts.forEach(part => {
    path += `/${part}`
    result.push({ label: part, path })
  })
  return result
})

const canGoUp = computed(() => currentPath.value && sourceRoot.value && currentPath.value !== sourceRoot.value)

const toggleSelected = (item: NetdiskItem) => {
  const next = new Set(selectedPaths.value)
  if (next.has(item.fullPathName)) next.delete(item.fullPathName)
  else next.add(item.fullPathName)
  selectedPaths.value = next
}

const clearSelection = () => { selectedPaths.value = new Set() }

const clearRefreshPoll = () => {
  if (refreshPollTimer) {
    clearTimeout(refreshPollTimer)
    refreshPollTimer = null
  }
  refreshPollScheduled = false
}

const scheduleRefreshPoll = (path: string | undefined, view: 'media' | 'directory') => {
  if (refreshPollScheduled || refreshPollTimer || !cacheMeta.value?.refreshing) return
  refreshPollScheduled = true
  refreshPollTimer = setTimeout(() => {
    refreshPollTimer = null
    refreshPollScheduled = false
    void loadLibrary(path, view, false)
  }, 1500)
}

const loadLibrary = async (
  path?: string,
  view: 'media' | 'directory' = viewMode.value,
  forceRefresh = false,
) => {
  const hasDisplayedData = Boolean(currentPath.value) || items.value.length > 0
  loading.value = forceRefresh || !hasDisplayedData
  error.value = ''
  try {
    const params: Record<string, string | boolean> = {
      include_stats: true,
      view,
      refresh: forceRefresh,
    }
    const nextPath = path || currentPath.value
    if (view === 'directory' && nextPath) params.path = nextPath
    const response = await axios.get<LibraryResponse>(`${API_URL}/api/netdisk/library`, { params })
    const data = response.data
    cacheMeta.value = data.cache || null
    currentPath.value = data.path
    viewMode.value = data.view || view
    mediaContext.value = data.media || null
    seasonContext.value = data.season_summary || null
    sourceRoot.value = data.source_root
    targetRoot.value = data.target_root
    targetPath.value = data.target_path
    items.value = data.items || []
    stats.value = data.stats || { items: 0, directories: 0, files: 0, total_size: 0 }
    clearSelection()
    if (!forceRefresh && data.cache?.refreshing) {
      scheduleRefreshPoll(nextPath, view)
    } else if (!data.cache?.refreshing) {
      clearRefreshPoll()
    }
  } catch (err) {
    error.value = getErrorMessage(err)
    ElMessage.error(`加载网盘库失败：${error.value}`)
  } finally {
    loading.value = false
  }
}

const openFolder = (item: NetdiskItem) => {
  if (item.isDirectory) loadLibrary(item.fullPathName, 'directory')
}

const goUp = () => {
  if (!canGoUp.value) return
  const root = sourceRoot.value.replace(/\/$/, '')
  const parent = currentPath.value.replace(/\/$/, '').split('/').slice(0, -1).join('/') || '/'
  const nextPath = parent.length >= root.length ? parent : root
  loadLibrary(nextPath, nextPath === root ? 'media' : 'directory')
}

const movePaths = async (paths: string[]) => {
  if (!paths.length || moving.value) return
  const selected = items.value.filter(item => paths.includes(item.fullPathName))
  const preview = selected.slice(0, 3).map(item => `${item.name} → ${item.targetPath}`).join('\n')
  const suffix = selected.length > 3 ? `\n以及其他 ${selected.length - 3} 项` : ''
  try {
    await ElMessageBox.confirm(
      `将把选中的资源直接移动到正式 Emby 库，原网盘库路径会消失。\n\n${preview}${suffix}`,
      '确认移动到 Emby 库',
      { confirmButtonText: '确认移动', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }

  moving.value = true
  try {
    const response = await axios.post<MoveResult>(`${API_URL}/api/netdisk/move-to-emby`, { source_paths: paths })
    const result = response.data
    if (result.failed) ElMessage.warning(`移动完成：成功 ${result.moved} 项，冲突 ${result.conflicts} 项，失败 ${result.failed} 项`)
    else if (result.conflicts) ElMessage.warning(`移动完成：成功 ${result.moved} 项，跳过冲突 ${result.conflicts} 项`)
    else ElMessage.success(`已移动 ${result.moved} 项到 Emby 库`)
    await loadLibrary(currentPath.value, viewMode.value, true)
  } catch (err) {
    ElMessage.error(`移动失败：${getErrorMessage(err)}`)
  } finally {
    moving.value = false
  }
}

const moveSelected = () => movePaths(selectedItems.value.filter(item => !item.targetExists).map(item => item.fullPathName))

const statusLabel = (item: NetdiskItem): string => {
  if (item.targetExists) return '已在 Emby 库'
  if (item.season_number) return item.season_label || `Season ${item.season_number}`
  if (!item.isDirectory) return '文件'
  return item.media?.status === 'recognized' ? '已识别' : '待识别'
}

const statusClass = (item: NetdiskItem): string => {
  if (item.targetExists) return 'status-done'
  if (item.season_number) return 'status-recognized'
  if (item.media?.status === 'recognized') return 'status-recognized'
  return 'status-pending'
}

const itemSize = (item: NetdiskItem): number | undefined => item.isDirectory ? item.totalSize : item.size

const loadCompleteness = async (media: MediaSummary | null, clearPrevious = false) => {
  if (!media?.tmdb_id) return
  const requestId = ++completenessRequestId
  completenessLoading.value = true
  completenessError.value = ''
  if (clearPrevious) completenessData.value = null
  try {
    const response = await axios.get<CompletenessResponse>(`${API_URL}/api/netdisk/library/completeness`, {
      params: { tmdb_id: media.tmdb_id },
    })
    if (requestId === completenessRequestId) completenessData.value = response.data
  } catch (err) {
    if (requestId === completenessRequestId) completenessError.value = getErrorMessage(err)
  } finally {
    if (requestId === completenessRequestId) completenessLoading.value = false
  }
}

const openCompleteness = (item: NetdiskItem) => {
  if (!item.media?.tmdb_id) return
  completenessMedia.value = item.media
  completenessVisible.value = true
  void loadCompleteness(item.media, true)
}

const refreshCompleteness = () => {
  void loadCompleteness(completenessMedia.value)
}

const closeCompleteness = () => {
  completenessRequestId += 1
  completenessVisible.value = false
  completenessLoading.value = false
}

const completenessStateLabel = (state: string): string => ({
  in_emby: '已在 Emby 库',
  netdisk_waiting_move: '网盘库待移动',
  qb_downloading: 'qB 下载中',
  qb_queued: 'qB 等待下载',
  qb_completed: 'qB 已完成，待转存',
  candidate_approved: '已通过，待投递',
  candidate_pending_review: '候选待审核/复查',
  rule_rejected: '规则拦截',
  submission_uncertain: 'qB 结果待核实',
  missing: '确认缺失',
  unknown: '数据不足，无法判断',
  complete: '已核对完整',
  incomplete: '发现缺集',
  not_aired: '待播出',
}[state] || state)

const completenessStateClass = (state: string): string => ({
  in_emby: 'episode-state-done',
  netdisk_waiting_move: 'episode-state-stored',
  qb_downloading: 'episode-state-active',
  qb_queued: 'episode-state-candidate',
  qb_completed: 'episode-state-active',
  candidate_approved: 'episode-state-candidate',
  candidate_pending_review: 'episode-state-candidate',
  rule_rejected: 'episode-state-muted',
  submission_uncertain: 'episode-state-warning',
  missing: 'episode-state-missing',
  unknown: 'episode-state-unknown',
  complete: 'episode-state-done',
  incomplete: 'episode-state-missing',
  not_aired: 'episode-state-muted',
}[state] || 'episode-state-muted')

const completenessSourceLabel = (source: string): string => ({
  tmdb: 'TMDB 清单',
  rss: 'RSS 历史',
  qb: 'qB 任务',
  netdisk: '网盘库',
  emby: 'Emby 目标库',
}[source] || source)

const completenessSourceFor = (season: CompletenessSeason, source: typeof completenessSourceKeys[number]): CompletenessSource => season.sources[source]

const completenessSourceTime = (source: CompletenessSource): string => {
  if (!source.available) return source.error || '不可用'
  if (!source.updated_at) return '可用'
  return source.updated_at.replace('T', ' ').slice(0, 16)
}

const episodeEvidenceLabel = (evidence: EpisodeEvidence): string => {
  if (evidence.source === 'rss') {
    const state = evidence.status === 'SUBMISSION_UNCERTAIN'
      ? '投递待核实'
      : evidence.decision === 'reject'
        ? '规则拦截'
        : evidence.decision === 'approve'
          ? '已通过规则'
          : '待审核/复查'
    return `${state}${evidence.title ? ` · ${evidence.title}` : ''}${evidence.reason ? ` · ${evidence.reason}` : ''}`
  }
  if (evidence.source === 'qb') {
    const percent = typeof evidence.progress === 'number' ? ` · ${Math.round(evidence.progress * 100)}%` : ''
    const state = evidence.state === 'qb_completed' ? '任务已完成' : evidence.state === 'qb_queued' ? '等待下载' : '正在下载'
    return `${state}${percent}${evidence.title ? ` · ${evidence.title}` : ''}`
  }
  if (evidence.source === 'netdisk' || evidence.source === 'emby') {
    return `${evidence.version || '未标注版本'}${evidence.title ? ` · ${evidence.title}` : ''}`
  }
  return evidence.reason || evidence.title || '已发现证据'
}

const posterUrl = (item: NetdiskItem): string => item.media?.poster_url || item.thumbnailUrl || mediaContext.value?.poster_url || ''

const handlePosterError = (item: NetdiskItem) => {
  if (item.media) item.media.poster_url = ''
  item.thumbnailUrl = null
}

const handleMediaPosterError = () => {
  if (mediaContext.value) mediaContext.value.poster_url = ''
}

onMounted(() => loadLibrary(undefined, 'media'))
onBeforeUnmount(clearRefreshPoll)
</script>

<template>
  <div class="netdisk-page">
    <div class="netdisk-glow glow-a"></div>
    <div class="netdisk-glow glow-b"></div>

    <header class="page-header">
      <div class="title-wrap">
        <div class="title-icon"><HardDrive :size="22" /></div>
        <div>
          <h1>网盘库</h1>
          <p>查看 115 网盘资源，确认后直接移动到正式 Emby 库</p>
          <div class="cache-status">
            <span>{{ cacheUpdatedLabel }}</span>
            <span v-if="backgroundRefreshing" class="cache-status-live">· 后台刷新中</span>
            <span v-if="cacheMeta?.last_error" class="cache-status-error">· 上次刷新失败：{{ cacheMeta.last_error }}</span>
          </div>
        </div>
      </div>
      <div class="header-actions">
        <button class="ghost-btn" type="button" :disabled="loading || backgroundRefreshing" @click="loadLibrary(currentPath, viewMode, true)">
          <RefreshCw :size="15" :class="{ spinning: loading || backgroundRefreshing }" /> 刷新
        </button>
        <button class="primary-btn" type="button" :disabled="!selectedItems.length || moving" @click="moveSelected">
          <MoveRight :size="16" /> 移动选中 <span v-if="selectedItems.length">({{ selectedItems.length }})</span>
        </button>
      </div>
    </header>

    <section class="path-bar">
      <div class="breadcrumbs">
        <button v-for="(crumb, index) in breadcrumbs" :key="crumb.path" type="button" class="crumb" @click="loadLibrary(crumb.path, crumb.path === sourceRoot ? 'media' : 'directory')">
          <span>{{ crumb.label }}</span><ChevronRight v-if="index < breadcrumbs.length - 1" :size="14" />
        </button>
      </div>
      <div class="target-path"><ArrowRight :size="14" /> 目标：{{ targetPath || targetRoot || '未配置' }}</div>
    </section>

    <section v-if="viewMode === 'directory' && mediaContext" class="detail-hero">
      <div class="detail-cover">
        <img v-if="mediaContext.poster_url" :src="mediaContext.poster_url" :alt="mediaContext.title" @error="handleMediaPosterError" />
        <div v-else class="detail-cover-placeholder"><FolderOpen :size="30" /><span>暂无封面</span></div>
      </div>
      <div class="detail-copy">
        <div class="detail-kicker">电视剧<span v-if="mediaContext.category"> · {{ mediaContext.category }}</span></div>
        <h2>{{ mediaContext.title }} <span v-if="mediaContext.year">{{ mediaContext.year }}</span></h2>
        <p class="detail-meta">
          <span v-if="mediaContext.tmdb_id">TMDB {{ mediaContext.tmdb_id }}</span>
          <span v-if="mediaContext.seasons">{{ mediaContext.seasons }} 季</span>
          <span v-if="mediaContext.episodes">{{ mediaContext.episodes }} 集</span>
        </p>
        <div v-if="seasonContext" class="version-summary-list hero-summary">
          <span class="summary-total">{{ seasonContext.directory_name || seasonContext.season_label }} · {{ seasonContext.episode_count }} 集</span>
          <span v-for="version in seasonContext.versions" :key="`${seasonContext.directory_name || seasonContext.season_label}-${version.label}`" class="version-chip" :title="episodeDetail(version)">
            {{ version.label }} {{ version.episode_count }}集 <span class="episode-detail">（{{ episodeDetail(version) }}）</span>
          </span>
          <span v-if="!seasonContext.versions.length" class="version-chip muted">暂无版本标记</span>
        </div>
        <p class="detail-hint">下面列出该剧的 Season 目录；点击具体 Season 后查看视频文件。</p>
      </div>
    </section>

    <section class="stats-row">
      <div class="stat-card"><span class="stat-label">当前项目</span><strong>{{ stats.items }}</strong><small>项</small></div>
      <div class="stat-card"><span class="stat-label">文件夹</span><strong>{{ stats.directories }}</strong><small>个</small></div>
      <div class="stat-card"><span class="stat-label">文件</span><strong>{{ stats.files }}</strong><small>个</small></div>
      <div class="stat-card"><span class="stat-label">估算大小</span><strong>{{ formatBytes(stats.total_size) }}</strong></div>
      <div class="stat-card accent"><span class="stat-label">已选择</span><strong>{{ selectedItems.length }}</strong><small>项待移动</small></div>
    </section>

    <section class="toolbar">
      <div class="toolbar-left">
        <button class="icon-btn" type="button" :disabled="!canGoUp" title="返回上一级" @click="goUp"><ArrowLeft :size="17" /></button>
        <label class="select-all"><input v-model="allVisibleSelected" type="checkbox" /><span>全选当前筛选</span></label>
        <button v-if="selectedItems.length" class="clear-selection" type="button" @click="clearSelection"><X :size="14" /> 清除选择</button>
      </div>
      <div class="filters">
        <div class="search-box"><Search :size="16" /><input v-model="searchQuery" placeholder="搜索资源名称" /></div>
        <select v-model="statusFilter" aria-label="状态筛选">
          <option value="">全部状态</option>
          <option value="recognized">已识别</option>
          <option value="unrecognized">待识别</option>
          <option value="in_emby">已在 Emby 库</option>
        </select>
        <select v-model="categoryFilter" aria-label="分类筛选">
          <option value="">全部分类</option>
          <option v-for="category in categories" :key="category" :value="category">{{ category }}</option>
        </select>
        <SlidersHorizontal :size="17" class="filter-icon" />
      </div>
    </section>

    <div v-if="error" class="error-banner"><span>{{ error }}</span><button type="button" @click="loadLibrary(currentPath, viewMode, true)">重试</button></div>
    <div v-if="loading" class="loading-state"><RefreshCw :size="22" class="spinning" /><span>正在读取网盘库目录…</span></div>
    <div v-else-if="!filteredItems.length" class="empty-state"><FolderOpen :size="42" /><strong>当前目录没有匹配的资源</strong><span>可以切换目录或调整筛选条件</span></div>

    <div v-if="viewMode === 'directory' && mediaContext && !loading && filteredItems.length" class="directory-heading">
      <span>目录内容</span><strong>{{ filteredItems.length }} 项</strong>
    </div>

    <section v-if="!loading && filteredItems.length" class="media-grid">
      <article v-for="item in filteredItems" :key="item.fullPathName" class="media-card" :class="{ selected: selectedPaths.has(item.fullPathName), exists: item.targetExists, clickable: item.isDirectory }" @click="openFolder(item)">
        <div class="poster" :class="{ 'poster-folder': item.isDirectory }">
          <img v-if="posterUrl(item)" :src="posterUrl(item)" :alt="displayName(item)" loading="lazy" @error="handlePosterError(item)" />
          <div v-else class="poster-placeholder"><Folder v-if="item.isDirectory" :size="42" /><File v-else :size="38" /><span>{{ item.isDirectory ? '网盘文件夹' : '媒体文件' }}</span></div>
          <label class="card-check" @click.stop><input type="checkbox" :checked="selectedPaths.has(item.fullPathName)" @change="toggleSelected(item)" /></label>
          <span class="status-pill" :class="statusClass(item)"><Check v-if="item.targetExists" :size="12" />{{ statusLabel(item) }}</span>
        </div>
        <div class="card-body">
          <div class="card-title-row"><h2 :title="displayName(item)">{{ displayName(item) }}</h2><span v-if="item.media?.year" class="year">{{ item.media.year }}</span></div>
          <p class="original-name" :title="item.name">{{ item.name }}</p>
          <div class="meta-row">
            <span v-if="item.media?.category" class="meta-chip">分类：{{ item.media.category }}</span>
            <span v-if="item.media?.tmdb_id" class="meta-chip">TMDB {{ item.media.tmdb_id }}</span>
            <span v-if="item.media?.seasons" class="meta-chip">{{ item.media.seasons }} 季</span>
            <span v-if="item.media?.episodes" class="meta-chip">{{ item.media.episodes }} 集</span>
            <span v-if="item.season_number" class="meta-chip season-chip">{{ item.season_label }}</span>
            <span v-if="item.isDirectory && item.fileCount !== undefined" class="meta-chip">{{ item.fileCount }} 文件</span>
            <span class="meta-chip">大小：{{ formatBytes(itemSize(item)) }}</span>
          </div>
          <div v-if="item.media?.season_summaries?.length" class="season-summary-list">
            <div v-for="(season, seasonIndex) in item.media.season_summaries" :key="`${item.fullPathName}-${season.directory_name || season.season_label}-${seasonIndex}`" class="version-summary-row">
              <span class="summary-season">{{ season.directory_name || season.season_label }} · {{ season.episode_count }}集</span>
              <span v-for="version in season.versions" :key="`${season.season_label}-${version.label}`" class="version-chip" :title="episodeDetail(version)">
                {{ version.label }} {{ version.episode_count }}集 <span class="episode-detail">（{{ episodeDetail(version) }}）</span>
              </span>
              <span v-if="!season.versions.length" class="version-chip muted">暂无版本标记</span>
            </div>
          </div>
          <div v-else-if="item.season_summary" class="season-summary-list">
            <span class="summary-total">{{ item.season_summary.directory_name || item.season_summary.season_label }} · {{ item.season_summary.episode_count }} 集</span>
            <span v-for="version in item.season_summary.versions" :key="`${item.fullPathName}-${version.label}`" class="version-chip" :title="episodeDetail(version)">
              {{ version.label }} {{ version.episode_count }}集 <span class="episode-detail">（{{ episodeDetail(version) }}）</span>
            </span>
            <span v-if="!item.season_summary.versions.length" class="version-chip muted">暂无版本标记</span>
          </div>
          <div class="card-actions">
            <button v-if="item.isDirectory" type="button" class="small-btn" @click.stop="openFolder(item)"><FolderOpen :size="14" />进入目录</button>
            <button v-if="item.isDirectory && item.media?.tmdb_id" type="button" class="small-btn audit-btn" @click.stop="openCompleteness(item)"><Search :size="14" />集数核对</button>
            <button type="button" class="small-btn move-btn" :disabled="Boolean(item.targetExists) || moving" @click.stop="movePaths([item.fullPathName])"><MoveRight :size="14" />{{ item.targetExists ? '已在库内' : '移动到 Emby' }}</button>
          </div>
        </div>
      </article>
    </section>

    <footer class="page-footer"><Sparkles :size="14" /> 网盘库只负责浏览与确认；移动后会保持源目录相对结构</footer>

    <div v-if="completenessVisible" class="completeness-overlay" @click.self="closeCompleteness">
      <section class="completeness-dialog" role="dialog" aria-modal="true" aria-labelledby="completeness-title">
        <header class="completeness-header">
          <div>
            <p>只读对账 · 不会自动下载或移动文件</p>
            <h2 id="completeness-title">{{ completenessMedia?.title || '电视剧' }} · 集数核对</h2>
            <span v-if="completenessMedia?.tmdb_id" class="completeness-tmdb">TMDB {{ completenessMedia.tmdb_id }}</span>
          </div>
          <div class="completeness-actions">
            <button class="ghost-btn" type="button" :disabled="completenessLoading" @click="refreshCompleteness">
              <RefreshCw :size="14" :class="{ spinning: completenessLoading }" />{{ completenessLoading ? '正在核对' : '刷新核对' }}
            </button>
            <button class="icon-btn" type="button" aria-label="关闭集数核对" @click="closeCompleteness"><X :size="17" /></button>
          </div>
        </header>
        <p class="completeness-note">只有 TMDB、qB、网盘库和 Emby 目标库数据都可读时，才会显示“确认缺失”；其他情况显示“数据不足，无法判断”。</p>
        <div v-if="completenessError" class="completeness-error">核对请求失败：{{ completenessError }}</div>
        <div v-if="completenessLoading && !completenessData" class="completeness-loading"><RefreshCw :size="19" class="spinning" />正在读取逐集证据…</div>
        <template v-if="completenessData">
          <div class="completeness-summary" :class="completenessStateClass(completenessData.status)">
            <strong>{{ completenessStateLabel(completenessData.status) }}</strong>
            <span>核对时间：{{ completenessData.generated_at.replace('T', ' ').slice(0, 19) }}</span>
            <span v-if="completenessData.errors.length">{{ completenessData.errors.join('；') }}</span>
          </div>
          <div v-if="!completenessData.seasons.length" class="completeness-empty">暂时没有可展示的 TMDB 正片季清单；请检查 TMDB 配置或稍后刷新。</div>
          <section v-for="season in completenessData.seasons" :key="season.season_number" class="completeness-season">
            <header class="season-check-header">
              <div>
                <h3>Season {{ season.season_number }}</h3>
                <span>{{ season.expected_episode_count }} 集</span>
                <span v-if="season.missing_episode_numbers.length" class="missing-count">确认缺失 {{ season.missing_episode_numbers.length }} 集</span>
              </div>
              <span class="episode-state" :class="completenessStateClass(season.status)">{{ completenessStateLabel(season.status) }}</span>
            </header>
            <div class="source-check-grid">
              <div v-for="source in completenessSourceKeys" :key="source" class="source-check" :class="{ unavailable: !completenessSourceFor(season, source).available }">
                <span>{{ completenessSourceLabel(source) }}</span>
                <strong>{{ completenessSourceTime(completenessSourceFor(season, source)) }}</strong>
              </div>
            </div>
            <section v-for="track in season.group_tracks || []" :key="`${track.version_key}-${track.release_group}`" class="group-track">
              <div class="group-track-heading">
                <strong>{{ track.version_key }} · {{ track.release_group }}</strong>
                <span class="episode-state" :class="completenessStateClass(track.status)">{{ completenessStateLabel(track.status) }}</span>
                <span v-if="track.lock_state !== 'SUBMITTED'" class="episode-state episode-state-warning">qB 投递待确认</span>
                <span v-if="track.missing_episode_numbers.length" class="missing-count">同组缺集 E{{ track.missing_episode_numbers.map(number => String(number).padStart(2, '0')).join('、E') }}</span>
              </div>
              <div v-if="track.uncovered_episode_numbers.length" class="group-track-gaps">
                <span v-for="episode in track.episodes.filter(item => track.uncovered_episode_numbers.includes(item.episode_number))" :key="episode.episode_number" :class="completenessStateClass(episode.state)">
                  E{{ String(episode.episode_number).padStart(2, '0') }} · {{ episode.reason }}
                </span>
              </div>
            </section>
            <div class="episode-check-list">
              <article v-for="episode in season.episodes" :key="episode.episode_number" class="episode-check-row" :class="completenessStateClass(episode.state)">
                <div class="episode-check-main">
                  <strong>E{{ String(episode.episode_number).padStart(2, '0') }}</strong>
                  <span class="episode-name">{{ episode.name || '—' }}</span>
                  <span class="episode-air-date">{{ episode.air_date || '播出日期未知' }}</span>
                  <span class="episode-state" :class="completenessStateClass(episode.state)">{{ completenessStateLabel(episode.state) }}</span>
                </div>
                <p class="episode-reason">{{ episode.reason }}</p>
                <ul v-if="episode.evidence.length" class="episode-evidence">
                  <li v-for="(evidence, evidenceIndex) in episode.evidence" :key="`${evidence.source}-${evidenceIndex}`">
                    <span>{{ completenessSourceLabel(evidence.source) }}</span>{{ episodeEvidenceLabel(evidence) }}
                  </li>
                </ul>
              </article>
            </div>
          </section>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.netdisk-page { position: relative; min-height: 100%; padding: 24px 28px 42px; color: #e5edf9; overflow: hidden; }
.netdisk-glow { position: fixed; width: 460px; height: 460px; border-radius: 50%; pointer-events: none; filter: blur(4px); opacity: .45; }
.glow-a { top: -220px; right: 4%; background: radial-gradient(circle, rgba(56, 189, 248, .16), transparent 68%); }
.glow-b { bottom: -220px; left: 8%; background: radial-gradient(circle, rgba(99, 102, 241, .13), transparent 68%); }
.page-header, .path-bar, .detail-hero, .toolbar, .stats-row, .directory-heading, .media-grid, .page-footer { position: relative; z-index: 1; max-width: 1500px; margin-left: auto; margin-right: auto; }
.page-header { display: flex; align-items: center; justify-content: space-between; gap: 20px; padding: 4px 0 20px; }
.title-wrap { display: flex; align-items: center; gap: 14px; }
.title-icon { display: grid; place-items: center; width: 48px; height: 48px; border-radius: 15px; color: #a5f3fc; background: linear-gradient(145deg, rgba(14, 116, 144, .55), rgba(30, 64, 175, .35)); border: 1px solid rgba(103, 232, 249, .28); box-shadow: 0 12px 32px rgba(8, 47, 73, .35); }
h1 { margin: 0; font-size: 25px; letter-spacing: .02em; font-weight: 800; color: #f8fbff; }
.title-wrap p { margin: 5px 0 0; color: #8190a9; font-size: 12px; letter-spacing: .03em; }
.cache-status { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 5px; color: #71819a; font-size: 10px; }
.cache-status-live { color: #67e8f9; }
.cache-status-error { color: #fca5a5; }
.header-actions, .toolbar-left, .filters { display: flex; align-items: center; gap: 10px; }
button { font: inherit; cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: .48; }
.ghost-btn, .primary-btn, .icon-btn, .small-btn, .clear-selection { display: inline-flex; align-items: center; justify-content: center; gap: 7px; border-radius: 9px; transition: .18s ease; }
.ghost-btn { padding: 9px 13px; color: #c9d5e9; background: rgba(15, 23, 42, .78); border: 1px solid rgba(148, 163, 184, .2); }
.ghost-btn:hover { border-color: rgba(125, 211, 252, .55); color: #e0f2fe; }
.primary-btn { padding: 10px 15px; color: #071521; background: linear-gradient(135deg, #67e8f9, #60a5fa); border: 0; font-weight: 750; box-shadow: 0 10px 24px rgba(14, 165, 233, .22); }
.primary-btn:hover { transform: translateY(-1px); box-shadow: 0 14px 28px rgba(14, 165, 233, .3); }
.path-bar { display: flex; align-items: center; justify-content: space-between; gap: 18px; padding: 12px 15px; margin-bottom: 16px; border: 1px solid rgba(148, 163, 184, .14); border-radius: 13px; background: rgba(15, 23, 42, .68); }
.breadcrumbs { display: flex; align-items: center; min-width: 0; overflow: auto; }
.crumb { display: inline-flex; align-items: center; gap: 3px; white-space: nowrap; color: #91a3bd; border: 0; background: transparent; padding: 4px 2px; font-size: 12px; }
.crumb:hover { color: #bae6fd; }
.crumb:last-child { color: #f1f5f9; font-weight: 650; }
.target-path { display: inline-flex; align-items: center; gap: 6px; color: #71819d; max-width: 50%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 11px; }
.target-path svg { color: #60a5fa; flex: none; }
.detail-hero { display: flex; align-items: center; gap: 18px; min-height: 142px; padding: 14px 17px; margin-bottom: 16px; border: 1px solid rgba(103, 232, 249, .22); border-radius: 15px; background: linear-gradient(110deg, rgba(8, 47, 73, .58), rgba(15, 23, 42, .76) 58%); box-shadow: 0 18px 38px rgba(2, 6, 23, .2); }
.detail-cover { width: 88px; height: 116px; flex: none; overflow: hidden; border-radius: 9px; background: linear-gradient(145deg, #1e3a5f, #172554); }
.detail-cover img { width: 100%; height: 100%; object-fit: cover; display: block; }
.detail-cover-placeholder { display: flex; align-items: center; justify-content: center; flex-direction: column; gap: 6px; width: 100%; height: 100%; color: #7dd3fc; font-size: 10px; }
.detail-copy { min-width: 0; }
.detail-kicker { color: #67e8f9; font-size: 11px; letter-spacing: .12em; text-transform: uppercase; }
.detail-copy h2 { margin: 8px 0 8px; color: #f8fafc; font-size: 22px; font-weight: 800; }
.detail-copy h2 span { margin-left: 8px; color: #7dd3fc; font-size: 13px; font-weight: 650; }
.detail-meta { display: flex; flex-wrap: wrap; gap: 8px; margin: 0; color: #b7c7db; font-size: 12px; }
.detail-meta span { padding: 4px 8px; border-radius: 999px; border: 1px solid rgba(148, 163, 184, .18); background: rgba(15, 23, 42, .45); }
.version-summary-list { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; margin-top: 8px; color: #b7c7db; font-size: 10px; }
.version-summary-row { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; width: 100%; }
.summary-total, .summary-season { color: #8fdcf1; font-weight: 700; }
.summary-season { min-width: 58px; }
.version-chip { padding: 3px 6px; color: #c4f1fb; border: 1px solid rgba(34, 211, 238, .24); border-radius: 5px; background: rgba(8, 47, 73, .38); white-space: normal; line-height: 1.45; }
.episode-detail { color: #d7f7fc; }
.group-track { margin: 8px 0 12px; padding: 10px; border: 1px solid rgba(103, 232, 249, .18); border-radius: 8px; background: rgba(8, 47, 73, .18); }
.group-track-heading, .group-track-gaps { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
.group-track-heading strong { color: #a5f3fc; font-size: 12px; }
.group-track-gaps { margin-top: 7px; }
.group-track-gaps span { padding: 4px 7px; border: 1px solid rgba(148, 163, 184, .18); border-radius: 6px; color: #cbd5e1; font-size: 10px; }
.version-chip.muted { color: #94a3b8; border-color: rgba(148, 163, 184, .16); background: rgba(30, 41, 59, .42); }
.hero-summary { margin-top: 9px; }
.detail-hint { margin: 11px 0 0; color: #8292aa; font-size: 11px; }
.stats-row { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; margin-bottom: 17px; }
.stat-card { min-height: 73px; display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; padding: 13px 15px; border-radius: 13px; border: 1px solid rgba(148, 163, 184, .13); background: linear-gradient(150deg, rgba(30, 41, 59, .75), rgba(15, 23, 42, .66)); }
.stat-label { display: block; width: 100%; color: #8290a7; font-size: 11px; }
.stat-card strong { color: #f8fafc; font-size: 21px; line-height: 1; }
.stat-card small { color: #71819a; font-size: 11px; }
.stat-card.accent { border-color: rgba(34, 211, 238, .25); background: linear-gradient(150deg, rgba(8, 47, 73, .68), rgba(15, 23, 42, .72)); }
.stat-card.accent strong { color: #67e8f9; }
.toolbar { display: flex; justify-content: space-between; gap: 15px; flex-wrap: wrap; padding: 12px 0; }
.icon-btn { width: 34px; height: 32px; color: #b5c3d8; background: rgba(30, 41, 59, .8); border: 1px solid rgba(148, 163, 184, .2); }
.icon-btn:hover:not(:disabled) { color: #e0f2fe; border-color: rgba(103, 232, 249, .42); }
.select-all { display: inline-flex; align-items: center; gap: 7px; color: #a7b6cb; font-size: 12px; user-select: none; }
input[type='checkbox'] { accent-color: #38bdf8; width: 15px; height: 15px; }
.clear-selection { border: 0; background: transparent; color: #7dd3fc; font-size: 12px; padding: 6px; }
.search-box { display: flex; align-items: center; gap: 7px; min-width: 210px; padding: 7px 10px; color: #71819a; background: rgba(15, 23, 42, .76); border: 1px solid rgba(148, 163, 184, .19); border-radius: 8px; }
.search-box input { min-width: 0; width: 100%; color: #e2e8f0; background: transparent; border: 0; outline: 0; font-size: 12px; }
.search-box input::placeholder { color: #60708a; }
select { height: 32px; padding: 0 10px; color: #b8c6d9; background: rgba(15, 23, 42, .76); border: 1px solid rgba(148, 163, 184, .19); border-radius: 8px; outline: 0; font-size: 12px; }
select:focus { border-color: rgba(103, 232, 249, .55); }
.filter-icon { color: #667791; }
.directory-heading { display: flex; align-items: baseline; gap: 10px; padding: 2px 0 10px; color: #cbd5e1; font-size: 14px; }
.directory-heading strong { color: #67e8f9; font-size: 11px; font-weight: 600; }
.error-banner { position: relative; z-index: 1; display: flex; justify-content: space-between; gap: 10px; max-width: 1500px; margin: 10px auto; padding: 10px 13px; color: #fecaca; background: rgba(127, 29, 29, .32); border: 1px solid rgba(248, 113, 113, .32); border-radius: 9px; font-size: 12px; }
.error-banner button { border: 0; color: #fecaca; background: transparent; text-decoration: underline; }
.loading-state, .empty-state { position: relative; z-index: 1; display: flex; align-items: center; justify-content: center; gap: 10px; min-height: 280px; color: #8493aa; flex-direction: column; }
.empty-state strong { color: #cbd5e1; font-size: 14px; }
.empty-state span { font-size: 12px; }
.media-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(285px, 1fr)); gap: 16px; }
.media-card { overflow: hidden; border: 1px solid rgba(148, 163, 184, .14); border-radius: 16px; background: linear-gradient(155deg, rgba(30, 41, 59, .83), rgba(15, 23, 42, .88)); box-shadow: 0 16px 30px rgba(2, 6, 23, .2); transition: transform .2s ease, border-color .2s ease, box-shadow .2s ease; }
.media-card.clickable { cursor: pointer; }
.media-card:hover { transform: translateY(-3px); border-color: rgba(125, 211, 252, .37); box-shadow: 0 20px 38px rgba(2, 6, 23, .38); }
.media-card.selected { border-color: rgba(103, 232, 249, .8); box-shadow: 0 0 0 1px rgba(103, 232, 249, .25), 0 20px 38px rgba(8, 47, 73, .3); }
.media-card.exists { opacity: .72; }
.poster { position: relative; height: 166px; overflow: hidden; background: #111b2f; }
.poster img { width: 100%; height: 100%; object-fit: cover; display: block; filter: saturate(.88); }
.poster::after { content: ''; position: absolute; inset: 0; background: linear-gradient(180deg, rgba(2, 6, 23, .12), transparent 45%, rgba(2, 6, 23, .67)); pointer-events: none; }
.poster-folder { background: radial-gradient(circle at 24% 24%, rgba(34, 211, 238, .18), transparent 34%), linear-gradient(145deg, #16243d, #111827 65%, #172554); }
.poster-placeholder { position: absolute; inset: 0; z-index: 1; display: flex; align-items: center; justify-content: center; flex-direction: column; gap: 8px; color: #86a3c6; }
.poster-placeholder span { color: #71819a; font-size: 11px; }
.card-check { position: absolute; z-index: 2; top: 11px; left: 11px; display: grid; place-items: center; width: 27px; height: 27px; border-radius: 8px; background: rgba(2, 6, 23, .6); border: 1px solid rgba(226, 232, 240, .28); backdrop-filter: blur(8px); }
.card-check input { margin: 0; width: 14px; height: 14px; }
.status-pill { position: absolute; z-index: 2; right: 11px; bottom: 11px; display: inline-flex; align-items: center; gap: 4px; padding: 5px 8px; border-radius: 999px; font-size: 10px; font-weight: 700; backdrop-filter: blur(8px); }
.status-done { color: #bbf7d0; background: rgba(20, 83, 45, .75); border: 1px solid rgba(74, 222, 128, .28); }
.status-recognized { color: #bae6fd; background: rgba(7, 89, 133, .72); border: 1px solid rgba(56, 189, 248, .28); }
.status-pending { color: #cbd5e1; background: rgba(51, 65, 85, .76); border: 1px solid rgba(148, 163, 184, .25); }
.card-body { padding: 14px 15px 15px; }
.card-title-row { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.card-title-row h2 { overflow: hidden; margin: 0; color: #f1f5f9; font-size: 15px; font-weight: 750; white-space: nowrap; text-overflow: ellipsis; }
.year { flex: none; color: #7dd3fc; font-size: 11px; }
.original-name { overflow: hidden; margin: 5px 0 11px; color: #71819a; font-size: 11px; white-space: nowrap; text-overflow: ellipsis; }
.meta-row { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; min-height: 27px; color: #93a4bd; font-size: 10px; }
.meta-chip { max-width: 100%; padding: 4px 6px; color: #aabbd0; border: 1px solid rgba(148, 163, 184, .14); border-radius: 5px; background: rgba(15, 23, 42, .45); white-space: normal; overflow-wrap: anywhere; }
.meta-chip.season-chip { color: #bae6fd; border-color: rgba(56, 189, 248, .24); background: rgba(7, 89, 133, .25); }
.season-summary-list { max-height: 126px; overflow: auto; padding-right: 3px; }
.season-summary-list .version-summary-row { padding: 3px 0; }
.card-actions { display: flex; gap: 8px; padding-top: 13px; margin-top: 11px; border-top: 1px solid rgba(148, 163, 184, .11); }
.small-btn { flex: 1; padding: 7px 8px; color: #9fb0c7; background: rgba(30, 41, 59, .68); border: 1px solid rgba(148, 163, 184, .16); font-size: 11px; }
.small-btn:hover:not(:disabled) { color: #e0f2fe; border-color: rgba(125, 211, 252, .45); }
.small-btn.audit-btn { color: #bae6fd; border-color: rgba(56, 189, 248, .22); background: rgba(12, 74, 110, .24); }
.small-btn.move-btn { color: #a5f3fc; border-color: rgba(34, 211, 238, .22); background: rgba(8, 47, 73, .35); }
.completeness-overlay { position: fixed; z-index: 30; inset: 0; display: flex; align-items: center; justify-content: center; padding: 22px; background: rgba(2, 6, 23, .76); backdrop-filter: blur(7px); }
.completeness-dialog { width: min(1060px, 100%); max-height: min(92vh, 940px); overflow: auto; padding: 22px; border: 1px solid rgba(103, 232, 249, .25); border-radius: 18px; color: #e2e8f0; background: linear-gradient(155deg, #172338, #0d1729 65%); box-shadow: 0 30px 90px rgba(0, 0, 0, .48); }
.completeness-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; padding-bottom: 15px; border-bottom: 1px solid rgba(148, 163, 184, .14); }
.completeness-header p { margin: 0 0 5px; color: #67e8f9; font-size: 10px; letter-spacing: .1em; }
.completeness-header h2 { margin: 0 0 5px; color: #f8fafc; font-size: 20px; }
.completeness-tmdb { color: #93a4bd; font-size: 11px; }
.completeness-actions { display: flex; align-items: center; gap: 8px; }
.completeness-note { margin: 12px 0; color: #8ea0ba; font-size: 11px; line-height: 1.6; }
.completeness-error { margin: 10px 0; padding: 10px 12px; color: #fecaca; border: 1px solid rgba(248, 113, 113, .25); border-radius: 8px; background: rgba(127, 29, 29, .22); font-size: 12px; }
.completeness-loading, .completeness-empty { display: flex; align-items: center; justify-content: center; gap: 9px; min-height: 150px; color: #91a3bd; font-size: 12px; }
.completeness-summary { display: flex; align-items: baseline; flex-wrap: wrap; gap: 10px; margin: 12px 0; padding: 10px 12px; border: 1px solid rgba(148, 163, 184, .16); border-radius: 9px; background: rgba(15, 23, 42, .62); }
.completeness-summary strong { color: #cbd5e1; font-size: 12px; }
.completeness-summary span { color: #8493aa; font-size: 10px; }
.completeness-season { padding: 13px 0; border-top: 1px solid rgba(148, 163, 184, .12); }
.season-check-header { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 9px; }
.season-check-header > div { display: flex; align-items: baseline; flex-wrap: wrap; gap: 9px; }
.season-check-header h3 { margin: 0; color: #e0f2fe; font-size: 15px; }
.season-check-header > div > span { color: #8190a9; font-size: 11px; }
.season-check-header .missing-count { color: #fca5a5; }
.source-check-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 7px; margin-bottom: 10px; }
.source-check { min-width: 0; display: flex; flex-direction: column; gap: 4px; padding: 7px 8px; border: 1px solid rgba(74, 222, 128, .15); border-radius: 7px; background: rgba(20, 83, 45, .12); }
.source-check span { color: #a8b7cc; font-size: 10px; }
.source-check strong { overflow: hidden; color: #86efac; font-size: 9px; font-weight: 550; text-overflow: ellipsis; white-space: nowrap; }
.source-check.unavailable { border-color: rgba(248, 113, 113, .2); background: rgba(127, 29, 29, .12); }
.source-check.unavailable strong { color: #fca5a5; }
.episode-check-list { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px; }
.episode-check-row { min-width: 0; padding: 9px 10px; border: 1px solid rgba(148, 163, 184, .13); border-radius: 8px; background: rgba(15, 23, 42, .42); }
.episode-check-main { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
.episode-check-main > strong { color: #c4f1fb; font-size: 11px; }
.episode-name { overflow: hidden; flex: 1; min-width: 70px; color: #cad5e4; font-size: 11px; text-overflow: ellipsis; white-space: nowrap; }
.episode-air-date { color: #667791; font-size: 9px; }
.episode-state { display: inline-flex; flex: none; align-items: center; padding: 3px 6px; border: 1px solid transparent; border-radius: 999px; font-size: 9px; line-height: 1.2; white-space: nowrap; }
.episode-state-done { color: #bbf7d0 !important; border-color: rgba(74, 222, 128, .22) !important; background: rgba(20, 83, 45, .25) !important; }
.episode-state-stored { color: #a5f3fc !important; border-color: rgba(34, 211, 238, .2) !important; background: rgba(8, 47, 73, .3) !important; }
.episode-state-active { color: #bfdbfe !important; border-color: rgba(96, 165, 250, .23) !important; background: rgba(30, 64, 175, .22) !important; }
.episode-state-candidate { color: #fde68a !important; border-color: rgba(250, 204, 21, .2) !important; background: rgba(113, 63, 18, .22) !important; }
.episode-state-warning { color: #fdba74 !important; border-color: rgba(251, 146, 60, .24) !important; background: rgba(124, 45, 18, .22) !important; }
.episode-state-missing { color: #fecaca !important; border-color: rgba(248, 113, 113, .28) !important; background: rgba(127, 29, 29, .27) !important; }
.episode-state-unknown { color: #cbd5e1 !important; border-color: rgba(148, 163, 184, .22) !important; background: rgba(51, 65, 85, .38) !important; }
.episode-state-muted { color: #a8b2c2 !important; border-color: rgba(148, 163, 184, .18) !important; background: rgba(51, 65, 85, .28) !important; }
.episode-reason { margin: 5px 0 0; color: #8493aa; font-size: 10px; line-height: 1.5; }
.episode-evidence { margin: 5px 0 0; padding: 0; list-style: none; }
.episode-evidence li { display: flex; gap: 6px; margin-top: 3px; color: #93a4bd; font-size: 9px; line-height: 1.45; overflow-wrap: anywhere; }
.episode-evidence li span { flex: none; color: #67e8f9; }
.page-footer { display: flex; align-items: center; justify-content: center; gap: 6px; padding: 25px 0 0; color: #566782; font-size: 11px; }
.page-footer svg { color: #67e8f9; }
.spinning { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@media (max-width: 900px) {
  .netdisk-page { padding: 18px 14px 30px; }
  .page-header, .path-bar { align-items: flex-start; flex-direction: column; }
  .header-actions { width: 100%; }
  .header-actions button { flex: 1; }
  .detail-hero { align-items: flex-start; }
  .completeness-overlay { padding: 8px; }
  .completeness-dialog { max-height: 96vh; padding: 15px; border-radius: 13px; }
  .completeness-header { flex-direction: column; }
  .completeness-actions { width: 100%; justify-content: flex-end; }
  .source-check-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .episode-check-list { grid-template-columns: 1fr; }
  .target-path { max-width: 100%; }
  .stats-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .stat-card:last-child { grid-column: span 2; }
  .toolbar, .filters { width: 100%; }
  .filters { flex-wrap: wrap; }
  .search-box { flex: 1; }
  select { flex: 1; }
}
</style>
