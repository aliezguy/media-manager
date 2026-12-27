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
  KeyRound,
  Layers,
  MoveRight,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sparkles,
  X,
} from 'lucide-vue-next'
import VersionCleanupWorkspace from './version-cleanup/VersionCleanupWorkspace.vue'
import VersionCleanupRecords from './version-cleanup/VersionCleanupRecords.vue'
import VersionCleanupRules from './version-cleanup/VersionCleanupRules.vue'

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

// ==================== 版本清理与补全管理工作区切换 ====================
const activeWorkspaceTab = ref<'browse' | 'cleanup' | 'records' | 'rules'>('browse')
const cleanupAdminKey = ref('')
const cleanupInitialFilter = ref<{ query?: string; tmdb_id?: number | null; season_number?: number | null } | null>(null)

const openVersionAnalysis = (item: NetdiskItem) => {
  cleanupInitialFilter.value = {
    query: item.media?.title || item.name,
    tmdb_id: item.media?.tmdb_id ?? null,
    season_number: item.season_number ?? null,
  }
  activeWorkspaceTab.value = 'cleanup'
}

onMounted(() => loadLibrary(undefined, 'media'))
onBeforeUnmount(clearRefreshPoll)
</script>

<template>
  <div class="netdisk-page">
    <header class="cinema-header netdisk-header">
      <div class="title-wrap">
        <div class="title-icon"><HardDrive :size="18" /></div>
        <div class="cinema-header-title-group">
          <div class="cinema-header-title-row">
            <h1 class="cinema-title">网盘库</h1>
            <span class="cinema-pill cache-pill cinema-nums">
              <span class="cache-dot" :class="{ live: backgroundRefreshing, error: Boolean(cacheMeta?.last_error) }"></span>
              <span>{{ cacheUpdatedLabel }}</span>
              <span v-if="backgroundRefreshing" class="cache-status-live">· 后台刷新中</span>
              <span v-if="cacheMeta?.last_error" class="cache-status-error">· 刷新失败：{{ cacheMeta.last_error }}</span>
            </span>
          </div>
          <p class="cinema-subtitle">查看 115 网盘资源，确认后直接移动到正式 Emby 库</p>
        </div>
      </div>
      <div class="cinema-header-actions">
        <template v-if="activeWorkspaceTab === 'browse'">
          <button class="cinema-btn" type="button" :disabled="loading || backgroundRefreshing" @click="loadLibrary(currentPath, viewMode, true)">
            <RefreshCw :size="14" :class="{ spinning: loading || backgroundRefreshing }" />
            <span>刷新</span>
          </button>
          <button class="cinema-btn cinema-btn--primary cinema-nums" type="button" :disabled="!selectedItems.length || moving" @click="moveSelected">
            <MoveRight :size="15" />
            <span>移动选中</span>
            <span v-if="selectedItems.length" class="btn-count">{{ selectedItems.length }}</span>
          </button>
        </template>
        <div v-else class="vc-key-box">
          <KeyRound :size="14" />
          <input
            v-model="cleanupAdminKey"
            type="password"
            placeholder="自动化管理密钥（写操作鉴权）"
            aria-label="自动化管理密钥"
            class="vc-key-input"
          />
        </div>
      </div>
    </header>

    <div class="netdisk-content">
      <nav class="workspace-tabs" aria-label="网盘媒体库功能切换">
        <button type="button" class="ws-tab" :class="{ active: activeWorkspaceTab === 'browse' }" @click="activeWorkspaceTab = 'browse'">
          资源浏览
        </button>
        <button type="button" class="ws-tab" :class="{ active: activeWorkspaceTab === 'cleanup' }" @click="activeWorkspaceTab = 'cleanup'">
          版本清理
        </button>
        <button type="button" class="ws-tab" :class="{ active: activeWorkspaceTab === 'records' }" @click="activeWorkspaceTab = 'records'">
          清理记录
        </button>
        <button type="button" class="ws-tab" :class="{ active: activeWorkspaceTab === 'rules' }" @click="activeWorkspaceTab = 'rules'">
          规则设置
        </button>
      </nav>

      <VersionCleanupWorkspace
        v-if="activeWorkspaceTab === 'cleanup'"
        :admin-key="cleanupAdminKey"
        :initial-filter="cleanupInitialFilter"
      />
      <VersionCleanupRecords
        v-else-if="activeWorkspaceTab === 'records'"
        :admin-key="cleanupAdminKey"
      />
      <VersionCleanupRules
        v-else-if="activeWorkspaceTab === 'rules'"
        :admin-key="cleanupAdminKey"
      />

      <template v-else>
      <section class="path-bar cinema-panel">
        <nav class="breadcrumbs" aria-label="目录路径">
          <button
            v-for="(crumb, index) in breadcrumbs"
            :key="crumb.path"
            type="button"
            class="crumb"
            @click="loadLibrary(crumb.path, crumb.path === sourceRoot ? 'media' : 'directory')"
          >
            <span>{{ crumb.label }}</span>
            <ChevronRight v-if="index < breadcrumbs.length - 1" :size="13" class="crumb-sep" />
          </button>
        </nav>
        <div class="target-path cinema-mono" :title="targetPath || targetRoot || '未配置'">
          <ArrowRight :size="13" />
          <span>目标：{{ targetPath || targetRoot || '未配置' }}</span>
        </div>
      </section>

      <section v-if="viewMode === 'directory' && mediaContext" class="detail-hero cinema-panel">
        <div class="detail-cover">
          <img v-if="mediaContext.poster_url" :src="mediaContext.poster_url" :alt="mediaContext.title" @error="handleMediaPosterError" />
          <div v-else class="detail-cover-placeholder"><FolderOpen :size="26" /><span>暂无封面</span></div>
        </div>
        <div class="detail-copy">
          <div class="detail-kicker">电视剧<span v-if="mediaContext.category"> · {{ mediaContext.category }}</span></div>
          <h2>{{ mediaContext.title }}<span v-if="mediaContext.year" class="cinema-nums">{{ mediaContext.year }}</span></h2>
          <p class="detail-meta cinema-nums">
            <span v-if="mediaContext.tmdb_id" class="cinema-mono">TMDB {{ mediaContext.tmdb_id }}</span>
            <span v-if="mediaContext.seasons">{{ mediaContext.seasons }} 季</span>
            <span v-if="mediaContext.episodes">{{ mediaContext.episodes }} 集</span>
          </p>
          <div v-if="seasonContext" class="version-summary-list hero-summary cinema-nums">
            <span class="summary-total">{{ seasonContext.directory_name || seasonContext.season_label }} · {{ seasonContext.episode_count }} 集</span>
            <span
              v-for="version in seasonContext.versions"
              :key="`${seasonContext.directory_name || seasonContext.season_label}-${version.label}`"
              class="version-chip"
              :title="episodeDetail(version)"
            >
              <span>{{ version.label }} {{ version.episode_count }}集</span>
              <span class="episode-detail cinema-mono">（{{ episodeDetail(version) }}）</span>
            </span>
            <span v-if="!seasonContext.versions.length" class="version-chip muted">暂无版本标记</span>
          </div>
          <p class="detail-hint">下面列出该剧的 Season 目录；点击具体 Season 后查看视频文件。</p>
        </div>
      </section>

      <section class="stats-row">
        <div class="cinema-stat stat-card">
          <span class="stat-label">当前项目</span>
          <div class="stat-value-row cinema-nums"><strong>{{ stats.items }}</strong><small>项</small></div>
        </div>
        <div class="cinema-stat stat-card">
          <span class="stat-label">文件夹</span>
          <div class="stat-value-row cinema-nums"><strong>{{ stats.directories }}</strong><small>个</small></div>
        </div>
        <div class="cinema-stat stat-card">
          <span class="stat-label">文件</span>
          <div class="stat-value-row cinema-nums"><strong>{{ stats.files }}</strong><small>个</small></div>
        </div>
        <div class="cinema-stat stat-card">
          <span class="stat-label">估算大小</span>
          <div class="stat-value-row cinema-nums"><strong>{{ formatBytes(stats.total_size) }}</strong></div>
        </div>
        <div class="cinema-stat stat-card" :class="{ 'stat-card--selected': selectedItems.length > 0 }">
          <span class="stat-label">已选择</span>
          <div class="stat-value-row cinema-nums"><strong>{{ selectedItems.length }}</strong><small>项待移动</small></div>
        </div>
      </section>

      <section class="toolbar cinema-toolbar">
        <div class="toolbar-left">
          <button class="cinema-icon-btn" type="button" :disabled="!canGoUp" title="返回上一级" @click="goUp">
            <ArrowLeft :size="16" />
          </button>
          <label class="select-all">
            <input v-model="allVisibleSelected" type="checkbox" />
            <span>全选当前筛选</span>
          </label>
          <button v-if="selectedItems.length" class="clear-selection cinema-nums" type="button" @click="clearSelection">
            <X :size="13" />
            <span>清除已选 ({{ selectedItems.length }})</span>
          </button>
        </div>
        <div class="filters">
          <div class="search-box">
            <Search :size="15" />
            <input v-model="searchQuery" placeholder="搜索资源名称" />
          </div>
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
          <SlidersHorizontal :size="15" class="filter-icon" />
        </div>
      </section>

      <div v-if="error" class="error-banner">
        <span>{{ error }}</span>
        <button type="button" @click="loadLibrary(currentPath, viewMode, true)">重试</button>
      </div>
      <div v-if="loading" class="loading-state">
        <RefreshCw :size="20" class="spinning" />
        <span>正在读取网盘库目录…</span>
      </div>
      <div v-else-if="!filteredItems.length" class="empty-state cinema-panel">
        <FolderOpen :size="36" />
        <strong>当前目录没有匹配的资源</strong>
        <span>可以切换目录或调整筛选条件</span>
      </div>

      <div v-if="viewMode === 'directory' && mediaContext && !loading && filteredItems.length" class="directory-heading cinema-nums">
        <span>目录内容</span>
        <strong class="cinema-pill">{{ filteredItems.length }} 项</strong>
      </div>

      <section v-if="!loading && filteredItems.length" class="media-grid">
        <article
          v-for="item in filteredItems"
          :key="item.fullPathName"
          class="media-card"
          :class="{ selected: selectedPaths.has(item.fullPathName), exists: item.targetExists, clickable: item.isDirectory }"
          @click="openFolder(item)"
        >
          <div class="poster" :class="{ 'poster-folder': item.isDirectory, 'poster-file': !item.isDirectory }">
            <img v-if="posterUrl(item)" :src="posterUrl(item)" :alt="displayName(item)" loading="lazy" @error="handlePosterError(item)" />
            <div v-else class="poster-placeholder">
              <Folder v-if="item.isDirectory" :size="38" />
              <File v-else :size="34" />
              <span>{{ item.isDirectory ? '网盘文件夹' : '媒体文件' }}</span>
            </div>
            <label class="card-check" @click.stop>
              <input type="checkbox" :checked="selectedPaths.has(item.fullPathName)" @change="toggleSelected(item)" />
            </label>
            <span class="status-pill" :class="statusClass(item)">
              <Check v-if="item.targetExists" :size="11" />
              <span>{{ statusLabel(item) }}</span>
            </span>
            <div class="poster-overlay">
              <div class="card-title-row">
                <h2 :title="displayName(item)">{{ displayName(item) }}</h2>
                <span v-if="item.media?.year" class="year cinema-nums">{{ item.media.year }}</span>
              </div>
              <p class="original-name" :title="item.name">{{ item.name }}</p>
            </div>
          </div>

          <div class="card-body">
            <div class="meta-row cinema-nums">
              <span v-if="item.media?.category" class="meta-chip">{{ item.media.category }}</span>
              <span v-if="item.media?.tmdb_id" class="meta-chip cinema-mono">TMDB {{ item.media.tmdb_id }}</span>
              <span v-if="item.media?.seasons" class="meta-chip">{{ item.media.seasons }} 季</span>
              <span v-if="item.media?.episodes" class="meta-chip">{{ item.media.episodes }} 集</span>
              <span v-if="item.season_number" class="meta-chip season-chip">{{ item.season_label }}</span>
              <span v-if="item.isDirectory && item.fileCount !== undefined" class="meta-chip">{{ item.fileCount }} 文件</span>
              <span class="meta-chip">{{ formatBytes(itemSize(item)) }}</span>
            </div>

            <div v-if="item.media?.season_summaries?.length" class="season-summary-list cinema-nums">
              <div
                v-for="(season, seasonIndex) in item.media.season_summaries"
                :key="`${item.fullPathName}-${season.directory_name || season.season_label}-${seasonIndex}`"
                class="version-summary-row"
              >
                <span class="summary-season">{{ season.directory_name || season.season_label }} · {{ season.episode_count }}集</span>
                <span
                  v-for="version in season.versions"
                  :key="`${season.season_label}-${version.label}`"
                  class="version-chip"
                  :title="episodeDetail(version)"
                >
                  <span>{{ version.label }} {{ version.episode_count }}集</span>
                  <span class="episode-detail cinema-mono">（{{ episodeDetail(version) }}）</span>
                </span>
                <span v-if="!season.versions.length" class="version-chip muted">暂无版本标记</span>
              </div>
            </div>
            <div v-else-if="item.season_summary" class="season-summary-list cinema-nums">
              <div class="version-summary-row">
                <span class="summary-total">{{ item.season_summary.directory_name || item.season_summary.season_label }} · {{ item.season_summary.episode_count }} 集</span>
                <span
                  v-for="version in item.season_summary.versions"
                  :key="`${item.fullPathName}-${version.label}`"
                  class="version-chip"
                  :title="episodeDetail(version)"
                >
                  <span>{{ version.label }} {{ version.episode_count }}集</span>
                  <span class="episode-detail cinema-mono">（{{ episodeDetail(version) }}）</span>
                </span>
                <span v-if="!item.season_summary.versions.length" class="version-chip muted">暂无版本标记</span>
              </div>
            </div>

            <div class="card-actions">
              <button v-if="item.isDirectory" type="button" class="small-btn" @click.stop="openFolder(item)">
                <FolderOpen :size="13" /><span>进入目录</span>
              </button>
              <button v-if="item.isDirectory && item.media?.tmdb_id" type="button" class="small-btn audit-btn" @click.stop="openCompleteness(item)">
                <Search :size="13" /><span>集数核对</span>
              </button>
              <button v-if="item.isDirectory && (item.media?.tmdb_id || item.season_number)" type="button" class="small-btn" @click.stop="openVersionAnalysis(item)">
                <Layers :size="13" /><span>分析版本</span>
              </button>
              <button type="button" class="small-btn move-btn" :disabled="Boolean(item.targetExists) || moving" @click.stop="movePaths([item.fullPathName])">
                <MoveRight :size="13" /><span>{{ item.targetExists ? '已在库内' : '移动到 Emby' }}</span>
              </button>
            </div>
          </div>
        </article>
      </section>

      <footer class="page-footer">
        <Sparkles :size="13" />
        <span>网盘库只负责浏览与确认；移动后会保持源目录相对结构</span>
      </footer>
      </template>
    </div>

    <div v-if="completenessVisible" class="completeness-overlay" @click.self="closeCompleteness">
      <section class="completeness-dialog" role="dialog" aria-modal="true" aria-labelledby="completeness-title">
        <header class="completeness-header">
          <div class="completeness-title-group">
            <p>只读对账 · 不会自动下载或移动文件</p>
            <h2 id="completeness-title">{{ completenessMedia?.title || '电视剧' }} · 集数核对</h2>
            <span v-if="completenessMedia?.tmdb_id" class="completeness-tmdb cinema-mono">TMDB {{ completenessMedia.tmdb_id }}</span>
          </div>
          <div class="completeness-actions">
            <button class="cinema-btn" type="button" :disabled="completenessLoading" @click="refreshCompleteness">
              <RefreshCw :size="14" :class="{ spinning: completenessLoading }" />
              <span>{{ completenessLoading ? '正在核对' : '刷新核对' }}</span>
            </button>
            <button class="cinema-icon-btn" type="button" aria-label="关闭集数核对" @click="closeCompleteness">
              <X :size="16" />
            </button>
          </div>
        </header>
        <p class="completeness-note">只有 TMDB、qB、网盘库和 Emby 目标库数据都可读时，才会显示“确认缺失”；其他情况显示“数据不足，无法判断”。</p>
        <div v-if="completenessError" class="completeness-error">核对请求失败：{{ completenessError }}</div>
        <div v-if="completenessLoading && !completenessData" class="completeness-loading">
          <RefreshCw :size="18" class="spinning" />
          <span>正在读取逐集证据…</span>
        </div>
        <template v-if="completenessData">
          <div class="completeness-summary" :class="completenessStateClass(completenessData.status)">
            <span class="episode-state" :class="completenessStateClass(completenessData.status)">{{ completenessStateLabel(completenessData.status) }}</span>
            <span class="cinema-mono">核对时间：{{ completenessData.generated_at.replace('T', ' ').slice(0, 19) }}</span>
            <span v-if="completenessData.errors.length" class="summary-errors">{{ completenessData.errors.join('；') }}</span>
          </div>
          <div v-if="!completenessData.seasons.length" class="completeness-empty">暂时没有可展示的 TMDB 正片季清单；请检查 TMDB 配置或稍后刷新。</div>
          <section v-for="season in completenessData.seasons" :key="season.season_number" class="completeness-season">
            <header class="season-check-header">
              <div class="cinema-nums">
                <h3>Season {{ season.season_number }}</h3>
                <span class="season-ep-count">{{ season.expected_episode_count }} 集</span>
                <span v-if="season.missing_episode_numbers.length" class="missing-count">确认缺失 {{ season.missing_episode_numbers.length }} 集</span>
              </div>
              <span class="episode-state" :class="completenessStateClass(season.status)">{{ completenessStateLabel(season.status) }}</span>
            </header>
            <div class="source-check-grid">
              <div v-for="source in completenessSourceKeys" :key="source" class="source-check" :class="{ unavailable: !completenessSourceFor(season, source).available }">
                <span>{{ completenessSourceLabel(source) }}</span>
                <strong class="cinema-mono">{{ completenessSourceTime(completenessSourceFor(season, source)) }}</strong>
              </div>
            </div>
            <section v-for="track in season.group_tracks || []" :key="`${track.version_key}-${track.release_group}`" class="group-track">
              <div class="group-track-heading cinema-nums">
                <strong>{{ track.version_key }} · {{ track.release_group }}</strong>
                <span class="episode-state" :class="completenessStateClass(track.status)">{{ completenessStateLabel(track.status) }}</span>
                <span v-if="track.lock_state !== 'SUBMITTED'" class="episode-state episode-state-warning">qB 投递待确认</span>
                <span v-if="track.missing_episode_numbers.length" class="missing-count cinema-mono">同组缺集 E{{ track.missing_episode_numbers.map(number => String(number).padStart(2, '0')).join('、E') }}</span>
              </div>
              <div v-if="track.uncovered_episode_numbers.length" class="group-track-gaps cinema-mono">
                <span
                  v-for="episode in track.episodes.filter(item => track.uncovered_episode_numbers.includes(item.episode_number))"
                  :key="episode.episode_number"
                  class="gap-chip"
                  :class="completenessStateClass(episode.state)"
                >
                  E{{ String(episode.episode_number).padStart(2, '0') }} · {{ episode.reason }}
                </span>
              </div>
            </section>
            <div class="episode-check-list">
              <article v-for="episode in season.episodes" :key="episode.episode_number" class="episode-check-row" :class="completenessStateClass(episode.state)">
                <div class="episode-check-main">
                  <strong class="episode-code cinema-mono">E{{ String(episode.episode_number).padStart(2, '0') }}</strong>
                  <span class="episode-name">{{ episode.name || '—' }}</span>
                  <span class="episode-air-date cinema-mono">{{ episode.air_date || '播出日期未知' }}</span>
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
.netdisk-page {
  min-height: 100%;
  background: var(--bg-canvas);
  color: var(--text-primary);
}

