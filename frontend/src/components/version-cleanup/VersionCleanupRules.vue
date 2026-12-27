<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { ArrowDown, ArrowUp, RotateCcw, Save, ShieldCheck } from 'lucide-vue-next'
import { vcRequest } from './types'

const props = defineProps<{
  adminKey: string
}>()

const loading = ref(false)
const saving = ref(false)
const rules = ref<any>(null)
const telegramEvents = ref({
  cleanup_error: true,
  cleanup_done: true,
  cleanup_summary: false,
})
const groupPriorityInput = ref('')
const protectedGroupsInput = ref('')
const protectedKeywordsInput = ref('')

async function loadRules() {
  loading.value = true
  try {
    const data = await vcRequest('/rules')
    rules.value = JSON.parse(JSON.stringify(data.effective))
    telegramEvents.value = { ...data.telegram_events }
    groupPriorityInput.value = (rules.value.release_group_priority || []).join(', ')
    protectedGroupsInput.value = (rules.value.protected_groups || []).join(', ')
    protectedKeywordsInput.value = (rules.value.protected_keywords || []).join(', ')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '读取版本清理规则失败')
  } finally {
    loading.value = false
  }
}

function moveDimension(index: number, delta: number) {
  if (!rules.value?.sort_dimensions) return
  const target = index + delta
  if (target < 0 || target >= rules.value.sort_dimensions.length) return
  const list = [...rules.value.sort_dimensions]
  const [item] = list.splice(index, 1)
  list.splice(target, 0, item)
  rules.value.sort_dimensions = list
}

function splitTags(text: string): string[] {
  return text.split(/[,，\n]+/).map(s => s.trim()).filter(Boolean)
}

async function saveRules() {
  if (!props.adminKey) {
    ElMessage.warning('保存规则需先输入自动化管理密钥')
    return
  }
  saving.value = true
  try {
    const payload = {
      ...rules.value,
      release_group_priority: splitTags(groupPriorityInput.value),
      protected_groups: splitTags(protectedGroupsInput.value),
      protected_keywords: splitTags(protectedKeywordsInput.value),
    }
    await vcRequest('/rules', {
      method: 'PUT',
      adminKey: props.adminKey,
      data: {
        scope_type: 'global',
        scope_key: 'default',
        config: payload,
        telegram_events: telegramEvents.value,
      },
    })
    ElMessage.success('规则已保存（仅影响重新生成的方案，不直接执行删除）')
    await loadRules()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '保存规则失败，请核对管理密钥')
  } finally {
    saving.value = false
  }
}

onMounted(loadRules)
</script>

