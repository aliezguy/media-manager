<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules, type TableInstance } from 'element-plus'
import { ChevronDown, Download, Edit3, FileSearch, Plus, RefreshCw, Rss, Search, Trash2 } from 'lucide-vue-next'

interface RssFeed {
  feed_id: number
  name: string
  url: string
  qb_config_id: string | null
  save_path: string
  category: string | null
  tags: unknown
  filter_rules: FilterRules | null
  enabled: boolean
  auto_submit: boolean
  last_fetched_at: string | null
  last_http_status: number | null
  last_error: unknown
  created_at: string | null
  updated_at: string | null
}

interface FreeInfo {
  status: 'free' | 'not_free' | 'unknown' | string
  free_until: string | null
  remaining_seconds: number | null
  discount_percent: number | null
  download_factor: number | null
  source: string | null
}

interface VideoSize {
  bytes: number | null
  text: string | null
}

interface SwarmInfo {
  seeders: number | null
  leechers: number | null
  completed: number | null
  source: string | null
}

interface ReleaseInfo {
  source: string | null
  resolution: string | null
  video_codec: string | null
  hdr: string[]
  audio: string[]
  quality: string | null
  quality_tags: string[]
  subtitle: string[]
  raw_tags: string[]
}

interface RecognitionData {
  title?: string | null
  category?: string | null
  year?: string | number | null
  media_type?: string | null
  media_source?: string | null
  media_id?: string | number | null
  tmdb_id?: number | null
  season?: number | null
  episodes?: number[]
  is_complete?: boolean
  total_seasons?: number | null
  total_episodes?: number | null
  tmdb_name?: string | null
  source?: string | null
  success?: boolean
  raw?: unknown
  [key: string]: unknown
}

interface RssItem {
  item_id: number
  feed_id: number
  guid: string | null
  title: string | null
  download_url: string | null
  published_at: string | null
  raw_data: unknown
  free_info: FreeInfo | null
  video_size: VideoSize | null
  swarm_info: SwarmInfo | null
  release_info: ReleaseInfo | null
  recognition_data: RecognitionData | null
  status: string
  decision: string
  decision_reason: unknown
  qb_hash: string | null
  submitted_at: string | null
  last_error: unknown
  tmdb_id?: number | null
  season_number?: number | null
  episode_numbers?: number[] | null
  recheck_reason?: string | null
  next_recheck_at?: string | null
  last_rechecked_at?: string | null
  created_at: string | null
  updated_at: string | null
}

interface RssAuditEvent {
  event_id: number
  event_type: string
  from_status: string | null
  to_status: string | null
  reason: string | null
  details: unknown
  created_at: string | null
}

interface PaginatedResponse<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

interface QbConfig {
  id: string
  name: string
  active?: boolean
}

interface PollResult {
  feed_id: number
  fetched: number
  created: number
  recognized: number
  recognition_failed: number
  skipped: number
  warnings?: string[]
  errors: Array<{ feed_id: number; item_id: number | null; message: string }>
}

interface BatchRecognizeResult {
  recognized: number
  failed: number
  skipped: number
  results: Array<{ item_id: number; status: string; reason?: string; error?: string | null }>
}

interface BatchRecheckResult {
  rechecked: number
  reconciled: number
  failed: number
  skipped: number
  results: Array<{ item_id: number; status: string; reason?: string; error?: string | null }>
}

interface RssCleanupConfig {
  cron_expression: string
  is_active: boolean
  last_run_at: string | null
}

interface RssCd2UploadConfig {
  id: string | null
  name: string
  enabled: boolean
  source_root: string
  scan_root: string
  scan_source: boolean
  source_completed_only: boolean
  target_dir: string
  cron_expression: string
  nas_ssh_host: string
  nas_ssh_port: number | null
}

interface Cd2SourceStatus {
  watcher: {
    state: 'idle' | 'connecting' | 'connected' | 'reconnecting' | 'partial_failure' | 'unsupported'
    hosts: Array<{
      host: string
      state: string
      active_rules: string[]
      failed_rules: Array<{ rule_id: string; reason: string; code: string }>
      last_error: string | null
      updated_at: string
    }>
  }
  queue: {
    active_total: number
    cooldown_until: string | null
    counts: Record<string, number>
  }
}

type Cd2UploadStatus = 'success' | 'miss' | 'retry' | 'failed'

interface Cd2UploadLog {
  id: number
  created_at: string
  origin: 'rss' | 'scan' | 'source'
  phase: 'job' | 'scan' | 'upload' | 'delete'
  status: Cd2UploadStatus
  source_path: string | null
  target_path: string | null
  detail: string
}

const cd2UploadStatuses = { success: '成功', miss: '未命中', retry: '等待重试', failed: '失败' }
const cd2UploadOrigins = { rss: 'RSS', source: '源目录', scan: '定时扫描' }
const cd2UploadPhases = { job: '启动任务', scan: '扫描目录', stat: '文件校验', hash: '计算哈希', probe: '秒传探测', verify: '云端核对', upload: '秒传', move: '移入重试', delete: '清理源文件' }
const cd2WatcherStateLabels: Record<string, { label: string; type: 'success' | 'warning' | 'danger' | 'info' }> = {
  connected: { label: '实时监听已连接', type: 'success' },
  connecting: { label: '正在连接监听', type: 'info' },
  reconnecting: { label: '监听重连中', type: 'warning' },
  partial_failure: { label: '部分规则监听失败', type: 'danger' },
  unsupported: { label: '宿主机不支持监听', type: 'warning' },
  idle: { label: '未启用实时监听', type: 'info' },
}

interface CategoryConfig {
  movie: string[]
  tv: string[]
  all: string[]
}

interface FilterRules {
  media_types: string[]
  media_categories: string[]
  include_keywords: string[]
  exclude_keywords: string[]
  years: string[]
  resolutions: string[]
  required_tags: string[]
  exclude_tags: string[]
  free_only: boolean
  mode: 'manual' | 'auto'
  min_seeders: number | null
  exclude_short_drama: boolean
  exclude_mp_subscribed: boolean
  version_policy: 'any' | 'normal_or_dv' | 'dv_only' | 'normal_only'
  unknown_seeders: 'hold' | 'reject'
  unknown_version: 'hold' | 'reject'
  remove_torrent_after_completion: boolean
  free_guard_base_minutes: number
  free_guard_minutes_per_gib: number
  free_pause_before_minutes: number
}

interface GlobalRssRules extends FilterRules {
  enabled: boolean
  same_release_group_after_first: boolean
}

interface FeedForm {
  name: string
  url: string
  qb_config_id: string
  save_path: string
  category: string
  tags: string
  media_types: string[]
  media_categories: string[]
  include_keywords: string
  exclude_keywords: string
  years: string
  resolutions: string
  required_tags: string
  exclude_tags: string
  filter_mode: 'manual' | 'auto'
  free_only: boolean
  min_seeders: number | null
  exclude_short_drama: boolean
  exclude_mp_subscribed: boolean
  version_policy: FilterRules['version_policy']
  unknown_seeders: FilterRules['unknown_seeders']
  unknown_version: FilterRules['unknown_version']
  remove_torrent_after_completion: boolean
  free_guard_base_minutes: number
  free_guard_minutes_per_gib: number
  free_pause_before_minutes: number
  enabled: boolean
  auto_submit: boolean
}

const feeds = ref<RssFeed[]>([])
const items = ref<RssItem[]>([])
const qbConfigs = ref<QbConfig[]>([])
const feedsLoading = ref(false)
const itemsLoading = ref(false)
const feedsError = ref('')
const itemsError = ref('')
const pollLoadingId = ref<number | null>(null)
const recognizeLoadingId = ref<number | null>(null)
const recheckLoadingId = ref<number | null>(null)
const submitLoadingId = ref<number | null>(null)
const decisionLoadingId = ref<number | null>(null)
const batchRecognizeLoading = ref(false)
const batchRecheckLoading = ref(false)
const cleanupLoading = ref(false)
const completedCleanupLoading = ref(false)
const selectedItems = ref<RssItem[]>([])
const itemsTableRef = ref<TableInstance>()
const mobileQuery = window.matchMedia('(max-width: 767px)')
const isMobile = ref(mobileQuery.matches)
const mobileFeedsExpanded = ref(false)
const mobileFiltersExpanded = ref(false)
const countdownNow = ref(Date.now())
let selectionAdjusting = false
let countdownTimer: ReturnType<typeof setInterval> | undefined

const dialogVisible = ref(false)
const editingFeed = ref<RssFeed | null>(null)
const savingFeed = ref(false)
const feedFormRef = ref<FormInstance>()
const feedForm = reactive<FeedForm>({
  name: '',
  url: '',
  qb_config_id: '',
  save_path: '',
  category: '',
  tags: '',
  media_types: [],
  media_categories: [],
  include_keywords: '',
  exclude_keywords: '',
  years: '',
  resolutions: '',
  required_tags: '',
  exclude_tags: '',
  filter_mode: 'manual',
  free_only: false,
  min_seeders: null,
  exclude_short_drama: false,
  exclude_mp_subscribed: false,
  version_policy: 'any',
  unknown_seeders: 'hold',
  unknown_version: 'hold',
  remove_torrent_after_completion: false,
  free_guard_base_minutes: 30,
  free_guard_minutes_per_gib: 2,
  free_pause_before_minutes: 10,
  enabled: true,
  auto_submit: false,
})

const detailVisible = ref(false)
const detailLoading = ref(false)
const detailRefreshLoading = ref(false)
const selectedItem = ref<RssItem | null>(null)
const auditEvents = ref<RssAuditEvent[]>([])
const auditEventsLoading = ref(false)
const cleanupConfigVisible = ref(false)
const cleanupConfig = reactive<RssCleanupConfig>({
  cron_expression: '0 3 * * *',
  is_active: false,
  last_run_at: null,
})
const cleanupConfigSaving = ref(false)
const cd2UploadVisible = ref(false)
const cd2UploadLoading = ref(false)
const cd2UploadSaving = ref(false)
const cd2SourceScanning = ref(false)
const cd2UploadRules = ref<RssCd2UploadConfig[] | null>(null)
const cd2UploadSavedSnapshots = ref<Record<string, string>>({})
const cd2UploadRuleIndex = ref(0)
const cd2UploadForm = computed(() => cd2UploadRules.value?.[cd2UploadRuleIndex.value])
const cd2CurrentRuleDirty = computed(() => {
  const form = cd2UploadForm.value
  if (!form || !form.id) return true
  const saved = cd2UploadSavedSnapshots.value[form.id]
  return saved !== JSON.stringify(form)
})
const cd2SourceStatus = ref<Cd2SourceStatus | null>(null)
const cd2UploadLogsVisible = ref(false)
const cd2UploadLogsLoading = ref(false)
const cd2UploadLogsError = ref('')
const cd2UploadLogs = ref<Cd2UploadLog[]>([])
const cd2UploadLogStatus = ref<Cd2UploadStatus | ''>('')
const cd2UploadLogPage = ref(1)
const cd2UploadLogTotal = ref(0)
const cd2UploadLogPageSize = 25
const globalRulesVisible = ref(false)
const globalRulesSaving = ref(false)
const globalRules = reactive<GlobalRssRules>({
  enabled: false,
  media_types: ['电视剧'],
  media_categories: ['国产剧'],
  include_keywords: [],
  exclude_keywords: [],
  years: [],
  resolutions: [],
  required_tags: [],
  exclude_tags: [],
  free_only: false,
  mode: 'manual',
  min_seeders: 5,
  exclude_short_drama: true,
  exclude_mp_subscribed: false,
  version_policy: 'normal_or_dv',
  same_release_group_after_first: false,
  unknown_seeders: 'hold',
  unknown_version: 'hold',
  remove_torrent_after_completion: false,
  free_guard_base_minutes: 30,
  free_guard_minutes_per_gib: 2,
  free_pause_before_minutes: 10,
})
const categoryConfig = ref<CategoryConfig>({
  movie: ['动画电影', '华语电影', '外语电影'],
  tv: ['国漫', '日漫', '其他动漫', '纪录片', '儿童', '综艺', '国产剧', '欧美剧', '日韩剧', '未分类'],
  all: ['国漫', '日漫', '其他动漫', '纪录片', '儿童', '综艺', '国产剧', '欧美剧', '日韩剧', '未分类', '动画电影', '华语电影', '外语电影'],
})

const filters = reactive({
  feed_id: '',
  status: '',
  media_type: '',
  category: '',
  keyword: '',
  free_status: '',
})
const page = ref(1)
const pageSize = ref(50)
const total = ref(0)

const feedRules = computed<FormRules<FeedForm>>(() => ({
  name: [{ required: true, message: '请输入订阅名称', trigger: 'blur' }],
  url: editingFeed.value
    ? []
    : [{ required: true, message: '请输入 RSS 地址', trigger: 'blur' }],
  save_path: [{ required: true, message: '请输入保存路径', trigger: 'blur' }],
}))

const activeQbConfigs = computed(() => qbConfigs.value.filter(config => config.active !== false))

// 后端按 recognition_data.media_type 精确匹配，因此 value 必须保留 MP 的原始值。
const MEDIA_TYPE_OPTIONS = [
  { label: '电视剧', value: '电视剧' },
  { label: '电影', value: '电影' },
  { label: '综艺', value: '综艺' },
  { label: '纪录片', value: '纪录片' },
  { label: '动漫', value: '动漫' },
] as const satisfies ReadonlyArray<{ label: string; value: string }>

const MEDIA_TYPE_LABELS: Record<string, string> = {
  电视剧: '电视剧',
  电视: '电视剧',
  剧集: '电视剧',
  tv: '电视剧',
  series: '电视剧',
  show: '电视剧',
  电影: '电影',
  movie: '电影',
  综艺: '综艺',
  variety: '综艺',
  纪录片: '纪录片',
  documentary: '纪录片',
  doc: '纪录片',
  动漫: '动漫',
  动画: '动漫',
  anime: '动漫',
}

