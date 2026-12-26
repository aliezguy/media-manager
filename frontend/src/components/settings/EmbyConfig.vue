<script setup lang="ts">
import { reactive, ref, onMounted } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus'
import draggable from 'vuedraggable'
import {
  Server, Sparkles, Save, PlugZap, Loader2,
  ChevronDown, KeyRound, UserRound, Globe, Link2,
  Cpu, CheckCircle2, XCircle,
  GripVertical, Plus, Trash2
} from 'lucide-vue-next'

// AI Provider 配置项（与后端 config.yaml 的 ai_providers 结构保持一致）
interface AIProvider {
  name: string
  base_url: string
  alt_base_url: string
  api_key: string
  model_name: string
  _dragId?: number  // UI 临时字段：vuedraggable 稳定 key + 展开状态锚点；保存前剥离，不落盘
}

const MAX_PROVIDERS = 6
const ORDINAL_LABELS = ['首选', '次选', '三选', '四选', '五选', '六选']

// UI 临时唯一 id 生成（镜像 MpConfig.vue 的 _dragId 模式）
let _uidCounter = 0
const genDragId = () => ++_uidCounter

const API_URL = ''
const loading = ref(false)
// null | 'testing' | 'ok' | 'fail' —— 连接状态指示（纯前端 UI 状态，不影响数据结构）
const connState = ref<'testing' | 'ok' | 'fail' | null>(null)
const config = reactive({
  emby_host: '',
  emby_api_key: '',
  emby_user_id: '',
  max_actors_per_media: 50,
  enable_emby_avatar_first: false,
  // ★ AI 模型统一配置（首选用于所有 AI 功能；翻译时按 首选→次选→三选 瀑布降级）
  // alt_base_url: 备选接口地址，主地址网络连接不通时（本地调试 vs Docker 部署）自动切换
  ai_providers: [
    { name: '首选', base_url: '', alt_base_url: '', api_key: '', model_name: '' },
    { name: '次选', base_url: '', alt_base_url: '', api_key: '', model_name: '' },
    { name: '三选', base_url: '', alt_base_url: '', api_key: '', model_name: '' }
  ] as AIProvider[]
})

const priorityLabel = (idx: number) => ORDINAL_LABELS[idx] || ('Provider ' + (idx + 1))

const providerStatus = (p: AIProvider | null | undefined) => {
  if (!p) return { text: '未配置', tone: 'off' }
  if (p.model_name && p.api_key) return { text: '已就绪', tone: 'ok' }
  if (p.model_name || p.api_key) return { text: '配置不完整', tone: 'warn' }
  return { text: '未配置', tone: 'off' }
}

// 展开状态按 _dragId 锚定（重排 / 删除后不错位）
const openIds = ref<Set<number>>(new Set())
const isOpen = (p: AIProvider) => p._dragId != null && openIds.value.has(p._dragId)
const toggleProvider = (p: AIProvider) => {
  if (p._dragId == null) return
  const next = new Set(openIds.value)
  if (next.has(p._dragId)) next.delete(p._dragId)
  else next.add(p._dragId)
  openIds.value = next
}
const openAll = () => {
  openIds.value = new Set(
    (config.ai_providers as AIProvider[])
      .map((p) => p._dragId)
      .filter((id): id is number => id != null)
  )
}

onMounted(async () => {
  try {
    const res = await axios.get(`${API_URL}/api/config`)
    const d = res.data || {}
    config.emby_host = d.emby_host || ''
    config.emby_api_key = d.emby_api_key || ''
    config.emby_user_id = d.emby_user_id || ''
    config.max_actors_per_media = typeof d.max_actors_per_media === 'number' ? d.max_actors_per_media : 50
    config.enable_emby_avatar_first = !!d.enable_emby_avatar_first
    // 归一化 Provider 列表：兼容旧配置数据，backfill alt_base_url 与 UI 临时 _dragId
    const providers = Array.isArray(d.ai_providers) ? d.ai_providers : []
    config.ai_providers = providers.map((p: AIProvider) => ({
      ...p,
      alt_base_url: p.alt_base_url || '',
      _dragId: p._dragId ?? genDragId()
    }))
    openAll()
  } catch (e) {}
})

const atCap = () => (config.ai_providers || []).length >= MAX_PROVIDERS