<template>
  <div class="rules-root" v-loading="loading">
    <div class="rules-header cinema-panel">
      <div>
        <h3>多完整版本保留与排序规则</h3>
        <p class="sub">规则优先级：手动锁定/保护 &gt; 单季覆盖 &gt; 单剧覆盖 &gt; 分类规则 &gt; 全局默认。任何规则都不会删掉最后一个完整版本。</p>
      </div>
      <div class="rules-actions">
        <button type="button" class="cinema-btn" :disabled="loading" @click="loadRules">
          <RotateCcw :size="14" /><span>重新读取</span>
        </button>
        <button type="button" class="cinema-btn cinema-btn--primary" :disabled="saving || !rules" @click="saveRules">
          <Save :size="14" /><span>保存规则</span>
        </button>
      </div>
    </div>

    <div v-if="rules" class="rules-grid">
      <section class="cinema-panel rule-section">
        <h4>1. 保留模式与分组名额</h4>
        <div class="field-row">
          <label>保留模式</label>
          <select v-model="rules.retention_mode" class="cinema-select">
            <option value="by_type">按类型分别保留（推荐默认）</option>
            <option value="keep_all_complete">保留全部完整版本（只清确认残缺版）</option>
            <option value="best_one">最优一个</option>
            <option value="top_n">保留前 N 个</option>
          </select>
        </div>

        <div v-if="rules.retention_mode === 'top_n'" class="field-row">
          <label>保留数量 N（至少 1）</label>
          <input v-model.number="rules.top_n" type="number" min="1" class="cinema-input cinema-nums" style="width: 120px" />
        </div>

        <div v-if="rules.retention_mode === 'by_type'" class="quota-table">
          <div class="field-row">
            <label class="checkbox-label">
              <input v-model="rules.hdr_merge_group" type="checkbox" />
              <span>HDR10+ / HDR10 / HDR 默认合组（取消可独立配额）</span>
            </label>
          </div>
          <div
            v-for="groupName in ['2160P DV', '2160P HDR', '2160P SDR', '1080P', '720P', 'other']"
            :key="groupName"
            class="quota-row"
          >
            <span class="quota-name cinema-mono">{{ groupName === 'other' ? '其他分辨率' : groupName }}</span>
            <label class="checkbox-label">
              <input v-model="rules.type_quotas[groupName].enabled" type="checkbox" />
              <span>参与规则</span>
            </label>
            <input
              v-model.number="rules.type_quotas[groupName].quota"
              type="number"
              min="0"
              class="cinema-input cinema-nums"
              style="width: 84px"
              :disabled="!rules.type_quotas[groupName].enabled"
            />
            <label v-if="groupName === '1080P'" class="checkbox-label">
              <input v-model="rules.type_quotas['1080P'].zero_when_4k_complete" type="checkbox" />
              <span>有完整 4K 时名额为 0</span>
            </label>
          </div>
          <p class="hint">未识别版本始终转人工确认，不参与默认淘汰；唯一完整版本受兜底保护。</p>
        </div>
      </section>

      <section class="cinema-panel rule-section">
        <h4>2. 同类排序维度（自上而下逐项比较）</h4>
        <div class="dim-list">
          <div v-for="(dim, idx) in (rules.sort_dimensions as Array<any>)" :key="dim.key" class="dim-row">
            <span class="dim-index cinema-mono">{{ idx + 1 }}</span>
            <label class="checkbox-label dim-label">
              <input v-model="dim.enabled" type="checkbox" />
              <span>{{ dim.label }}</span>
            </label>
            <div class="dim-btns">
              <button type="button" class="cinema-icon-btn" :disabled="idx === 0" title="上移" @click="moveDimension(idx, -1)">
                <ArrowUp :size="13" />
              </button>
              <button type="button" class="cinema-icon-btn" :disabled="idx === rules.sort_dimensions.length - 1" title="下移" @click="moveDimension(idx, 1)">
                <ArrowDown :size="13" />
              </button>
            </div>
          </div>
        </div>

        <div class="field-row" style="margin-top: 12px">
          <label>发布组优先顺序（逗号分隔，仅作产品默认值）</label>
          <input v-model="groupPriorityInput" class="cinema-input" placeholder="如 ADWeb, HDSWEB, HHWEB" />
        </div>

        <div class="field-row">
          <label>平均单集大小策略（默认关闭）</label>
          <select v-model="rules.avg_episode_size_mode" class="cinema-select">
            <option value="off">不参与比较</option>
            <option value="larger">体积大优先</option>
            <option value="smaller">体积小优先</option>
          </select>
        </div>
      </section>

      <section class="cinema-panel rule-section">
        <h4><ShieldCheck :size="15" /> 3. 保护项与综艺/通知设置</h4>
        <div class="field-row">
          <label>受保护发布组（默认不淘汰）</label>
          <input v-model="protectedGroupsInput" class="cinema-input" placeholder="逗号分隔，如 WiKi, FRDS" />
        </div>
        <div class="field-row">
          <label>受保护关键词</label>
          <input v-model="protectedKeywordsInput" class="cinema-input" placeholder="收藏版, 导演剪辑版" />
        </div>
        <div class="field-row">
          <label class="checkbox-label">
            <input v-model="rules.protect_active_qb" type="checkbox" />
            <span>保护正在下载或仍需做种的关联文件</span>
          </label>
        </div>
        <div class="field-row">
          <label class="checkbox-label">
            <input v-model="rules.variety_allow_execute" type="checkbox" />
            <span>允许已配置可靠基准的综艺加入批量执行（默认仅允许预览）</span>
          </label>
        </div>

        <div class="notify-box">
          <span class="notify-title">Telegram 通知开关（复用现有通知队列，不含凭据）</span>
          <label class="checkbox-label"><input v-model="telegramEvents.cleanup_error" type="checkbox" /> 异常提醒</label>
          <label class="checkbox-label"><input v-model="telegramEvents.cleanup_done" type="checkbox" /> 完成提醒</label>
          <label class="checkbox-label"><input v-model="telegramEvents.cleanup_summary" type="checkbox" /> 汇总消息</label>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.rules-root { display: flex; flex-direction: column; gap: 14px; }
.rules-header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding: 14px 18px; }
.rules-header h3 { font-size: 15px; font-weight: 600; color: var(--text-primary); }
.rules-header .sub { font-size: 12.5px; color: var(--text-tertiary); margin-top: 2px; }
.rules-actions { display: flex; gap: 8px; }
.rules-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }
.rule-section { padding: 16px 18px; display: flex; flex-direction: column; gap: 12px; }
.rule-section h4 { display: flex; align-items: center; gap: 6px; font-size: 14px; font-weight: 600; color: var(--text-primary); padding-bottom: 8px; border-bottom: 1px solid var(--border-subtle); }
.field-row { display: flex; flex-direction: column; gap: 6px; }
.field-row > label { font-size: 12.5px; color: var(--text-secondary); }
.cinema-input, .cinema-select {
  height: 34px; padding: 0 10px; border-radius: var(--radius-sm);
  border: 1px solid var(--border-default); background: var(--bg-elevated);
  color: var(--text-primary); font-size: 13px;
}
.quota-table { display: flex; flex-direction: column; gap: 8px; }
.quota-row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; padding: 8px 10px; border-radius: var(--radius-sm); background: var(--bg-subtle); border: 1px solid var(--border-subtle); }
.quota-name { width: 92px; font-size: 12.5px; color: var(--text-primary); font-weight: 600; }
.dim-list { display: flex; flex-direction: column; gap: 6px; }
.dim-row { display: flex; align-items: center; gap: 10px; padding: 6px 10px; border-radius: var(--radius-sm); background: var(--bg-subtle); border: 1px solid var(--border-subtle); }
.dim-index { width: 20px; text-align: center; font-size: 12px; color: var(--text-tertiary); }
.dim-label { flex: 1; }
.dim-btns { display: flex; gap: 4px; }
.dim-btns .cinema-icon-btn { width: 28px; height: 28px; }
.checkbox-label { display: inline-flex; align-items: center; gap: 7px; font-size: 12.5px; color: var(--text-secondary); cursor: pointer; }
.hint { font-size: 12px; color: var(--text-tertiary); }
.notify-box { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 16px; padding: 10px 12px; border-radius: var(--radius-sm); background: var(--bg-subtle); border: 1px solid var(--border-subtle); }
.notify-title { width: 100%; font-size: 12px; font-weight: 600; color: var(--text-secondary); }
</style>
