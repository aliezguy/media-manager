<script setup lang="ts">
import { ref, reactive, computed, watch, onMounted, onUnmounted } from 'vue'
import { Search, Refresh, PictureFilled, MagicStick, User, Brush } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

// 演员信息（后端 /api/actors 返回项）
interface Actor {
  name: string
  local_image_path?: string
  image_url?: string
  tmdb_id?: number | string
  douban_celebrity_id?: number | string
  overview?: string
  birth_date?: string
  birth_place?: string
  update_time?: string
  source?: string
}

// ==================== 状态 ====================
const actors = ref<Actor[]>([])
const total = ref(0)
const loading = ref(false)
const searchQuery = ref('')
const filterStatus = ref('')
const currentPage = ref(1)
const pageSize = ref(24)
const refreshingActor = ref<string | null>(null) // 正在刷新的演员名

// ==================== 批量修复状态 ====================
const repairTaskId = ref('')
const repairing = ref(false)
const repairDialogVisible = ref(false)
const repairTaskPercent = ref(0)
const repairTaskMessage = ref('')
const repairTaskDone = ref(false)
let _repairTimer: ReturnType<typeof setInterval> | null = null

// ==================== 无效头像清洗状态 ====================
const cleanupLoading = ref(false) // 校验/清理无效头像 进行中

// ==================== 图片加载失败集合 ====================
// 加载失败的演员名 → 从「头像」降级为「科技缺省图」
const brokenImages = reactive(new Set<string>())

// ==================== 筛选选项 ====================
const filterOptions = [
  { label: '全部', value: '' },
  { label: '本地有图', value: 'true' },
  { label: '本地无图', value: 'false' },
]

// ==================== 计算属性 ====================
const hasActiveSearch = computed(() => searchQuery.value.trim() !== '')

// ==================== 数据获取 ====================
const fetchActors = async () => {
  loading.value = true
  try {
    const params = new URLSearchParams()
    params.set('page', String(currentPage.value))
    params.set('page_size', String(pageSize.value))
    if (searchQuery.value.trim()) {
      params.set('search', searchQuery.value.trim())
    }
    if (filterStatus.value) {
      params.set('has_local_image', filterStatus.value)
    }

    const res = await fetch(`/api/actors?${params.toString()}`)
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    actors.value = data.items || []
    total.value = data.total || 0
    brokenImages.clear() // 新数据到达 → 允许之前裂图重试加载
  } catch (e) {
    ElMessage.error('获取演员列表失败: ' + (e instanceof Error ? e.message : String(e)))
    actors.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

// ==================== 搜索/筛选变化时重置到第一页 ====================
watch([searchQuery, filterStatus], () => {
  currentPage.value = 1
  fetchActors()
})

watch(currentPage, () => {
  fetchActors()
})

// ==================== 刷新单个演员 ====================
const refreshActor = async (actorName: string) => {
  if (refreshingActor.value) return // 防止重复点击
  refreshingActor.value = actorName
  try {
    const res = await fetch(`/api/actors/${encodeURIComponent(actorName)}/refresh`, {
      method: 'POST',
    })
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }))
      throw new Error(err.detail || `HTTP ${res.status}`)
    }
    const data = await res.json()
    ElMessage.success(data.message || `'${actorName}' 刷新成功`)
    // 刷新当前列表
    await fetchActors()
  } catch (e) {
    ElMessage.error(`刷新失败: ${e instanceof Error ? e.message : String(e)}`)
  } finally {
    refreshingActor.value = null
  }
}

// ==================== 一键批量修复 ====================
const stopRepairPolling = () => {
  if (_repairTimer) { clearInterval(_repairTimer); _repairTimer = null }
}

