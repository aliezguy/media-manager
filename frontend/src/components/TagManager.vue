<script setup lang="ts">
import { ref, reactive, onMounted, computed } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Search, Database, Check, SlidersHorizontal, Calendar,
  Loader2, Sparkles, Download, Clapperboard, Save, Plus, RefreshCw,
} from 'lucide-vue-next'

const API_URL = import.meta.env.VITE_API_URL || ''

// === 类型定义 ===
interface Config {
  emby_api_key?: string
}

interface Library {
  Id: string
  Name: string
}

interface LibraryItem {
  id: number
  name: string
  year?: number
  current_tags?: string[]
}

interface TagItem {
  id: number
  name: string
  year?: number
  current_tags?: string[]
  suggested_tags: string[]
  editing_tags: string[]
  inputVisible: boolean
  inputValue: string
  analyzing: boolean
  saving: boolean
  status: string
}

const config = reactive<Config>({})
const loading = ref(false)
const libraries = ref<Library[]>([])
const selectedLib = ref('')
const searchTerm = ref('')
const tableData = ref<TagItem[]>([])

// 筛选与分页
const filterStatus = ref('all')
const filterTag = ref('')
const filterYear = ref<string | number>('')
const currentPage = ref(1)
const pageSize = ref(50)

// 批量状态
const multipleSelection = ref<TagItem[]>([])
const isBatchRunning = ref(false)
const currentBatchAction = ref('')
const batchProgress = reactive({ total: 0, finished: 0, success: 0, fail: 0 })

onMounted(async () => {
  try {
    const res = await axios.get(`${API_URL}/api/config`)
    Object.assign(config, res.data)
    if(config.emby_api_key) connectEmby(true)
  } catch(e) {}
})

// === 计算属性 ===
const uniqueTags = computed(() => {
  const tags = new Set<string>()
  tableData.value.forEach(item => {
    if (item.current_tags) item.current_tags.forEach(t => tags.add(t))
    if (item.suggested_tags) item.suggested_tags.forEach(t => tags.add(t))
  })
  return Array.from(tags).sort()
})

const uniqueYears = computed(() => {
  const years = new Set<number>()
  tableData.value.forEach(item => { if (item.year) years.add(item.year) })
  return Array.from(years).sort((a, b) => b - a)
})

const filteredTableData = computed(() => {
  let data = tableData.value
  if (filterYear.value) data = data.filter(i => i.year == filterYear.value)
  if (filterStatus.value === 'yes') data = data.filter(i => i.current_tags && i.current_tags.length > 0)
  if (filterStatus.value === 'no') data = data.filter(i => !i.current_tags || i.current_tags.length === 0)
  if (filterTag.value) data = data.filter(i => i.current_tags && i.current_tags.includes(filterTag.value))
  return data
})

const pagedTableData = computed(() => {
  if (pageSize.value >= filteredTableData.value.length) return filteredTableData.value
  const start = (currentPage.value - 1) * pageSize.value
  return filteredTableData.value.slice(start, start + pageSize.value)
})

// === 选择逻辑 ===
const toggleSelect = (row: TagItem) => {
  if (isBatchRunning.value) return
  const idx = multipleSelection.value.findIndex(i => i.id === row.id)
  if (idx === -1) {
    multipleSelection.value.push(row)
  } else {
    multipleSelection.value.splice(idx, 1)
  }
}

const isSelected = (row: TagItem) => {
  return multipleSelection.value.some(i => i.id === row.id)
}

// === 方法 ===
const connectEmby = async (silent: boolean = false) => {
  try {
    const res = await axios.post(`${API_URL}/api/libraries`, config)
    libraries.value = res.data
    if(!silent) ElMessage.success('已连接 Emby')
  } catch (e) { if(!silent) ElMessage.error('连接失败: ' + (e instanceof Error ? e.message : String(e))) }
}

