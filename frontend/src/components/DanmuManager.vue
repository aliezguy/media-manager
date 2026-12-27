<script setup lang="ts">
import { ref, reactive, computed, onMounted, onUnmounted } from 'vue'
import AutomationPanel from './AutomationPanel.vue'
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  MessageSquare, Search, RefreshCw, Trash2, ChevronUp, ChevronDown,
  ListOrdered, Download, CircleAlert, X,
} from 'lucide-vue-next'

const API_URL = ''

const activeTab = ref('library')
const automationTabs = {auto: '自动追更', group: '匹配管理', episode: '下载记录'}

// ============================================================================
// 类型
// ============================================================================
interface DanmuSource {
  source_id: number
  provider_name?: string
  is_favorited?: boolean
  is_finished?: boolean
  episode_count?: number
}

interface DanmuEpisode {
  episode_id: number | string
  provider?: string
  title?: string
  episode_index?: number
  comment_count?: number
  url?: string
}

interface DanmuAnime {
  anime_id: number
  danmu_title: string
  type?: string
  season?: number
  year?: number | null
  episode_count?: number
  source_count?: number
  sources: DanmuSource[]
  group_name?: string | null
  tmdb_id?: number | string | null
  // 备选名字/原名（仅详情接口返回）
  alias_cn1?: string | null
  alias_cn2?: string | null
  alias_cn3?: string | null
  name_en?: string | null
  name_jp?: string | null
  name_romaji?: string | null
}

interface SearchResultItem {
  result_index: number
  provider?: string
  mediaId?: string
  title: string
  type?: string
  season?: number
  year?: number
  episodeCount?: number
  url?: string
}

interface EditableEpisode {
  provider: string
  episodeId: string
  title: string
  episodeIndex: number
  url?: string
  checked: boolean
}

interface DanmuTask {
  task_id: string
  title: string
  status: string           // 上游中文枚举：等待/运行中/已完成/失败
  progress?: number | null
  description?: string
  created_at?: string
  is_system_task?: boolean
}

// ============================================================================
// 服务状态（未配置横幅 + 配置入口）
// ============================================================================
const configured = ref(false)
const baseUrl = ref('')
const statusLoading = ref(true)

// ============================================================================
// Tab1 弹幕库
// ============================================================================
const libraryLoading = ref(false)
const libraryItems = ref<DanmuAnime[]>([])
const filterKeyword = ref('')

const filteredItems = computed(() => {
  let list = libraryItems.value
  const kw = filterKeyword.value.trim().toLowerCase()
  if (kw) {
    list = list.filter(i => (i.danmu_title || '').toLowerCase().includes(kw))
  }
  return list
})

const loadLibrary = async (silent = false) => {
  if (!silent) libraryLoading.value = true
  try {
    const res = await axios.get(`${API_URL}/api/danmu/library`)
    libraryItems.value = res.data.items || []
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '加载弹幕库失败')
  } finally {
    libraryLoading.value = false
  }
}

// ---- 详情抽屉（anime → source → episode 三级） ----
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref<DanmuAnime | null>(null)
const detailSources = ref<DanmuSource[]>([])
const sourcesLoading = ref(false)
// 分集懒加载 memoize（按 source_id 缓存）
const episodesBySource = reactive<Record<number, DanmuEpisode[]>>({})
const episodesLoading = reactive<Record<number, boolean>>({})

const openDetail = async (row: DanmuAnime) => {
  detailVisible.value = true
  detailLoading.value = true
  detail.value = row
  detailSources.value = []
  try {
    const res = await axios.get(`${API_URL}/api/danmu/library/anime/${row.anime_id}`)
    detail.value = { ...row, ...res.data }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '加载详情失败')
  } finally {
    detailLoading.value = false
  }
  loadSources(row.anime_id)
}

const loadSources = async (animeId: number) => {
  sourcesLoading.value = true
  try {
    const res = await axios.get(`${API_URL}/api/danmu/library/anime/${animeId}/sources`)
    detailSources.value = res.data || []
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '加载数据源失败')
  } finally {
    sourcesLoading.value = false
  }
}

const toggleSourceEpisodes = async (src: DanmuSource) => {
  if (episodesBySource[src.source_id]) return  // 已加载过 → 折叠
  episodesLoading[src.source_id] = true
  try {
    const res = await axios.get(`${API_URL}/api/danmu/library/source/${src.source_id}/episodes`)
    episodesBySource[src.source_id] = res.data || []
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '加载分集失败')
  } finally {
    episodesLoading[src.source_id] = false
  }
}

const confirmDelete = async (msg: string, action: () => Promise<void>) => {
  try {
    await ElMessageBox.confirm(msg, '确认删除', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
      confirmButtonClass: 'el-button--danger',
    })
    await action()
  } catch (e) { /* 取消 */ }
}

