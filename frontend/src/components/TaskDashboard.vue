<script setup lang="ts">
import OrganizeCenter from "./OrganizeCenter.vue"
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import type { Component } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  DataAnalysis, Clock, CircleCheck, CircleClose,
  RefreshLeft, View, Loading, WarningFilled, InfoFilled,
  Document, Delete, Close, ArrowDown, ArrowUp
} from '@element-plus/icons-vue'

// ==================== 类型定义 ====================
interface TaskStats {
  total: number
  completed: number
  failed: number
  waiting: number
  init: number
}

interface TaskItem {
  id: number
  tmdb_id: number
  title: string
  task_type: string
  status: string
  retry_count: number
  error_message: string | null
  created_at: string | null
  updated_at: string | null
}

interface TaskLog {
  id: number
  task_id: number
  tmdb_id: number
  title: string
  action_type: string
  target_name: string
  target_path: string | null
  reason: string | null
  detail: Record<string, unknown> | null
  created_at: string | null
}

interface SeasonInfo {
  season: number
  organized_dir_name: string
  organized_path: string
  organized_file_count: number
  expected_file_count: number
  media_path: string
  media_file_count: number
}

interface TimelineConfig {
  color: string
  label: string
}

interface ApiError {
  response?: {
    data?: {
      detail?: string
    }
  }
  message?: string
}

// ==================== API 层 ====================
const API_URL = ''

const fetchStats = async () => {
  const res = await axios.get(`${API_URL}/api/tasks/stats`)
  return res.data
}

const fetchTasks = async (page: number, pageSize: number, statusFilterArr: string[]) => {
  const params: Record<string, number | string> = { page, page_size: pageSize }
  if (statusFilterArr && statusFilterArr.length > 0) {
    params.status = statusFilterArr.join(',')
  }
  const res = await axios.get(`${API_URL}/api/tasks`, { params })
  return res.data
}

const fetchTaskLogs = async (taskId: number) => {
  const res = await axios.get(`${API_URL}/api/tasks/${taskId}/logs`)
  return res.data
}

const fetchDeleteTask = async (taskId: number) => {
  const res = await axios.delete(`${API_URL}/api/tasks/${taskId}`)
  return res.data
}

const fetchBatchDelete = async (taskIds: number[]) => {
  const res = await axios.post(`${API_URL}/api/tasks/batch-delete`, {
    task_ids: taskIds
  })
  return res.data
}

const fetchForceMoveSeason = async (taskId: number, season: number) => {
  const res = await axios.post(`${API_URL}/api/tasks/${taskId}/force-move-season`, {
    season: season
  })
  return res.data
}

// ==================== 状态 ====================
const stats = ref<TaskStats>({ total: 0, completed: 0, failed: 0, waiting: 0, init: 0 })
const tasks = ref<TaskItem[]>([])
const totalTasks = ref(0)
const currentPage = ref(1)
const pageSize = ref(20)
const statusFilter = ref<string[]>([])
const tableLoading = ref(false)
const statsLoading = ref(false)

// 多选
const selectedRows = ref<TaskItem[]>([])

// 时间线抽屉
const drawerVisible = ref(false)
const drawerTitle = ref('')
const timelineLoading = ref(false)
const timelineLogs = ref<TaskLog[]>([])
const currentTaskId = ref<number | null>(null)
const skippedIncompleteSeasons = ref<SeasonInfo[]>([])
const forceMovingSeason = ref<number | null>(null)  // 正在执行强制移动的 season number

// ==================== 状态色 → Obsidian Cinema 令牌映射 ====================
const cardTones = {
  blue: {
    chip: 'stat-chip--primary',
    num: 'stat-value--neutral',
  },
  green: {
    chip: 'stat-chip--success',
    num: 'stat-value--success',
  },
  yellow: {
    chip: 'stat-chip--warning',
    num: 'stat-value--warning',
  },
  red: {
    chip: 'stat-chip--danger',
    num: 'stat-value--danger',
  },
}

// ==================== 统计卡片配置 ====================
const statCards = computed(() => [
  { label: '总任务数', value: stats.value.total, icon: DataAnalysis, tone: cardTones.blue },
  { label: '已完成', value: stats.value.completed, icon: CircleCheck, tone: cardTones.green },
  { label: '等待回调', value: stats.value.waiting, icon: Clock, tone: cardTones.yellow },
  { label: '失败', value: stats.value.failed, icon: CircleClose, tone: cardTones.red },
])

// ==================== 状态筛选选项 ====================
const statusOptions = [
  { label: '初始化', value: 'INIT' },
  { label: '已完成', value: 'COMPLETED' },
  { label: '等待回调', value: 'WAITING_FOR_DELETE_WEBHOOK' },
  { label: '失败', value: 'FAILED' },
]