const loadItems = async (loadAll: boolean) => {
  if(!selectedLib.value) return ElMessage.warning('请先选择媒体库')
  loading.value = true; tableData.value = []
  currentPage.value = 1; multipleSelection.value = []
  try {
    const res = await axios.post(`${API_URL}/api/library_items`, {
      ...config, library_id: selectedLib.value, limit: loadAll ? -1 : 50
    })
    processData(res.data.items)
    ElMessage.success(`已加载 ${res.data.items.length} 条数据`)
  } catch (e) { ElMessage.error(e instanceof Error ? e.message : String(e)) }
  finally { loading.value = false }
}

const searchItems = async () => {
  if(!searchTerm.value) return
  loading.value = true; tableData.value = []; currentPage.value = 1; multipleSelection.value = []
  try {
    const res = await axios.post(`${API_URL}/api/search_items`, { ...config, search_term: searchTerm.value })
    processData(res.data.items)
    if(res.data.items.length === 0) ElMessage.info('未找到相关内容')
  } catch (e) { ElMessage.error(e instanceof Error ? e.message : String(e)) }
  finally { loading.value = false }
}

const processData = (items: LibraryItem[]) => {
  tableData.value = items.map(item => ({
    ...item,
    editing_tags: [...(item.current_tags || [])],
    suggested_tags: [] as string[],
    inputVisible: false, inputValue: '',
    analyzing: false, saving: false, status: ''
  }))
}

// 标签与AI逻辑
const removeTag = (row: TagItem, tag: string) => { row.editing_tags = row.editing_tags.filter(t => t !== tag) }
const addTagInput = (row: TagItem) => {
  if (row.inputValue && !row.editing_tags.includes(row.inputValue)) row.editing_tags.push(row.inputValue)
  row.inputVisible = false; row.inputValue = ''
}
const acceptAiTag = (row: TagItem, tag: string) => { if (!row.editing_tags.includes(tag)) row.editing_tags.push(tag) }
const acceptAllAi = (row: TagItem) => { if(row.suggested_tags) row.suggested_tags.forEach(t => acceptAiTag(row, t)) }

const generateAI = async (row: TagItem, force = false) => {
  row.analyzing = true
  try {
    const res = await axios.post(`${API_URL}/api/ai_single`, { ...config, item_id: row.id, force_refresh: force })
    row.suggested_tags = res.data.suggested_tags
    row.status = res.data.source === 'database' ? '⚡️缓存' : '✅生成'
  } catch (e) { row.status = '❌失败' } finally { row.analyzing = false }
}

const saveTags = async (row: TagItem) => {
  row.saving = true
  try {
    const res = await axios.post(`${API_URL}/api/save_tags`, {
      ...config, item_id: row.id, tags: row.editing_tags, overwrite: true
    })
    row.current_tags = [...res.data.tags]; row.editing_tags = [...res.data.tags]; row.status = '💾已存'
  } catch (e) { row.status = '❌错误' } finally { row.saving = false }
}

// 批量逻辑
const chunkArray = (arr: TagItem[], size: number) => Array.from({ length: Math.ceil(arr.length / size) }, (_, i) => arr.slice(i * size, i * size + size))

const runBatchQueue = async (tasks: TagItem[][], taskFn: (chunk: TagItem[]) => Promise<number>, maxConcurrent: number, actionName: string) => {
  isBatchRunning.value = true; currentBatchAction.value = actionName
  batchProgress.total = multipleSelection.value.length; batchProgress.finished = 0; batchProgress.success = 0; batchProgress.fail = 0
  const queue = [...tasks]
  const next = async () => {
    if (queue.length === 0) return
    const chunk = queue.shift() as TagItem[]
    try { const c = await taskFn(chunk); batchProgress.success += c } catch { batchProgress.fail += chunk.length }
    finally { batchProgress.finished += chunk.length; if (isBatchRunning.value) await next() }
  }
  await Promise.all(Array.from({ length: Math.min(tasks.length, maxConcurrent) }, () => next()))
  isBatchRunning.value = false
  ElMessage[batchProgress.fail === 0 ? 'success' : 'warning'](`${actionName} 完成`)
  if(batchProgress.fail === 0) multipleSelection.value = []
}

