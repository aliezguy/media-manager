<script setup lang="ts">
import { ref, reactive, computed, watch, onMounted, onUnmounted } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Search, RefreshRight, VideoCamera, Picture, Loading, VideoPlay, Download,
  Tickets, DataAnalysis, MagicStick, Connection, Compass, Close
} from '@element-plus/icons-vue'

// ==================== 类型定义 ====================

// 全局配置（来自 GET /api/config）
interface Config {
  emby_host?: string
  emby_api_key?: string
  emby_user_id?: string
}

// Emby 媒体库（来自 POST /api/libraries，Emby VirtualFolders）
interface Library {
  Name: string
  ItemId?: string
  Id?: string
}

// 媒体汉化状态
type MediaStatus = 'pending' | 'synced' | 'locked' | 'syncing' | 'failed'

// Emby 演员（People 结构，兼容大小写字段）
interface ActorPerson {
  Name: string
  name?: string
  Role?: string
  role?: string
  Id?: string
  Type?: string
}

// 后端 POST /api/actor_items 返回的原始媒体项
interface RawActorItem {
  id: string
  name: string
  year?: number | null
  type: string
  library?: string
  actors?: ActorPerson[]
  poster_url?: string | null
  provider_ids?: Record<string, string>
  sync_status?: MediaStatus
  sync_matched?: number
  sync_total?: number
}

// 单个演员汉化同步结果
interface SyncDetail {
  new_name: string
  emby_name: string
  new_role?: string
  old_name?: string
  old_role?: string
  matched?: boolean
  level?: string
}

interface SyncResult {
  success: boolean
  matched?: number
  total_actors?: number
  details?: SyncDetail[]
  error?: string
}

// 前端列表展示用的媒体项
interface MediaItem {
  id: string
  name: string
  year?: number | null
  type: string
  actors: ActorPerson[]
  poster_url?: string | null
  provider_ids: Record<string, string>
  status: MediaStatus
  sync_matched: number
  sync_total: number
  checked: boolean
  syncing: boolean
  syncResult: SyncResult | null
}

// 分集数据透视（GET /api/media/{id}/details）
interface ActorDetail {
  name: string
  role?: string
  type?: string
  image_url?: string
  local_image_url?: string
  local_image_path?: string
  birth_date?: string
  birth_place?: string
  overview?: string
  sort_order?: number
}

interface SeriesDetail {
  emby_item_id?: string
  title: string
  overview?: string
  recursive_item_count?: number
  actors: ActorDetail[]
}

interface EpisodeDetail {
  emby_item_id?: string
  title?: string
  overview?: string
  index_number?: number
  parent_index_number?: number
  poster_url?: string
  actors: ActorDetail[]
}

interface MediaDetails {
  series: SeriesDetail | null
  episodes: EpisodeDetail[]
}

// 演员展示行（统一“名 饰 角色”格式）
interface ActorDisplayRow {
  name: string
  role?: string
}

// 服务端全局搜索请求体（POST /api/actor_items）
interface ActorItemsPayload {
  library_id: string
  limit: number
  start_index: number
  status_filter?: string
  search?: string
}