// ==================== 数据加载 ====================
const loadStats = async () => {
  statsLoading.value = true
  try {
    stats.value = await fetchStats()
  } catch (e) {
    ElMessage.error('获取统计数据失败')
  } finally {
    statsLoading.value = false
  }
}

const loadTasks = async () => {
  tableLoading.value = true
  try {
    const data = await fetchTasks(currentPage.value, pageSize.value, statusFilter.value)
    tasks.value = data.items || []
    totalTasks.value = data.total || 0
  } catch (e) {
    ElMessage.error('获取任务列表失败')
    tasks.value = []
  } finally {
    tableLoading.value = false
  }
}

// ==================== 时间线抽屉 ====================
const openTimeline = async (task: TaskItem) => {
  currentTaskId.value = task.id
  drawerTitle.value = `${task.title} — 操作时间线`
  drawerVisible.value = true
  timelineLoading.value = true
  timelineLogs.value = []
  try {
    const data = await fetchTaskLogs(task.id)
    timelineLogs.value = data.items || []
    skippedIncompleteSeasons.value = data.skipped_incomplete_seasons || []
  } catch (e) {
    ElMessage.error('获取操作日志失败')
  } finally {
    timelineLoading.value = false
  }
}

const closeDrawer = () => {
  drawerVisible.value = false
}

// ESC 关闭 + 打开时锁定背景滚动
const handleKeydown = (e: KeyboardEvent) => {
  if (e.key === 'Escape' && drawerVisible.value) closeDrawer()
}

watch(drawerVisible, (v) => {
  const scroller = document.querySelector<HTMLElement>('.app-main')
  if (scroller) scroller.style.overflow = v ? 'hidden' : ''
  else document.body.style.overflow = v ? 'hidden' : ''
})

// ==================== 删除任务 ====================
const handleDelete = async (task: TaskItem) => {
  try {
    await ElMessageBox.confirm(
      `确定要删除「${task.title}」(TMDB:${task.tmdb_id}) 的任务记录吗？关联的操作日志将一并删除，此操作不可撤销。`,
      '确认删除',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
    await fetchDeleteTask(task.id)
    ElMessage.success(`已删除「${task.title}」`)
    loadStats()
    loadTasks()
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') {
      ElMessage.error('删除失败')
    }
  }
}

// ==================== 自定义多选 ====================
const isSelected = (id: number) => selectedRows.value.some(r => r.id === id)

const isAllSelected = computed(() => tasks.value.length > 0 && selectedRows.value.length === tasks.value.length)

const isIndeterminate = computed(() => selectedRows.value.length > 0 && selectedRows.value.length < tasks.value.length)

const toggleSelectAll = (e: Event) => {
  if ((e.target as HTMLInputElement).checked) selectedRows.value = tasks.value.slice()
  else selectedRows.value = []
}

const toggleRowSelect = (row: TaskItem) => {
  const idx = selectedRows.value.findIndex(r => r.id === row.id)
  if (idx > -1) selectedRows.value.splice(idx, 1)
  else selectedRows.value.push(row)
}

const handleBatchDelete = async () => {
  if (selectedRows.value.length === 0) return
  try {
    await ElMessageBox.confirm(
      `确定要删除选中的 ${selectedRows.value.length} 条任务记录吗？关联的操作日志将一并删除，此操作不可撤销。`,
      '批量删除',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
    const ids = selectedRows.value.map(r => r.id)
    const result = await fetchBatchDelete(ids)
    ElMessage.success(`已删除 ${result.deleted_tasks} 条记录`)
    selectedRows.value = []
    loadStats()
    loadTasks()
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') {
      ElMessage.error('批量删除失败')
    }
  }
}

// ==================== 强制移动 ====================
const handleForceMove = async (seasonInfo: SeasonInfo) => {
  if (!currentTaskId.value) return
  const sn = seasonInfo.season
  try {
    await ElMessageBox.confirm(
      `Season ${sn} 已完结目录仅有 ${seasonInfo.organized_file_count}/${seasonInfo.expected_file_count} 文件（不完整），` +
      `媒体库现有 ${seasonInfo.media_file_count}/${seasonInfo.expected_file_count} 文件。` +
      `\n\n确认强制将已完结目录移动到媒体库？`,
      `强制移动 Season ${sn}`,
      {
        type: 'warning',
        confirmButtonText: '确认移动',
        cancelButtonText: '取消',
      }
    )
    forceMovingSeason.value = sn
    const result = await fetchForceMoveSeason(currentTaskId.value, sn)
    ElMessage.success(result.message || `Season ${sn} 强制移动成功`)
    // 刷新时间线
    const data = await fetchTaskLogs(currentTaskId.value)
    timelineLogs.value = data.items || []
    skippedIncompleteSeasons.value = data.skipped_incomplete_seasons || []
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') {
      const err = e as ApiError
      const msg = err?.response?.data?.detail || err?.message || '强制移动失败'
      ElMessage.error(msg)
    }
  } finally {
    forceMovingSeason.value = null
  }
}

