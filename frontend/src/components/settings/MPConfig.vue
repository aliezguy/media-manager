<script setup lang="ts">
import { reactive, onMounted, ref, computed } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  SlidersHorizontal, BellRing, Download, Plus, Pencil, Trash2,
  ArrowUp, ArrowDown, RefreshCw, Globe, UserRound, Lock, KeyRound, Save, ClipboardList, Database
} from 'lucide-vue-next'
import draggable from 'vuedraggable'

// MP 站点选项（/api/resources 的 sites 返回项）
interface MpSite {
  id: string | number
  name: string
}

// MP 资源项（filter_groups / downloaders 返回项，仅 name）
interface MpResource {
  name: string
}

// 洗版/订阅策略（与后端 config.yaml wash_schemes / subscribe_schemes 结构一致）
interface MpScheme {
  _dragId?: number
  name: string
  keywords: string[]
  sites: Array<string | number>
  filter_groups: string[]
  downloader: string
  quality: string
  active: boolean
}

// 本地开发用空字符串，自动适配
const API_URL = ''

// 拖拽排序 — 为每个策略生成唯一 key
let _uidCounter = 0
const getItemKey = (item: MpScheme) => {
  if (!item._dragId) item._dragId = ++_uidCounter
  return item._dragId
}

// 拖拽结束后自动保存
const onDragEnd = () => {
  saveConfig()
}

// 全局配置结构
const config = reactive({
  mp_host: '',
  mp_username: '',
  mp_password: '',
  tmdb_api_key: '',
  tmdb_base_url: '',
  douban_cookie: '',
  douban_enabled: true,
  wash_schemes: [] as MpScheme[],
  subscribe_schemes: [] as MpScheme[]
})

// UI 状态
const activeTab = ref('subscribe')
const options = reactive({
  sites: [] as MpSite[],
  filter_groups: [] as MpResource[],
  downloaders: [] as MpResource[]
})
const loadingRes = ref(false)
const qualityOptions = ['全部','蓝光原盘', 'WEB-DL', 'BluRay', 'UHD', 'Remux', 'HDTV', 'H265', 'H264']

// 弹窗状态
const dialogVisible = ref(false)
const isEditMode = ref(false)
const editIndex = ref(-1)
const inputKeyword = ref('')

// 编辑中的策略对象
const editingScheme = reactive({
  name: '',
  keywords: [] as string[],
  sites: [] as Array<string | number>,
  filter_groups: [] as string[],
  downloader: '', quality: '', active: true
})

// 计算当前正在操作哪个列表（支持拖拽排序的双向绑定）
const currentSchemes = computed({
  get() {
    return activeTab.value === 'wash' ? config.wash_schemes : config.subscribe_schemes
  },
  set(val) {
    if (activeTab.value === 'wash') {
      config.wash_schemes = val
    } else {
      config.subscribe_schemes = val
    }
  }
})

onMounted(async () => {
  await loadConfig()
  fetchResources(true)
})

// 加载配置
const loadConfig = async () => {
  try {
    const res = await axios.get(`${API_URL}/api/config`)
    if (res.data) {
      Object.assign(config, res.data)
      if (!config.wash_schemes) config.wash_schemes = []
      if (!config.subscribe_schemes) config.subscribe_schemes = []
    }
  } catch(e) { ElMessage.error('加载配置失败') }
}

// 保存配置
const saveConfig = async () => {
  try {
    await axios.post(`${API_URL}/api/config`, config)
    ElMessage.success('配置已保存')
  } catch(e) { ElMessage.error('保存失败') }
}

// 获取 MP 资源
const fetchResources = async (silent=false) => {
  if(!config.mp_host) return
  loadingRes.value = true
  try {
    const res = await axios.get(`${API_URL}/api/resources`)
    if (res.data) {
      options.sites = res.data.sites || []
      options.filter_groups = res.data.filter_groups || []
      options.downloaders = res.data.downloaders || []
      if(!silent) ElMessage.success('MP 资源同步完成')
    }
  } catch(e) { if(!silent) ElMessage.error('同步失败，请检查 MP 连接') }
  finally { loadingRes.value = false }
}

