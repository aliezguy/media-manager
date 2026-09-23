<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules, type TableInstance } from 'element-plus'
import { Download, Edit3, FileSearch, Plus, RefreshCw, Rss, Search, Trash2 } from 'lucide-vue-next'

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
  created_at: string | null
  updated_at: string | null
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
  errors: Array<{ feed_id: number; item_id: number | null; message: string }>
}

interface BatchRecognizeResult {
  recognized: number
  failed: number
  skipped: number
  results: Array<{ item_id: number; status: string; reason?: string; error?: string | null }>
}

interface RssCleanupConfig {
  cron_expression: string
  is_active: boolean
  last_run_at: string | null
}

interface FilterRules {
  media_types: string[]
  include_keywords: string[]
  exclude_keywords: string[]
  years: string[]
  resolutions: string[]
  required_tags: string[]
  exclude_tags: string[]
  free_only: boolean
  mode: 'manual' | 'auto'
}

interface FeedForm {
  name: string
  url: string
  qb_config_id: string
  save_path: string
  category: string
  tags: string
  media_types: string[]
  include_keywords: string
  exclude_keywords: string
  years: string
  resolutions: string
  required_tags: string
  exclude_tags: string
  filter_mode: 'manual' | 'auto'
  free_only: boolean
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
const submitLoadingId = ref<number | null>(null)
const decisionLoadingId = ref<number | null>(null)
const batchRecognizeLoading = ref(false)
const cleanupLoading = ref(false)
const selectedItems = ref<RssItem[]>([])
const itemsTableRef = ref<TableInstance>()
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
  include_keywords: '',
  exclude_keywords: '',
  years: '',
  resolutions: '',
  required_tags: '',
  exclude_tags: '',
  filter_mode: 'manual',
  free_only: false,
  enabled: true,
  auto_submit: false,
})

const detailVisible = ref(false)
const detailLoading = ref(false)
const detailRefreshLoading = ref(false)
const selectedItem = ref<RssItem | null>(null)
const cleanupConfigVisible = ref(false)
const cleanupConfig = reactive<RssCleanupConfig>({
  cron_expression: '0 3 * * *',
  is_active: false,
  last_run_at: null,
})
const cleanupConfigSaving = ref(false)

const filters = reactive({
  feed_id: '',
  status: '',
  media_type: '',
  keyword: '',
  free_status: '',
})
const page = ref(1)
const pageSize = ref(50)
const total = ref(0)

const feedRules: FormRules<FeedForm> = {
  name: [{ required: true, message: '请输入订阅名称', trigger: 'blur' }],
  url: [{ required: true, message: '请输入 RSS 地址', trigger: 'blur' }],
  save_path: [{ required: true, message: '请输入保存路径', trigger: 'blur' }],
}

const activeQbConfigs = computed(() => qbConfigs.value.filter(config => config.active !== false))

// 后端按 recognition_data.media_type 精确匹配，因此 value 必须保留 MP 的原始值。
const MEDIA_TYPE_OPTIONS = [
  { label: '电视剧', value: '电视剧' },
  { label: '电影', value: '电影' },
  { label: '综艺', value: '综艺' },
  { label: '纪录片', value: '纪录片' },
  { label: '动漫', value: '动漫' },
  { label: '电视（tv）', value: 'tv' },
  { label: '电影（movie）', value: 'movie' },
  { label: '剧集（series）', value: 'series' },
  { label: '动画（anime）', value: 'anime' },
] as const satisfies ReadonlyArray<{ label: string; value: string }>

const mediaTypeLabel = (value: string | null | undefined): string => {
  if (!value) return '—'
  return MEDIA_TYPE_OPTIONS.find(option => option.value === value)?.label || value
}

const STATUS_LABELS: Record<string, string> = {
  DISCOVERED: '待识别',
  RECOGNIZING: '识别中',
  RECOGNIZED: '已识别',
  RECOGNITION_FAILED: '识别失败',
  SUBMITTING: '投递中',
  SUBMITTED: '已提交',
  SUBMIT_FAILED: '投递失败',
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
  return {
    media_types: array('media_types'),
    include_keywords: array('include_keywords'),
    exclude_keywords: array('exclude_keywords'),
    years: array('years'),
    resolutions: array('resolutions'),
    required_tags: array('required_tags'),
    exclude_tags: array('exclude_tags'),
    free_only: source.free_only === true,
    mode: source.mode === 'auto' ? 'auto' : 'manual',
  }
}