const startRepairPolling = (taskId: string) => {
  stopRepairPolling()
  repairTaskDone.value = false
  repairTaskPercent.value = 0
  _repairTimer = setInterval(async () => {
    try {
      const res = await fetch(`/api/tasks/${taskId}`)
      if (!res.ok) return
      const s = await res.json()
      repairTaskMessage.value = s.message || ''

      if (s.status === 'completed') {
        stopRepairPolling()
        repairTaskDone.value = true
        repairTaskPercent.value = 100
        ElMessage.success(s.message || '批量修复完成')
        await fetchActors()
        setTimeout(() => {
          if (repairDialogVisible.value) repairDialogVisible.value = false
        }, 2000)
      } else if (s.status === 'error' || s.status === 'failed') {
        stopRepairPolling()
        repairTaskDone.value = true
        repairDialogVisible.value = false
        ElMessage.error(`批量修复异常终止: ${s.message || '未知错误'}`)
        await fetchActors()
      } else {
        repairTaskPercent.value = s.total > 0
          ? Math.min(99, Math.floor((s.current / s.total) * 100))
          : 0
      }
    } catch (e) {
      stopRepairPolling()
      repairTaskDone.value = true
      repairTaskMessage.value = '无法获取任务进度（网络异常），请手动关闭窗口'
    }
  }, 1000)
}

const closeRepairDialog = () => {
  stopRepairPolling()
  repairDialogVisible.value = false
}

const handleRepairMissing = async () => {
  if (repairing.value) return
  repairing.value = true
  try {
    const res = await fetch('/api/actors/repair_missing', { method: 'POST' })
    const data = await res.json()
    if (!data.task_id) {
      // 没有需要修复的
      ElMessage.info(data.message || '无需修复')
      return
    }
    repairTaskId.value = data.task_id
    repairDialogVisible.value = true
    startRepairPolling(data.task_id)
  } catch (e) {
    ElMessage.error(`启动批量修复失败: ${e instanceof Error ? e.message : String(e)}`)
  } finally {
    repairing.value = false
  }
}

// ==================== 一键清洗无效头像 ====================
const handleCleanupImages = async () => {
  if (cleanupLoading.value) return
  // 深色二次确认弹窗
  try {
    await ElMessageBox.confirm(
      '将扫描全部演员的本地头像文件，<br/>对「数据库有记录但物理文件已丢失 / 空文件」的脏数据进行清除。<br/><span style="color:#fbbf24">此操作不可撤销，清除后相关演员将进入「待更新」状态。</span>',
      '⚠️ 校验 / 清理无效头像',
      {
        confirmButtonText: '确认清洗',
        cancelButtonText: '取消',
        type: 'warning',
        dangerouslyUseHTMLString: true,
        customClass: 'cleanup-confirm',
        confirmButtonClass: 'el-button--danger',
      }
    )
  } catch {
    return // 用户取消
  }

  cleanupLoading.value = true
  try {
    const res = await fetch('/api/actors/cleanup_images', { method: 'POST' })
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }))
      throw new Error(err.detail || `HTTP ${res.status}`)
    }
    const data = await res.json()
    if (data.cleaned_count > 0) {
      ElMessage.warning(
        `已清洗 ${data.cleaned_count} 条无效头像` +
        (data.empty_file_count ? `（含 ${data.empty_file_count} 个空文件）` : '') +
        `，共检查 ${data.total_checked} 位演员`
      )
    } else {
      ElMessage.success(`共检查 ${data.total_checked} 位演员，头像全部有效 ✅`)
    }
    await fetchActors() // 刷新列表 → brokenImages 清空 → 裂图重试 / 标签复位
  } catch (e) {
    ElMessage.error(`清洗失败: ${e instanceof Error ? e.message : String(e)}`)
  } finally {
    cleanupLoading.value = false
  }
}

// ==================== 图片 URL 拼接 + 高科技缺省图 ====================
// ★ WebDAV 代理仅认 tmdb 三段式地址（首字/名-tmdb-id/folder.*），旧格式回退静态挂载
const WEBDAV_TMDB_RE = /^[^/]+\/[^/]+-tmdb-\d+\/[^/]+$/
const getAvatarUrl = (actor: Actor) => {
  // L1: 本地图片 — WebDAV 代理优先（缓存优先 + TMDB 兜底），仅 tmdb 三段式路径走代理
  if (actor.local_image_path) {
    if (WEBDAV_TMDB_RE.test(actor.local_image_path)) {
      return '/api/webdav-image/people?path=' + encodeURIComponent(actor.local_image_path)
    }
    // 旧格式路径代理不认 → 回退静态挂载 /people/...
    return `/people/${actor.local_image_path}`
  }
  // L2: 外部直链 (豆瓣/TMDB/Emby)
  if (actor.image_url) {
    return actor.image_url
  }
  // L3: 无任何图片源 → 渲染科技缺省图
  return ''
}