const getSiteName = (id: string | number) => {
  const s = options.sites.find(item => item.id === id)
  return s ? s.name : id
}

// === 策略操作 ===
const openAddDialog = () => {
  isEditMode.value = false
  Object.assign(editingScheme, {
    name: '新策略', keywords: [], sites: [], filter_groups: [],
    downloader: '', quality: '', active: true
  })
  dialogVisible.value = true
  if (options.filter_groups.length === 0) fetchResources(true)
}

const openEditDialog = (index: number, row: MpScheme) => {
  isEditMode.value = true
  editIndex.value = index
  Object.assign(editingScheme, JSON.parse(JSON.stringify(row)))
  dialogVisible.value = true
}

const deleteScheme = async (index: number) => {
  await ElMessageBox.confirm('确定删除该策略吗？', '提示', { type: 'warning' })
  currentSchemes.value.splice(index, 1)
  saveConfig()
}

const confirmScheme = () => {
  const finalScheme = JSON.parse(JSON.stringify(editingScheme))
  if(isEditMode.value) {
    currentSchemes.value[editIndex.value] = finalScheme
  } else {
    currentSchemes.value.push(finalScheme)
  }
  dialogVisible.value = false
  saveConfig()
}

const moveScheme = (index: number, direction: 'up' | 'down') => {
  const arr = currentSchemes.value
  if (direction === 'up' && index > 0) {
    [arr[index], arr[index - 1]] = [arr[index - 1], arr[index]]
  } else if (direction === 'down' && index < arr.length - 1) {
    [arr[index], arr[index + 1]] = [arr[index + 1], arr[index]]
  }
  saveConfig()
}

const addKeyword = () => {
  if (inputKeyword.value && !editingScheme.keywords.includes(inputKeyword.value)) {
    editingScheme.keywords.push(inputKeyword.value)
    inputKeyword.value = ''
  }
}
const removeKeyword = (tag: string) => {
  editingScheme.keywords = editingScheme.keywords.filter(k => k !== tag)
}
</script>