const secondaryCategoryOptions = computed(() => (
  filters.media_type === '电影'
    ? categoryConfig.value.movie
    : filters.media_type
      ? categoryConfig.value.tv
      : categoryConfig.value.all
))

const mediaTypeLabel = (value: string | null | undefined): string => {
  if (!value) return '—'
  return MEDIA_TYPE_LABELS[value.trim().toLowerCase()] || value
}

const STATUS_LABELS: Record<string, string> = {
  DISCOVERED: '待识别',
  RECOGNIZING: '识别中',
  RECOGNIZED: '已识别',
  RECOGNITION_FAILED: '识别失败',
  SUBMITTING: '投递中',
  SUBMITTED: '已提交',
  CLEANED: '已清理 qB',
  SUBMIT_FAILED: '投递失败',
  SUBMISSION_UNCERTAIN: 'qB 结果待核实',
}

const DECISION_LABELS: Record<string, string> = {
  pending: '待审核',
  approve: '已批准',
  reject: '已拒绝',
}

const FREE_STATUS_LABELS: Record<string, string> = {
  free: '免费',
  not_free: '非免费',
  unknown: '未知',
}

const freeStatusLabel = (status: string | null | undefined): string => FREE_STATUS_LABELS[status || 'unknown'] || '未知'

const freeStatusType = (status: string | null | undefined) => {
  if (status === 'free') return 'success'
  if (status === 'not_free') return 'danger'
  return 'info'
}

const getErrorMessage = (error: unknown, fallback: string): string => {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail
    if (typeof detail === 'string' && detail) return detail
    return error.message || fallback
  }
  return error instanceof Error ? error.message : fallback
}

const formatDate = (value: string | null): string => {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN')
}

const freeRemainingSeconds = (info: FreeInfo | null | undefined): number | null => {
  if (!info) return null
  if (!info.free_until) return info.remaining_seconds
  const deadline = new Date(info.free_until).getTime()
  if (Number.isNaN(deadline)) return info.remaining_seconds
  return Math.max(0, Math.floor((deadline - countdownNow.value) / 1000))
}

const effectiveFreeStatus = (info: FreeInfo | null | undefined): string => {
  if (!info) return 'unknown'
  return info.status === 'free' && info.free_until && freeRemainingSeconds(info) === 0
    ? 'not_free'
    : info.status
}

const formatRemaining = (info: FreeInfo | null | undefined): string => {
  const seconds = freeRemainingSeconds(info)
  if (seconds === null) return info?.status === 'free' ? '截止时间未知' : '—'
  if (seconds <= 0) return '已结束'
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  if (days) return `剩余 ${days}天${hours}小时`
  if (hours) return `剩余 ${hours}小时${minutes}分钟`
  return `剩余 ${Math.max(1, minutes)}分钟`
}

const formatDownloadFactor = (info: FreeInfo | null | undefined): string => {
  const factor = info?.download_factor
  if (factor === null || factor === undefined || !Number.isFinite(factor)) return ''
  if (factor < 1) return `下载系数 ${Math.round(factor * 100)}%`
  return `下载系数 ${Number.isInteger(factor) ? factor : factor.toFixed(2).replace(/0+$/, '').replace(/\.$/, '')}x`
}

const formatVideoSize = (size: VideoSize | null | undefined): string => {
  if (!size) return '大小未知'
  if (size.text) return size.text
  if (size.bytes === null || size.bytes === undefined || size.bytes < 0) return '大小未知'
  if (size.bytes === 0) return '0 B'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let value = size.bytes
  let unitIndex = 0
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024
    unitIndex += 1
  }
  const precision = value >= 100 ? 0 : value >= 10 ? 1 : 2
  return `${value.toFixed(precision)} ${units[unitIndex]}`
}

const formatSwarmInfo = (info: SwarmInfo | null | undefined): string => {
  if (!info || (info.seeders === null && info.leechers === null)) return '未知'
  const seeders = info.seeders === null ? '—' : info.seeders
  const leechers = info.leechers === null ? '—' : info.leechers
  return `做种 ${seeders} · 下载 ${leechers}`
}

const formatReleaseInfo = (info: ReleaseInfo | null | undefined): string => {
  if (!info) return '版本未知'
  const parts = [
    info.resolution,
    info.source,
    info.quality_tags?.join(' / '),
    info.video_codec,
    info.hdr?.join(' / '),
    info.audio?.join(' / '),
    info.subtitle?.join(' / '),
  ].filter(Boolean)
  return parts.length ? parts.join(' · ') : '版本未知'
}

const decisionLabel = (decision: string | null | undefined): string => DECISION_LABELS[decision || ''] || '未知'

const safeUrlSummary = (value: string | null): string => {
  if (!value) return '—'
  try {
    const url = new URL(value)
    return `${url.origin}${url.pathname}${url.search ? '?参数已隐藏' : ''}`
  } catch {
    return value.replace(/\?.*$/, '?参数已隐藏')
  }
}

const stringify = (value: unknown): string => {
  if (value === null || value === undefined || value === '') return '—'
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2)
}

const SENSITIVE_KEY_RE = /^(?:passkey|token|accesstoken|password|apikey|authorization)$/i
const SENSITIVE_QUERY_RE = /([?&](?:passkey|token|access_token|password|apikey|api_key|authorization)=)[^&#\s]*/gi

const sanitizeForDisplay = (value: unknown): unknown => {
  if (Array.isArray(value)) return value.map(sanitizeForDisplay)
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => {
      const normalizedKey = key.replace(/[_-]/g, '')
      return [key, SENSITIVE_KEY_RE.test(normalizedKey) ? '***' : sanitizeForDisplay(item)]
    }))
  }
  if (typeof value === 'string') return value.replace(SENSITIVE_QUERY_RE, '$1***')
  return value
}

const safeStringify = (value: unknown): string => stringify(sanitizeForDisplay(value))

const displayTags = (tags: unknown): string => {
  if (Array.isArray(tags)) return tags.map(tag => String(tag)).join(', ') || '—'
  return stringify(tags)
}

const parseList = (value: string): string[] => value
  .split(/[,，\n]/)
  .map(tag => tag.trim())
  .filter(Boolean)

const parseTags = parseList

const normalizeFilterRules = (value: unknown): FilterRules => {
  const source = value && typeof value === 'object' ? value as Record<string, unknown> : {}
  const array = (key: string): string[] => Array.isArray(source[key])
    ? source[key].map(item => String(item).trim()).filter(Boolean)
    : []
  const numeric = (key: string): number | null => {
    const value = source[key]
    return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null
  }
  const versionPolicy = ['any', 'normal_or_dv', 'dv_only', 'normal_only'].includes(String(source.version_policy))
    ? String(source.version_policy) as FilterRules['version_policy']
    : 'any'
  const unknownPolicy = (key: string): FilterRules['unknown_seeders'] => source[key] === 'reject' ? 'reject' : 'hold'
  return {
    media_types: array('media_types'),
    media_categories: array('media_categories'),
    include_keywords: array('include_keywords'),
    exclude_keywords: array('exclude_keywords'),
    years: array('years'),
    resolutions: array('resolutions'),
    required_tags: array('required_tags'),
    exclude_tags: array('exclude_tags'),
    free_only: source.free_only === true,
    mode: source.mode === 'auto' ? 'auto' : 'manual',
    min_seeders: numeric('min_seeders'),
    exclude_short_drama: source.exclude_short_drama === true,
    exclude_mp_subscribed: source.exclude_mp_subscribed === true,
    version_policy: versionPolicy,
    unknown_seeders: unknownPolicy('unknown_seeders'),
    unknown_version: unknownPolicy('unknown_version'),
    remove_torrent_after_completion: source.remove_torrent_after_completion === true,
    free_guard_base_minutes: numeric('free_guard_base_minutes') ?? 30,
    free_guard_minutes_per_gib: numeric('free_guard_minutes_per_gib') ?? 2,
    free_pause_before_minutes: numeric('free_pause_before_minutes') ?? 10,
  }
}

const normalizeGlobalRules = (value: unknown): GlobalRssRules => {
  const rules = normalizeFilterRules(value)
  return {
    ...rules,
    enabled: Boolean(value && typeof value === 'object' && (value as Record<string, unknown>).enabled === true),
    same_release_group_after_first: Boolean(value && typeof value === 'object' && (value as Record<string, unknown>).same_release_group_after_first === true),
  }
}

const versionPolicyLabel = (value: FilterRules['version_policy']): string => ({
  any: '版本不限',
  normal_or_dv: '普通或 DV',
  dv_only: '仅 DV',
  normal_only: '仅普通版',
}[value])

const ruleSummary = (value: unknown): string => {
  const rules = normalizeFilterRules(value)
  const parts = [
    rules.media_types.length ? `类型 ${rules.media_types.map(mediaTypeLabel).join('/')}` : '',
    rules.media_categories.length ? `分类 ${rules.media_categories.join('/')}` : '',
    rules.include_keywords.length ? `包含 ${rules.include_keywords.join('/')}` : '',
    rules.exclude_keywords.length ? `排除 ${rules.exclude_keywords.join('/')}` : '',
    rules.years.length ? `年份 ${rules.years.join('/')}` : '',
    rules.resolutions.length ? `清晰度 ${rules.resolutions.join('/')}` : '',
    rules.required_tags.length ? `标签 ${rules.required_tags.join('/')}` : '',
    rules.exclude_tags.length ? `排除版本 ${rules.exclude_tags.join('/')}` : '',
    rules.min_seeders !== null ? `做种 > ${rules.min_seeders}` : '',
    rules.exclude_short_drama ? '排除短剧' : '',
    rules.exclude_mp_subscribed ? '排除 MP 已订阅' : '',
    rules.version_policy !== 'any' ? versionPolicyLabel(rules.version_policy) : '',
    value && typeof value === 'object' && (value as Record<string, unknown>).same_release_group_after_first === true ? '后续同一制作组' : '',
    rules.free_only ? '仅免费资源' : '',
    rules.remove_torrent_after_completion ? '完成后清理 qB' : '',
    rules.free_only ? `免费预留 ${rules.free_guard_base_minutes} 分钟 + 每 GiB ${rules.free_guard_minutes_per_gib} 分钟` : '',
    rules.free_only ? `提前 ${rules.free_pause_before_minutes} 分钟暂停` : '',
  ].filter(Boolean)
  return parts.length ? `${rules.mode === 'auto' ? '自动' : '手动'} · ${parts.join(' · ')}` : '未配置筛选条件'
}

const formRulePreview = computed(() => ruleSummary({
  media_types: feedForm.media_types,
  media_categories: feedForm.media_categories,
  include_keywords: parseList(feedForm.include_keywords),
  exclude_keywords: parseList(feedForm.exclude_keywords),
  years: parseList(feedForm.years),
  resolutions: parseList(feedForm.resolutions),
  required_tags: parseList(feedForm.required_tags),
  exclude_tags: parseList(feedForm.exclude_tags),
  free_only: feedForm.free_only,
  mode: feedForm.filter_mode,
  min_seeders: feedForm.min_seeders,
  exclude_short_drama: feedForm.exclude_short_drama,
  exclude_mp_subscribed: feedForm.exclude_mp_subscribed,
  version_policy: feedForm.version_policy,
  unknown_seeders: feedForm.unknown_seeders,
  unknown_version: feedForm.unknown_version,
  remove_torrent_after_completion: feedForm.remove_torrent_after_completion,
  free_guard_base_minutes: feedForm.free_guard_base_minutes,
  free_guard_minutes_per_gib: feedForm.free_guard_minutes_per_gib,
  free_pause_before_minutes: feedForm.free_pause_before_minutes,
}))

const feedName = (feedId: number): string => feeds.value.find(feed => feed.feed_id === feedId)?.name || `#${feedId}`

const lastErrorText = (value: unknown): string => {
  if (typeof value === 'string') return value
  if (value && typeof value === 'object' && 'message' in value) return String((value as { message?: unknown }).message || '')
  return stringify(value)
}

const isUncertainResult = (item: RssItem): boolean => item.status === 'SUBMISSION_UNCERTAIN'
  || (item.status === 'SUBMIT_FAILED'
    && /qB 返回空 hash，未能确认结果|qB 提交结果不确定/.test(lastErrorText(item.last_error)))

const statusLabel = (item: RssItem): string => {
  if (isUncertainResult(item)) return '结果不确定'
  return STATUS_LABELS[item.status] || item.status || '未知状态'
}

const statusType = (item: RssItem) => {
  if (item.status === 'SUBMITTED' || item.status === 'RECOGNIZED' || item.status === 'CLEANED') return 'success'
  if (item.status === 'SUBMIT_FAILED' && !isUncertainResult(item)) return 'danger'
  if (item.status === 'RECOGNITION_FAILED') return 'danger'
  if (item.status === 'SUBMITTING' || item.status === 'RECOGNIZING' || isUncertainResult(item)) return 'warning'
  return 'info'
}

const recheckReasonLabel = (reason: string | null | undefined): string => ({
  seeders_below_minimum: '做种数未达标',
  seeders_unknown: '做种数未知',
  free_status_unknown: '免费状态未知',
  version_unknown: '版本未知',
  detail_unavailable: '详情暂不可用',
  mp_subscription_unknown: 'MoviePilot 订阅状态未知',
}[reason || ''] || reason || '无需复查')

const recheckStateLabel = (item: RssItem): string => {
  if (isUncertainResult(item)) return 'qB 待核实'
  if (!item.recheck_reason) return item.last_rechecked_at ? '已复查' : '—'
  if (item.next_recheck_at && new Date(item.next_recheck_at).getTime() <= countdownNow.value) {
    return '待复查 · ' + recheckReasonLabel(item.recheck_reason)
  }
  return '复查中 · ' + recheckReasonLabel(item.recheck_reason)
}

