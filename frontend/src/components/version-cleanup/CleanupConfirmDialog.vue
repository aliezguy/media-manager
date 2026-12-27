<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { AlertTriangle, ShieldAlert } from 'lucide-vue-next'
import { formatBytes, vcRequest, type FinalPreviewData } from './types'

const props = defineProps<{
  visible: boolean
  preview: FinalPreviewData | null
  adminKey: string
}>()

const emit = defineEmits<{
  (e: 'update:visible', val: boolean): void
  (e: 'executed', result: any): void
}>()

const executionMode = ref<'direct_delete' | 'permanent_delete' | 'recycle' | 'preview_only'>('direct_delete')
const confirmComplete = ref(false)
const confirmPermanent = ref(false)
const confirmException = ref(false)
const cleanupQb = ref(false)
const selectedQbHashes = ref<string[]>([])
const excludedFileIds = ref<Set<string>>(new Set())
const busy = ref(false)

watch(() => props.preview, (val) => {
  if (!val) return
  executionMode.value = val.execution_mode || 'direct_delete'
  confirmComplete.value = false
  confirmPermanent.value = false
  confirmException.value = false
  cleanupQb.value = false
  selectedQbHashes.value = (val.qb_preview?.eligible || []).map(x => x.hash)
  excludedFileIds.value = new Set()
}, { immediate: true })

const activeFiles = computed(() => {
  if (!props.preview) return []
  return props.preview.seasons.flatMap(s =>
    s.delete_files.filter(f => !excludedFileIds.value.has(f.file_id))
  )
})

const hasCompleteActive = computed(() => activeFiles.value.some(f => f.is_complete_version))
const incompleteBytes = computed(() => activeFiles.value.filter(f => !f.is_complete_version).reduce((s, f) => s + Number(f.size || 0), 0))
const completeBytes = computed(() => activeFiles.value.filter(f => f.is_complete_version).reduce((s, f) => s + Number(f.size || 0), 0))

function toggleFile(fileId: string) {
  const next = new Set(excludedFileIds.value)
  if (next.has(fileId)) next.delete(fileId)
  else next.add(fileId)
  excludedFileIds.value = next
}

const canExecute = computed(() => {
  if (!props.preview || !activeFiles.value.length || busy.value) return false
  if (executionMode.value === 'preview_only') return true
  if (hasCompleteActive.value && !confirmComplete.value) return false
  if (executionMode.value === 'permanent_delete' && !confirmPermanent.value) return false
  if (props.preview.incomplete_exception_seasons.length > 0 && !confirmException.value) return false
  return true
})

