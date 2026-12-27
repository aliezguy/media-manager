<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Download, Lock, RotateCcw, Search, ShieldAlert, Unlock } from 'lucide-vue-next'
import {
  formatBytes,
  vcRequest,
  type CleanupPlanResponse,
  type CleanupSeasonPlan,
  type CleanupVersion,
} from './types'

const props = defineProps<{
  visible: boolean
  plan: CleanupPlanResponse | null
  season: CleanupSeasonPlan | null
  adminKey: string
}>()

const emit = defineEmits<{
  (e: 'update:visible', val: boolean): void
  (e: 'updated', planData: any): void
  (e: 'open-confirm', seasonKey: string): void
}>()

const busy = ref(false)
const expandedKeys = ref<Set<string>>(new Set())
const candidatesLoading = ref(false)
const candidatesData = ref<any>(null)
const activeCompletionMode = ref<'patch_same_version' | 'redownload_complete' | 'wait_resource'>('patch_same_version')
const selectedTargetVersion = ref('')
const selectedResourceIds = ref<Set<string>>(new Set())
const qbInstanceId = ref('')
const savePath = ref('/downloads/version-cleanup')
const confirmPausedProbe = ref(false)
const downloadConfirmVisible = ref(false)
const preauthEnabled = ref(false)
const varietyUnitsInput = ref('')

watch(() => props.season, (val) => {
  if (!val) return
  expandedKeys.value = new Set(val.versions.slice(0, 2).map(v => v.version_key))
  candidatesData.value = null
  selectedResourceIds.value = new Set()
  preauthEnabled.value = false
  const def = val.versions.find(v => v.default_completion_target) || val.versions[0]
  selectedTargetVersion.value = def?.version_key || ''
  varietyUnitsInput.value = (val.baseline?.expected_units || []).join(', ')
}, { immediate: true })

const nowDeleteFiles = computed(() =>
  [...(props.season?.all_files || []), ...(props.season?.sidecar_files || [])].filter(f => f.bucket === 'now_delete')
)
const afterCompletionFiles = computed(() =>
  [...(props.season?.all_files || []), ...(props.season?.sidecar_files || [])].filter(f => f.bucket === 'delete_after_completion')
)
const keepFiles = computed(() =>
  [...(props.season?.all_files || []), ...(props.season?.sidecar_files || [])].filter(f => f.bucket === 'keep_or_protected')
)

function toggleExpand(vkey: string) {
  const next = new Set(expandedKeys.value)
  if (next.has(vkey)) next.delete(vkey)
  else next.add(vkey)
  expandedKeys.value = next
}

async function patchDraft(payload: Record<string, unknown>, msg = '草稿已更新（已实时重算并使旧确认失效）') {
  if (!props.plan || !props.season) return
  if (!props.adminKey) {
    ElMessage.warning('修改草稿或规则需先输入自动化管理密钥')
    return
  }
  busy.value = true
  try {
    const res = await vcRequest(`/plans/${props.plan.plan_id}/draft`, {
      method: 'PATCH',
      adminKey: props.adminKey,
      data: { season_key: props.season.season_key, ...payload },
    })
    ElMessage.success(msg)
    emit('updated', res)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '更新草稿失败')
  } finally {
    busy.value = false
  }
}

async function toggleLock(v: CleanupVersion) {
  await patchDraft({ locked_versions: { [v.version_key]: !v.locked } }, v.locked ? '已解除锁定' : '已锁定保留该版本')
}

async function setVersionAction(v: CleanupVersion, action: 'keep' | 'delete') {
  await patchDraft({ manual_overrides: { [v.version_key]: action } })
}

async function toggleFileAction(fileId: string, currentAction: string) {
  const next = currentAction === 'delete' ? 'keep' : 'delete'
  await patchDraft({ file_overrides: { [fileId]: next } })
}

