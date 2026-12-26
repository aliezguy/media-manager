<script setup lang="ts">
import { reactive, ref, onMounted } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus'
import {
  Sparkles, Languages, Timer, Film, Save, CalendarClock, Cpu
} from 'lucide-vue-next'

const API_URL = ''

// AI 补全 / 汉化调参（与后端 config.yaml 键一致；保存只提交本 Tab 的键，后端浅合并）
const config = reactive({
  // 演员元数据 AI 补全
  actor_ai_enabled: true,
  actor_ai_local_first: true,
  llm_cooldown_days: 7,
  // 全库 Overview 汉化
  overview_translation_enabled: true,
  overview_local_first: true,
  overview_chinese_ratio: 0.5,
  overview_max_tokens: 1500,
  overview_job: { library_ids: [] as string[], cron_expression: '0 5 * * *', is_active: false, last_run_at: null as string | null },
  // 请求预算（豆瓣 / TMDB / Emby 回写）
  request_budget: { douban_per_series: 30, tmdb_per_min: 60, emby_writeback_per_series: 50 },
  // 演员简介 / 分集
  actor_bio_inline_enabled: false,
  sinicize_translate_episode_overviews: true
})

// library_ids 数组 ↔ 逗号分隔文本（UI 友好输入）
const libraryIdsText = ref('')

onMounted(async () => {
  try {
    const res = await axios.get(`${API_URL}/api/config`)
    const d = res.data || {}
    config.actor_ai_enabled = d.actor_ai_enabled !== false
    config.actor_ai_local_first = d.actor_ai_local_first !== false
    config.llm_cooldown_days = typeof d.llm_cooldown_days === 'number' ? d.llm_cooldown_days : 7
    config.overview_translation_enabled = d.overview_translation_enabled !== false
    config.overview_local_first = d.overview_local_first !== false
    config.overview_chinese_ratio = typeof d.overview_chinese_ratio === 'number' ? d.overview_chinese_ratio : 0.5
    config.overview_max_tokens = typeof d.overview_max_tokens === 'number' ? d.overview_max_tokens : 1500
    const job = d.overview_job || {}
    config.overview_job = {
      library_ids: Array.isArray(job.library_ids) ? job.library_ids.map(String) : [],
      cron_expression: job.cron_expression || '0 5 * * *',
      is_active: !!job.is_active,
      last_run_at: job.last_run_at ?? null
    }
    libraryIdsText.value = config.overview_job.library_ids.join(',')
    const rb = d.request_budget || {}
    config.request_budget = {
      douban_per_series: typeof rb.douban_per_series === 'number' ? rb.douban_per_series : 30,
      tmdb_per_min: typeof rb.tmdb_per_min === 'number' ? rb.tmdb_per_min : 60,
      emby_writeback_per_series: typeof rb.emby_writeback_per_series === 'number' ? rb.emby_writeback_per_series : 50
    }
    config.actor_bio_inline_enabled = !!d.actor_bio_inline_enabled
    config.sinicize_translate_episode_overviews = d.sinicize_translate_episode_overviews !== false
  } catch (e) {}
})

const cleanPayload = () => {
  const libIds = libraryIdsText.value.split(',').map(s => s.trim()).filter(Boolean)
  return {
    actor_ai_enabled: config.actor_ai_enabled,
    actor_ai_local_first: config.actor_ai_local_first,
    llm_cooldown_days: config.llm_cooldown_days,
    overview_translation_enabled: config.overview_translation_enabled,
    overview_local_first: config.overview_local_first,
    overview_chinese_ratio: config.overview_chinese_ratio,
    overview_max_tokens: config.overview_max_tokens,
    overview_job: { ...config.overview_job, library_ids: libIds },
    request_budget: { ...config.request_budget },
    actor_bio_inline_enabled: config.actor_bio_inline_enabled,
    sinicize_translate_episode_overviews: config.sinicize_translate_episode_overviews
  }
}