const deleteAnime = async (row: DanmuAnime) => {
  await confirmDelete(`确认删除「${row.danmu_title}」及其全部弹幕？此操作不可恢复。`, async () => {
    try {
      await axios.delete(`${API_URL}/api/danmu/library/anime/${row.anime_id}`)
      ElMessage.success('删除任务已提交，稍后刷新生效')
      setTimeout(() => loadLibrary(true), 3000)
      if (detailVisible.value && detail.value?.anime_id === row.anime_id) {
        detailVisible.value = false
      }
    } catch (e: any) {
      ElMessage.error(e?.response?.data?.detail || '删除失败')
    }
  })
}

const deleteSource = async (src: DanmuSource) => {
  await confirmDelete(`确认删除数据源「${src.provider_name}」及其全部弹幕？`, async () => {
    try {
      await axios.delete(`${API_URL}/api/danmu/library/source/${src.source_id}`)
      ElMessage.success('删除任务已提交')
      delete episodesBySource[src.source_id]
      await loadSources(detail.value!.anime_id)
      setTimeout(() => loadLibrary(true), 3000)
    } catch (e: any) {
      ElMessage.error(e?.response?.data?.detail || '删除失败')
    }
  })
}

const deleteEpisode = async (ep: DanmuEpisode, src: DanmuSource) => {
  await confirmDelete(`确认删除第 ${ep.episode_index} 集弹幕「${ep.title || ''}」？`, async () => {
    try {
      await axios.delete(`${API_URL}/api/danmu/library/episode/${ep.episode_id}`)
      ElMessage.success('删除任务已提交')
      delete episodesBySource[src.source_id]
      setTimeout(() => loadLibrary(true), 3000)
    } catch (e: any) {
      ElMessage.error(e?.response?.data?.detail || '删除失败')
    }
  })
}

// ============================================================================
// Tab2 搜索导入
// ============================================================================
const searchKeyword = ref('')
const searchSeason = ref<number | undefined>(undefined)
const searching = ref(false)
const searchResults = ref<SearchResultItem[]>([])
const searchId = ref('')
const searchExpireAt = ref(0)
const SEARCH_TTL_MS = 8 * 60 * 1000  // 上游缓存 10min，留 2min 余量
// 轻量 1s ticker：驱动倒计时实时刷新（computed 需响应式依赖才重算）
const nowTick = ref(Date.now())
let _tickTimer: ReturnType<typeof setInterval> | null = null

const searchExpireText = computed(() => {
  if (!searchExpireAt.value) return ''
  const remain = Math.max(0, searchExpireAt.value - nowTick.value)
  const m = Math.floor(remain / 60000)
  const s = Math.floor((remain % 60000) / 1000)
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
})
const searchExpired = computed(() => searchExpireAt.value > 0 && nowTick.value > searchExpireAt.value)

const doSearch = async () => {
  if (!searchKeyword.value.trim()) {
    ElMessage.warning('请输入关键词')
    return
  }
  searching.value = true
  searchResults.value = []
  try {
    const res = await axios.post(`${API_URL}/api/danmu/search`, {
      keyword: searchKeyword.value.trim(),
      season: searchSeason.value,
    })
    searchId.value = res.data.searchId || ''
    searchResults.value = res.data.results || []
    searchExpireAt.value = Date.now() + SEARCH_TTL_MS
    if (!searchResults.value.length) ElMessage.info('没有搜索到结果')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '搜索失败')
  } finally {
    searching.value = false
  }
}

// ---- 编辑分集对话框 ----
const editVisible = ref(false)
const editLoading = ref(false)
const editResult = ref<SearchResultItem | null>(null)
const editEpisodes = ref<EditableEpisode[]>([])
const editCheckedCount = computed(() => editEpisodes.value.filter(e => e.checked).length)

const openEdit = async (result: SearchResultItem) => {
  if (searchExpired.value || !searchId.value) {
    ElMessage.warning('搜索结果已过期（10 分钟），请重新搜索')
    return
  }
  editResult.value = result
  editEpisodes.value = []
  editVisible.value = true
  editLoading.value = true
  try {
    const res = await axios.get(`${API_URL}/api/danmu/search/episodes`, {
      params: { searchId: searchId.value, result_index: result.result_index },
    })
    editEpisodes.value = (res.data || []).map((e: DanmuEpisode) => ({
      provider: e.provider || '',
      episodeId: String(e.episode_id),
      title: e.title || '',
      episodeIndex: e.episode_index ?? 0,
      url: e.url,
      checked: true,
    }))
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '加载分集列表失败')
  } finally {
    editLoading.value = false
  }
}

const toggleAll = () => {
  const all = editCheckedCount.value === editEpisodes.value.length
  editEpisodes.value.forEach(e => { e.checked = !all })
}

const moveUp = (i: number) => {
  if (i <= 0) return
  const arr = editEpisodes.value
  ;[arr[i - 1], arr[i]] = [arr[i], arr[i - 1]]
}
const moveDown = (i: number) => {
  const arr = editEpisodes.value
  if (i >= arr.length - 1) return
  ;[arr[i], arr[i + 1]] = [arr[i + 1], arr[i]]
}

// 勾选的行按当前数组顺序重排 1..N（仅对勾选行重编，未勾选不动）
const autoRenumber = () => {
  let n = 1
  editEpisodes.value.forEach(e => { if (e.checked) e.episodeIndex = n++ })
  ElMessage.success(`已重排 ${n - 1} 集序号`)
}