async function enableIncompleteException() {
  if (!props.season || !selectedTargetVersion.value) return
  await patchDraft(
    {
      allow_incomplete_exception: !props.season.allow_incomplete_exception,
      exception_keep_version_key: selectedTargetVersion.value,
    },
    props.season.allow_incomplete_exception ? '已关闭单季残缺例外' : '已开启单季残缺例外预览（需在最终确认页单独确认）',
  )
}

async function saveVarietyBaseline() {
  if (!props.season || !props.adminKey) {
    ElMessage.warning('请先输入自动化管理密钥')
    return
  }
  const units = varietyUnitsInput.value.split(/[,，\n]+/).map(s => s.trim()).filter(Boolean)
  if (!units.length) {
    ElMessage.warning('请输入综艺基准期数单元，如 第1期上, 第1期下')
    return
  }
  try {
    await vcRequest('/rules', {
      method: 'PUT',
      adminKey: props.adminKey,
      data: {
        scope_type: 'variety_baseline',
        scope_key: props.season.season_key,
        config: { source: 'manual', expected_units: units },
      },
    })
    ElMessage.success('已保存综艺基准及变更记录，请重新扫描刷新该季')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '保存综艺基准失败')
  }
}

async function searchCandidates() {
  if (!props.plan || !props.season) return
  candidatesLoading.value = true
  try {
    const res = await vcRequest(`/plans/${props.plan.plan_id}/seasons/${encodeURIComponent(props.season.season_key)}/candidates`)
    candidatesData.value = res
    const defVer = res.recommendation?.default_version?.version_key
    if (defVer) selectedTargetVersion.value = defVer
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '检索补全候选失败')
  } finally {
    candidatesLoading.value = false
  }
}

const currentVersionCandidates = computed(() => {
  if (!candidatesData.value || !selectedTargetVersion.value) return null
  return candidatesData.value.discovery?.by_version?.[selectedTargetVersion.value] || null
})

const flatSelectableCandidates = computed(() => {
  if (activeCompletionMode.value === 'redownload_complete') {
    return candidatesData.value?.discovery?.complete_pack_candidates || []
  }
  const byEp = currentVersionCandidates.value?.matched_by_episode || {}
  const map = new Map<string, any>()
  Object.values(byEp).forEach((list: any) => {
    for (const c of list || []) {
      map.set(c.id, c)
    }
  })
  return Array.from(map.values())
})

const chosenResources = computed(() =>
  flatSelectableCandidates.value.filter((c: any) => selectedResourceIds.value.has(c.id))
)

const preauthOldFiles = computed(() => {
  if (!props.season) return []
  return (props.season.all_files || []).filter(f =>
    activeCompletionMode.value === 'redownload_complete'
      ? true
      : f.version_key !== selectedTargetVersion.value
  )
})

function toggleResource(id: string) {
  const next = new Set(selectedResourceIds.value)
  if (activeCompletionMode.value === 'redownload_complete') {
    next.clear()
    next.add(id)
  } else if (next.has(id)) {
    next.delete(id)
  } else {
    next.add(id)
  }
  selectedResourceIds.value = next
}

async function confirmSubmitDownload() {
  if (!props.plan || !props.season) return
  if (!props.adminKey) {
    ElMessage.warning('提交下载前请先输入自动化管理密钥')
    return
  }
  busy.value = true
  try {
    const res = await vcRequest('/tasks/download', {
      method: 'POST',
      adminKey: props.adminKey,
      data: {
        plan_id: props.plan.plan_id,
        plan_revision: props.plan.revision,
        season_key: props.season.season_key,
        mode: activeCompletionMode.value,
        target_version_key: activeCompletionMode.value === 'patch_same_version' ? selectedTargetVersion.value : '',
        selected_resources: activeCompletionMode.value === 'wait_resource' ? [] : chosenResources.value,
        qb_instance_id: qbInstanceId.value || 'qb1',
        save_path: savePath.value,
        confirm_paused_probe: confirmPausedProbe.value,
        preauth_cleanup_file_ids: preauthEnabled.value ? preauthOldFiles.value.map(f => f.file_id) : null,
      },
    })
    ElMessage.success(`补全任务已创建（状态：${res.status}）`)
    downloadConfirmVisible.value = false
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '提交下载失败')
  } finally {
    busy.value = false
  }
}