const batchAnalyze = async () => {
  if (!multipleSelection.value.length) return ElMessage.warning('请先勾选')
  await ElMessageBox.confirm(`选中 ${multipleSelection.value.length} 部，开始 AI 分析？`, '提示', { confirmButtonText: '开始' })
  const task = async (chunk: TagItem[]) => {
    const res = await axios.post(`${API_URL}/api/ai_batch`, { ...config, item_ids: chunk.map(i=>i.id) })
    chunk.forEach(r => { if(res.data.results[r.id]) { r.suggested_tags = res.data.results[r.id]; r.status = '✅批量' } })
    return chunk.length
  }
  runBatchQueue(chunkArray(multipleSelection.value, 4), task, 4, '批量AI')
}

const batchSave = async () => {
  if (!multipleSelection.value.length) return ElMessage.warning('请先勾选')
  await ElMessageBox.confirm(`确定写入 ${multipleSelection.value.length} 部？`, '提示', { confirmButtonText: '写入' })
  const task = async (row: TagItem) => {
    if (row.suggested_tags.length) acceptAllAi(row)
    await saveTags(row); return 1
  }
  runBatchQueue(multipleSelection.value.map(r=>[r]), async(c)=>await task(c[0]), 2, '批量写入')
}

const stopBatch = () => { isBatchRunning.value = false; ElMessage.info('停止中...') }
</script>