const auditEventLabel = (eventType: string): string => ({
  discovered: 'RSS 已抓取',
  source_refreshed: 'RSS 信息有更新',
  detail_refreshed: '站点详情已刷新',
  detail_skipped: '跳过站点详情获取',
  detail_failed: '站点详情获取失败',
  recognized: '媒体识别完成',
  recognition_failed: '媒体识别失败',
  mp_subscription_checked: 'MoviePilot 订阅状态已核对',
  submitted: '已提交到 qB',
  submit_failed: 'qB 投递未确认成功',
  non_free_retained: '非免费记录已保留',
  rechecked: '规则复查完成',
  reconciled: '已与 qB 对账',
  free_deadline_paused: '免费截止保护已发送暂停请求',
  free_deadline_pause_unconfirmed: '暂停结果未确认（qB 文件缺失）',
  submission_uncertain: 'qB 结果待核实',
  reconciliation_checked: 'qB 对账未能确认',
  decision_changed: '人工审核决定变更',
}[eventType] || eventType)

const auditStatusLabel = (status: string | null): string => status
  ? STATUS_LABELS[status] || status
  : '—'

const auditDetailsSummary = (value: unknown): string => {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return ''
  const details = value as Record<string, unknown>
  const parts: string[] = []
  const freeInfo = details.free_info as Record<string, unknown> | undefined
  const swarmInfo = details.swarm_info as Record<string, unknown> | undefined
  const mpSubscription = details.mp_subscription as Record<string, unknown> | undefined
  const releaseInfo = details.release_info as Record<string, unknown> | undefined
  if (typeof details.tmdb_id === 'number' && typeof details.season_number === 'number') {
    parts.push(`TMDB ${details.tmdb_id} · S${String(details.season_number).padStart(2, '0')}`)
  }
  if (Array.isArray(details.episode_numbers)) {
    const episodes = details.episode_numbers
      .filter((value): value is number => typeof value === 'number')
      .map(value => `E${String(value).padStart(2, '0')}`)
    if (episodes.length) parts.push(`集数：${episodes.join('/')}`)
  }
  if (typeof freeInfo?.status === 'string') parts.push(`免费状态：${freeStatusLabel(freeInfo.status)}`)
  if (typeof swarmInfo?.seeders === 'number') parts.push(`做种：${swarmInfo.seeders}`)
  if (typeof mpSubscription?.status === 'string') {
    const status = mpSubscription.status === 'subscribed' ? '已订阅'
      : mpSubscription.status === 'not_subscribed' ? '未订阅' : '未知'
    parts.push(`MoviePilot：${status}`)
  }
  if (typeof mpSubscription?.reason === 'string') {
    parts.push(`MP原因：${mpSubscription.reason.slice(0, 120)}`)
  }
  if (releaseInfo) {
    const release = [releaseInfo.resolution, releaseInfo.video_codec, releaseInfo.hdr, releaseInfo.quality]
      .filter((value): value is string => typeof value === 'string' && Boolean(value))
    if (release.length) parts.push(`版本：${release.join(' ')}`)
  }
  if (typeof details.recheck_reason === 'string') {
    parts.push(`复查：${recheckReasonLabel(details.recheck_reason)}`)
  }
  if (typeof details.next_recheck_at === 'string') {
    parts.push(`下次复查：${formatDate(details.next_recheck_at)}`)
  }
  if (typeof details.http_status === 'number') parts.push(`HTTP ${details.http_status}`)
  if (typeof details.decision === 'string') {
    const previousDecision = details.previous_decision
    const transition = typeof previousDecision === 'string' && previousDecision !== details.decision
      ? `${decisionLabel(previousDecision)} → ${decisionLabel(details.decision)}`
      : decisionLabel(details.decision)
    parts.push(`判定：${transition}`)
  }
  if (typeof details.title === 'string') parts.push(details.title)
  return parts.join(' · ')
}

const canSubmit = (item: RssItem): boolean => item.decision === 'approve'
  && !item.qb_hash
  && !['SUBMITTED', 'SUBMITTING', 'SUBMISSION_UNCERTAIN'].includes(item.status)

const canRecognize = (item: RssItem): boolean => !item.qb_hash
  && !['SUBMITTED', 'SUBMITTING', 'SUBMISSION_UNCERTAIN'].includes(item.status)

const canReview = (item: RssItem): boolean => !item.qb_hash
  && !['RECOGNIZING', 'SUBMITTED', 'SUBMITTING', 'SUBMISSION_UNCERTAIN'].includes(item.status)

const isRowSelectable = (item: RssItem): boolean => {
  if (['SUBMITTED', 'SUBMITTING', 'RECOGNIZING'].includes(item.status)) return false
  return selectedItems.value.some(selected => selected.item_id === item.item_id) || selectedItems.value.length < 50
}

const handleSelectionChange = (rows: RssItem[]) => {
  if (selectionAdjusting) return
  if (rows.length > 50) {
    const limitedRows = rows.slice(0, 50)
    selectionAdjusting = true
    itemsTableRef.value?.clearSelection()
    nextTick(() => {
      limitedRows.forEach(row => itemsTableRef.value?.toggleRowSelection(row, true))
      selectedItems.value = limitedRows
      selectionAdjusting = false
    })
    ElMessage.warning('批量识别最多选择 50 条，已保留前 50 条')
    return
  }
  selectedItems.value = rows
}

const clearItemSelection = () => {
  selectedItems.value = []
  itemsTableRef.value?.clearSelection()
}

const updateMobileLayout = (event: MediaQueryListEvent) => {
  clearItemSelection()
  isMobile.value = event.matches
}

const isItemSelected = (item: RssItem) => selectedItems.value.some(selected => selected.item_id === item.item_id)

const setItemSelected = (item: RssItem, checked: boolean) => {
  if (checked && isRowSelectable(item) && !isItemSelected(item)) {
    selectedItems.value.push(item)
  } else if (!checked) {
    selectedItems.value = selectedItems.value.filter(selected => selected.item_id !== item.item_id)
  }
}

const fetchFeeds = async () => {
  feedsLoading.value = true
  try {
    const response = await axios.get<RssFeed[]>('/api/rss/feeds')
    feeds.value = response.data || []
    feedsError.value = ''
  } catch (error) {
    feeds.value = []
    feedsError.value = getErrorMessage(error, '加载 RSS 订阅失败')
    ElMessage.error(feedsError.value)
  } finally {
    feedsLoading.value = false
  }
}

const fetchQbConfigs = async () => {
  try {
    const response = await axios.get<QbConfig[]>('/api/qb/configs')
    qbConfigs.value = response.data || []
  } catch (error) {
    qbConfigs.value = []
    ElMessage.error(getErrorMessage(error, '加载 qB 实例失败'))
  }
}

const fetchCategoryConfig = async () => {
  try {
    const response = await axios.get<CategoryConfig>('/api/categories')
    if (response.data?.all?.length) categoryConfig.value = response.data
  } catch (error) {
    console.warn('加载 RSS 分类失败，使用内置分类', error)
  }
}

const fetchItems = async () => {
  clearItemSelection()
  itemsLoading.value = true
  try {
    const params: Record<string, string | number> = { page: page.value, page_size: pageSize.value }
    if (filters.feed_id) params.feed_id = filters.feed_id
    if (filters.status) params.status = filters.status
    if (filters.media_type) params.media_type = filters.media_type
    if (filters.category) params.category = filters.category
    if (filters.keyword.trim()) params.keyword = filters.keyword.trim()
    if (filters.free_status) params.free_status = filters.free_status
    const response = await axios.get<PaginatedResponse<RssItem>>('/api/rss/items', { params })
    items.value = response.data.items || []
    total.value = response.data.total || 0
    itemsError.value = ''
  } catch (error) {
    items.value = []
    total.value = 0
    itemsError.value = getErrorMessage(error, '加载 RSS 条目失败')
    ElMessage.error(itemsError.value)
  } finally {
    itemsLoading.value = false
  }
}

const fetchGlobalRules = async () => {
  try {
    const response = await axios.get<GlobalRssRules>('/api/rss/automation/config')
    Object.assign(globalRules, normalizeGlobalRules(response.data))
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '加载 RSS 全局规则失败'))
  }
}

const saveGlobalRules = async () => {
  globalRulesSaving.value = true
  try {
    const response = await axios.put<GlobalRssRules>('/api/rss/automation/config', {
      ...globalRules,
      media_types: globalRules.media_types,
      media_categories: globalRules.media_categories,
    })
    Object.assign(globalRules, normalizeGlobalRules(response.data))
    globalRulesVisible.value = false
    ElMessage.success('RSS 全局规则已保存')
    await fetchItems()
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '保存 RSS 全局规则失败'))
  } finally {
    globalRulesSaving.value = false
  }
}

const refreshAll = async () => {
  await Promise.all([fetchFeeds(), fetchItems(), fetchQbConfigs(), fetchCleanupConfig(), fetchGlobalRules(), fetchCategoryConfig()])
}

const fetchCleanupConfig = async () => {
  try {
    const response = await axios.get<RssCleanupConfig>('/api/rss/cleanup/config')
    Object.assign(cleanupConfig, response.data)
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '加载 RSS 清理任务配置失败'))
  }
}

const saveCleanupConfig = async () => {
  cleanupConfigSaving.value = true
  try {
    const response = await axios.put<RssCleanupConfig>('/api/rss/cleanup/config', {
      cron_expression: cleanupConfig.cron_expression.trim(),
      is_active: cleanupConfig.is_active,
    })
    Object.assign(cleanupConfig, response.data)
    cleanupConfigVisible.value = false
    ElMessage.success(cleanupConfig.is_active ? 'RSS 清理任务已启用' : 'RSS 清理任务已停用')
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '保存 RSS 清理任务失败'))
  } finally {
    cleanupConfigSaving.value = false
  }
}

const loadCd2SourceStatus = async () => {
  try {
    const { data } = await axios.get<Cd2SourceStatus>('/api/rss/cd2-upload/status')
    cd2SourceStatus.value = data
  } catch {
    // Non-blocking diagnostic status fetch
  }
}

const openCd2UploadConfig = async () => {
  cd2UploadRules.value = null
  cd2UploadSavedSnapshots.value = {}
  cd2UploadRuleIndex.value = 0
  cd2UploadVisible.value = true
  cd2UploadLoading.value = true
  try {
    const { data } = await axios.get<{ rules: RssCd2UploadConfig[] }>('/api/rss/cd2-upload/config')
    cd2UploadRules.value = data.rules
    const snapshots: Record<string, string> = {}
    for (const rule of data.rules) {
      if (rule.id) snapshots[rule.id] = JSON.stringify(rule)
    }
    cd2UploadSavedSnapshots.value = snapshots
    loadCd2SourceStatus()
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '加载秒传设置失败'))
  } finally {
    cd2UploadLoading.value = false
  }
}

const addCd2UploadRule = () => {
  if (!cd2UploadRules.value) return
  cd2UploadRules.value.push({
    id: null, name: '', enabled: false, source_root: '', scan_root: '', scan_source: false,
    source_completed_only: false, target_dir: '', cron_expression: '', nas_ssh_host: '', nas_ssh_port: null,
  })
  cd2UploadRuleIndex.value = cd2UploadRules.value.length - 1
}

const removeCd2UploadRule = () => {
  if (!cd2UploadRules.value) return
  cd2UploadRules.value.splice(cd2UploadRuleIndex.value, 1)
  cd2UploadRuleIndex.value = Math.max(0, Math.min(cd2UploadRuleIndex.value, cd2UploadRules.value.length - 1))
}

const saveCd2UploadConfig = async () => {
  if (!cd2UploadRules.value) return
  cd2UploadSaving.value = true
  try {
    const { data } = await axios.put<{ rules: RssCd2UploadConfig[] }>('/api/rss/cd2-upload/config', { rules: cd2UploadRules.value })
    cd2UploadRules.value = data.rules
    const snapshots: Record<string, string> = {}
    for (const rule of data.rules) {
      if (rule.id) snapshots[rule.id] = JSON.stringify(rule)
    }
    cd2UploadSavedSnapshots.value = snapshots
    cd2UploadVisible.value = false
    ElMessage.success('秒传设置已保存')
    loadCd2SourceStatus()
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '保存秒传设置失败'))
  } finally {
    cd2UploadSaving.value = false
  }
}

const triggerCd2SourceScan = async (ruleId?: string | null) => {
  if (ruleId && cd2CurrentRuleDirty.value) {
    ElMessage.warning('当前规则有未保存修改，请先点击「保存」后再扫描源目录')
    return
  }
  cd2SourceScanning.value = true
  try {
    const { data } = await axios.post<{ status: string; rule_ids: string[]; scan_ids: number[]; message: string }>(
      '/api/rss/cd2-upload/scan-source',
      { rule_id: ruleId || null },
    )
    ElMessage.success(data.message || '已加入源目录扫描队列')
    loadCd2SourceStatus()
    if (cd2UploadLogsVisible.value) {
      window.setTimeout(() => loadCd2UploadLogs(1), 1500)
    }
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '加入源目录扫描队列失败'))
  } finally {
    cd2SourceScanning.value = false
  }
}

const loadCd2UploadLogs = async (page: number) => {
  cd2UploadLogsLoading.value = true
  cd2UploadLogsError.value = ''
  cd2UploadLogPage.value = page
  try {
    const { data } = await axios.get<{ items: Cd2UploadLog[]; total: number }>('/api/rss/cd2-upload/logs', {
      params: { status: cd2UploadLogStatus.value || undefined, page, page_size: cd2UploadLogPageSize },
    })
    cd2UploadLogs.value = data.items
    cd2UploadLogTotal.value = data.total
  } catch (error) {
    cd2UploadLogs.value = []
    cd2UploadLogTotal.value = 0
    cd2UploadLogsError.value = getErrorMessage(error, '加载秒传记录失败')
  } finally {
    cd2UploadLogsLoading.value = false
  }
}

const openCd2UploadLogs = () => {
  cd2UploadLogsVisible.value = true
  loadCd2SourceStatus()
  loadCd2UploadLogs(1)
}

