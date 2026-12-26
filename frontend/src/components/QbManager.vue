<template>
  <div class="qb-manager">
    <!-- ==================== Sticky Obsidian Cinema Header ==================== -->
    <header class="cinema-header">
      <div class="cinema-header-title-group">
        <div class="cinema-header-title-row">
          <h1 class="cinema-title">下载管理</h1>
          <span v-if="selectedQb" class="cinema-pill cinema-pill--primary">
            {{ qbConfigs.find(c => c.id === selectedQb)?.name || '已连接实例' }}
          </span>
        </div>
        <p class="cinema-subtitle">
          <template v-if="selectedQb">
            <span class="cinema-nums">共 {{ torrentTotal }} 个种子</span>
            <template v-if="selectedHashes.length">
              <span class="header-sep">·</span>
              <span class="cinema-nums header-selected-hint">已选 {{ selectedHashes.length }} 项</span>
            </template>
          </template>
          <template v-else>
            请选择 qBittorrent 实例查看与管理下载任务
          </template>
        </p>
      </div>

      <div class="cinema-header-actions">
        <button
          type="button"
          class="cinema-btn"
          :disabled="loading || !selectedQb"
          title="刷新种子列表"
          @click="fetchTorrents"
        >
          <el-icon :size="15" :class="{ 'is-spinning': loading }"><Refresh /></el-icon>
          <span>刷新</span>
        </button>
      </div>
    </header>

    <!-- ================================================================== -->
    <!--                         种子管理                                    -->
    <!-- ================================================================== -->
    <div class="torrent-tab">
      <!-- Filter Toolbar -->
      <div class="cinema-toolbar qb-toolbar">
        <div class="toolbar-filters">
          <el-select
            v-model="selectedQb"
            placeholder="选择实例"
            class="filter-select"
            @change="fetchQbData"
          >
            <el-option
              v-for="item in qbConfigs"
              :key="item.id"
              :label="item.name"
              :value="item.id"
            />
          </el-select>

          <div class="search-box">
            <el-icon :size="15" class="search-icon"><Search /></el-icon>
            <input
              v-model="filterName"
              type="text"
              placeholder="搜索种子名称..."
              class="search-input"
              @keyup.enter="fetchTorrents"
            />
            <button
              v-if="filterName"
              type="button"
              class="search-clear"
              aria-label="清空搜索"
              @click="filterName = ''; fetchTorrents()"
            >
              <el-icon :size="13"><Close /></el-icon>
            </button>
          </div>

          <el-select
            v-model="filterTag"
            placeholder="标签"
            class="filter-select filter-select-sm"
            clearable
            @change="fetchTorrents"
          >
            <el-option v-for="tag in currentTags" :key="tag" :label="tag" :value="tag" />
          </el-select>

          <el-select
            v-model="filterCategory"
            placeholder="分类"
            class="filter-select filter-select-sm"
            clearable
            @change="fetchTorrents"
          >
            <el-option
              v-for="cat in currentCategories"
              :key="cat"
              :label="cat"
              :value="cat"
            />
          </el-select>
        </div>

        <!-- Batch Selection Bar -->
        <div v-if="selectedHashes.length" class="selection-bar">
          <div class="selection-info">
            <span class="selection-dot" aria-hidden="true"></span>
            <span class="select-count cinema-nums">
              已选 <strong>{{ selectedHashes.length }}</strong> / {{ torrents.length }} 项
            </span>
          </div>
          <div class="selection-actions">
            <button type="button" class="cinema-btn selection-btn" @click="selectAll">全选本页</button>
            <button type="button" class="cinema-btn selection-btn" @click="clearSelect">取消</button>
            <button type="button" class="cinema-btn cinema-btn--danger selection-btn" @click="batchDelete(false)">
              批量删除
            </button>
            <button type="button" class="cinema-btn cinema-btn--danger selection-btn" @click="batchDelete(true)">
              删除+文件
            </button>
          </div>
        </div>
      </div>

      <!-- ==================== Card List ==================== -->
      <div
        v-if="selectedQb && (loading || torrents.length)"
        v-loading="loading"
        class="card-list"
      >
        <div
          v-for="row in torrents"
          :key="row.hash"
          class="torrent-card"
          :class="{ selected: selectedHashes.includes(row.hash) }"
        >
          <!-- Left: state icon -->
          <div class="card-icon-col">
            <div
              class="card-icon-box"
              :style="{ background: getStateBg(row.state) }"
            >
              <el-icon :size="18" :color="getStateColor(row.state)">
                <component :is="getStateIcon(row.state)" />
              </el-icon>
            </div>
          </div>

          <!-- Center: info -->
          <div class="card-body">
            <div class="card-name" :title="row.name">{{ row.name }}</div>

            <div class="card-meta-row">
              <span class="meta-size cinema-mono">{{ formatBytes(row.size) }}</span>
              <span class="meta-sep">·</span>
              <span
                class="meta-progress-text cinema-mono"
                :class="{
                  'is-complete': row.progress >= 1,
                  'is-error': ['error', 'missingFiles'].includes(row.state)
                }"
              >
                {{ Math.round(row.progress * 100) }}%
              </span>
              <span class="meta-sep">·</span>
              <span class="meta-ratio cinema-mono">↑ {{ row.ratio.toFixed(2) }}</span>
              <template v-if="row.dlspeed > 0">
                <span class="meta-sep">·</span>
                <span class="meta-speed meta-speed--dl cinema-mono">↓ {{ formatBytes(row.dlspeed) }}/s</span>
              </template>
              <template v-if="row.upspeed > 0">
                <span class="meta-sep">·</span>
                <span class="meta-speed meta-speed--ul cinema-mono">↑ {{ formatBytes(row.upspeed) }}/s</span>
              </template>
            </div>

            <div class="card-progress">
              <div class="progress-track">
                <div
                  class="progress-fill"
                  :class="{
                    'is-complete': row.progress >= 1,
                    'is-error': ['error', 'missingFiles'].includes(row.state)
                  }"
                  :style="{ width: Math.min(100, Math.max(0, row.progress * 100)) + '%' }"
                ></div>
              </div>
            </div>

            <div class="card-tag-row">
              <span
                class="cinema-pill tag-state"
                :style="{
                  background: getStateBg(row.state),
                  color: getStateColor(row.state)
                }"
              >
                {{ formatState(row.state) }}
              </span>
              <span v-if="row.category" class="cinema-pill cinema-pill--primary">
                <el-icon :size="11"><Folder /></el-icon>
                {{ row.category }}
              </span>
              <span
                v-for="tag in parseTags(row.tags)"
                :key="tag"
                class="cinema-pill cinema-pill--purple"
              >#{{ tag }}</span>
            </div>
          </div>

          <!-- Right: checkbox + actions -->
          <div class="card-actions-col">
            <button
              type="button"
              class="card-checkbox"
              :class="{ checked: selectedHashes.includes(row.hash) }"
              :aria-pressed="selectedHashes.includes(row.hash)"
              aria-label="选择种子"
              @click.stop="toggleSelect(row.hash)"
            >
              <el-icon v-if="selectedHashes.includes(row.hash)" :size="13"><Check /></el-icon>
            </button>
            <div class="card-action-btns">
              <button type="button" class="ac-btn" @click.stop="viewFiles(row)" title="查看文件">
                <el-icon :size="15"><View /></el-icon>
              </button>
              <button type="button" class="ac-btn" @click.stop="deleteOne(row, false)" title="删除种子">
                <el-icon :size="15"><Delete /></el-icon>
              </button>
              <button type="button" class="ac-btn ac-btn-warn" @click.stop="deleteOne(row, true)" title="删除种子及文件">
                <el-icon :size="15"><DeleteFilled /></el-icon>
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- Empty state: no instance selected -->
      <div v-if="!selectedQb" class="empty-state">
        <div class="empty-icon-box">
          <el-icon :size="28"><Monitor /></el-icon>
        </div>
        <p class="empty-title">未选择实例</p>
        <p class="empty-desc">请在上方工具栏中选择一个 qBittorrent 实例</p>
      </div>

      <!-- Empty state: no torrents -->
      <div v-if="selectedQb && !loading && !torrents.length" class="empty-state">
        <div class="empty-icon-box">
          <el-icon :size="28"><FolderOpened /></el-icon>
        </div>
        <p class="empty-title">暂无种子</p>
        <p class="empty-desc">当前实例没有符合筛选条件的种子任务</p>
      </div>

      <!-- Pagination -->
      <div class="pagination-bar" v-if="torrentTotal > 0">
        <el-pagination
          v-model:current-page="currentPage"
          v-model:page-size="pageSize"
          :page-sizes="[20, 50, 100, 200]"
          :total="torrentTotal"
          layout="total, sizes, prev, pager, next"
          small
          background
          @current-change="handlePageChange"
          @size-change="handleSizeChange"
        />
      </div>
    </div>

    <!-- ================================================================== -->
    <!--                         文件列表弹窗                                -->
    <!-- ================================================================== -->
    <el-dialog v-model="fileDialogVisible" title="文件列表" width="820px" class="file-dialog">
      <el-table :data="fileList" v-loading="filesLoading" height="480px" class="file-table">
        <el-table-column prop="name" label="文件名" min-width="360">
          <template #default="{ row }">
            <el-tooltip
              :content="row.name"
              placement="bottom"
              effect="dark"
              trigger="click"
              popper-class="file-name-popper"
            >
              <span class="cell-name-text">{{ row.name }}</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column prop="size" label="大小" width="120">
          <template #default="{ row }">
            <span class="cell-size cinema-mono">{{ formatBytes(row.size) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="progress" label="进度" width="180">
          <template #default="{ row }">
            <div class="cell-progress">
              <div class="file-progress-track">
                <div
                  class="file-progress-fill"
                  :class="{ 'is-complete': row.progress >= 1 }"
                  :style="{ width: Math.min(100, Math.max(0, Math.round(row.progress * 100))) + '%' }"
                ></div>
              </div>
              <span class="cell-pct cinema-mono">{{ Math.round(row.progress * 100) }}%</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="priority" label="优先级" width="96">
          <template #default="{ row }">
            <span
              class="cinema-pill cell-priority-pill"
              :class="{
                'cinema-pill--warning': row.priority === 6,
                'cell-priority-muted': row.priority === 0
              }"
            >
              {{ row.priority === 0 ? '忽略' : (row.priority === 6 ? '高' : '正常') }}
            </span>
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <el-button @click="fileDialogVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Search, Close, Refresh, Check,
  Folder, View, Delete, DeleteFilled, Monitor,
  FolderOpened, Upload, Download, VideoPause,
  Clock, WarningFilled, Loading, QuestionFilled,
  Remove
} from '@element-plus/icons-vue'
import axios from 'axios'