<template>
  <div class="tag-manager-page">
    <!-- ==================== 统一吸顶页头 ==================== -->
    <header class="cinema-header">
      <div class="cinema-header-title-group">
        <div class="cinema-header-title-row">
          <div class="header-icon-well" aria-hidden="true">
            <Clapperboard :size="17" />
          </div>
          <h2 class="cinema-title">标签管理</h2>
          <span v-if="tableData.length" class="cinema-pill cinema-nums">
            {{ filteredTableData.length }} / {{ tableData.length }} 项
          </span>
        </div>
        <p class="cinema-subtitle">按媒体库筛选条目、AI 智能生成标签并同步写入 Emby</p>
      </div>

      <div class="cinema-header-actions header-search-wrap">
        <div class="search-box">
          <Search class="search-icon" :size="15" />
          <input
            v-model="searchTerm"
            type="text"
            placeholder="搜索剧名并回车..."
            class="search-input"
            :disabled="isBatchRunning"
            @keyup.enter="searchItems"
          />
        </div>
      </div>
    </header>

    <!-- ==================== 主内容容器 ==================== -->
    <div class="tag-content">
      <!-- 工具筛选条 -->
      <section class="cinema-toolbar control-toolbar" aria-label="媒体库加载与筛选">
        <!-- 媒体库组 -->
        <div class="tool-group">
          <span class="tool-label">
            <Database :size="13" />
            <span>媒体库</span>
          </span>
          <el-select
            v-model="selectedLib"
            placeholder="请选择媒体库"
            class="lib-select"
            :disabled="isBatchRunning"
          >
            <el-option v-for="l in libraries" :key="l.Id" :label="l.Name" :value="l.Id" />
          </el-select>
          <button
            type="button"
            class="cinema-btn cinema-btn--primary"
            :disabled="isBatchRunning"
            @click="loadItems(false)"
          >
            <Database :size="14" />
            <span>加载 50 条</span>
          </button>
          <button
            type="button"
            class="cinema-btn"
            :disabled="loading || isBatchRunning"
            @click="loadItems(true)"
          >
            <Loader2 v-if="loading" :size="14" class="animate-spin" />
            <Check v-else :size="14" />
            <span>全部</span>
          </button>
        </div>

        <div class="toolbar-divider" aria-hidden="true"></div>

        <!-- 筛选组 -->
        <div class="tool-group filter-group">
          <span class="tool-label">
            <SlidersHorizontal :size="13" />
            <span>筛选</span>
          </span>
          <el-select v-model="filterStatus" class="status-select" :disabled="isBatchRunning">
            <el-option label="全部状态" value="all" />
            <el-option label="无标签" value="no" />
            <el-option label="有标签" value="yes" />
          </el-select>
          <el-select
            v-model="filterYear"
            filterable
            clearable
            placeholder="年份"
            class="year-select"
            :disabled="isBatchRunning"
          >
            <template #prefix><Calendar :size="13" /></template>
            <el-option v-for="y in uniqueYears" :key="y" :label="y" :value="y" />
          </el-select>
          <el-select
            v-model="filterTag"
            filterable
            clearable
            placeholder="按标签筛选"
            class="tag-select"
            :disabled="isBatchRunning"
          >
            <el-option v-for="t in uniqueTags" :key="t" :label="t" :value="t" />
          </el-select>
        </div>
      </section>

      <!-- ==================== 批量操作条 ==================== -->
      <transition name="el-zoom-in-top">
        <div v-if="multipleSelection.length > 0 || isBatchRunning" class="cinema-panel batch-bar">
          <div class="batch-bar-inner">
            <div v-if="!isBatchRunning" class="batch-info cinema-nums">
              <span class="batch-check-badge">
                <Check :size="13" />
              </span>
              <span>已选 <b>{{ multipleSelection.length }}</b> 项</span>
            </div>
            <div v-else class="batch-info is-running cinema-mono">
              <Loader2 :size="15" class="animate-spin" />
              <span>{{ currentBatchAction }} · {{ batchProgress.finished }} / {{ batchProgress.total }}</span>
              <span class="cinema-pill cinema-pill--success cinema-nums">成功 {{ batchProgress.success }}</span>
              <span v-if="batchProgress.fail > 0" class="cinema-pill cinema-pill--danger cinema-nums">
                失败 {{ batchProgress.fail }}
              </span>
            </div>

            <div class="batch-btns">
              <button
                v-if="isBatchRunning"
                type="button"
                class="cinema-btn cinema-btn--danger"
                @click="stopBatch"
              >
                停止
              </button>
              <template v-else>
                <button type="button" class="cinema-btn ai-btn" @click="batchAnalyze">
                  <Sparkles :size="14" />
                  <span>AI 分析</span>
                </button>
                <button type="button" class="cinema-btn save-btn" @click="batchSave">
                  <Download :size="14" />
                  <span>写入 Emby</span>
                </button>
              </template>
            </div>
          </div>

          <div v-if="isBatchRunning" class="batch-progress-track">
            <div
              class="batch-progress-fill"
              :style="{ width: Math.round((batchProgress.finished / Math.max(batchProgress.total, 1)) * 100) + '%' }"
            ></div>
          </div>
        </div>
      </transition>

      <!-- ==================== 媒体标签卡片列表 ==================== -->
      <div v-loading="loading" class="card-list">
        <article
          v-for="row in pagedTableData"
          :key="row.id"
          class="cinema-card tag-card"
          :class="{ 'is-selected': isSelected(row) }"
        >
          <!-- 头部行：Checkbox + 标题 + 年份 + 状态 -->
          <div class="card-header-row">
            <button
              type="button"
              class="card-check"
              :class="{ 'is-checked': isSelected(row) }"
              :aria-pressed="isSelected(row)"
              :aria-label="`选择 ${row.name}`"
              @click.stop="toggleSelect(row)"
            >
              <Check v-if="isSelected(row)" :size="12" :stroke-width="3" />
            </button>

            <h3 class="card-title">{{ row.name }}</h3>
            <span v-if="row.year" class="card-year cinema-mono">{{ row.year }}</span>

            <span
              v-if="row.status"
              class="cinema-pill card-status cinema-mono"
              :class="
                row.status.includes('失败') || row.status.includes('错误')
                  ? 'cinema-pill--danger'
                  : row.status.includes('存') || row.status.includes('批量') || row.status.includes('生成')
                    ? 'cinema-pill--success'
                    : 'cinema-pill--primary'
              "
            >
              {{ row.status }}
            </span>
          </div>

          <!-- 当前标签区 -->
          <div class="card-tags-row">
            <span class="row-label">标签</span>
            <span v-for="tag in row.editing_tags" :key="tag" class="tag-chip">
              <span>{{ tag }}</span>
              <button
                type="button"
                class="tag-close"
                aria-label="移除标签"
                @click.stop="removeTag(row, tag)"
              >
                &times;
              </button>
            </span>

            <el-input
              v-if="row.inputVisible"
              v-model="row.inputValue"
              size="small"
              class="tag-inline-input"
              placeholder="输入标签"
              @blur="addTagInput(row)"
              @keyup.enter="addTagInput(row)"
            />
            <button
              v-else
              type="button"
              class="tag-add-btn"
              title="添加标签"
              aria-label="添加标签"
              :disabled="isBatchRunning"
              @click.stop="row.inputVisible = true"
            >
              <Plus :size="13" />
            </button>
          </div>

          <!-- AI 建议区 -->
          <div v-if="row.suggested_tags && row.suggested_tags.length" class="card-ai-row">
            <span class="ai-label">
              <Sparkles :size="12" />
              <span>AI 建议</span>
            </span>
            <button
              v-for="tag in row.suggested_tags"
              :key="tag"
              type="button"
              class="tag-ai"
              @click.stop="acceptAiTag(row, tag)"
            >
              + {{ tag }}
            </button>
            <button type="button" class="ai-link" @click.stop="acceptAllAi(row)">
              全收
            </button>
          </div>

          <!-- 底部操作区 -->
          <div class="card-actions">
            <button
              v-if="!row.suggested_tags || !row.suggested_tags.length"
              type="button"
              class="cinema-btn card-action-btn ai-btn"
              :disabled="row.analyzing || isBatchRunning"
              @click.stop="generateAI(row, false)"
            >
              <Loader2 v-if="row.analyzing" :size="13" class="animate-spin" />
              <Sparkles v-else :size="13" />
              <span>{{ row.analyzing ? '分析中…' : 'AI 分析' }}</span>
            </button>
            <span v-else class="ai-suggested-hint cinema-nums">
              <Sparkles :size="13" class="ai-hint-icon" />
              <span>{{ row.suggested_tags.length }} 条建议</span>
              <button
                type="button"
                class="ai-link ai-recalc"
                :disabled="row.analyzing || isBatchRunning"
                @click.stop="generateAI(row, true)"
              >
                <RefreshCw :size="12" />
                <span>重算</span>
              </button>
            </span>

            <button
              type="button"
              class="cinema-btn card-action-btn save-btn"
              :disabled="row.saving || isBatchRunning"
              @click.stop="saveTags(row)"
            >
              <Loader2 v-if="row.saving" :size="13" class="animate-spin" />
              <Save v-else :size="13" />
              <span>保存</span>
            </button>
          </div>
        </article>

        <!-- 空状态 -->
        <div v-if="!loading && !tableData.length" class="cinema-panel empty-state">
          <div class="empty-icon-well">
            <Clapperboard :size="28" />
          </div>
          <p class="empty-title">{{ selectedLib ? '暂无媒体条目' : '尚未选择媒体库' }}</p>
          <p class="empty-desc">
            {{ selectedLib ? '点击“加载 50 条”或“全部”，也可直接搜索剧名' : '请在上方选择一个 Emby 媒体库并加载条目' }}
          </p>
        </div>

        <!-- 筛选后无结果 -->
        <div v-else-if="!loading && tableData.length > 0 && !filteredTableData.length" class="cinema-panel empty-state">
          <div class="empty-icon-well">
            <SlidersHorizontal :size="24" />
          </div>
          <p class="empty-title">无匹配筛选结果</p>
          <p class="empty-desc">请调整状态、年份或标签筛选条件</p>
        </div>
      </div>

      <!-- ==================== 分页 ==================== -->
      <div v-if="filteredTableData.length > 0" class="pagination-bar">
        <el-pagination
          v-model:current-page="currentPage"
          v-model:page-size="pageSize"
          :page-sizes="[50, 100, 200]"
          layout="total, sizes, prev, pager, next"
          :total="filteredTableData.length"
          background
          small
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.tag-manager-page {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--bg-canvas);
}