const resetForm = () => {
  Object.assign(feedForm, {
    name: '',
    url: '',
    qb_config_id: '',
    save_path: '',
    category: '',
    tags: '',
    media_types: [],
    media_categories: [],
    include_keywords: '',
    exclude_keywords: '',
    years: '',
    resolutions: '',
    required_tags: '',
    exclude_tags: '',
    filter_mode: 'manual',
    free_only: false,
    min_seeders: null,
    exclude_short_drama: false,
    exclude_mp_subscribed: false,
    version_policy: 'any',
    unknown_seeders: 'hold',
    unknown_version: 'hold',
    remove_torrent_after_completion: false,
    free_guard_base_minutes: 30,
    free_guard_minutes_per_gib: 2,
    free_pause_before_minutes: 10,
    enabled: true,
    auto_submit: false,
  })
  feedFormRef.value?.clearValidate()
}

const openCreate = () => {
  editingFeed.value = null
  resetForm()
  dialogVisible.value = true
}

const openEdit = (feed: RssFeed) => {
  editingFeed.value = feed
  const rules = normalizeFilterRules(feed.filter_rules)
  Object.assign(feedForm, {
    name: feed.name,
    url: '',
    qb_config_id: feed.qb_config_id || '',
    save_path: feed.save_path,
    category: feed.category || '',
    tags: Array.isArray(feed.tags) ? feed.tags.join(', ') : '',
    media_types: rules.media_types,
    media_categories: rules.media_categories,
    include_keywords: rules.include_keywords.join(', '),
    exclude_keywords: rules.exclude_keywords.join(', '),
    years: rules.years.join(', '),
    resolutions: rules.resolutions.join(', '),
    required_tags: rules.required_tags.join(', '),
    exclude_tags: rules.exclude_tags.join(', '),
    filter_mode: rules.mode,
    free_only: rules.free_only,
    min_seeders: rules.min_seeders,
    exclude_short_drama: rules.exclude_short_drama,
    exclude_mp_subscribed: rules.exclude_mp_subscribed,
    version_policy: rules.version_policy,
    unknown_seeders: rules.unknown_seeders,
    unknown_version: rules.unknown_version,
    remove_torrent_after_completion: rules.remove_torrent_after_completion,
    free_guard_base_minutes: rules.free_guard_base_minutes,
    free_guard_minutes_per_gib: rules.free_guard_minutes_per_gib,
    free_pause_before_minutes: rules.free_pause_before_minutes,
    enabled: feed.enabled,
    auto_submit: feed.auto_submit,
  })
  dialogVisible.value = true
}

const saveFeed = async () => {
  if (!feedFormRef.value || !(await feedFormRef.value.validate().catch(() => false))) return
  savingFeed.value = true
  const rssUrl = feedForm.url.trim()
  const payload = {
    name: feedForm.name.trim(),
    ...(editingFeed.value && !rssUrl ? {} : { url: rssUrl }),
    qb_config_id: feedForm.qb_config_id || null,
    save_path: feedForm.save_path.trim(),
    category: feedForm.category.trim() || null,
    tags: parseTags(feedForm.tags),
    filter_rules: {
      media_types: feedForm.media_types,
      media_categories: feedForm.media_categories,
      include_keywords: parseList(feedForm.include_keywords),
      exclude_keywords: parseList(feedForm.exclude_keywords),
      years: parseList(feedForm.years),
      resolutions: parseList(feedForm.resolutions),
      required_tags: parseList(feedForm.required_tags),
      exclude_tags: parseList(feedForm.exclude_tags),
      free_only: feedForm.free_only,
      mode: feedForm.filter_mode,
      min_seeders: feedForm.min_seeders,
      exclude_short_drama: feedForm.exclude_short_drama,
      exclude_mp_subscribed: feedForm.exclude_mp_subscribed,
      version_policy: feedForm.version_policy,
      unknown_seeders: feedForm.unknown_seeders,
      unknown_version: feedForm.unknown_version,
      remove_torrent_after_completion: feedForm.remove_torrent_after_completion,
      free_guard_base_minutes: feedForm.free_guard_base_minutes,
      free_guard_minutes_per_gib: feedForm.free_guard_minutes_per_gib,
      free_pause_before_minutes: feedForm.free_pause_before_minutes,
    },
    enabled: feedForm.enabled,
    auto_submit: feedForm.auto_submit,
  }
  try {
    if (editingFeed.value) {
      await axios.put(`/api/rss/feeds/${editingFeed.value.feed_id}`, payload)
      ElMessage.success('RSS 订阅已更新')
    } else {
      await axios.post('/api/rss/feeds', payload)
      ElMessage.success('RSS 订阅已创建')
    }
    dialogVisible.value = false
    await fetchFeeds()
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '保存 RSS 订阅失败'))
  } finally {
    savingFeed.value = false
  }
}

const batchRecognize = async () => {
  const itemIds = selectedItems.value.slice(0, 50).map(item => item.item_id)
  if (!itemIds.length) return
  batchRecognizeLoading.value = true
  try {
    const response = await axios.post<BatchRecognizeResult>('/api/rss/items/batch-recognize', { item_ids: itemIds })
    const result = response.data
    const summary = `成功 ${result.recognized}，失败 ${result.failed}，跳过 ${result.skipped}`
    result.failed || result.skipped ? ElMessage.warning(`批量识别完成：${summary}`) : ElMessage.success(`批量识别完成：${summary}`)
    clearItemSelection()
    await fetchItems()
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '批量识别失败'))
  } finally {
    batchRecognizeLoading.value = false
  }
}

const batchRecheck = async () => {
  const itemIds = selectedItems.value.slice(0, 50).map(item => item.item_id)
  if (!itemIds.length) return
  batchRecheckLoading.value = true
  try {
    const response = await axios.post<BatchRecheckResult>('/api/rss/items/batch-recheck', { item_ids: itemIds })
    const result = response.data
    const summary = '规则复查 ' + result.rechecked + '，qB 对账 ' + result.reconciled
      + '，失败 ' + result.failed + '，跳过 ' + result.skipped
    result.failed || result.skipped
      ? ElMessage.warning('批量复查完成：' + summary)
      : ElMessage.success('批量复查完成：' + summary)
    clearItemSelection()
    await fetchItems()
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '批量复查失败'))
  } finally {
    batchRecheckLoading.value = false
  }
}

const deleteFeed = async (feed: RssFeed) => {
  try {
    await ElMessageBox.confirm(`确定删除订阅“${feed.name}”吗？已有条目会保留。`, '删除 RSS 订阅', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
    await axios.delete(`/api/rss/feeds/${feed.feed_id}`)
    ElMessage.success('RSS 订阅已删除')
    if (filters.feed_id === String(feed.feed_id)) filters.feed_id = ''
    await Promise.all([fetchFeeds(), fetchItems()])
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(getErrorMessage(error, '删除失败'))
  }
}

const cleanupNonFreeItems = async () => {
  try {
    await ElMessageBox.confirm(
      '此检查不会删除任何 RSS 记录，只统计已确认非免费且尚未投递的条目，并保留完整历史。继续吗？',
      '检查非免费 RSS 记录',
      { type: 'info', confirmButtonText: '检查并保留', cancelButtonText: '取消' },
    )
    cleanupLoading.value = true
    const response = await axios.post<{ deleted: number; retained: number; skipped: number }>('/api/rss/items/cleanup-non-free')
    ElMessage.success(`确认非免费 ${response.data.retained} 条并保留记录，另有 ${response.data.skipped} 条跳过`)
    await fetchItems()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(getErrorMessage(error, '检查非免费记录失败'))
  } finally {
    cleanupLoading.value = false
  }
}

const cleanupCompletedItems = async () => {
  try {
    await ElMessageBox.confirm(
      '只会删除 qB 中已完成的 RSS 任务记录，下载文件会保留。继续吗？',
      '清理已完成 qB 任务',
      { type: 'warning', confirmButtonText: '清理', cancelButtonText: '取消' },
    )
    completedCleanupLoading.value = true
    const response = await axios.post<{ checked: number; cleaned: number; skipped: number; failed: number }>('/api/rss/items/cleanup-completed')
    const result = response.data
    if (result.failed) {
      ElMessage.warning(`已清理 ${result.cleaned} 条，跳过 ${result.skipped} 条，失败 ${result.failed} 条`)
    } else {
      ElMessage.success(`已清理 ${result.cleaned} 条，跳过 ${result.skipped} 条`)
    }
    await fetchItems()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(getErrorMessage(error, '清理已完成 qB 任务失败'))
  } finally {
    completedCleanupLoading.value = false
  }
}

const pollFeed = async (feed: RssFeed) => {
  pollLoadingId.value = feed.feed_id
  try {
    const response = await axios.post<PollResult>(`/api/rss/feeds/${feed.feed_id}/poll`)
    const result = response.data
    const summary = `获取 ${result.fetched}，新增 ${result.created}，识别 ${result.recognized}，失败 ${result.recognition_failed}，跳过 ${result.skipped}`
    result.errors.length ? ElMessage.warning(`轮询完成：${summary}`) : ElMessage.success(`轮询完成：${summary}`)
    await Promise.all([fetchFeeds(), fetchItems()])
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '测试/手动轮询失败'))
  } finally {
    pollLoadingId.value = null
  }
}

const applyFilters = () => {
  page.value = 1
  fetchItems()
}

const quickFilterTv = () => {
  filters.media_type = '电视剧'
  page.value = 1
  fetchItems()
}

const handleMediaTypeChange = () => {
  if (filters.category && !secondaryCategoryOptions.value.includes(filters.category)) {
    filters.category = ''
  }
  applyFilters()
}

const resetFilters = () => {
  Object.assign(filters, { feed_id: '', status: '', media_type: '', category: '', keyword: '', free_status: '' })
  page.value = 1
  fetchItems()
}

const openDetail = async (item: RssItem) => {
  selectedItem.value = item
  detailVisible.value = true
  detailLoading.value = true
  try {
    const response = await axios.get<RssItem>(`/api/rss/items/${item.item_id}`)
    selectedItem.value = response.data
    await fetchAuditEvents(item.item_id)
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '加载条目详情失败'))
  } finally {
    detailLoading.value = false
  }
}

const fetchAuditEvents = async (itemId = selectedItem.value?.item_id) => {
  if (!itemId) return
  auditEventsLoading.value = true
  try {
    const response = await axios.get<{ events: RssAuditEvent[] }>(`/api/rss/items/${itemId}/events`)
    auditEvents.value = response.data.events
  } catch (error) {
    auditEvents.value = []
    ElMessage.error(getErrorMessage(error, '加载处理记录失败'))
  } finally {
    auditEventsLoading.value = false
  }
}

const refreshItemDetail = async () => {
  if (!selectedItem.value) return
  detailRefreshLoading.value = true
  try {
    const response = await axios.post<RssItem>(`/api/rss/items/${selectedItem.value.item_id}/refresh-detail`)
    selectedItem.value = response.data
    await fetchAuditEvents(response.data.item_id)
    const index = items.value.findIndex(row => row.item_id === response.data.item_id)
    if (index >= 0) items.value[index] = response.data
    ElMessage.success('站点详情已刷新')
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '刷新站点详情失败'))
  } finally {
    detailRefreshLoading.value = false
  }
}

const retryRecognition = async (item: RssItem) => {
  recognizeLoadingId.value = item.item_id
  try {
    const response = await axios.post<RssItem>(`/api/rss/items/${item.item_id}/recognize`)
    selectedItem.value = response.data
    await fetchAuditEvents(response.data.item_id)
    response.data.status === 'RECOGNIZED'
      ? ElMessage.success('识别成功')
      : ElMessage.warning('识别仍未成功，请查看错误摘要')
    await fetchItems()
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '重试识别失败'))
  } finally {
    recognizeLoadingId.value = null
  }
}

const recheckItem = async (item: RssItem) => {
  recheckLoadingId.value = item.item_id
  try {
    const response = await axios.post<RssItem>('/api/rss/items/' + item.item_id + '/recheck')
    selectedItem.value = response.data
    await fetchAuditEvents(response.data.item_id)
    const index = items.value.findIndex(row => row.item_id === response.data.item_id)
    if (index >= 0) items.value[index] = response.data
    if (response.data.status === 'SUBMITTED') {
      ElMessage.success('qB 任务已核实并关联到此条目')
    } else if (response.data.recheck_reason) {
      ElMessage.warning('复查完成：' + (response.data.decision_reason || '仍待确认'))
    } else {
      ElMessage.success('规则复查完成')
    }
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '复查失败'))
  } finally {
    recheckLoadingId.value = null
  }
}

const submitItem = async (item: RssItem) => {
  submitLoadingId.value = item.item_id
  try {
    const response = await axios.post<RssItem>(`/api/rss/items/${item.item_id}/submit`)
    selectedItem.value = response.data
    await fetchAuditEvents(response.data.item_id)
    if (isUncertainResult(response.data)) {
      ElMessage.warning('qB 返回成功但未确认到任务；可稍后重试回查')
    } else if (response.data.status === 'SUBMIT_FAILED') {
      ElMessage.error('投递失败，请查看错误摘要后重试')
    } else {
      ElMessage.success('qB 已接受任务')
    }
    await fetchItems()
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '提交 qB 失败'))
  } finally {
    submitLoadingId.value = null
  }
}

const decideItem = async (item: RssItem, decision: 'approve' | 'reject' | 'pending') => {
  let reason: string | undefined
  if (decision === 'reject') {
    try {
      const prompt = await ElMessageBox.prompt('请输入拒绝原因', '拒绝 RSS 条目', {
        confirmButtonText: '确认拒绝',
        cancelButtonText: '取消',
        inputType: 'textarea',
        inputValidator: value => Boolean(value.trim()) || '拒绝原因不能为空',
      })
      reason = prompt.value.trim()
    } catch (error) {
      if (error !== 'cancel' && error !== 'close') {
        ElMessage.error(getErrorMessage(error, '填写拒绝原因失败'))
      }
      return
    }
  }

  decisionLoadingId.value = item.item_id
  try {
    const response = await axios.post<RssItem>(`/api/rss/items/${item.item_id}/decision`, {
      decision,
      reason,
    })
    const message = decision === 'approve'
      ? '条目已批准'
      : decision === 'reject'
        ? '条目已拒绝'
        : '条目已恢复待审'
    ElMessage.success(message)
    await Promise.all([fetchItems(), openDetail(response.data)])
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '更新审核决定失败'))
  } finally {
    decisionLoadingId.value = null
  }
}