// ---- 导入 + 任务列表面板（显示所有任务，活动任务置顶轮询刷新） ----
const importing = ref(false)
const myTaskId = ref('')               // 本次导入的任务，用于完成/失败检测
const taskList = ref<DanmuTask[]>([])
const tasksLoading = ref(false)
const TASK_POLL_MS = 2000
let _taskPollTimer: ReturnType<typeof setInterval> | null = null

const stopTaskPoll = () => {
  if (_taskPollTimer) { clearInterval(_taskPollTimer); _taskPollTimer = null }
}

// 上游 status 为中文枚举，按关键词映射（覆盖 等待/排队/运行/完成/失败 等变体）
const statusMeta = (status?: string): { label: string; type: 'primary' | 'success' | 'warning' | 'danger' | 'info' } => {
  const s = (status || '').toLowerCase()
  if (s.includes('运行') || s.includes('进行') || s === 'in_progress' || s === 'running' || s === 'processing')
    return { label: '进行中', type: 'primary' }
  if (s.includes('完成') || s === 'completed' || s === 'done' || s === 'success')
    return { label: '已完成', type: 'success' }
  if (s.includes('失败') || s.includes('错误') || s === 'error' || s === 'failed')
    return { label: '失败', type: 'danger' }
  if (s.includes('等待') || s.includes('排队') || s.includes('暂停') || s === 'pending' || s === 'queued' || s === 'waiting' || s === 'paused')
    return { label: '等待', type: 'warning' }
  return { label: status || '—', type: 'info' }
}

const isRunning = (t: DanmuTask) => statusMeta(t.status).label === '进行中'
const isWaiting = (t: DanmuTask) => statusMeta(t.status).label === '等待'
const isActive = (t: DanmuTask) => isRunning(t) || isWaiting(t)
const activeTaskCount = computed(() => taskList.value.filter(isActive).length)

// 活动任务置顶（进行中 > 等待），同层按创建时间倒序
const sortTasks = (list: DanmuTask[]) => {
  const rank = (t: DanmuTask) => (isRunning(t) ? 0 : isWaiting(t) ? 1 : 2)
  return [...list].sort((a, b) => {
    const r = rank(a) - rank(b)
    if (r !== 0) return r
    return String(b.created_at || '').localeCompare(String(a.created_at || ''))
  })
}

const loadTasks = async (silent = false) => {
  if (!silent) tasksLoading.value = true
  try {
    const res = await axios.get(`${API_URL}/api/danmu/tasks`, { params: { status: 'all' } })
    taskList.value = sortTasks(res.data || [])
  } catch {
    // ★ 静默失败：面板保留旧数据，下轮继续
  } finally {
    tasksLoading.value = false
  }
}

// 轮询任务列表：有活动任务时每 2s 刷新；本次导入任务到终态则提示 + 刷新弹幕库
const startTaskPolling = () => {
  stopTaskPoll()
  loadTasks(true)
  _taskPollTimer = setInterval(async () => {
    await loadTasks(true)
    if (myTaskId.value) {
      const mine = taskList.value.find(t => t.task_id === myTaskId.value)
      if (mine) {
        const m = statusMeta(mine.status)
        if (m.label === '已完成') {
          myTaskId.value = ''
          stopTaskPoll()
          ElMessage.success('导入完成，弹幕库已更新')
          loadLibrary(true)
          return
        }
        if (m.label === '失败') {
          myTaskId.value = ''
          stopTaskPoll()
          ElMessage.error(`导入失败: ${mine.description || '未知错误'}`)
          return
        }
      }
    }
    if (!taskList.value.some(isActive)) stopTaskPoll()
  }, TASK_POLL_MS)
}

const submitImport = async () => {
  if (!editResult.value) return
  if (!editCheckedCount.value) {
    ElMessage.warning('至少勾选一集')
    return
  }
  if (searchExpired.value || !searchId.value) {
    ElMessage.warning('搜索结果已过期，请重新搜索后再导入')
    return
  }
  const episodes = editEpisodes.value
    .filter(e => e.checked)
    .map(e => ({
      provider: e.provider,
      episodeId: e.episodeId,
      title: e.title,
      episodeIndex: e.episodeIndex,
      ...(e.url ? { url: e.url } : {}),
    }))
  importing.value = true
  try {
    const res = await axios.post(`${API_URL}/api/danmu/import/edited`, {
      searchId: searchId.value,
      result_index: editResult.value.result_index,
      title: editResult.value.title,
      episodes,
    })
    editVisible.value = false
    myTaskId.value = res.data.taskId
    startTaskPolling()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '导入失败')
  } finally {
    importing.value = false
  }
}

// ============================================================================
// 工具
// ============================================================================
const typeLabel = (t?: string) => {
  if (t === 'tv_series') return '剧集'
  if (t === 'movie') return '电影'
  return t || '—'
}