const saveConfig = async () => {
  try {
    await axios.post(`${API_URL}/api/config`, cleanPayload())
    ElMessage.success('配置已保存')
  } catch (e) { ElMessage.error('保存失败') }
}
</script>

<template>
  <div class="settings-root">
    <!-- ==================== 吸顶页头 ==================== -->
    <header class="cinema-header">
      <div class="cinema-header-title-group">
        <div class="cinema-header-title-row">
          <h1 class="cinema-title">AI · 汉化调参</h1>
        </div>
        <p class="cinema-subtitle">演员元数据 AI 补全 · 全库 Overview 汉化 · 请求预算 · 分集简介</p>
      </div>
      <div class="cinema-header-actions">
        <button
          type="button"
          class="cinema-btn cinema-btn--primary"
          @click="saveConfig"
        >
          <Save :size="15" />
          <span>保存配置</span>
        </button>
      </div>
    </header>

    <div class="settings-body">
      <!-- ==================== 演员元数据 AI 补全 ==================== -->
      <section class="cinema-panel config-section">
        <header class="section-head">
          <div class="section-icon section-icon--primary">
            <Sparkles :size="18" />
          </div>
          <div class="section-meta">
            <h2 class="section-title">演员元数据 AI 补全</h2>
            <p class="section-desc">出生地汉化 + 空值补全，严格防伪 NULL</p>
          </div>
        </header>
        <div class="section-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><Sparkles :size="13" />AI 补全总开关</label>
              <div class="switch-row">
                <el-switch v-model="config.actor_ai_enabled" />
                <span class="cinema-pill" :class="config.actor_ai_enabled ? 'cinema-pill--success' : ''">
                  {{ config.actor_ai_enabled ? '已开启' : '已关闭' }}
                </span>
              </div>
              <p class="field-tip">关闭后跳过所有演员元数据 LLM 调用（仅用 TMDB/豆瓣免费元数据）</p>
            </div>
            <div>
              <label class="field-label"><Cpu :size="13" />本地大模型优先</label>
              <div class="switch-row">
                <el-switch v-model="config.actor_ai_local_first" />
                <span class="cinema-pill" :class="config.actor_ai_local_first ? 'cinema-pill--primary' : ''">
                  {{ config.actor_ai_local_first ? '本地优先' : '云端优先' }}
                </span>
              </div>
              <p class="field-tip">本地 qwen2.5 优先（ollama），翻译不到再走其他 Provider</p>
            </div>
            <div>
              <label class="field-label"><Timer :size="13" />LLM 冷静期（天）</label>
              <el-input-number
                v-model="config.llm_cooldown_days"
                :min="-1"
                :max="365"
                controls-position="right"
                class="mono-number"
              />
              <p class="field-tip">-1 无限期（未知永不再查）· 0 无冷静期 · N 天内不重查</p>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== 全库 Overview 汉化 ==================== -->
      <section class="cinema-panel config-section">
        <header class="section-head">
          <div class="section-icon section-icon--purple">
            <Languages :size="18" />
          </div>
          <div class="section-meta">
            <h2 class="section-title">全库 Overview 汉化</h2>
            <p class="section-desc">本地 qwen 优先，失败/超时云端兜底；定时任务扫描翻译</p>
          </div>
        </header>
        <div class="section-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><Languages :size="13" />汉化总开关</label>
              <div class="switch-row">
                <el-switch v-model="config.overview_translation_enabled" />
                <span class="cinema-pill" :class="config.overview_translation_enabled ? 'cinema-pill--success' : ''">
                  {{ config.overview_translation_enabled ? '已开启' : '已关闭' }}
                </span>
              </div>
              <p class="field-tip">False 时全库汉化任务不执行</p>
            </div>
            <div>
              <label class="field-label"><Cpu :size="13" />本地优先</label>
              <div class="switch-row">
                <el-switch v-model="config.overview_local_first" />
                <span class="cinema-pill" :class="config.overview_local_first ? 'cinema-pill--primary' : ''">
                  {{ config.overview_local_first ? '本地优先' : '云端优先' }}
                </span>
              </div>
              <p class="field-tip">本地 qwen 优先，超时/失败/NULL/未过中文校验 → 云端兜底</p>
            </div>
            <div>
              <label class="field-label">中文判定阈值</label>
              <el-input-number
                v-model="config.overview_chinese_ratio"
                :min="0"
                :max="1"
                :step="0.05"
                controls-position="right"
                class="mono-number"
              />
              <p class="field-tip">「已中文」判定阈值（is_already_chinese），默认 0.5</p>
            </div>
            <div>
              <label class="field-label">翻译输出上限（tokens）</label>
              <el-input-number
                v-model="config.overview_max_tokens"
                :min="200"
                :max="8000"
                :step="100"
                controls-position="right"
                class="mono-number"
              />
              <p class="field-tip">单条简介翻译输出 token 上限</p>
            </div>
          </div>

          <!-- 定时任务 -->
          <div class="subsection-grid grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><CalendarClock :size="13" />定时扫描任务</label>
              <div class="switch-row">
                <el-switch v-model="config.overview_job.is_active" />
                <span class="cinema-pill" :class="config.overview_job.is_active ? 'cinema-pill--success' : ''">
                  {{ config.overview_job.is_active ? '已启用' : '已停用' }}
                </span>
              </div>
              <p class="field-tip">启用的定时任务按下方 cron 周期扫描全库翻译 Overview</p>
            </div>
            <div>
              <label class="field-label"><CalendarClock :size="13" />Cron 表达式</label>
              <el-input
                v-model="config.overview_job.cron_expression"
                class="mono-input"
                placeholder="0 5 * * *"
              />
              <p class="field-tip">标准 5 段 cron，默认每天 05:00</p>
            </div>
            <div>
              <label class="field-label">目标媒体库 ID（逗号分隔）</label>
              <el-input
                v-model="libraryIdsText"
                class="mono-input"
                placeholder="1875208, 2134785"
              />
              <p class="field-tip">多个库用逗号分隔；留空表示默认范围</p>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== 请求预算 ==================== -->
      <section class="cinema-panel config-section">
        <header class="section-head">
          <div class="section-icon section-icon--yellow">
            <Timer :size="18" />
          </div>
          <div class="section-meta">
            <h2 class="section-title">请求预算</h2>
            <p class="section-desc">进程级每 Provider 令牌桶，防止接口被限流</p>
          </div>
        </header>
        <div class="section-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-3">
            <div>
              <label class="field-label">豆瓣 / 系列</label>
              <el-input-number
                v-model="config.request_budget.douban_per_series"
                :min="0"
                :max="500"
                :step="5"
                controls-position="right"
                class="mono-number"
              />
              <p class="field-tip">单个系列最多请求豆瓣次数</p>
            </div>
            <div>
              <label class="field-label">TMDB / 分钟</label>
              <el-input-number
                v-model="config.request_budget.tmdb_per_min"
                :min="0"
                :max="1000"
                :step="10"
                controls-position="right"
                class="mono-number"
              />
              <p class="field-tip">每分钟 TMDB 请求上限</p>
            </div>
            <div>
              <label class="field-label">Emby 回写 / 系列</label>
              <el-input-number
                v-model="config.request_budget.emby_writeback_per_series"
                :min="0"
                :max="500"
                :step="5"
                controls-position="right"
                class="mono-number"
              />
              <p class="field-tip">单个系列回写 Emby 请求上限</p>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== 演员简介 / 分集 ==================== -->
      <section class="cinema-panel config-section">
        <header class="section-head">
          <div class="section-icon section-icon--green">
            <Film :size="18" />
          </div>
          <div class="section-meta">
            <h2 class="section-title">演员简介 / 分集</h2>
            <p class="section-desc">汉化时是否内联补简介、是否顺带翻译分集简介</p>
          </div>
        </header>
        <div class="section-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><Film :size="13" />汉化/审计内联补演员简介</label>
              <div class="switch-row">
                <el-switch v-model="config.actor_bio_inline_enabled" />
                <span class="cinema-pill" :class="config.actor_bio_inline_enabled ? 'cinema-pill--warning' : ''">
                  {{ config.actor_bio_inline_enabled ? '已开启（慢）' : '已关闭（快，走独立修复）' }}
                </span>
              </div>
              <p class="field-tip">False（默认）= 汉化/审计只建身份，不逐演员触发 LLM 简介补全；演员库刷新/修复路径不受影响</p>
            </div>
            <div>
              <label class="field-label"><Languages :size="13" />汉化 Series 顺带翻译分集简介</label>
              <div class="switch-row">
                <el-switch v-model="config.sinicize_translate_episode_overviews" />
                <span class="cinema-pill" :class="config.sinicize_translate_episode_overviews ? 'cinema-pill--success' : ''">
                  {{ config.sinicize_translate_episode_overviews ? '已开启' : '已关闭' }}
                </span>
              </div>
              <p class="field-tip">汉化时对非中文分集简介调 LLM 翻译并写回 Emby + 落库，整部剧全中文</p>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped lang="postcss">