const addProvider = () => {
  if (atCap()) {
    ElMessage.warning(`最多支持 ${MAX_PROVIDERS} 个模型，请先删除再添加`)
    return
  }
  const dragId = genDragId()
  config.ai_providers.push({
    name: priorityLabel(config.ai_providers.length),
    base_url: '',
    alt_base_url: '',
    api_key: '',
    model_name: '',
    _dragId: dragId
  })
  openIds.value = new Set(openIds.value).add(dragId)
}

const removeProvider = (p: AIProvider) => {
  if (p._dragId != null) {
    const next = new Set(openIds.value)
    next.delete(p._dragId)
    openIds.value = next
  }
  const i = config.ai_providers.findIndex((x) => x._dragId === p._dragId)
  if (i >= 0) config.ai_providers.splice(i, 1)
}

// 重排后：默认序数名称跟随新位置；用户自定义名称（如"硅基流动"）不动
const onDragChange = () => {
  config.ai_providers.forEach((p, idx) => {
    if (typeof p.name === 'string' && ORDINAL_LABELS.includes(p.name)) {
      p.name = priorityLabel(idx)
    }
  })
}

// vuedraggable 稳定 key（onMounted / addProvider 保证每项都有 _dragId）
const getProviderKey = (p: AIProvider) => p._dragId ?? -1

// 保存前剥离 UI 临时字段 _dragId + 只提交本 Tab 负责的配置键（后端 /api/config 浅合并）
const cleanPayload = () => ({
  emby_host: config.emby_host,
  emby_api_key: config.emby_api_key,
  emby_user_id: config.emby_user_id,
  max_actors_per_media: config.max_actors_per_media,
  enable_emby_avatar_first: config.enable_emby_avatar_first,
  ai_providers: (config.ai_providers || []).map(({ _dragId, ...p }) => p)
})

const saveConfig = async () => {
  try {
    await axios.post(`${API_URL}/api/config`, cleanPayload())
    ElMessage.success('配置已保存')
  } catch (e) { ElMessage.error('保存失败') }
}

