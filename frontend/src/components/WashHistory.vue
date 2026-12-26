<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import { History, RefreshCw, Trash2, Clock, ChevronLeft, ChevronRight } from 'lucide-vue-next'

// 站点选项（/api/resources 的 sites 返回项）
interface SiteOption {
  id: string | number
  name: string
}

// 洗版执行参数（wash_params，字段均可选）
interface WashParams {
  scheme?: string
  filter_groups?: string[]
  downloader?: string
  quality?: string
  sites?: Array<string | number>
}

// 订阅任务历史记录（/api/history 返回项）
interface WashHistoryItem {
  id: number
  name: string
  season?: number
  tmdb_id?: number
  status: string
  wash_type: string
  created_at: string
  wash_params?: WashParams
  message?: string
}

const API_URL = ''
const historyData = ref<WashHistoryItem[]>([])
const loading = ref(false)
const siteOptions = ref<SiteOption[]>([])

// ==================== 客户端分页（纯 UI，不改变后端数据结构） ====================
const pageSize = 20
const page = ref(1)
const total = computed(() => historyData.value.length)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const pagedData = computed(() => {
  const start = (page.value - 1) * pageSize
  return historyData.value.slice(start, start + pageSize)
})
// 页码集合（含省略号，最多 7 个）
const pageNumbers = computed(() => {
  const n = totalPages.value
  if (n <= 7) return Array.from({ length: n }, (_, i) => i + 1)
  const set = new Set([1, n, page.value])
  for (let i = page.value - 1; i <= page.value + 1; i++) {
    if (i > 1 && i < n) set.add(i)
  }
  return [...set].sort((a, b) => a - b)
})
// 数据减少时钳制页码
watch(totalPages, (n) => {
  if (page.value > n) page.value = n
})

const fetchHistory = async () => {
  loading.value = true
  try {
    const res = await axios.get(`${API_URL}/api/history`)
    historyData.value = res.data
    page.value = 1
  } catch (e) {
    ElMessage.error('获取历史记录失败')
  } finally {
    loading.value = false
  }
}

const clearHistory = async () => {
  try {
    await ElMessageBox.confirm('确定要清空所有记录吗？', '提示', { type: 'warning' })
    await axios.delete(`${API_URL}/api/history`)
    historyData.value = []
    page.value = 1
    ElMessage.success('已清空')
  } catch {}
}

const formatDate = (dateStr: string) => {
  const d = new Date(dateStr)
  return d.toLocaleString()
}

const fetchResources = async () => {
  try {
    const res = await axios.get(`${API_URL}/api/resources`)
    if (res.data && res.data.sites) {
      siteOptions.value = res.data.sites
    }
  } catch (e) {
    console.error('获取站点列表失败', e)
  }
}

const formatSiteNames = (siteIds: Array<string | number>) => {
  if (!siteIds || !Array.isArray(siteIds) || siteIds.length === 0) return ''
  const names = siteIds.map(id => {
    const found = siteOptions.value.find(s => String(s.id) === String(id))
    return found ? found.name : id
  })
  return names.join(' / ')
}

onMounted(() => {
  fetchHistory()
  fetchResources()
})
</script>

