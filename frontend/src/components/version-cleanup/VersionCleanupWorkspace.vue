<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { AlertTriangle, CheckSquare, Eye, Play, RefreshCw, Square, StopCircle } from 'lucide-vue-next'
import CleanupConfirmDialog from './CleanupConfirmDialog.vue'
import SeasonCleanupDrawer from './SeasonCleanupDrawer.vue'
import {
  formatBytes,
  vcRequest,
  type CleanupPlanResponse,
  type CleanupSeasonPlan,
  type FinalPreviewData,
  type LibrariesResponse,
} from './types'

const props = defineProps<{
  adminKey: string
  initialFilter?: { query?: string; tmdb_id?: number | null; season_number?: number | null } | null
}>()

const librariesInfo = ref<LibrariesResponse | null>(null)
const selectedLibraryId = ref('')
const filterCategory = ref('')
const filterYear = ref('')
const filterQuery = ref('')
const filterTmdbId = ref<number | null>(null)
const filterSeasonNumber = ref<number | null>(null)

const scanning = ref(false)
const activeScanId = ref('')
const failedDirs = ref<Array<{ path: string; error: string }>>([])

const plan = ref<CleanupPlanResponse | null>(null)
const listFilter = ref<'all' | 'cleanable' | 'multiple_complete' | 'all_incomplete' | 'completable' | 'manual_review'>('all')
const sortBy = ref('size')
const sortOrder = ref<'desc' | 'asc'>('desc')
const page = ref(1)

const selectedSeasonKeys = ref<Set<string>>(new Set())
const drawerVisible = ref(false)
const activeSeasonKey = ref('')
const confirmVisible = ref(false)
const confirmPreview = ref<FinalPreviewData | null>(null)

watch(() => props.initialFilter, (val) => {
  if (!val) return
  if (val.query !== undefined) filterQuery.value = val.query
  if (val.tmdb_id !== undefined) filterTmdbId.value = val.tmdb_id
  if (val.season_number !== undefined) filterSeasonNumber.value = val.season_number
}, { immediate: true, deep: true })

const activeLibrary = computed(() =>
  librariesInfo.value?.libraries.find(l => l.library_id === selectedLibraryId.value) || null
)

const activeSeason = computed<CleanupSeasonPlan | null>(() => {
  if (!plan.value || !activeSeasonKey.value) return null
  return plan.value.seasons.find(s => s.season_key === activeSeasonKey.value) || null
})

const selectedSeasonObjects = computed(() => {
  if (!plan.value) return []
  return plan.value.seasons.filter(s => selectedSeasonKeys.value.has(s.season_key))
})

const selectedStats = computed(() => {
  const seasons = selectedSeasonObjects.value
  const showSet = new Set(seasons.map(s => `${s.category}:${s.tmdb_id || s.show_title}`))
  return {
    shows: showSet.size,
    seasons: selectedSeasonKeys.value.size,
    versions: seasons.reduce((acc, s) => acc + s.versions.filter(v => ['delete_incomplete', 'eliminate_complete'].includes(v.recommendation)).length, 0),
    files: seasons.reduce((acc, s) => acc + s.stats.selected_delete_file_count, 0),
    bytes: seasons.reduce((acc, s) => acc + s.stats.selected_delete_bytes, 0),
  }
})

const statusLabelMap: Record<string, string> = {
  single_complete: '单一完整版',
  multiple_complete: '多个完整版',
  all_incomplete: '全部残缺',
  manual_review: '待人工核对',
}

async function loadLibraries() {
  try {
    const data = await vcRequest<LibrariesResponse>('/libraries')
    librariesInfo.value = data
    if (!selectedLibraryId.value && data.default_library_id) {
      selectedLibraryId.value = data.default_library_id
    }
    const scans = await vcRequest<{ items: any[] }>('/scans', { params: { limit: 1 } })
    const latest = scans.items?.[0]
    if (latest?.plan_id) {
      await loadPlan(latest.plan_id)
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '读取网盘根目录失败')
  }
}