const testConnection = async () => {
  loading.value = true
  connState.value = 'testing'
  try {
    await axios.post(`${API_URL}/api/libraries`, {
      emby_host: config.emby_host,
      emby_api_key: config.emby_api_key,
      emby_user_id: config.emby_user_id
    })
    connState.value = 'ok'
    ElMessage.success('连接成功，API Key 有效')
    await saveConfig()
  } catch (e) {
    connState.value = 'fail'
    ElMessage.error('连接失败: ' + (e instanceof Error ? e.message : String(e)))
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="settings-root">
    <!-- ==================== 吸顶操作栏（保留本 Tab 独立保存/测试逻辑） ==================== -->
    <div class="sticky-bar">
      <div class="min-w-0">
        <h1 class="page-title">Emby & AI</h1>
        <p class="page-subtitle">媒体服务器连接 · 智能模型配置</p>
      </div>
      <div class="sticky-actions">
        <button
          type="button"
          class="btn btn-test"
          :disabled="loading"
          @click="testConnection"
        >
          <Loader2 v-if="loading" :size="15" class="spin" />
          <PlugZap v-else :size="15" />
          <span>测试连接</span>
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="loading"
          @click="saveConfig"
        >
          <Save :size="15" />
          <span>保存配置</span>
        </button>
      </div>
    </div>

    <!-- ==================== 卡片网格：Emby 连接 / 智能服务 ==================== -->
    <div class="content">
      <!-- ==================== Card 1 · Emby 连接设置 ==================== -->
      <section class="config-panel">
        <header class="card-head">
          <div class="icon-badge">
            <Server :size="18" />
          </div>
          <div class="min-w-0 flex-1">
            <h2 class="card-title">Emby 连接设置</h2>
            <p class="card-desc">配置媒体服务器连接信息与访问凭证</p>
          </div>
          <div class="flex-shrink-0">
            <span v-if="connState === 'testing'" class="status-chip st-testing">
              <Loader2 :size="12" class="spin" />测试中
            </span>
            <span v-else-if="connState === 'ok'" class="status-chip st-ok">
              <CheckCircle2 :size="12" />连接正常
            </span>
            <span v-else-if="connState === 'fail'" class="status-chip st-fail">
              <XCircle :size="12" />连接失败
            </span>
          </div>
        </header>

        <div class="card-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><Globe :size="13" />Emby 服务器地址 (URL)</label>
              <el-input v-model="config.emby_host" class="mono-input" placeholder="http://192.168.1.5:8096" />
              <p class="field-tip">内网 IP 或域名，包含端口号</p>
            </div>
            <div>
              <label class="field-label"><Link2 :size="13" />外网访问 URL (可选)</label>
              <el-input disabled class="mono-input" placeholder="暂未启用" />
              <p class="field-tip">用于远程封面图加载等功能</p>
            </div>
            <div>
              <label class="field-label"><KeyRound :size="13" />Emby API Key</label>
              <el-input
                v-model="config.emby_api_key"
                type="password"
                show-password
                class="mono-input"
                placeholder="粘贴你的 API Key"
              />
              <p class="field-tip">在 Emby 后台 → 高级 → API 密钥 中生成</p>
            </div>
            <div>
              <label class="field-label"><UserRound :size="13" />Emby 用户 ID</label>
              <el-input v-model="config.emby_user_id" class="mono-input" placeholder="用户详情页地址栏末端的 ID" />
              <p class="field-tip">打开用户详情页，浏览器地址栏最后的 ID</p>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== Card 2 · 智能服务 / AI 模型配置 ==================== -->
      <section class="config-panel">
        <header class="card-head">
          <div class="icon-badge purple">
            <Sparkles :size="18" />
          </div>
          <div class="min-w-0 flex-1">
            <h2 class="card-title">智能服务 · AI 模型配置</h2>
            <p class="card-desc">多级 Fallback · 所有 AI 功能共用「首选」Provider，翻译按 首选 → 次选 → 三选 瀑布降级</p>
          </div>
        </header>

        <div class="card-body">
          <!-- Provider 可折叠子卡片（拖拽排序 + 增删，上限 6 个） -->
          <div class="provider-list">
            <!-- 空态：未配置任何模型 -->
            <div v-if="!(config.ai_providers || []).length" class="provider-empty">
              <p class="provider-empty-title">尚未配置任何 AI 模型</p>
              <p class="provider-empty-sub">所有 AI 功能（翻译 / 推荐 / 推理 / 打标）将禁用。点击下方「添加模型」开始配置。</p>
            </div>

            <draggable
              v-if="(config.ai_providers || []).length"
              v-model="config.ai_providers"
              class="flex flex-col gap-2.5"
              :animation="220"
              ghost-class="drag-ghost"
              drag-class="drag-live"
              handle=".drag-handle"
              :item-key="getProviderKey"
              @change="onDragChange"
            >
              <template #item="{ element: p, index }">
                <div class="provider-card" :class="{ 'is-open': isOpen(p) }">
                  <div class="provider-head" @click="toggleProvider(p)">
                    <span class="drag-handle" title="拖拽调整优先级" @click.stop>
                      <GripVertical :size="15" />
                    </span>
                    <span class="priority-badge" :class="'badge-' + (index % 3)">
                      <i></i>{{ priorityLabel(index) }}
                    </span>
                    <span class="provider-model cinema-mono">{{ p.model_name || '未配置模型' }}</span>
                    <span class="provider-state" :class="'st-' + providerStatus(p).tone">
                      <i></i>{{ providerStatus(p).text }}
                    </span>
                    <span class="provider-remove" title="删除该模型" @click.stop="removeProvider(p)">
                      <Trash2 :size="14" />
                    </span>
                    <span class="chevron" :class="{ rotated: isOpen(p) }">
                      <ChevronDown :size="15" />
                    </span>
                  </div>

                  <div class="provider-body" :class="{ hidden: !isOpen(p) }">
                    <div class="provider-body-inner">
                      <div class="grid grid-cols-1 gap-x-6 gap-y-4 md:grid-cols-2">
                        <div>
                          <label class="field-label">名称（用于日志标识）</label>
                          <el-input v-model="p.name" placeholder="如：硅基流动 / OpenAI官方" />
                        </div>
                        <div>
                          <label class="field-label"><Cpu :size="13" />模型名称 (Model)</label>
                          <el-input v-model="p.model_name" class="mono-input" placeholder="deepseek-ai/DeepSeek-V3" />
                        </div>
                      </div>
                      <div class="mt-4">
                        <label class="field-label"><Link2 :size="13" />接口地址 (Base URL)</label>
                        <el-input v-model="p.base_url" class="mono-input" placeholder="https://api.siliconflow.cn/v1（留空使用 OpenAI 默认地址）" />
                      </div>
                      <div class="mt-4">
                        <label class="field-label"><Globe :size="13" />备选接口地址 (Alt Base URL)</label>
                        <el-input v-model="p.alt_base_url" class="mono-input" placeholder="例如：http://host.docker.internal:11434/v1 (用于 Docker 兜底)" />
                        <p class="field-tip">非必填。主地址网络连接不通时（本地调试 vs Docker 部署）自动切换到此地址重试</p>
                      </div>
                      <div class="mt-4">
                        <label class="field-label"><KeyRound :size="13" />API Key</label>
                        <el-input v-model="p.api_key" type="password" show-password class="mono-input" placeholder="sk-..." />
                      </div>
                    </div>
                  </div>
                </div>
              </template>
            </draggable>

            <!-- 添加模型按钮（达上限禁用） -->
            <button
              type="button"
              class="provider-add"
              :disabled="atCap()"
              @click="addProvider"
            >
              <Plus :size="15" />
              {{ atCap() ? `已达上限（${MAX_PROVIDERS} 个）` : '添加模型' }}
            </button>
          </div>

          <!-- 多模型降级说明 -->
          <div class="ai-note">
            <div class="ai-note-icon"><Sparkles :size="14" /></div>
            <p>
              所有 AI 功能（翻译 / 推荐 / 推理 / 打标）统一使用<b>首选</b> Provider；翻译人名、角色名时额外按
              <b>首选 → 次选 → 三选</b> 瀑布降级，当前 API 限流或报错自动切换下一个。每个 Provider 的
              <b>备选接口地址</b>用于主地址网络连接不通时（如本地 VS Code 调试 ↔ Docker 容器部署）自动切换重试。
              缺少 API Key 或模型名的 Provider 会自动跳过；三项均未配置时 AI 功能将禁用。
            </p>
          </div>

          <!-- 附加智能服务参数 -->
          <div class="extra-params grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label">最大入库演员数</label>
              <el-input-number
                v-model="config.max_actors_per_media"
                class="cinema-nums"
                :min="1"
                :max="200"
                :step="5"
                controls-position="right"
              />
              <p class="field-tip">抓取全量构建匹配字典，回写 Emby 和入库时截断到此数量</p>
            </div>
            <div>
              <label class="field-label">Emby 原生头像优先 (L0.5)</label>
              <div class="switch-row">
                <el-switch v-model="config.enable_emby_avatar_first" />
                <span class="switch-hint">{{ config.enable_emby_avatar_first ? '已开启 - 优先使用 Emby 头像' : '已关闭 - 走豆瓣/TMDB 获取' }}</span>
              </div>
              <p class="field-tip">开启后在演员画像解析时，L0.5 优先通过 Emby API 获取头像，命中则跳过豆瓣和 TMDB 外部请求。适用于 TMDB 代理不稳定 (503) 的网络环境。</p>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped lang="postcss">
/* ==================== 根容器 ==================== */
.settings-root {
  max-width: 1080px;
  margin: 0 auto;
  padding: 0 24px 40px;
}

/* ==================== 吸顶操作栏 ==================== */
.sticky-bar {
  position: sticky;
  top: 0;
  z-index: 30;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px 16px;
  flex-wrap: wrap;
  padding: 16px 0 14px;
  margin-bottom: 18px;
  background: var(--bg-overlay);
  backdrop-filter: blur(14px) saturate(130%);
  -webkit-backdrop-filter: blur(14px) saturate(130%);
  border-bottom: 1px solid var(--border-subtle);
}

.page-title {
  font-size: 17px;
  font-weight: 600;
  line-height: 1.25;
  letter-spacing: -0.02em;
  color: var(--text-primary);
}

.page-subtitle {
  margin-top: 2px;
  font-size: 12px;
  color: var(--text-tertiary);
}

.sticky-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* ==================== 内容区 ==================== */
.content {
  display: grid;
  grid-template-columns: 1fr;
  gap: 18px;
}

/* ==================== Obsidian Cinema 面板 ==================== */
.config-panel {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--bg-surface);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--specular-top), 0 1px 2px rgba(0, 0, 0, 0.35);
}