/* ==================== 吸顶页头 ==================== */
.netdisk-header {
  gap: 12px 20px;
}

.title-wrap {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.title-icon {
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  flex: none;
  border-radius: var(--radius-md);
  color: var(--accent-primary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  box-shadow: var(--specular-top);
}

.cache-pill {
  font-size: 11px;
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border-color: var(--border-subtle);
  max-width: 100%;
  white-space: normal;
}

.cache-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent-green);
  flex: none;
}

.cache-dot.live {
  background: var(--accent-primary);
  animation: pulse-dot 1.4s ease-in-out infinite;
}

.cache-dot.error {
  background: var(--accent-red);
}

.cache-status-live {
  color: var(--accent-primary);
}

.cache-status-error {
  color: var(--accent-red);
}

.btn-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 18px;
  padding: 0 5px;
  border-radius: var(--radius-full);
  background: rgba(255, 255, 255, 0.2);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

/* ==================== 主体内容容器 ==================== */
.netdisk-content {
  max-width: 1520px;
  margin: 0 auto;
  padding: 18px 24px 40px;
}

button {
  font: inherit;
}

/* ==================== 路径面包屑条 ==================== */
.path-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px 18px;
  padding: 10px 14px;
  margin-bottom: 14px;
}

.breadcrumbs {
  display: flex;
  align-items: center;
  min-width: 0;
  overflow-x: auto;
  gap: 2px;
}