async function startScan(forceRefresh = false) {
  if (!selectedLibraryId.value) {
    ElMessage.warning('请先明确选定本次扫描目标库')
    return
  }
  scanning.value = true
  failedDirs.value = []
  try {
    const res = await vcRequest<any>('/scans', {
      method: 'POST',
      data: {
        library_id: selectedLibraryId.value,
        category: filterCategory.value,
        year: filterYear.value,
        query: filterQuery.value,
        tmdb_id: filterTmdbId.value,
        season_number: filterSeasonNumber.value,
        force_refresh: forceRefresh,
        async_mode: false,
      },
    })
    activeScanId.value = res.scan_id
    failedDirs.value = res.failed_dirs || []
    selectedSeasonKeys.value = new Set()
    await loadPlan(res.plan_id)
    ElMessage.success(`只读扫描完成：共分析 ${res.summary?.season_count || 0} 季`)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '扫描失败')
  } finally {
    scanning.value = false
  }
}

async function cancelActiveScan() {
  if (!activeScanId.value) return
  await vcRequest(`/scans/${activeScanId.value}/cancel`, { method: 'POST' })
  scanning.value = false
  ElMessage.info('已请求取消扫描')
}

async function loadPlan(planId: string) {
  const data = await vcRequest<CleanupPlanResponse>(`/plans/${planId}`, {
    params: {
      filter_type: listFilter.value,
      sort_by: sortBy.value,
      sort_order: sortOrder.value,
      query: filterQuery.value,
      page: page.value,
      page_size: 50,
    },
  })
  plan.value = data
}

function toggleSeasonSelect(season: CleanupSeasonPlan) {
  if (!season.batch_eligible) return
  const next = new Set(selectedSeasonKeys.value)
  if (next.has(season.season_key)) next.delete(season.season_key)
  else next.add(season.season_key)
  selectedSeasonKeys.value = next
}

function selectCurrentPage() {
  if (!plan.value) return
  const next = new Set(selectedSeasonKeys.value)
  for (const s of plan.value.seasons) {
    if (s.batch_eligible) next.add(s.season_key)
  }
  selectedSeasonKeys.value = next
}

function selectAllFiltered() {
  if (!plan.value) return
  selectedSeasonKeys.value = new Set(plan.value.all_filtered_batch_keys || [])
}

function clearSelected() {
  selectedSeasonKeys.value = new Set()
}

function openDrawer(season: CleanupSeasonPlan) {
  activeSeasonKey.value = season.season_key
  drawerVisible.value = true
}

async function openFinalPreview(singleSeasonKey?: string) {
  if (!plan.value) return
  const keys = singleSeasonKey ? [singleSeasonKey] : Array.from(selectedSeasonKeys.value)
  if (!keys.length) {
    ElMessage.warning('请先选择至少一个可清理的季')
    return
  }
  try {
    const prev = await vcRequest<FinalPreviewData>(`/plans/${plan.value.plan_id}/preview`, {
      method: 'POST',
      data: {
        selected_season_keys: keys,
        execution_mode: plan.value.execution_mode || 'direct_delete',
      },
    })
    confirmPreview.value = prev
    confirmVisible.value = true
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '生成最终预览失败')
  }
}

async function handlePlanUpdated() {
  if (plan.value) await loadPlan(plan.value.plan_id)
}

async function handleExecuted() {
  selectedSeasonKeys.value = new Set()
  drawerVisible.value = false
  if (plan.value) await loadPlan(plan.value.plan_id)
}

onMounted(loadLibraries)
defineExpose({ startScan })
</script>