.card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  padding: 16px 20px;
  border-bottom: 1px solid var(--border-subtle);
}

.card-title {
  font-size: 14.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--text-primary);
}

.card-desc {
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.45;
  color: var(--text-tertiary);
}

.card-body {
  padding: 20px;
}

/* 图标徽章 */
.icon-badge {
  width: 36px;
  height: 36px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-sm);
  color: var(--accent-primary);
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
}

.icon-badge.purple {
  color: var(--accent-purple);
  background: var(--accent-purple-soft);
  border-color: var(--accent-purple-border);
}

/* 连接状态徽章 */
.status-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  border-radius: var(--radius-xs);
  font-size: 11.5px;
  font-weight: 500;
  border: 1px solid;
}

.st-testing {
  color: #93B4FF;
  border-color: var(--accent-primary-border);
  background: var(--accent-primary-soft);
}

.st-ok {
  color: #6EE7B7;
  border-color: var(--accent-green-border);
  background: var(--accent-green-soft);
}

.st-fail {
  color: #FCA5A5;
  border-color: var(--accent-red-border);
  background: var(--accent-red-soft);
}

/* ==================== 字段 ==================== */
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
}

.field-tip {
  margin-top: 6px;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-tertiary);
}

.mono-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 12.5px;
}

:deep(.el-input.is-disabled .el-input__wrapper) {
  background-color: var(--bg-subtle) !important;
  box-shadow: 0 0 0 1px var(--border-subtle) inset !important;
}