<template>
  <div class="mp-container">
    <!-- ==================== 基础设置卡片 ==================== -->
    <section class="config-panel">
      <header class="card-head">
        <div class="icon-badge">
          <SlidersHorizontal :size="18" />
        </div>
        <div class="min-w-0 flex-1">
          <h2 class="card-title">基础设置 & 连接</h2>
          <p class="card-desc">MoviePilot / TMDB 连接参数</p>
        </div>
      </header>

      <div class="card-body">
        <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-3">
          <div>
            <label class="field-label"><Globe :size="13" />MoviePilot 地址</label>
            <el-input v-model="config.mp_host" class="mono-input" placeholder="http://ip:3000" />
          </div>
          <div>
            <label class="field-label"><UserRound :size="13" />MP 用户名</label>
            <el-input v-model="config.mp_username" />
          </div>
          <div>
            <label class="field-label"><Lock :size="13" />MP 密码</label>
            <el-input v-model="config.mp_password" type="password" show-password />
          </div>
        </div>

        <div class="mt-5">
          <label class="field-label"><KeyRound :size="13" />TMDB API Key（用于自动分类）</label>
          <el-input v-model="config.tmdb_api_key" type="password" show-password class="mono-input" placeholder="请输入 TMDB Key" />
          <p class="field-tip">配置后，新增订阅将根据 TMDB 信息自动归类（如：日韩剧、综艺）。</p>
        </div>

        <!-- 保存按钮栏 -->
        <div class="action-bar">
          <button type="button" class="btn btn-primary" @click="saveConfig">
            <Save :size="15" />保存全部配置
          </button>
        </div>
      </div>
    </section>

    <!-- ==================== 数据源卡片 ==================== -->
    <section class="config-panel">
      <header class="card-head">
        <div class="icon-badge purple">
          <Database :size="18" />
        </div>
        <div class="min-w-0 flex-1">
          <h2 class="card-title">数据源（TMDB / 豆瓣）</h2>
          <p class="card-desc">自动分类 / 媒体信息汉化的外部数据接口</p>
        </div>
      </header>

      <div class="card-body">
        <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
          <div>
            <label class="field-label"><Globe :size="13" />TMDB API 地址</label>
            <el-input v-model="config.tmdb_base_url" class="mono-input" placeholder="https://api.tmdb.org/3" />
            <p class="field-tip">TMDB v3 API 基础地址；切换代理网关时改这里</p>
          </div>
          <div>
            <label class="field-label"><Globe :size="13" />豆瓣 API 总开关</label>
            <div class="switch-row">
              <el-switch v-model="config.douban_enabled" />
              <span class="switch-hint">{{ config.douban_enabled ? '已启用' : '已停用' }}</span>
            </div>
            <p class="field-tip">豆瓣封控严重时可临时关闭，媒体信息汉化走 TMDB/本地大模型</p>
          </div>
          <div class="md:col-span-2">
            <label class="field-label"><KeyRound :size="13" />豆瓣 Cookie</label>
            <el-input
              v-model="config.douban_cookie"
              type="textarea"
              class="mono-textarea"
              :rows="3"
              placeholder="浏览器登录豆瓣后，从开发者工具复制 Cookie 串"
            />
            <p class="field-tip">用于绕过豆瓣 need_login 流控限制；含敏感信息，请勿外泄</p>
          </div>
        </div>
      </div>
    </section>

    <!-- ==================== 策略管理卡片 ==================== -->
    <section class="config-panel">
      <header class="card-head">
        <div class="icon-badge purple">
          <BellRing :size="18" />
        </div>
        <div class="min-w-0 flex-1">
          <h2 class="card-title">策略管理</h2>
          <p class="card-desc">追更 / 洗版 自动化策略规则</p>
        </div>
      </header>

      <div class="card-body">
        <!-- 分段 Tab + 新建按钮 -->
        <div class="strategy-toolbar">
          <div class="segmented-track">
            <button
              type="button"
              class="segmented-btn"
              :class="{ active: activeTab === 'subscribe' }"
              @click="activeTab = 'subscribe'"
            >
              <BellRing :size="14" />
              <span>追更 / 订阅策略</span>
            </button>
            <button
              type="button"
              class="segmented-btn"
              :class="{ active: activeTab === 'wash' }"
              @click="activeTab = 'wash'"
            >
              <Download :size="14" />
              <span>洗版 / 订阅策略</span>
            </button>
          </div>

          <button type="button" class="btn btn-primary btn-add" @click="openAddDialog">
            <Plus :size="15" />
            {{ activeTab === 'subscribe' ? '新建追更策略' : '新建洗版策略' }}
          </button>
        </div>

        <p class="strategy-hint">
          {{ activeTab === 'subscribe'
            ? '新增订阅时，根据剧名匹配规则，自动设置下载器、过滤组等参数。'
            : '订阅状态变为"已完成"时，根据规则触发洗版（下载更高质量版本）。' }}
        </p>

        <!-- ==================== 策略卡片网格（拖拽排序） ==================== -->
        <draggable
          v-if="currentSchemes.length"
          v-model="currentSchemes"
          :animation="240"
          ghost-class="ghost-card"
          drag-class="drag-card"
          handle=".drag-handle"
          :item-key="getItemKey"
          class="grid grid-cols-1 gap-3.5 md:grid-cols-2 lg:grid-cols-3"
          @change="onDragEnd"
        >
          <template #item="{ element: row, index }">
            <div class="strategy-card" :class="{ 'is-inactive': !row.active }">
              <!-- Header: 编号 + 名称 + Switch（拖拽手柄） -->
              <div class="drag-handle sc-head">
                <div class="sc-title-group">
                  <span class="sc-priority cinema-mono">#{{ index + 1 }}</span>
                  <span class="sc-name">{{ row.name }}</span>
                </div>
                <el-switch v-model="row.active" size="small" @change="saveConfig" />
              </div>

              <!-- 匹配关键词 -->
              <div class="sc-chips-row">
                <template v-if="row.keywords && row.keywords.length">
                  <span v-for="k in row.keywords" :key="k" class="sc-chip sc-chip-keyword">{{ k }}</span>
                </template>
                <span v-else class="sc-chip sc-chip-default">兜底默认</span>
              </div>

              <!-- Divider -->
              <div class="sc-divider"></div>

              <!-- 规则键值对 -->
              <div class="sc-meta-list">
                <div class="sc-meta-row">
                  <span class="sc-label">过滤规则</span>
                  <span class="sc-value">{{
                    row.filter_groups && row.filter_groups.length
                      ? row.filter_groups.join(', ')
                      : '未设置'
                  }}</span>
                </div>
                <div class="sc-meta-row">
                  <span class="sc-label">下载器</span>
                  <span v-if="row.downloader" class="sc-chip sc-chip-downloader">{{ row.downloader }}</span>
                  <span v-else class="sc-value">默认</span>
                </div>
                <div v-if="row.quality" class="sc-meta-row">
                  <span class="sc-label">质量</span>
                  <span class="sc-chip sc-chip-quality">{{ row.quality }}</span>
                </div>
              </div>

              <!-- 限定站点 -->
              <div v-if="row.sites && row.sites.length" class="sc-sites">
                <span class="sc-label">限定站点</span>
                <div class="sc-chips-row">
                  <span v-for="sid in row.sites" :key="sid" class="sc-chip sc-chip-site">
                    {{ getSiteName(sid) }}
                  </span>
                </div>
              </div>

              <!-- Footer: 操作 -->
              <div class="sc-footer">
                <div class="sc-actions">
                  <button
                    type="button"
                    class="ac-btn"
                    :disabled="index === 0"
                    :class="{ 'is-disabled': index === 0 }"
                    @click="moveScheme(index, 'up')"
                    title="上移"
                  >
                    <ArrowUp :size="14" />
                  </button>
                  <button
                    type="button"
                    class="ac-btn"
                    :disabled="index === currentSchemes.length - 1"
                    :class="{ 'is-disabled': index === currentSchemes.length - 1 }"
                    @click="moveScheme(index, 'down')"
                    title="下移"
                  >
                    <ArrowDown :size="14" />
                  </button>
                </div>
                <div class="sc-actions">
                  <button type="button" class="ac-btn" @click="openEditDialog(index, row)" title="编辑">
                    <Pencil :size="14" />
                  </button>
                  <button type="button" class="ac-btn ac-btn-warn" @click="deleteScheme(index)" title="删除">
                    <Trash2 :size="14" />
                  </button>
                </div>
              </div>
            </div>
          </template>
        </draggable>

        <!-- 空状态 -->
        <div v-else class="empty-state">
          <div class="empty-icon">
            <ClipboardList :size="26" />
          </div>
          <p class="empty-title">暂无策略</p>
          <p class="empty-desc">点击上方按钮创建第一条策略规则</p>
        </div>
      </div>
    </section>

    <!-- ==================== 编辑弹窗 ==================== -->
    <el-dialog v-model="dialogVisible" :title="isEditMode ? '编辑策略' : '新建策略'" width="600px">
      <el-form label-position="top">
        <el-form-item label="策略名称">
          <el-input v-model="editingScheme.name" placeholder="例如：动漫策略 / 4K原盘" />
        </el-form-item>
        <el-form-item label="匹配关键词 (留空则作为默认兜底策略)">
          <div class="keyword-input">
            <el-tag
              v-for="tag in editingScheme.keywords"
              :key="tag"
              closable
              @close="removeKeyword(tag)"
              class="keyword-tag"
            >{{ tag }}</el-tag>
            <el-input
              v-model="inputKeyword"
              class="input-new-tag"
              size="small"
              placeholder="+ 输入关键词回车"
              @keyup.enter="addKeyword"
              @blur="addKeyword"
              style="width: 150px;"
            />
          </div>
          <div class="tip">匹配范围：订阅名称 (Name)。按列表顺序自上而下匹配，命中即停止。</div>
        </el-form-item>
        <el-divider>执行参数</el-divider>
        <el-form-item label="指定站点 (可选)">
          <div style="display: flex; gap: 10px; width: 100%;">
            <el-select
              v-model="editingScheme.sites"
              multiple clearable filterable
              placeholder="不限 (留空)"
              style="flex: 1"
              :loading="loadingRes"
            >
              <el-option v-for="s in options.sites" :key="s.id" :label="s.name" :value="s.id" />
            </el-select>
            <el-button :icon="RefreshCw" circle @click="fetchResources(false)"></el-button>
          </div>
        </el-form-item>
        <el-form-item label="过滤规则组 (Filters)">
          <el-select
            v-model="editingScheme.filter_groups"
            multiple clearable filterable
            placeholder="请选择规则组"
            style="width: 100%"
          >
            <el-option v-for="f in options.filter_groups" :key="f.name" :label="f.name" :value="f.name" />
          </el-select>
        </el-form-item>
        <el-row :gutter="20">
          <el-col :span="12">
            <el-form-item label="下载器 (Downloader)">
              <el-select
                v-model="editingScheme.downloader"
                clearable filterable
                placeholder="请选择下载器"
                style="width: 100%"
              >
                <el-option v-for="d in options.downloaders" :key="d.name" :label="d.name" :value="d.name" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="质量 (Quality)">
              <el-select
                v-model="editingScheme.quality"
                clearable allow-create filterable
                placeholder="WEB-DL"
                style="width: 100%"
              >
                <el-option v-for="q in qualityOptions" :key="q" :label="q" :value="q" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
      </el-form>
      <template #footer>
        <span class="dialog-footer">
          <el-button @click="dialogVisible = false">取消</el-button>
          <el-button type="primary" @click="confirmScheme">确定</el-button>
        </span>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped lang="postcss">