// ★ 统一错误消息提取：优先取后端返回的 detail，回退到 Error.message / String(e)
const getErrorMsg = (e: unknown): string => {
  if (typeof e === 'object' && e !== null && 'response' in e) {
    const detail = (e as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
    if (detail) return String(detail)
  }
  return e instanceof Error ? e.message : String(e)
}

const API_URL = ''
const config = reactive<Config>({})
const libraries = ref<Library[]>([])
const items = ref<MediaItem[]>([])
const loading = ref(false)
const auditLoading = ref(false)
const auditingSelected = ref(false)
const autoUpdateEnabled = ref(false)
const autoUpdating = ref(false)

// 分集数据透视
const detailsDrawerVisible = ref(false)
const detailsLoading = ref(false)
const detailsData = ref<MediaDetails>({ series: null, episodes: [] })

// 系统状态轮询（stopPolling 在 onUnmounted 中统一清理）
const systemStatus = ref({ is_running: false, progress: 0, total: 0, current_task: '' })
let _pollTimer: ReturnType<typeof setInterval> | null = null
const stopPolling = () => {
  if (_pollTimer) { clearInterval(_pollTimer); _pollTimer = null }
}
const searchQuery = ref('')
let _searchTimer: ReturnType<typeof setTimeout> | null = null

// ★ 服务端全局搜索：输入防抖 350ms 后自动触发 loadItems
watch(searchQuery, () => {
  if (_searchTimer) clearTimeout(_searchTimer)
  _searchTimer = setTimeout(() => {
    currentPage.value = 1
    loadItems()
  }, 350)
})

// 分集批量富化进度对话框
const enrichDialogVisible = ref(false)
const enrichTaskId = ref('')
const enrichTaskPercent = ref(0)
const enrichTaskMessage = ref('')
const enrichTaskDone = ref(false)
const enrichTargetItem = ref<MediaItem | null>(null)
let _enrichTimer: ReturnType<typeof setInterval> | null = null

// ★ 统一审计进度对话框（审计选中项 + 审计本地汉化状态共用）
const auditDialogVisible = ref(false)
const auditTaskId = ref('')
const auditTaskPercent = ref(0)
const auditTaskMessage = ref('')
const auditTaskDone = ref(false)
let _auditTimer: ReturnType<typeof setInterval> | null = null

// ★ 统一汉化进度对话框（同步选中项 + 全量汉化 + 补齐分集简介共用）
const sinicizeDialogVisible = ref(false)
const sinicizeDialogTitle = ref('媒体信息汉化')
const sinicizeTaskId = ref('')
const sinicizeTaskPercent = ref(0)
const sinicizeTaskMessage = ref('')
const sinicizeTaskDone = ref(false)
let _sinicizeTimer: ReturnType<typeof setInterval> | null = null

const selectedLibrary = ref('')
const selectedStatus = ref('')
const currentPage = ref(1)
const pageSize = ref(20)
const totalItems = ref(0)

const libraryOptions = computed(() => [
  { label: '全部媒体库', value: '' },
  ...libraries.value.map(l => ({ label: l.Name, value: l.ItemId || l.Id }))
])

const statusOptions = [
  { label: '全部状态', value: '' },
  { label: '未汉化', value: 'pending' },
  { label: '已汉化', value: 'synced' },
  { label: '汉化失败', value: 'failed' },
  { label: '已锁定', value: 'locked' },
]

const filteredItems = computed(() => {
  // 搜索和状态筛选均已移至服务端处理，此处直接透传服务端返回的结果
  return items.value
})

const stats = computed(() => {
  const total = items.value.length
  const synced = items.value.filter(i => i.status === 'synced' || i.status === 'locked').length
  return { total, synced }
})

const isAllChecked = computed({
  get: () => filteredItems.value.length > 0 && filteredItems.value.every(i => i.checked),
  set: (val) => { filteredItems.value.forEach(i => { i.checked = val }) }
})

const checkedIds = computed(() => items.value.filter(i => i.checked).map(i => i.id))
const pendingCheckedIds = computed(() => items.value.filter(i => i.checked && i.status !== 'synced' && i.status !== 'locked').map(i => i.id))
const checkedSeriesIds = computed(() => items.value.filter(i => i.checked && i.type === 'Series').map(i => i.id))

const connectEmby = async () => {
  try {
    const res = await axios.post(API_URL + '/api/libraries', config)
    libraries.value = res.data || []
  } catch (e) {
    ElMessage.error('连接 Emby 失败: ' + getErrorMsg(e))
  }
}

const loadItems = async () => {
  if (!selectedLibrary.value) return
  loading.value = true
  items.value = []
  try {
    const startIndex = (currentPage.value - 1) * pageSize.value
    const payload: ActorItemsPayload = {
      ...config, library_id: selectedLibrary.value, limit: pageSize.value, start_index: startIndex
    }
    if (selectedStatus.value) payload.status_filter = selectedStatus.value
    if (searchQuery.value) payload.search = searchQuery.value
    const res = await axios.post(API_URL + '/api/actor_items', payload)
    items.value = (res.data.items || []).map((item: RawActorItem) => ({
      id: item.id, name: item.name, year: item.year, type: item.type,
      actors: item.actors || [], poster_url: item.poster_url || null, provider_ids: item.provider_ids || {},
      status: item.sync_status || 'pending',
      sync_matched: item.sync_matched || 0,
      sync_total: item.sync_total || 0,
      checked: false, syncing: false, syncResult: null
    }))
    totalItems.value = res.data.total || 0
    ElMessage.success('已加载 ' + items.value.length + ' 个媒体项（共 ' + totalItems.value + '）')
  } catch (e) {
    ElMessage.error('加载失败: ' + getErrorMsg(e))
  } finally {
    loading.value = false
  }
}

const handleBatchSync = async () => {
  const ids = pendingCheckedIds.value
  if (ids.length === 0) { ElMessage.warning('请至少勾选一个未汉化状态的媒体项'); return }

  // ★ 打开统一汉化进度对话框
  sinicizeTaskPercent.value = 0
  sinicizeTaskMessage.value = '正在提交批量汉化任务...'
  sinicizeTaskDone.value = false
  sinicizeDialogVisible.value = true

  try {
    const res = await axios.post(API_URL + '/api/douban/sinicize_selected', { item_ids: ids })
    sinicizeTaskId.value = res.data.task_id
    sinicizeTaskMessage.value = res.data.message
    startSinicizePolling(res.data.task_id)
  } catch (e) {
    sinicizeTaskMessage.value = '提交任务失败'
    sinicizeTaskDone.value = true
    ElMessage.error('提交失败: ' + getErrorMsg(e))
  }
}

const handleForceTranslate = async () => {
  const ids = checkedIds.value
  if (ids.length === 0) { ElMessage.warning('请至少勾选一个媒体项'); return }

  try {
    await ElMessageBox.confirm(
      '此操作将强制重新汉化选中的媒体，可能会覆盖您手动修改过的中文数据！是否继续？',
      '⚠️ 强制汉化警告',
      { confirmButtonText: '确认强制汉化', cancelButtonText: '取消', type: 'error' }
    )
  } catch { return }

  // ★ 打开统一汉化进度对话框
  sinicizeTaskPercent.value = 0
  sinicizeTaskMessage.value = '正在提交强制汉化任务...'
  sinicizeTaskDone.value = false
  sinicizeDialogVisible.value = true

  try {
    const res = await axios.post(API_URL + '/api/sync/force_translate_batch', { item_ids: ids })
    sinicizeTaskId.value = res.data.task_id
    sinicizeTaskMessage.value = res.data.message
    startSinicizePolling(res.data.task_id)
  } catch (e) {
    sinicizeTaskMessage.value = '提交任务失败'
    sinicizeTaskDone.value = true
    ElMessage.error('提交失败: ' + getErrorMsg(e))
  }
}

const handleFullSync = async () => {
  if (!selectedLibrary.value) { ElMessage.warning('请先选择媒体库'); return }
  try {
    await ElMessageBox.confirm(
      '将对当前媒体库的所有未汉化媒体项执行全量汉化，可能需要较长时间。确定继续？',
      '全量汉化确认',
      { confirmButtonText: '开始全量汉化', cancelButtonText: '取消', type: 'warning' }
    )
  } catch { return }

  // ★ 打开统一汉化进度对话框
  sinicizeTaskPercent.value = 0
  sinicizeTaskMessage.value = '正在提交全量汉化任务...'
  sinicizeTaskDone.value = false
  sinicizeDialogVisible.value = true

  try {
    const res = await axios.post(API_URL + '/api/douban/sinicize_all', { library_id: selectedLibrary.value })
    sinicizeTaskId.value = res.data.task_id
    sinicizeTaskMessage.value = res.data.message
    startSinicizePolling(res.data.task_id)
  } catch (e) {
    sinicizeTaskMessage.value = '提交任务失败'
    sinicizeTaskDone.value = true
    ElMessage.error('提交失败: ' + getErrorMsg(e))
  }
}

// ★ 批量补齐分集简介（写回 Emby + 落库审计，不动演员）
const handleRepairEpisodeOverviews = async () => {
  // 作用域判定：勾选里有 Series → 指定剧；一个 Series 都没勾 → 全库
  let seriesIds = checkedSeriesIds.value
  let scopeMsg: string

  if (checkedIds.value.length > 0 && seriesIds.length === 0) {
    // 勾选了但全不是 Series（Movie / Episode）→ 提示并回退全库
    ElMessage.warning('勾选的项中没有「剧集」(Series)，将改为全库补齐分集简介')
    seriesIds = []
    scopeMsg = '全库扫描所有有分集记录的剧集，补齐非中文分集简介'
  } else if (seriesIds.length > 0) {
    scopeMsg = `补齐 ${seriesIds.length} 部选中剧集的分集简介`
  } else {
    scopeMsg = '全库扫描所有有分集记录的剧集，补齐非中文分集简介'
  }

  try {
    await ElMessageBox.confirm(
      `本次将执行：${scopeMsg}\n\n` +
      '该操作只翻译分集简介并写回 Emby（不动演员/角色数据），已中文的简介会自动跳过。是否继续？',
      '补齐分集简介',
      { confirmButtonText: '开始补齐', cancelButtonText: '取消', type: 'warning' }
    )
  } catch { return }

  // ★ 复用统一汉化进度对话框 + 轮询
  sinicizeTaskPercent.value = 0
  sinicizeTaskMessage.value = '正在提交分集简介补齐任务...'
  sinicizeTaskDone.value = false
  sinicizeDialogTitle.value = '补齐分集简介'
  sinicizeDialogVisible.value = true

  try {
    const res = await axios.post(API_URL + '/api/sync/repair_episode_overviews', { item_ids: seriesIds })
    const taskId: string = res.data.task_id || ''
    if (!taskId) {
      // 后端判定无需修复 → 直接提示并短暂展示后关闭
      stopSinicizePolling()
      sinicizeTaskMessage.value = res.data.message || '没有需要补齐的分集简介'
      sinicizeTaskDone.value = true
      sinicizeTaskPercent.value = 100
      ElMessage.info(sinicizeTaskMessage.value)
      setTimeout(() => {
        if (sinicizeDialogVisible.value) sinicizeDialogVisible.value = false
      }, 1500)
      return
    }
    sinicizeTaskId.value = taskId
    sinicizeTaskMessage.value = res.data.message
    startSinicizePolling(taskId)
  } catch (e) {
    sinicizeTaskMessage.value = '提交任务失败'
    sinicizeTaskDone.value = true
    ElMessage.error('提交失败: ' + getErrorMsg(e))
  }
}

// ==========================================
// ★ 统一审计进度轮询（审计选中项 + 审计本地汉化状态共用）
// ==========================================

const stopAuditPolling = () => {
  if (_auditTimer) { clearInterval(_auditTimer); _auditTimer = null }
}

const startAuditPolling = (taskId: string) => {
  stopAuditPolling()
  _auditTimer = setInterval(async () => {
    try {
      const res = await axios.get(API_URL + '/api/tasks/' + taskId)
      const s = res.data
      auditTaskMessage.value = s.message || ''

      if (s.status === 'completed') {
        // ★ 核心修复：完成时强制 100%，无论后端 current 是否对齐
        stopAuditPolling()
        auditTaskDone.value = true
        auditTaskPercent.value = 100
        ElMessage.success(s.message || '审计完成')
        await loadItems()
        items.value.forEach(i => { i.checked = false })
        // ★ 延迟 1.5 秒自动关闭弹窗，避免用户困惑
        setTimeout(() => {
          if (auditDialogVisible.value) auditDialogVisible.value = false
        }, 1500)
      } else if (s.status === 'error' || s.status === 'failed') {
        // ★★★ 异常状态阻断：后端任务崩溃，强制释放弹窗 + 刷新列表 ★★★
        stopAuditPolling()
        ElMessage.error(`审计任务异常终止: ${s.message || '未知错误'}`)
        auditDialogVisible.value = false
        await loadItems()
      } else {
        // ★ 安全计算：Math.floor 防越界，total=0 时显示 0
        auditTaskPercent.value = s.total > 0
          ? Math.min(99, Math.floor((s.current / s.total) * 100))
          : 0
      }
    } catch (e) {
      // ★ 轮询 API 失败 → 立即停止，释放弹窗，允许用户手动关闭
      stopAuditPolling()
      auditTaskDone.value = true
      auditTaskMessage.value = '无法获取任务进度（网络异常），请手动关闭窗口'
    }
  }, 1000)
}

const closeAuditDialog = () => {
  stopAuditPolling()
  auditDialogVisible.value = false
}

// ==========================================
// ★ 统一汉化进度轮询（同步选中项 + 全量汉化共用）
// ==========================================

const stopSinicizePolling = () => {
  if (_sinicizeTimer) { clearInterval(_sinicizeTimer); _sinicizeTimer = null }
}

const startSinicizePolling = (taskId: string) => {
  stopSinicizePolling()
  _sinicizeTimer = setInterval(async () => {
    try {
      const res = await axios.get(API_URL + '/api/tasks/' + taskId)
      const s = res.data
      sinicizeTaskMessage.value = s.message || ''

      if (s.status === 'completed') {
        stopSinicizePolling()
        sinicizeTaskDone.value = true
        sinicizeTaskPercent.value = 100
        ElMessage.success(s.message || '汉化完成')
        await loadItems()
        items.value.forEach(i => { i.checked = false })
        setTimeout(() => {
          if (sinicizeDialogVisible.value) sinicizeDialogVisible.value = false
        }, 1500)
      } else if (s.status === 'error' || s.status === 'failed') {
        // ★★★ 异常状态阻断：后端任务崩溃，强制释放弹窗 + 刷新列表 ★★★
        stopSinicizePolling()
        ElMessage.error(`汉化任务异常终止: ${s.message || '未知错误'}`)
        sinicizeDialogVisible.value = false
        await loadItems()
      } else {
        sinicizeTaskPercent.value = s.total > 0
          ? Math.min(99, Math.floor((s.current / s.total) * 100))
          : 0
      }
    } catch (e) {
      stopSinicizePolling()
      sinicizeTaskDone.value = true
      sinicizeTaskMessage.value = '无法获取任务进度（网络异常），请手动关闭窗口'
    }
  }, 1000)
}

const closeSinicizeDialog = () => {
  stopSinicizePolling()
  sinicizeDialogVisible.value = false
}

const handleAuditLocal = async () => {
  if (!selectedLibrary.value) { ElMessage.warning('请先选择媒体库'); return }
  try {
    await ElMessageBox.confirm(
      '是否扫描 Emby 库中已经汉化的数据并同步到本地状态表？将通过 TMDB 整季 API 批量处理剧集分集数据，进度可实时查看。',
      '同步本地状态',
      { confirmButtonText: '开始扫描', cancelButtonText: '取消', type: 'info' }
    )
  } catch { return }

  // 打开进度对话框
  auditTaskPercent.value = 0
  auditTaskMessage.value = '正在提交审计任务...'
  auditTaskDone.value = false
  auditDialogVisible.value = true

  try {
    const res = await axios.post(API_URL + '/api/audit/batch', {
      library_id: selectedLibrary.value,
      item_ids: [],
    })
    auditTaskId.value = res.data.task_id
    auditTaskMessage.value = res.data.message
    startAuditPolling(res.data.task_id)
  } catch (e) {
    auditTaskMessage.value = '提交任务失败'
    auditTaskDone.value = true
    ElMessage.error('提交失败: ' + getErrorMsg(e))
  }
}

const handleAuditSelected = async () => {
  const ids = checkedIds.value
  if (ids.length === 0) { ElMessage.warning('请至少勾选一个媒体项'); return }

  // 打开进度对话框
  auditTaskPercent.value = 0
  auditTaskMessage.value = '正在提交审计任务...'
  auditTaskDone.value = false
  auditDialogVisible.value = true

  try {
    const res = await axios.post(API_URL + '/api/audit/batch', {
      item_ids: ids,
      library_id: '',
    })
    auditTaskId.value = res.data.task_id
    auditTaskMessage.value = res.data.message
    startAuditPolling(res.data.task_id)
  } catch (e) {
    auditTaskMessage.value = '提交任务失败'
    auditTaskDone.value = true
    ElMessage.error('提交失败: ' + getErrorMsg(e))
  }
}

const handleToggleAuto = async (val: boolean) => {
  autoUpdating.value = true
  try {
    autoUpdateEnabled.value = val
    ElMessage.success(val ? '自动化更新已开启' : '自动化更新已关闭')
  } catch (e) { ElMessage.error('切换失败'); autoUpdateEnabled.value = !val }
  finally { autoUpdating.value = false }
}

const statusLabel = (s: MediaStatus): string => ({ pending: '未汉化', synced: '已汉化', locked: '已锁定', syncing: '汉化中', failed: '汉化失败' }[s] || s)
const statusPillClass = (s: MediaStatus): string => ({
  pending: 'pill-pending',
  synced: 'pill-synced',
  locked: 'pill-locked',
  syncing: 'pill-syncing',
  failed: 'pill-failed',
}[s] || 'pill-locked')

const getPosterGradient = (name: string) => {
  const g = [
    'linear-gradient(135deg, #13161D 0%, #1A1E28 55%, #222836 100%)',
    'linear-gradient(135deg, #0E1015 0%, #161A23 55%, #1E2432 100%)',
    'linear-gradient(135deg, #141821 0%, #1C212E 55%, #13161D 100%)',
    'linear-gradient(135deg, #12151C 0%, #1B1F2A 55%, #242A38 100%)',
    'linear-gradient(135deg, #101319 0%, #181D27 55%, #202634 100%)',
  ]
  let h = 0
  for (let i = 0; i < name.length; i++) h = name.charCodeAt(i) + ((h << 5) - h)
  return g[Math.abs(h) % g.length]
}

// ★ 封面 URL 归一化 — WebDAV 代理优先（缓存优先 + TMDB 兜底并回写，二次加载命中 WebDAV）：
// 需 tmdb_id + year 才能拼代理地址；缺失时回退 Emby 原始海报。
const getPosterUrl = (item: MediaItem) => {
  const tmdbId = item.provider_ids?.Tmdb || item.provider_ids?.tmdb || item.provider_ids?.TMDb || ''
  if (item.id && tmdbId && item.year) {
    const mediaType = item.type === 'Movie' ? 'movie' : 'tv'
    const qs = new URLSearchParams({
      media_type: mediaType,
      tmdb_id: String(tmdbId),
      name: item.name,
      year: String(item.year),
      image_type: 'poster',
      emby_item_id: item.id,   // ★ Emby 兜底：tmdb_id 失效/错配时用 Emby 原图海报回写
    })
    return '/api/webdav-image/media?' + qs.toString()
  }
  if (!config.emby_host || !config.emby_api_key || !item.id) return null
  return config.emby_host + '/emby/Items/' + item.id + '/Images/Primary?api_key=' + config.emby_api_key
}

// ★ 头像 URL 归一化 — WebDAV 代理优先（缓存优先 + TMDB 兜底），静态挂载兜底：
// 1. local_image_path 为 DB 相对地址（如 "张/张译-tmdb-12345/folder.png"），
//    转成 /api/webdav-image/people?path=... 代理 URL（同源，局域网/本机均可达）。
//    仅当路径是 tmdb 三段式才走代理（旧格式代理不认，回退静态挂载）。
// 2. 静态挂载 /static_actors/...（同源相对路径，由 Vite 代理 / 后端静态挂载转发）。
//    后端经 Vite 代理(changeOrigin)拼出的 local_image_url 可能是 http://127.0.0.1:8000/static_actors/...，
//    手机等局域网设备访问会指向设备自身 → 失败，故剥离协议+主机保留路径。
// 3. 最后兜底外部直链 image_url。
const WEBDAV_TMDB_RE = /^[^/]+\/[^/]+-tmdb-\d+\/[^/]+$/
const resolveActorAvatar = (act: { local_image_path?: string; local_image_url?: string; image_url?: string }) => {
  if (act.local_image_path && WEBDAV_TMDB_RE.test(act.local_image_path)) {
    return '/api/webdav-image/people?path=' + encodeURIComponent(act.local_image_path)
  }
  const url = act.local_image_url || act.image_url
  if (!url) return ''
  // 指向本机回环地址的绝对 URL → 剥离协议+主机，保留路径交给同源代理
  if (/^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?\//i.test(url)) {
    return url.replace(/^https?:\/\/[^/]+/i, '')
  }
  return url
}

const getSyncTag = (item: MediaItem) => {
  if (!item.syncResult) return null
  if (item.syncResult.success) return '✓ 匹配 ' + item.syncResult.matched + '/' + item.syncResult.total_actors
  return '✘ 失败'
}

// ★ 最终展示行：演员名（已汉化优先取新名）+ 角色名，统一“名 饰 角色”格式（纯展示层，不改动业务逻辑）
const actorDisplayRows = (item: MediaItem): ActorDisplayRow[] => {
  const details = (item.status === 'synced' && item.syncResult) ? (item.syncResult.details || []) : []
  if (details.length) {
    return details.map(d => ({ name: d.new_name || d.emby_name, role: d.new_role || '' }))
  }
  return (item.actors || []).map(a => ({ name: a.Name || a.name, role: a.Role || a.role })) as ActorDisplayRow[]
}

const openDetailsDrawer = async (itemId: string) => {
  detailsDrawerVisible.value = true
  detailsLoading.value = true
  detailsData.value = { series: null, episodes: [] }
  try {
    const res = await axios.get(API_URL + '/api/media/' + itemId + '/details')
    detailsData.value = res.data
  } catch (e) {
    ElMessage.error('加载分集详情失败: ' + getErrorMsg(e))
    detailsDrawerVisible.value = false
  } finally {
    detailsLoading.value = false
  }
}

// ==========================================
// 分集批量富化 — 后台任务 + 进度轮询
// ==========================================

const stopEnrichPolling = () => {
  if (_enrichTimer) { clearInterval(_enrichTimer); _enrichTimer = null }
}

const handleBatchEnrichEpisodes = async (item: MediaItem) => {
  if (!item || item.type !== 'Series') {
    ElMessage.warning('仅剧集 (Series) 支持分集批量富化')
    return
  }
  try {
    await ElMessageBox.confirm(
      `将对《${item.name}》执行分集批量富化：通过 TMDB 获取所有分集的简介和客串演员，并自动走本地头像漏斗。确定继续？`,
      '分集批量富化',
      { confirmButtonText: '开始执行', cancelButtonText: '取消', type: 'info' }
    )
  } catch { return }

  // 打开进度对话框
  enrichTaskPercent.value = 0
  enrichTaskMessage.value = '正在提交任务...'
  enrichTaskDone.value = false
  enrichTargetItem.value = item
  enrichDialogVisible.value = true

  try {
    const res = await axios.post(API_URL + '/api/episodes/batch-enrich', { item_id: item.id })
    enrichTaskId.value = res.data.task_id
    enrichTaskMessage.value = res.data.message

    // 启动轮询（每秒一次）
    _enrichTimer = setInterval(async () => {
      try {
        const statusRes = await axios.get(API_URL + '/api/tasks/' + enrichTaskId.value)
        const s = statusRes.data
        enrichTaskMessage.value = s.message || ''

        if (s.status === 'completed') {
          stopEnrichPolling()
          enrichTaskDone.value = true
          enrichTaskPercent.value = 100
          ElMessage.success(s.message || '分集批量富化完成')
          await loadItems()
          // ★ 延迟 1.5 秒自动关闭
          setTimeout(() => {
            if (enrichDialogVisible.value) enrichDialogVisible.value = false
          }, 1500)
        } else if (s.status === 'error' || s.status === 'failed') {
          // ★★★ 异常状态阻断：后端任务崩溃，强制释放弹窗 + 刷新列表 ★★★
          stopEnrichPolling()
          ElMessage.error(`分集富化任务异常终止: ${s.message || '未知错误'}`)
          enrichDialogVisible.value = false
          await loadItems()
        } else {
          enrichTaskPercent.value = s.total > 0
            ? Math.min(99, Math.floor((s.current / s.total) * 100))
            : 0
        }
      } catch (e) {
        // ★ 轮询 API 失败 → 立即停止，释放弹窗
        stopEnrichPolling()
        enrichTaskDone.value = true
        enrichTaskMessage.value = '无法获取任务进度（网络异常），请手动关闭窗口'
      }
    }, 1000)
  } catch (e) {
    enrichTaskMessage.value = '提交任务失败'
    enrichTaskDone.value = true
    ElMessage.error('提交失败: ' + getErrorMsg(e))
  }
}

const closeEnrichDialog = () => {
  stopEnrichPolling()
  enrichDialogVisible.value = false
}

onMounted(async () => {
  try {
    const res = await axios.get(API_URL + '/api/config')
    Object.assign(config, res.data)
    if (config.emby_api_key) await connectEmby()
  } catch (e) {}
})

onUnmounted(() => {
  stopPolling()
  stopEnrichPolling()
  stopAuditPolling()
  stopSinicizePolling()
})


</script>
<template>
  <div class="studio-root">
    <!-- ==================== Sticky Obsidian Cinema 顶部操作区 ==================== -->
    <div class="studio-sticky-shell">
      <!-- 第一行：统一吸顶页头 + 筛选 -->
      <header class="cinema-header studio-header">
        <div class="cinema-header-title-group">
          <div class="cinema-header-title-row">
            <h1 class="cinema-title">媒体信息中文化</h1>
            <span class="cinema-pill cinema-pill--primary stats-pill cinema-nums">
              <span class="stats-dot" aria-hidden="true" />
              <span>已汉化 <strong>{{ stats.synced }}</strong> / {{ stats.total }}</span>
            </span>
          </div>
        </div>

        <div class="cinema-header-actions studio-filters">
          <el-select v-model="selectedLibrary" placeholder="选择媒体库" class="hdr-select" size="default" :disabled="systemStatus.is_running" @change="currentPage=1;loadItems()">
            <el-option v-for="opt in libraryOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
          </el-select>
          <el-select v-model="selectedStatus" placeholder="全部状态" class="hdr-select" size="default" @change="currentPage=1;loadItems()">
            <el-option v-for="opt in statusOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
          </el-select>
          <el-input v-model="searchQuery" placeholder="搜索剧名..." :prefix-icon="Search" class="hdr-search" clearable size="default" />
          <div class="auto-switch">
            <span class="switch-label">自动化更新</span>
            <el-switch v-model="autoUpdateEnabled" :loading="autoUpdating" @change="handleToggleAuto" />
          </div>
        </div>
      </header>

      <!-- 第二行：选中信息 + 批量操作条 -->
      <div v-if="filteredItems.length > 0" class="studio-batch-bar">
        <div class="studio-batch-left">
          <el-checkbox v-model="isAllChecked" :indeterminate="checkedIds.length > 0 && !isAllChecked" class="cinema-checkbox select-all-check">
            全选 (<span class="cinema-nums">{{ checkedIds.length }}/{{ filteredItems.length }}</span>)
          </el-checkbox>
          <span class="select-count cinema-nums">已选 <strong>{{ pendingCheckedIds.length }}</strong> 个待处理项</span>
        </div>

        <div class="hdr-actions">
          <el-button
            size="small"
            class="btn-ghost"
            :icon="Connection"
            :disabled="pendingCheckedIds.length === 0 || systemStatus.is_running"
            @click="handleBatchSync"
          >{{ pendingCheckedIds.length > 0 ? '同步选中项 (' + pendingCheckedIds.length + ')' : '批量执行中文化' }}</el-button>
          <el-button
            size="small"
            class="btn-ghost btn-danger-ghost"
            :icon="RefreshRight"
            :disabled="checkedIds.length === 0 || systemStatus.is_running"
            @click="handleForceTranslate"
          >强制汉化(覆盖)</el-button>
          <el-button
            size="small"
            class="btn-primary"
            :icon="MagicStick"
            :disabled="systemStatus.is_running || !selectedLibrary"
            @click="handleFullSync"
          >全量汉化</el-button>
          <el-button
            size="small"
            class="btn-ghost"
            :icon="Tickets"
            :disabled="systemStatus.is_running"
            @click="handleRepairEpisodeOverviews"
          >补齐分集简介</el-button>
          <el-button
            size="small"
            class="btn-ghost"
            :icon="Compass"
            :loading="auditLoading"
            :disabled="systemStatus.is_running || !selectedLibrary"
            @click="handleAuditLocal"
          >审计本地汉化状态</el-button>
          <el-button
            size="small"
            class="btn-ghost"
            :icon="DataAnalysis"
            :loading="auditingSelected"
            :disabled="checkedIds.length === 0 || systemStatus.is_running"
            @click="handleAuditSelected"
          >审计选中项</el-button>
        </div>
      </div>
    </div>

    <!-- ==================== 系统任务进度横幅 ==================== -->
    <div v-if="systemStatus.is_running" class="studio-banner-wrap">
      <div class="progress-banner">
        <div class="progress-info">
          <el-icon class="is-loading" :size="16"><Loading /></el-icon>
          <span>后台正在执行汉化任务: <strong>{{ systemStatus.current_task || '处理中...' }}</strong></span>
          <span class="progress-count cinema-mono">({{ systemStatus.progress }}/{{ systemStatus.total }})</span>
        </div>
        <el-progress :percentage="systemStatus.total > 0 ? Math.round((systemStatus.progress / systemStatus.total) * 100) : 0" :stroke-width="4" :show-text="false" color="#5E8BFF" />
      </div>
    </div>

    <!-- ==================== 演员卡片网格 ==================== -->
    <div class="studio-content">
      <div class="cards-grid">
        <!-- 加载态 -->
        <div v-if="loading" class="loading-overlay">
          <el-icon class="is-loading" :size="30"><Loading /></el-icon>
          <span>正在加载媒体数据...</span>
        </div>

        <!-- 卡片（横向左右结构） -->
        <div
          v-for="item in filteredItems"
          :key="item.id"
          class="media-card group"
          :class="{
            'is-locked': item.status === 'locked',
            'is-synced': item.status === 'synced',
            'is-checked': item.checked
          }"
          @click="item.checked = !item.checked"
        >
          <!-- ===== 左侧海报区：2:3 竖版海报，黑曜石精细画框 ===== -->
          <div class="poster-frame">
            <el-image :src="getPosterUrl(item)" fit="cover" class="poster-img" lazy>
              <template #placeholder><div class="poster-skeleton"></div></template>
              <template #error>
                <div class="poster-placeholder" :style="{ background: getPosterGradient(item.name) }">
                  <el-icon :size="24"><VideoCamera /></el-icon>
                </div>
              </template>
            </el-image>
            <div class="poster-edge-fade" aria-hidden="true"></div>
          </div>

          <!-- ===== 右侧信息区 ===== -->
          <div class="card-body">
            <!-- 标题区：Checkbox 与大标题垂直居中，状态徽章紧贴最右侧 -->
            <div class="card-head">
              <div class="card-head-left">
                <div class="card-check-wrap" @click.stop>
                  <el-checkbox v-model="item.checked" class="cinema-checkbox card-check" @click.stop />
                </div>
                <div class="card-title-block">
                  <h3 class="card-title" :title="item.name">{{ item.name }}</h3>
                  <div class="card-meta cinema-nums">
                    <span>{{ item.year || '—' }}</span>
                    <span class="meta-sep">·</span>
                    <span>{{ item.type === 'Movie' ? '电影' : '剧集' }}</span>
                    <template v-if="item.actors.length">
                      <span class="meta-sep">·</span>
                      <span class="truncate">{{ item.actors.length }} 位演员</span>
                    </template>
                  </div>
                </div>
              </div>
              <span class="status-pill" :class="statusPillClass(item.status)">{{ statusLabel(item.status) }}</span>
            </div>

            <!-- ===== 演员列表区：双列网格铺满右侧，固定高度内滚动 ===== -->
            <div class="actor-scroll">
              <!-- 抓取中 -->
              <div v-if="item.syncing" class="actor-full-span actor-syncing"><el-icon class="is-loading" :size="12"><Loading /></el-icon> 抓取中...</div>

              <!-- 单行演员数据：演员名 饰 角色名（已汉化优先取新名；min-w-0 + truncate 防溢出） -->
              <div
                v-for="(r, ri) in actorDisplayRows(item)"
                :key="'actor-' + ri"
                class="actor-row"
                :title="r.role ? (r.name + ' 饰 ' + r.role) : r.name"
              >
                <span class="actor-name">{{ r.name }}</span>
                <span v-if="r.role" class="actor-sep">饰</span>
                <span v-if="r.role" class="actor-role">{{ r.role }}</span>
              </div>

              <!-- 尾部信息 -->
              <div v-if="actorDisplayRows(item).length === 0" class="actor-full-span actor-empty">暂无演员</div>
              <div v-if="getSyncTag(item)" class="actor-full-span sync-tag cinema-nums">{{ getSyncTag(item) }}</div>
            </div>

            <!-- ===== 底部操作栏：沉底，细线贯穿整个右侧信息区 ===== -->
            <div v-if="item.type === 'Series'" class="card-footer">
              <button type="button" class="card-action" @click.stop="openDetailsDrawer(item.id)">
                <el-icon :size="12"><Tickets /></el-icon><span>分集海报</span>
              </button>
              <button type="button" class="card-action" @click.stop="handleBatchEnrichEpisodes(item)">
                <el-icon :size="12"><Download /></el-icon><span>批量获取</span>
              </button>
            </div>
          </div>
        </div>

        <!-- 空状态 -->
        <div v-if="!loading && filteredItems.length === 0 && selectedLibrary" class="empty-state cinema-panel">
          <el-icon :size="44"><Picture /></el-icon>
          <p>暂无匹配的媒体项</p>
          <span>尝试调整筛选条件或搜索关键词</span>
        </div>
        <div v-if="!loading && !selectedLibrary" class="empty-state cinema-panel">
          <el-icon :size="44"><VideoPlay /></el-icon>
          <p>请先选择媒体库</p>
          <span>在上方下拉框中选择 Emby 媒体库后自动加载数据</span>
        </div>
      </div>
    </div>

    <!-- ==================== 分页 ==================== -->
    <div class="pagination-bar">
      <el-pagination v-model:current-page="currentPage" v-model:page-size="pageSize" :total="totalItems" :page-sizes="[10, 20, 50]" layout="total, sizes, prev, pager, next, jumper" background small @current-change="loadItems" @size-change="currentPage=1;loadItems()" />
    </div>

    <!-- 分集数据透视抽屉 -->
    <el-drawer v-model="detailsDrawerVisible" title="分集数据透视" direction="rtl" size="600px" :close-on-click-modal="true" :close-on-press-escape="true" :show-close="false">
      <!-- ★ 自定义头部插槽：完全掌控布局，彻底绕开 EP 默认关闭按钮的定位/样式问题 -->
      <template #header="{ close }">
        <div class="details-drawer-header">
          <span class="details-drawer-title">分集数据透视</span>
          <button type="button" class="details-drawer-close" aria-label="关闭" @click="close">
            <el-icon :size="16"><Close /></el-icon>
          </button>
        </div>
      </template>
      <div v-loading="detailsLoading" class="details-container">
        <!-- 剧集信息 -->
        <div v-if="detailsData.series" class="details-series-info">
          <h3 class="details-series-title">{{ detailsData.series.title }}</h3>
          <p class="details-series-overview">{{ detailsData.series.overview || '暂无简介' }}</p>
          <div class="details-series-meta cinema-nums">
            <span class="cinema-pill">共 {{ detailsData.episodes.length || detailsData.series.recursive_item_count }} 个子项</span>
            <span v-if="detailsData.series.actors.length" class="cinema-pill cinema-pill--primary">常驻演员 {{ detailsData.series.actors.length }} 人</span>
          </div>
        </div>

        <!-- 常驻演员 -->
        <div v-if="detailsData.series && detailsData.series.actors.length" class="details-section">
          <h4 class="details-section-title">常驻演员</h4>
          <div class="actor-avatar-list">
            <div v-for="(act, idx) in detailsData.series.actors" :key="'sa-' + idx" class="actor-avatar-item">
              <div class="actor-avatar-box" style="width:56px;height:56px">
                <img v-if="act.local_image_url || act.image_url"
                     :src="resolveActorAvatar(act)"
                     referrerpolicy="no-referrer" class="actor-avatar-img" />
                <span v-else class="actor-avatar-txt" style="font-size:22px">{{ act.name ? act.name.charAt(0) : '?' }}</span>
              </div>
              <div class="actor-avatar-name">{{ act.name }}</div>
              <div class="actor-avatar-role">{{ act.role || '演员' }}</div>
            </div>
          </div>
        </div>

        <!-- 分集详情 -->
        <div v-if="detailsData.episodes.length" class="details-section">
          <h4 class="details-section-title cinema-nums">分集详情 ({{ detailsData.episodes.length }})</h4>
          <el-collapse accordion>
            <el-collapse-item v-for="ep in detailsData.episodes" :key="'ep-' + ep.emby_item_id">
              <template #title>
                <span class="ep-title-label cinema-nums">
                  第 {{ ep.index_number }} 集: {{ ep.title || '未命名' }}
                </span>
              </template>
              <div class="ep-content">
                <div class="ep-overview">{{ ep.overview || '暂无简介' }}</div>
                <div v-if="ep.actors.length" class="ep-actors">
                  <div class="actor-avatar-list">
                    <div v-for="(act, idx) in ep.actors" :key="'epa-' + idx" class="actor-avatar-item">
                      <div class="actor-avatar-box" style="width:48px;height:48px">
                        <img v-if="act.local_image_url || act.image_url"
                             :src="resolveActorAvatar(act)"
                             referrerpolicy="no-referrer" class="actor-avatar-img" />
                        <span v-else class="actor-avatar-txt" style="font-size:18px">{{ act.name ? act.name.charAt(0) : '?' }}</span>
                      </div>
                      <div class="actor-avatar-name">{{ act.name }}</div>
                      <div class="actor-avatar-role">{{ act.role || '演员' }}</div>
                    </div>
                  </div>
                </div>
                <div v-else class="ep-no-actors">暂无演员数据</div>
              </div>
            </el-collapse-item>
          </el-collapse>
        </div>

        <div v-if="!detailsLoading && detailsData.series && !detailsData.episodes.length" class="details-empty">
          该剧集暂无分集数据
        </div>
      </div>
    </el-drawer>

    <!-- 分集批量富化进度对话框 -->
    <el-dialog
      v-model="enrichDialogVisible"
      title="分集批量富化"
      width="500px"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      :show-close="true"
      @close="closeEnrichDialog"
    >
      <div class="enrich-dialog-body">
        <div class="enrich-target-name" v-if="enrichTargetItem">
          <el-icon :size="16"><VideoCamera /></el-icon>
          <strong>{{ enrichTargetItem.name }}</strong>
        </div>
        <div class="enrich-message">{{ enrichTaskMessage }}</div>
        <el-progress
          :percentage="enrichTaskPercent"
          :text-inside="true"
          :stroke-width="20"
          :status="enrichTaskDone ? (enrichTaskPercent === 100 ? 'success' : 'exception') : ''"
          :color="enrichTaskDone ? '' : '#5E8BFF'"
        />
      </div>
      <template #footer>
        <el-button
          type="primary"
          @click="closeEnrichDialog"
        >
          {{ enrichTaskDone ? '关闭' : '后台运行 / 关闭' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- ★ 统一审计进度对话框（审计选中项 + 审计本地汉化状态共用） -->
    <el-dialog
      v-model="auditDialogVisible"
      title="媒体库审计"
      width="500px"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      :show-close="true"
      @close="closeAuditDialog"
    >
      <div class="enrich-dialog-body">
        <div class="enrich-message">{{ auditTaskMessage }}</div>
        <el-progress
          :percentage="auditTaskPercent"
          :text-inside="true"
          :stroke-width="20"
          :status="auditTaskDone ? (auditTaskPercent === 100 ? 'success' : 'exception') : ''"
          :color="auditTaskDone ? '' : '#5E8BFF'"
        />
      </div>
      <template #footer>
        <el-button
          type="primary"
          @click="closeAuditDialog"
        >
          {{ auditTaskDone ? '关闭' : '后台运行 / 关闭' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- ★ 统一汉化进度对话框（同步选中项 + 全量汉化 + 补齐分集简介共用） -->
    <el-dialog
      v-model="sinicizeDialogVisible"
      :title="sinicizeDialogTitle"
      width="500px"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      :show-close="true"
      @close="closeSinicizeDialog"
    >
      <div class="enrich-dialog-body">
        <div class="enrich-message">{{ sinicizeTaskMessage }}</div>
        <el-progress
          :percentage="sinicizeTaskPercent"
          :text-inside="true"
          :stroke-width="20"
          :status="sinicizeTaskDone ? (sinicizeTaskPercent === 100 ? 'success' : 'exception') : ''"
          :color="sinicizeTaskDone ? '' : '#5E8BFF'"
        />
      </div>
      <template #footer>
        <el-button
          type="primary"
          @click="closeSinicizeDialog"
        >
          {{ sinicizeTaskDone ? '关闭' : '后台运行 / 关闭' }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
<style scoped lang="postcss">
/* ==================== Obsidian Cinema 根容器 ==================== */
.studio-root {
  min-height: 100vh;
  background: var(--bg-canvas);
  color: var(--text-primary);
  padding-bottom: 40px;
}

/* ==================== Sticky 顶部操作区 ==================== */
.studio-sticky-shell {
  position: sticky;
  top: 0;
  z-index: 30;
  background: var(--bg-overlay);
  backdrop-filter: blur(14px) saturate(130%);
  -webkit-backdrop-filter: blur(14px) saturate(130%);
  border-bottom: 1px solid var(--border-subtle);
}

.studio-header {
  position: static;
  background: transparent;
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
  border-bottom: none;
}

.stats-pill {
  gap: 6px;
  font-size: 12px;
}
.stats-pill strong {
  color: var(--text-primary);
  font-weight: 600;
}
.stats-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent-primary);
  flex-shrink: 0;
}

.studio-filters {
  gap: 8px;
}

/* 黑曜石极简筛选框 */
.hdr-select { width: 150px; }
.hdr-search { width: 190px; }
.hdr-select :deep(.el-input__wrapper),
.hdr-select :deep(.el-select__wrapper),
.hdr-search :deep(.el-input__wrapper) {
  background: var(--bg-elevated) !important;
  border-radius: var(--radius-sm) !important;
  box-shadow: 0 0 0 1px var(--border-default) inset !important;
  transition: box-shadow 0.16s ease, background-color 0.16s ease;
}
.hdr-select :deep(.el-input__wrapper:hover),
.hdr-select :deep(.el-select__wrapper:hover),
.hdr-search :deep(.el-input__wrapper:hover) {
  box-shadow: 0 0 0 1px var(--border-hover) inset !important;
}
.hdr-select :deep(.el-input__wrapper.is-focus),
.hdr-select :deep(.el-select__wrapper.is-focused),
.hdr-search :deep(.el-input__wrapper.is-focus) {
  background: var(--bg-active) !important;
  box-shadow: 0 0 0 1px var(--accent-primary) inset, 0 0 0 3px var(--accent-primary-soft) !important;
}
.hdr-select :deep(.el-input__inner),
.hdr-search :deep(.el-input__inner) {
  color: var(--text-primary);
}
.hdr-select :deep(.el-input__inner::placeholder),
.hdr-search :deep(.el-input__inner::placeholder) {
  color: var(--text-tertiary);
}

/* 自动化更新开关 */
.auto-switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 32px;
  padding: 0 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
}
.auto-switch .switch-label {
  font-size: 12px;
  color: var(--text-secondary);
  white-space: nowrap;
}
.auto-switch :deep(.el-switch.is-checked .el-switch__core) {
  background-color: var(--accent-primary);
  border-color: var(--accent-primary);
}

/* ==================== 批量操作条 ==================== */
.studio-batch-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 14px;
  padding: 9px 24px;
  border-top: 1px solid var(--border-subtle);
  background: rgba(14, 16, 21, 0.55);
}

.studio-batch-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.select-count {
  font-size: 12px;
  color: var(--text-secondary);
}
.select-count strong {
  color: #93B4FF;
  font-weight: 600;
}

/* ==================== 顶部操作按钮 ==================== */
.hdr-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.hdr-actions .el-button {
  height: 30px;
  padding: 0 12px;
  border-radius: var(--radius-sm);
  font-size: 12px;
  font-weight: 500;
  margin-left: 0;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease, opacity 0.16s ease;
}

.btn-ghost {
  background: var(--bg-elevated) !important;
  border: 1px solid var(--border-default) !important;
  color: var(--text-secondary) !important;
}
.btn-ghost:hover:not(.is-disabled) {
  background: var(--bg-active) !important;
  border-color: var(--border-hover) !important;
  color: var(--text-primary) !important;
}

.btn-danger-ghost {
  background: var(--accent-red-soft) !important;
  color: #FCA5A5 !important;
  border-color: var(--accent-red-border) !important;
}
.btn-danger-ghost:hover:not(.is-disabled) {
  background: rgba(248, 113, 113, 0.22) !important;
  border-color: rgba(248, 113, 113, 0.42) !important;
  color: #FFFFFF !important;
}

.btn-primary {
  background: var(--accent-primary) !important;
  border: 1px solid transparent !important;
  color: #FFFFFF !important;
  box-shadow: var(--specular-top) !important;
}
.btn-primary:hover:not(.is-disabled) {
  background: var(--accent-primary-hover) !important;
  color: #FFFFFF !important;
}
.hdr-actions .el-button.is-disabled {
  opacity: 0.42;
}

/* ==================== 系统任务进度横幅 ==================== */
.studio-banner-wrap {
  padding: 16px 24px 0;
}

.progress-banner {
  background: var(--bg-surface);
  border: 1px solid var(--accent-primary-border);
  border-radius: var(--radius-lg);
  padding: 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  box-shadow: var(--shadow-sm);
}
.progress-info {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--text-primary);
}
.progress-info .el-icon { color: var(--accent-primary); }
.progress-info strong { color: #93B4FF; font-weight: 600; }
.progress-count {
  font-size: 12px;
  color: var(--text-secondary);
  margin-left: auto;
}

/* ==================== 卡片网格 ==================== */
.studio-content {
  padding: 20px 24px;
}

/* 横向卡片：1列 → md:2 → lg:3 → 2xl:4 */
.cards-grid {
  @apply grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4 gap-4 md:gap-5;
}

/* 黑曜石横向左右结构卡片 */
.media-card {
  display: flex;
  flex-direction: row;
  height: 242px;
  overflow: hidden;
  cursor: pointer;
  background: var(--bg-surface);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  transition: border-color 0.18s ease, background-color 0.18s ease, box-shadow 0.18s ease, transform 0.18s ease;
}
.media-card:hover {
  background: #161A23;
  border-color: var(--border-hover);
  box-shadow: var(--shadow-md);
  transform: translateY(-2px);
}
.media-card.is-synced {
  border-color: rgba(52, 211, 153, 0.2);
}
.media-card.is-synced:hover {
  border-color: rgba(52, 211, 153, 0.36);
}
.media-card.is-checked {
  border-color: var(--accent-primary) !important;
  box-shadow: var(--specular-top), 0 0 0 1px var(--accent-primary-border), 0 12px 28px -10px rgba(0, 0, 0, 0.65) !important;
}
.media-card.is-locked {
  opacity: 0.56;
}

/* ==================== 左侧海报画框 ==================== */
.poster-frame {
  position: relative;
  height: 100%;
  width: 152px;
  flex-shrink: 0;
  overflow: hidden;
  background: var(--bg-subtle);
  border-right: 1px solid var(--border-subtle);
}

.poster-img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
}
.poster-img :deep(img) {
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center;
  display: block;
  transition: transform 0.38s cubic-bezier(0.25, 0.8, 0.25, 1);
}
.media-card:hover .poster-img :deep(img) {
  transform: scale(1.035);
}
.poster-img :deep(.el-image__placeholder),
.poster-img :deep(.el-image__error) {
  position: absolute;
  inset: 0;
}