:deep(.el-input__password) {
  color: var(--text-tertiary);
}

:deep(.el-input__password:hover) {
  color: var(--text-primary);
}

/* InputNumber */
:deep(.el-input-number) {
  width: 100%;
}

:deep(.el-input-number .el-input__inner) {
  font-variant-numeric: tabular-nums;
}

:deep(.el-input-number__decrease),
:deep(.el-input-number__increase) {
  background: var(--bg-subtle);
  color: var(--text-secondary);
  border-color: var(--border-default);
}

:deep(.el-input-number__decrease:hover),
:deep(.el-input-number__increase:hover) {
  color: var(--text-primary);
  background: var(--bg-active);
}

.switch-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 36px;
}

.switch-hint {
  font-size: 12.5px;
  color: var(--text-secondary);
}

.extra-params {
  margin-top: 18px;
  padding-top: 18px;
  border-top: 1px solid var(--border-subtle);
}

/* ==================== AI Provider 子卡片 ==================== */
.provider-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.provider-card {
  position: relative;
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  border: 1px solid var(--border-default);
  transition: border-color 0.16s ease, background-color 0.16s ease;
  overflow: hidden;
}

.provider-card:hover {
  border-color: var(--border-hover);
}

.provider-card.is-open {
  border-color: var(--border-hover);
  background: #10131A;
}

.provider-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 12px 14px;
  cursor: pointer;
  user-select: none;
  -webkit-tap-highlight-color: transparent;
}

.provider-model {
  flex: 1;
  min-width: 0;
  font-size: 12.5px;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.provider-state {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.provider-state i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-faint);
}

.provider-state.st-ok i {
  background: var(--accent-green);
}

.provider-state.st-ok {
  color: #6EE7B7;
}

.provider-state.st-warn i {
  background: var(--accent-yellow);
}

.provider-state.st-warn {
  color: #FCD34D;
}

.provider-state.st-off i {
  background: var(--text-faint);
}

.chevron {
  display: flex;
  color: var(--text-tertiary);
  transition: transform 0.2s ease, color 0.16s ease;
}

.chevron.rotated {
  transform: rotate(180deg);
  color: var(--text-primary);
}

/* 展开/收起动画 */
.provider-body {
  display: grid;
  grid-template-rows: 1fr;
  opacity: 1;
  transition: grid-template-rows 0.22s ease, opacity 0.18s ease;
}

.provider-body.hidden {
  grid-template-rows: 0fr;
  opacity: 0;
}

.provider-body-inner {
  overflow: hidden;
  min-height: 0;
  padding: 4px 14px 16px;
  border-top: 1px solid var(--border-subtle);
}

/* 优先级胶囊 */
.priority-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  font-size: 11.5px;
  font-weight: 600;
  border: 1px solid;
  flex-shrink: 0;
}

.priority-badge i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
}