async function createSubscription() {
  if (!props.plan || !props.season || !props.season.tmdb_id) return
  if (!props.adminKey) {
    ElMessage.warning('创建订阅前请先输入自动化管理密钥')
    return
  }
  busy.value = true
  try {
    const res = await vcRequest('/tasks/subscribe', {
      method: 'POST',
      adminKey: props.adminKey,
      data: {
        plan_id: props.plan.plan_id,
        season_key: props.season.season_key,
        tmdb_id: props.season.tmdb_id,
        show_title: props.season.show_title,
        season_number: props.season.season_number || 1,
        downloader: qbInstanceId.value,
      },
    })
    if (res.already_exists) ElMessage.info(res.message)
    else if (res.created) ElMessage.success('已创建 MoviePilot 订阅')
    else ElMessage.warning(res.message || '未创建订阅')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '创建订阅失败')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <el-drawer
    :model-value="visible"
    :title="season ? `${season.show_title} · S${String(season.season_number ?? 0).padStart(2, '0')} 版本详情` : '单季详情'"
    size="min(820px, 96vw)"
    destroy-on-close
    @update:model-value="emit('update:visible', $event)"
  >
    <div v-if="season" class="drawer-body" v-loading="busy">
      <!-- 顶部基准与生效规则 -->
      <section class="cinema-panel info-banner">
        <div class="info-row">
          <span class="cinema-pill cinema-pill--primary">基准来源：{{ season.baseline.source }}</span>
          <span class="cinema-pill cinema-nums">预期单元：{{ season.baseline.expected_count }}</span>
          <span v-if="season.baseline.ongoing" class="cinema-pill cinema-pill--warning">播出中/受保护</span>
          <span v-if="season.protected" class="cinema-pill cinema-pill--danger">受保护季</span>
          <span v-if="season.has_tie_manual_review" class="cinema-pill cinema-pill--warning">存在同分完整版</span>
        </div>
        <div class="info-sub">生效规则来源：{{ (season.rule_sources || ['全局默认']).join(' → ') }}</div>
        <div v-if="season.issues.length" class="issue-list">
          <span v-for="(iss, idx) in season.issues" :key="idx" class="issue-tag">{{ iss }}</span>
        </div>
        <div v-if="season.notices.length" class="notice-list">
          <span v-for="(n, idx) in season.notices" :key="idx">{{ n }}</span>
        </div>
      </section>

      <!-- 综艺基准编辑器 -->
      <section v-if="season.is_variety" class="cinema-panel variety-box">
        <div class="variety-head">
          <strong>综艺完整性基准（支持手动指定期数与上中下分段）</strong>
          <button type="button" class="cinema-btn" @click="saveVarietyBaseline">保存综艺基准</button>
        </div>
        <input v-model="varietyUnitsInput" class="cinema-input" placeholder="逗号分隔，如 第1期上, 第1期下, 第2期上, 第2期下" />
      </section>

      <!-- 三类分桶实时汇总 -->
      <section class="bucket-grid">
        <div class="cinema-stat">
          <span class="b-label">现在删除</span>
          <strong class="cinema-nums danger-text">{{ nowDeleteFiles.length }} 文件 · {{ formatBytes(season.stats.selected_delete_bytes) }}</strong>
          <small class="cinema-nums">残缺 {{ formatBytes(season.stats.incomplete_delete_bytes) }} / 完整淘汰 {{ formatBytes(season.stats.complete_eliminate_bytes) }}</small>
        </div>
        <div class="cinema-stat">
          <span class="b-label">补全核验后才可删除</span>
          <strong class="cinema-nums">{{ afterCompletionFiles.length }} 文件</strong>
          <small>未完成下载的版本不计入当前完整版</small>
        </div>
        <div class="cinema-stat">
          <span class="b-label">保留或受保护</span>
          <strong class="cinema-nums ok-text">{{ keepFiles.length }} 文件 · {{ formatBytes(season.stats.kept_bytes) }}</strong>
          <small>含关联共享文件与唯一完整版</small>
        </div>
      </section>

      <!-- 版本列表 -->
      <section class="versions-section">
        <div class="section-head">
          <h4>各物理版本（严禁跨版本拼接）</h4>
          <div class="head-btns">
            <button type="button" class="cinema-btn" @click="patchDraft({ restore_recommended: true }, '已恢复规则推荐')">
              <RotateCcw :size="13" /><span>恢复规则推荐</span>
            </button>
            <button
              v-if="nowDeleteFiles.length > 0"
              type="button"
              class="cinema-btn cinema-btn--danger"
              @click="emit('open-confirm', season.season_key)"
            >
              进入最终预览确认
            </button>
          </div>
        </div>

        <article v-for="v in season.versions" :key="v.version_key" class="cinema-panel ver-card">
          <div class="ver-top">
            <div class="ver-title-wrap">
              <span class="cinema-pill" :class="v.completeness_status === 'complete' ? 'cinema-pill--success' : v.completeness_status === 'incomplete' ? 'cinema-pill--warning' : 'cinema-pill--danger'">
                {{ v.completeness_status === 'complete' ? '完整' : v.completeness_status === 'incomplete' ? `残缺 缺${v.missing_count}集` : '无法判定' }}
              </span>
              <strong>{{ v.version_label }}</strong>
              <span v-for="ct in v.compat_tags" :key="ct" class="cinema-pill">兼容 {{ ct }}</span>
              <span class="cinema-pill cinema-mono">{{ v.rule_group }}</span>
              <span class="cinema-nums size-text">{{ formatBytes(v.total_bytes) }}</span>
            </div>
            <div class="ver-actions">
              <button type="button" class="cinema-btn" :class="{ 'cinema-btn--primary': v.recommendation === 'keep' }" @click="setVersionAction(v, 'keep')">保留</button>
              <button
                type="button"
                class="cinema-btn"
                :class="{ 'cinema-btn--danger': ['delete_incomplete', 'eliminate_complete'].includes(v.recommendation) }"
                :disabled="v.protected_last_complete || v.completeness_status === 'indeterminate' || season.protected"
                @click="setVersionAction(v, 'delete')"
              >
                删除
              </button>
              <button type="button" class="cinema-icon-btn" :title="v.locked ? '取消锁定' : '锁定保护'" @click="toggleLock(v)">
                <Lock v-if="v.locked" :size="14" />
                <Unlock v-else :size="14" />
              </button>
              <button type="button" class="cinema-btn" @click="toggleExpand(v.version_key)">
                {{ expandedKeys.has(v.version_key) ? '收起文件' : `展开 (${v.file_count})` }}
              </button>
            </div>
          </div>

          <div class="ver-reason">
            <span>建议：{{ v.recommendation_reason }}</span>
            <span v-if="v.missing_episodes.length" class="cinema-mono miss-text">
              缺集：{{ v.missing_episodes.map(e => `E${String(e).padStart(2, '0')}`).join('、') }}
            </span>
            <span v-if="v.duplicate_episodes.length" class="cinema-mono warn-text">
              重复集：{{ v.duplicate_episodes.map(e => `E${String(e).padStart(2, '0')}`).join('、') }}
            </span>
          </div>

          <div v-if="expandedKeys.has(v.version_key)" class="file-table">
            <div v-for="f in v.files" :key="f.file_id" class="file-row">
              <input
                type="checkbox"
                :checked="f.action === 'delete'"
                :disabled="v.protected_last_complete || f.unique_bonus || season.protected"
                @change="toggleFileAction(f.file_id, f.action)"
              />
              <span class="cinema-pill" :class="f.action === 'delete' ? 'cinema-pill--danger' : 'cinema-pill--success'">
                {{ f.action === 'delete' ? '待删' : '保留' }}
              </span>
              <span v-if="f.indivisible_multi_ep" class="cinema-pill">多集单文件</span>
              <span v-if="f.unique_bonus" class="cinema-pill cinema-pill--purple">独有加更保护</span>
              <span v-if="f.is_strm" class="cinema-pill">STRM</span>
              <span class="file-path cinema-mono">{{ f.path }}</span>
              <span class="cinema-nums file-size">{{ formatBytes(f.size) }}</span>
            </div>
          </div>
        </article>
      </section>

      <!-- 全残缺时的补全方式选择（A / B / 暂无资源） -->
      <section v-if="season.season_status === 'all_incomplete'" class="cinema-panel completion-section">
        <div class="section-head">
          <h4>全部版本均残缺 · 选择补全方式（A / B）或例外</h4>
          <button type="button" class="cinema-btn cinema-btn--primary" :disabled="candidatesLoading" @click="searchCandidates">
            <Search :size="14" /><span>查找候选与 5 步对账</span>
          </button>
        </div>

        <div v-if="candidatesData?.discovery?.external_errors && Object.keys(candidatesData.discovery.external_errors).length" class="warn-banner">
          外部服务异常（与“无资源”区分显示）：{{ JSON.stringify(candidatesData.discovery.external_errors) }}
        </div>

        <div v-if="candidatesData?.recommendation" class="rec-strip">
          <span class="cinema-pill cinema-pill--primary">
            默认选中（缺集最少）：{{ candidatesData.recommendation.default_version?.version_label }}
            ({{ candidatesData.recommendation.default_version?.covered_missing_count }}/{{ candidatesData.recommendation.default_version?.missing_count }})
          </span>
          <span v-if="candidatesData.recommendation.completable_recommendation" class="cinema-pill cinema-pill--success">
            当前可补齐推荐：{{ candidatesData.recommendation.completable_recommendation.version_label }}
          </span>
        </div>

        <div class="mode-tabs">
          <button type="button" class="cinema-btn" :class="{ 'cinema-btn--primary': activeCompletionMode === 'patch_same_version' }" @click="activeCompletionMode = 'patch_same_version'">
            A 只补同版本缺集
          </button>
          <button type="button" class="cinema-btn" :class="{ 'cinema-btn--primary': activeCompletionMode === 'redownload_complete' }" @click="activeCompletionMode = 'redownload_complete'">
            B 重新下载完整合集
          </button>
          <button type="button" class="cinema-btn" :class="{ 'cinema-btn--primary': activeCompletionMode === 'wait_resource' }" @click="activeCompletionMode = 'wait_resource'">
            暂无资源 / 等待
          </button>
        </div>

        <div v-if="activeCompletionMode === 'patch_same_version'" class="sub-pane">
          <label class="inline-label">
            目标补全版本：
            <select v-model="selectedTargetVersion" class="cinema-select">
              <option v-for="v in season.versions" :key="v.version_key" :value="v.version_key">
                {{ v.version_label }}（缺 {{ v.missing_count }} 集）
              </option>
            </select>
          </label>
        </div>

        <div v-if="activeCompletionMode !== 'wait_resource'" class="cand-list">
          <div v-if="!flatSelectableCandidates.length" class="empty-cand">
            点击上方“查找候选与 5 步对账”检索 qB / 网盘 / RSS / MoviePilot 候选资源
          </div>
          <label v-for="c in flatSelectableCandidates" :key="c.id" class="cand-row">
            <input type="checkbox" :checked="selectedResourceIds.has(c.id)" @change="toggleResource(c.id)" />
            <span class="cinema-pill">{{ c.site || '候选' }}</span>
            <span class="cand-title">{{ c.title }}</span>
            <span class="cinema-nums">{{ formatBytes(c.size) }}</span>
            <span v-if="c.match_reason" class="cinema-pill cinema-pill--success">{{ c.match_reason }}</span>
            <span v-if="c.warning" class="cinema-pill cinema-pill--warning">{{ c.warning }}</span>
          </label>
        </div>

        <div class="comp-actions">
          <button
            v-if="activeCompletionMode !== 'wait_resource'"
            type="button"
            class="cinema-btn cinema-btn--primary"
            :disabled="!chosenResources.length"
            @click="downloadConfirmVisible = true"
          >
            <Download :size="14" /><span>进入下载确认页（{{ chosenResources.length }}）</span>
          </button>
          <button v-else type="button" class="cinema-btn" @click="confirmSubmitDownload">加入等待补全</button>
          <button type="button" class="cinema-btn" @click="createSubscription">创建 MoviePilot 订阅</button>
          <button type="button" class="cinema-btn cinema-btn--danger" @click="enableIncompleteException">
            <ShieldAlert :size="14" /><span>{{ season.allow_incomplete_exception ? '关闭单季残缺例外' : '仅保留缺集最少版本（单季例外）' }}</span>
          </button>
        </div>

        <div v-if="season.allow_incomplete_exception && season.incomplete_exception_info" class="exc-summary">
          <div>将失去的独有集号：{{ season.incomplete_exception_info.lost_unique_episodes.join('、') || '无' }}</div>
          <div>保留后仍缺集号：{{ season.incomplete_exception_info.remaining_missing_episodes.join('、') || '无' }}</div>
          <button type="button" class="cinema-btn cinema-btn--danger" @click="emit('open-confirm', season.season_key)">
            单独确认该季例外清理
          </button>
        </div>
      </section>
    </div>

    <!-- 独立下载确认弹窗（与删除确认严格分离） -->
    <el-dialog v-model="downloadConfirmVisible" title="独立下载确认 · 补全任务" width="620px" append-to-body>
      <div class="dl-confirm-body">
        <div class="field-row">
          <label>下载器实例 ID</label>
          <input v-model="qbInstanceId" class="cinema-input" placeholder="如 qb1" />
        </div>
        <div class="field-row">
          <label>独立保存路径（避免覆盖现有文件）</label>
          <input v-model="savePath" class="cinema-input cinema-mono" />
        </div>
        <label class="checkbox-label">
          <input v-model="confirmPausedProbe" type="checkbox" />
          <span>合集选集时允许先添加暂停任务核验文件列表（优先只读解析，失败保持暂停）</span>
        </label>

        <div class="policy-box">
          <strong>后续清理策略（默认再次人工确认）</strong>
          <label class="checkbox-label">
            <input v-model="preauthEnabled" type="checkbox" />
            <span>提前授权：仅针对下方冻结的 {{ preauthOldFiles.length }} 个旧文件，在补全及 Emby 核验完全通过且无额外文件变化后自动清理</span>
          </label>
          <div v-if="preauthEnabled" class="frozen-list cinema-mono">
            <div v-for="f in preauthOldFiles" :key="f.file_id">{{ f.path }}</div>
          </div>
        </div>
      </div>
      <template #footer>
        <button type="button" class="cinema-btn" @click="downloadConfirmVisible = false">取消</button>
        <button type="button" class="cinema-btn cinema-btn--primary" :disabled="busy" @click="confirmSubmitDownload">
          确认提交下载
        </button>
      </template>
    </el-dialog>
  </el-drawer>
</template>

<style scoped>
.drawer-body { display: flex; flex-direction: column; gap: 14px; }
.info-banner { padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; }
.info-row { display: flex; flex-wrap: wrap; gap: 6px; }
.info-sub { font-size: 12px; color: var(--text-tertiary); }
.issue-list { display: flex; flex-wrap: wrap; gap: 6px; }
.issue-tag { font-size: 12px; color: #FCA5A5; background: var(--accent-red-soft); border: 1px solid var(--accent-red-border); padding: 2px 8px; border-radius: var(--radius-xs); }
.notice-list { font-size: 12px; color: #FCD34D; display: flex; flex-direction: column; gap: 3px; }
.variety-box { padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; }
.variety-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; font-size: 13px; }
.bucket-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.b-label { display: block; font-size: 11.5px; color: var(--text-tertiary); margin-bottom: 4px; }
.bucket-grid strong { display: block; font-size: 15px; color: var(--text-primary); }
.bucket-grid small { display: block; margin-top: 3px; font-size: 11.5px; color: var(--text-tertiary); }
.danger-text { color: #FCA5A5 !important; }
.ok-text { color: #6EE7B7 !important; }
.versions-section, .completion-section { display: flex; flex-direction: column; gap: 10px; }
.completion-section { padding: 14px 16px; }
.section-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; }
.section-head h4 { font-size: 14px; font-weight: 600; color: var(--text-primary); }
.head-btns, .ver-actions, .mode-tabs, .comp-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.ver-card { padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; }
.ver-top { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; }
.ver-title-wrap { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.size-text { font-size: 12.5px; color: var(--text-secondary); }
.ver-reason { display: flex; flex-wrap: wrap; gap: 8px 14px; font-size: 12px; color: var(--text-secondary); }
.miss-text { color: #FCD34D; }
.warn-text { color: #FCA5A5; }
.file-table { display: flex; flex-direction: column; gap: 4px; padding-top: 8px; border-top: 1px solid var(--border-subtle); max-height: 240px; overflow-y: auto; }
.file-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 5px 8px; border-radius: var(--radius-xs); background: var(--bg-subtle); font-size: 12px; }
.file-path { flex: 1 1 240px; word-break: break-all; color: var(--text-primary); }
.file-size { color: var(--text-tertiary); }
.warn-banner { padding: 8px 10px; border-radius: var(--radius-xs); background: var(--accent-yellow-soft); border: 1px solid var(--accent-yellow-border); color: #FCD34D; font-size: 12px; }
.rec-strip { display: flex; flex-wrap: wrap; gap: 6px; }
.inline-label { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--text-secondary); }
.cinema-input, .cinema-select { height: 34px; padding: 0 10px; border-radius: var(--radius-sm); border: 1px solid var(--border-default); background: var(--bg-elevated); color: var(--text-primary); font-size: 13px; }
.cand-list { display: flex; flex-direction: column; gap: 6px; max-height: 220px; overflow-y: auto; }
.empty-cand { padding: 14px; text-align: center; font-size: 12.5px; color: var(--text-tertiary); background: var(--bg-subtle); border-radius: var(--radius-sm); }
.cand-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px 10px; border-radius: var(--radius-sm); background: var(--bg-subtle); border: 1px solid var(--border-subtle); font-size: 12.5px; cursor: pointer; }
.cand-title { flex: 1 1 220px; color: var(--text-primary); word-break: break-all; }
.exc-summary { padding: 10px 12px; border-radius: var(--radius-sm); background: var(--accent-red-soft); border: 1px solid var(--accent-red-border); color: #FCA5A5; font-size: 12.5px; display: flex; flex-direction: column; gap: 6px; }
.dl-confirm-body { display: flex; flex-direction: column; gap: 12px; }
.field-row { display: flex; flex-direction: column; gap: 5px; font-size: 12.5px; color: var(--text-secondary); }
.checkbox-label { display: flex; align-items: flex-start; gap: 8px; font-size: 12.5px; color: var(--text-secondary); cursor: pointer; }
.policy-box { padding: 10px 12px; border-radius: var(--radius-sm); background: var(--bg-subtle); border: 1px solid var(--border-subtle); display: flex; flex-direction: column; gap: 8px; font-size: 12.5px; }
.frozen-list { max-height: 140px; overflow-y: auto; font-size: 11.5px; color: var(--text-tertiary); display: flex; flex-direction: column; gap: 3px; }
@media (max-width: 768px) { .bucket-grid { grid-template-columns: 1fr; } }
</style>