.crumb {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
  color: var(--text-secondary);
  border: 0;
  background: transparent;
  padding: 4px 6px;
  border-radius: var(--radius-xs);
  font-size: 12.5px;
  cursor: pointer;
  transition: color 0.15s ease, background-color 0.15s ease;
}

.crumb:hover {
  color: var(--text-primary);
  background: var(--bg-elevated);
}

.crumb:last-child {
  color: var(--text-primary);
  font-weight: 600;
}

.crumb-sep {
  color: var(--text-faint);
  flex: none;
}

.target-path {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 50%;
  padding: 4px 10px;
  border-radius: var(--radius-xs);
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  color: var(--text-tertiary);
  font-size: 11.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.target-path svg {
  color: var(--accent-primary);
  flex: none;
}

.target-path span {
  overflow: hidden;
  text-overflow: ellipsis;
}

/* ==================== 剧集详情头图区 ==================== */
.detail-hero {
  display: flex;
  align-items: center;
  gap: 18px;
  padding: 16px 18px;
  margin-bottom: 14px;
  background: linear-gradient(180deg, var(--bg-elevated) 0%, var(--bg-surface) 100%);
  box-shadow: var(--shadow-md);
}

.detail-cover {
  width: 92px;
  aspect-ratio: 2 / 3;
  flex: none;
  overflow: hidden;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-subtle);
  box-shadow: var(--shadow-sm);
}