.badge-0 {
  color: #93B4FF;
  border-color: var(--accent-primary-border);
  background: var(--accent-primary-soft);
}

.badge-1 {
  color: #C4B5FD;
  border-color: var(--accent-purple-border);
  background: var(--accent-purple-soft);
}

.badge-2 {
  color: #6EE7B7;
  border-color: var(--accent-green-border);
  background: var(--accent-green-soft);
}

/* 多模型降级说明 */
.ai-note {
  display: flex;
  gap: 10px;
  margin-top: 16px;
  padding: 12px 14px;
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
}

.ai-note-icon {
  flex-shrink: 0;
  display: flex;
  margin-top: 2px;
  color: var(--accent-purple);
}

.ai-note p {
  font-size: 12px;
  line-height: 1.65;
  color: var(--text-secondary);
}

.ai-note b {
  color: var(--text-primary);
  font-weight: 600;
}

/* ==================== 按钮 ==================== */
.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-primary);
  font-size: 13px;
  font-weight: 500;
  font-family: inherit;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease, opacity 0.16s ease;
}

.btn:disabled {
  opacity: 0.48;
  cursor: not-allowed;
}

.btn-test {
  background: var(--bg-elevated);
  color: var(--text-primary);
  border-color: var(--border-default);
}

.btn-test:hover:not(:disabled) {
  background: var(--bg-active);
  border-color: var(--border-hover);
  color: #FFFFFF;
}

.btn-primary {
  background: var(--accent-primary);
  border-color: transparent;
  color: #FFFFFF;
}

.btn-primary:hover:not(:disabled) {
  background: var(--accent-primary-hover);
  border-color: transparent;
  color: #FFFFFF;
}

/* ==================== 动画 ==================== */
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.spin {
  animation: spin 1s linear infinite;
}

/* ==================== AI Provider 拖拽排序 + 增删 ==================== */
.drag-handle {
  display: inline-flex;
  align-items: center;
  color: var(--text-faint);
  cursor: grab;
  user-select: none;
  transition: color 0.16s ease;
}

.drag-handle:hover {
  color: var(--text-secondary);
}

.drag-handle:active {
  cursor: grabbing;
}

.provider-remove {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: var(--radius-xs);
  color: var(--text-tertiary);
  cursor: pointer;
  transition: color 0.16s ease, background-color 0.16s ease;
}

.provider-remove:hover {
  color: #FCA5A5;
  background: var(--accent-red-soft);
}

:deep(.drag-ghost) {
  opacity: 0.35;
  background: var(--accent-primary-soft) !important;
  border: 1px dashed var(--accent-primary-border) !important;
  border-radius: var(--radius-md);
}

:deep(.drag-live) {
  box-shadow: var(--shadow-md) !important;
  z-index: 1000 !important;
  cursor: grabbing !important;
  background: var(--bg-elevated) !important;
  border-color: var(--accent-primary-border) !important;
}

.provider-add {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
  height: 38px;
  border: 1px dashed var(--border-hover);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  font-family: inherit;
  cursor: pointer;
  transition: border-color 0.16s ease, color 0.16s ease, background-color 0.16s ease;
}

.provider-add:hover:not(:disabled) {
  border-color: var(--accent-primary-border);
  color: var(--text-primary);
  background: var(--accent-primary-soft);
}

.provider-add:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.provider-empty {
  padding: 24px 16px;
  text-align: center;
  border: 1px dashed var(--border-default);
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
}

.provider-empty-title {
  margin: 0 0 4px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-primary);
}

.provider-empty-sub {
  margin: 0;
  font-size: 12px;
  color: var(--text-tertiary);
}

/* ==================== 响应式 & 无障碍 ==================== */
@media (max-width: 768px) {
  .settings-root {
    padding: 0 12px 32px;
  }

  .sticky-bar {
    padding: 12px 0;
    margin-bottom: 14px;
  }

  .page-title {
    font-size: 16px;
  }

  .sticky-actions {
    width: 100%;
  }

  .btn {
    flex: 1;
  }

  .card-head {
    padding: 14px 16px;
  }

  .card-body {
    padding: 16px;
  }

  .provider-model {
    flex-basis: 100%;
    order: 3;
  }
}

@media (prefers-reduced-motion: reduce) {
  .spin,
  .chevron,
  .provider-body,
  .btn {
    animation: none !important;
    transition: none !important;
  }
}
</style>