onMounted(() => {
  mobileQuery.addEventListener('change', updateMobileLayout)
  countdownTimer = setInterval(() => {
    countdownNow.value = Date.now()
  }, 60_000)
  refreshAll()
})

onUnmounted(() => {
  mobileQuery.removeEventListener('change', updateMobileLayout)
  if (countdownTimer) clearInterval(countdownTimer)
})
</script>

<template>
  <div class="rss-page">
    <header class="page-header cinema-header">
      <div class="title-wrap">
        <div class="title-icon"><Rss :size="17" /></div>
        <h2 class="cinema-title">RSS 下载</h2>
      </div>
      <div class="header-actions cinema-header-actions">
        <el-button :loading="feedsLoading || itemsLoading" @click="refreshAll">
          <RefreshCw :size="15" />刷新
        </el-button>
        <el-button :loading="cd2UploadLogsLoading" @click="openCd2UploadLogs">秒传记录</el-button>
        <el-dropdown trigger="click">
          <el-button>更多<ChevronDown :size="14" /></el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item :disabled="cd2UploadLoading" @click="openCd2UploadConfig">秒传设置</el-dropdown-item>
              <el-dropdown-item @click="globalRulesVisible = true">全局规则</el-dropdown-item>
              <el-dropdown-item @click="cleanupConfigVisible = true">保留检查设置</el-dropdown-item>
              <el-dropdown-item divided :disabled="cleanupLoading" @click="cleanupNonFreeItems">检查非免费</el-dropdown-item>
              <el-dropdown-item :disabled="completedCleanupLoading" @click="cleanupCompletedItems">清理已完成 qB</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button type="primary" @click="openCreate"><Plus :size="15" />新建订阅</el-button>
      </div>
    </header>

    <div class="rss-body">
    <el-alert
      v-if="feedsError"
      class="state-alert"
      type="error"
      :title="feedsError"
      show-icon
      :closable="false"
    />
    <el-alert
      v-if="itemsError"
      class="state-alert"
      type="error"
      :title="itemsError"
      show-icon
      :closable="false"
    />

    <section class="panel feed-panel" v-loading="feedsLoading">
      <div class="panel-heading">
        <div>
          <h3>订阅源</h3>
          <span>{{ feeds.length }} 个订阅<span v-if="!isMobile"> · 全局规则：{{ globalRules.enabled ? ruleSummary(globalRules) : '未启用' }}</span></span>
        </div>
        <el-button v-if="isMobile" text :aria-expanded="mobileFeedsExpanded" aria-controls="rss-feed-grid"
          @click="mobileFeedsExpanded = !mobileFeedsExpanded">{{ mobileFeedsExpanded ? '收起' : '展开' }}</el-button>
      </div>
      <el-empty v-if="!feedsLoading && !feeds.length && (!isMobile || mobileFeedsExpanded)" description="暂无 RSS 订阅">
        <el-button type="primary" @click="openCreate">创建第一个订阅</el-button>
      </el-empty>
      <div v-else v-show="!isMobile || mobileFeedsExpanded" id="rss-feed-grid" class="feed-grid">
        <article v-for="feed in feeds" :key="feed.feed_id" class="feed-card">
          <div class="feed-main">
            <div class="feed-name-row">
              <span class="feed-name">{{ feed.name }}</span>
              <el-tag size="small" :type="feed.enabled ? 'success' : 'info'">{{ feed.enabled ? '启用' : '停用' }}</el-tag>
              <el-tag v-if="feed.auto_submit" size="small" type="danger">自动提交</el-tag>
            </div>
            <div class="feed-url">{{ safeUrlSummary(feed.url) }}</div>
            <div class="feed-meta">
              <span>qB：{{ qbConfigs.find(qb => qb.id === feed.qb_config_id)?.name || '未选择' }}</span>
              <span>目录：{{ feed.save_path }}</span>
              <span>分类：{{ feed.category || '—' }}</span>
              <span>标签：{{ displayTags(feed.tags) }}</span>
              <span class="rule-summary">匹配：{{ ruleSummary(feed.filter_rules) }}</span>
            </div>
            <div class="feed-state" :class="{ error: feed.last_error }">
              上次获取：{{ formatDate(feed.last_fetched_at) }}
              <template v-if="feed.last_http_status"> · HTTP {{ feed.last_http_status }}</template>
              <template v-if="feed.last_error"> · {{ stringify(feed.last_error) }}</template>
            </div>
          </div>
          <div class="card-actions">
            <el-button
              size="small"
              :loading="pollLoadingId === feed.feed_id"
              @click="pollFeed(feed)"
            ><FileSearch :size="14" />测试/轮询</el-button>
            <el-button size="small" @click="openEdit(feed)"><Edit3 :size="14" />编辑</el-button>
            <el-button size="small" type="danger" plain @click="deleteFeed(feed)"><Trash2 :size="14" />删除</el-button>
          </div>
        </article>
      </div>
    </section>

    <section class="panel item-panel">
      <div class="panel-heading item-heading">
        <div><h3>下载条目</h3><span>共 {{ total }} 条</span></div>
        <div class="item-heading-actions">
          <div v-if="!isMobile || selectedItems.length" class="batch-actions">
          <el-button
            type="primary"
            :loading="batchRecognizeLoading"
            :disabled="!selectedItems.length"
            @click="batchRecognize"
          >批量识别（{{ selectedItems.length }}）</el-button>
          <el-button
            type="warning"
            :loading="batchRecheckLoading"
            :disabled="!selectedItems.length"
            @click="batchRecheck"
          >批量复查（{{ selectedItems.length }}）</el-button>
          </div>
          <div class="filters" :class="{ 'filters-expanded': mobileFiltersExpanded }" id="rss-item-filters">
          <div class="item-search">
            <el-input v-model="filters.keyword" clearable placeholder="搜索剧名或原标题" @keyup.enter="applyFilters">
              <template #prefix><Search :size="14" /></template>
            </el-input>
            <el-button @click="applyFilters">搜索</el-button>
          </div>
          <el-select class="advanced-filter" v-model="filters.feed_id" clearable placeholder="全部订阅" @change="applyFilters">
            <el-option v-for="feed in feeds" :key="feed.feed_id" :label="feed.name" :value="String(feed.feed_id)" />
          </el-select>
          <el-select v-model="filters.status" clearable placeholder="全部状态" @change="applyFilters">
            <el-option :label="STATUS_LABELS.DISCOVERED" value="DISCOVERED" />
            <el-option :label="STATUS_LABELS.RECOGNIZING" value="RECOGNIZING" />
            <el-option :label="STATUS_LABELS.RECOGNIZED" value="RECOGNIZED" />
            <el-option :label="STATUS_LABELS.RECOGNITION_FAILED" value="RECOGNITION_FAILED" />
            <el-option :label="STATUS_LABELS.SUBMITTING" value="SUBMITTING" />
            <el-option :label="STATUS_LABELS.SUBMITTED" value="SUBMITTED" />
            <el-option :label="STATUS_LABELS.CLEANED" value="CLEANED" />
            <el-option :label="STATUS_LABELS.SUBMIT_FAILED" value="SUBMIT_FAILED" />
            <el-option :label="STATUS_LABELS.SUBMISSION_UNCERTAIN" value="SUBMISSION_UNCERTAIN" />
          </el-select>
          <el-button v-if="isMobile" :aria-expanded="mobileFiltersExpanded" aria-controls="rss-item-filters"
            @click="mobileFiltersExpanded = !mobileFiltersExpanded">{{ mobileFiltersExpanded ? '收起筛选' : '更多筛选' }}</el-button>
          <el-select class="advanced-filter" v-model="filters.free_status" clearable placeholder="全部免费状态" @change="applyFilters">
            <el-option label="全部" value="all" />
            <el-option label="免费" value="free" />
            <el-option label="非免费" value="not_free" />
            <el-option label="未知" value="unknown" />
          </el-select>
          <el-select class="advanced-filter" v-model="filters.media_type" clearable filterable placeholder="全部媒体类型" @change="handleMediaTypeChange">
            <el-option v-for="option in MEDIA_TYPE_OPTIONS" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
          <el-select class="advanced-filter" v-model="filters.category" clearable filterable placeholder="全部二级分类" @change="applyFilters">
            <el-option v-for="category in secondaryCategoryOptions" :key="category" :label="category" :value="category" />
          </el-select>
          <el-button class="advanced-filter" :type="filters.media_type === '电视剧' ? 'primary' : 'default'" @click="quickFilterTv">仅电视剧</el-button>
          <el-button class="advanced-filter" text @click="resetFilters">重置</el-button>
          </div>
        </div>
      </div>

      <div v-if="isMobile" class="mobile-items" v-loading="itemsLoading">
        <el-empty v-if="!itemsLoading && !items.length" description="没有符合条件的 RSS 条目" :image-size="64" />
        <article v-for="item in items" :key="item.item_id" class="mobile-item">
          <div class="mobile-item-top cinema-nums">
            <span>{{ feedName(item.feed_id) }} · {{ formatDate(item.published_at) }}</span>
            <el-tag size="small" :type="statusType(item)">{{ statusLabel(item) }}</el-tag>
          </div>
          <button class="mobile-item-title" type="button" @click="openDetail(item)">
            {{ item.recognition_data?.tmdb_name || item.title }}
          </button>
          <p v-if="item.recognition_data?.tmdb_name && item.recognition_data.tmdb_name !== item.title" class="mobile-release">{{ item.title }}</p>
          <div class="mobile-item-meta cinema-nums">
            <el-tag size="small" :type="freeStatusType(effectiveFreeStatus(item.free_info))">{{ freeStatusLabel(effectiveFreeStatus(item.free_info)) }}</el-tag>
            <span v-if="item.free_info?.free_until">{{ formatRemaining(item.free_info) }}</span>
            <span v-if="item.video_size" class="cinema-mono">{{ formatVideoSize(item.video_size) }}</span>
            <span>{{ formatSwarmInfo(item.swarm_info) }}</span>
          </div>
          <p v-if="item.last_error" class="mobile-item-error">{{ lastErrorText(item.last_error) }}</p>
          <div class="mobile-item-actions">
            <el-checkbox :model-value="isItemSelected(item)" :disabled="!isRowSelectable(item)"
              :aria-label="'选择 ' + item.title" @change="setItemSelected(item, $event === true)">选择</el-checkbox>
            <div>
              <el-button v-if="canSubmit(item)" link type="warning" :loading="submitLoadingId === item.item_id"
                @click="submitItem(item)">{{ item.status === 'SUBMIT_FAILED' ? '重试投递' : '提交 qB' }}</el-button>
              <el-button link type="primary" @click="openDetail(item)">详情</el-button>
            </div>
          </div>
        </article>
      </div>
      <el-table v-else
        ref="itemsTableRef"
        v-loading="itemsLoading"
        :data="items"
        class="rss-table"
        empty-text="没有符合条件的 RSS 条目"
        @row-click="openDetail"
        @selection-change="handleSelectionChange"
      >
        <el-table-column type="selection" width="48" :selectable="isRowSelectable" />
        <el-table-column prop="title" label="原标题" min-width="220" show-overflow-tooltip />
        <el-table-column label="来源" width="130">
          <template #default="{ row }">{{ feedName(row.feed_id) }}</template>
        </el-table-column>
        <el-table-column label="发布时间" width="168">
          <template #default="{ row }"><span class="cinema-nums date-text">{{ formatDate(row.published_at) }}</span></template>
        </el-table-column>
        <el-table-column label="处理状态" width="115">
          <template #default="{ row }"><el-tag size="small" :type="statusType(row)">{{ statusLabel(row) }}</el-tag></template>
        </el-table-column>
        <el-table-column label="复查状态" min-width="160">
          <template #default="{ row }">
            <div class="swarm-cell cinema-nums">
              <strong>{{ recheckStateLabel(row) }}</strong>
              <span v-if="row.last_rechecked_at">上次：{{ formatDate(row.last_rechecked_at) }}</span>
              <span v-if="row.next_recheck_at">下次：{{ formatDate(row.next_recheck_at) }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="免费状态" width="142">
          <template #default="{ row }">
            <div class="free-cell cinema-nums">
              <el-tag size="small" :type="freeStatusType(effectiveFreeStatus(row.free_info))">{{ freeStatusLabel(effectiveFreeStatus(row.free_info)) }}</el-tag>
              <span v-if="row.free_info?.free_until">{{ formatRemaining(row.free_info) }}</span>
              <span v-if="formatDownloadFactor(row.free_info)">{{ formatDownloadFactor(row.free_info) }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="视频大小" width="120">
          <template #default="{ row }"><span class="cinema-mono size-text">{{ formatVideoSize(row.video_size) }}</span></template>
        </el-table-column>
        <el-table-column label="做种情况" width="150">
          <template #default="{ row }">
            <div class="swarm-cell cinema-nums">
              <strong>{{ formatSwarmInfo(row.swarm_info) }}</strong>
              <span v-if="row.swarm_info?.completed !== null && row.swarm_info?.completed !== undefined">完成 {{ row.swarm_info.completed }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="版本信息" min-width="230" show-overflow-tooltip>
          <template #default="{ row }"><span class="release-text">{{ formatReleaseInfo(row.release_info) }}</span></template>
        </el-table-column>
        <el-table-column label="媒体信息" min-width="240">
          <template #default="{ row }">
            <div v-if="row.recognition_data" class="media-cell cinema-nums">
              <strong>{{ row.recognition_data.tmdb_name || row.recognition_data.title || '—' }}</strong>
              <span>{{ mediaTypeLabel(row.recognition_data.media_type) }} · {{ row.recognition_data.category || '未分类' }} · {{ row.recognition_data.year || '年份未知' }} · TMDB {{ row.recognition_data.tmdb_id || '—' }}</span>
              <span v-if="row.recognition_data.is_complete">
                全集<span v-if="row.recognition_data.total_seasons"> · {{ row.recognition_data.total_seasons }} 季</span><span v-if="row.recognition_data.total_episodes"> · {{ row.recognition_data.total_episodes }} 集</span>
              </span>
              <span v-else-if="row.recognition_data.season || row.recognition_data.episodes?.length">
                S{{ row.recognition_data.season ?? '—' }} · 集 {{ row.recognition_data.episodes?.join(', ') || '—' }}
              </span>
            </div>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="决策" width="100">
          <template #default="{ row }">{{ decisionLabel(row.decision) }}</template>
        </el-table-column>
        <el-table-column label="qB Hash" width="130" show-overflow-tooltip>
          <template #default="{ row }"><span class="cinema-mono hash-text">{{ row.qb_hash || '—' }}</span></template>
        </el-table-column>
        <el-table-column label="错误摘要" min-width="180" show-overflow-tooltip>
          <template #default="{ row }"><span class="error-text">{{ stringify(row.last_error) }}</span></template>
        </el-table-column>
        <el-table-column label="操作" fixed="right" width="170">
          <template #default="{ row }">
            <el-button link type="primary" @click.stop="openDetail(row)">查看详情</el-button>
            <el-button
              v-if="canSubmit(row)"
              link
              type="warning"
              :loading="submitLoadingId === row.item_id"
              @click.stop="submitItem(row)"
            >{{ row.status === 'SUBMIT_FAILED' ? '重试投递' : '提交 qB' }}</el-button>
          </template>
        </el-table-column>
      </el-table>

      <div v-if="total" class="pagination-wrap">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :total="total"
          :page-sizes="[20, 50, 100, 200]"
          :layout="isMobile ? 'prev, pager, next' : 'total, sizes, prev, pager, next'"
          :pager-count="isMobile ? 5 : 7"
          @current-change="fetchItems"
          @size-change="applyFilters"
        />
      </div>
    </section>
    </div>

    <el-dialog v-model="dialogVisible" :title="editingFeed ? '编辑 RSS 订阅' : '新建 RSS 订阅'" width="min(620px, 94vw)">
      <el-form ref="feedFormRef" :model="feedForm" :rules="feedRules" label-position="top">
        <div class="form-grid">
          <el-form-item label="订阅名称" prop="name"><el-input v-model="feedForm.name" /></el-form-item>
          <el-form-item label="启用状态"><el-switch v-model="feedForm.enabled" /></el-form-item>
        </div>
        <el-form-item label="RSS 地址" prop="url">
          <el-input v-model="feedForm.url" type="password" show-password :placeholder="editingFeed ? '留空保持原 RSS 地址；更换地址时再粘贴完整链接' : '粘贴完整 RSS 地址；凭证不会在页面回显'" />
          <div v-if="editingFeed" class="field-hint">编辑时留空会保留已保存的 RSS 地址；如需更换订阅，再粘贴新的完整链接。</div>
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="qB 实例">
            <el-select v-model="feedForm.qb_config_id" clearable placeholder="选择启用中的 qB 实例">
              <el-option v-for="config in activeQbConfigs" :key="config.id" :label="config.name" :value="config.id" />
            </el-select>
          </el-form-item>
          <el-form-item label="保存路径" prop="save_path"><el-input v-model="feedForm.save_path" /></el-form-item>
          <el-form-item label="分类"><el-input v-model="feedForm.category" /></el-form-item>
          <el-form-item label="记录标签（不投递 qB）"><el-input v-model="feedForm.tags" placeholder="多个标签用英文逗号分隔" /></el-form-item>
        </div>
        <div class="rule-editor">
          <div class="rule-editor-heading">
            <div><strong>筛选规则</strong><span>所有已配置条件都满足才会批准</span></div>
            <el-select v-model="feedForm.filter_mode" class="mode-select" aria-label="筛选模式">
              <el-option label="手动审核" value="manual" />
              <el-option label="自动决策" value="auto" />
            </el-select>
          </div>
          <el-form-item label="媒体类型">
            <el-select v-model="feedForm.media_types" multiple clearable filterable placeholder="不限制媒体类型">
              <el-option v-for="option in MEDIA_TYPE_OPTIONS" :key="option.value" :label="option.label" :value="option.value" />
            </el-select>
          </el-form-item>
          <el-form-item label="媒体分类">
            <el-select v-model="feedForm.media_categories" multiple clearable filterable placeholder="不限制二级分类">
              <el-option v-for="category in categoryConfig.all" :key="category" :label="category" :value="category" />
            </el-select>
          </el-form-item>
          <div class="form-grid">
            <el-form-item label="必须包含关键词">
              <el-input v-model="feedForm.include_keywords" placeholder="多个值用逗号分隔" />
            </el-form-item>
            <el-form-item label="排除关键词">
              <el-input v-model="feedForm.exclude_keywords" placeholder="优先于包含关键词" />
            </el-form-item>
            <el-form-item label="年份">
              <el-input v-model="feedForm.years" placeholder="例如 2025, 2026" />
            </el-form-item>
            <el-form-item label="清晰度">
              <el-input v-model="feedForm.resolutions" placeholder="例如 4K, 1080p" />
            </el-form-item>
          </div>
          <el-form-item label="必需标签">
            <el-input v-model="feedForm.required_tags" placeholder="例如 HDR, Dolby Vision；必须全部具备" />
          </el-form-item>
          <el-form-item label="排除版本标签">
            <el-input v-model="feedForm.exclude_tags" placeholder="例如 HQ, CAM；命中任一标签即排除" />
          </el-form-item>
          <div class="form-grid automation-rule-grid">
            <el-form-item label="最低做种数（严格大于）">
              <el-input-number v-model="feedForm.min_seeders" :min="0" :precision="0" controls-position="right" placeholder="不限制" />
            </el-form-item>
            <el-form-item label="版本策略">
              <el-select v-model="feedForm.version_policy" clearable>
                <el-option label="版本不限" value="any" />
                <el-option label="普通或 DV（排除 HQ、REMUX、60FPS、纯 HDR）" value="normal_or_dv" />
                <el-option label="仅 DV" value="dv_only" />
                <el-option label="仅普通版" value="normal_only" />
              </el-select>
            </el-form-item>
            <el-form-item label="未知做种/版本">
              <el-select v-model="feedForm.unknown_seeders">
                <el-option label="待确认，不自动投递" value="hold" />
                <el-option label="直接拒绝" value="reject" />
              </el-select>
            </el-form-item>
            <el-form-item label="未知版本处理">
              <el-select v-model="feedForm.unknown_version">
                <el-option label="待确认，不自动投递" value="hold" />
                <el-option label="直接拒绝" value="reject" />
              </el-select>
            </el-form-item>
          </div>
          <el-form-item label="排除短剧">
            <el-switch v-model="feedForm.exclude_short_drama" />
            <div class="field-hint">只根据明确的“短剧/微短剧/短剧集”标记判断，不按集数猜测。</div>
          </el-form-item>
          <el-form-item label="排除 MoviePilot 已订阅资源">
            <el-switch v-model="feedForm.exclude_mp_subscribed" />
            <div class="field-hint">按 TMDB + 季数核对 MP；已存在订阅会拦截，查询失败或信息不全时暂不自动投递。</div>
          </el-form-item>
          <div class="match-preview"><span>匹配预览</span>{{ formRulePreview }}</div>
        </div>
        <el-form-item label="自动提交">
          <div class="warning-switch">
            <el-switch v-model="feedForm.auto_submit" />
            <span>开启后会产生 qB 下载</span>
          </div>
          <div class="field-hint">默认关闭；只有规则或人工明确批准的条目才允许自动或手动投递。</div>
        </el-form-item>
        <el-form-item label="仅下载免费资源">
          <div class="warning-switch">
            <el-switch v-model="feedForm.free_only" />
            <span>只允许免费状态的资源投递</span>
          </div>
          <div class="field-hint warning-hint">开启后，免费状态未知或已过期的资源会被拦截。</div>
        </el-form-item>
        <div v-if="feedForm.free_only" class="form-grid automation-rule-grid">
          <el-form-item label="基础预留时间（分钟）">
            <el-input-number v-model="feedForm.free_guard_base_minutes" :min="0" :precision="0" controls-position="right" />
          </el-form-item>
          <el-form-item label="每 GiB 增加时间（分钟）">
            <el-input-number v-model="feedForm.free_guard_minutes_per_gib" :min="0" :precision="0" controls-position="right" />
          </el-form-item>
          <el-form-item label="到期前暂停（分钟）">
            <el-input-number v-model="feedForm.free_pause_before_minutes" :min="0" :precision="0" controls-position="right" />
          </el-form-item>
          <div class="field-hint">投递所需免费时间 = 基础预留 + 种子大小（GiB）× 每 GiB 时间；未完成的 RSS 下载会在截止前暂停。设为 0 可关闭对应限制。</div>
        </div>
        <el-form-item label="下载完成后清理 qB 任务">
          <div class="warning-switch">
            <el-switch v-model="feedForm.remove_torrent_after_completion" />
            <span>只删除 qB 任务记录，保留已下载文件</span>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingFeed" @click="saveFeed">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="globalRulesVisible" title="RSS 全局规则" width="min(620px, 94vw)">
      <el-form label-position="top">
        <el-form-item label="启用全局硬规则">
          <el-switch v-model="globalRules.enabled" />
          <div class="field-hint">启用后，所有订阅都必须满足这些条件；单个订阅只能进一步收紧，不能放宽。</div>
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="媒体类型">
            <el-select v-model="globalRules.media_types" multiple clearable filterable>
              <el-option v-for="option in MEDIA_TYPE_OPTIONS" :key="option.value" :label="option.label" :value="option.value" />
            </el-select>
          </el-form-item>
          <el-form-item label="媒体分类">
            <el-select v-model="globalRules.media_categories" multiple clearable filterable>
              <el-option v-for="category in categoryConfig.all" :key="category" :label="category" :value="category" />
            </el-select>
          </el-form-item>
          <el-form-item label="最低做种数（严格大于）">
            <el-input-number v-model="globalRules.min_seeders" :min="0" :precision="0" controls-position="right" />
          </el-form-item>
          <el-form-item label="版本策略">
            <el-select v-model="globalRules.version_policy">
              <el-option label="版本不限" value="any" />
              <el-option label="普通或 DV（排除 HQ、REMUX、60FPS、纯 HDR）" value="normal_or_dv" />
              <el-option label="仅 DV" value="dv_only" />
              <el-option label="仅普通版" value="normal_only" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="排除短剧">
          <el-switch v-model="globalRules.exclude_short_drama" />
          <div class="field-hint">单订阅不能关闭此全局限制。</div>
        </el-form-item>
        <el-form-item label="后续是否启用同一制作组">
          <el-switch v-model="globalRules.same_release_group_after_first" />
          <div class="field-hint">启用后，同剧同季同版本首次被 qB 接收的制作组将固定；DV 与普通版分别锁定。需同时启用全局硬规则。</div>
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="未知做种处理">
            <el-select v-model="globalRules.unknown_seeders">
              <el-option label="待确认，不自动投递" value="hold" />
              <el-option label="直接拒绝" value="reject" />
            </el-select>
          </el-form-item>
          <el-form-item label="未知版本处理">
            <el-select v-model="globalRules.unknown_version">
              <el-option label="待确认，不自动投递" value="hold" />
              <el-option label="直接拒绝" value="reject" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="下载完成后清理 qB 任务">
          <el-switch v-model="globalRules.remove_torrent_after_completion" />
          <div class="field-hint">只删除 qB 任务记录，保留下载文件；单订阅不能关闭。</div>
        </el-form-item>
        <div class="match-preview"><span>当前规则</span>{{ ruleSummary(globalRules) }}</div>
      </el-form>
      <template #footer>
        <el-button @click="globalRulesVisible = false">取消</el-button>
        <el-button type="primary" :loading="globalRulesSaving" @click="saveGlobalRules">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="cleanupConfigVisible" title="RSS 非免费记录检查任务" width="min(480px, 92vw)">
      <el-form label-position="top">
        <el-form-item label="Cron 表达式">
          <el-input v-model="cleanupConfig.cron_expression" placeholder="例如 0 3 * * *（每天 03:00）" />
          <div class="field-hint">只检查已确认非免费、未提交且没有 qB Hash 的记录；所有 RSS 历史都会保留。</div>
        </el-form-item>
        <el-form-item label="启用定时清理">
          <el-switch v-model="cleanupConfig.is_active" />
        </el-form-item>
        <div class="field-hint">上次执行：{{ formatDate(cleanupConfig.last_run_at) }}</div>
      </el-form>
      <template #footer>
        <el-button @click="cleanupConfigVisible = false">取消</el-button>
        <el-button type="primary" :loading="cleanupConfigSaving" @click="saveCleanupConfig">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="cd2UploadVisible" title="CD2 秒传设置" width="min(540px, 92vw)">
      <div v-if="cd2UploadRules" class="cd2-rule-controls">
        <el-select v-if="cd2UploadRules.length" v-model="cd2UploadRuleIndex" aria-label="选择秒传规则">
          <el-option v-for="(rule, index) in cd2UploadRules" :key="rule.id || index"
            :label="rule.name || `规则 ${index + 1}`" :value="index" />
        </el-select>
        <el-button @click="addCd2UploadRule">新增规则</el-button>
        <el-button
          v-if="cd2UploadForm"
          type="primary"
          plain
          :disabled="!cd2UploadForm.id || !cd2UploadForm.enabled || !cd2UploadForm.source_root.trim()"
          :loading="cd2SourceScanning"
          @click="triggerCd2SourceScan(cd2UploadForm.id)"
        >
          扫描源目录
        </el-button>
        <el-button v-if="cd2UploadForm" type="danger" plain @click="removeCd2UploadRule">移除规则</el-button>
      </div>
      <div v-if="cd2UploadForm && cd2CurrentRuleDirty" class="field-hint" style="margin-bottom: 8px;">
        当前规则尚未保存，扫描按钮仅对已保存配置生效。
      </div>
      <el-form v-if="cd2UploadForm" :key="cd2UploadRuleIndex" label-position="top">
        <el-form-item label="规则名称（可选）">
          <el-input v-model="cd2UploadForm.name" placeholder="例如 电视剧" />
        </el-form-item>
        <el-form-item label="启用 CD2 秒传">
          <el-switch v-model="cd2UploadForm.enabled" />
        </el-form-item>
        <el-form-item label="源目录（群晖）">
          <el-input v-model="cd2UploadForm.source_root" placeholder="/volume2/共享文件夹/下载" />
          <div class="field-hint">RSS 完成清理后从这里尝试秒传。可单独使用，也可开启下方实时监控或手动扫描。</div>
        </el-form-item>
        <el-form-item label="实时监控源目录">
          <el-switch v-model="cd2UploadForm.scan_source" />
          <div class="field-hint">通过群晖 Linux inotify 实时监听，不再每分钟轮询；未命中且配置了重试目录时自动移入。</div>
        </el-form-item>
        <el-form-item label="源目录仅存放已完成文件">
          <el-switch v-model="cd2UploadForm.source_completed_only" />
          <div class="field-hint">仅对确认只存放已完成成品的目录开启。关闭时，手动扫描会保留缺少完成证据的历史文件，不会尝试秒传。</div>
        </el-form-item>
        <el-form-item label="定时重试目录（群晖，可选）">
          <el-input v-model="cd2UploadForm.scan_root" placeholder="/volume2/共享文件夹/待秒传" />
          <div class="field-hint">按 Cron 定时重试。填写用于接收未命中文件时，须与源目录互不重叠、位于同一文件系统并配置重试 Cron。</div>
        </el-form-item>
        <el-form-item label="115 目标目录（CD2 路径）">
          <el-input v-model="cd2UploadForm.target_dir" placeholder="/115/网盘整理/网盘库待整理" />
        </el-form-item>
        <el-form-item label="定时检查（北京时间）">
          <el-input v-model="cd2UploadForm.cron_expression" placeholder="*/5 * * * *（每 5 分钟）" />
          <div class="field-hint">填写五段 Cron 表达式。留空时关闭定时检查。</div>
        </el-form-item>
        <el-form-item label="群晖 SSH 主机（可选）">
          <el-input v-model="cd2UploadForm.nas_ssh_host" placeholder="SSH 别名或 用户名@主机" />
          <div class="field-hint">容器能直接访问群晖挂载路径时可留空。</div>
        </el-form-item>
        <el-form-item label="SSH 端口（可选）">
          <el-input-number v-model="cd2UploadForm.nas_ssh_port" :min="1" :max="65535" :controls="false" :value-on-clear="null" />
        </el-form-item>
        <div class="field-hint">CD2 确认秒传完成后，群晖源文件会直接删除。</div>
      </el-form>
      <template #footer>
        <el-button @click="cd2UploadVisible = false">取消</el-button>
        <el-button type="primary" :disabled="!cd2UploadRules" :loading="cd2UploadSaving" @click="saveCd2UploadConfig">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="cd2UploadLogsVisible" title="CD2 秒传记录" width="min(1040px, 96vw)">
      <div class="cd2-log-controls">
        <el-select v-model="cd2UploadLogStatus" aria-label="结果筛选" :disabled="cd2UploadLogsLoading" @change="loadCd2UploadLogs(1)">
          <el-option label="全部结果" value="" />
          <el-option v-for="(label, status) in cd2UploadStatuses" :key="status" :label="label" :value="status" />
        </el-select>
        <el-button :loading="cd2UploadLogsLoading" @click="loadCd2SourceStatus(); loadCd2UploadLogs(1)"><RefreshCw :size="15" />刷新</el-button>
        <el-button type="primary" plain :loading="cd2SourceScanning" @click="triggerCd2SourceScan()">
          <Search :size="15" />主动扫描源目录
        </el-button>
      </div>
      <div v-if="cd2SourceStatus" class="cd2-status-bar cinema-nums">
        <el-tag
          size="small"
          :type="(cd2WatcherStateLabels[cd2SourceStatus.watcher.state] || cd2WatcherStateLabels.idle).type"
        >
          {{ (cd2WatcherStateLabels[cd2SourceStatus.watcher.state] || cd2WatcherStateLabels.idle).label }}
        </el-tag>
        <span class="field-hint">队列活跃任务：{{ cd2SourceStatus.queue.active_total }}</span>
        <span v-if="cd2SourceStatus.queue.counts.verify_pending" class="field-hint">
          待核对：{{ cd2SourceStatus.queue.counts.verify_pending }}
        </span>
        <span v-if="cd2SourceStatus.queue.cooldown_until" class="field-hint">
          账号冷却至：{{ formatDate(cd2SourceStatus.queue.cooldown_until) }}
        </span>
        <span
          v-for="host in cd2SourceStatus.watcher.hosts.filter(h => h.failed_rules.length)"
          :key="host.host"
          class="error-text"
        >
          {{ host.host }} 失败规则：{{ host.failed_rules.map(r => `${r.rule_id}(${r.code})`).join('、') }}
        </span>
      </div>
      <el-alert v-if="cd2UploadLogsError" :title="cd2UploadLogsError" type="error" :closable="false" />
      <div v-else-if="isMobile" class="mobile-log-list" v-loading="cd2UploadLogsLoading">
        <el-empty v-if="!cd2UploadLogsLoading && !cd2UploadLogs.length" description="暂无符合条件的秒传记录" :image-size="60" />
        <article v-for="log in cd2UploadLogs" :key="log.id" class="mobile-item">
          <div class="mobile-item-top cinema-nums">
            <span>{{ formatDate(log.created_at) }}</span>
            <el-tag size="small" :type="log.status === 'success' ? 'success' : log.status === 'failed' ? 'danger' : log.status === 'retry' ? 'warning' : 'info'">
              {{ cd2UploadStatuses[log.status] }}
            </el-tag>
          </div>
          <p class="mobile-release">{{ cd2UploadOrigins[log.origin] }} · {{ cd2UploadPhases[log.phase] }}</p>
          <p class="mobile-log-detail">{{ log.detail }}</p>
          <p v-if="log.source_path" class="mobile-release cinema-mono">群晖 {{ log.source_path }}</p>
          <p v-if="log.target_path" class="mobile-release cinema-mono">CD2 {{ log.target_path }}</p>
        </article>
      </div>
      <el-table v-else v-loading="cd2UploadLogsLoading" :data="cd2UploadLogs" class="cd2-log-table" max-height="55vh" empty-text="暂无符合条件的秒传记录">
        <el-table-column label="时间" width="176">
          <template #default="{ row }"><span class="cinema-nums date-text">{{ formatDate(row.created_at) }}</span></template>
        </el-table-column>
        <el-table-column label="来源" width="100">
          <template #default="{ row }">{{ cd2UploadOrigins[row.origin as Cd2UploadLog['origin']] }}</template>
        </el-table-column>
        <el-table-column label="阶段" width="110">
          <template #default="{ row }">{{ cd2UploadPhases[row.phase as Cd2UploadLog['phase']] }}</template>
        </el-table-column>
        <el-table-column label="结果" width="106">
          <template #default="{ row }">
            <el-tag :type="row.status === 'success' ? 'success' : row.status === 'failed' ? 'danger' : row.status === 'retry' ? 'warning' : 'info'">
              {{ cd2UploadStatuses[row.status as Cd2UploadStatus] }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="source_path" label="群晖路径" min-width="170" show-overflow-tooltip />
        <el-table-column prop="target_path" label="CD2 目标" min-width="160" show-overflow-tooltip />
        <el-table-column prop="detail" label="原因或结果" min-width="210" />
      </el-table>
      <template #footer>
        <el-pagination
          :current-page="cd2UploadLogPage" :page-size="cd2UploadLogPageSize" :total="cd2UploadLogTotal"
          :disabled="cd2UploadLogsLoading" :layout="isMobile ? 'prev, pager, next' : 'total, prev, pager, next'"
          :pager-count="isMobile ? 5 : 7" @current-change="loadCd2UploadLogs"
        />
      </template>
    </el-dialog>

    <el-drawer v-model="detailVisible" title="RSS 条目详情" :size="isMobile ? '100%' : 'min(680px, 96vw)'">
      <div v-loading="detailLoading" class="detail-content" v-if="selectedItem">
        <div class="detail-actions">
          <el-tag :type="statusType(selectedItem)">{{ statusLabel(selectedItem) }}</el-tag>
          <div class="detail-action-buttons">
            <el-button
              v-if="selectedItem.recognition_data || isUncertainResult(selectedItem)"
              type="warning"
              :loading="recheckLoadingId === selectedItem.item_id"
              :disabled="['SUBMITTED', 'SUBMITTING', 'CLEANED', 'RECOGNIZING'].includes(selectedItem.status)"
              @click="recheckItem(selectedItem)"
            ><RefreshCw :size="14" />{{ isUncertainResult(selectedItem) ? '核实 qB 结果' : '重新复查规则' }}</el-button>
            <el-button :loading="detailRefreshLoading" @click="refreshItemDetail">
              <RefreshCw :size="14" />刷新站点详情
            </el-button>
            <template v-if="canReview(selectedItem)">
              <el-button
                type="success"
                plain
                :disabled="selectedItem.decision === 'approve'"
                :loading="decisionLoadingId === selectedItem.item_id"
                @click="decideItem(selectedItem, 'approve')"
              >批准</el-button>
              <el-button
                type="danger"
                plain
                :disabled="selectedItem.decision === 'reject'"
                :loading="decisionLoadingId === selectedItem.item_id"
                @click="decideItem(selectedItem, 'reject')"
              >拒绝</el-button>
              <el-button
                :disabled="selectedItem.decision === 'pending'"
                :loading="decisionLoadingId === selectedItem.item_id"
                @click="decideItem(selectedItem, 'pending')"
              >恢复待审</el-button>
            </template>
            <el-button
              v-if="canSubmit(selectedItem)"
              type="warning"
              :loading="submitLoadingId === selectedItem.item_id"
              @click="submitItem(selectedItem)"
            ><Download :size="14" />{{ selectedItem.status === 'SUBMIT_FAILED' ? '重试投递' : '提交 qB' }}</el-button>
            <el-button
              v-if="canRecognize(selectedItem)"
              type="primary"
              :loading="recognizeLoadingId === selectedItem.item_id"
              @click="retryRecognition(selectedItem)"
            >重试识别</el-button>
          </div>
        </div>
        <el-descriptions :column="1" border>
          <el-descriptions-item label="原标题">{{ selectedItem.title || '—' }}</el-descriptions-item>
          <el-descriptions-item label="识别标题">{{ selectedItem.recognition_data?.tmdb_name || selectedItem.recognition_data?.title || '—' }}</el-descriptions-item>
          <el-descriptions-item label="媒体分类">{{ selectedItem.recognition_data?.category || '未分类' }}</el-descriptions-item>
          <el-descriptions-item label="季集信息">
            <template v-if="selectedItem.recognition_data?.is_complete">
              全集<span v-if="selectedItem.recognition_data.total_seasons"> · {{ selectedItem.recognition_data.total_seasons }} 季</span><span v-if="selectedItem.recognition_data.total_episodes"> · {{ selectedItem.recognition_data.total_episodes }} 集</span>
            </template>
            <template v-else-if="selectedItem.recognition_data?.season || selectedItem.recognition_data?.episodes?.length">
              S{{ selectedItem.recognition_data.season ?? '—' }} · 集 {{ selectedItem.recognition_data.episodes?.join(', ') || '—' }}
            </template>
            <template v-else>—</template>
          </el-descriptions-item>
          <el-descriptions-item label="视频大小"><span class="cinema-mono">{{ formatVideoSize(selectedItem.video_size) }}</span></el-descriptions-item>
          <el-descriptions-item label="做种情况">
            <span class="cinema-nums">{{ formatSwarmInfo(selectedItem.swarm_info) }}<span v-if="selectedItem.swarm_info?.completed !== null && selectedItem.swarm_info?.completed !== undefined"> · 完成 {{ selectedItem.swarm_info.completed }}</span></span>
          </el-descriptions-item>
          <el-descriptions-item label="版本信息">{{ formatReleaseInfo(selectedItem.release_info) }}</el-descriptions-item>
          <el-descriptions-item label="来源">{{ feedName(selectedItem.feed_id) }}</el-descriptions-item>
          <el-descriptions-item label="发布时间"><span class="cinema-nums">{{ formatDate(selectedItem.published_at) }}</span></el-descriptions-item>
          <el-descriptions-item label="下载地址"><span class="cinema-mono">{{ safeUrlSummary(selectedItem.download_url) }}</span></el-descriptions-item>
          <el-descriptions-item label="GUID"><span class="cinema-mono">{{ safeUrlSummary(selectedItem.guid) }}</span></el-descriptions-item>
          <el-descriptions-item label="决策">{{ decisionLabel(selectedItem.decision) }}</el-descriptions-item>
          <el-descriptions-item label="决策原因">{{ stringify(selectedItem.decision_reason) }}</el-descriptions-item>
          <el-descriptions-item label="免费状态">
            <el-tag size="small" :type="freeStatusType(effectiveFreeStatus(selectedItem.free_info))">{{ freeStatusLabel(effectiveFreeStatus(selectedItem.free_info)) }}</el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="免费剩余时间"><span class="cinema-nums">{{ formatRemaining(selectedItem.free_info) }}</span></el-descriptions-item>
          <el-descriptions-item label="免费截止时间"><span class="cinema-nums">{{ formatDate(selectedItem.free_info?.free_until || null) }}</span></el-descriptions-item>
          <el-descriptions-item label="下载系数"><span class="cinema-nums">{{ formatDownloadFactor(selectedItem.free_info) || '—' }}</span></el-descriptions-item>
          <el-descriptions-item label="qB Hash"><span class="cinema-mono">{{ selectedItem.qb_hash || '—' }}</span></el-descriptions-item>
          <el-descriptions-item label="错误摘要"><span class="error-text">{{ stringify(selectedItem.last_error) }}</span></el-descriptions-item>
        </el-descriptions>
        <div class="detail-section audit-section">
          <div class="audit-heading">
            <h4>处理历史</h4>
            <el-button link :loading="auditEventsLoading" @click="fetchAuditEvents()">刷新记录</el-button>
          </div>
          <el-empty v-if="!auditEventsLoading && !auditEvents.length" description="暂没有处理记录" :image-size="64" />
          <el-timeline v-else>
            <el-timeline-item
              v-for="event in auditEvents"
              :key="event.event_id"
              :timestamp="formatDate(event.created_at)"
              placement="top"
            >
              <div class="audit-event-title">{{ auditEventLabel(event.event_type) }}</div>
              <div v-if="event.from_status || event.to_status" class="audit-event-status">
                {{ auditStatusLabel(event.from_status) }} → {{ auditStatusLabel(event.to_status) }}
              </div>
              <div v-if="event.reason" class="audit-event-reason">{{ event.reason }}</div>
              <div v-if="auditDetailsSummary(event.details)" class="audit-event-details">
                {{ auditDetailsSummary(event.details) }}
              </div>
            </el-timeline-item>
          </el-timeline>
        </div>
        <div class="detail-section">
          <h4>原始 RSS 字段（已遮罩）</h4>
          <pre>{{ safeStringify(selectedItem.raw_data) }}</pre>
        </div>
        <div class="detail-section">
          <h4>标准化 MP 数据</h4>
          <pre>{{ safeStringify(selectedItem.recognition_data) }}</pre>
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
/* ==================== Obsidian Cinema — RSS Manager ==================== */
.rss-page {
  min-height: 100%;
  background: var(--bg-canvas);
  color: var(--text-primary);
}

.rss-body {
  padding: 18px 24px 36px;
}

.page-header,
.panel-heading,
.feed-name-row,
.card-actions,
.detail-actions,
.warning-switch {
  display: flex;
  align-items: center;
}

/* 顶部吸顶栏对齐 .cinema-header */
.page-header {
  justify-content: space-between;
  gap: 12px 16px;
}

.title-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.title-icon {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  border-radius: var(--radius-sm);
  border: 1px solid var(--accent-primary-border);
  background: var(--accent-primary-soft);
  color: var(--accent-primary);
  box-shadow: var(--specular-top);
}

h2,
h3,
h4,
p {
  margin: 0;
}

.title-wrap p,
.panel-heading span {
  display: inline-block;
  margin-top: 2px;
  font-size: 12px;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.header-actions,
.batch-actions,
.item-search {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.header-actions :deep(.el-button + .el-button),
.batch-actions :deep(.el-button + .el-button),
.filters :deep(.el-button + .el-button) {
  margin-left: 0;
}

.header-actions :deep(.el-button) svg,
.card-actions :deep(.el-button) svg,
.cd2-log-controls :deep(.el-button) svg,
.detail-action-buttons :deep(.el-button) svg {
  margin-right: 5px;
}

/* 错误提醒条（低饱和暗黑语义） */
.state-alert {
  margin-bottom: 14px;
  border-radius: var(--radius-md);
}

.rss-page :deep(.el-alert--error.is-light) {
  background: var(--accent-red-soft);
  border: 1px solid var(--accent-red-border);
  border-radius: var(--radius-md);
  color: var(--accent-red);
}

.rss-page :deep(.el-alert__title) {
  color: var(--accent-red);
  font-size: 13px;
}

/* 黑曜石主面板 */
.panel {
  overflow: hidden;
  margin-bottom: 16px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  background: var(--bg-surface);
  box-shadow: var(--shadow-sm);
}

.panel-heading {
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 16px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--border-subtle);
  background: var(--bg-subtle);
}

.panel-heading > div:first-child {
  flex-shrink: 0;
  white-space: nowrap;
}

.panel-heading h3 {
  font-size: 14px;
  font-weight: 600;
  letter-spacing: -0.015em;
  color: var(--text-primary);
}

.item-heading-actions {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 10px;
  flex: 1 1 auto;
  min-width: 0;
}

/* 订阅源卡片网格 */
.feed-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 330px), 1fr));
  gap: 12px;
  padding: 14px 16px;
}

.feed-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 14px;
  min-width: 0;
  padding: 14px 16px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  background: var(--bg-subtle);
  box-shadow: var(--shadow-sm);
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.feed-card:hover {
  border-color: var(--border-hover);
  background: var(--bg-elevated);
}

.feed-name-row {
  flex-wrap: wrap;
  gap: 8px;
}

.feed-name {
  font-size: 14px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--text-primary);
}