.detail-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center top;
  display: block;
}

.detail-cover-placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  height: 100%;
  color: var(--text-tertiary);
  font-size: 11px;
}

.detail-copy {
  min-width: 0;
  flex: 1;
}

.detail-kicker {
  color: var(--accent-primary);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}

.detail-copy h2 {
  margin: 5px 0 8px;
  color: var(--text-primary);
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.02em;
  line-height: 1.25;
}

.detail-copy h2 span {
  margin-left: 8px;
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
}

.detail-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0;
  color: var(--text-secondary);
  font-size: 12px;
}

.detail-meta span {
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-default);
  background: var(--bg-subtle);
}

.hero-summary {
  margin-top: 10px;
}

.detail-hint {
  margin: 10px 0 0;
  color: var(--text-tertiary);
  font-size: 12px;
}

/* ==================== 统计指标行 ==================== */
.stats-row {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.stat-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 8px;
  min-height: 76px;
  padding: 13px 16px;
}

.stat-label {
  color: var(--text-tertiary);
  font-size: 12px;
  font-weight: 500;
}

.stat-value-row {
  display: flex;
  align-items: baseline;
  gap: 5px;
}

.stat-card strong {
  color: var(--text-primary);
  font-size: 21px;
  font-weight: 600;
  letter-spacing: -0.02em;
  line-height: 1;
}

