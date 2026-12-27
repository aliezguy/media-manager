<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CheckCircle2, PauseCircle, RefreshCw, RotateCcw, ShieldOff, XCircle } from 'lucide-vue-next'
import { formatBytes, vcRequest, type CompletionTaskItem, type ExecutionLogItem, type ScanRecordItem } from './types'

const props = withDefaults(defineProps<{
  adminKey: string
  defaultTab?: 'tasks' | 'logs' | 'scans'
  compact?: boolean
}>(), {
  defaultTab: 'tasks',
  compact: false,
})

const emit = defineEmits<{
  (e: 'mutated'): void
}>()

const subTab = ref<'tasks' | 'logs' | 'scans'>(props.defaultTab)
const loading = ref(false)
const tasks = ref<CompletionTaskItem[]>([])
const logs = ref<ExecutionLogItem[]>([])
const scans = ref<ScanRecordItem[]>([])

const statusLabels: Record<string, string> = {
  pending_confirm: '待确认',
  submitted: '已提交',
  reconciling: '待对账',
  downloading: '下载中',
  pending_transfer: '待转存',
  pending_import: '待入库',
  verifying: '核验中',
  ready_to_cleanup: '待确认清理',
  cleaning: '清理中',
  completed: '已完成',
  waiting: '等待资源',
  paused: '已暂停',
  cancelled: '已取消',
  failed: '失败',
}

const modeLabels: Record<string, string> = {
  patch_same_version: 'A 同版补缺集',
  redownload_complete: 'B 重下完整合集',
  wait_resource: '等待资源',
  mp_subscribe: 'MoviePilot 订阅',
}

const groupedBatches = computed(() => {
  const map = new Map<string, ExecutionLogItem[]>()
  for (const log of logs.value) {
    const list = map.get(log.batch_id) || []
    list.push(log)
    map.set(log.batch_id, list)
  }
  return Array.from(map.entries()).map(([batchId, items]) => ({
    batchId,
    items,
    hasRecycleSucceeded: items.some(i => i.action_type === 'recycle_move' && i.status === 'succeeded'),
    hasUnknown: items.some(i => i.status === 'unknown' || i.status === 'intended'),
    planId: items[0]?.plan_id || '',
    createdAt: items[0]?.created_at || '',
  }))
})

async function loadAll() {
  loading.value = true
  try {
    const [tRes, lRes, sRes] = await Promise.all([
      vcRequest<{ items: CompletionTaskItem[] }>('/tasks'),
      vcRequest<{ items: ExecutionLogItem[] }>('/logs'),
      vcRequest<{ items: ScanRecordItem[] }>('/scans', { params: { limit: 30 } }).catch(() => ({ items: [] })),
    ])
    tasks.value = tRes.items || []
    logs.value = lRes.items || []
    scans.value = sRes.items || []
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '加载清理记录失败')
  } finally {
    loading.value = false
  }
}

async function taskAction(task: CompletionTaskItem, op: 'advance' | 'pause' | 'cancel' | 'revoke-preauth') {
  if (!props.adminKey) {
    ElMessage.warning('请先输入自动化管理密钥')
    return
  }
  const prompts: Record<string, string> = {
    cancel: '取消跟踪将停止本模块后续动作并撤销未执行的清理授权，不会删除已下载文件或停止外部 qB 任务。确认取消？',
    'revoke-preauth': '撤销提前授权后，补全核验通过将暂停并等待人工二次确认清理。确认撤销？',
  }
  if (prompts[op]) {
    try {
      await ElMessageBox.confirm(prompts[op], task.show_title, { type: 'warning' })
    } catch {
      return
    }
  }
  try {
    const res = await vcRequest(`/tasks/${task.task_id}/${op}`, { method: 'POST', adminKey: props.adminKey })
    ElMessage.success('操作已执行')
    if (op === 'advance' && res?.status === 'completed') {
      emit('mutated')
    }
    await loadAll()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '操作失败')
  }
}

async function batchAction(batchId: string, op: 'reconcile' | 'rollback') {
  if (!props.adminKey) {
    ElMessage.warning('请先输入自动化管理密钥')
    return
  }
  if (op === 'rollback') {
    try {
      await ElMessageBox.confirm(
        '将按逆序校验文件身份并恢复回收目录文件；若原路径已被占用会立即停止，绝不覆盖现有文件。确认回滚？',
        `回滚批次 ${batchId}`,
        { type: 'warning' },
      )
    } catch {
      return
    }
  }
  try {
    const res = await vcRequest(`/batches/${batchId}/${op}`, { method: 'POST', adminKey: props.adminKey })
    if (res.status === 'blocked') {
      ElMessage.warning(res.reason || '操作已阻止')
    } else {
      ElMessage.success(op === 'rollback' ? `已恢复 ${res.restored_count} 个文件` : `对账完成（确认完成 ${res.reconciled_succeeded} 项）`)
      if (op === 'rollback' || (op === 'reconcile' && (res.reconciled_succeeded || 0) > 0)) {
        emit('mutated')
      }
    }
    await loadAll()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '批次操作失败')
  }
}