.feed-url {
  overflow: hidden;
  margin-top: 8px;
  padding: 4px 8px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-xs);
  background: var(--bg-canvas);
  color: var(--text-tertiary);
  font-family: var(--font-mono);
  font-size: 11.5px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.feed-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  margin-top: 10px;
  font-size: 12px;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}

.rule-summary {
  flex-basis: 100%;
  color: var(--accent-primary-hover);
}

.feed-state {
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px solid var(--border-subtle);
  font-size: 11.5px;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.feed-state.error,
.error-text {
  color: var(--accent-red);
}

.card-actions {
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 6px;
}

.card-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

/* 筛选工具栏 */
.item-heading {
  align-items: flex-start;
}

.filters {
  display: flex;
  flex: 1;
  flex-wrap: wrap;
  justify-content: flex-end;
  align-items: center;
  gap: 8px;
}

.filters :deep(.el-select) {
  width: 145px;
}

.filters :deep(.el-input) {
  width: 190px;
}

.item-search {
  flex-wrap: nowrap;
  min-width: 0;
}

/* CD2 弹窗控制条与状态条 */
.cd2-log-controls,
.cd2-rule-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.cd2-log-controls .el-button + .el-button,
.cd2-rule-controls .el-button + .el-button {
  margin-left: 0;
}

.cd2-rule-controls .el-select {
  flex: 1;
  min-width: 120px;
}

.cd2-log-controls .el-select {
  width: 150px;
}

.cd2-status-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  margin-bottom: 12px;
  padding: 8px 12px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
}