.header-icon-well {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  color: var(--accent-primary);
  flex-shrink: 0;
}

/* ==================== 页头搜索框 ==================== */
.search-box {
  position: relative;
  display: flex;
  align-items: center;
  width: 240px;
  height: 34px;
}

.search-icon {
  position: absolute;
  left: 10px;
  color: var(--text-tertiary);
  pointer-events: none;
}

.search-input {
  width: 100%;
  height: 34px;
  padding: 0 12px 0 32px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-primary);
  font-size: 13px;
  outline: none;
  transition: border-color 0.16s ease, background-color 0.16s ease, box-shadow 0.16s ease;
}

.search-input::placeholder {
  color: var(--text-tertiary);
}

.search-input:hover:not(:disabled) {
  border-color: var(--border-hover);
}

.search-input:focus {
  background: var(--bg-active);
  border-color: var(--accent-primary);
  box-shadow: 0 0 0 3px var(--accent-primary-soft);
}

.search-input:disabled {
  opacity: 0.48;
  cursor: not-allowed;
}

/* ==================== 主内容容器 ==================== */
.tag-content {
  width: 100%;
  max-width: 1200px;
  margin: 0 auto;
  padding: 18px 24px 36px;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

/* ==================== 工具与筛选栏 ==================== */
.control-toolbar {
  gap: 10px 14px;
  padding: 12px 14px;
}

.tool-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.tool-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 500;
  color: var(--text-tertiary);
  white-space: nowrap;
  margin-right: 2px;
}