<template>
  <div class="wash-history-page">
    <!-- ==================== 统一吸顶页头 ==================== -->
    <header class="cinema-header">
      <div class="cinema-header-title-group">
        <div class="cinema-header-title-row">
          <div class="header-icon-well" aria-hidden="true">
            <History :size="17" />
          </div>
          <h2 class="cinema-title">订阅任务历史</h2>
          <span class="cinema-pill cinema-nums">共 {{ total }} 条</span>
        </div>
        <p class="cinema-subtitle">完结洗版与新增订阅配置的执行记录及参数明细</p>
      </div>

      <div class="cinema-header-actions">
        <button
          type="button"
          class="cinema-icon-btn"
          :disabled="loading"
          title="刷新历史记录"
          aria-label="刷新历史记录"
          @click="fetchHistory"
        >
          <RefreshCw :size="15" :class="{ spin: loading }" />
        </button>
        <button
          type="button"
          class="cinema-btn cinema-btn--danger"
          :disabled="loading || !total"
          @click="clearHistory"
        >
          <Trash2 :size="14" />
          <span>清空</span>
        </button>
      </div>
    </header>

    <!-- ==================== 自然滚动内容区 ==================== -->
    <div class="wash-content" v-loading="loading">
      <!-- 空状态 -->
      <div v-if="!loading && !total" class="cinema-panel empty-state">
        <div class="empty-icon-well">
          <History :size="28" />
        </div>
        <p class="empty-title">暂无执行记录</p>
        <p class="empty-desc">触发完结洗版或新增订阅配置后，执行日志将显示在此处</p>
      </div>

      <!-- 历史日志卡片列表 -->
      <div v-else class="history-list">
        <article
          v-for="row in pagedData"
          :key="row.id"
          class="cinema-card history-card"
          :class="{ 'is-failed': row.status !== 'success' }"
        >
          <div
            class="status-rail"
            :class="row.status === 'success' ? 'is-success' : 'is-danger'"
            aria-hidden="true"
          ></div>

          <div class="history-card-body">
            <!-- 标题与状态行 -->
            <div class="history-top-row">
              <div class="history-meta-main">
                <h3 class="history-name">{{ row.name }}</h3>
                <span v-if="row.season != null" class="season-badge cinema-mono">
                  S{{ row.season }}
                </span>
                <span v-if="row.tmdb_id" class="tmdb-id cinema-mono">
                  TMDB {{ row.tmdb_id }}
                </span>
              </div>

              <div class="history-badges">
                <span
                  class="cinema-pill"
                  :class="row.status === 'success' ? 'cinema-pill--success' : 'cinema-pill--danger'"
                >
                  <span class="status-dot" aria-hidden="true"></span>
                  {{ row.status === 'success' ? '成功' : '失败' }}
                </span>
                <span
                  class="cinema-pill"
                  :class="row.wash_type === 'complete'
                    ? 'cinema-pill--warning'
                    : row.wash_type === 'new_sub'
                      ? 'cinema-pill--primary'
                      : ''"
                >
                  {{ row.wash_type === 'complete' ? '完结洗版' : row.wash_type === 'new_sub' ? '新增配置' : '未知' }}
                </span>
              </div>
            </div>

            <!-- 时间戳 -->
            <div class="history-time cinema-mono">
              <Clock :size="12" />
              <span>{{ formatDate(row.created_at) }}</span>
            </div>

            <!-- 执行参数 -->
            <div
              v-if="
                row.wash_params && (
                  row.wash_params.scheme ||
                  row.wash_params.filter_groups?.length ||
                  row.wash_params.downloader ||
                  row.wash_params.quality ||
                  row.wash_params.sites?.length
                )
              "
              class="param-chips"
            >
              <span v-if="row.wash_params.scheme" class="p-chip p-scheme">
                <span class="p-key">策略</span>{{ row.wash_params.scheme }}
              </span>
              <span v-if="row.wash_params.filter_groups?.length" class="p-chip p-filter">
                <span class="p-key">规则</span>{{ row.wash_params.filter_groups.join(', ') }}
              </span>
              <span v-if="row.wash_params.downloader" class="p-chip p-downloader">
                <span class="p-key">下载器</span>{{ row.wash_params.downloader }}
              </span>
              <span v-if="row.wash_params.quality" class="p-chip p-quality">
                <span class="p-key">画质</span>{{ row.wash_params.quality }}
              </span>
              <span v-if="row.wash_params.sites?.length" class="p-chip p-sites">
                <span class="p-key">站点</span>{{ formatSiteNames(row.wash_params.sites) }}
              </span>
            </div>

            <!-- 执行消息 -->
            <div
              v-if="row.message"
              class="history-message"
              :class="{ 'is-error': row.status !== 'success' }"
            >
              {{ row.message }}
            </div>
          </div>
        </article>
      </div>

      <!-- ==================== 底部分页条 ==================== -->
      <footer v-if="total > 0" class="history-footer">
        <span class="footer-summary cinema-nums">
          共 {{ total }} 条 · 第 {{ page }} / {{ totalPages }} 页
        </span>

        <nav class="pager-group" aria-label="历史记录分页">
          <button
            type="button"
            class="pager-btn"
            :disabled="page <= 1"
            title="上一页"
            aria-label="上一页"
            @click="page--"
          >
            <ChevronLeft :size="15" />
          </button>

          <template v-for="(p, i) in pageNumbers" :key="p">
            <span v-if="i > 0 && p - pageNumbers[i - 1] > 1" class="pager-ellipsis">…</span>
            <button
              type="button"
              class="pager-btn cinema-nums"
              :class="{ 'is-active': p === page }"
              @click="page = p"
            >
              {{ p }}
            </button>
          </template>

          <button
            type="button"
            class="pager-btn"
            :disabled="page >= totalPages"
            title="下一页"
            aria-label="下一页"
            @click="page++"
          >
            <ChevronRight :size="15" />
          </button>
        </nav>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.wash-history-page {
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

/* ==================== 内容容器 ==================== */
.wash-content {
  width: 100%;
  max-width: 1160px;
  margin: 0 auto;
  padding: 20px 24px 36px;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.wash-content :deep(.el-loading-mask) {
  background-color: rgba(10, 11, 14, 0.58);
  backdrop-filter: blur(2px);
}

/* ==================== 空状态 ==================== */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 320px;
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

/* ==================== 日志卡片列表 ==================== */
.history-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.history-card {
  position: relative;
  display: flex;
  align-items: stretch;
  overflow: hidden;
}

.history-card.is-failed {
  border-color: rgba(248, 113, 113, 0.2);
}

.history-card.is-failed:hover {
  border-color: rgba(248, 113, 113, 0.34);
}

.status-rail {
  width: 3px;
  flex-shrink: 0;
  opacity: 0.85;
}

.status-rail.is-success {
  background: var(--accent-green);
}

.status-rail.is-danger {
  background: var(--accent-red);
}

.history-card-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 16px;
}

.history-top-row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px 12px;
}