/* ==================== 页面布局 ==================== */
.settings-root {
  min-height: 100%;
}

.settings-body {
  max-width: 1080px;
  margin: 0 auto;
  padding: 20px 24px 40px;
  display: grid;
  grid-template-columns: 1fr;
  gap: 16px;
}

/* ==================== 配置分组面板 ==================== */
.config-section {
  overflow: hidden;
}

.section-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 20px;
  border-bottom: 1px solid var(--border-subtle);
  background: rgba(255, 255, 255, 0.015);
}

.section-icon {
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-sm);
}

.section-icon--primary {
  color: #93B4FF;
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
}

.section-icon--purple {
  color: #C4B5FD;
  background: var(--accent-purple-soft);
  border: 1px solid var(--accent-purple-border);
}

.section-icon--yellow {
  color: #FCD34D;
  background: var(--accent-yellow-soft);
  border: 1px solid var(--accent-yellow-border);
}

.section-icon--green {
  color: #6EE7B7;
  background: var(--accent-green-soft);
  border: 1px solid var(--accent-green-border);
}

.section-meta {
  min-width: 0;
  flex: 1;
}

.section-title {
  font-size: 14.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--text-primary);
  line-height: 1.35;
}

.section-desc {
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.45;
  color: var(--text-tertiary);
}