.cd2-status-bar .field-hint {
  margin-top: 0;
}

/* 数据表格 */
.rss-table,
.cd2-log-table {
  --el-table-bg-color: transparent;
  --el-table-tr-bg-color: transparent;
  --el-table-header-bg-color: var(--bg-subtle);
  --el-table-border-color: var(--border-subtle);
  --el-table-text-color: var(--text-primary);
  --el-table-header-text-color: var(--text-tertiary);
  --el-table-row-hover-bg-color: rgba(255, 255, 255, 0.035);
  font-variant-numeric: tabular-nums;
}

.rss-table {
  cursor: pointer;
}

.rss-table :deep(td.el-table-fixed-column--right) {
  background: var(--bg-surface);
}

.rss-table :deep(tr:hover > td.el-table-fixed-column--right) {
  background: var(--bg-elevated) !important;
}

.rss-table :deep(th.el-table-fixed-column--right) {
  background: var(--bg-subtle) !important;
}

.rss-page :deep(.el-tag) {
  border-radius: var(--radius-xs);
  font-variant-numeric: tabular-nums;
}

.date-text {
  color: var(--text-secondary);
  font-size: 12.5px;
}

.size-text {
  color: var(--text-primary);
  font-size: 12.5px;
}

.hash-text {
  color: var(--text-tertiary);
  font-size: 12px;
}