// ==================== Type Definitions ====================

/** qBittorrent 实例配置 */
interface QbConfig {
  id: string
  name: string
  host: string
  username: string
  password?: string
  active: boolean
}

/** qBittorrent 实例基础数据（标签/分类） */
interface QbData {
  id: string
  name: string
  tags: string[]
  categories: string[]
}

/** 种子信息 */
interface Torrent {
  hash: string
  name: string
  size: number
  progress: number
  state: string
  category: string
  tags: string | string[]
  added_on: number
  completion_on: number
  ratio: number
  upspeed: number
  dlspeed: number
  save_path: string
}

/** 种子文件信息 */
interface TorrentFile {
  name: string
  size: number
  progress: number
  priority: number
  is_seed: boolean
}

// ==================== Reactive State ====================
const qbConfigs = ref<QbConfig[]>([])
const loading = ref(false)
const selectedQb = ref('')
const torrents = ref<Torrent[]>([])
const torrentTotal = ref(0)
const currentPage = ref(1)
const pageSize = ref(50)
const selectedHashes = ref<string[]>([])
const currentTags = ref<string[]>([])
const currentCategories = ref<string[]>([])
const filterTag = ref('')
const filterCategory = ref('')
const filterName = ref('')

const fileDialogVisible = ref(false)
const fileList = ref<TorrentFile[]>([])
const filesLoading = ref(false)