async function submitExecution() {
  if (!props.preview) return
  if (!activeFiles.value.length) {
    ElMessage.warning('未选中任何待清理文件，已阻止提交')
    return
  }
  if (!props.adminKey) {
    ElMessage.warning('执行清理前请先输入自动化管理密钥')
    return
  }
  busy.value = true
  try {
    const fileIds = activeFiles.value.map(f => f.file_id)
    const seasonKeys = props.preview.seasons
      .filter(s => s.delete_files.some(f => !excludedFileIds.value.has(f.file_id)))
      .map(s => s.season_key)

    const confRes = await vcRequest<{ confirmation_id?: string }>(`/plans/${props.preview.plan_id}/confirm`, {
      method: 'POST',
      adminKey: props.adminKey,
      data: {
        revision: props.preview.revision,
        execution_mode: executionMode.value,
        selected_season_keys: seasonKeys,
        selected_file_ids: fileIds,
        confirm_complete_elimination: confirmComplete.value,
        confirm_permanent_delete: confirmPermanent.value,
        confirm_incomplete_exception_seasons: confirmException.value
          ? props.preview.incomplete_exception_seasons.map(x => x.season_key)
          : [],
        cleanup_qb: cleanupQb.value,
        confirmed_qb_hashes: cleanupQb.value ? selectedQbHashes.value : [],
      },
    })
    const execPayload: Record<string, unknown> = { revision: props.preview.revision }
    if (confRes?.confirmation_id) {
      execPayload.confirmation_id = confRes.confirmation_id
    }
    const res = await vcRequest(`/plans/${props.preview.plan_id}/execute`, {
      method: 'POST',
      adminKey: props.adminKey,
      data: execPayload,
    })

    // P1-2: 严格区分 5 种执行结果，禁止将部分失败或未知状态当成成功提示
    if (res.status === 'blocked') {
      ElMessage.warning(res.reason || '执行前复核未通过，已阻止执行（0 写入）')
    } else if (res.status === 'preview_only') {
      ElMessage.info('仅生成预览，未对文件或外部任务执行任何写操作')
    } else if (res.status === 'partial_failed') {
      ElMessage.warning(
        `部分季清理失败（失败 ${(res.failed_seasons || []).length} 季），请查看清理记录核实批次 ${res.batch_id || ''}`,
      )
    } else if (res.status === 'unknown') {
      ElMessage.warning('存在写入结果未知项，请勿重试，请先前往清理记录执行对账')
    } else if (res.status === 'already_executed') {
      ElMessage.info(res.reason || '该方案已执行过，未重复操作')
    } else {
      ElMessage.success(`执行完成：删除 ${res.deleted_count || 0} 个，移入回收目录 ${res.moved_count || 0} 个`)
    }
    emit('executed', res)
    emit('update:visible', false)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '执行失败，请重新预览确认')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="visible"
    title="最终确认 · 版本清理执行"
    width="min(780px, 95vw)"
    destroy-on-close
    @update:model-value="emit('update:visible', $event)"
  >
    <div v-if="preview" class="confirm-body">
      <div class="meta-strip cinema-mono">
        <span>方案：{{ preview.plan_id }} (rev {{ preview.revision }})</span>
        <span>账号：{{ preview.account_key || '当前 CD2 账号' }}</span>
        <span>目标库：{{ preview.library_id }} · {{ preview.root_path }}</span>
        <span v-if="preview.scope?.selected_paths?.length">
          锁定范围：{{ preview.scope.selected_paths.join(' ； ') }}
        </span>
      </div>

      <div class="summary-cards">
        <div class="cinema-stat">
          <span class="k">残缺版本删除</span>
          <strong class="cinema-nums">{{ formatBytes(incompleteBytes) }}</strong>
        </div>
        <div class="cinema-stat">
          <span class="k">完整版本淘汰</span>
          <strong class="cinema-nums" :class="{ warn: completeBytes > 0 }">{{ formatBytes(completeBytes) }}</strong>
        </div>
        <div class="cinema-stat">
          <span class="k">本次实际选中文件</span>
          <strong class="cinema-nums">{{ activeFiles.length }} 个</strong>
        </div>
      </div>

      <div class="mode-row">
        <label>执行方式</label>
        <div class="mode-options">
          <label class="mode-opt"><input v-model="executionMode" type="radio" value="direct_delete" /> 直接删除（默认，调用普通 DeleteFiles）</label>
          <label class="mode-opt"><input v-model="executionMode" type="radio" value="recycle" /> 移入应用回收目录（可校验后逆序回滚）</label>
          <label class="mode-opt"><input v-model="executionMode" type="radio" value="permanent_delete" /> 永久删除（不可回滚；不支持的网盘将阻止执行）</label>
          <label class="mode-opt"><input v-model="executionMode" type="radio" value="preview_only" /> 仅生成预览（不执行写操作）</label>
        </div>
      </div>

      <div class="season-list">
        <div v-for="s in preview.seasons" :key="s.season_key" class="season-block">
          <div class="season-head">
            <strong>{{ s.show_title }} S{{ String(s.season_number ?? 0).padStart(2, '0') }}</strong>
            <span class="kept-hint">保留版本：{{ s.kept_versions.join('、') || '无（单季例外）' }}</span>
          </div>
          <div class="file-list">
            <label v-for="f in s.delete_files" :key="f.file_id" class="file-check-row">
              <input
                type="checkbox"
                :checked="!excludedFileIds.has(f.file_id)"
                :data-testid="`confirm-file-${f.file_id}`"
                @change="toggleFile(f.file_id)"
              />
              <span class="cinema-pill" :class="f.is_complete_version ? 'cinema-pill--warning' : 'cinema-pill--danger'">
                {{ f.is_complete_version ? '淘汰完整版' : '删除残缺版' }}
              </span>
              <span v-if="f.is_strm" class="cinema-pill">STRM 链接</span>
              <span v-if="f.is_sidecar" class="cinema-pill">关联文件</span>
              <span class="fpath cinema-mono">{{ f.path }}</span>
              <span class="cinema-nums fsize">{{ formatBytes(f.size) }}</span>
            </label>
          </div>
        </div>
      </div>

      <div v-if="!activeFiles.length" class="guard-box danger" data-testid="confirm-empty-guard">
        <AlertTriangle :size="16" />
        <span>已取消全部待清理文件，无法提交执行；请至少勾选 1 个文件或返回修改。</span>
      </div>

      <div v-if="hasCompleteActive && executionMode !== 'preview_only'" class="guard-box">
        <AlertTriangle :size="16" />
        <label class="guard-check">
          <input v-model="confirmComplete" type="checkbox" />
          <span><strong>独立确认：</strong>我已核对并同意淘汰上述完整版本（与残缺版本分开确认）</span>
        </label>
      </div>

      <div v-if="executionMode === 'permanent_delete'" class="guard-box danger">
        <ShieldAlert :size="16" />
        <label class="guard-check">
          <input v-model="confirmPermanent" type="checkbox" />
          <span><strong>永久删除确认：</strong>我知悉永久删除不可回滚；若 115 等后端不支持将直接阻止且不静默降级</span>
        </label>
      </div>

      <div v-if="preview.incomplete_exception_seasons.length > 0 && executionMode !== 'preview_only'" class="guard-box danger">
        <ShieldAlert :size="16" />
        <label class="guard-check">
          <input v-model="confirmException" type="checkbox" />
          <span><strong>单季全残缺例外确认：</strong>我确认仅保留缺集最少版本，接受失去独有集号且该季仍保持残缺状态</span>
        </label>
      </div>

      <div class="qb-box">
        <label class="guard-check">
          <input v-model="cleanupQb" type="checkbox" />
          <span>同时移除唯一匹配的已完成 qB 种子任务（默认关闭；仅移除任务并保留下载文件，共享或做种中任务自动跳过）</span>
        </label>
      </div>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <button type="button" class="cinema-btn" @click="emit('update:visible', false)">返回修改</button>
        <button
          type="button"
          class="cinema-btn cinema-btn--danger"
          data-testid="confirm-submit-btn"
          :disabled="!canExecute"
          @click="submitExecution"
        >
          {{ executionMode === 'preview_only' ? '确认仅预览' : '确认执行清理' }}
        </button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.confirm-body { display: flex; flex-direction: column; gap: 14px; }
.meta-strip { display: flex; flex-wrap: wrap; gap: 6px 14px; padding: 8px 12px; border-radius: var(--radius-sm); background: var(--bg-subtle); border: 1px solid var(--border-subtle); font-size: 12px; color: var(--text-secondary); word-break: break-all; }
.summary-cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.summary-cards .k { display: block; font-size: 11.5px; color: var(--text-tertiary); margin-bottom: 4px; }
.summary-cards strong { font-size: 18px; color: var(--text-primary); }
.summary-cards strong.warn { color: #FCD34D; }
.mode-row { display: flex; flex-direction: column; gap: 8px; }
.mode-row > label { font-size: 12.5px; font-weight: 600; color: var(--text-secondary); }
.mode-options { display: flex; flex-direction: column; gap: 6px; padding: 10px 12px; border-radius: var(--radius-sm); background: var(--bg-subtle); border: 1px solid var(--border-subtle); }
.mode-opt { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--text-primary); cursor: pointer; }
.season-list { max-height: 240px; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
.season-block { padding: 10px 12px; border-radius: var(--radius-sm); background: var(--bg-subtle); border: 1px solid var(--border-subtle); }
.season-head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 6px; margin-bottom: 8px; font-size: 13px; color: var(--text-primary); }
.kept-hint { font-size: 12px; color: #6EE7B7; }
.file-list { display: flex; flex-direction: column; gap: 5px; }
.file-check-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 12px; color: var(--text-secondary); cursor: pointer; }
.fpath { flex: 1 1 240px; word-break: break-all; color: var(--text-primary); }
.fsize { color: var(--text-tertiary); }
.guard-box { display: flex; align-items: flex-start; gap: 8px; padding: 10px 12px; border-radius: var(--radius-sm); background: var(--accent-yellow-soft); border: 1px solid var(--accent-yellow-border); color: #FCD34D; font-size: 12.5px; }
.guard-box.danger { background: var(--accent-red-soft); border-color: var(--accent-red-border); color: #FCA5A5; }
.guard-check { display: flex; align-items: flex-start; gap: 8px; font-size: 12.5px; cursor: pointer; }
.qb-box { padding: 8px 12px; border-radius: var(--radius-sm); background: var(--bg-subtle); border: 1px solid var(--border-subtle); color: var(--text-secondary); }
.dialog-footer { display: flex; justify-content: flex-end; gap: 8px; }
@media (max-width: 768px) { .summary-cards { grid-template-columns: 1fr; } }
</style>