/* ==================== 容器 ==================== */
.mp-container {
  max-width: 1200px;
  margin: 0 auto;
  padding: 20px 24px 40px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

/* ==================== Obsidian Cinema 面板 ==================== */
.config-panel {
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
}

.field-tip {
  margin-top: 6px;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-tertiary);
}

.mono-input :deep(.el-input__inner),
.mono-textarea :deep(.el-textarea__inner) {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 12.5px;
}

:deep(.el-input__password) {
  color: var(--text-tertiary);
}

:deep(.el-input__password:hover) {
  color: var(--text-primary);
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

.action-bar {
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px solid var(--border-subtle);
  display: flex;
  justify-content: flex-start;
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
  border: 1px solid transparent;
  font-size: 13px;
  font-weight: 500;
  font-family: inherit;
  color: #FFFFFF;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.16s ease, border-color 0.16s ease, opacity 0.16s ease;
}

.btn-primary {
  background: var(--accent-primary);
}

.btn-primary:hover {
  background: var(--accent-primary-hover);
}

/* ==================== 策略工具栏与分段 Tab ==================== */
.strategy-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.segmented-track {
  display: inline-grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 2px;
  padding: 3px;
  min-width: 280px;
  max-width: 420px;
  flex: 1;
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  border: 1px solid var(--border-default);
}

.segmented-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 32px;
  padding: 0 12px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  font-family: inherit;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.segmented-btn:hover {
  color: var(--text-primary);
  background: rgba(255, 255, 255, 0.04);
}

.segmented-btn.active {
  color: var(--text-primary);
  background: var(--bg-active);
  border-color: var(--border-default);
  box-shadow: var(--specular-top);
  font-weight: 600;
}

.segmented-btn.active svg {
  color: var(--accent-primary);
}

.strategy-hint {
  margin: 12px 0 16px;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--text-tertiary);
}