// ==================== State Mapping ====================
const STATE_MAP: Record<string, string> = {
  'stalledUP': '做种中',
  'uploading': '上传中',
  'downloading': '下载中',
  'stalledDL': '等待下载',
  'pausedDL': '暂停下载',
  'pausedUP': '暂停上传',
  'queuedDL': '排队下载',
  'queuedUP': '排队上传',
  'checkingUP': '校验中',
  'checkingDL': '校验中',
  'error': '错误',
  'missingFiles': '文件丢失',
  'metaDL': '获取元数据',
  'moving': '移动中',
  'unknown': '未知'
}

const formatState = (state: string) => STATE_MAP[state] || state

// State → icon
const getStateIcon = (state: string) => {
  if (['stalledUP', 'uploading'].includes(state)) return Upload
  if (['downloading', 'metaDL'].includes(state)) return Download
  if (['error', 'missingFiles'].includes(state)) return WarningFilled
  if (['pausedDL', 'pausedUP'].includes(state)) return VideoPause
  if (['queuedDL', 'queuedUP'].includes(state)) return Clock
  if (['checkingUP', 'checkingDL'].includes(state)) return Loading
  if (state === 'moving') return Remove
  return QuestionFilled
}

// State → accent color
const getStateColor = (state: string) => {
  if (['stalledUP', 'uploading'].includes(state)) return '#34D399'
  if (['downloading', 'metaDL'].includes(state)) return '#5E8BFF'
  if (['error', 'missingFiles'].includes(state)) return '#F87171'
  if (['pausedDL', 'pausedUP'].includes(state)) return '#FBBF24'
  if (['queuedDL', 'queuedUP'].includes(state)) return '#FB923C'
  if (['checkingUP', 'checkingDL'].includes(state)) return '#A78BFA'
  if (state === 'moving') return '#67E8F9'
  return '#9CA3AF'
}