// ==================== 状态药丸（Obsidian Cinema 令牌） ====================
const getStatusLabel = (status: string) => {
  const map: Record<string, string> = {
    INIT: '初始化',
    COMPLETED: '已完成',
    WAITING_FOR_DELETE_WEBHOOK: '等待回调',
    FAILED: '失败',
  }
  return map[status] || status
}

const getStatusClass = (status: string) => {
  const map: Record<string, string> = {
    INIT: 'cinema-pill cinema-pill--primary',
    COMPLETED: 'cinema-pill cinema-pill--success',
    WAITING_FOR_DELETE_WEBHOOK: 'cinema-pill cinema-pill--warning',
    FAILED: 'cinema-pill cinema-pill--danger',
  }
  return map[status] || 'cinema-pill'
}

// ==================== 时间线节点配置 ====================
const getTimelineConfig = (actionType: string) => {
  const configs: Record<string, TimelineConfig> = {
    DELETE_TORRENT:  { color: '#F87171', label: '删除种子' },
    DELETE_MEDIA:    { color: '#FB923C', label: '清理媒体库' },
    DELETE_ORGANIZED:{ color: '#FB923C', label: '清理已完结' },
    MOVE_FOLDER:     { color: '#5E8BFF', label: '移入媒体库' },
    SKIP_FOLDER:     { color: '#9CA3AF', label: '跳过目录' },
    KEEP_MEDIA:      { color: '#34D399', label: '保留媒体库' },
    KEEP_ORGANIZED:  { color: '#2DD4BF', label: '保留已完结' },
    KEEP_TORRENT:    { color: '#FBBF24', label: '保留种子' },
  }
  return configs[actionType] || { color: '#9CA3AF', label: actionType }
}

const getTimelineIcon = (actionType: string) => {
  const icons: Record<string, Component> = {
    DELETE_TORRENT: Delete,
    DELETE_MEDIA: WarningFilled,
    DELETE_ORGANIZED: WarningFilled,
    MOVE_FOLDER: CircleCheck,
    SKIP_FOLDER: InfoFilled,
    KEEP_MEDIA: CircleCheck,
    KEEP_ORGANIZED: CircleCheck,
    KEEP_TORRENT: Clock,
  }
  return icons[actionType] || Document
}