.stat-card small {
  color: var(--text-tertiary);
  font-size: 11.5px;
}

.stat-card--selected {
  border-color: var(--accent-primary-border);
  background: linear-gradient(180deg, rgba(94, 139, 255, 0.08) 0%, var(--bg-surface) 100%);
}

.stat-card--selected strong {
  color: var(--accent-primary);
}

/* ==================== 工具与筛选栏 ==================== */
.toolbar {
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}

.toolbar-left,
.filters {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.select-all {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 0 6px;
  color: var(--text-secondary);
  font-size: 12.5px;
  cursor: pointer;
  user-select: none;
  transition: color 0.15s ease;
}

.select-all:hover {
  color: var(--text-primary);
}

input[type='checkbox'] {
  accent-color: var(--accent-primary);
  width: 15px;
  height: 15px;
  cursor: pointer;
}

.clear-selection {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 9px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--accent-primary-border);
  background: var(--accent-primary-soft);
  color: #93B4FF;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.clear-selection:hover {
  background: var(--accent-primary);
  border-color: var(--accent-primary);
  color: #FFFFFF;
}

.search-box {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 220px;
  height: 34px;
  padding: 0 11px;
  color: var(--text-tertiary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  transition: border-color 0.16s ease, background-color 0.16s ease, box-shadow 0.16s ease;
}

.search-box:hover {
  border-color: var(--border-hover);
}

.search-box:focus-within {
  background: var(--bg-active);
  border-color: var(--accent-primary);
  box-shadow: 0 0 0 3px var(--accent-primary-soft);
  color: var(--text-secondary);
}

.search-box input {
  min-width: 0;
  width: 100%;
  color: var(--text-primary);
  background: transparent;
  border: 0;
  outline: 0;
  font-size: 12.5px;
}

.search-box input::placeholder {
  color: var(--text-tertiary);
}

select {
  height: 34px;
  padding: 0 10px;
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  outline: 0;
  font-size: 12.5px;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease, color 0.16s ease;
}

select:hover {
  border-color: var(--border-hover);
  color: var(--text-primary);
}

select:focus {
  background: var(--bg-active);
  border-color: var(--accent-primary);
  box-shadow: 0 0 0 3px var(--accent-primary-soft);
  color: var(--text-primary);
}

.filter-icon {
  color: var(--text-faint);
  flex: none;
}

/* ==================== 目录标题 / 错误 / 空状态 ==================== */
.directory-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  color: var(--text-secondary);
  font-size: 13.5px;
  font-weight: 500;
}

.error-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
  padding: 10px 14px;
  color: #FCA5A5;
  background: var(--accent-red-soft);
  border: 1px solid var(--accent-red-border);
  border-radius: var(--radius-md);
  font-size: 12.5px;
}

.error-banner button {
  border: 0;
  color: #FCA5A5;
  background: transparent;
  text-decoration: underline;
  cursor: pointer;
  font-weight: 500;
}

.loading-state,
.empty-state {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 10px;
  min-height: 260px;
  color: var(--text-tertiary);
}

.empty-state strong {
  color: var(--text-primary);
  font-size: 14.5px;
  font-weight: 600;
}

.empty-state span {
  font-size: 12.5px;
  color: var(--text-tertiary);
}