// State → icon circle background (with alpha)
const getStateBg = (state: string) => {
  const color = getStateColor(state)
  const r = parseInt(color.slice(1, 3), 16)
  const g = parseInt(color.slice(3, 5), 16)
  const b = parseInt(color.slice(5, 7), 16)
  return `rgba(${r}, ${g}, ${b}, 0.12)`
}

// Parse tags string to array
const parseTags = (tags: string | string[]): string[] => {
  if (!tags) return []
  if (Array.isArray(tags)) return tags
  return tags.split(',').map(t => t.trim()).filter(Boolean)
}

// ==================== Selection ====================
const toggleSelect = (hash: string) => {
  const idx = selectedHashes.value.indexOf(hash)
  if (idx === -1) {
    selectedHashes.value.push(hash)
  } else {
    selectedHashes.value.splice(idx, 1)
  }
}

const selectAll = () => {
  selectedHashes.value = torrents.value.map(t => t.hash)
}

const clearSelect = () => {
  selectedHashes.value = []
}

// ==================== File Viewer ====================
const viewFiles = async (row: Torrent) => {
  fileList.value = []
  fileDialogVisible.value = true
  filesLoading.value = true
  try {
    const res = await axios.get<TorrentFile[]>(`/api/qb/${selectedQb.value}/torrents/${row.hash}/files`)
    fileList.value = res.data
  } catch (err) {
    ElMessage.error('获取文件列表失败')
  } finally {
    filesLoading.value = false
  }
}

// ==================== Mobile Detection ====================
const isMobile = () => window.innerWidth < 768

// ==================== Data Fetching ====================
const fetchConfigs = async (autoLoad = false) => {
  try {
    const res = await axios.get<QbConfig[]>('/api/qb/configs')
    qbConfigs.value = res.data
    if (autoLoad && qbConfigs.value.length && !selectedQb.value) {
      selectedQb.value = qbConfigs.value[0].id
      fetchQbData()
    }
  } catch (err) {
    ElMessage.error('获取配置失败')
  }
}