onMounted(loadAll)
defineExpose({ loadAll })
</script>

<template>
  <div class="records-root" v-loading="loading">
    <div class="records-bar">
      <div class="seg-tabs">
        <button type="button" class="seg-btn" :class="{ active: subTab === 'tasks' }" @click="subTab = 'tasks'">
          补全任务 <span class="cinema-nums">({{ tasks.length }})</span>
        </button>
        <button v-if="!compact" type="button" class="seg-btn" :class="{ active: subTab === 'logs' }" @click="subTab = 'logs'">
          清理执行日志 <span class="cinema-nums">({{ logs.length }})</span>
        </button>
        <button v-if="!compact" type="button" class="seg-btn" :class="{ active: subTab === 'scans' }" @click="subTab = 'scans'">
          扫描历史 <span class="cinema-nums">({{ scans.length }})</span>
        </button>
      </div>
      <button type="button" class="cinema-btn" :disabled="loading" @click="loadAll">
        <RefreshCw :size="14" /><span>刷新</span>
      </button>
    </div>

    <div v-if="subTab === 'tasks'" class="task-list">
      <div v-if="!tasks.length" class="cinema-panel empty-box">暂无补全或等待任务</div>
      <article v-for="task in tasks" :key="task.task_id" class="cinema-card task-card">
        <div class="task-top">
          <div class="task-title-wrap">
            <span class="cinema-pill" :class="task.status === 'completed' ? 'cinema-pill--success' : ['failed', 'reconciling', 'paused'].includes(task.status) ? 'cinema-pill--warning' : 'cinema-pill--primary'">
              {{ statusLabels[task.status] || task.status }}
            </span>
            <strong>{{ task.show_title }} S{{ String(task.season_number).padStart(2, '0') }}</strong>
            <span class="cinema-pill">{{ modeLabels[task.mode] || task.mode }}</span>
            <span v-if="task.preauth_cleanup?.enabled && !task.preauth_cleanup?.revoked" class="cinema-pill cinema-pill--purple">已提前授权清理</span>
          </div>
          <div class="task-actions">
            <button v-if="!['completed', 'cancelled'].includes(task.status)" type="button" class="cinema-btn" @click="taskAction(task, 'advance')">
              <CheckCircle2 :size="13" /><span>重新核验</span>
            </button>
            <button v-if="task.preauth_cleanup?.enabled && !task.preauth_cleanup?.revoked && task.status !== 'completed'" type="button" class="cinema-btn" @click="taskAction(task, 'revoke-preauth')">
              <ShieldOff :size="13" /><span>撤销提前授权</span>
            </button>
            <button v-if="['downloading', 'verifying', 'reconciling'].includes(task.status)" type="button" class="cinema-btn" @click="taskAction(task, 'pause')">
              <PauseCircle :size="13" /><span>暂停</span>
            </button>
            <button v-if="!['completed', 'cancelled'].includes(task.status)" type="button" class="cinema-btn cinema-btn--danger" @click="taskAction(task, 'cancel')">
              <XCircle :size="13" /><span>取消跟踪</span>
            </button>
          </div>
        </div>
        <div class="task-meta cinema-mono">
          <span>目标版本：{{ task.target_version_key || '新完整合集' }}</span>
          <span v-if="task.target_episodes?.length">目标集号：E{{ task.target_episodes.join(', E') }}</span>
          <span v-if="task.qb_hash">qB Hash：{{ task.qb_hash }}</span>
          <span v-if="task.save_path">路径：{{ task.save_path }}</span>
        </div>
        <p v-if="task.last_error" class="task-err">{{ task.last_error }}</p>
        <div v-if="task.timeline?.length" class="timeline">
          <div v-for="(ev, idx) in task.timeline" :key="idx" class="tl-row">
            <span class="cinema-mono tl-time">{{ (ev.at || '').replace('T', ' ').slice(0, 19) }}</span>
            <span>{{ ev.detail }}</span>
          </div>
        </div>
      </article>
    </div>

    <div v-else-if="subTab === 'logs'" class="batch-list">
      <div v-if="!groupedBatches.length" class="cinema-panel empty-box">暂无清理执行记录</div>
      <article v-for="batch in groupedBatches" :key="batch.batchId" class="cinema-panel batch-card">
        <div class="batch-top">
          <div>
            <strong class="cinema-mono">{{ batch.batchId }}</strong>
            <span class="meta-muted"> · 方案 {{ batch.planId }} · {{ (batch.createdAt || '').replace('T', ' ').slice(0, 19) }}</span>
          </div>
          <div class="task-actions">
            <button v-if="batch.hasUnknown" type="button" class="cinema-btn" @click="batchAction(batch.batchId, 'reconcile')">
              <RefreshCw :size="13" /><span>对账未知项</span>
            </button>
            <button v-if="batch.hasRecycleSucceeded" type="button" class="cinema-btn" @click="batchAction(batch.batchId, 'rollback')">
              <RotateCcw :size="13" /><span>逆序回滚回收目录</span>
            </button>
          </div>
        </div>
        <div class="log-rows">
          <div v-for="item in batch.items" :key="item.id" class="log-row">
            <span class="cinema-pill" :class="item.status === 'succeeded' || item.status === 'rolled_back' ? 'cinema-pill--success' : item.status === 'unknown' || item.status === 'failed' ? 'cinema-pill--danger' : ''">
              {{ item.action_type }} · {{ item.status }}
            </span>
            <span class="log-path cinema-mono">{{ item.source_path }}</span>
            <span class="cinema-nums meta-muted">{{ formatBytes(Number(item.details?.size || 0)) }}</span>
            <span v-if="item.reason" class="meta-muted">{{ item.reason }}</span>
          </div>
        </div>
      </article>
    </div>

    <div v-else class="batch-list">
      <div v-if="!scans.length" class="cinema-panel empty-box">暂无扫描历史记录</div>
      <article v-for="sc in scans" :key="sc.scan_id" class="cinema-panel batch-card">
        <div class="batch-top">
          <div class="task-title-wrap">
            <span class="cinema-pill" :class="sc.status === 'completed' ? 'cinema-pill--success' : sc.status === 'partial' ? 'cinema-pill--warning' : sc.status === 'failed' ? 'cinema-pill--danger' : 'cinema-pill--primary'">
              {{ sc.status }}
            </span>
            <strong class="cinema-mono">{{ sc.scan_id }}</strong>
            <span class="cinema-pill">{{ sc.library_id }}</span>
            <span v-if="sc.scope?.scope_kind" class="cinema-pill cinema-pill--primary">范围：{{ sc.scope.scope_kind }}</span>
          </div>
          <span class="meta-muted cinema-mono">{{ (sc.started_at || '').replace('T', ' ').slice(0, 19) }}</span>
        </div>
        <div class="task-meta cinema-mono">
          <span>库根：{{ sc.root_path }}</span>
          <span v-if="sc.scope?.selected_paths?.length">目录：{{ sc.scope.selected_paths.join(' ； ') }}</span>
          <span v-if="sc.scope?.season_number !== null && sc.scope?.season_number !== undefined">季号：S{{ String(sc.scope.season_number).padStart(2, '0') }}</span>
          <span v-if="sc.plan_id">方案：{{ sc.plan_id }}</span>
        </div>
        <p v-if="sc.error" class="task-err">{{ sc.error }}</p>
      </article>
    </div>
  </div>