const ruleSummary = (value: unknown): string => {
  const rules = normalizeFilterRules(value)
  const parts = [
    rules.media_types.length ? `类型 ${rules.media_types.map(mediaTypeLabel).join('/')}` : '',
    rules.include_keywords.length ? `包含 ${rules.include_keywords.join('/')}` : '',
    rules.exclude_keywords.length ? `排除 ${rules.exclude_keywords.join('/')}` : '',
    rules.years.length ? `年份 ${rules.years.join('/')}` : '',
    rules.resolutions.length ? `清晰度 ${rules.resolutions.join('/')}` : '',
    rules.required_tags.length ? `标签 ${rules.required_tags.join('/')}` : '',
    rules.exclude_tags.length ? `排除版本 ${rules.exclude_tags.join('/')}` : '',
    rules.free_only ? '仅免费资源' : '',
  ].filter(Boolean)
  return parts.length ? `${rules.mode === 'auto' ? '自动' : '手动'} · ${parts.join(' · ')}` : '未配置筛选条件'
}

const formRulePreview = computed(() => ruleSummary({
  media_types: feedForm.media_types,
  include_keywords: parseList(feedForm.include_keywords),
  exclude_keywords: parseList(feedForm.exclude_keywords),
  years: parseList(feedForm.years),
  resolutions: parseList(feedForm.resolutions),
  required_tags: parseList(feedForm.required_tags),
  exclude_tags: parseList(feedForm.exclude_tags),
  free_only: feedForm.free_only,
  mode: feedForm.filter_mode,
}))

const feedName = (feedId: number): string => feeds.value.find(feed => feed.feed_id === feedId)?.name || `#${feedId}`

const feedForItem = (item: RssItem): RssFeed | undefined => feeds.value.find(feed => feed.feed_id === item.feed_id)

const lastErrorText = (value: unknown): string => {
  if (typeof value === 'string') return value
  if (value && typeof value === 'object' && 'message' in value) return String((value as { message?: unknown }).message || '')
  return stringify(value)
}

const isUncertainResult = (item: RssItem): boolean => item.status === 'SUBMIT_FAILED'
  && /qB 返回空 hash，未能确认结果|qB 提交结果不确定/.test(lastErrorText(item.last_error))

const statusLabel = (item: RssItem): string => {
  if (isUncertainResult(item)) return '结果不确定'
  return STATUS_LABELS[item.status] || item.status || '未知状态'
}

const statusType = (item: RssItem) => {
  if (item.status === 'SUBMITTED' || item.status === 'RECOGNIZED') return 'success'
  if (item.status === 'SUBMIT_FAILED' && !isUncertainResult(item)) return 'danger'
  if (item.status === 'RECOGNITION_FAILED') return 'danger'
  if (item.status === 'SUBMITTING' || item.status === 'RECOGNIZING' || isUncertainResult(item)) return 'warning'
  return 'info'
}

const canSubmit = (item: RssItem): boolean => item.decision === 'approve'
  && feedForItem(item)?.auto_submit === true
  && !item.qb_hash
  && !['SUBMITTED', 'SUBMITTING'].includes(item.status)

const canRecognize = (item: RssItem): boolean => !item.qb_hash
  && !['SUBMITTED', 'SUBMITTING'].includes(item.status)

const canReview = (item: RssItem): boolean => !item.qb_hash
  && !['RECOGNIZING', 'SUBMITTED', 'SUBMITTING'].includes(item.status)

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