// 是否有可用头像：有图片来源 且 未加载失败
const hasAvatar = (actor: Actor) => {
  if (brokenImages.has(actor.name)) return false
  return !!(actor.local_image_path || actor.image_url)
}

// 图片加载失败（404/跨域/超时）→ 降级为科技缺省图
const handleImageError = (name: string) => {
  brokenImages.add(name)
}

// 本地是否有已下载的头像文件
const hasLocalImage = (actor: Actor) => {
  return !!(actor.local_image_path && actor.local_image_path.trim() !== '')
}

// 是否有可用的图片来源（本地路径 或 外部直链）
const hasImageSource = (actor: Actor) => {
  return !!(actor.local_image_path || actor.image_url)
}

// 状态药丸三态: has(本地已存·绿) / broken(缺头像·黄) / no(需更新·红)
// 只有当 图片来源有效 && 图片加载成功 && 本地文件真实存在 时才允许显示「本地已存」
const pillState = (actor: Actor): 'has' | 'broken' | 'no' => {
  // 无任何图片来源 → 需更新
  if (!hasImageSource(actor)) return 'no'
  // 图片加载失败 (404/跨域/超时) → 立刻剥夺「本地已存」，降级为「缺头像」
  if (brokenImages.has(actor.name)) return 'broken'
  // 唯一允许显示「本地已存」的场景
  return hasLocalImage(actor) ? 'has' : 'no'
}

const pillLabel = (actor: Actor) => {
  const s = pillState(actor)
  if (s === 'has') return '本地已存'
  if (s === 'broken') return '缺头像'
  return '需更新'
}

// ==================== 底部信息排版 ====================
// 左侧 ID 主标识：TMDB → 豆瓣；无 ID 时留空（由 v-if 隐藏）
const idLabel = (actor: Actor) => {
  if (actor.tmdb_id) return `TMDB ${actor.tmdb_id}`
  if (actor.douban_celebrity_id) return `豆瓣 ${actor.douban_celebrity_id}`
  return ''
}

// ==================== 生命周期 ====================
onMounted(() => {
  fetchActors()
})

onUnmounted(() => {
  stopRepairPolling()
})
</script>