.toolbar-divider {
  width: 1px;
  height: 22px;
  background: var(--border-subtle);
  flex-shrink: 0;
}

.lib-select {
  width: 168px;
}

.status-select {
  width: 110px;
}

.year-select {
  width: 112px;
}

.tag-select {
  width: 148px;
}

/* ==================== 批量操作条 ==================== */
.batch-bar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 16px;
  border-color: var(--accent-primary-border);
  background: linear-gradient(180deg, rgba(94, 139, 255, 0.07), var(--bg-surface));
}

.batch-bar-inner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 16px;
}

.batch-info {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--text-secondary);
}

.batch-info b {
  color: var(--text-primary);
  font-weight: 600;
}

.batch-info.is-running {
  color: #FCD34D;
  font-size: 12.5px;
}

.batch-check-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: var(--radius-xs);
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
  color: #93B4FF;
}

.batch-btns {
  display: flex;
  align-items: center;
  gap: 8px;
}

.batch-progress-track {
  width: 100%;
  height: 4px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.06);
  overflow: hidden;
}

.batch-progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent-primary);
  transition: width 0.25s ease;
}

/* ==================== 按钮语义变体 ==================== */
.ai-btn {
  background: var(--accent-purple-soft);
  border-color: var(--accent-purple-border);
  color: #C4B5FD;
}

.ai-btn:hover:not(:disabled) {
  background: rgba(167, 139, 250, 0.2);
  border-color: rgba(167, 139, 250, 0.42);
  color: #DDD6FE;
}

.save-btn {
  background: var(--accent-green-soft);
  border-color: var(--accent-green-border);
  color: #6EE7B7;
}

.save-btn:hover:not(:disabled) {
  background: rgba(52, 211, 153, 0.2);
  border-color: rgba(52, 211, 153, 0.42);
  color: #A7F3D0;
}

.card-action-btn {
  height: 30px;
  padding: 0 11px;
  font-size: 12.5px;
}

/* ==================== 卡片列表 ==================== */
.card-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 240px;
}

.card-list :deep(.el-loading-mask) {
  background-color: rgba(10, 11, 14, 0.58);
  backdrop-filter: blur(2px);
  border-radius: var(--radius-lg);
}

.tag-card {
  display: flex;
  flex-direction: column;
  gap: 11px;
  padding: 15px 16px;
}

.tag-card.is-selected {
  border-color: var(--accent-primary-border);
  background: rgba(94, 139, 255, 0.06);
}

.tag-card.is-selected:hover {
  border-color: rgba(94, 139, 255, 0.42);
  background: rgba(94, 139, 255, 0.08);
}

/* 头部行 */
.card-header-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.card-check {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 5px;
  border: 1.5px solid var(--border-hover);
  background: var(--bg-elevated);
  color: #FFFFFF;
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.card-check:hover {
  border-color: var(--accent-primary);
}

.card-check.is-checked {
  background: var(--accent-primary);
  border-color: var(--accent-primary);
}

.card-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.01em;
  line-height: 1.35;
}

.card-year {
  font-size: 12px;
  color: var(--text-tertiary);
}