/* ==================== 策略卡片网格 ==================== */
.strategy-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 11px;
  padding: 15px;
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  border: 1px solid var(--border-default);
  box-shadow: var(--specular-top);
  transition: border-color 0.16s ease, background-color 0.16s ease, opacity 0.16s ease;
}

.strategy-card:hover {
  border-color: var(--border-hover);
  background: var(--bg-elevated);
}

.strategy-card.is-inactive {
  opacity: 0.5;
}

.strategy-card.is-inactive:hover {
  opacity: 0.8;
}

.sc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.sc-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.sc-name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 编号徽章 */
.sc-priority {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 28px;
  height: 24px;
  padding: 0 7px;
  flex-shrink: 0;
  border-radius: var(--radius-xs);
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
  color: #93B4FF;
  font-size: 11.5px;
  font-weight: 600;
}

.sc-chips-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.sc-divider {
  height: 1px;
  background: var(--border-subtle);
}

.sc-meta-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.sc-meta-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.sc-value {
  color: var(--text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sc-sites {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

/* ==================== 数据药丸 ==================== */
.sc-chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
  line-height: 1.45;
  border: 1px solid transparent;
}

.sc-chip-keyword {
  background: var(--accent-primary-soft);
  color: #93B4FF;
  border-color: var(--accent-primary-border);
}

.sc-chip-default {
  background: rgba(255, 255, 255, 0.04);
  color: var(--text-tertiary);
  border-color: var(--border-subtle);
  font-style: italic;
}

.sc-chip-downloader {
  background: var(--accent-green-soft);
  color: #6EE7B7;
  border-color: var(--accent-green-border);
}

.sc-chip-quality {
  background: var(--accent-yellow-soft);
  color: #FCD34D;
  border-color: var(--accent-yellow-border);
}

.sc-chip-site {
  background: rgba(255, 255, 255, 0.04);
  color: var(--text-secondary);
  border-color: var(--border-default);
  font-size: 10.5px;
  padding: 1px 7px;
}

.sc-label {
  color: var(--text-tertiary);
  flex-shrink: 0;
  font-size: 11.5px;
  min-width: 52px;
}

/* ==================== 底部操作按钮 ==================== */
.sc-footer {
  margin-top: auto;
  padding-top: 10px;
  border-top: 1px solid var(--border-subtle);
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.sc-actions {
  display: flex;
  gap: 4px;
}

.ac-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-tertiary);
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.ac-btn:hover:not(:disabled):not(.is-disabled) {
  border-color: var(--border-hover);
  background: var(--bg-active);
  color: var(--text-primary);
}

.ac-btn.is-disabled {
  pointer-events: none;
  opacity: 0.3;
}

.ac-btn-warn:hover:not(:disabled):not(.is-disabled) {
  border-color: var(--accent-red-border);
  background: var(--accent-red-soft);
  color: #FCA5A5;
}

/* ==================== 空状态 ==================== */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 44px 16px;
  text-align: center;
  border: 1px dashed var(--border-default);
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
}

.empty-icon {
  margin-bottom: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: var(--radius-md);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  color: var(--text-tertiary);
}

.empty-title {
  margin-bottom: 4px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.empty-desc {
  font-size: 12.5px;
  color: var(--text-tertiary);
}

/* ==================== 弹窗内关键词输入 ==================== */
.keyword-input {
  width: 100%;
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  min-height: 38px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.keyword-input:focus-within {
  border-color: var(--accent-primary);
  box-shadow: 0 0 0 3px var(--accent-primary-soft);
}

.keyword-tag {
  --el-tag-bg-color: var(--accent-primary-soft);
  --el-tag-border-color: var(--accent-primary-border);
  --el-tag-text-color: #93B4FF;
}

.tip {
  font-size: 11.5px;
  color: var(--text-tertiary);
  margin-top: 5px;
  line-height: 1.5;
}

/* ==================== 拖拽排序动画 ==================== */
.drag-handle {
  cursor: grab;
  user-select: none;
}

.drag-handle:active {
  cursor: grabbing;
}

:deep(.ghost-card) {
  opacity: 0.3;
  background: var(--accent-primary-soft) !important;
  border: 1px dashed var(--accent-primary-border) !important;
  border-radius: var(--radius-md);
}

:deep(.drag-card) {
  box-shadow: var(--shadow-md) !important;
  z-index: 1000 !important;
  cursor: grabbing !important;
  background: var(--bg-elevated) !important;
  border-color: var(--accent-primary-border) !important;
}

/* ==================== 响应式 ==================== */
@media (max-width: 768px) {
  .mp-container {
    padding: 12px 12px 32px;
  }

  .card-head {
    padding: 14px 16px;
  }

  .card-body {
    padding: 16px;
  }

  .segmented-track {
    min-width: 0;
    max-width: none;
    width: 100%;
  }

  .btn-add {
    width: 100%;
  }
}

@media (prefers-reduced-motion: reduce) {
  .strategy-card,
  .btn,
  .ac-btn,
  .segmented-btn {
    transition: none !important;
  }
}
</style>