<template>
  <div class="actor-library">
    <!-- ========== 吸顶页头 ========== -->
    <header class="cinema-header">
      <div class="cinema-header-title-group">
        <div class="cinema-header-title-row">
          <h1 class="cinema-title">演员库</h1>
          <span class="cinema-pill cinema-nums">
            共 {{ total }} 位
          </span>
        </div>
        <p class="cinema-subtitle">管理演职员肖像与元数据，支持本地头像校验与缺失补全</p>
      </div>

      <div class="cinema-header-actions">
        <button
          type="button"
          class="cinema-btn actor-action-warn"
          :disabled="cleanupLoading"
          @click="handleCleanupImages"
        >
          <el-icon :class="{ 'is-spinning': cleanupLoading }">
            <Brush />
          </el-icon>
          <span>{{ cleanupLoading ? '清洗中...' : '校验/清理无效头像' }}</span>
        </button>

        <button
          type="button"
          class="cinema-btn cinema-btn--primary"
          :disabled="repairing"
          @click="handleRepairMissing"
        >
          <el-icon :class="{ 'is-spinning': repairing }">
            <MagicStick />
          </el-icon>
          <span>{{ repairing ? '修复中...' : '一键修复空数据' }}</span>
        </button>
      </div>
    </header>

    <!-- ========== 主内容区 ========== -->
    <div class="actor-content">
      <!-- 筛选工具条 -->
      <div class="cinema-toolbar actor-toolbar">
        <div class="toolbar-filters">
          <el-input
            v-model="searchQuery"
            placeholder="搜索演员名..."
            clearable
            class="search-input"
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>

          <el-select
            v-model="filterStatus"
            placeholder="筛选状态"
            class="filter-select"
          >
            <el-option
              v-for="opt in filterOptions"
              :key="opt.value"
              :label="opt.label"
              :value="opt.value"
            />
          </el-select>
        </div>

        <div class="toolbar-summary cinema-nums">
          <span>当前列表</span>
          <strong class="summary-count">{{ total }}</strong>
          <span>位演员</span>
        </div>
      </div>

      <!-- 肖像卡片画廊 -->
      <div v-loading="loading" class="card-grid-wrapper">
        <template v-if="actors.length > 0">
          <div class="card-grid">
            <article
              v-for="actor in actors"
              :key="actor.name"
              class="actor-card"
            >
              <!-- 肖像区：2:3 影院海报比例 -->
              <div class="avatar-area">
                <!-- 顶部柔暗渐变，确保悬浮控件在亮色背景照片上清晰可读 -->
                <div class="avatar-top-scrim" aria-hidden="true"></div>

                <!-- 状态药丸（左上角） -->
                <span
                  class="status-pill"
                  :class="`status-${pillState(actor)}`"
                >
                  <span class="status-dot"></span>
                  {{ pillLabel(actor) }}
                </span>

                <!-- 刷新按钮（右上角悬浮） -->
                <el-tooltip content="强制刷新演员信息" placement="top">
                  <button
                    type="button"
                    class="refresh-btn"
                    :disabled="refreshingActor === actor.name"
                    aria-label="强制刷新演员信息"
                    @click.stop="refreshActor(actor.name)"
                  >
                    <el-icon :class="{ 'is-spinning': refreshingActor === actor.name }">
                      <Refresh />
                    </el-icon>
                  </button>
                </el-tooltip>

                <!-- 有图：真实肖像 -->
                <img
                  v-if="hasAvatar(actor)"
                  :src="getAvatarUrl(actor)"
                  :alt="actor.name"
                  class="avatar-img"
                  loading="lazy"
                  referrerpolicy="no-referrer"
                  @error="handleImageError(actor.name)"
                />

                <!-- 无图 / 加载失败：沉静黑曜石肖像占位 -->
                <div v-else class="avatar-fallback">
                  <div class="fallback-emblem">
                    <el-icon :size="36" class="fallback-icon">
                      <User />
                    </el-icon>
                  </div>
                  <span class="fallback-caption">暂无肖像</span>
                </div>

                <!-- 底部影院暗部过渡遮罩：肖像平滑融入卡片信息区 -->
                <div class="avatar-scrim" aria-hidden="true"></div>
              </div>

              <!-- 信息区：四层排版，所有卡片底部对齐 -->
              <div class="info-section">
                <!-- 第一层：演员名 -->
                <h2 class="actor-name" :title="actor.name">{{ actor.name }}</h2>

                <!-- 第二层：生日 & 出生地 -->
                <p
                  v-if="actor.birth_date || actor.birth_place"
                  class="actor-meta cinema-nums"
                  :title="[actor.birth_date, actor.birth_place].filter(Boolean).join(' · ')"
                >
                  <template v-if="actor.birth_date">{{ actor.birth_date }}</template>
                  <template v-if="actor.birth_date && actor.birth_place"> · </template>
                  <template v-if="actor.birth_place">{{ actor.birth_place }}</template>
                </p>

                <!-- 第三层：人物简介 -->
                <p
                  v-if="actor.overview"
                  class="actor-bio"
                  :title="actor.overview"
                >
                  {{ actor.overview }}
                </p>

                <!-- 尾部沉底：ID + 数据源 -->
                <div class="meta-row">
                  <span
                    v-if="idLabel(actor)"
                    class="meta-id cinema-mono"
                    :title="idLabel(actor)"
                  >
                    {{ idLabel(actor) }}
                  </span>
                  <span v-if="actor.source" class="source-tag cinema-mono">
                    {{ actor.source }}
                  </span>
                </div>
              </div>
            </article>
          </div>
        </template>

        <!-- 空状态 -->
        <div v-else-if="!loading" class="empty-state cinema-panel">
          <div class="empty-icon-wrap">
            <el-icon :size="28"><PictureFilled /></el-icon>
          </div>
          <p v-if="hasActiveSearch" class="empty-title">
            没有找到匹配 “<strong>{{ searchQuery }}</strong>” 的演员
          </p>
          <p v-else class="empty-title">暂无演员数据</p>
          <p v-if="!hasActiveSearch" class="empty-desc">
            请先在「媒体信息汉化」中同步演职员数据
          </p>
        </div>
      </div>

      <!-- ========== 底部分页 ========== -->
      <footer v-if="total > pageSize" class="pagination-bar">
        <el-pagination
          v-model:current-page="currentPage"
          :page-size="pageSize"
          :total="total"
          layout="prev, pager, next, total"
        />
      </footer>
    </div>

    <!-- ========== 批量修复进度对话框 ========== -->
    <el-dialog
      v-model="repairDialogVisible"
      title="一键批量修复元数据"
      width="480px"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      :show-close="true"
      @close="closeRepairDialog"
    >
      <div class="repair-dialog-body">
        <div class="repair-status-header">
          <span class="repair-status-label">
            {{ repairTaskDone ? (repairTaskPercent === 100 ? '修复完成' : '任务已结束') : '正在执行修复任务' }}
          </span>
          <span class="repair-percent cinema-mono">{{ repairTaskPercent }}%</span>
        </div>

        <el-progress
          :percentage="repairTaskPercent"
          :show-text="false"
          :stroke-width="8"
          :status="repairTaskDone ? (repairTaskPercent === 100 ? 'success' : 'exception') : ''"
          class="repair-progress"
        />

        <div class="repair-message">
          {{ repairTaskMessage || '正在初始化批量修复任务...' }}
        </div>
      </div>

      <template #footer>
        <div class="repair-dialog-footer">
          <button
            type="button"
            class="cinema-btn cinema-btn--primary"
            @click="closeRepairDialog"
          >
            {{ repairTaskDone ? '关闭' : '后台运行 / 关闭' }}
          </button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* ==================== 页面容器 ==================== */
