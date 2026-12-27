<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  CheckSquare,
  ChevronLeft,
  ChevronRight,
  Download,
  Eye,
  FileClock,
  Play,
  RefreshCw,
  Square,
  StopCircle,
} from 'lucide-vue-next'
import CleanupConfirmDialog from './CleanupConfirmDialog.vue'
import SeasonCleanupDrawer from './SeasonCleanupDrawer.vue'
import {
  formatBytes,
  vcRequest,
  type CleanupPlanResponse,
  type CleanupSeasonPlan,
  type FinalPreviewData,
  type LibrariesResponse,
  type OrganizeNavigationContext,
  type ScanRecordItem,
  type SelectionSummaryResponse,
} from './types'

const props = withDefaults(defineProps<{
  adminKey: string
  initialFilter?: { query?: string; tmdb_id?: number | null; season_number?: number | null } | null
  directoryContext?: OrganizeNavigationContext | null
  defaultLibraryId?: string
  defaultCategory?: string
  standaloneMode?: boolean
}>(), {
  initialFilter: null,
  directoryContext: null,
  defaultLibraryId: '',
  defaultCategory: '',
  standaloneMode: false,
})

const emit = defineEmits<{
  (e: 'mutated'): void
  (e: 'resolved-library', info: { root_path: string; label: string }): void
  (e: 'open-records', tab?: 'tasks' | 'logs' | 'scans'): void
  (e: 'return-to-directory'): void
}>()

const librariesInfo = ref<LibrariesResponse | null>(null)
const selectedLibraryId = ref('')
const filterCategory = ref(props.defaultCategory || '')
const filterYear = ref('')
const filterQuery = ref('')
const filterTmdbId = ref<number | null>(null)
const filterSeasonNumber = ref<number | null>(null)

const scanning = ref(false)
const activeScanId = ref('')
const scanStatus = ref('')
const scanProgress = ref<{ scanned: number; total: number }>({ scanned: 0, total: 0 })
const scanError = ref('')
const failedDirs = ref<Array<{ path: string; error: string }>>([])

const plan = ref<CleanupPlanResponse | null>(null)
const planExecutedReadOnly = ref(false)
const lastExecResult = ref<any>(null)

const listFilter = ref<'all' | 'cleanable' | 'multiple_complete' | 'all_incomplete' | 'completable' | 'manual_review'>('all')
const sortBy = ref('size')
const sortOrder = ref<'desc' | 'asc'>('desc')
const page = ref(1)
const PAGE_SIZE = 50

const selectedSeasonKeys = ref<Set<string>>(new Set())
const summaryLoading = ref(false)
const selectionSummary = ref<SelectionSummaryResponse | null>(null)

const drawerVisible = ref(false)
const activeSeasonKey = ref('')
const confirmVisible = ref(false)
const confirmPreview = ref<FinalPreviewData | null>(null)

// 单调请求序号：用于丢弃切换目录/退出范围后的迟到响应（防竞态覆盖）
let requestSeq = 0
let summarySeq = 0
let pollTimer: ReturnType<typeof setTimeout> | null = null

const isDirectoryLocked = computed(() => Boolean(props.directoryContext))

const activeLibrary = computed(() =>
  librariesInfo.value?.libraries.find(l => l.library_id === selectedLibraryId.value) || null
)

const totalPages = computed(() =>
  Math.max(1, Math.ceil((plan.value?.total || 0) / PAGE_SIZE))
)

const activeSeason = computed<CleanupSeasonPlan | null>(() => {
  if (!plan.value || !activeSeasonKey.value) return null
  return plan.value.seasons.find(s => s.season_key === activeSeasonKey.value) || null
})

const selectedSeasonObjects = computed(() => {
  if (!plan.value) return []
  return plan.value.seasons.filter(s => selectedSeasonKeys.value.has(s.season_key))
})