.history-meta-main {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.history-name {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.01em;
  line-height: 1.35;
}

.season-badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: var(--radius-xs);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  font-size: 11.5px;
  font-weight: 500;
  color: var(--text-secondary);
}

.tmdb-id {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.history-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: currentColor;
}

/* ==================== 时间戳 ==================== */
.history-time {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--text-tertiary);
}

/* ==================== 执行参数标签 ==================== */
.param-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding-top: 2px;
}

.p-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1.5;
  white-space: nowrap;
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-secondary);
}

.p-key {
  opacity: 0.68;
  font-weight: 400;
}

.p-scheme {
  background: var(--accent-yellow-soft);
  border-color: var(--accent-yellow-border);
  color: #FCD34D;
}

.p-filter {
  background: rgba(255, 255, 255, 0.04);
  border-color: var(--border-default);
  color: var(--text-secondary);
}

.p-downloader {
  background: var(--accent-green-soft);
  border-color: var(--accent-green-border);
  color: #6EE7B7;
}

.p-quality {
  background: var(--accent-red-soft);
  border-color: var(--accent-red-border);
  color: #FCA5A5;
}

.p-sites {
  background: var(--accent-purple-soft);
  border-color: var(--accent-purple-border);
  color: #C4B5FD;
}

/* ==================== 执行消息 ==================== */
.history-message {
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-secondary);
  word-break: break-word;
  padding-top: 4px;
  border-top: 1px solid var(--border-subtle);
}

.history-message.is-error {
  color: #FCA5A5;
  background: rgba(248, 113, 113, 0.07);
  border: 1px solid var(--accent-red-border);
  border-radius: var(--radius-sm);
  padding: 8px 10px;
}

/* ==================== 分页条 ==================== */
.history-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 16px;
  margin-top: 4px;
  border-top: 1px solid var(--border-subtle);
}

.footer-summary {
  font-size: 12.5px;
  color: var(--text-tertiary);
}

.pager-group {
  display: flex;
  align-items: center;
  gap: 5px;
}

.pager-ellipsis {
  padding: 0 4px;
  font-size: 12px;
  color: var(--text-faint);
}

.pager-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 32px;
  height: 32px;
  padding: 0 8px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.pager-btn:hover:not(:disabled):not(.is-active) {
  background: var(--bg-active);
  border-color: var(--border-hover);
  color: var(--text-primary);
}

.pager-btn.is-active {
  background: var(--accent-primary-soft);
  border-color: var(--accent-primary-border);
  color: #93B4FF;
  font-weight: 600;
}

.pager-btn:disabled {
  opacity: 0.38;
  cursor: not-allowed;
}

/* ==================== 动画 & 响应式 ==================== */
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.spin {
  animation: spin 1s linear infinite;
}

@media (max-width: 768px) {
  .wash-content {
    padding: 14px 14px 28px;
  }

  .history-card-body {
    padding: 12px 13px;
  }

  .history-footer {
    flex-direction: column;
    align-items: stretch;
  }

  .pager-group {
    justify-content: center;
    flex-wrap: wrap;
  }

  .footer-summary {
    text-align: center;
  }
}

@media (prefers-reduced-motion: reduce) {
  .spin,
  .cinema-card,
  .pager-btn {
    animation: none !important;
    transition: none !important;
  }
}
</style>