/* ==================== Obsidian × Infuse 影院海报网格 ==================== */
.media-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(268px, 1fr));
  gap: 16px;
}

.media-card {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  background: var(--bg-surface);
  box-shadow: var(--shadow-sm);
  transition: border-color 0.2s ease, box-shadow 0.2s ease, opacity 0.2s ease;
}

.media-card.clickable {
  cursor: pointer;
}

.media-card:hover {
  border-color: var(--border-hover);
  box-shadow: var(--shadow-md);
}

.media-card.selected {
  border-color: var(--accent-primary);
  box-shadow: 0 0 0 1px var(--accent-primary-border), var(--shadow-md);
}

.media-card.exists {
  opacity: 0.82;
}

.media-card.exists:hover {
  opacity: 1;
}

/* 2:3 影院海报画幅（文件项使用紧凑 16:10） */
.poster {
  position: relative;
  width: 100%;
  aspect-ratio: 2 / 3;
  max-height: 360px;
  overflow: hidden;
  background: var(--bg-elevated);
}

.poster-file {
  aspect-ratio: 16 / 10;
  max-height: 196px;
}

.poster img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center top;
  display: block;
  transition: transform 0.32s cubic-bezier(0.22, 1, 0.36, 1);
}

.media-card:hover .poster img {
  transform: scale(1.02);
}

/* 底部与顶部精细暗幕，确保任何亮色海报上的标题和徽章清晰可读 */
.poster::after {
  content: '';
  position: absolute;
  inset: 0;
  background: linear-gradient(
    180deg,
    rgba(10, 11, 14, 0.36) 0%,
    rgba(10, 11, 14, 0.04) 26%,
    rgba(10, 11, 14, 0.08) 52%,
    rgba(10, 11, 14, 0.78) 80%,
    rgba(10, 11, 14, 0.96) 100%
  );
  pointer-events: none;
  z-index: 1;
}

.poster-placeholder {
  position: absolute;
  inset: 0;
  z-index: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 8px;
  padding-bottom: 48px;
  color: var(--text-tertiary);
  background: linear-gradient(160deg, var(--bg-elevated) 0%, var(--bg-subtle) 100%);
}

.poster-placeholder span {
  color: var(--text-faint);
  font-size: 11.5px;
}

.card-check {
  position: absolute;
  z-index: 3;
  top: 10px;
  left: 10px;
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: var(--radius-xs);
  background: rgba(10, 11, 14, 0.66);
  border: 1px solid rgba(255, 255, 255, 0.16);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.card-check:hover {
  border-color: rgba(255, 255, 255, 0.32);
  background: rgba(10, 11, 14, 0.84);
}

.card-check input {
  margin: 0;
  width: 14px;
  height: 14px;
}

.status-pill {
  position: absolute;
  z-index: 3;
  top: 10px;
  right: 10px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border-radius: var(--radius-xs);
  font-size: 11px;
  font-weight: 500;
  line-height: 1.4;
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
}

.status-done {
  color: #6EE7B7;
  background: rgba(10, 18, 15, 0.82);
  border: 1px solid var(--accent-green-border);
}

.status-recognized {
  color: #93B4FF;
  background: rgba(12, 16, 26, 0.82);
  border: 1px solid var(--accent-primary-border);
}

.status-pending {
  color: var(--text-secondary);
  background: rgba(14, 16, 21, 0.82);
  border: 1px solid var(--border-hover);
}

/* 海报底部浮层标题区 */
.poster-overlay {
  position: absolute;
  z-index: 2;
  left: 0;
  right: 0;
  bottom: 0;
  padding: 16px 14px 12px;
}

.card-title-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.card-title-row h2 {
  overflow: hidden;
  margin: 0;
  color: var(--text-primary);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.015em;
  line-height: 1.3;
  white-space: nowrap;
  text-overflow: ellipsis;
  text-shadow: 0 1px 4px rgba(0, 0, 0, 0.65);
}

.year {
  flex: none;
  color: rgba(243, 244, 246, 0.72);
  font-size: 11.5px;
  font-weight: 500;
}

.original-name {
  overflow: hidden;
  margin: 3px 0 0;
  color: rgba(156, 163, 175, 0.86);
  font-size: 11.5px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

/* ==================== 卡片主体与元数据 ==================== */
.card-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px 14px;
  background: var(--bg-surface);
  border-top: 1px solid var(--border-subtle);
}

.meta-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  font-size: 11px;
}

.meta-chip {
  max-width: 100%;
  padding: 2px 7px;
  color: var(--text-secondary);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-xs);
  background: var(--bg-elevated);
  white-space: normal;
  overflow-wrap: anywhere;
  line-height: 1.45;
}

.meta-chip.season-chip {
  color: #93B4FF;
  border-color: var(--accent-primary-border);
  background: var(--accent-primary-soft);
}

/* ==================== 季/版本摘要芯片 ==================== */
.version-summary-list {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  font-size: 11px;
}

.season-summary-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 128px;
  overflow: auto;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: var(--bg-subtle);
  font-size: 11px;
}

.version-summary-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  width: 100%;
}

.summary-total,
.summary-season {
  color: var(--text-primary);
  font-weight: 600;
  font-size: 11px;
}

.summary-season {
  min-width: 58px;
}

.version-chip {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 2px;
  padding: 2px 6px;
  color: var(--text-primary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xs);
  background: var(--bg-elevated);
  white-space: normal;
  line-height: 1.45;
}

.episode-detail {
  color: var(--text-secondary);
  font-size: 10.5px;
}