.actor-library {
  min-height: 100%;
  background-color: var(--bg-canvas);
  color: var(--text-primary);
}

.actor-content {
  padding: 18px 24px 32px;
  display: flex;
  flex-direction: column;
  gap: 20px;
}

/* ==================== 页头警示操作按钮 ==================== */
.actor-action-warn {
  background: var(--accent-yellow-soft);
  border-color: var(--accent-yellow-border);
  color: #FCD34D;
}

.actor-action-warn:hover:not(:disabled) {
  background: rgba(251, 191, 36, 0.18);
  border-color: rgba(251, 191, 36, 0.38);
  color: #FDE68A;
}

/* ==================== 筛选工具条 ==================== */
.actor-toolbar {
  justify-content: space-between;
  gap: 12px 16px;
}

.toolbar-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  flex: 1;
  min-width: 0;
}

.search-input {
  width: 280px;
}

.filter-select {
  width: 140px;
}

.toolbar-summary {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
  font-size: 12.5px;
  color: var(--text-tertiary);
  white-space: nowrap;
  padding-right: 2px;
}

.summary-count {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

/* ==================== 肖像卡片画廊 ==================== */
.card-grid-wrapper {
  min-height: 420px;
}

.card-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px;
}

@media (min-width: 640px) {
  .card-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (min-width: 768px) {
  .card-grid {
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 20px;
  }
}

@media (min-width: 1024px) {
  .card-grid {
    grid-template-columns: repeat(5, minmax(0, 1fr));
  }
}

@media (min-width: 1536px) {
  .card-grid {
    grid-template-columns: repeat(6, minmax(0, 1fr));
  }
}

/* ==================== 单张演员肖像卡片 ==================== */
.actor-card {
  position: relative;
  display: flex;
  flex-direction: column;
  background: var(--bg-surface);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--specular-top), 0 4px 16px -6px rgba(0, 0, 0, 0.48);
  overflow: hidden;
  transition:
    transform 0.24s cubic-bezier(0.22, 1, 0.36, 1),
    border-color 0.2s ease,
    box-shadow 0.24s ease;
  will-change: transform;
}