const fetchItems = async () => {
  clearItemSelection()
  itemsLoading.value = true
  try {
    const params: Record<string, string | number> = { page: page.value, page_size: pageSize.value }
    if (filters.feed_id) params.feed_id = filters.feed_id
    if (filters.status) params.status = filters.status
    if (filters.media_type) params.media_type = filters.media_type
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

const refreshAll = async () => {
  await Promise.all([fetchFeeds(), fetchItems(), fetchQbConfigs(), fetchCleanupConfig()])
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

const resetForm = () => {
  Object.assign(feedForm, {
    name: '',
    url: '',
    qb_config_id: '',
    save_path: '',
    category: '',
    tags: '',
    media_types: [],
    include_keywords: '',
    exclude_keywords: '',
    years: '',
    resolutions: '',
    required_tags: '',
    exclude_tags: '',
    filter_mode: 'manual',
    free_only: false,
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
    include_keywords: rules.include_keywords.join(', '),
    exclude_keywords: rules.exclude_keywords.join(', '),
    years: rules.years.join(', '),
    resolutions: rules.resolutions.join(', '),
    required_tags: rules.required_tags.join(', '),
    exclude_tags: rules.exclude_tags.join(', '),
    filter_mode: rules.mode,
    free_only: rules.free_only,
    enabled: feed.enabled,
    auto_submit: feed.auto_submit,
  })
  dialogVisible.value = true
}

const saveFeed = async () => {
  if (!feedFormRef.value || !(await feedFormRef.value.validate().catch(() => false))) return
  savingFeed.value = true
  const payload = {
    name: feedForm.name.trim(),
    url: feedForm.url.trim(),
    qb_config_id: feedForm.qb_config_id || null,
    save_path: feedForm.save_path.trim(),
    category: feedForm.category.trim() || null,
    tags: parseTags(feedForm.tags),
    filter_rules: {
      media_types: feedForm.media_types,
      include_keywords: parseList(feedForm.include_keywords),
      exclude_keywords: parseList(feedForm.exclude_keywords),
      years: parseList(feedForm.years),
      resolutions: parseList(feedForm.resolutions),
      required_tags: parseList(feedForm.required_tags),
      exclude_tags: parseList(feedForm.exclude_tags),
      free_only: feedForm.free_only,
      mode: feedForm.filter_mode,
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
      '只会删除已确认非免费、未提交且没有 qB Hash 的 RSS 条目，未知和已下载记录会保留。继续吗？',
      '清理非免费 RSS 条目',
      { type: 'warning', confirmButtonText: '清理', cancelButtonText: '取消' },
    )
    cleanupLoading.value = true
    const response = await axios.post<{ deleted: number; skipped: number }>('/api/rss/items/cleanup-non-free')
    ElMessage.success(`已清理 ${response.data.deleted} 条，保留 ${response.data.skipped} 条`)
    await fetchItems()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') ElMessage.error(getErrorMessage(error, '清理非免费条目失败'))
  } finally {
    cleanupLoading.value = false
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

const resetFilters = () => {
  Object.assign(filters, { feed_id: '', status: '', media_type: '', keyword: '', free_status: '' })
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
  } catch (error) {
    ElMessage.error(getErrorMessage(error, '加载条目详情失败'))
  } finally {
    detailLoading.value = false
  }
}

const refreshItemDetail = async () => {
  if (!selectedItem.value) return
  detailRefreshLoading.value = true
  try {
    const response = await axios.post<RssItem>(`/api/rss/items/${selectedItem.value.item_id}/refresh-detail`)
    selectedItem.value = response.data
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

const submitItem = async (item: RssItem) => {
  submitLoadingId.value = item.item_id
  try {
    const response = await axios.post<RssItem>(`/api/rss/items/${item.item_id}/submit`)
    selectedItem.value = response.data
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
  countdownTimer = setInterval(() => {
    countdownNow.value = Date.now()
  }, 60_000)
  refreshAll()
})

onUnmounted(() => {
  if (countdownTimer) clearInterval(countdownTimer)
})
</script>

<template>
  <div class="rss-page">
    <header class="page-header">
      <div class="title-wrap">
        <div class="title-icon"><Rss :size="21" /></div>
        <div>
          <h2>RSS 下载</h2>
          <p>订阅抓取、规则审核与可确认结果的 qB 投递</p>
        </div>
      </div>
      <div class="header-actions">
        <el-button :loading="feedsLoading || itemsLoading" @click="refreshAll">
          <RefreshCw :size="15" />刷新
        </el-button>
        <el-button :loading="cleanupLoading" @click="cleanupNonFreeItems">
          <Trash2 :size="15" />清理非免费
        </el-button>
        <el-button @click="cleanupConfigVisible = true">
          清理任务设置<span v-if="cleanupConfig.is_active" class="config-dot">（已启用）</span>
        </el-button>
        <el-button type="primary" @click="openCreate"><Plus :size="15" />新建订阅</el-button>
      </div>
    </header>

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
        <div><h3>订阅源</h3><span>{{ feeds.length }} 个订阅</span></div>
      </div>
      <el-empty v-if="!feedsLoading && !feeds.length" description="暂无 RSS 订阅">
        <el-button type="primary" @click="openCreate">创建第一个订阅</el-button>
      </el-empty>
      <div v-else class="feed-grid">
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
        <div><h3>条目预览</h3><span>共 {{ total }} 条</span></div>
        <div class="item-heading-actions">
          <el-button
            type="primary"
            :loading="batchRecognizeLoading"
            :disabled="!selectedItems.length"
            @click="batchRecognize"
          >批量识别（{{ selectedItems.length }}）</el-button>
          <div class="filters">
          <el-select v-model="filters.feed_id" clearable placeholder="全部订阅" @change="applyFilters">
            <el-option v-for="feed in feeds" :key="feed.feed_id" :label="feed.name" :value="String(feed.feed_id)" />
          </el-select>
          <el-select v-model="filters.status" clearable placeholder="全部状态" @change="applyFilters">
            <el-option :label="STATUS_LABELS.DISCOVERED" value="DISCOVERED" />
            <el-option :label="STATUS_LABELS.RECOGNIZING" value="RECOGNIZING" />
            <el-option :label="STATUS_LABELS.RECOGNIZED" value="RECOGNIZED" />
            <el-option :label="STATUS_LABELS.RECOGNITION_FAILED" value="RECOGNITION_FAILED" />
            <el-option :label="STATUS_LABELS.SUBMITTING" value="SUBMITTING" />
            <el-option :label="STATUS_LABELS.SUBMITTED" value="SUBMITTED" />
            <el-option :label="STATUS_LABELS.SUBMIT_FAILED + ' / 结果不确定'" value="SUBMIT_FAILED" />
          </el-select>
          <el-select v-model="filters.free_status" clearable placeholder="全部免费状态" @change="applyFilters">
            <el-option label="全部" value="all" />
            <el-option label="免费" value="free" />
            <el-option label="非免费" value="not_free" />
            <el-option label="未知" value="unknown" />
          </el-select>
          <el-select v-model="filters.media_type" clearable filterable allow-create placeholder="全部媒体类型" @change="applyFilters">
            <el-option v-for="option in MEDIA_TYPE_OPTIONS" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
          <el-button :type="filters.media_type === '电视剧' ? 'primary' : 'default'" @click="quickFilterTv">仅电视剧</el-button>
          <el-input v-model="filters.keyword" clearable placeholder="搜索电视剧名称或原标题" @keyup.enter="applyFilters">
            <template #prefix><Search :size="14" /></template>
          </el-input>
          <el-button @click="applyFilters">筛选</el-button>
          <el-button text @click="resetFilters">重置</el-button>
          </div>
        </div>
      </div>

      <el-table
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
          <template #default="{ row }">{{ formatDate(row.published_at) }}</template>
        </el-table-column>
        <el-table-column label="处理状态" width="115">
          <template #default="{ row }"><el-tag size="small" :type="statusType(row)">{{ statusLabel(row) }}</el-tag></template>
        </el-table-column>
        <el-table-column label="免费状态" width="142">
          <template #default="{ row }">
            <div class="free-cell">
              <el-tag size="small" :type="freeStatusType(effectiveFreeStatus(row.free_info))">{{ freeStatusLabel(effectiveFreeStatus(row.free_info)) }}</el-tag>
              <span v-if="row.free_info?.free_until">{{ formatRemaining(row.free_info) }}</span>
              <span v-if="formatDownloadFactor(row.free_info)">{{ formatDownloadFactor(row.free_info) }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="视频大小" width="120">
          <template #default="{ row }">{{ formatVideoSize(row.video_size) }}</template>
        </el-table-column>
        <el-table-column label="做种情况" width="150">
          <template #default="{ row }">
            <div class="swarm-cell">
              <strong>{{ formatSwarmInfo(row.swarm_info) }}</strong>
              <span v-if="row.swarm_info?.completed !== null && row.swarm_info?.completed !== undefined">完成 {{ row.swarm_info.completed }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="版本信息" min-width="230" show-overflow-tooltip>
          <template #default="{ row }">{{ formatReleaseInfo(row.release_info) }}</template>
        </el-table-column>
        <el-table-column label="媒体信息" min-width="240">
          <template #default="{ row }">
            <div v-if="row.recognition_data" class="media-cell">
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
          <template #default="{ row }">{{ row.qb_hash || '—' }}</template>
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
          layout="total, sizes, prev, pager, next"
          @current-change="fetchItems"
          @size-change="applyFilters"
        />
      </div>
    </section>

    <el-dialog v-model="dialogVisible" :title="editingFeed ? '编辑 RSS 订阅' : '新建 RSS 订阅'" width="min(620px, 94vw)">
      <el-form ref="feedFormRef" :model="feedForm" :rules="feedRules" label-position="top">
        <div class="form-grid">
          <el-form-item label="订阅名称" prop="name"><el-input v-model="feedForm.name" /></el-form-item>
          <el-form-item label="启用状态"><el-switch v-model="feedForm.enabled" /></el-form-item>
        </div>
        <el-form-item label="RSS 地址" prop="url">
          <el-input v-model="feedForm.url" type="password" show-password placeholder="粘贴完整 RSS 地址；凭证不会在页面回显" />
          <div v-if="editingFeed" class="field-hint">为避免覆盖已保存的密钥，编辑时需要重新粘贴完整 RSS 地址。</div>
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="qB 实例">
            <el-select v-model="feedForm.qb_config_id" clearable placeholder="选择启用中的 qB 实例">
              <el-option v-for="config in activeQbConfigs" :key="config.id" :label="config.name" :value="config.id" />
            </el-select>
          </el-form-item>
          <el-form-item label="保存路径" prop="save_path"><el-input v-model="feedForm.save_path" /></el-form-item>
          <el-form-item label="分类"><el-input v-model="feedForm.category" /></el-form-item>
          <el-form-item label="标签"><el-input v-model="feedForm.tags" placeholder="多个标签用英文逗号分隔" /></el-form-item>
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
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingFeed" @click="saveFeed">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="cleanupConfigVisible" title="RSS 非免费清理任务" width="min(480px, 92vw)">
      <el-form label-position="top">
        <el-form-item label="Cron 表达式">
          <el-input v-model="cleanupConfig.cron_expression" placeholder="例如 0 3 * * *（每天 03:00）" />
          <div class="field-hint">只清理已确认非免费、未提交且没有 qB Hash 的记录；未知记录会保留。</div>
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

    <el-drawer v-model="detailVisible" title="RSS 条目详情" size="min(680px, 96vw)">
      <div v-loading="detailLoading" class="detail-content" v-if="selectedItem">
        <div class="detail-actions">
          <el-tag :type="statusType(selectedItem)">{{ statusLabel(selectedItem) }}</el-tag>
          <div class="detail-action-buttons">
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
          <el-descriptions-item label="视频大小">{{ formatVideoSize(selectedItem.video_size) }}</el-descriptions-item>
          <el-descriptions-item label="做种情况">
            {{ formatSwarmInfo(selectedItem.swarm_info) }}<span v-if="selectedItem.swarm_info?.completed !== null && selectedItem.swarm_info?.completed !== undefined"> · 完成 {{ selectedItem.swarm_info.completed }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="版本信息">{{ formatReleaseInfo(selectedItem.release_info) }}</el-descriptions-item>
          <el-descriptions-item label="来源">{{ feedName(selectedItem.feed_id) }}</el-descriptions-item>
          <el-descriptions-item label="发布时间">{{ formatDate(selectedItem.published_at) }}</el-descriptions-item>
          <el-descriptions-item label="下载地址">{{ safeUrlSummary(selectedItem.download_url) }}</el-descriptions-item>
          <el-descriptions-item label="GUID">{{ safeUrlSummary(selectedItem.guid) }}</el-descriptions-item>
          <el-descriptions-item label="决策">{{ decisionLabel(selectedItem.decision) }}</el-descriptions-item>
          <el-descriptions-item label="决策原因">{{ stringify(selectedItem.decision_reason) }}</el-descriptions-item>
          <el-descriptions-item label="免费状态">
            <el-tag size="small" :type="freeStatusType(effectiveFreeStatus(selectedItem.free_info))">{{ freeStatusLabel(effectiveFreeStatus(selectedItem.free_info)) }}</el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="免费剩余时间">{{ formatRemaining(selectedItem.free_info) }}</el-descriptions-item>
          <el-descriptions-item label="免费截止时间">{{ formatDate(selectedItem.free_info?.free_until || null) }}</el-descriptions-item>
          <el-descriptions-item label="下载系数">{{ formatDownloadFactor(selectedItem.free_info) || '—' }}</el-descriptions-item>
          <el-descriptions-item label="qB Hash">{{ selectedItem.qb_hash || '—' }}</el-descriptions-item>
          <el-descriptions-item label="错误摘要"><span class="error-text">{{ stringify(selectedItem.last_error) }}</span></el-descriptions-item>
        </el-descriptions>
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
.rss-page { min-height: calc(100vh - 96px); padding: 14px 20px 36px; color: #e2e8f0; }
.page-header, .panel-heading, .feed-name-row, .card-actions, .detail-actions, .warning-switch { display: flex; align-items: center; }
.page-header { justify-content: space-between; gap: 16px; margin-bottom: 16px; }
.title-wrap { display: flex; align-items: center; gap: 13px; }
.title-icon { display: grid; place-items: center; width: 42px; height: 42px; border: 1px solid rgba(59,130,246,.35); border-radius: 12px; color: #60a5fa; background: rgba(59,130,246,.12); box-shadow: 0 0 20px rgba(59,130,246,.13); }
h2, h3, h4, p { margin: 0; }
h2 { font-size: 17px; color: #fff; }
.title-wrap p, .panel-heading span { margin-top: 3px; font-size: 12px; color: #64748b; }
.header-actions { display: flex; gap: 8px; }
.header-actions :deep(.el-button) svg, .card-actions :deep(.el-button) svg { margin-right: 5px; }
.state-alert { margin-bottom: 14px; }
.panel { overflow: hidden; margin-bottom: 16px; border: 1px solid rgba(148,163,184,.12); border-radius: 14px; background: rgba(15,23,42,.72); box-shadow: 0 10px 35px rgba(2,6,23,.2); }
.panel-heading { justify-content: space-between; gap: 14px; padding: 14px 16px; border-bottom: 1px solid rgba(148,163,184,.1); }
.panel-heading h3 { font-size: 14px; color: #f8fafc; }
.item-heading-actions { display: flex; flex-direction: column; align-items: flex-end; gap: 9px; }
.feed-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: 10px; padding: 12px; }
.feed-card { display: flex; flex-direction: column; justify-content: space-between; gap: 14px; min-width: 0; padding: 14px; border: 1px solid rgba(148,163,184,.12); border-radius: 11px; background: rgba(255,255,255,.025); }
.feed-name-row { gap: 8px; }
.feed-name { font-weight: 700; color: #f8fafc; }
.feed-url { overflow: hidden; margin-top: 7px; color: #94a3b8; font: 12px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; text-overflow: ellipsis; white-space: nowrap; }
.feed-meta { display: flex; flex-wrap: wrap; gap: 5px 14px; margin-top: 10px; font-size: 12px; color: #94a3b8; }
.rule-summary { flex-basis: 100%; color: #7dd3fc; }
.feed-state { margin-top: 9px; font-size: 12px; color: #64748b; }
.feed-state.error, .error-text { color: #f87171; }
.card-actions { justify-content: flex-end; flex-wrap: wrap; }
.item-heading { align-items: flex-start; }
.filters { display: flex; flex: 1; flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
.filters :deep(.el-select) { width: 145px; }
.filters :deep(.el-input) { width: 180px; }
.rss-table { --el-table-bg-color: transparent; --el-table-tr-bg-color: transparent; --el-table-header-bg-color: rgba(255,255,255,.035); --el-table-border-color: rgba(148,163,184,.1); --el-table-text-color: #cbd5e1; --el-table-header-text-color: #94a3b8; --el-table-row-hover-bg-color: rgba(59,130,246,.08); cursor: pointer; }
.media-cell { display: flex; flex-direction: column; gap: 3px; }
.media-cell strong { color: #e2e8f0; }
.media-cell span, .muted { font-size: 12px; color: #64748b; }
.free-cell { display: flex; flex-direction: column; align-items: flex-start; gap: 3px; }
.free-cell span { color: #64748b; font-size: 11px; }
.swarm-cell { display: flex; flex-direction: column; gap: 3px; }
.swarm-cell strong { color: #cbd5e1; font-size: 12px; }
.swarm-cell span { color: #64748b; font-size: 11px; }
.pagination-wrap { display: flex; justify-content: flex-end; padding: 14px 16px; }
.form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 0 14px; }
.rule-editor { margin: 4px 0 18px; padding: 13px; border: 1px solid rgba(59,130,246,.2); border-radius: 10px; background: rgba(59,130,246,.045); }
.rule-editor-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.rule-editor-heading > div { display: flex; flex-direction: column; gap: 3px; }
.rule-editor-heading strong { color: #e2e8f0; font-size: 13px; }
.rule-editor-heading span { color: #64748b; font-size: 12px; }
.mode-select { width: 130px; }
.match-preview { padding: 9px 10px; border-radius: 7px; background: rgba(15,23,42,.7); color: #94a3b8; font-size: 12px; line-height: 1.55; }
.match-preview span { margin-right: 8px; color: #38bdf8; font-weight: 700; }
.field-hint { margin-top: 6px; font-size: 12px; color: #64748b; }
.warning-hint { color: #f59e0b; }
.warning-switch { gap: 10px; color: #f59e0b; font-weight: 600; }
.detail-content { min-height: 280px; }
.detail-actions { justify-content: space-between; margin-bottom: 16px; }
.detail-action-buttons { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
.detail-action-buttons :deep(.el-button) svg { margin-right: 5px; }
.detail-section { margin-top: 18px; }
.detail-section h4 { margin-bottom: 8px; color: #cbd5e1; }
pre { overflow: auto; max-height: 320px; margin: 0; padding: 13px; border: 1px solid rgba(148,163,184,.12); border-radius: 9px; background: #020617; color: #94a3b8; font: 12px/1.65 ui-monospace, SFMono-Regular, Menlo, monospace; white-space: pre-wrap; overflow-wrap: anywhere; }
:deep(.el-dialog), :deep(.el-drawer) { --el-dialog-bg-color: #0f172a; --el-drawer-bg-color: #0f172a; color: #cbd5e1; }
:deep(.el-dialog__title), :deep(.el-drawer__title), :deep(.el-form-item__label), :deep(.el-descriptions__label) { color: #e2e8f0 !important; }
:deep(.el-descriptions__body), :deep(.el-descriptions__cell) { background: rgba(15,23,42,.75) !important; color: #cbd5e1 !important; }
@media (max-width: 900px) {
  .rss-page { padding-inline: 12px; }
  .page-header, .item-heading { align-items: stretch; flex-direction: column; }
  .header-actions, .filters { justify-content: flex-start; }
  .item-heading-actions { align-items: stretch; }
  .feed-grid { grid-template-columns: 1fr; }
}
@media (max-width: 600px) {
  .form-grid { grid-template-columns: 1fr; }
  .filters :deep(.el-select), .filters :deep(.el-input) { width: 100%; }
}
</style>