const fallbackVisibleStats = computed(() => {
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

const displayedSelectedStats = computed(() => selectionSummary.value || fallbackVisibleStats.value)

const scanButtonLabel = computed(() => {
  if (props.directoryContext) {
    const ctx = props.directoryContext
    if (ctx.scopeKind === 'season' && ctx.seasonNumber !== null) {
      return `开始只读扫描（S${String(ctx.seasonNumber).padStart(2, '0')} 全部版本）`
    }
    if (ctx.scopeKind === 'shows') {
      return `开始只读扫描（${ctx.scopePaths.length} 部剧）`
    }
    if (ctx.scopeKind === 'years') {
      return `开始只读扫描（${ctx.scopePaths.length} 个年份）`
    }
    return `开始只读扫描（整个${ctx.category}分类）`
  }
  if (props.standaloneMode) {
    const parts = [filterCategory.value || '全部分类']
    if (filterYear.value) parts.push(`${filterYear.value}年`)
    if (filterQuery.value) parts.push(`「${filterQuery.value}」`)
    return `开始只读扫描（${parts.join(' · ')}）`
  }
  return '开始只读扫描'
})

const statusLabelMap: Record<string, string> = {
  single_complete: '单一完整版',
  multiple_complete: '多个完整版',
  all_incomplete: '全部残缺',
  manual_review: '待人工核对',
}

function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

function resetActiveWorkspaceState() {
  stopPolling()
  requestSeq += 1
  summarySeq += 1
  scanning.value = false
  activeScanId.value = ''
  scanStatus.value = ''
  scanProgress.value = { scanned: 0, total: 0 }
  scanError.value = ''
  failedDirs.value = []
  plan.value = null
  planExecutedReadOnly.value = false
  lastExecResult.value = null
  page.value = 1
  listFilter.value = 'all'
  selectedSeasonKeys.value = new Set()
  selectionSummary.value = null
  summaryLoading.value = false
  drawerVisible.value = false
  activeSeasonKey.value = ''
  confirmVisible.value = false
  confirmPreview.value = null
}

function applyDirectoryContext(ctx: OrganizeNavigationContext | null) {
  resetActiveWorkspaceState()
  if (ctx) {
    selectedLibraryId.value = ctx.libraryId
    filterCategory.value = ctx.category || '国产剧'
    filterYear.value = ctx.year || ''
    // 目录模式不自动附带剧名模糊查询，避免精确路径被二次过滤
    filterQuery.value = ''
    filterTmdbId.value = ctx.tmdbId ?? null
    filterSeasonNumber.value = ctx.seasonNumber ?? null
  } else {
    if (props.defaultLibraryId && librariesInfo.value?.libraries.some(l => l.library_id === props.defaultLibraryId)) {
      selectedLibraryId.value = props.defaultLibraryId
    } else if (librariesInfo.value?.default_library_id) {
      selectedLibraryId.value = librariesInfo.value.default_library_id
    }
    filterCategory.value = props.defaultCategory || ''
    filterYear.value = ''
    filterQuery.value = ''
    filterTmdbId.value = null
    filterSeasonNumber.value = null
  }
}

watch(() => props.initialFilter, (val) => {
  if (!val || props.directoryContext) return
  if (val.query !== undefined) filterQuery.value = val.query
  if (val.tmdb_id !== undefined) filterTmdbId.value = val.tmdb_id
  if (val.season_number !== undefined) filterSeasonNumber.value = val.season_number
}, { immediate: true, deep: true })

watch(() => props.directoryContext, (ctx, prev) => {
  if (ctx === prev) return
  applyDirectoryContext(ctx || null)
})

watch(activeLibrary, (lib) => {
  if (lib) {
    emit('resolved-library', { root_path: lib.root_path, label: lib.label })
  }
}, { immediate: true })

// 跨页选中项统计：以服务端 selection-summary 为准，计算中显式提示
watch(selectedSeasonKeys, async (keysSet) => {
  const keys = Array.from(keysSet)
  summarySeq += 1
  const mySeq = summarySeq
  if (!plan.value || !keys.length) {
    summaryLoading.value = false
    selectionSummary.value = {
      plan_id: plan.value?.plan_id || '',
      shows: 0,
      seasons: 0,
      versions: 0,
      files: 0,
      bytes: 0,
    }
    return
  }
  summaryLoading.value = true
  try {
    const res = await vcRequest<SelectionSummaryResponse>(`/plans/${plan.value.plan_id}/selection-summary`, {
      method: 'POST',
      data: { selected_season_keys: keys },
    })
    if (mySeq !== summarySeq) return
    if (res && typeof res.seasons === 'number' && typeof res.files === 'number') {
      selectionSummary.value = res
    } else {
      selectionSummary.value = null
    }
  } catch {
    if (mySeq !== summarySeq) return
    // 兼容旧后端或精简 Mock
    selectionSummary.value = null
  } finally {
    if (mySeq === summarySeq) summaryLoading.value = false
  }
})

async function loadLibraries() {
  const mySeq = ++requestSeq
  try {
    const data = await vcRequest<LibrariesResponse>('/libraries')
    if (mySeq !== requestSeq) return
    librariesInfo.value = data

    if (props.directoryContext) {
      selectedLibraryId.value = props.directoryContext.libraryId
      filterCategory.value = props.directoryContext.category || '国产剧'
      filterYear.value = props.directoryContext.year || ''
      filterQuery.value = ''
      filterTmdbId.value = props.directoryContext.tmdbId ?? null
      filterSeasonNumber.value = props.directoryContext.seasonNumber ?? null
    } else if (props.defaultLibraryId && data.libraries.some(l => l.library_id === props.defaultLibraryId)) {
      selectedLibraryId.value = props.defaultLibraryId
      if (props.defaultCategory && !filterCategory.value) {
        filterCategory.value = props.defaultCategory
      }
    } else if (!selectedLibraryId.value && data.default_library_id) {
      selectedLibraryId.value = data.default_library_id
    }

    // P0-1: 独立页和目录模式一律不自动加载全局最近一条扫描记录！
    // 原网盘库入口仅当账号、库 ID、根路径且非目录范围方案全部一致时才恢复历史方案。
    if (!props.standaloneMode && !props.directoryContext) {
      const currentLib = data.libraries.find(l => l.library_id === selectedLibraryId.value)
      if (currentLib?.valid) {
        const scans = await vcRequest<{ items: ScanRecordItem[] }>('/scans', { params: { limit: 1 } })
        if (mySeq !== requestSeq) return
        const latest = scans.items?.[0]
        const latestScopeMode = latest?.scope?.mode || 'unscoped'
        if (
          latest?.plan_id &&
          latest.account_key === data.account_key &&
          latest.library_id === currentLib.library_id &&
          latest.root_path === currentLib.root_path &&
          latestScopeMode === 'unscoped'
        ) {
          await loadPlan(latest.plan_id, mySeq)
        }
      }
    }
  } catch (e: any) {
    if (mySeq !== requestSeq) return
    ElMessage.error(e?.response?.data?.detail || '读取网盘根目录失败')
  }
}

function validateScopeMatch(respScope: any): boolean {
  if (!props.directoryContext) return true
  if (!respScope) return true
  if (respScope.library_id && respScope.library_id !== props.directoryContext.libraryId) return false
  if (respScope.scope_kind && respScope.scope_kind !== props.directoryContext.scopeKind) return false
  if (
    props.directoryContext.scopeKind === 'season' &&
    respScope.season_number !== undefined &&
    respScope.season_number !== props.directoryContext.seasonNumber
  ) {
    return false
  }
  return true
}

async function handleScanTerminal(res: ScanRecordItem, mySeq: number) {
  if (mySeq !== requestSeq) return
  stopPolling()
  scanning.value = false
  scanStatus.value = res.status
  scanProgress.value = {
    scanned: Number(res.scanned_shows || 0),
    total: Number(res.total_shows || 0),
  }
  failedDirs.value = res.failed_dirs || []

  if (res.status === 'cancelled') {
    plan.value = null
    scanError.value = '扫描已取消，未生成可执行方案'
    ElMessage.info('扫描已取消')
    return
  }
  if (res.status === 'failed') {
    plan.value = null
    scanError.value = res.error || '扫描失败，未保留历史结果'
    ElMessage.error(scanError.value)
    return
  }

  if (!validateScopeMatch(res.scope)) {
    plan.value = null
    scanError.value = '扫描返回的范围与当前目录上下文不一致，已拒绝展示'
    return
  }

  if (res.plan_id) {
    const loaded = await loadPlan(res.plan_id, mySeq)
    if (mySeq !== requestSeq || !loaded) return
    const seasonCount = loaded.summary?.season_count ?? loaded.seasons.length
    if (res.status === 'partial') {
      ElMessage.warning(`部分目录读取失败（已暂停受影响季清理），其余分析完成：共 ${seasonCount} 季`)
    } else {
      ElMessage.success(`只读扫描完成：共分析 ${seasonCount} 季`)
    }
    // 单季扫描完成且唯一匹配时自动展开单季抽屉
    if (
      props.directoryContext?.scopeKind === 'season' &&
      loaded.seasons.length === 1
    ) {
      openDrawer(loaded.seasons[0])
    }
  } else {
    plan.value = null
  }
}

async function pollScanStatus(scanId: string, mySeq: number) {
  if (mySeq !== requestSeq) return
  try {
    const detail = await vcRequest<ScanRecordItem>(`/scans/${scanId}`)
    if (mySeq !== requestSeq) return
    scanStatus.value = detail.status
    scanProgress.value = {
      scanned: Number(detail.scanned_shows || 0),
      total: Number(detail.total_shows || 0),
    }
    failedDirs.value = detail.failed_dirs || []
    if (detail.status === 'queued' || detail.status === 'running') {
      pollTimer = setTimeout(() => {
        void pollScanStatus(scanId, mySeq)
      }, 350)
      return
    }
    await handleScanTerminal(detail, mySeq)
  } catch (e: any) {
    if (mySeq !== requestSeq) return
    stopPolling()
    scanning.value = false
    scanError.value = e?.response?.data?.detail || '获取扫描进度失败'
    ElMessage.error(scanError.value)
  }
}

async function startScan(forceRefresh = false) {
  if (!selectedLibraryId.value) {
    ElMessage.warning('请先明确选定本次扫描目标库')
    return
  }
  if (!activeLibrary.value?.valid) {
    ElMessage.warning(activeLibrary.value?.note || '当前目标库配置无效，请核对基础配置')
    return
  }

  stopPolling()
  const mySeq = ++requestSeq
  scanning.value = true
  scanStatus.value = 'queued'
  scanProgress.value = { scanned: 0, total: 0 }
  scanError.value = ''
  failedDirs.value = []
  lastExecResult.value = null
  planExecutedReadOnly.value = false
  plan.value = null
  selectedSeasonKeys.value = new Set()
  drawerVisible.value = false
  confirmVisible.value = false
  page.value = 1

  try {
    const payload: Record<string, unknown> = {
      library_id: selectedLibraryId.value,
      category: filterCategory.value,
      year: filterYear.value,
      force_refresh: forceRefresh,
      async_mode: true,
    }
    if (props.directoryContext) {
      payload.scope_kind = props.directoryContext.scopeKind
      payload.selected_paths = props.directoryContext.scopePaths
      payload.season_number = props.directoryContext.seasonNumber
      payload.tmdb_id = props.directoryContext.tmdbId ?? null
      payload.source = props.directoryContext.source
    } else {
      payload.query = filterQuery.value
      payload.tmdb_id = filterTmdbId.value
      payload.season_number = filterSeasonNumber.value
      if (props.standaloneMode) {
        payload.source = 'media_library_organize'
      }
    }

    const res = await vcRequest<ScanRecordItem>('/scans', {
      method: 'POST',
      data: payload,
    })
    if (mySeq !== requestSeq) return
    activeScanId.value = res.scan_id
    scanStatus.value = res.status

    if (res.status === 'queued' || res.status === 'running') {
      pollTimer = setTimeout(() => {
        void pollScanStatus(res.scan_id, mySeq)
      }, 300)
      return
    }
    await handleScanTerminal(res, mySeq)
  } catch (e: any) {
    if (mySeq !== requestSeq) return
    scanning.value = false
    scanStatus.value = 'failed'
    scanError.value = e?.response?.data?.detail || '扫描失败'
    ElMessage.error(scanError.value)
  }
}

async function cancelActiveScan() {
  if (!activeScanId.value) return
  try {
    await vcRequest(`/scans/${activeScanId.value}/cancel`, { method: 'POST' })
    stopPolling()
    scanning.value = false
    scanStatus.value = 'cancelled'
    scanError.value = '已请求取消扫描（未生成可执行方案）'
    ElMessage.info('已请求取消扫描')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '取消扫描失败')
  }
}

async function loadPlan(planId: string, expectedSeq?: number): Promise<CleanupPlanResponse | null> {
  const mySeq = expectedSeq ?? ++requestSeq
  const data = await vcRequest<CleanupPlanResponse>(`/plans/${planId}`, {
    params: {
      filter_type: listFilter.value,
      sort_by: sortBy.value,
      sort_order: sortOrder.value,
      query: props.directoryContext ? '' : filterQuery.value,
      page: page.value,
      page_size: PAGE_SIZE,
    },
  })
  if (mySeq !== requestSeq) return null
  if (!validateScopeMatch(data.scope)) {
    scanError.value = '方案范围与当前锁定目录不符，已阻止加载'
    return null
  }
  plan.value = data
  planExecutedReadOnly.value = ['completed', 'partial_failed', 'rolled_back'].includes(data.status)
  return data
}

function handleFilterOrSortChange() {
  if (!plan.value) return
  page.value = 1
  // P1-1: 改变结果筛选或排序时清空已选集合，防止误操作隐藏项
  selectedSeasonKeys.value = new Set()
  void loadPlan(plan.value.plan_id)
}

function goPage(nextPage: number) {
  if (!plan.value) return
  const clamped = Math.max(1, Math.min(totalPages.value, nextPage))
  if (clamped === page.value) return
  page.value = clamped
  // 同一方案内跨页保留 selectedSeasonKeys
  void loadPlan(plan.value.plan_id)
}

function toggleSeasonSelect(season: CleanupSeasonPlan) {
  if (!season.batch_eligible || planExecutedReadOnly.value) return
  const next = new Set(selectedSeasonKeys.value)
  if (next.has(season.season_key)) next.delete(season.season_key)
  else next.add(season.season_key)
  selectedSeasonKeys.value = next
}

function selectCurrentPage() {
  if (!plan.value || planExecutedReadOnly.value) return
  const next = new Set(selectedSeasonKeys.value)
  for (const s of plan.value.seasons) {
    if (s.batch_eligible) next.add(s.season_key)
  }
  selectedSeasonKeys.value = next
}

function selectAllFiltered() {
  if (!plan.value || planExecutedReadOnly.value) return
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
  if (!plan.value || planExecutedReadOnly.value) return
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

function handleExecuted(res: any) {
  lastExecResult.value = res
  selectedSeasonKeys.value = new Set()
  drawerVisible.value = false
  // P1-2: 产生真实写操作或部分失败/未知时，标记旧方案为历史只读，并通知外层返回原目录时强制刷新
  if (res && ['completed', 'partial_failed', 'unknown'].includes(res.status)) {
    planExecutedReadOnly.value = true
    emit('mutated')
  }
}

onMounted(loadLibraries)
onBeforeUnmount(() => {
  // 切换页面停止轮询，不默认取消服务器端扫描任务
  stopPolling()
  requestSeq += 1
})

defineExpose({ startScan })
</script>

<template>
  <div class="vc-workspace">
    <!-- 根目录与范围控制区 -->
    <section class="cinema-panel scope-card">
      <div class="scope-top">
        <div class="scope-meta">
          <strong>{{ isDirectoryLocked ? '本次锁定扫描范围' : '本次清理目标库' }}</strong>
          <span v-if="librariesInfo?.account_key" class="cinema-pill cinema-mono">账号 {{ librariesInfo.account_key }}</span>
          <span v-if="isDirectoryLocked && activeLibrary" class="cinema-pill cinema-pill--primary">
            已锁定：{{ activeLibrary.label }}
          </span>
          <span v-else-if="librariesInfo?.requires_explicit_selection" class="cinema-pill cinema-pill--warning">
            检测到多个根目录配置，请核对目标库（仅修改选定目录内文件）
          </span>
          <span v-if="librariesInfo?.root_uncertain" class="cinema-pill cinema-pill--danger">根目录未明确，仅允许查看</span>
          <span v-if="activeLibrary && !activeLibrary.valid" class="cinema-pill cinema-pill--danger">
            {{ activeLibrary.note || '当前库根目录未配置或格式无效' }}
          </span>
        </div>

        <div v-if="isDirectoryLocked && directoryContext" class="locked-paths-strip cinema-mono">
          <span>分类：{{ directoryContext.category }}</span>
          <span v-if="directoryContext.seasonNumber !== null">季号：S{{ String(directoryContext.seasonNumber).padStart(2, '0') }}</span>
          <span>路径数：{{ directoryContext.scopePaths.length }}</span>
          <span class="locked-path-list">{{ directoryContext.scopePaths.join(' ； ') }}</span>
        </div>

        <div class="scope-controls">
          <select
            v-if="!isDirectoryLocked"
            v-model="selectedLibraryId"
            class="cinema-select"
            aria-label="选择目标媒体库"
          >
            <option v-for="lib in librariesInfo?.libraries || []" :key="lib.library_id" :value="lib.library_id">
              {{ lib.label }} · {{ lib.root_path }}
            </option>
          </select>
          <select
            v-if="!isDirectoryLocked"
            v-model="filterCategory"
            class="cinema-select"
            aria-label="按分类筛选"
          >
            <option value="">全部分类（国产剧/综艺）</option>
            <option value="国产剧">国产剧</option>
            <option value="综艺">综艺</option>
          </select>
          <input
            v-if="!isDirectoryLocked"
            v-model="filterYear"
            class="cinema-input cinema-nums"
            placeholder="年份"
            style="width: 88px"
          />
          <input
            v-if="!isDirectoryLocked"
            v-model="filterQuery"
            class="cinema-input"
            placeholder="剧名或 TMDB ID"
            style="min-width: 170px"
            @keyup.enter="startScan(false)"
          />
          <button
            type="button"
            class="cinema-btn cinema-btn--primary"
            data-testid="vc-start-scan-btn"
            :disabled="scanning || !activeLibrary?.valid"
            @click="startScan(false)"
          >
            <Play :size="14" /><span>{{ scanButtonLabel }}</span>
          </button>
          <button
            type="button"
            class="cinema-btn"
            data-testid="vc-force-scan-btn"
            :disabled="scanning || !activeLibrary?.valid"
            @click="startScan(true)"
          >
            <RefreshCw :size="14" /><span>强制刷新</span>
          </button>
          <button
            v-if="scanning"
            type="button"
            class="cinema-btn cinema-btn--danger"
            data-testid="vc-cancel-scan-btn"
            @click="cancelActiveScan"
          >
            <StopCircle :size="14" /><span>取消扫描</span>
          </button>
        </div>
      </div>

      <!-- 异步扫描进度条 -->
      <div v-if="scanning" class="scan-progress-bar" data-testid="vc-scan-progress">
        <RefreshCw :size="14" class="spinning" />
        <span v-if="scanStatus === 'queued'">扫描任务已入队，正在准备读取目录…</span>
        <span v-else class="cinema-nums">
          正在只读扫描：已分析 {{ scanProgress.scanned }} / {{ scanProgress.total || '?' }} 部剧…
        </span>
      </div>

      <!-- 扫描错误 / 取消提示（绝不沿用上一次旧结果） -->
      <div v-if="scanError" class="error-box" data-testid="vc-scan-error">
        <AlertTriangle :size="14" />
        <span>{{ scanError }}</span>
      </div>

      <!-- 部分目录失败提示 -->
      <div v-if="failedDirs.length" class="failed-box" data-testid="vc-failed-dirs">
        <AlertTriangle :size="14" />
        <span>扫描存在 {{ failedDirs.length }} 个失败目录（未视为缺集，已暂停对应季清理）：{{ failedDirs.map(d => d.path).join('；') }}</span>
      </div>
    </section>

    <!-- P1-2: 多状态执行反馈横幅（区分 completed / partial_failed / unknown / blocked / preview_only） -->
    <section
      v-if="lastExecResult"
      class="cinema-panel exec-feedback-banner"
      :class="`exec-state-${lastExecResult.status}`"
      data-testid="vc-exec-feedback"
    >
      <div class="exec-fb-main">
        <CheckCircle2 v-if="lastExecResult.status === 'completed'" :size="16" />
        <AlertTriangle v-else :size="16" />
        <div class="exec-fb-copy">
          <strong v-if="lastExecResult.status === 'completed'">
            清理执行完成：删除 {{ lastExecResult.deleted_count || 0 }} 个，移入回收目录 {{ lastExecResult.moved_count || 0 }} 个
          </strong>
          <strong v-else-if="lastExecResult.status === 'partial_failed'">
            部分季执行失败（成功删除 {{ lastExecResult.deleted_count || 0 }} / 回收 {{ lastExecResult.moved_count || 0 }}，失败 {{ (lastExecResult.failed_seasons || []).length }} 季）
          </strong>
          <strong v-else-if="lastExecResult.status === 'unknown'">
            写入结果未知（需先对账，请勿重复点击执行）
          </strong>
          <strong v-else-if="lastExecResult.status === 'blocked'">
            执行前复核已阻止本次操作（0 写入）：{{ lastExecResult.reason }}
          </strong>
          <strong v-else-if="lastExecResult.status === 'preview_only'">
            仅生成预览，未执行任何文件或外部任务写操作
          </strong>
          <strong v-else>
            执行状态：{{ lastExecResult.status }} {{ lastExecResult.reason || '' }}
          </strong>
          <div class="exec-fb-sub cinema-mono">
            <span v-if="lastExecResult.batch_id">批次：{{ lastExecResult.batch_id }}</span>
            <span v-if="lastExecResult.failed_seasons?.length">失败季：{{ lastExecResult.failed_seasons.join('、') }}</span>
            <span v-if="planExecutedReadOnly">旧方案已转为历史只读记录，请重新扫描核实或返回原目录</span>
          </div>
        </div>
      </div>
      <div class="exec-fb-actions">
        <button type="button" class="cinema-btn" @click="emit('open-records', 'logs')">
          <FileClock :size="13" /><span>查看清理记录</span>
        </button>
        <button type="button" class="cinema-btn cinema-btn--primary" @click="startScan(true)">
          <RefreshCw :size="13" /><span>重新扫描当前范围</span>
        </button>
        <button v-if="isDirectoryLocked" type="button" class="cinema-btn" @click="emit('return-to-directory')">
          <ArrowLeft :size="13" /><span>返回原目录</span>
        </button>
      </div>
    </section>

    <!-- 未扫描初始引导空态 -->
    <section v-if="!plan && !scanning && !scanError" class="cinema-panel ready-empty-box" data-testid="vc-ready-empty">
      <strong>{{ isDirectoryLocked ? '已锁定目标目录，等待开始只读扫描' : '请选择目标范围后点击「开始只读扫描」' }}</strong>
      <span>只读扫描不会修改任何媒体文件或提交下载；分析完成后可查看逐版本与逐文件差异。</span>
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
          @click="listFilter = item.k as any; handleFilterOrSortChange()"
        >
          {{ item.l }}
        </button>
      </div>
      <div class="sort-group">
        <select v-model="sortBy" class="cinema-select" @change="handleFilterOrSortChange">
          <option value="size">按待移除容量</option>
          <option value="incomplete_count">按残缺版本数</option>
          <option value="missing_count">按缺集数</option>
          <option value="version_count">按版本数</option>
          <option value="title">按剧名</option>
        </select>
        <select v-model="sortOrder" class="cinema-select" @change="handleFilterOrSortChange">
          <option value="desc">降序</option>
          <option value="asc">升序</option>
        </select>
      </div>
    </section>

    <!-- 结果表 + 分页控件 -->
    <section v-if="plan" class="cinema-panel table-wrap">
      <div v-if="!plan.seasons.length" class="empty-table">当前筛选条件下暂无匹配季记录</div>
      <div v-else class="season-rows">
        <div
          v-for="s in plan.seasons"
          :key="s.season_key"
          class="season-row"
          :class="{ selected: selectedSeasonKeys.has(s.season_key) }"
          :data-testid="`season-row-${s.season_key}`"
        >
          <button
            type="button"
            class="row-check"
            :disabled="!s.batch_eligible || planExecutedReadOnly"
            :title="planExecutedReadOnly ? '旧方案已执行，请重新扫描' : s.batch_eligible ? '勾选加入批量清理' : '异常/受保护/全残缺项不默认加入批量执行'"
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
            <button
              v-if="s.season_status === 'all_incomplete'"
              type="button"
              class="cinema-btn cinema-btn--primary"
              @click="openDrawer(s)"
            >
              <Download :size="14" /><span>选择补全方式</span>
            </button>
            <button v-else type="button" class="cinema-btn" @click="openDrawer(s)">
              <Eye :size="14" /><span>详情与改选</span>
            </button>
          </div>
        </div>
      </div>

      <!-- P1-1: 分页条 -->
      <div v-if="plan.total > PAGE_SIZE" class="pagination-bar cinema-nums" data-testid="vc-pagination">
        <span class="page-info">共 {{ plan.total }} 季 · 第 {{ page }} / {{ totalPages }} 页</span>
        <div class="page-btns">
          <button type="button" class="cinema-btn" :disabled="page <= 1" data-testid="vc-prev-page" @click="goPage(page - 1)">
            <ChevronLeft :size="14" /><span>上一页</span>
          </button>
          <button type="button" class="cinema-btn" :disabled="page >= totalPages" data-testid="vc-next-page" @click="goPage(page + 1)">
            <span>下一页</span><ChevronRight :size="14" />
          </button>
        </div>
      </div>
    </section>

    <!-- 底部批量操作栏（明确区分本页全选与全部筛选结果，跨页统计以服务端为准） -->
    <section v-if="plan" class="cinema-panel bottom-bar" data-testid="vc-bottom-bar">
      <div class="bottom-left">
        <button type="button" class="cinema-btn" :disabled="planExecutedReadOnly" @click="selectCurrentPage">
          全选本页可清理项
        </button>
        <button
          type="button"
          class="cinema-btn"
          data-testid="vc-select-all-filtered"
          :disabled="planExecutedReadOnly"
          @click="selectAllFiltered"
        >
          全选全部筛选结果 ({{ plan.all_filtered_batch_keys.length }})
        </button>
        <button v-if="selectedSeasonKeys.size" type="button" class="cinema-btn" @click="clearSelected">清空已选</button>
        <span class="bottom-stats cinema-nums" data-testid="vc-selected-stats">
          <template v-if="summaryLoading">
            已选 {{ selectedSeasonKeys.size }} 季 · 计算中…
          </template>
          <template v-else>
            已选 {{ displayedSelectedStats.shows }} 剧 / {{ displayedSelectedStats.seasons }} 季 / {{ displayedSelectedStats.files }} 文件 · {{ formatBytes(displayedSelectedStats.bytes) }}
          </template>
        </span>
      </div>
      <div class="bottom-right">
        <button
          type="button"
          class="cinema-btn cinema-btn--primary"
          data-testid="vc-open-final-preview"
          :disabled="!selectedSeasonKeys.size || planExecutedReadOnly || summaryLoading"
          @click="openFinalPreview()"
        >
          查看最终清单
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
.locked-paths-strip {
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px;
  padding: 8px 10px; border-radius: var(--radius-xs);
  background: var(--bg-subtle); border: 1px solid var(--border-subtle);
  font-size: 12px; color: var(--text-secondary);
}
.locked-path-list { color: var(--text-primary); word-break: break-all; }
.scope-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.cinema-input, .cinema-select {
  height: 34px; padding: 0 10px; border-radius: var(--radius-sm);
  border: 1px solid var(--border-default); background: var(--bg-elevated);
  color: var(--text-primary); font-size: 13px; max-width: 100%;
}
.scan-progress-bar {
  display: flex; align-items: center; gap: 8px; padding: 8px 12px;
  border-radius: var(--radius-xs); background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border); color: #93B4FF; font-size: 12.5px;
}
.spinning { animation: vcSpin 1s linear infinite; }
@keyframes vcSpin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
.error-box {
  display: flex; align-items: center; gap: 8px; padding: 8px 10px;
  border-radius: var(--radius-xs); background: var(--accent-red-soft);
  border: 1px solid var(--accent-red-border); color: #FCA5A5; font-size: 12.5px;
}
.failed-box {
  display: flex; align-items: center; gap: 8px; padding: 8px 10px;
  border-radius: var(--radius-xs); background: var(--accent-yellow-soft);
  border: 1px solid var(--accent-yellow-border); color: #FCD34D; font-size: 12px;
}
.exec-feedback-banner {
  padding: 12px 16px; display: flex; flex-wrap: wrap; align-items: center;
  justify-content: space-between; gap: 10px;
}
.exec-state-completed { border-color: rgba(110, 231, 183, 0.35); background: rgba(16, 185, 129, 0.08); }
.exec-state-partial_failed, .exec-state-unknown { border-color: var(--accent-red-border); background: var(--accent-red-soft); }
.exec-state-blocked { border-color: var(--accent-yellow-border); background: var(--accent-yellow-soft); }
.exec-fb-main { display: flex; align-items: flex-start; gap: 10px; flex: 1; min-width: 240px; }
.exec-fb-copy { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: var(--text-primary); }
.exec-fb-sub { display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: 12px; color: var(--text-secondary); }
.exec-fb-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.ready-empty-box {
  padding: 32px 20px; text-align: center; display: flex; flex-direction: column; gap: 6px;
  color: var(--text-secondary); font-size: 13px;
}
.ready-empty-box strong { color: var(--text-primary); font-size: 14px; }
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
.pagination-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
  padding: 10px 16px; border-top: 1px solid var(--border-subtle); background: var(--bg-subtle);
}
.page-info { font-size: 12px; color: var(--text-secondary); }
.page-btns { display: flex; gap: 6px; }
.bottom-bar {
  position: sticky; bottom: 0; z-index: 15; padding: 12px 16px;
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
}
.bottom-left, .bottom-right { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.bottom-stats { font-size: 12.5px; color: var(--text-secondary); }
@media (max-width: 768px) {
  .season-row { flex-wrap: wrap; }
  .row-actions { width: 100%; display: flex; justify-content: flex-end; }
  .bottom-bar { bottom: 6px; }
}
</style>