.actor-card:hover {
  transform: scale(1.02);
  border-color: var(--border-hover);
  box-shadow: var(--specular-top), 0 16px 32px -12px rgba(0, 0, 0, 0.7);
}

/* ---- 2:3 肖像画框 ---- */
.avatar-area {
  position: relative;
  width: 100%;
  aspect-ratio: 2 / 3;
  overflow: hidden;
  background: var(--bg-subtle);
}

.avatar-img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center 20%;
}

/* 顶部柔暗遮罩，提升状态胶囊与刷新按钮对比度 */
.avatar-top-scrim {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  height: 54px;
  background: linear-gradient(to bottom, rgba(10, 11, 14, 0.56) 0%, transparent 100%);
  pointer-events: none;
  z-index: 1;
}

/* 底部暗部过渡遮罩：肖像平滑衔接至卡片信息区 */
.avatar-scrim {
  position: absolute;
  bottom: 0;
  left: 0;
  right: 0;
  height: 44%;
  background: linear-gradient(
    to top,
    var(--bg-surface) 0%,
    rgba(19, 22, 29, 0.78) 26%,
    rgba(19, 22, 29, 0.28) 58%,
    transparent 100%
  );
  pointer-events: none;
  z-index: 1;
}

/* 沉静黑曜石缺省肖像占位 */
.avatar-fallback {
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding-bottom: 18px;
  background:
    radial-gradient(circle at 50% 38%, rgba(255, 255, 255, 0.04) 0%, transparent 62%),
    linear-gradient(165deg, #1B1F29 0%, #13161D 58%, #0E1015 100%);
}

.fallback-emblem {
  width: 68px;
  height: 68px;
  border-radius: var(--radius-full);
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(255, 255, 255, 0.03);
  border: 1px solid var(--border-subtle);
  box-shadow: var(--specular-top);
}

.fallback-icon {
  color: var(--text-faint);
}

.fallback-caption {
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.06em;
  color: var(--text-tertiary);
  user-select: none;
}

/* ---- 左上角状态胶囊（克制半透明黑曜石，去霓虹光晕） ---- */
.status-pill {
  position: absolute;
  top: 10px;
  left: 10px;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  font-size: 11px;
  font-weight: 500;
  line-height: 1.5;
  background: rgba(10, 11, 14, 0.72);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid var(--border-default);
}

.status-dot {
  width: 5px;
  height: 5px;
  border-radius: var(--radius-full);
  flex-shrink: 0;
}

.status-has {
  border-color: var(--accent-green-border);
  color: #A7F3D0;
}

.status-has .status-dot {
  background-color: var(--accent-green);
}

.status-broken {
  border-color: var(--accent-yellow-border);
  color: #FDE68A;
}

.status-broken .status-dot {
  background-color: var(--accent-yellow);
}

.status-no {
  border-color: var(--accent-red-border);
  color: #FECACA;
}

.status-no .status-dot {
  background-color: var(--accent-red);
}

/* ---- 右上角悬浮刷新按钮 ---- */
.refresh-btn {
  position: absolute;
  top: 10px;
  right: 10px;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: rgba(10, 11, 14, 0.72);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  color: var(--text-primary);
  cursor: pointer;
  opacity: 0;
  transform: translateY(-3px);
  transition:
    opacity 0.18s ease,
    transform 0.18s ease,
    background-color 0.16s ease,
    border-color 0.16s ease,
    color 0.16s ease;
}

.actor-card:hover .refresh-btn,
.actor-card:focus-within .refresh-btn {
  opacity: 1;
  transform: translateY(0);
}

.refresh-btn:hover:not(:disabled) {
  background: var(--bg-active);
  border-color: var(--border-hover);
  color: #93B4FF;
}

.refresh-btn:disabled {
  opacity: 1;
  transform: translateY(0);
  cursor: wait;
  color: #93B4FF;
}

/* ---- 卡片信息区 ---- */
.info-section {
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  flex: 1;
  padding: 2px 13px 12px;
  margin-top: -18px;
  min-width: 0;
}

.actor-name {
  font-size: 14.5px;
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: -0.01em;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.actor-meta {
  margin-top: 3px;
  font-size: 11px;
  line-height: 1.4;
  color: var(--text-tertiary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.actor-bio {
  margin-top: 8px;
  margin-bottom: 6px;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--text-secondary);
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.meta-row {
  margin-top: auto;
  padding-top: 9px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border-top: 1px solid var(--border-subtle);
}

.meta-id {
  font-size: 10.5px;
  color: var(--text-tertiary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.source-tag {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: 5px;
  font-size: 9.5px;
  font-weight: 500;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
  color: #93B4FF;
}

/* ==================== 空状态 ==================== */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 64px 24px;
  text-align: center;
}

.empty-icon-wrap {
  width: 56px;
  height: 56px;
  border-radius: var(--radius-lg);
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  color: var(--text-tertiary);
  margin-bottom: 4px;
}

.empty-title {
  font-size: 14px;
  color: var(--text-secondary);
  line-height: 1.5;
}

.empty-title strong {
  color: var(--text-primary);
  font-weight: 600;
}

.empty-desc {
  font-size: 12.5px;
  color: var(--text-tertiary);
}

/* ==================== 底部分页 ==================== */
.pagination-bar {
  display: flex;
  justify-content: center;
  padding-top: 20px;
  margin-top: 4px;
  border-top: 1px solid var(--border-subtle);
}

.pagination-bar :deep(.el-pagination) {
  gap: 4px;
}

.pagination-bar :deep(.el-pagination__total) {
  margin-left: 10px;
  font-size: 12.5px;
  color: var(--text-tertiary);
}

/* ==================== 批量修复进度弹窗 ==================== */
.repair-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.repair-status-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.repair-status-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
}

.repair-percent {
  font-size: 13px;
  font-weight: 600;
  color: var(--accent-primary);
}

.repair-progress :deep(.el-progress-bar__outer) {
  background-color: var(--bg-active);
  border-radius: var(--radius-full);
}

.repair-progress :deep(.el-progress-bar__inner) {
  border-radius: var(--radius-full);
}

.repair-message {
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--text-secondary);
  min-height: 44px;
}

.repair-dialog-footer {
  display: flex;
  justify-content: flex-end;
}

/* ==================== 清洗确认弹窗（ElMessageBox 挂载于 body） ==================== */
:global(.cleanup-confirm) {
  background: var(--bg-surface) !important;
  border: 1px solid var(--border-default) !important;
  border-radius: var(--radius-xl) !important;
  box-shadow: var(--shadow-lg) !important;
}

:global(.cleanup-confirm .el-message-box__title) {
  color: var(--text-primary);
  font-weight: 600;
  letter-spacing: -0.01em;
}

:global(.cleanup-confirm .el-message-box__content) {
  color: var(--text-secondary);
  font-size: 13.5px;
  line-height: 1.6;
}

/* ==================== 图标旋转动画 ==================== */
.is-spinning {
  animation: spin 0.8s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

/* ==================== 移动端响应式 ==================== */
@media (max-width: 768px) {
  .actor-content {
    padding: 14px 14px 24px;
    gap: 14px;
  }

  .actor-toolbar {
    flex-direction: column;
    align-items: stretch;
    padding: 10px 12px;
  }

  .toolbar-filters {
    width: 100%;
  }

  .search-input,
  .filter-select {
    width: 100%;
  }

  .toolbar-summary {
    justify-content: flex-end;
  }

  .card-grid {
    gap: 12px;
  }

  .refresh-btn {
    opacity: 1;
    transform: none;
  }

  .info-section {
    padding: 2px 10px 10px;
  }

  .actor-name {
    font-size: 13.5px;
  }
}
</style>