.section-body {
  padding: 20px;
}

.subsection-grid {
  margin-top: 20px;
  padding-top: 20px;
  border-top: 1px solid var(--border-subtle);
}

/* ==================== 表单字段 ==================== */
.field-label {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 7px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--text-secondary);
}

.field-label svg {
  color: var(--text-tertiary);
  flex-shrink: 0;
}

.field-tip {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-tertiary);
}

.switch-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 32px;
}

.mono-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 13px;
}

.mono-number {
  width: 100%;
  max-width: 240px;
}

.mono-number :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  text-align: left;
  font-size: 13px;
}

.mono-number :deep(.el-input-number__increase),
.mono-number :deep(.el-input-number__decrease) {
  background: var(--bg-subtle);
  border-color: var(--border-subtle);
  color: var(--text-secondary);
  transition: background-color 0.15s ease, color 0.15s ease;
}

.mono-number :deep(.el-input-number__increase:hover),
.mono-number :deep(.el-input-number__decrease:hover) {
  background: var(--bg-active);
  color: var(--text-primary);
}

/* ==================== 移动端响应式 ==================== */
@media (max-width: 768px) {
  .settings-body {
    padding: 14px 12px 32px;
    gap: 12px;
  }

  .section-head {
    padding: 12px 16px;
  }

  .section-body {
    padding: 16px;
  }

  .mono-number {
    max-width: 100%;
  }

  .cinema-header-actions {
    width: 100%;
  }

  .cinema-header-actions .cinema-btn {
    flex: 1;
  }
}
</style>