// 备选名字（名字1/2/3）与原名（英文/日文/罗马音），仅详情有值
const cnAliases = computed(() => [detail.value?.alias_cn1, detail.value?.alias_cn2, detail.value?.alias_cn3].filter((v): v is string => !!v))
const origNames = computed(() => [detail.value?.name_en, detail.value?.name_jp, detail.value?.name_romaji].filter((v): v is string => !!v))

// ============================================================================
// 生命周期
// ============================================================================
onMounted(async () => {
  try {
    const res = await axios.get(`${API_URL}/api/danmu/status`)
    configured.value = !!res.data?.configured
    baseUrl.value = res.data?.base_url || ''
  } catch (e) {
    configured.value = false
  } finally {
    statusLoading.value = false
  }
  if (configured.value) loadLibrary()
  if (configured.value) loadTasks(true)
  // 倒计时 ticker
  _tickTimer = setInterval(() => { nowTick.value = Date.now() }, 1000)
})

onUnmounted(() => {
  stopTaskPoll()
  if (_tickTimer) { clearInterval(_tickTimer); _tickTimer = null }
})
</script>

<template>
  <div class="danmu-root">
    <!-- ==================== 吸顶页头 ==================== -->
    <header class="cinema-header">
      <div class="cinema-header-title-group">
        <div class="cinema-header-title-row">
          <h1 class="cinema-title">媒体弹幕管理</h1>
          <span v-if="configured" class="cinema-pill cinema-nums">
            弹幕库 {{ libraryItems.length }}
          </span>
          <span v-if="activeTaskCount > 0" class="cinema-pill cinema-pill--primary cinema-nums">
            {{ activeTaskCount }} 个任务进行中
          </span>
        </div>
        <p class="cinema-subtitle">搜索 → 过滤分集 → 重整序号 → 导入弹幕库 · 按本项目媒体信息汉化展示</p>
      </div>
      <div class="cinema-header-actions">
        <button
          type="button"
          class="cinema-btn cinema-btn--primary"
          :disabled="!configured"
          @click="loadLibrary()"
        >
          <RefreshCw :size="15" :class="{ 'animate-spin': libraryLoading }" />
          <span>刷新</span>
        </button>
      </div>
    </header>

    <div class="danmu-content">
      <!-- ==================== 未配置横幅 ==================== -->
      <div v-if="!configured" class="warn-banner">
        <CircleAlert :size="17" class="warn-icon" />
        <span class="warn-text">尚未配置弹幕服务。请到「基础配置 → 弹幕服务」填写服务地址与 API 密钥。</span>
        <span v-if="baseUrl" class="warn-url cinema-mono">{{ baseUrl }}</span>
      </div>


      <div class="tabs-bar">
        <div class="tabs-wrap" role="tablist">
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'library'"
            class="tab-btn"
            :class="{ active: activeTab === 'library' }"
            @click="activeTab = 'library'"
          >
            <MessageSquare :size="15" />
            <span>弹幕库</span>
            <span v-if="libraryItems.length" class="tab-count cinema-nums">{{ libraryItems.length }}</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'import'"
            class="tab-btn"
            :class="{ active: activeTab === 'import' }"
            @click="activeTab = 'import'"
          >
            <Download :size="15" />
            <span>搜索导入</span>
            <span v-if="activeTaskCount > 0" class="tab-count tab-count--accent cinema-nums">{{ activeTaskCount }}</span>
          </button>
          <button v-for="(label, key) in automationTabs" :key="key" class="tab-btn"
            role="tab" :aria-selected="activeTab === key" :class="{active: activeTab === key}"
            @click="activeTab = key">{{ label }}</button>
        </div>
      </div>

      <!-- ================================================================
           Tab1 弹幕库
      ================================================================= -->
      <template v-if="activeTab === 'library'">
        <!-- 过滤条 -->
        <div class="cinema-toolbar filter-toolbar">
          <div class="filter-item grow">
            <span class="filter-label">关键词</span>
            <el-input
              v-model="filterKeyword"
              placeholder="按标题搜索弹幕库"
              clearable
            />
          </div>
          <span class="cinema-pill cinema-nums filter-count">
            {{ filteredItems.length }} / {{ libraryItems.length }}
          </span>
        </div>

        <!-- 主表 -->
        <div class="cinema-panel table-panel">
          <el-table
            v-loading="libraryLoading"
            :data="filteredItems"
            row-key="anime_id"
            class="danmu-table cinema-nums"
            empty-text="弹幕库暂无数据"
          >
            <el-table-column prop="danmu_title" label="标题" min-width="260" show-overflow-tooltip>
              <template #default="{ row }">
                <span class="title-cell">{{ row.danmu_title }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="year" label="年份" width="84">
              <template #default="{ row }">
                <span class="num-cell">{{ row.year ?? '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="类型" width="96">
              <template #default="{ row }">
                <span class="cinema-pill">{{ typeLabel(row.type) }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="episode_count" label="集数" width="76">
              <template #default="{ row }">
                <span class="num-cell">{{ row.episode_count ?? '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="source_count" label="源" width="66">
              <template #default="{ row }">
                <span class="num-cell">{{ row.source_count ?? '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="136" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="openDetail(row)">详情</el-button>
                <el-button link type="danger" size="small" @click="deleteAnime(row)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </template>

      <!-- ================================================================
           Tab2 搜索导入
      ================================================================= -->
      <AutomationPanel v-else-if="activeTab !== 'import'" :view="activeTab" />
      <template v-else>
        <!-- 导入任务列表面板（显示所有任务，活动任务置顶，轮询刷新） -->
        <div class="cinema-panel task-panel">
          <div class="panel-head">
            <div class="panel-head-left">
              <ListOrdered :size="16" class="panel-icon" />
              <h2 class="panel-title">导入任务</h2>
              <span
                class="cinema-pill cinema-nums"
                :class="{ 'cinema-pill--primary': activeTaskCount > 0 }"
              >
                {{ activeTaskCount }} 个进行中
              </span>
            </div>
            <button
              type="button"
              class="cinema-btn cinema-btn--sm"
              :disabled="tasksLoading"
              @click="loadTasks()"
            >
              <RefreshCw :size="14" :class="{ 'animate-spin': tasksLoading }" />
              <span>刷新</span>
            </button>
          </div>
          <div class="table-wrap">
            <el-table
              v-loading="tasksLoading"
              :data="taskList"
              row-key="task_id"
              class="danmu-table cinema-nums"
              max-height="300"
              empty-text="暂无任务"
            >
              <el-table-column prop="title" label="标题" min-width="240" show-overflow-tooltip>
                <template #default="{ row }">
                  <span class="title-cell">{{ row.title }}</span>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="94">
                <template #default="{ row }">
                  <el-tag :type="statusMeta(row.status).type" size="small">
                    {{ statusMeta(row.status).label }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="进度" width="148">
                <template #default="{ row }">
                  <el-progress
                    v-if="isRunning(row)"
                    :percentage="row.progress ?? 0"
                    :stroke-width="6"
                    color="#5E8BFF"
                  />
                  <span v-else-if="isWaiting(row)" class="status-waiting">等待中…</span>
                  <span v-else-if="row.progress != null" class="num-cell">{{ row.progress }}%</span>
                  <span v-else class="text-faint">—</span>
                </template>
              </el-table-column>
              <el-table-column prop="description" label="描述" min-width="220" show-overflow-tooltip />
              <el-table-column label="时间" width="156">
                <template #default="{ row }">
                  <span class="cinema-mono time-cell">{{ row.created_at || '—' }}</span>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </div>

        <!-- 搜索条 -->
        <div class="cinema-panel search-panel">
          <div class="search-row">
            <el-input
              v-model="searchKeyword"
              placeholder="输入关键词，如：天才厨人"
              class="search-input"
              @keyup.enter="doSearch"
            />
            <div class="season-input">
              <el-input-number
                v-model="searchSeason"
                :min="1"
                :max="30"
                placeholder="季"
                controls-position="right"
                class="w-full cinema-nums"
              />
            </div>
            <button
              type="button"
              class="cinema-btn cinema-btn--primary search-submit"
              :disabled="searching"
              @click="doSearch"
            >
              <Search :size="15" :class="{ 'animate-spin': searching }" />
              <span>{{ searching ? '搜索中…' : '搜索' }}</span>
            </button>
          </div>
          <div v-if="searchId" class="search-hint cinema-nums">
            <span :class="searchExpired ? 'hint-danger' : 'hint-muted'">
              searchId 有效期 {{ searchExpireText }}
            </span>
            <span v-if="searchExpired" class="hint-danger hint-extra">已过期，请重新搜索</span>
          </div>
        </div>

        <!-- 搜索结果 -->
        <div class="cinema-panel table-panel">
          <div class="panel-head">
            <div class="panel-head-left">
              <h2 class="panel-title">搜索结果</h2>
              <span v-if="searchResults.length" class="cinema-pill cinema-nums">
                {{ searchResults.length }} 个数据源
              </span>
            </div>
          </div>
          <el-table
            v-loading="searching"
            :data="searchResults"
            row-key="result_index"
            class="danmu-table cinema-nums"
            empty-text="请先搜索"
          >
            <el-table-column label="数据源" width="124">
              <template #default="{ row }">
                <el-tag size="small" type="info">{{ row.provider }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="title" label="标题" min-width="180" show-overflow-tooltip>
              <template #default="{ row }">
                <span class="title-cell">{{ row.title }}</span>
              </template>
            </el-table-column>
            <el-table-column label="类型" width="96">
              <template #default="{ row }">
                <span class="cinema-pill">{{ typeLabel(row.type) }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="season" label="季" width="64">
              <template #default="{ row }">
                <span class="num-cell">{{ row.season ?? '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="year" label="年份" width="84">
              <template #default="{ row }">
                <span class="num-cell">{{ row.year ?? '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="episodeCount" label="集数" width="80">
              <template #default="{ row }">
                <span class="num-cell">{{ row.episodeCount ?? '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="156" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="openEdit(row)">选择并编辑分集</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </template>
    </div>

    <!-- ==================== 详情抽屉（三级） ==================== -->
    <el-drawer
      v-model="detailVisible"
      :title="detail?.danmu_title || '详情'"
      size="560px"
      :with-header="true"
      class="danmu-drawer"
    >
      <div v-loading="detailLoading" class="drawer-body">
        <!-- 作品信息卡 -->
        <div v-if="detail" class="anime-card">
          <div class="anime-card-inner">
            <h3 class="anime-title">{{ detail.danmu_title }}</h3>

            <!-- 备选名字（名字1/2/3） -->
            <div v-if="cnAliases.length" class="alias-row">
              <span class="alias-label">备选名字</span>
              <el-tag v-for="a in cnAliases" :key="a" size="small" type="info">{{ a }}</el-tag>
            </div>
            <!-- 原名（英文/日文/罗马音） -->
            <div v-if="origNames.length" class="alias-row">
              <span class="alias-label">原名</span>
              <el-tag v-for="a in origNames" :key="a" size="small" type="primary">{{ a }}</el-tag>
            </div>

            <div class="anime-meta cinema-nums">
              <span class="meta-chip">
                <span class="meta-key">类型</span>
                <span class="meta-val">{{ typeLabel(detail.type) }}</span>
              </span>
              <span class="meta-chip">
                <span class="meta-key">年份</span>
                <span class="meta-val">{{ detail.year ?? '—' }}</span>
              </span>
              <span class="meta-chip">
                <span class="meta-key">集数</span>
                <span class="meta-val">{{ detail.episode_count ?? '—' }}</span>
              </span>
              <span class="meta-chip">
                <span class="meta-key">数据源</span>
                <span class="meta-val">{{ detail.source_count ?? '—' }}</span>
              </span>
              <span v-if="detail.tmdb_id" class="meta-chip">
                <span class="meta-key">TMDB</span>
                <span class="meta-val cinema-mono">{{ detail.tmdb_id }}</span>
              </span>
            </div>
          </div>
        </div>

        <!-- 数据源列表（点击展开分集，懒加载） -->
        <div class="sources-section">
          <div class="section-head">
            <span class="section-title">数据源</span>
            <span class="cinema-pill cinema-nums">{{ detailSources.length }}</span>
          </div>
          <div v-loading="sourcesLoading" class="sources-list">
            <div v-for="src in detailSources" :key="src.source_id" class="source-card">
              <div class="source-head">
                <div class="source-meta">
                  <el-tag size="small" type="info">{{ src.provider_name }}</el-tag>
                  <span v-if="src.is_finished" class="cinema-pill cinema-pill--success">已完结</span>
                  <span v-if="episodesBySource[src.source_id]" class="source-ep-count cinema-nums">
                    {{ episodesBySource[src.source_id].length }} 集
                  </span>
                </div>
                <div class="source-actions">
                  <el-button
                    link
                    type="primary"
                    size="small"
                    @click="toggleSourceEpisodes(src)"
                  >
                    {{ episodesBySource[src.source_id] ? '折叠' : '展开分集' }}
                  </el-button>
                  <el-button link type="danger" size="small" @click="deleteSource(src)">
                    <Trash2 :size="13" class="inline-icon" />删源
                  </el-button>
                </div>
              </div>

              <!-- 分集子表 -->
              <div v-if="episodesBySource[src.source_id] || episodesLoading[src.source_id]" class="episodes-panel">
                <el-table
                  v-loading="episodesLoading[src.source_id]"
                  :data="episodesBySource[src.source_id] || []"
                  size="small"
                  max-height="320"
                  class="danmu-table cinema-nums"
                  empty-text="该源暂无分集"
                >
                  <el-table-column prop="episode_index" label="集" width="60">
                    <template #default="{ row }">
                      <span class="cinema-mono num-cell">{{ row.episode_index }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column prop="title" label="标题" min-width="160" show-overflow-tooltip />
                  <el-table-column label="弹幕" width="84">
                    <template #default="{ row }">
                      <span class="num-cell">{{ row.comment_count ?? '—' }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="" width="52" align="right">
                    <template #default="{ row }">
                      <el-button link type="danger" size="small" @click="deleteEpisode(row, src)">
                        <Trash2 :size="13" />
                      </el-button>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </div>
          </div>
        </div>
      </div>
    </el-drawer>

    <!-- ==================== 编辑分集对话框 ==================== -->
    <el-dialog
      v-model="editVisible"
      width="820px"
      :title="`编辑分集 — ${editResult?.title || ''}（${editResult?.provider || ''}）`"
      :close-on-click-modal="false"
    >
      <div class="edit-toolbar">
        <span class="edit-summary cinema-nums">
          已勾选 <strong class="accent-count">{{ editCheckedCount }}</strong> / {{ editEpisodes.length }} 集
        </span>
        <div class="edit-toolbar-actions">
          <el-checkbox :model-value="editCheckedCount === editEpisodes.length" @change="toggleAll">
            全选
          </el-checkbox>
          <button type="button" class="cinema-btn cinema-btn--sm" @click="autoRenumber">
            <ListOrdered :size="13" />
            <span>一键重排序号</span>
          </button>
        </div>
      </div>

      <div v-loading="editLoading" class="edit-table-wrap">
        <el-table
          :data="editEpisodes"
          size="small"
          row-key="episodeId"
          max-height="420"
          class="danmu-table cinema-nums"
          empty-text="加载分集列表…"
        >
          <el-table-column width="44" align="center">
            <template #default="{ row }">
              <el-checkbox v-model="row.checked" />
            </template>
          </el-table-column>
          <el-table-column label="排序" width="88" align="center">
            <template #default="{ $index }">
              <div class="order-controls">
                <button
                  type="button"
                  class="order-btn"
                  :disabled="$index === 0"
                  @click="moveUp($index)"
                >
                  <ChevronUp :size="13" />
                </button>
                <button
                  type="button"
                  class="order-btn"
                  :disabled="$index === editEpisodes.length - 1"
                  @click="moveDown($index)"
                >
                  <ChevronDown :size="13" />
                </button>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="集数" width="104" align="center">
            <template #default="{ row }">
              <el-input-number
                v-model="row.episodeIndex"
                :min="1"
                :max="999"
                size="small"
                controls-position="right"
                class="ep-index-input cinema-nums"
              />
            </template>
          </el-table-column>
          <el-table-column prop="title" label="标题" min-width="200" show-overflow-tooltip />
          <el-table-column label="数据源" width="96">
            <template #default="{ row }">
              <el-tag size="small" type="info">{{ row.provider }}</el-tag>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <template #footer>
        <div class="edit-footer">
          <span v-if="editVisible" class="footer-hint cinema-nums">
            导入前 {{ searchExpireText }} 内有效，过期请重新搜索
          </span>
          <div class="footer-actions">
            <button type="button" class="cinema-btn cinema-btn--sm" @click="editVisible = false">
              <X :size="14" />
              <span>取消</span>
            </button>
            <button
              type="button"
              class="cinema-btn cinema-btn--primary cinema-btn--sm cinema-nums"
              :disabled="importing || editLoading || !editCheckedCount"
              @click="submitImport"
            >
              <Download :size="14" />
              <span>{{ importing ? '提交中…' : `导入 ${editCheckedCount} 集` }}</span>
            </button>
          </div>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* ==================== 根容器 ==================== */
.danmu-root {
  min-height: 100%;
  background: var(--bg-canvas);
  color: var(--text-primary);
}

.danmu-content {
  max-width: 1200px;
  margin: 0 auto;
  padding: 20px 24px 40px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* ==================== 未配置横幅 ==================== */
.warn-banner {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 16px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--accent-yellow-border);
  background: var(--accent-yellow-soft);
  box-shadow: var(--specular-top);
  color: #FCD34D;
  font-size: 13px;
  line-height: 1.45;
}

.warn-icon {
  flex-shrink: 0;
  color: var(--accent-yellow);
}

.warn-text {
  flex: 1;
  min-width: 200px;
}

.warn-url {
  font-size: 12px;
  color: var(--text-tertiary);
}

/* ==================== 双 Tab ==================== */
.tabs-bar {
  display: flex;
  align-items: center;
}

.tabs-wrap {
  flex-wrap: wrap;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px;
  border-radius: var(--radius-md);
  background: var(--bg-surface);
  border: 1px solid var(--border-default);
  box-shadow: var(--shadow-sm);
}

.tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 34px;
  padding: 0 14px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
  font-family: inherit;
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.tab-btn:hover {
  color: var(--text-primary);
  background: rgba(255, 255, 255, 0.04);
}

.tab-btn.active {
  color: #93B4FF;
  background: var(--accent-primary-soft);
  border-color: var(--accent-primary-border);
  box-shadow: var(--specular-top);
  font-weight: 600;
}

.tab-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 18px;
  padding: 0 6px;
  border-radius: var(--radius-xs);
  background: rgba(255, 255, 255, 0.06);
  color: var(--text-tertiary);
  font-size: 11px;
  font-weight: 600;
}

.tab-btn.active .tab-count {
  background: rgba(94, 139, 255, 0.18);
  color: #93B4FF;
}

.tab-count--accent {
  background: var(--accent-primary-soft);
  color: #93B4FF;
}

/* ==================== 工具栏 / 过滤 / 搜索 ==================== */
.filter-toolbar {
  justify-content: space-between;
  padding: 12px 16px;
}

.filter-item {
  display: flex;
  align-items: center;
  gap: 10px;
}

.filter-item.grow {
  flex: 1;
  min-width: 220px;
}

.filter-label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--text-tertiary);
  white-space: nowrap;
}

.filter-count {
  flex-shrink: 0;
}

.search-panel {
  overflow: hidden;
}

.search-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 16px;
  flex-wrap: wrap;
}

.search-input {
  flex: 1;
  min-width: 220px;
}

.season-input {
  width: 112px;
  flex-shrink: 0;
}

.search-hint {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 16px 12px;
  font-size: 12px;
}

.hint-muted {
  color: var(--text-tertiary);
}

.hint-danger {
  color: var(--accent-red);
}

.hint-extra {
  font-weight: 500;
}

/* ==================== 面板与表格 ==================== */
.table-panel,
.task-panel {
  overflow: hidden;
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border-subtle);
}

.panel-head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.panel-icon {
  color: var(--accent-primary);
  flex-shrink: 0;
}

.panel-title {
  font-size: 14px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--text-primary);
}

.table-wrap {
  width: 100%;
}

.danmu-table {
  width: 100%;
  --el-table-bg-color: transparent;
  --el-table-tr-bg-color: transparent;
  --el-table-header-bg-color: var(--bg-subtle);
  --el-table-border-color: var(--border-subtle);
  --el-table-text-color: var(--text-primary);
  --el-table-header-text-color: var(--text-tertiary);
  --el-table-row-hover-bg-color: rgba(255, 255, 255, 0.035);
  background: transparent;
}

.danmu-table :deep(.el-table__inner-wrapper::before) {
  display: none;
}

.danmu-table :deep(.el-table__empty-text) {
  color: var(--text-tertiary);
  font-size: 13px;
}

.title-cell {
  color: var(--text-primary);
  font-weight: 500;
}

.num-cell {
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}

.time-cell {
  font-size: 12px;
  color: var(--text-tertiary);
}

.status-waiting {
  font-size: 12px;
  color: var(--accent-yellow);
}

.text-faint {
  color: var(--text-faint);
}

/* ==================== 按钮补充尺寸 ==================== */
.cinema-btn--sm {
  height: 30px;
  padding: 0 11px;
  font-size: 12.5px;
  border-radius: var(--radius-xs);
}

.inline-icon {
  margin-right: 3px;
}

/* ==================== 详情抽屉 ==================== */
.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.anime-card {
  padding: 16px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-sm);
}

.anime-card-inner {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.anime-title {
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: -0.015em;
  color: var(--text-primary);
}

.alias-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.alias-label {
  font-size: 12px;
  color: var(--text-tertiary);
  white-space: nowrap;
  margin-right: 2px;
}

.anime-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 4px;
}

.meta-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border-radius: var(--radius-xs);
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  font-size: 12px;
}

.meta-key {
  color: var(--text-tertiary);
}

.meta-val {
  color: var(--text-primary);
  font-weight: 500;
}

.sources-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.section-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
}

.sources-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.source-card {
  padding: 12px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-default);
  background: var(--bg-subtle);
  box-shadow: var(--specular-top);
  transition: border-color 0.16s ease;
}

.source-card:hover {
  border-color: var(--border-hover);
}

.source-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.source-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.source-ep-count {
  font-size: 12px;
  color: var(--text-tertiary);
}

.source-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.episodes-panel {
  margin-top: 12px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--bg-surface);
}

/* ==================== 编辑分集对话框 ==================== */
.edit-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.edit-summary {
  font-size: 13px;
  color: var(--text-secondary);
}

.accent-count {
  color: var(--accent-primary);
  font-weight: 600;
}

.edit-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.edit-table-wrap {
  border-radius: var(--radius-md);
  border: 1px solid var(--border-default);
  background: var(--bg-subtle);
  overflow: hidden;
}

.order-controls {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
}

.order-btn {
  width: 24px;
  height: 24px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.order-btn:hover:not(:disabled) {
  background: var(--bg-active);
  border-color: var(--border-hover);
  color: var(--text-primary);
}

.order-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.ep-index-input {
  width: 82px;
}

.edit-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.footer-hint {
  font-size: 12px;
  color: var(--text-tertiary);
}

.footer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

/* ==================== Element Plus 细节对齐 ==================== */
:deep(.el-input-number .el-input__inner) {
  font-variant-numeric: tabular-nums;
}

:deep(.el-progress__text) {
  font-variant-numeric: tabular-nums;
  font-size: 12px !important;
  color: var(--text-secondary);
}

:deep(.el-checkbox__label) {
  color: var(--text-secondary);
  font-size: 13px;
}

/* ==================== 响应式 ==================== */
@media (max-width: 768px) {
  .danmu-content {
    padding: 14px 14px 32px;
    gap: 12px;
  }

  .tabs-wrap {
    width: 100%;
  }

  .tab-btn {
    flex: 1 0 auto;
    justify-content: center;
  }

  .filter-toolbar {
    padding: 10px 12px;
  }

  .search-row {
    padding: 12px;
  }

  .search-input {
    flex-basis: 100%;
  }

  .season-input {
    flex: 1;
    width: auto;
  }

  .search-submit {
    flex: 1;
  }

  .panel-head {
    padding: 12px;
  }

  .edit-footer {
    flex-direction: column;
    align-items: stretch;
  }

  .footer-actions {
    width: 100%;
    margin-left: 0;
  }

  .footer-actions .cinema-btn {
    flex: 1;
  }

  :deep(.el-drawer) {
    width: 100% !important;
  }
}

@media (prefers-reduced-motion: reduce) {
  .tab-btn,
  .source-card,
  .order-btn {
    transition: none !important;
  }
}
</style>