<template>
  <div class="vc-workspace">
    <!-- 根目录与账号识别区 -->
    <section class="cinema-panel scope-card">
      <div class="scope-top">
        <div class="scope-meta">
          <strong>本次清理目标库</strong>
          <span v-if="librariesInfo?.account_key" class="cinema-pill cinema-mono">账号 {{ librariesInfo.account_key }}</span>
          <span v-if="librariesInfo?.requires_explicit_selection" class="cinema-pill cinema-pill--warning">
            检测到多个根目录配置，请核对目标库（仅修改选定目录内文件）
          </span>
          <span v-if="librariesInfo?.root_uncertain" class="cinema-pill cinema-pill--danger">根目录未明确，仅允许查看</span>
        </div>
        <div class="scope-controls">
          <select v-model="selectedLibraryId" class="cinema-select" aria-label="选择目标媒体库">
            <option v-for="lib in librariesInfo?.libraries || []" :key="lib.library_id" :value="lib.library_id">
              {{ lib.label }} · {{ lib.root_path }}
            </option>
          </select>
          <select v-model="filterCategory" class="cinema-select" aria-label="按分类筛选">
            <option value="">全部分类（国产剧/综艺）</option>
            <option value="国产剧">国产剧</option>
            <option value="综艺">综艺</option>
          </select>
          <input v-model="filterYear" class="cinema-input cinema-nums" placeholder="年份" style="width: 88px" />
          <input v-model="filterQuery" class="cinema-input" placeholder="剧名或 TMDB ID" style="min-width: 170px" @keyup.enter="startScan(false)" />
          <button type="button" class="cinema-btn cinema-btn--primary" :disabled="scanning || !activeLibrary?.valid" @click="startScan(false)">
            <Play :size="14" /><span>开始只读扫描</span>
          </button>
          <button type="button" class="cinema-btn" :disabled="scanning || !activeLibrary?.valid" @click="startScan(true)">
            <RefreshCw :size="14" /><span>强制刷新</span>
          </button>
          <button v-if="scanning" type="button" class="cinema-btn cinema-btn--danger" @click="cancelActiveScan">
            <StopCircle :size="14" /><span>取消</span>
          </button>
        </div>
      </div>
      <div v-if="failedDirs.length" class="failed-box">
        <AlertTriangle :size="14" />
        <span>扫描存在 {{ failedDirs.length }} 个失败目录（未视为缺集，已暂停对应季清理）：{{ failedDirs.map(d => d.path).join('；') }}</span>
      </div>
    </section>

    <!-- 统计指标区（明确注明重叠口径） -->
    <section v-if="plan" class="stats-grid">
      <div class="cinema-stat"><span class="st-k">剧集 / 季数</span><strong class="cinema-nums">{{ plan.summary.show_count }} / {{ plan.summary.season_count }}</strong></div>
      <div class="cinema-stat"><span class="st-k">可直接清理</span><strong class="cinema-nums ok">{{ plan.summary.cleanable_seasons }} 季</strong></div>
      <div class="cinema-stat"><span class="st-k">全部缺集</span><strong class="cinema-nums warn">{{ plan.summary.all_incomplete_seasons }} 季</strong></div>
      <div class="cinema-stat"><span class="st-k">多个完整版本</span><strong class="cinema-nums">{{ plan.summary.multiple_complete_seasons }} 季</strong></div>
      <div class="cinema-stat"><span class="st-k">待确认 / 异常</span><strong class="cinema-nums danger">{{ plan.summary.manual_review_seasons }} 季</strong></div>
      <div class="cinema-stat">
        <span class="st-k">选中待移除体积</span>
        <strong class="cinema-nums">{{ formatBytes(plan.summary.selected_delete_bytes) }}</strong>
        <small class="cinema-nums">残缺 {{ formatBytes(plan.summary.incomplete_delete_bytes) }} · 完整淘汰 {{ formatBytes(plan.summary.complete_eliminate_bytes) }}</small>
      </div>
    </section>
    <p v-if="plan?.summary?.overlap_note" class="overlap-note">{{ plan.summary.overlap_note }}</p>

    <!-- 筛选与排序条 -->
    <section v-if="plan" class="cinema-toolbar filter-bar">
      <div class="chip-group">
        <button
          v-for="item in [
            { k: 'all', l: '全部' },
            { k: 'cleanable', l: '可直接清理' },
            { k: 'multiple_complete', l: '多个完整版本' },
            { k: 'all_incomplete', l: '全部缺集' },
            { k: 'completable', l: '可补齐' },
            { k: 'manual_review', l: '异常/待确认' },
          ]"
          :key="item.k"
          type="button"
          class="chip-btn"
          :class="{ active: listFilter === item.k }"
          @click="listFilter = item.k as any; page = 1; loadPlan(plan.plan_id)"
        >
          {{ item.l }}
        </button>
      </div>
      <div class="sort-group">
        <select v-model="sortBy" class="cinema-select" @change="loadPlan(plan.plan_id)">
          <option value="size">按待移除容量</option>
          <option value="incomplete_count">按残缺版本数</option>
          <option value="missing_count">按缺集数</option>
          <option value="version_count">按版本数</option>
          <option value="title">按剧名</option>
        </select>
        <select v-model="sortOrder" class="cinema-select" @change="loadPlan(plan.plan_id)">
          <option value="desc">降序</option>
          <option value="asc">升序</option>
        </select>
      </div>
    </section>

    <!-- 结果表 -->
    <section v-if="plan" class="cinema-panel table-wrap">
      <div v-if="!plan.seasons.length" class="empty-table">当前筛选条件下暂无匹配季记录</div>
      <div v-else class="season-rows">
        <div
          v-for="s in plan.seasons"
          :key="s.season_key"
          class="season-row"
          :class="{ selected: selectedSeasonKeys.has(s.season_key) }"
        >
          <button
            type="button"
            class="row-check"
            :disabled="!s.batch_eligible"
            :title="s.batch_eligible ? '勾选加入批量清理' : '异常/受保护/全残缺项不默认加入批量执行'"
            @click="toggleSeasonSelect(s)"
          >
            <CheckSquare v-if="selectedSeasonKeys.has(s.season_key)" :size="16" />
            <Square v-else :size="16" />
          </button>

          <div class="row-main" @click="openDrawer(s)">
            <div class="row-title">
              <strong>{{ s.show_title }}</strong>
              <span class="cinema-pill cinema-mono">S{{ String(s.season_number ?? 0).padStart(2, '0') }}</span>
              <span class="cinema-pill">{{ s.category }}</span>
              <span class="cinema-pill" :class="s.season_status === 'single_complete' || s.season_status === 'multiple_complete' ? 'cinema-pill--success' : s.season_status === 'all_incomplete' ? 'cinema-pill--warning' : 'cinema-pill--danger'">
                {{ statusLabelMap[s.season_status] || s.season_status }}
              </span>
              <span v-if="s.protected" class="cinema-pill cinema-pill--danger">受保护</span>
              <span v-if="s.has_tie_manual_review" class="cinema-pill cinema-pill--warning">同分待手选</span>
            </div>
            <div class="row-meta cinema-nums">
              <span>预期 {{ s.baseline.expected_count }} 单元</span>
              <span>完整 {{ s.stats.complete_version_count }} 版 · 残缺 {{ s.stats.incomplete_version_count }} 版</span>
              <span>待移除 {{ s.stats.selected_delete_file_count }} 文件 ({{ formatBytes(s.stats.selected_delete_bytes) }})</span>
            </div>
          </div>

          <div class="row-actions">
            <button type="button" class="cinema-btn" @click="openDrawer(s)">
              <Eye :size="14" /><span>详情与改选</span>
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- 底部批量操作栏（明确区分本页全选与全部筛选结果） -->
    <section v-if="plan" class="cinema-panel bottom-bar">
      <div class="bottom-left">
        <button type="button" class="cinema-btn" @click="selectCurrentPage">全选本页可清理项</button>
        <button type="button" class="cinema-btn" @click="selectAllFiltered">
          全选全部筛选结果 ({{ plan.all_filtered_batch_keys.length }})
        </button>
        <button v-if="selectedSeasonKeys.size" type="button" class="cinema-btn" @click="clearSelected">清空已选</button>
        <span class="bottom-stats cinema-nums">
          已选 {{ selectedStats.shows }} 剧 / {{ selectedStats.seasons }} 季 / {{ selectedStats.files }} 文件 · {{ formatBytes(selectedStats.bytes) }}
        </span>
      </div>
      <div class="bottom-right">
        <button type="button" class="cinema-btn cinema-btn--primary" :disabled="!selectedSeasonKeys.size" @click="openFinalPreview()">
          批量最终预览与确认
        </button>
      </div>
    </section>

    <SeasonCleanupDrawer
      v-model:visible="drawerVisible"
      :plan="plan"
      :season="activeSeason"
      :admin-key="adminKey"
      @updated="handlePlanUpdated"
      @open-confirm="openFinalPreview"
    />

    <CleanupConfirmDialog
      v-model:visible="confirmVisible"
      :preview="confirmPreview"
      :admin-key="adminKey"
      @executed="handleExecuted"
    />
  </div>