.poster-edge-fade {
  pointer-events: none;
  position: absolute;
  inset: 0;
  background: linear-gradient(to left, rgba(19, 22, 29, 0.42) 0%, rgba(19, 22, 29, 0) 28%);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06);
}

.poster-skeleton {
  width: 100%;
  height: 100%;
  background: linear-gradient(90deg, var(--bg-subtle) 25%, var(--bg-elevated) 50%, var(--bg-subtle) 75%);
  background-size: 200% 100%;
  animation: shimmer 1.8s infinite;
}
@keyframes shimmer {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}

.poster-placeholder {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--text-faint);
}

/* ==================== 右侧信息区 ==================== */
.card-body {
  position: relative;
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  overflow: hidden;
  padding: 12px 13px;
}

.card-head {
  display: flex;
  width: 100%;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.card-head-left {
  display: flex;
  min-width: 0;
  align-items: flex-start;
  gap: 8px;
}

.card-check-wrap {
  flex-shrink: 0;
  padding-top: 2px;
}

.card-title-block {
  min-width: 0;
}

.card-title {
  margin: 0;
  font-size: 14.5px;
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: -0.015em;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.card-meta {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 3px;
  font-size: 11.5px;
  color: var(--text-tertiary);
  overflow: hidden;
}

.meta-sep {
  color: var(--text-faint);
}

/* ==================== 克制语义状态胶囊 ==================== */
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  font-size: 11px;
  font-weight: 500;
  line-height: 1.45;
  white-space: nowrap;
  flex-shrink: 0;
}
.status-pill::before {
  content: '';
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
}
.pill-synced {
  color: #6EE7B7;
  background: var(--accent-green-soft);
  border: 1px solid var(--accent-green-border);
}
.pill-pending {
  color: #FCD34D;
  background: var(--accent-yellow-soft);
  border: 1px solid var(--accent-yellow-border);
}
.pill-locked {
  color: var(--text-secondary);
  background: rgba(255, 255, 255, 0.04);
  border: 1px solid var(--border-default);
}
.pill-syncing {
  color: #93B4FF;
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
  animation: pulse-opacity 1.6s ease-in-out infinite;
}
.pill-failed {
  color: #FCA5A5;
  background: var(--accent-red-soft);
  border: 1px solid var(--accent-red-border);
}
@keyframes pulse-opacity {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.65; }
}