</template>

<style scoped>
.records-root { display: flex; flex-direction: column; gap: 12px; }
.records-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }
.seg-tabs { display: inline-flex; gap: 4px; padding: 3px; border-radius: var(--radius-md); background: var(--bg-subtle); border: 1px solid var(--border-subtle); }
.seg-btn { padding: 6px 12px; border-radius: var(--radius-xs); border: none; background: transparent; color: var(--text-secondary); font-size: 13px; font-weight: 500; cursor: pointer; }
.seg-btn.active { background: var(--bg-active); color: var(--text-primary); font-weight: 600; }
.empty-box { padding: 28px; text-align: center; color: var(--text-tertiary); font-size: 13px; }
.task-list, .batch-list { display: flex; flex-direction: column; gap: 10px; }
.task-card, .batch-card { padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; }
.task-top, .batch-top { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }
.task-title-wrap { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.task-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.task-meta { display: flex; flex-wrap: wrap; gap: 8px 16px; font-size: 12px; color: var(--text-secondary); }
.task-err { font-size: 12.5px; color: #FCA5A5; background: var(--accent-red-soft); border: 1px solid var(--accent-red-border); padding: 6px 10px; border-radius: var(--radius-xs); }
.timeline { display: flex; flex-direction: column; gap: 4px; padding-top: 8px; border-top: 1px solid var(--border-subtle); }
.tl-row { display: flex; gap: 10px; font-size: 12px; color: var(--text-secondary); }
.tl-time { color: var(--text-tertiary); flex-shrink: 0; }
.log-rows { display: flex; flex-direction: column; gap: 6px; }
.log-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 6px 8px; border-radius: var(--radius-xs); background: var(--bg-subtle); font-size: 12px; }
.log-path { color: var(--text-primary); word-break: break-all; flex: 1 1 260px; }
.meta-muted { color: var(--text-tertiary); font-size: 12px; }
</style>