const fetchQbData = async () => {
  if (!selectedQb.value) return
  try {
    const res = await axios.get<QbData[]>('/api/qb/data')
    const data = res.data.find(d => d.id === selectedQb.value)
    if (data) {
      currentTags.value = data.tags
      currentCategories.value = data.categories
    }
    fetchTorrents()
  } catch (err) {
    console.error(err)
  }
}

const fetchTorrents = async () => {
  if (!selectedQb.value) return
  loading.value = true
  try {
    const params: Record<string, number | string> = {
      page: currentPage.value,
      page_size: pageSize.value
    }
    if (filterTag.value) params.tag = filterTag.value
    if (filterName.value) params.keyword = filterName.value
    if (filterCategory.value) params.category = filterCategory.value

    const res = await axios.get<{ torrents: Torrent[]; total: number }>(`/api/qb/${selectedQb.value}/torrents`, { params })
    torrents.value = res.data.torrents || res.data
    torrentTotal.value = res.data.total || 0
    // Clear selection on refresh
    selectedHashes.value = []
  } catch (err) {
    ElMessage.error('获取种子列表失败')
  } finally {
    loading.value = false
  }
}

const handlePageChange = (page: number) => {
  currentPage.value = page
  fetchTorrents()
}

const handleSizeChange = (size: number) => {
  pageSize.value = size
  currentPage.value = 1
  fetchTorrents()
}

// ==================== Delete ====================
const batchDelete = async (deleteFiles: boolean) => {
  if (!selectedHashes.value.length) return
  try {
    await axios.post(`/api/qb/${selectedQb.value}/torrents/delete`, {
      hashes: selectedHashes.value,
      delete_files: deleteFiles
    })
    ElMessage.success('删除成功')
    selectedHashes.value = []
    fetchTorrents()
  } catch (err) {
    ElMessage.error('删除失败')
  }
}

const deleteOne = (row: Torrent, deleteFiles: boolean) => {
  ElMessageBox.confirm(
    `确定删除种子「${row.name}」${deleteFiles ? '及其文件' : ''} 吗？`,
    '提示',
    { type: 'warning' }
  ).then(async () => {
    try {
      await axios.post(`/api/qb/${selectedQb.value}/torrents/delete`, {
        hashes: [row.hash],
        delete_files: deleteFiles
      })
      ElMessage.success('删除成功')
      fetchTorrents()
    } catch (err) {
      ElMessage.error('删除失败')
    }
  })
}

const formatBytes = (bytes: number, decimals = 2) => {
  if (!+bytes) return '0 Bytes'
  const k = 1024
  const dm = decimals < 0 ? 0 : decimals
  const sizes = ['Bytes', 'KB', 'MB', 'GB', 'TB', 'PB', 'EB', 'ZB', 'YB']
  const i = Math.floor(Math.log(bytes) / Math.log(k))
  return `${parseFloat((bytes / Math.pow(k, i)).toFixed(dm))} ${sizes[i]}`
}

onMounted(() => {
  fetchConfigs(!isMobile())
})
</script>

<style scoped>
/* ==================== 页面根容器 ==================== */
.qb-manager {
  height: 100%;
  display: flex;
  flex-direction: column;
  background-color: var(--bg-canvas);
  color: var(--text-primary);
  overflow: hidden;
}

.header-sep {
  margin: 0 6px;
  color: var(--text-faint);
}

.header-selected-hint {
  color: var(--accent-primary);
  font-weight: 500;
}

.is-spinning {
  animation: qb-spin 0.9s linear infinite;
}

@keyframes qb-spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

/* ==================== 种子管理主区域 ==================== */
.torrent-tab {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px 24px 20px;
}

/* ==================== 工具筛选条 ==================== */
.qb-toolbar {
  flex-direction: column;
  align-items: stretch;
  gap: 0;
  padding: 12px 14px;
  flex-shrink: 0;
}

.toolbar-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.filter-select {
  width: 188px;
}

.filter-select-sm {
  width: 144px;
}