// hex (#5E8BFF) → rgba(94,139,255,a)
const hexToRgba = (hex: string, alpha: number) => {
  const h = hex.replace('#', '')
  const full = h.length === 3 ? h.split('').map(c => c + c).join('') : h
  const n = parseInt(full, 16)
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`
}

// 预计算时间线节点的语义色变量
const logCfg = (log: TaskLog) => {
  const cfg = getTimelineConfig(log.action_type)
  const color = cfg.color
  return {
    ...cfg,
    icon: getTimelineIcon(log.action_type),
    bg: hexToRgba(color, 0.12),
    ring: hexToRgba(color, 0.18),
    glow: hexToRgba(color, 0.25),
    badgeBorder: hexToRgba(color, 0.26),
  }
}

const timelineNodes = computed(() => timelineLogs.value.map(log => ({ log, cfg: logCfg(log) })))

const formatTime = (isoStr: string | null | undefined) => {
  if (!isoStr) return '-'
  const d = new Date(isoStr)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

// ==================== JSON 详情格式化 ====================
const formatDetailJson = (detail: Record<string, unknown> | null | undefined) => {
  if (!detail || (typeof detail === 'object' && Object.keys(detail).length === 0)) return null
  return JSON.stringify(detail, null, 2)
}

// 切换折叠 panel
const expandedDetails = ref<Record<number, boolean>>({})
const toggleDetail = (logId: number) => {
  expandedDetails.value[logId] = !expandedDetails.value[logId]
}

// ==================== 生命周期 ====================
onMounted(() => {
  loadStats()
  loadTasks()
  window.addEventListener('keydown', handleKeydown)
})

onUnmounted(() => {
  window.removeEventListener('keydown', handleKeydown)
  const scroller = document.querySelector<HTMLElement>('.app-main')
  if (scroller) scroller.style.overflow = ''
})

watch(statusFilter, () => {
  currentPage.value = 1
  loadTasks()
})

const handlePageChange = (page: number) => {
  currentPage.value = page
  loadTasks()
}

const handleSizeChange = (size: number) => {
  pageSize.value = size
  currentPage.value = 1
  loadTasks()
}
</script>

<template>
  <div class="dashboard-page">
    <!-- ==================== 统一吸顶页头 ==================== -->
    <header class="cinema-header">
      <div class="cinema-header-title-group">
        <div class="cinema-header-title-row">
          <h1 class="cinema-title">自动化大盘</h1>
          <span class="cinema-pill cinema-pill--success live-pill">
            <span class="live-dot" aria-hidden="true"></span>
            <span>Live</span>
          </span>
        </div>
        <p class="cinema-subtitle">洗版自动化任务状态与操作时间线</p>
      </div>

      <div class="cinema-header-actions">
        <button
          type="button"
          class="cinema-btn"
          :disabled="statsLoading || tableLoading"
          @click="() => { loadStats(); loadTasks(); }"
        >
          <el-icon :size="14"><RefreshLeft /></el-icon>
          <span>刷新</span>
        </button>
      </div>
    </header>

    <div class="dashboard-body">
      <OrganizeCenter />
      <!-- ==================== 顶部 KPI 指标卡 ==================== -->
      <section class="stats-grid" aria-label="任务统计">
        <div
          v-for="card in statCards"
          :key="card.label"
          class="cinema-stat stat-card"
        >
          <div class="stat-top">
            <span class="stat-label">{{ card.label }}</span>
            <span class="stat-chip" :class="card.tone.chip" aria-hidden="true">
              <el-icon :size="15">
                <component :is="card.icon" />
              </el-icon>
            </span>
          </div>
          <div class="stat-value cinema-nums" :class="card.tone.num">
            {{ statsLoading ? '--' : card.value }}
          </div>
        </div>
      </section>

      <!-- ==================== 筛选 & 任务列表面板 ==================== -->
      <section class="cinema-panel table-panel">
        <div class="panel-toolbar">
          <div class="toolbar-left">
            <el-select
              v-model="statusFilter"
              placeholder="筛选任务状态"
              size="default"
              class="status-select"
              multiple
              collapse-tags
              collapse-tags-tooltip
              clearable
            >
              <el-option
                v-for="opt in statusOptions"
                :key="opt.value"
                :label="opt.label"
                :value="opt.value"
              />
            </el-select>
          </div>

          <div class="toolbar-right">
            <div v-if="selectedRows.length > 0" class="batch-bar">
              <span class="batch-count cinema-nums">已选 {{ selectedRows.length }} 项</span>
              <button
                type="button"
                class="cinema-btn cinema-btn--danger batch-del-btn"
                @click="handleBatchDelete"
              >
                <el-icon :size="14"><Delete /></el-icon>
                <span>批量删除</span>
              </button>
            </div>
            <span class="record-count cinema-nums">共 {{ totalTasks }} 条记录</span>
          </div>
        </div>

        <!-- 数据列表 -->
        <div class="data-table" v-loading="tableLoading">
          <div class="dt-head">
            <div class="dt-check-cell">
              <label class="cb">
                <input
                  type="checkbox"
                  class="cb-input"
                  :checked="isAllSelected"
                  :indeterminate.prop="isIndeterminate"
                  @change="toggleSelectAll"
                />
                <span class="cb-box" :class="{ indeterminate: isIndeterminate }"></span>
              </label>
            </div>
            <div class="dt-head-cell">ID</div>
            <div class="dt-head-cell">TMDB</div>
            <div class="dt-head-cell dt-head-cell--left">剧集名称</div>
            <div class="dt-head-cell">类型</div>
            <div class="dt-head-cell">状态</div>
            <div class="dt-head-cell">更新时间</div>
            <div class="dt-head-cell">操作</div>
          </div>

          <div class="dt-body">
            <div
              v-for="row in tasks"
              :key="row.id"
              class="dt-row"
              :class="{ 'is-selected': isSelected(row.id) }"
            >
              <div class="dt-check-cell">
                <label class="cb">
                  <input
                    type="checkbox"
                    class="cb-input"
                    :checked="isSelected(row.id)"
                    @change="toggleRowSelect(row)"
                  />
                  <span class="cb-box"></span>
                </label>
              </div>
              <div class="dt-cell dt-cell--mono">{{ row.id }}</div>
              <div class="dt-cell dt-cell--mono">{{ row.tmdb_id }}</div>
              <div class="dt-cell dt-cell--title" :title="row.title">{{ row.title }}</div>
              <div class="dt-cell">
                <span class="type-tag cinema-mono">{{ row.task_type }}</span>
              </div>
              <div class="dt-cell">
                <span :class="getStatusClass(row.status)">
                  <span class="status-dot" aria-hidden="true"></span>
                  <span>{{ getStatusLabel(row.status) }}</span>
                </span>
              </div>
              <div class="dt-cell dt-cell--time cinema-mono">
                {{ formatTime(row.updated_at) }}
              </div>
              <div class="dt-cell">
                <div class="row-actions">
                  <button
                    type="button"
                    class="row-action-btn"
                    @click="openTimeline(row)"
                    aria-label="查看操作时间线"
                  >
                    <el-icon :size="13"><View /></el-icon>
                    <span>时间线</span>
                  </button>
                  <button
                    type="button"
                    class="row-icon-btn"
                    @click="handleDelete(row)"
                    aria-label="删除任务"
                  >
                    <el-icon :size="13"><Delete /></el-icon>
                  </button>
                </div>
              </div>
            </div>

            <div v-if="!tableLoading && tasks.length === 0" class="empty-state">
              <span class="empty-icon-wrap" aria-hidden="true">
                <el-icon :size="24"><Document /></el-icon>
              </span>
              <p class="empty-title">暂无任务数据</p>
              <span class="empty-desc">调整筛选条件或等待新的洗版任务</span>
            </div>
          </div>
        </div>

        <!-- 分页器 -->
        <div v-if="totalTasks > 0" class="panel-footer">
          <el-pagination
            v-model:current-page="currentPage"
            v-model:page-size="pageSize"
            :page-sizes="[10, 20, 50, 100]"
            :total="totalTasks"
            layout="total, sizes, prev, pager, next, jumper"
            background
            @current-change="handlePageChange"
            @size-change="handleSizeChange"
          />
        </div>
      </section>
    </div>

    <!-- ==================== 右侧时间线抽屉 ==================== -->
    <transition name="fade">
      <div v-if="drawerVisible" class="drawer-mask" @click.self="closeDrawer"></div>
    </transition>

    <transition name="slide">
      <aside
        v-if="drawerVisible"
        class="drawer-panel"
        role="dialog"
        aria-modal="true"
        aria-label="操作时间线"
      >
        <header class="drawer-header">
          <div class="drawer-title-group">
            <span class="drawer-icon-chip" aria-hidden="true">
              <el-icon :size="15"><DataAnalysis /></el-icon>
            </span>
            <span class="drawer-title" :title="drawerTitle">{{ drawerTitle }}</span>
          </div>
          <button
            type="button"
            class="cinema-icon-btn drawer-close-btn"
            @click="closeDrawer"
            aria-label="关闭时间线"
          >
            <el-icon :size="16"><Close /></el-icon>
          </button>
        </header>

        <div class="drawer-body" v-loading="timelineLoading">
          <!-- 跳过 Season 手动处理区 -->
          <div v-if="!timelineLoading && skippedIncompleteSeasons.length > 0" class="skipped-panel">
            <div class="skipped-header">
              <el-icon :size="14"><WarningFilled /></el-icon>
              <span>以下 Season 因已完结不完整被跳过，可手动强制移动</span>
            </div>
            <div class="skipped-list">
              <div
                v-for="s in skippedIncompleteSeasons"
                :key="'skipped-' + s.season"
                class="skipped-row"
              >
                <div class="skipped-meta">
                  <span class="skipped-season">Season {{ s.season }}</span>
                  <span class="skipped-counts cinema-mono">
                    已完结 {{ s.organized_file_count }}/{{ s.expected_file_count }}
                    <span class="skipped-sep">·</span>
                    媒体库 {{ s.media_file_count }}/{{ s.expected_file_count }}
                  </span>
                </div>
                <button
                  type="button"
                  class="force-move-btn"
                  :disabled="forceMovingSeason === s.season"
                  @click="handleForceMove(s)"
                >
                  <el-icon :size="13" v-if="forceMovingSeason === s.season"><Loading /></el-icon>
                  <span>{{ forceMovingSeason === s.season ? '移动中...' : '强制移动' }}</span>
                </button>
              </div>
            </div>
          </div>

          <div
            v-if="!timelineLoading && timelineLogs.length === 0 && skippedIncompleteSeasons.length === 0"
            class="empty-state empty-state--drawer"
          >
            <span class="empty-icon-wrap" aria-hidden="true">
              <el-icon :size="24"><Document /></el-icon>
            </span>
            <p class="empty-title">暂无操作日志</p>
            <span class="empty-desc">该任务可能尚未产生任何自动化操作</span>
          </div>

          <!-- 时间线 -->
          <div v-if="timelineNodes.length > 0" class="timeline">
            <div
              v-for="{ log, cfg } in timelineNodes"
              :key="log.id"
              class="timeline-item"
              :style="{
                '--node-color': cfg.color,
                '--node-bg': cfg.bg,
                '--node-ring': cfg.ring,
              }"
            >
              <span class="timeline-dot" aria-hidden="true"></span>

              <div class="ev-card">
                <div class="ev-meta">
                  <span class="ev-time cinema-mono">{{ formatTime(log.created_at) }}</span>
                  <span
                    class="ev-badge"
                    :style="{ color: cfg.color, background: cfg.bg, borderColor: cfg.badgeBorder }"
                  >
                    {{ cfg.label }}
                  </span>
                </div>

                <div class="ev-target">
                  <el-icon :size="14" :color="cfg.color" class="ev-target-icon">
                    <component :is="cfg.icon" />
                  </el-icon>
                  <span class="ev-target-name">{{ log.target_name }}</span>
                </div>

                <div v-if="log.reason" class="ev-kv">
                  <span class="ev-k">原因</span>
                  <span class="ev-v">{{ log.reason }}</span>
                </div>

                <div v-if="log.target_path" class="ev-kv">
                  <span class="ev-k">路径</span>
                  <code class="ev-code cinema-mono">{{ log.target_path }}</code>
                </div>

                <!-- 校验详情 (MOVE_FOLDER) -->
                <div
                  v-if="log.detail && (log.detail.source_stats || Object.keys(log.detail).length > 0)"
                  class="ev-detail-wrap"
                >
                  <button
                    type="button"
                    class="detail-toggle"
                    @click="toggleDetail(log.id)"
                  >
                    <span>校验详情</span>
                    <el-icon :size="13">
                      <ArrowDown v-if="!expandedDetails[log.id]" />
                      <ArrowUp v-else />
                    </el-icon>
                  </button>
                  <div v-show="expandedDetails[log.id]" class="ev-detail-body">
                    <pre class="ev-pre cinema-mono">{{ formatDetailJson(log.detail) }}</pre>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </aside>
    </transition>
  </div>
</template>

<style scoped>
/* ==================== 页面容器 ==================== */
.dashboard-page {
  min-height: 100%;
  background: var(--bg-canvas);
}

.dashboard-body {
  max-width: 1280px;
  margin: 0 auto;
  padding: 20px 24px 36px;
}

.live-pill {
  padding: 2px 8px;
  font-size: 11px;
  letter-spacing: 0.02em;
}

.live-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent-green);
}

/* ==================== KPI 统计卡片 ==================== */
.stats-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  margin-bottom: 18px;
}

.stat-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.stat-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.stat-label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--text-tertiary);
}

.stat-chip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  flex-shrink: 0;
}

.stat-chip--primary {
  background: var(--accent-primary-soft);
  border-color: var(--accent-primary-border);
  color: #93B4FF;
}

.stat-chip--success {
  background: var(--accent-green-soft);
  border-color: var(--accent-green-border);
  color: #6EE7B7;
}

.stat-chip--warning {
  background: var(--accent-yellow-soft);
  border-color: var(--accent-yellow-border);
  color: #FCD34D;
}

.stat-chip--danger {
  background: var(--accent-red-soft);
  border-color: var(--accent-red-border);
  color: #FCA5A5;
}

.stat-value {
  font-size: 28px;
  font-weight: 600;
  line-height: 1.1;
  letter-spacing: -0.025em;
}

.stat-value--neutral {
  color: var(--text-primary);
}

.stat-value--success {
  color: var(--accent-green);
}

.stat-value--warning {
  color: var(--accent-yellow);
}

.stat-value--danger {
  color: var(--accent-red);
}

/* ==================== 列表面板与工具栏 ==================== */
.table-panel {
  overflow: hidden;
}

.panel-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border-subtle);
}

.toolbar-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.status-select {
  width: 240px;
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.batch-bar {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  padding: 3px 4px 3px 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-subtle);
}

.batch-count {
  font-size: 12px;
  color: var(--text-secondary);
}

.batch-del-btn {
  height: 28px;
  padding: 0 10px;
  font-size: 12px;
}

.record-count {
  font-size: 12.5px;
  color: var(--text-tertiary);
}

/* ==================== 数据表格 ==================== */
.data-table {
  width: 100%;
}

.dt-head,
.dt-row {
  display: grid;
  align-items: center;
  grid-template-columns: 44px 68px 88px minmax(200px, 1fr) 112px 128px 164px 146px;
}

.dt-head {
  background: var(--bg-subtle);
  border-bottom: 1px solid var(--border-subtle);
}

.dt-check-cell {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 11px 8px;
}

.dt-head-cell {
  padding: 10px 12px;
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.03em;
  color: var(--text-tertiary);
  text-align: center;
  white-space: nowrap;
}

.dt-head-cell--left {
  text-align: left;
}

.dt-row {
  border-bottom: 1px solid var(--border-subtle);
  transition: background-color 0.14s ease;
}

.dt-row:last-child {
  border-bottom: none;
}

.dt-row:hover {
  background: rgba(255, 255, 255, 0.03);
}

.dt-row.is-selected {
  background: rgba(94, 139, 255, 0.06);
}

.dt-cell {
  padding: 11px 12px;
  font-size: 13px;
  color: var(--text-secondary);
  text-align: center;
  min-width: 0;
}

.dt-cell--mono {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 12.5px;
  color: var(--text-tertiary);
}

.dt-cell--title {
  text-align: left;
  font-weight: 500;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dt-cell--time {
  font-size: 12px;
  color: var(--text-tertiary);
  white-space: nowrap;
}

.type-tag {
  display: inline-block;
  padding: 2px 7px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-subtle);
  background: var(--bg-subtle);
  font-size: 11px;
  color: var(--text-secondary);
  white-space: nowrap;
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  flex-shrink: 0;
}

.row-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}

.row-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 10px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.row-action-btn:hover {
  background: var(--bg-active);
  border-color: var(--border-hover);
  color: var(--text-primary);
}

.row-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-tertiary);
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.row-icon-btn:hover {
  background: var(--accent-red-soft);
  border-color: var(--accent-red-border);
  color: #FCA5A5;
}

/* ==================== 空状态 & 分页 ==================== */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 52px 20px;
  text-align: center;
}

.empty-state--drawer {
  padding: 64px 20px;
}

.empty-icon-wrap {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  margin-bottom: 4px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
  background: var(--bg-elevated);
  color: var(--text-tertiary);
}

.empty-title {
  font-size: 14px;
  font-weight: 500;
  color: var(--text-secondary);
}

.empty-desc {
  font-size: 12.5px;
  color: var(--text-tertiary);
}

.panel-footer {
  display: flex;
  justify-content: flex-end;
  padding: 12px 16px;
  border-top: 1px solid var(--border-subtle);
}

/* ==================== 自定义复选框 ==================== */
.cb {
  display: inline-flex;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}

.cb-input {
  position: absolute;
  opacity: 0;
  width: 0;
  height: 0;
}

.cb-box {
  width: 15px;
  height: 15px;
  border-radius: 4px;
  border: 1px solid var(--border-hover);
  background: var(--bg-subtle);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  position: relative;
  transition: background-color 0.14s ease, border-color 0.14s ease;
  flex-shrink: 0;
}

.cb:hover .cb-box {
  border-color: var(--border-strong);
}

.cb-input:checked + .cb-box {
  background: var(--accent-primary);
  border-color: var(--accent-primary);
}

.cb-input:checked + .cb-box::after {
  content: '';
  width: 7px;
  height: 4px;
  border-left: 1.8px solid #fff;
  border-bottom: 1.8px solid #fff;
  transform: rotate(-45deg) translateY(-1px);
}

.cb-box.indeterminate {
  background: var(--accent-primary);
  border-color: var(--accent-primary);
}

.cb-box.indeterminate::after {
  content: '';
  width: 7px;
  height: 1.8px;
  border-radius: 1px;
  background: #fff;
}

.cb-input:focus-visible + .cb-box {
  outline: 2px solid var(--accent-primary);
  outline-offset: 2px;
}

/* ==================== 抽屉容器与过渡动画 ==================== */
.drawer-mask {
  position: fixed;
  inset: 0;
  z-index: 1000;
  background: rgba(10, 11, 14, 0.72);
  backdrop-filter: blur(6px);
  -webkit-backdrop-filter: blur(6px);
}

.drawer-panel {
  position: fixed;
  top: 0;
  right: 0;
  bottom: 0;
  z-index: 1001;
  width: 520px;
  max-width: 100vw;
  display: flex;
  flex-direction: column;
  background: var(--bg-surface);
  border-left: 1px solid var(--border-default);
  box-shadow: -16px 0 48px rgba(0, 0, 0, 0.65);
}

.drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 15px 20px;
  background: var(--bg-subtle);
  border-bottom: 1px solid var(--border-subtle);
  flex-shrink: 0;
}

.drawer-title-group {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.drawer-icon-chip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--accent-primary-border);
  background: var(--accent-primary-soft);
  color: #93B4FF;
  flex-shrink: 0;
}

.drawer-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.01em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.drawer-close-btn {
  width: 32px;
  height: 32px;
}

.drawer-body {
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 18px 20px 24px;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.22s ease;
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}

.slide-enter-active,
.slide-leave-active {
  transition: transform 0.28s cubic-bezier(0.16, 1, 0.3, 1);
}

.slide-enter-from,
.slide-leave-to {
  transform: translateX(100%);
}

/* ==================== 跳过 Season 强制移动区 ==================== */
.skipped-panel {
  margin-bottom: 18px;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--accent-yellow-border);
  background: rgba(251, 191, 36, 0.06);
}

.skipped-header {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 10px;
  font-size: 12px;
  font-weight: 600;
  color: #FCD34D;
}

.skipped-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.skipped-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 9px 11px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: var(--bg-subtle);
}

.skipped-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.skipped-season {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.skipped-counts {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.skipped-sep {
  margin: 0 5px;
  color: var(--text-faint);
}

.force-move-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex-shrink: 0;
  height: 28px;
  padding: 0 11px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--accent-yellow-border);
  background: var(--accent-yellow-soft);
  color: #FCD34D;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
}

.force-move-btn:hover:not(:disabled) {
  background: var(--accent-yellow);
  border-color: var(--accent-yellow);
  color: var(--text-inverse);
}

.force-move-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* ==================== 时间线 ==================== */
.timeline {
  position: relative;
}

.timeline::before {
  content: '';
  position: absolute;
  left: 10px;
  top: 12px;
  bottom: 12px;
  width: 1px;
  background: var(--border-default);
}

.timeline-item {
  position: relative;
  padding-left: 30px;
  padding-bottom: 14px;
}

.timeline-item:last-child {
  padding-bottom: 0;
}

.timeline-dot {
  position: absolute;
  left: 5.5px;
  top: 16px;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--node-color);
  box-shadow:
    0 0 0 3px var(--bg-surface),
    0 0 0 5px var(--node-ring);
}

/* ==================== 事件卡片 ==================== */
.ev-card {
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  padding: 12px 14px;
  box-shadow: var(--specular-top);
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.ev-card:hover {
  border-color: var(--border-hover);
}

.ev-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}

.ev-time {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.ev-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 7px;
  border-radius: var(--radius-xs);
  border: 1px solid transparent;
  font-size: 11px;
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
}

.ev-target {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  margin-bottom: 6px;
}

.ev-target-icon {
  margin-top: 3px;
  flex-shrink: 0;
}

.ev-target-name {
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.45;
  color: var(--text-primary);
  word-break: break-all;
}

.ev-kv {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.55;
}

.ev-k {
  min-width: 28px;
  flex-shrink: 0;
  color: var(--text-tertiary);
}

.ev-v {
  color: var(--text-secondary);
  word-break: break-all;
}

.ev-code {
  display: inline-block;
  padding: 2px 6px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-subtle);
  background: var(--bg-subtle);
  font-size: 11.5px;
  color: var(--text-secondary);
  word-break: break-all;
}

.ev-detail-wrap {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--border-subtle);
}

.detail-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  padding: 2px 0;
  border: none;
  background: transparent;
  font-size: 12px;
  font-weight: 500;
  color: var(--text-tertiary);
  cursor: pointer;
  user-select: none;
  transition: color 0.15s ease;
}

.detail-toggle:hover {
  color: var(--text-primary);
}

.ev-detail-body {
  margin-top: 8px;
}

.ev-pre {
  overflow-x: auto;
  white-space: pre;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: var(--bg-canvas);
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--text-secondary);
}

/* ==================== 响应式 ==================== */
@media (max-width: 1024px) {
  .stats-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 768px) {
  .dashboard-body {
    padding: 14px 14px 28px;
  }

  .stats-grid {
    gap: 10px;
    margin-bottom: 14px;
  }

  .stat-value {
    font-size: 24px;
  }

  .panel-toolbar {
    padding: 10px 12px;
  }

  .status-select {
    width: 100%;
    min-width: 180px;
  }

  .toolbar-left {
    width: 100%;
  }

  .toolbar-right {
    width: 100%;
    justify-content: space-between;
  }

  .data-table {
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
  }

  .dt-head,
  .dt-row {
    min-width: 920px;
  }

  .panel-footer {
    justify-content: center;
    padding: 10px 12px;
    overflow-x: auto;
  }

  .drawer-panel {
    width: 100vw;
  }

  .drawer-header {
    padding: 12px 14px;
  }

  .drawer-body {
    padding: 14px;
  }
}

/* ==================== 尊重系统减弱动效偏好 ==================== */
@media (prefers-reduced-motion: reduce) {
  .timeline-dot,
  .ev-card,
  .cb-box,
  .drawer-panel,
  .drawer-mask {
    transition: none !important;
    animation: none !important;
  }
}
</style>