/* ==================== 黑曜石 Checkbox ==================== */
.cinema-checkbox :deep(.el-checkbox__inner) {
  width: 15px;
  height: 15px;
  background: var(--bg-elevated);
  border: 1px solid var(--border-hover);
  border-radius: 4px;
  transition: background-color 0.16s ease, border-color 0.16s ease;
}
.cinema-checkbox :deep(.el-checkbox__inner:hover) {
  border-color: var(--accent-primary);
}
.cinema-checkbox :deep(.el-checkbox__input.is-checked .el-checkbox__inner),
.cinema-checkbox :deep(.el-checkbox__input.is-indeterminate .el-checkbox__inner) {
  background: var(--accent-primary);
  border-color: var(--accent-primary);
}
.card-check :deep(.el-checkbox__label) { display: none; }
.select-all-check :deep(.el-checkbox__label) {
  color: var(--text-secondary);
  font-size: 12.5px;
}

/* ==================== 演职员双列滚动区 ==================== */
.actor-scroll {
  margin-top: 9px;
  display: grid;
  flex: 1;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  align-content: start;
  column-gap: 8px;
  row-gap: 5px;
  overflow-y: auto;
  padding-right: 4px;
  scrollbar-width: thin;
  scrollbar-color: rgba(255, 255, 255, 0.14) transparent;
}
.actor-scroll::-webkit-scrollbar { width: 4px; }
.actor-scroll::-webkit-scrollbar-track { background: transparent; }
.actor-scroll::-webkit-scrollbar-thumb {
  background: rgba(255, 255, 255, 0.14);
  border-radius: 999px;
}
.actor-scroll::-webkit-scrollbar-thumb:hover {
  background: rgba(255, 255, 255, 0.26);
}