.search-box {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
  min-width: 200px;
  height: 32px;
  padding: 0 11px;
  background-color: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  transition: border-color 0.16s ease, box-shadow 0.16s ease, background-color 0.16s ease;
}

.search-box:hover {
  border-color: var(--border-hover);
}

.search-box:focus-within {
  background-color: var(--bg-active);
  border-color: var(--accent-primary);
  box-shadow: 0 0 0 3px var(--accent-primary-soft);
}

.search-icon {
  color: var(--text-tertiary);
  flex-shrink: 0;
}

.search-input {
  flex: 1;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  color: var(--text-primary);
  font-size: 13px;
  font-family: inherit;
}

.search-input::placeholder {
  color: var(--text-tertiary);
}

.search-clear {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border: none;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--text-tertiary);
  cursor: pointer;
  flex-shrink: 0;
  transition: color 0.15s ease, background-color 0.15s ease;
}

.search-clear:hover {
  color: var(--text-primary);
  background-color: rgba(255, 255, 255, 0.08);
}

/* 批量选择操作条 */
.selection-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--border-subtle);
}

.selection-info {
  display: flex;
  align-items: center;
  gap: 8px;
}

.selection-dot {
  width: 6px;
  height: 6px;
  border-radius: var(--radius-full);
  background-color: var(--accent-primary);
}

.select-count {
  font-size: 12.5px;
  color: var(--text-secondary);
}

.select-count strong {
  color: var(--text-primary);
  font-weight: 600;
}

.selection-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.selection-btn {
  height: 30px;
  padding: 0 11px;
  font-size: 12px;
}

/* ==================== 种子卡片列表 ==================== */
.card-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-right: 2px;
}

.torrent-card {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 13px 16px;
  background-color: var(--bg-surface);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  transition: border-color 0.18s ease, background-color 0.18s ease, box-shadow 0.18s ease;
}

.torrent-card:hover {
  border-color: var(--border-hover);
  background-color: var(--bg-elevated);
}

.torrent-card.selected {
  border-color: var(--accent-primary-border);
  background: linear-gradient(0deg, var(--accent-primary-soft), var(--accent-primary-soft)), var(--bg-surface);
  box-shadow: var(--specular-top), 0 0 0 1px var(--accent-primary-soft);
}

.card-icon-col {
  flex-shrink: 0;
}

.card-icon-box {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 40px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
}

.card-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.card-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.01em;
  line-height: 1.35;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.card-meta-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: var(--text-tertiary);
}

.meta-size {
  color: var(--text-secondary);
  font-weight: 500;
}

.meta-progress-text {
  color: var(--accent-primary);
  font-weight: 600;
}

.meta-progress-text.is-complete {
  color: var(--accent-green);
}

.meta-progress-text.is-error {
  color: var(--accent-red);
}

.meta-ratio {
  color: var(--text-tertiary);
}

.meta-speed--dl {
  color: var(--accent-primary);
}

.meta-speed--ul {
  color: var(--accent-green);
}

.meta-sep {
  color: var(--text-faint);
}

/* 4px 精致进度条（去霓虹光晕） */
.card-progress {
  width: 100%;
}

.progress-track {
  width: 100%;
  height: 4px;
  border-radius: var(--radius-full);
  background-color: rgba(255, 255, 255, 0.07);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  border-radius: var(--radius-full);
  background-color: var(--accent-primary);
  transition: width 0.35s ease;
}

.progress-fill.is-complete {
  background-color: var(--accent-green);
}

.progress-fill.is-error {
  background-color: var(--accent-red);
}

.card-tag-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.tag-state {
  border-color: var(--border-subtle);
}

/* 右侧勾选 + 操作区 */
.card-actions-col {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 10px;
  flex-shrink: 0;
}

.card-checkbox {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: var(--radius-xs);
  border: 1.5px solid var(--border-hover);
  background-color: transparent;
  color: #FFFFFF;
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease;
}

.card-checkbox:hover {
  border-color: var(--accent-primary);
}

.card-checkbox.checked {
  background-color: var(--accent-primary);
  border-color: var(--accent-primary);
}