</template>

<style scoped>
.vc-workspace { display: flex; flex-direction: column; gap: 12px; }
.scope-card { padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; }
.scope-top { display: flex; flex-direction: column; gap: 10px; }
.scope-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13.5px; color: var(--text-primary); }
.scope-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.cinema-input, .cinema-select {
  height: 34px; padding: 0 10px; border-radius: var(--radius-sm);
  border: 1px solid var(--border-default); background: var(--bg-elevated);
  color: var(--text-primary); font-size: 13px; max-width: 100%;
}
.failed-box { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border-radius: var(--radius-xs); background: var(--accent-yellow-soft); border: 1px solid var(--accent-yellow-border); color: #FCD34D; font-size: 12px; }
.stats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(165px, 1fr)); gap: 10px; }
.st-k { display: block; font-size: 11.5px; color: var(--text-tertiary); margin-bottom: 4px; }
.stats-grid strong { display: block; font-size: 18px; color: var(--text-primary); }
.stats-grid strong.ok { color: #6EE7B7; }
.stats-grid strong.warn { color: #FCD34D; }
.stats-grid strong.danger { color: #FCA5A5; }
.stats-grid small { display: block; margin-top: 3px; font-size: 11px; color: var(--text-tertiary); }
.overlap-note { font-size: 12px; color: var(--text-tertiary); }
.filter-bar { justify-content: space-between; }
.chip-group, .sort-group { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.chip-btn {
  padding: 5px 11px; border-radius: var(--radius-xs); border: 1px solid var(--border-default);
  background: var(--bg-elevated); color: var(--text-secondary); font-size: 12.5px; cursor: pointer;
}
.chip-btn.active { background: var(--accent-primary-soft); border-color: var(--accent-primary-border); color: #93B4FF; font-weight: 600; }
.table-wrap { overflow: hidden; }
.empty-table { padding: 36px; text-align: center; color: var(--text-tertiary); font-size: 13px; }
.season-rows { display: flex; flex-direction: column; }
.season-row {
  display: flex; align-items: center; gap: 12px; padding: 12px 16px;
  border-bottom: 1px solid var(--border-subtle); transition: background-color 0.14s ease;
}
.season-row:last-child { border-bottom: none; }
.season-row:hover { background: rgba(255, 255, 255, 0.025); }
.season-row.selected { background: var(--accent-primary-soft); }
.row-check { background: transparent; border: none; color: var(--accent-primary); cursor: pointer; padding: 4px; flex-shrink: 0; }
.row-check:disabled { opacity: 0.3; cursor: not-allowed; color: var(--text-faint); }
.row-main { flex: 1; min-width: 0; cursor: pointer; display: flex; flex-direction: column; gap: 4px; }
.row-title { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 14px; color: var(--text-primary); }
.row-meta { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 12px; color: var(--text-secondary); }
.row-actions { flex-shrink: 0; }
.bottom-bar {
  position: sticky; bottom: 0; z-index: 15; padding: 12px 16px;
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
}
.bottom-left, .bottom-right { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.bottom-stats { font-size: 12.5px; color: var(--text-secondary); }
@media (max-width: 768px) {
  .season-row { flex-wrap: wrap; }
  .row-actions { width: 100%; display: flex; justify-content: flex-end; }
}
</style>