.actor-full-span {
  grid-column: span 2 / span 2;
}

.actor-row {
  display: flex;
  width: 100%;
  min-width: 0;
  align-items: center;
}

.actor-name {
  max-width: 56%;
  flex-shrink: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 500;
  color: var(--text-primary);
}

.actor-sep {
  margin: 0 4px;
  flex-shrink: 0;
  font-size: 10px;
  color: var(--text-faint);
}

.actor-role {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--text-secondary);
}

.actor-syncing {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--text-secondary);
  padding: 4px 0;
}

.actor-empty {
  font-size: 11.5px;
  color: var(--text-tertiary);
  padding: 2px 0;
}

.sync-tag {
  display: inline-flex;
  align-items: center;
  justify-self: start;
  margin-top: 4px;
  font-size: 10.5px;
  padding: 2px 7px;
  border-radius: var(--radius-xs);
  color: #6EE7B7;
  background: var(--accent-green-soft);
  border: 1px solid var(--accent-green-border);
}

/* ==================== 卡片底部操作栏 ==================== */
.card-footer {
  margin-top: auto;
  display: flex;
  width: 100%;
  align-items: center;
  gap: 8px;
  border-top: 1px solid var(--border-subtle);
  padding-top: 8px;
}

.card-action {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  background: transparent;
  border: 1px solid transparent;
  cursor: pointer;
  padding: 3px 7px;
  border-radius: var(--radius-xs);
  font-size: 11.5px;
  color: var(--text-secondary);
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}
.card-action:hover {
  background: var(--accent-primary-soft);
  border-color: var(--accent-primary-border);
  color: #93B4FF;
}