.version-chip.muted {
  color: var(--text-tertiary);
  border-color: var(--border-subtle);
  background: transparent;
}

/* ==================== 卡片底部操作按钮 ==================== */
.card-actions {
  display: flex;
  gap: 6px;
  margin-top: auto;
  padding-top: 10px;
  border-top: 1px solid var(--border-subtle);
}

.small-btn {
  flex: 1;
  min-width: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 30px;
  padding: 0 8px;
  border-radius: var(--radius-xs);
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.small-btn:hover:not(:disabled) {
  color: var(--text-primary);
  background: var(--bg-active);
  border-color: var(--border-hover);
}

.small-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.small-btn.audit-btn {
  color: #C4B5FD;
  border-color: var(--accent-purple-border);
  background: var(--accent-purple-soft);
}

.small-btn.audit-btn:hover:not(:disabled) {
  color: #FFFFFF;
  border-color: var(--accent-purple);
  background: rgba(167, 139, 250, 0.24);
}

.small-btn.move-btn {
  color: #93B4FF;
  border-color: var(--accent-primary-border);
  background: var(--accent-primary-soft);
}

.small-btn.move-btn:hover:not(:disabled) {
  color: #FFFFFF;
  border-color: var(--accent-primary);
  background: var(--accent-primary);
}

/* ==================== 页脚 ==================== */
.page-footer {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 24px 0 0;
  color: var(--text-tertiary);
  font-size: 12px;
}

.page-footer svg {
  color: var(--text-faint);
}

/* ==================== 集数核对弹窗与矩阵 ==================== */
.completeness-overlay {
  position: fixed;
  z-index: 60;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background: rgba(10, 11, 14, 0.78);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
}

.completeness-dialog {
  width: min(1060px, 100%);
  max-height: min(92vh, 920px);
  overflow: auto;
  padding: 20px 22px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
  color: var(--text-primary);
  background: var(--bg-surface);
  box-shadow: var(--shadow-lg);
}

.completeness-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--border-subtle);
}

.completeness-title-group p {
  margin: 0 0 4px;
  color: var(--accent-primary);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
}

.completeness-title-group h2 {
  margin: 0 0 4px;
  color: var(--text-primary);
  font-size: 18px;
  font-weight: 600;
  letter-spacing: -0.02em;
}

.completeness-tmdb {
  color: var(--text-tertiary);
  font-size: 11.5px;
}

.completeness-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.completeness-note {
  margin: 12px 0;
  color: var(--text-tertiary);
  font-size: 12px;
  line-height: 1.6;
}

.completeness-error {
  margin: 10px 0;
  padding: 10px 12px;
  color: #FCA5A5;
  border: 1px solid var(--accent-red-border);
  border-radius: var(--radius-sm);
  background: var(--accent-red-soft);
  font-size: 12px;
}

.completeness-loading,
.completeness-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 9px;
  min-height: 150px;
  color: var(--text-tertiary);
  font-size: 12.5px;
}

.completeness-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin: 12px 0;
  padding: 10px 12px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  font-size: 11.5px;
  color: var(--text-secondary);
}

.summary-errors {
  color: #FCA5A5;
}

.completeness-season {
  padding: 14px 0;
  border-top: 1px solid var(--border-subtle);
}

.season-check-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 10px;
}

.season-check-header > div {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
}

.season-check-header h3 {
  margin: 0;
  color: var(--text-primary);
  font-size: 14.5px;
  font-weight: 600;
}

.season-ep-count {
  color: var(--text-tertiary);
  font-size: 12px;
}

.missing-count {
  color: var(--accent-red);
  font-size: 12px;
  font-weight: 500;
}

/* 数据源健康矩阵 */
.source-check-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 12px;
}

.source-check {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border: 1px solid var(--accent-green-border);
  border-radius: var(--radius-sm);
  background: rgba(52, 211, 153, 0.06);
}

.source-check span {
  color: var(--text-secondary);
  font-size: 11px;
}

.source-check strong {
  overflow: hidden;
  color: #6EE7B7;
  font-size: 10.5px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.source-check.unavailable {
  border-color: var(--accent-red-border);
  background: var(--accent-red-soft);
}

.source-check.unavailable strong {
  color: #FCA5A5;
}

/* 制作组轨道 */
.group-track {
  margin: 8px 0 12px;
  padding: 10px 12px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
}

.group-track-heading,
.group-track-gaps {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}

.group-track-heading strong {
  color: var(--text-primary);
  font-size: 12.5px;
  font-weight: 600;
}

.group-track-gaps {
  margin-top: 8px;
}

.gap-chip {
  padding: 3px 7px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xs);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  font-size: 11px;
}

/* 逐集完整性矩阵 */
.episode-check-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.episode-check-row {
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--border-subtle);
  border-left-width: 2px;
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.episode-check-row:hover {
  background: var(--bg-elevated);
}

.episode-check-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}

.episode-code {
  color: var(--text-primary);
  font-size: 12px;
  font-weight: 600;
}

.episode-name {
  overflow: hidden;
  flex: 1;
  min-width: 72px;
  color: var(--text-secondary);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.episode-air-date {
  color: var(--text-tertiary);
  font-size: 10.5px;
}

/* 语义状态胶囊 */
.episode-state {
  display: inline-flex;
  flex: none;
  align-items: center;
  padding: 2px 7px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xs);
  font-size: 10.5px;
  font-weight: 500;
  line-height: 1.35;
  white-space: nowrap;
}

.episode-state.episode-state-done,
.gap-chip.episode-state-done {
  color: #6EE7B7;
  border-color: var(--accent-green-border);
  background: var(--accent-green-soft);
}