.release-text {
  color: var(--text-secondary);
  font-size: 12.5px;
}

.media-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.media-cell strong {
  color: var(--text-primary);
  font-weight: 600;
}

.media-cell span,
.muted {
  font-size: 12px;
  color: var(--text-tertiary);
}

.free-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
}

.free-cell span {
  color: var(--text-tertiary);
  font-size: 11.5px;
}

.swarm-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.swarm-cell strong {
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 600;
}

.swarm-cell span {
  color: var(--text-tertiary);
  font-size: 11.5px;
}

.pagination-wrap {
  display: flex;
  justify-content: flex-end;
  padding: 12px 16px;
  border-top: 1px solid var(--border-subtle);
}

/* 移动端卡片列表 */
.mobile-items,
.mobile-log-list {
  display: grid;
  gap: 8px;
}

.mobile-items {
  padding: 10px;
}

.mobile-log-list {
  max-height: 55vh;
  overflow: auto;
}

.mobile-item {
  display: grid;
  gap: 7px;
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  box-shadow: var(--shadow-sm);
  overflow-wrap: anywhere;
}

.mobile-item-top,
.mobile-item-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.mobile-item-top,
.mobile-release,
.mobile-item-meta {
  font-size: 12px;
  color: var(--text-secondary);
}

.mobile-item-title {
  justify-self: start;
  border: 0;
  padding: 0;
  background: none;
  color: var(--text-primary);
  font: inherit;
  font-weight: 600;
  text-align: start;
  cursor: pointer;
  overflow-wrap: anywhere;
}

.mobile-item-title:focus-visible {
  outline: 2px solid var(--accent-primary);
  outline-offset: 3px;
  border-radius: var(--radius-xs);
}

.mobile-item-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
}

.mobile-item-error {
  color: var(--accent-red);
  font-size: 12px;
}

.mobile-item-actions {
  padding-top: 2px;
  border-top: 1px solid var(--border-subtle);
}

.mobile-item-actions :deep(.el-checkbox),
.mobile-item-actions :deep(.el-button) {
  min-height: 40px;
}

.mobile-log-detail {
  color: var(--text-primary);
  font-size: 13px;
}

/* 表单与规则编辑器 */
.form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0 14px;
}

.form-grid :deep(.el-input-number),
.form-grid :deep(.el-select) {
  width: 100%;
}

.rule-editor {
  margin: 4px 0 18px;
  padding: 14px 16px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  background: var(--bg-subtle);
  box-shadow: var(--specular-top);
}

.rule-editor-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border-subtle);
}

.rule-editor-heading > div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.rule-editor-heading strong {
  color: var(--text-primary);
  font-size: 13px;
  font-weight: 600;
}

.rule-editor-heading span {
  color: var(--text-tertiary);
  font-size: 12px;
}

.mode-select {
  width: 130px;
}

.match-preview {
  padding: 10px 12px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--bg-canvas);
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.55;
}

.match-preview span {
  margin-right: 8px;
  color: var(--accent-primary-hover);
  font-weight: 600;
}

.field-hint {
  margin-top: 6px;
  font-size: 12px;
  color: var(--text-tertiary);
  line-height: 1.45;
}

.warning-hint {
  color: var(--accent-yellow);
}

.warning-switch {
  gap: 10px;
  color: var(--accent-yellow);
  font-weight: 500;
}

/* 详情抽屉 */
.detail-content {
  min-height: 280px;
}

.detail-actions {
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 16px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--border-subtle);
}

.detail-action-buttons {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}

.detail-action-buttons :deep(.el-button + .el-button) {
  margin-left: 0;
}

.detail-section {
  margin-top: 18px;
}

.detail-section h4 {
  margin-bottom: 10px;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--text-primary);
}

.audit-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}

.audit-heading h4 {
  margin-bottom: 0;
}

.audit-event-title {
  color: var(--text-primary);
  font-size: 13px;
  font-weight: 600;
}

.audit-event-status,
.audit-event-details {
  margin-top: 4px;
  color: var(--text-tertiary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.audit-event-reason {
  margin-top: 4px;
  color: var(--text-secondary);
  font-size: 12.5px;
  white-space: pre-wrap;
}

.detail-content :deep(.el-timeline-item__tail) {
  border-left-color: var(--border-default);
}

.detail-content :deep(.el-timeline-item__node) {
  background-color: var(--accent-primary);
}

.detail-content :deep(.el-timeline-item__timestamp) {
  color: var(--text-tertiary);
  font-family: var(--font-mono);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}

pre {
  overflow: auto;
  max-height: 320px;
  margin: 0;
  padding: 13px 14px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--bg-canvas);
  color: var(--text-secondary);
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* Descriptions 暗黑细线质感 */
:deep(.el-descriptions__table) {
  border-color: var(--border-subtle);
}

:deep(.el-descriptions__label.el-descriptions__cell.is-bordered-label) {
  width: 126px;
  background: var(--bg-subtle) !important;
  color: var(--text-tertiary) !important;
  font-weight: 500;
  border-color: var(--border-subtle) !important;
}

:deep(.el-descriptions__content.el-descriptions__cell.is-bordered-content) {
  background: var(--bg-surface) !important;
  color: var(--text-primary) !important;
  border-color: var(--border-subtle) !important;
  font-variant-numeric: tabular-nums;
}

/* ==================== Responsive Breakpoints ==================== */
@media (max-width: 900px) {
  .rss-body {
    padding: 14px 14px 28px;
  }

  .page-header,
  .item-heading {
    align-items: stretch;
    flex-direction: column;
  }

  .header-actions,
  .filters {
    justify-content: flex-start;
  }

  .item-heading-actions {
    align-items: stretch;
  }

  .feed-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 767px) {
  .rss-page {
    min-height: auto;
  }

  .page-header {
    min-height: auto;
    padding: 8px 10px;
  }

  .rss-body {
    padding: 10px 10px 20px;
  }

  .title-wrap {
    display: none;
  }

  .header-actions {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 6px;
  }

  .header-actions :deep(.el-button) {
    width: 100%;
    min-height: 40px;
    padding-inline: 4px;
  }

  .header-actions :deep(.el-button) svg {
    display: none;
  }

  .panel {
    margin-bottom: 10px;
  }

  .panel-heading {
    gap: 8px;
    padding: 10px 12px;
  }

  .item-heading-actions {
    gap: 8px;
  }

  .filters {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .filters:not(.filters-expanded) .advanced-filter {
    display: none;
  }

  .item-search {
    grid-column: 1 / -1;
  }

  .form-grid {
    grid-template-columns: 1fr;
  }

  .filters :deep(.el-select),
  .filters :deep(.el-input) {
    width: 100%;
  }

  .pagination-wrap {
    justify-content: center;
    padding: 10px 4px;
  }

  .detail-action-buttons {
    justify-content: flex-start;
  }

  .detail-action-buttons :deep(.el-button + .el-button) {
    margin-left: 0;
  }

  .detail-content :deep(.el-descriptions__cell) {
    word-break: break-word;
  }
}
</style>