/* ==================== 加载 & 空状态 ==================== */
.loading-overlay,
.empty-state {
  grid-column: 1 / -1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 72px 20px;
  gap: 8px;
  color: var(--text-secondary);
}
.loading-overlay .el-icon { color: var(--accent-primary); }
.empty-state .el-icon { color: var(--text-faint); }
.empty-state p {
  font-size: 15px;
  font-weight: 600;
  margin: 8px 0 2px;
  color: var(--text-primary);
}
.empty-state span {
  font-size: 12.5px;
  color: var(--text-tertiary);
}

/* ==================== 分页 ==================== */
.pagination-bar {
  display: flex;
  justify-content: center;
  margin-top: 6px;
  padding: 0 24px 8px;
}

/* ==================== 分集透视抽屉 ==================== */
.details-container { padding: 0 2px; }
.details-series-info {
  margin-bottom: 18px;
  padding: 14px 16px;
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
}
.details-series-title {
  font-size: 17px;
  font-weight: 600;
  letter-spacing: -0.015em;
  color: var(--text-primary);
  margin: 0 0 8px;
}
.details-series-overview {
  font-size: 13px;
  color: var(--text-secondary);
  line-height: 1.65;
  margin: 0 0 12px;
}
.details-series-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.details-section { margin-bottom: 20px; }
.details-section-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-primary);
  margin: 0 0 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border-subtle);
}