.episode-state.episode-state-stored,
.gap-chip.episode-state-stored {
  color: #93B4FF;
  border-color: var(--accent-primary-border);
  background: var(--accent-primary-soft);
}

.episode-state.episode-state-active,
.gap-chip.episode-state-active {
  color: #C4B5FD;
  border-color: var(--accent-purple-border);
  background: var(--accent-purple-soft);
}

.episode-state.episode-state-candidate,
.gap-chip.episode-state-candidate {
  color: #FCD34D;
  border-color: var(--accent-yellow-border);
  background: var(--accent-yellow-soft);
}

.episode-state.episode-state-warning,
.gap-chip.episode-state-warning {
  color: #FDBA74;
  border-color: rgba(251, 146, 60, 0.28);
  background: rgba(251, 146, 60, 0.12);
}

.episode-state.episode-state-missing,
.gap-chip.episode-state-missing {
  color: #FCA5A5;
  border-color: var(--accent-red-border);
  background: var(--accent-red-soft);
}

.episode-state.episode-state-unknown,
.gap-chip.episode-state-unknown,
.episode-state.episode-state-muted,
.gap-chip.episode-state-muted {
  color: var(--text-secondary);
  border-color: var(--border-default);
  background: rgba(255, 255, 255, 0.04);
}

/* 逐集行左侧语义色条（克制呈现，不污染暗黑卡片底色） */
.episode-check-row.episode-state-done,
.completeness-summary.episode-state-done {
  border-left-color: var(--accent-green);
}

.episode-check-row.episode-state-stored,
.completeness-summary.episode-state-stored {
  border-left-color: var(--accent-primary);
}

.episode-check-row.episode-state-active,
.completeness-summary.episode-state-active {
  border-left-color: var(--accent-purple);
}

.episode-check-row.episode-state-candidate,
.completeness-summary.episode-state-candidate {
  border-left-color: var(--accent-yellow);
}

.episode-check-row.episode-state-warning,
.completeness-summary.episode-state-warning {
  border-left-color: var(--accent-orange);
}

.episode-check-row.episode-state-missing,
.completeness-summary.episode-state-missing {
  border-left-color: var(--accent-red);
}

.episode-check-row.episode-state-unknown,
.episode-check-row.episode-state-muted,
.completeness-summary.episode-state-unknown,
.completeness-summary.episode-state-muted {
  border-left-color: var(--border-hover);
}

.episode-reason {
  margin: 6px 0 0;
  color: var(--text-secondary);
  font-size: 11.5px;
  line-height: 1.5;
}

.episode-evidence {
  margin: 6px 0 0;
  padding: 6px 0 0;
  border-top: 1px solid var(--border-subtle);
  list-style: none;
}

.episode-evidence li {
  display: flex;
  gap: 6px;
  margin-top: 4px;
  color: var(--text-tertiary);
  font-size: 11px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.episode-evidence li:first-child {
  margin-top: 0;
}

.episode-evidence li span {
  flex: none;
  color: var(--accent-primary);
  font-weight: 500;
}

.spinning {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes pulse-dot {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.35;
  }
}

/* ==================== 响应式适配 ==================== */
@media (max-width: 960px) {
  .netdisk-content {
    padding: 14px 14px 32px;
  }

  .netdisk-header {
    align-items: flex-start;
  }

  .cinema-header-actions {
    width: 100%;
  }

  .cinema-header-actions .cinema-btn {
    flex: 1;
  }

  .path-bar {
    flex-direction: column;
    align-items: flex-start;
  }

  .target-path {
    max-width: 100%;
    width: 100%;
  }

  .detail-hero {
    align-items: flex-start;
    gap: 14px;
    padding: 14px;
  }

  .detail-cover {
    width: 76px;
  }

  .stats-row {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .stat-card:last-child {
    grid-column: span 2;
  }

  .toolbar,
  .toolbar-left,
  .filters {
    width: 100%;
  }

  .search-box {
    flex: 1 1 100%;
    min-width: 0;
  }

  select {
    flex: 1;
    min-width: 120px;
  }

  .filter-icon {
    display: none;
  }

  .media-grid {
    grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
    gap: 12px;
  }

  .poster {
    max-height: 310px;
  }

  .completeness-overlay {
    padding: 8px;
  }

  .completeness-dialog {
    max-height: 95vh;
    padding: 16px;
    border-radius: var(--radius-lg);
  }

  .completeness-header {
    flex-direction: column;
  }

  .completeness-actions {
    width: 100%;
    justify-content: flex-end;
  }

  .source-check-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .episode-check-list {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 520px) {
  .media-grid {
    grid-template-columns: 1fr;
  }

  .card-actions {
    flex-wrap: wrap;
  }
}

.workspace-tabs {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 4px;
  margin-bottom: 14px;
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
}

.ws-tab {
  padding: 7px 14px;
  border-radius: var(--radius-xs);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
}

.ws-tab:hover {
  color: var(--text-primary);
  background: rgba(255, 255, 255, 0.04);
}

.ws-tab.active {
  background: var(--bg-active);
  border-color: var(--border-default);
  box-shadow: var(--specular-top);
  color: var(--text-primary);
  font-weight: 600;
}

.vc-key-box {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 34px;
  padding: 0 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-tertiary);
}

.vc-key-input {
  border: none;
  outline: none;
  background: transparent;
  color: var(--text-primary);
  font-size: 12.5px;
  width: 190px;
}

.vc-key-input::placeholder {
  color: var(--text-tertiary);
}
</style>