.card-action-btns {
  display: flex;
  align-items: center;
  gap: 4px;
}

.ac-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background-color: transparent;
  color: var(--text-tertiary);
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.ac-btn:hover {
  color: var(--text-primary);
  background-color: var(--bg-active);
  border-color: var(--border-hover);
}

.ac-btn-warn:hover {
  color: var(--accent-red);
  background-color: var(--accent-red-soft);
  border-color: var(--accent-red-border);
}

/* ==================== 空状态 ==================== */
.empty-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 56px 20px;
  gap: 8px;
  border: 1px dashed var(--border-default);
  border-radius: var(--radius-lg);
  background-color: var(--bg-surface);
}

.empty-icon-box {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: var(--radius-lg);
  margin-bottom: 4px;
  color: var(--text-secondary);
  background-color: var(--bg-elevated);
  border: 1px solid var(--border-default);
  box-shadow: var(--shadow-sm);
}

.empty-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
  margin: 0;
}

.empty-desc {
  font-size: 12.5px;
  color: var(--text-tertiary);
  margin: 0;
  text-align: center;
}

/* ==================== 分页 ==================== */
.pagination-bar {
  display: flex;
  justify-content: center;
  padding: 6px 0 2px;
  flex-shrink: 0;
}

/* ==================== 文件列表弹窗表格 ==================== */
.file-table {
  --el-table-bg-color: transparent;
  --el-table-tr-bg-color: transparent;
  --el-table-header-bg-color: var(--bg-subtle);
  --el-table-border-color: var(--border-subtle);
}

.file-table :deep(td.el-table__cell) {
  height: 44px;
  padding: 0 10px;
  vertical-align: middle;
}

.file-table :deep(td.el-table__cell .cell) {
  padding: 0;
  line-height: 1.4;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.cell-name-text {
  color: var(--text-primary);
  font-size: 13px;
  cursor: pointer;
}

.cell-name-text:hover {
  color: var(--accent-primary-hover);
}

.cell-size {
  color: var(--text-secondary);
  font-size: 12px;
}

.cell-progress {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.file-progress-track {
  flex: 1;
  min-width: 0;
  height: 4px;
  border-radius: var(--radius-full);
  background-color: rgba(255, 255, 255, 0.07);
  overflow: hidden;
}

.file-progress-fill {
  height: 100%;
  border-radius: var(--radius-full);
  background-color: var(--accent-primary);
  transition: width 0.3s ease;
}

.file-progress-fill.is-complete {
  background-color: var(--accent-green);
}

.cell-pct {
  color: var(--text-secondary);
  font-size: 12px;
  min-width: 36px;
  text-align: right;
}

.cell-priority-pill {
  font-size: 11px;
}

.cell-priority-muted {
  color: var(--text-tertiary);
}

/* ==================== 移动端响应式 ==================== */
@media (max-width: 768px) {
  .qb-manager {
    height: auto;
    min-height: 100%;
    overflow: visible;
  }

  .torrent-tab {
    padding: 12px 14px 28px;
    gap: 12px;
  }

  .qb-toolbar {
    padding: 10px 12px;
  }

  .toolbar-filters {
    gap: 8px;
  }

  .filter-select {
    width: 100%;
  }

  .filter-select-sm {
    width: calc(50% - 4px);
  }

  .search-box {
    min-width: 100%;
  }

  .selection-bar {
    flex-direction: column;
    align-items: stretch;
  }

  .selection-actions {
    justify-content: flex-start;
  }

  .card-list {
    min-height: 180px;
    overflow: visible;
    padding-right: 0;
  }

  .torrent-card {
    flex-wrap: wrap;
    padding: 12px 13px;
    gap: 10px 12px;
  }

  .card-icon-box {
    width: 36px;
    height: 36px;
  }

  .card-actions-col {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    width: 100%;
    padding-top: 8px;
    border-top: 1px solid var(--border-subtle);
  }

  .pagination-bar {
    overflow-x: auto;
    padding-bottom: 6px;
  }
}
</style>