.card-status {
  margin-left: auto;
  font-size: 11px;
}

/* 当前标签区 */
.card-tags-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.row-label {
  font-size: 11.5px;
  font-weight: 500;
  color: var(--text-tertiary);
  margin-right: 2px;
}

.tag-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
  color: #93B4FF;
  font-size: 12px;
  font-weight: 500;
  line-height: 1.5;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.tag-chip:hover {
  background: rgba(94, 139, 255, 0.18);
  border-color: rgba(94, 139, 255, 0.4);
}

.tag-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: none;
  background: transparent;
  color: inherit;
  font-size: 14px;
  line-height: 1;
  opacity: 0.65;
  cursor: pointer;
  padding: 0;
  transition: opacity 0.15s ease, color 0.15s ease;
}

.tag-close:hover {
  opacity: 1;
  color: var(--accent-red);
}

.tag-add-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: var(--radius-xs);
  border: 1px dashed var(--border-hover);
  background: transparent;
  color: var(--text-tertiary);
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease, background-color 0.15s ease;
}

.tag-add-btn:hover:not(:disabled) {
  border-color: var(--border-strong);
  background: var(--bg-elevated);
  color: var(--text-primary);
}

.tag-add-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.tag-inline-input {
  width: 104px;
}

/* AI 建议区 */
.card-ai-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: rgba(167, 139, 250, 0.05);
  border: 1px solid rgba(167, 139, 250, 0.15);
}

.ai-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  font-weight: 500;
  color: #C4B5FD;
  margin-right: 2px;
}

.tag-ai {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  background: var(--accent-purple-soft);
  border: 1px solid var(--accent-purple-border);
  color: #C4B5FD;
  font-size: 12px;
  font-weight: 500;
  line-height: 1.5;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.tag-ai:hover {
  background: rgba(167, 139, 250, 0.22);
  border-color: rgba(167, 139, 250, 0.42);
  color: #EDE9FE;
}

.ai-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: none;
  background: transparent;
  padding: 2px 6px;
  border-radius: var(--radius-xs);
  font-size: 12px;
  font-weight: 500;
  color: #C4B5FD;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.ai-link:hover:not(:disabled) {
  background: rgba(167, 139, 250, 0.14);
  color: #EDE9FE;
}

.ai-link:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.ai-suggested-hint {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text-secondary);
}

.ai-hint-icon {
  color: var(--accent-purple);
}

.ai-recalc {
  color: var(--text-tertiary);
}

.ai-recalc:hover:not(:disabled) {
  background: rgba(251, 191, 36, 0.12);
  color: #FCD34D;
}

/* 底部操作区 */
.card-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 11px;
  border-top: 1px solid var(--border-subtle);
}

/* ==================== 空状态 ==================== */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 280px;
  padding: 40px 20px;
  text-align: center;
}

.empty-icon-well {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 56px;
  height: 56px;
  border-radius: var(--radius-lg);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  color: var(--text-tertiary);
  margin-bottom: 14px;
}

.empty-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
  margin-bottom: 4px;
}

.empty-desc {
  font-size: 13px;
  color: var(--text-tertiary);
}

/* ==================== 分页 ==================== */
.pagination-bar {
  display: flex;
  justify-content: center;
  padding-top: 8px;
}

/* ==================== 响应式 ==================== */
@media screen and (max-width: 768px) {
  .header-search-wrap {
    width: 100%;
  }

  .search-box {
    width: 100%;
  }

  .tag-content {
    padding: 14px 14px 28px;
    gap: 12px;
  }

  .control-toolbar {
    flex-direction: column;
    align-items: stretch;
  }

  .toolbar-divider {
    width: 100%;
    height: 1px;
  }

  .tool-group {
    width: 100%;
  }

  .lib-select,
  .status-select,
  .year-select,
  .tag-select {
    flex: 1 1 130px;
    width: auto;
  }

  .batch-bar-inner {
    flex-direction: column;
    align-items: stretch;
  }

  .batch-btns {
    width: 100%;
  }

  .batch-btns .cinema-btn {
    flex: 1;
  }

  .tag-card {
    padding: 13px;
  }
}
</style>