.actor-avatar-list { display: flex; flex-wrap: wrap; gap: 12px; }
.actor-avatar-item { display: flex; flex-direction: column; align-items: center; width: 72px; }
.actor-avatar-name {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-primary);
  margin-top: 6px;
  text-align: center;
  max-width: 72px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.actor-avatar-role {
  font-size: 10.5px;
  color: var(--text-tertiary);
  margin-top: 1px;
  text-align: center;
  max-width: 72px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 演员头像原生 img（支持 referrerpolicy 防盗链） */
.actor-avatar-box {
  border-radius: 50%;
  overflow: hidden;
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.actor-avatar-img { width: 100%; height: 100%; object-fit: cover; display: block; }
.actor-avatar-txt { color: var(--text-secondary); font-weight: 600; line-height: 1; user-select: none; }

.ep-content { padding: 8px 0; }
.ep-overview {
  font-size: 13px;
  color: var(--text-secondary);
  line-height: 1.65;
  margin-bottom: 12px;
}
.ep-actors {
  padding-top: 10px;
  border-top: 1px solid var(--border-subtle);
}
.ep-no-actors { font-size: 12px; color: var(--text-tertiary); padding: 6px 0; }
.ep-title-label { font-size: 13.5px; font-weight: 500; color: var(--text-primary); }
.details-empty { text-align: center; padding: 40px 0; font-size: 13px; color: var(--text-tertiary); }

/* 抽屉 / 折叠面板黑曜石覆盖 */
:deep(.el-drawer) {
  background: var(--bg-surface) !important;
  border-left: 1px solid var(--border-default);
  max-width: min(600px, 90vw);
}
:deep(.el-dialog) {
  max-width: 90vw;
}

.details-drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding-top: max(32px, calc(env(safe-area-inset-top, 0px) + 16px));
  padding-bottom: 14px;
  border-bottom: 1px solid var(--border-subtle);
}
.details-drawer-title {
  font-size: 15.5px;
  font-weight: 600;
  letter-spacing: -0.015em;
  color: var(--text-primary);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.details-drawer-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 32px;
  height: 32px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  cursor: pointer;
  color: var(--text-secondary);
  background: var(--bg-elevated);
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease, transform 0.12s ease;
  -webkit-tap-highlight-color: transparent;
}
.details-drawer-close:hover {
  background: var(--bg-active);
  border-color: var(--border-hover);
  color: var(--text-primary);
}
.details-drawer-close:active {
  transform: scale(0.94);
}

:deep(.el-collapse) {
  border-top: none;
  border-bottom: none;
}
:deep(.el-collapse-item) {
  margin-bottom: 6px;
}
:deep(.el-collapse-item__header) {
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  color: var(--text-primary);
  padding: 0 12px;
  height: 42px;
  border-radius: var(--radius-sm);
  transition: border-color 0.16s ease, background-color 0.16s ease;
}
:deep(.el-collapse-item__header:hover) {
  border-color: var(--border-hover);
}
:deep(.el-collapse-item__wrap) {
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  border-top: none;
  border-radius: 0 0 var(--radius-sm) var(--radius-sm);
}
:deep(.el-collapse-item__content) {
  color: var(--text-secondary);
  padding: 12px;
}

/* ==================== 进度对话框 ==================== */
.enrich-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 4px 0;
}
.enrich-target-name {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  font-size: 13.5px;
  color: var(--text-secondary);
}
.enrich-target-name .el-icon { color: var(--accent-primary); }
.enrich-target-name strong { color: var(--text-primary); font-weight: 600; }
.enrich-message {
  font-size: 13px;
  color: var(--text-secondary);
  line-height: 1.5;
  min-height: 20px;
}

/* ==================== 响应式适配 ==================== */
@media (max-width: 1024px) {
  .hdr-search { width: 160px; }
  .hdr-select { width: 136px; }
}

@media (max-width: 768px) {
  .studio-batch-bar {
    padding: 8px 14px;
  }
  .studio-banner-wrap {
    padding: 12px 14px 0;
  }
  .studio-content {
    padding: 14px;
  }
  .pagination-bar {
    padding: 0 14px 8px;
  }
  .hdr-select,
  .hdr-search {
    width: calc(50% - 4px);
    min-width: 130px;
  }
  .studio-filters {
    width: 100%;
  }
}

@media (max-width: 480px) {
  .media-card {
    height: 224px;
  }
  .poster-frame {
    width: 120px;
  }
}
</style>
