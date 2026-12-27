<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import axios from 'axios'
import OrganizePreview, { type PlanRow } from './OrganizePreview.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Plus, Refresh, Delete, View, Edit, Timer, VideoPlay,
  Clock, CircleClose, InfoFilled,
  SuccessFilled, Document, Setting, Brush, DataAnalysis,
} from '@element-plus/icons-vue'

// ==================== API 层 ====================
const API_URL = ''

// ==================== 类型定义 ====================
interface ApiError {
  response?: {
    data?: {
      detail?: string
    }
  }
  message?: string
}

interface ScheduledTask {
  id: number
  directory_path: string
  cron_expression: string
  is_active: boolean
  last_run_at: string | null
  created_at: string
}

interface TaskForm {
  directory_path: string
  cron_expression: string
  is_active: boolean
}

type LogStatus = 'SUCCESS' | 'FAILED' | 'RUNNING'
type TriggerType = 'CRON' | 'MANUAL'

interface LogDetailItem {
  success: boolean
  dir_name: string
  plan?: PlanRow[]
  stage?: string
  message?: string
}

interface LogDetails {
  errors?: number
  items?: LogDetailItem[]
}

interface TaskLog {
  id: number
  status: LogStatus
  trigger_type: TriggerType
  created_at: string
  scanned_count: number
  processed_count: number
  details?: LogDetails
}

interface Library {
  ItemId: string
  Name: string
}

type JobKey = 'localization_job' | 'audit_job'

const fetchTasks = async () => {
  const res = await axios.get(`${API_URL}/api/scheduled-tasks`)
  return res.data
}

const fetchCreateTask = async (data: TaskForm) => {
  const res = await axios.post(`${API_URL}/api/scheduled-tasks`, data)
  return res.data
}

const fetchUpdateTask = async (id: number, data: Partial<TaskForm>) => {
  const res = await axios.put(`${API_URL}/api/scheduled-tasks/${id}`, data)
  return res.data
}

const fetchDeleteTask = async (id: number) => {
  const res = await axios.delete(`${API_URL}/api/scheduled-tasks/${id}`)
  return res.data
}

const fetchRunTask = async (id: number) => {
  const res = await axios.post(`${API_URL}/api/scheduled-tasks/${id}/run`)
  return res.data
}

const fetchTaskLogs = async (id: number, limit = 50) => {
  const res = await axios.get(`${API_URL}/api/scheduled-tasks/${id}/logs`, { params: { limit } })
  return res.data
}

// ==================== 状态 ====================
const tasks = ref<ScheduledTask[]>([])
const tableLoading = ref(false)

// 表单弹窗
const dialogVisible = ref(false)
const dialogTitle = ref('新建定时任务')
const isEditing = ref(false)
const editingTaskId = ref<number | null>(null)
const formLoading = ref(false)
const form = ref({
  directory_path: '',
  cron_expression: '',
  is_active: true,
})

// 日志抽屉
const logDrawerVisible = ref(false)
const logDrawerTitle = ref('')
const logLoading = ref(false)
const logs = ref<TaskLog[]>([])
const currentLogTaskId = ref<number | null>(null)

// 日志详情展开
const expandedLogIds = ref<Record<number, boolean>>({})

// ==================== 数据加载 ====================
const loadTasks = async () => {
  tableLoading.value = true
  try {
    tasks.value = await fetchTasks()
  } catch (e) {
    ElMessage.error('获取定时任务列表失败')
    tasks.value = []
  } finally {
    tableLoading.value = false
  }
}

// ==================== 表单操作 ====================
const resetForm = () => {
  form.value = {
    directory_path: '',
    cron_expression: '',
    is_active: true,
  }
  isEditing.value = false
  editingTaskId.value = null
}

const openCreateDialog = () => {
  resetForm()
  dialogTitle.value = '新建定时任务'
  dialogVisible.value = true
}

const openEditDialog = (task: ScheduledTask) => {
  resetForm()
  dialogTitle.value = '编辑定时任务'
  isEditing.value = true
  editingTaskId.value = task.id
  form.value = {
    directory_path: task.directory_path,
    cron_expression: task.cron_expression,
    is_active: task.is_active,
  }
  dialogVisible.value = true
}

const handleFormSubmit = async () => {
  if (!form.value.directory_path.trim()) {
    ElMessage.warning('请输入 CD2 扫描目录路径')
    return
  }
  if (!form.value.cron_expression.trim()) {
    ElMessage.warning('请输入 Cron 表达式')
    return
  }

  formLoading.value = true
  try {
    if (isEditing.value) {
      await fetchUpdateTask(editingTaskId.value!, form.value)
      ElMessage.success('任务已更新')
    } else {
      await fetchCreateTask(form.value)
      ElMessage.success('任务已创建')
    }
    dialogVisible.value = false
    loadTasks()
  } catch (e) {
    const detail = (e as ApiError).response?.data?.detail || '操作失败'
    ElMessage.error(typeof detail === 'string' ? detail : '操作失败')
  } finally {
    formLoading.value = false
  }
}

// ==================== 任务操作 ====================
const handleRun = async (task: ScheduledTask) => {
  try {
    await ElMessageBox.confirm(
      `确定要手动触发「${task.directory_path}」的扫描吗？`,
      '手动执行',
      { type: 'info', confirmButtonText: '执行', cancelButtonText: '取消' }
    )
    await fetchRunTask(task.id)
    ElMessage.success('扫描已触发，请稍后查看日志')
    loadTasks()
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') {
      ElMessage.error('执行失败')
    }
  }
}

const handleDelete = async (task: ScheduledTask) => {
  try {
    await ElMessageBox.confirm(
      `确定要删除「${task.directory_path}」的定时任务吗？关联的扫描日志将一并删除，此操作不可撤销。`,
      '确认删除',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
    await fetchDeleteTask(task.id)
    ElMessage.success('任务已删除')
    loadTasks()
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') {
      ElMessage.error('删除失败')
    }
  }
}

// ==================== 开关切换 ====================
const handleSwitchChange = async (task: ScheduledTask, value: boolean) => {
  try {
    await fetchUpdateTask(task.id, { is_active: value })
    task.is_active = value
    ElMessage.success(value ? '任务已启用' : '任务已停用')
  } catch (e) {
    ElMessage.error('状态更新失败')
    // 不 revert — 用户看到 error 即可知道失败
    loadTasks()
  }
}

// ==================== 日志抽屉 ====================
const openLogDrawer = async (task: ScheduledTask) => {
  currentLogTaskId.value = task.id
  logDrawerTitle.value = `${task.directory_path} — 扫描日志`
  logDrawerVisible.value = true
  logLoading.value = true
  logs.value = []
  expandedLogIds.value = {}
  try {
    logs.value = await fetchTaskLogs(task.id)
  } catch (e) {
    ElMessage.error('获取扫描日志失败')
  } finally {
    logLoading.value = false
  }
}

const toggleLogDetail = (logId: number) => {
  expandedLogIds.value[logId] = !expandedLogIds.value[logId]
}

// ==================== 格式化 ====================
const formatTime = (isoStr: string | null | undefined) => {
  if (!isoStr) return '-'
  const d = new Date(isoStr)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

const getTriggerTypeLabel = (type: TriggerType) => {
  const map: Record<TriggerType, string> = { CRON: '定时触发', MANUAL: '手动触发' }
  return map[type] || type
}

const getTriggerTypeColor = (type: TriggerType) => {
  return type === 'CRON' ? '#3b82f6' : '#8b5cf6'
}

const getLogStatusIcon = (status: LogStatus) => {
  if (status === 'SUCCESS') return SuccessFilled
  if (status === 'FAILED') return CircleClose
  return Clock
}

const formatDetailJson = (detail: LogDetails | null | undefined) => {
  if (!detail || (typeof detail === 'object' && Object.keys(detail).length === 0)) return null
  // 截断 items 数组，只展示摘要
  const d = JSON.parse(JSON.stringify(detail))
  if (d.items && Array.isArray(d.items) && d.items.length > 0) {
    return JSON.stringify(d, null, 2)
  }
  return JSON.stringify(d, null, 2)
}

// ==================== 汉化与审计定时任务 ====================
const activeTab = ref('scan')
const libraries = ref<Library[]>([])

const localizationForm = reactive({
  library_ids: [], cron_expression: '0 3 * * *', is_active: false,
  last_run_at: null, next_run_at: null,
})
const auditForm = reactive({
  library_ids: [], cron_expression: '0 4 * * *', is_active: false,
  last_run_at: null, next_run_at: null,
})
const localizationPreset = ref('daily')
const auditPreset = ref('daily')
const saving = reactive({ localization_job: false, audit_job: false })
const running = reactive({ localization_job: false, audit_job: false })

// 友好预设 → Cron 表达式映射
const PRESETS: Record<string, string> = { daily: '0 3 * * *', weekly: '0 3 * * 1' }

const getJobForm = (key: JobKey) => (key === 'localization_job' ? localizationForm : auditForm)

const fetchJobConfigs = async () => {
  try {
    const res = await axios.get(`${API_URL}/api/jobs/config`)
    const data = res.data || {}
    Object.assign(localizationForm, data.localization_job || {})
    Object.assign(auditForm, data.audit_job || {})
    // 反推预设：cron 命中预设值则显示 daily/weekly，否则显示自定义
    localizationPreset.value =
      PRESETS.daily === localizationForm.cron_expression ? 'daily'
      : PRESETS.weekly === localizationForm.cron_expression ? 'weekly' : 'custom'
    auditPreset.value =
      PRESETS.daily === auditForm.cron_expression ? 'daily'
      : PRESETS.weekly === auditForm.cron_expression ? 'weekly' : 'custom'
  } catch (e) {
    ElMessage.error('获取任务配置失败')
  }
}

const saveJob = async (key: JobKey) => {
  const form = getJobForm(key)
  if (!form.library_ids || form.library_ids.length === 0) {
    ElMessage.warning('请先选择至少一个媒体库')
    return
  }
  saving[key] = true
  try {
    const res = await axios.put(`${API_URL}/api/jobs/config`, {
      [key]: {
        library_ids: form.library_ids,
        cron_expression: form.cron_expression,
        is_active: form.is_active,
      },
    })
    Object.assign(form, res.data[key] || {})
    ElMessage.success('配置已保存，将按所选媒体库逐个串行执行')
  } catch (e) {
    ElMessage.error((e as ApiError).response?.data?.detail || '保存失败')
  } finally {
    saving[key] = false
  }
}

const runJob = async (key: JobKey) => {
  running[key] = true
  try {
    await axios.post(`${API_URL}/api/jobs/${key}/run`)
    ElMessage.success('任务已触发，可在大盘查看进度')
  } catch (e) {
    ElMessage.error((e as ApiError).response?.data?.detail || '触发失败')
  } finally {
    running[key] = false
  }
}

const toggleActive = (key: JobKey) => {
  saveJob(key)
}

const applyPreset = (key: JobKey, preset: string) => {
  const form = getJobForm(key)
  if (PRESETS[preset]) form.cron_expression = PRESETS[preset]
}

const loadLibraries = async () => {
  try {
    const cfgRes = await axios.get(`${API_URL}/api/config`)
    const cfg = cfgRes.data || {}
    const libRes = await axios.post(`${API_URL}/api/libraries`, {
      emby_host: cfg.emby_host,
      emby_api_key: cfg.emby_api_key,
    })
    libraries.value = Array.isArray(libRes.data) ? libRes.data : []
  } catch (e) {
    libraries.value = []
  }
}

const refreshCurrent = () => {
  if (activeTab.value === 'scan') {
    loadTasks()
  } else {
    fetchJobConfigs()
    loadLibraries()
  }
}

// ==================== 生命周期 ====================
onMounted(() => {
  loadTasks()
  fetchJobConfigs()
  loadLibraries()
})
const previewDialog = ref<InstanceType<typeof OrganizePreview>>()
</script>

<template>
  <div class="scheduler-root">
    <!-- ==================== Sticky Obsidian Cinema Header ==================== -->
    <header class="page-header cinema-header">
      <div class="header-left cinema-header-title-group">
        <div class="cinema-header-title-row">
          <span class="title-badge"><Timer :size="16" /></span>
          <h2 class="page-title cinema-title">定时任务配置</h2>
          <span v-if="activeTab === 'scan'" class="cinema-pill cinema-nums">
            {{ tasks.length }} 项
          </span>
        </div>
        <span class="subtitle cinema-subtitle">管理 CD2 定时扫描、全量汉化与全量审计任务</span>
      </div>
      <div class="header-right cinema-header-actions">
        <button
          type="button"
          class="cinema-btn"
          @click="refreshCurrent"
          :disabled="tableLoading"
        >
          <Refresh :size="15" :class="{ spin: tableLoading }" />
          <span>刷新</span>
        </button>
        <button
          v-if="activeTab === 'scan'"
          type="button"
          class="cinema-btn cinema-btn--primary"
          @click="openCreateDialog"
        >
          <Plus :size="15" />
          <span>新建任务</span>
        </button>
      </div>
    </header>

    <!-- ==================== 主内容区 ==================== -->
    <div class="scheduler-body">
      <el-tabs v-model="activeTab" class="scheduler-tabs">
        <!-- ==================== Tab 1: CD2 定时扫描 ==================== -->
        <el-tab-pane label="CD2 定时扫描" name="scan">
          <div class="cron-panel" v-loading="tableLoading">
            <div class="cron-list">
              <div
                v-for="task in tasks"
                :key="task.id"
                class="cron-row cinema-card"
                :class="{ 'cron-row--inactive': !task.is_active }"
              >
                <!-- ID & 状态指示 -->
                <div class="cron-id-group">
                  <span class="cron-id cinema-mono">#{{ task.id }}</span>
                  <span
                    class="cinema-pill cron-status-pill"
                    :class="task.is_active ? 'cinema-pill--success' : ''"
                  >
                    <span class="status-dot" :class="{ 'status-dot--active': task.is_active }" />
                    {{ task.is_active ? '运行中' : '已停用' }}
                  </span>
                </div>

                <!-- 扫描目录 -->
                <div class="cron-dir">
                  <code class="path-code cinema-mono" :title="task.directory_path">{{ task.directory_path }}</code>
                </div>

                <!-- Cron 表达式 + 执行时间 -->
                <div class="cron-mid">
                  <code class="cron-pill cinema-pill cinema-pill--purple cinema-mono">{{ task.cron_expression }}</code>
                  <span class="cron-time">
                    <span class="cron-time-label">上次执行</span>
                    <span class="cron-time-val cinema-mono">{{ formatTime(task.last_run_at) }}</span>
                  </span>
                  <span class="cron-time">
                    <span class="cron-time-label">创建时间</span>
                    <span class="cron-time-val cinema-mono">{{ formatTime(task.created_at) }}</span>
                  </span>
                </div>

                <!-- 启用开关 -->
                <div class="cron-toggle">
                  <el-switch
                    :model-value="task.is_active"
                    size="small"
                    @change="(val: boolean) => handleSwitchChange(task, val)"
                  />
                </div>

                <!-- 操作按钮 -->
                <div class="cron-actions">
                  <button type="button" class="act-btn act-edit" title="编辑任务" @click="openEditDialog(task)">
                    <Edit :size="14" />
                  </button>
                  <button type="button" class="act-btn act-run" title="手动扫描" @click="handleRun(task)">
                    <VideoPlay :size="14" />
                  </button>
                  <button type="button" class="act-btn act-log" title="查看日志" @click="openLogDrawer(task)">
                    <View :size="14" />
                  </button>
                  <button type="button" class="act-btn act-del" title="删除任务" @click="handleDelete(task)">
                    <Delete :size="14" />
                  </button>
                </div>
              </div>

              <!-- 空状态 -->
              <div v-if="!tableLoading && tasks.length === 0" class="cron-empty cinema-panel">
                <div class="cron-empty-icon"><Document :size="30" /></div>
                <p>暂无定时任务，点击右上角「新建任务」创建</p>
              </div>
            </div>
          </div>
        </el-tab-pane>

        <!-- ==================== Tab 2: 汉化与审计 ==================== -->
        <el-tab-pane label="汉化与审计" name="maintenance">
          <div class="maintenance-grid">
            <!-- ① 全量汉化定时任务 -->
            <div class="section-card cinema-panel">
              <div class="section-header">
                <span class="section-icon"><Brush :size="17" /></span>
                <div class="section-heading">
                  <span class="section-title">全量汉化定时任务</span>
                  <span class="section-en">FULL LOCALIZATION</span>
                </div>
                <div class="section-switch">
                  <span
                    class="cinema-pill"
                    :class="localizationForm.is_active ? 'cinema-pill--success' : ''"
                  >
                    {{ localizationForm.is_active ? '已启用' : '已停用' }}
                  </span>
                  <el-switch
                    v-model="localizationForm.is_active"
                    @change="toggleActive('localization_job')"
                  />
                </div>
              </div>

              <div class="section-body">
                <el-form label-position="top">
                  <el-form-item label="媒体库">
                    <el-select
                      v-model="localizationForm.library_ids"
                      placeholder="选择媒体库（可多选）"
                      clearable
                      filterable
                      multiple
                      collapse-tags
                      collapse-tags-tooltip
                      style="width: 100%"
                    >
                      <el-option
                        v-for="lib in libraries"
                        :key="lib.ItemId"
                        :label="lib.Name"
                        :value="lib.ItemId"
                      />
                    </el-select>
                    <div class="tip">支持多选媒体库，任务将按所选媒体库<b>逐个串行执行</b>（一个完成后再执行下一个）。对选中库中所有「未汉化」媒体项执行媒体信息汉化。需先在「Emby」设置中配置连接。</div>
                  </el-form-item>

                  <el-form-item label="执行周期">
                    <el-radio-group
                      v-model="localizationPreset"
                      @change="(v: string) => applyPreset('localization_job', v)"
                    >
                      <el-radio-button value="daily">每天</el-radio-button>
                      <el-radio-button value="weekly">每周一</el-radio-button>
                      <el-radio-button value="custom">自定义</el-radio-button>
                    </el-radio-group>
                    <el-input
                      v-if="localizationPreset === 'custom'"
                      v-model="localizationForm.cron_expression"
                      placeholder="0 3 * * *"
                      class="cron-input mono-input"
                      clearable
                    />
                    <div class="cron-inline-hint">
                      格式：<strong>分 时 日 月 周</strong> · 例如 <code class="cinema-mono">0 3 * * *</code> = 每天凌晨 3:00
                    </div>
                  </el-form-item>

                  <div class="run-times">
                    <div class="run-time-item">
                      <span class="run-label">上次执行</span>
                      <code class="run-value cinema-mono">{{ formatTime(localizationForm.last_run_at) }}</code>
                    </div>
                    <div class="run-time-item">
                      <span class="run-label">下次预计</span>
                      <code class="run-value cinema-mono">{{ formatTime(localizationForm.next_run_at) }}</code>
                    </div>
                  </div>
                </el-form>

                <div class="actions">
                  <el-button class="act-ghost" @click="runJob('localization_job')" :loading="running.localization_job">
                    <el-icon><VideoPlay /></el-icon>
                    立即执行一次
                  </el-button>
                  <el-button type="primary" class="act-primary" :loading="saving.localization_job" @click="saveJob('localization_job')">
                    <el-icon><Setting /></el-icon>
                    保存配置
                  </el-button>
                </div>
              </div>
            </div>

            <!-- ② 全量审计定时任务 -->
            <div class="section-card cinema-panel">
              <div class="section-header">
                <span class="section-icon purple"><DataAnalysis :size="17" /></span>
                <div class="section-heading">
                  <span class="section-title">全量审计定时任务</span>
                  <span class="section-en">FULL AUDIT</span>
                </div>
                <div class="section-switch">
                  <span
                    class="cinema-pill"
                    :class="auditForm.is_active ? 'cinema-pill--success' : ''"
                  >
                    {{ auditForm.is_active ? '已启用' : '已停用' }}
                  </span>
                  <el-switch
                    v-model="auditForm.is_active"
                    @change="toggleActive('audit_job')"
                  />
                </div>
              </div>

              <div class="section-body">
                <el-form label-position="top">
                  <el-form-item label="媒体库">
                    <el-select
                      v-model="auditForm.library_ids"
                      placeholder="选择媒体库（可多选）"
                      clearable
                      filterable
                      multiple
                      collapse-tags
                      collapse-tags-tooltip
                      style="width: 100%"
                    >
                      <el-option
                        v-for="lib in libraries"
                        :key="lib.ItemId"
                        :label="lib.Name"
                        :value="lib.ItemId"
                      />
                    </el-select>
                    <div class="tip">支持多选媒体库，任务将按所选媒体库<b>逐个串行执行</b>（一个完成后再执行下一个）。比对所选媒体库与本地数据库，自动补齐缺失媒体项（审计入库）。</div>
                  </el-form-item>

                  <el-form-item label="执行周期">
                    <el-radio-group
                      v-model="auditPreset"
                      @change="(v: string) => applyPreset('audit_job', v)"
                    >
                      <el-radio-button value="daily">每天</el-radio-button>
                      <el-radio-button value="weekly">每周一</el-radio-button>
                      <el-radio-button value="custom">自定义</el-radio-button>
                    </el-radio-group>
                    <el-input
                      v-if="auditPreset === 'custom'"
                      v-model="auditForm.cron_expression"
                      placeholder="0 4 * * *"
                      class="cron-input mono-input"
                      clearable
                    />
                    <div class="cron-inline-hint">
                      格式：<strong>分 时 日 月 周</strong> · 例如 <code class="cinema-mono">0 4 * * *</code> = 每天凌晨 4:00
                    </div>
                  </el-form-item>

                  <div class="run-times">
                    <div class="run-time-item">
                      <span class="run-label">上次执行</span>
                      <code class="run-value cinema-mono">{{ formatTime(auditForm.last_run_at) }}</code>
                    </div>
                    <div class="run-time-item">
                      <span class="run-label">下次预计</span>
                      <code class="run-value cinema-mono">{{ formatTime(auditForm.next_run_at) }}</code>
                    </div>
                  </div>
                </el-form>

                <div class="actions">
                  <el-button class="act-ghost" @click="runJob('audit_job')" :loading="running.audit_job">
                    <el-icon><VideoPlay /></el-icon>
                    立即执行一次
                  </el-button>
                  <el-button type="primary" class="act-primary" :loading="saving.audit_job" @click="saveJob('audit_job')">
                    <el-icon><Setting /></el-icon>
                    保存配置
                  </el-button>
                </div>
              </div>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>

    <!-- ==================== 新建/编辑弹窗 ==================== -->
    <el-dialog
      v-model="dialogVisible"
      :title="dialogTitle"
      width="560px"
      destroy-on-close
      :close-on-click-modal="false"
    >
      <el-form :model="form" label-position="top" class="task-form">
        <el-form-item label="CD2 扫描目录路径" required>
          <el-input
            v-model="form.directory_path"
            placeholder="例如：/CLOUD_DRIVE_ID/emby库/电视剧/国产剧/"
            class="mono-input"
            clearable
          >
            <template #prepend>
              <el-icon><Document /></el-icon>
            </template>
          </el-input>
          <div class="form-hint">
            按 BFS（最大深度 4 层）遍历该目录树。命中条件：文件夹名含「tmdb」或直接父目录为 4 位年份。国产剧和综艺仅生成整理预览，其他分类串行洗版（间隔 3s）。
          </div>
        </el-form-item>

        <el-form-item label="Cron 表达式" required>
          <el-input
            v-model="form.cron_expression"
            placeholder="0 2 * * *"
            class="mono-input"
            clearable
          >
            <template #prepend>
              <el-icon><Timer /></el-icon>
            </template>
          </el-input>
          <div class="cron-hint">
            <div class="cron-hint-title">常用示例</div>
            <div class="cron-hint-grid">
              <code class="cinema-mono">0 2 * * *</code><span>每天凌晨 2:00</span>
              <code class="cinema-mono">0 */6 * * *</code><span>每 6 小时</span>
              <code class="cinema-mono">0 8 * * 1</code><span>每周一 8:00</span>
              <code class="cinema-mono">0 0 1 * *</code><span>每月 1 号 0:00</span>
              <code class="cinema-mono">*/30 * * * *</code><span>每 30 分钟</span>
              <code class="cinema-mono">0 2 * * 0</code><span>每周日 2:00</span>
            </div>
            <div class="cron-hint-format">
              格式：<strong>分 时 日 月 周</strong>（5 位标准 Cron）
            </div>
          </div>
        </el-form-item>

        <el-form-item label="启用状态">
          <div class="switch-row">
            <el-switch
              v-model="form.is_active"
              active-text="启用"
              inactive-text="停用"
            />
            <span class="switch-desc">停用后任务将保留但不会被调度执行</span>
          </div>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button class="act-ghost" @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" class="act-primary" :loading="formLoading" @click="handleFormSubmit">
          {{ isEditing ? '更新' : '创建' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- ==================== 日志抽屉 ==================== -->
    <el-drawer
      v-model="logDrawerVisible"
      :title="logDrawerTitle"
      direction="rtl"
      size="520px"
      destroy-on-close
    >
      <div class="log-drawer-body" v-loading="logLoading">
        <template v-if="logs.length === 0 && !logLoading">
          <div class="log-empty">
            <div class="log-empty-icon"><Document :size="34" /></div>
            <p>暂无扫描记录</p>
          </div>
        </template>

        <template v-else>
          <div class="log-list">
            <div
              v-for="log in logs"
              :key="log.id"
              class="log-card"
              :class="'log-card--' + log.status.toLowerCase()"
            >
              <!-- 日志头部 -->
              <div class="log-card-header">
                <div class="log-card-left">
                  <span
                    class="cinema-pill log-status-pill"
                    :class="
                      log.status === 'SUCCESS'
                        ? 'cinema-pill--success'
                        : log.status === 'FAILED'
                          ? 'cinema-pill--danger'
                          : 'cinema-pill--warning'
                    "
                  >
                    <component :is="getLogStatusIcon(log.status)" :size="13" />
                    <span class="log-status-text cinema-mono">{{ log.status }}</span>
                  </span>
                  <span
                    class="cinema-pill log-trigger-pill"
                    :class="log.trigger_type === 'CRON' ? 'cinema-pill--primary' : 'cinema-pill--purple'"
                  >
                    <span
                      class="trigger-dot"
                      :style="{ backgroundColor: getTriggerTypeColor(log.trigger_type) }"
                    />
                    {{ getTriggerTypeLabel(log.trigger_type) }}
                  </span>
                </div>
                <span class="log-time cinema-mono">{{ formatTime(log.created_at) }}</span>
              </div>

              <!-- 统计摘要 -->
              <div class="log-card-stats">
                <div class="stat-item">
                  <span class="stat-label">扫描目录数</span>
                  <span class="stat-value cinema-mono">{{ log.scanned_count }}</span>
                </div>
                <div class="stat-item">
                  <span class="stat-label">成功处理</span>
                  <span class="stat-value stat-value--success cinema-mono">{{ log.processed_count }}</span>
                </div>
                <div class="stat-item">
                  <span class="stat-label">失败/跳过</span>
                  <span class="stat-value stat-value--error cinema-mono">
                    {{ (log.details?.errors || 0) + (log.scanned_count - log.processed_count - (log.details?.errors || 0)) }}
                  </span>
                </div>
              </div>

              <!-- 折叠详情 -->
              <div v-if="log.details && Object.keys(log.details).length > 0" class="log-card-detail">
                <button type="button" class="log-detail-toggle" @click="toggleLogDetail(log.id)">
                  <InfoFilled :size="13" />
                  <span>{{ expandedLogIds[log.id] ? '收起详情' : '查看详情' }}</span>
                </button>
                <div v-if="expandedLogIds[log.id]" class="log-detail-content">
                  <!-- items 列表：每项一条简明记录 -->
                  <template v-if="log.details.items && log.details.items.length > 0">
                    <div class="log-items-title cinema-nums">处理清单 ({{ log.details.items.length }} 项)</div>
                    <div
                      v-for="(item, idx) in log.details.items"
                      :key="idx"
                      class="log-item-row"
                      :class="{ 'log-item-row--fail': !item.success }"
                    >
                      <span class="log-item-idx cinema-mono">{{ idx + 1 }}.</span>
                      <span class="log-item-dir" :title="item.dir_name">{{ item.dir_name }}</span>
                      <span
                        class="cinema-pill log-item-status"
                        :class="item.success ? 'cinema-pill--success' : 'cinema-pill--danger'"
                      >
                        {{ item.stage === 'preview' ? '模拟' : item.success ? 'OK' : item.stage || 'FAIL' }}
                      </span>
                      <el-button v-if="item.plan" link type="primary" @click="previewDialog?.show(item.dir_name, item.plan)">
                        查看方案 ({{ item.plan.length }})
                      </el-button>
                      <span v-if="!item.success && item.message" class="log-item-msg" :title="item.message">{{ item.message }}</span>
                    </div>
                  </template>
                  <!-- 完整 JSON -->
                  <pre class="log-detail-json cinema-mono">{{ formatDetailJson(log.details) }}</pre>
                </div>
              </div>
            </div>
          </div>
        </template>
      </div>
    </el-drawer>
  </div>
  <OrganizePreview ref="previewDialog" />
</template>

<style scoped lang="postcss">
/* ==================== 页面根容器 ==================== */
.scheduler-root {
  height: 100%;
  display: flex;
  flex-direction: column;
  background-color: var(--bg-canvas);
  color: var(--text-primary);
  overflow: hidden;
}

/* ==================== 页面吸顶标题栏 ==================== */
.title-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: var(--radius-sm);
  color: var(--accent-primary);
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
  flex-shrink: 0;
}

.page-title {
  margin: 0;
}

/* ==================== 主内容容器 ==================== */
.scheduler-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 16px 24px 24px;
  overflow: hidden;
}

/* ==================== Tabs — Obsidian Cinema 精简标签页 ==================== */
.scheduler-tabs {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.scheduler-tabs :deep(.el-tabs__header) {
  margin: 0 0 16px;
}

.scheduler-tabs :deep(.el-tabs__nav-wrap::after) {
  height: 1px;
  background-color: var(--border-subtle);
}

.scheduler-tabs :deep(.el-tabs__item) {
  height: 38px;
  line-height: 38px;
  padding: 0 16px;
  font-size: 13.5px;
  font-weight: 500;
  color: var(--text-tertiary);
  transition: color 0.16s ease;
}

.scheduler-tabs :deep(.el-tabs__item:hover) {
  color: var(--text-primary);
}

.scheduler-tabs :deep(.el-tabs__item.is-active) {
  color: var(--text-primary);
  font-weight: 600;
}

.scheduler-tabs :deep(.el-tabs__active-bar) {
  height: 2px;
  background-color: var(--accent-primary);
  border-radius: 2px;
}

.scheduler-tabs :deep(.el-tabs__content) {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.scheduler-tabs :deep(.el-tab-pane) {
  min-height: 100%;
  display: flex;
  flex-direction: column;
}

/* ==================== Tab 1: CD2 定时扫描列表 ==================== */
.cron-panel {
  flex: 1;
  min-height: 0;
}

.cron-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cron-row {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 12px 16px;
  box-shadow: var(--shadow-sm);
}

.cron-row--inactive {
  background: var(--bg-subtle);
}

.cron-row--inactive .path-code,
.cron-row--inactive .cron-mid {
  opacity: 0.62;
}

.cron-id-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.cron-id {
  min-width: 34px;
  font-size: 12px;
  color: var(--text-tertiary);
}

.cron-status-pill {
  font-size: 11px;
  padding: 1px 7px;
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background-color: var(--text-faint);
  flex-shrink: 0;
}

.status-dot--active {
  background-color: var(--accent-green);
}

.cron-dir {
  flex: 1;
  min-width: 0;
}

.path-code {
  display: inline-block;
  max-width: 100%;
  font-size: 12.5px;
  color: var(--text-primary);
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  padding: 4px 10px;
  border-radius: var(--radius-xs);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: middle;
}

.cron-mid {
  display: flex;
  align-items: center;
  gap: 16px;
  flex-shrink: 0;
}

.cron-pill {
  flex-shrink: 0;
  font-size: 12px;
  font-weight: 500;
  letter-spacing: 0.02em;
  padding: 3px 9px;
}

.cron-time {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.cron-time-label {
  font-size: 10.5px;
  color: var(--text-tertiary);
  line-height: 1.2;
}

.cron-time-val {
  font-size: 12px;
  color: var(--text-secondary);
  white-space: nowrap;
}

.cron-toggle {
  flex-shrink: 0;
  display: flex;
  align-items: center;
}

/* 操作按钮 — 30px 极简图标按钮 */
.cron-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.act-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  padding: 0;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  cursor: pointer;
  transition: background-color 0.16s ease, color 0.16s ease, border-color 0.16s ease;
}

.act-btn:hover {
  background: var(--bg-active);
  border-color: var(--border-hover);
  color: var(--text-primary);
}

.act-edit:hover {
  color: #93B4FF;
  border-color: var(--accent-primary-border);
  background: var(--accent-primary-soft);
}

.act-run:hover {
  color: #6EE7B7;
  border-color: var(--accent-green-border);
  background: var(--accent-green-soft);
}

.act-log:hover {
  color: #FCD34D;
  border-color: var(--accent-yellow-border);
  background: var(--accent-yellow-soft);
}

.act-del:hover {
  color: #FCA5A5;
  border-color: var(--accent-red-border);
  background: var(--accent-red-soft);
}

/* 空状态 */
.cron-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 64px 20px;
  color: var(--text-tertiary);
  border-style: dashed;
}

.cron-empty-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: var(--radius-lg);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  color: var(--text-faint);
}

.cron-empty p {
  font-size: 13px;
}

/* ==================== Tab 2: 汉化与审计双栏卡片 ==================== */
.maintenance-grid {
  @apply grid grid-cols-1 lg:grid-cols-2 gap-4 items-stretch;
}

.section-card {
  @apply h-full flex flex-col;
  overflow: hidden;
  transition: border-color 0.18s ease;
}

.section-card:hover {
  border-color: var(--border-hover);
}

.section-header {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 15px 18px;
  background: rgba(255, 255, 255, 0.015);
  border-bottom: 1px solid var(--border-subtle);
}

.section-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  border-radius: var(--radius-sm);
  color: var(--accent-primary);
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
}

.section-icon.purple {
  color: var(--accent-purple);
  background: var(--accent-purple-soft);
  border-color: var(--accent-purple-border);
}

.section-heading {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.section-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.01em;
}

.section-en {
  font-size: 10.5px;
  color: var(--text-tertiary);
  letter-spacing: 0.06em;
}

.section-switch {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.section-body {
  @apply flex-1 flex flex-col;
  padding: 18px;
}

.section-body :deep(.el-form) {
  flex: 1;
  min-height: 0;
}

.tip {
  font-size: 12px;
  color: var(--text-tertiary);
  line-height: 1.55;
  margin-top: 6px;
}

.tip b {
  color: var(--text-secondary);
  font-weight: 600;
}

/* 分段控制器 — Obsidian 极简分段条 */
.section-body :deep(.el-radio-group) {
  display: inline-flex;
  padding: 3px;
  gap: 2px;
  background: var(--bg-subtle);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
}

.section-body :deep(.el-radio-button) {
  --el-radio-button-bg-color: transparent;
  --el-radio-button-checked-bg-color: var(--bg-active);
  --el-radio-button-checked-text-color: var(--text-primary);
  --el-radio-button-checked-border-color: transparent;
  --el-radio-button-text-color: var(--text-secondary);
}

.section-body :deep(.el-radio-button__inner) {
  border: none !important;
  border-radius: var(--radius-xs) !important;
  padding: 6px 16px;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  box-shadow: none !important;
  transition: background-color 0.16s ease, color 0.16s ease;
}

.section-body :deep(.el-radio-button__inner:hover) {
  color: var(--text-primary);
}

.section-body :deep(.el-radio-button.is-active .el-radio-button__inner) {
  background: var(--bg-active);
  color: var(--text-primary);
  font-weight: 600;
  box-shadow: var(--specular-top), 0 1px 2px rgba(0, 0, 0, 0.35) !important;
}

.cron-input {
  margin-top: 10px;
}

.mono-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 13px;
}

.cron-inline-hint {
  font-size: 12px;
  color: var(--text-tertiary);
  margin-top: 8px;
  line-height: 1.5;
}

.cron-inline-hint strong {
  color: var(--text-secondary);
  font-weight: 600;
}

.cron-inline-hint code {
  color: #C4B5FD;
  background: var(--accent-purple-soft);
  border: 1px solid var(--accent-purple-border);
  padding: 1px 6px;
  border-radius: var(--radius-xs);
  font-size: 11.5px;
}

/* 执行时间面板 */
.run-times {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 12px 14px;
  margin-top: 6px;
}

.run-time-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.run-label {
  font-size: 11px;
  color: var(--text-tertiary);
}

.run-value {
  font-size: 12.5px;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.actions {
  margin-top: auto;
  padding-top: 16px;
  border-top: 1px solid var(--border-subtle);
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

/* el-button 风格统一 */
.act-ghost.el-button {
  --el-button-bg-color: var(--bg-elevated);
  --el-button-border-color: var(--border-default);
  --el-button-text-color: var(--text-primary);
  --el-button-hover-bg-color: var(--bg-active);
  --el-button-hover-border-color: var(--border-hover);
  --el-button-hover-text-color: #FFFFFF;
  border-radius: var(--radius-sm);
  font-weight: 500;
}

.act-primary.el-button {
  --el-button-bg-color: var(--accent-primary);
  --el-button-border-color: transparent;
  --el-button-hover-bg-color: var(--accent-primary-hover);
  --el-button-hover-border-color: transparent;
  --el-button-text-color: #FFFFFF;
  border-radius: var(--radius-sm);
  font-weight: 500;
}

/* ==================== 新建/编辑表单弹窗 ==================== */
.task-form {
  padding: 4px 0 0;
}

.form-hint {
  font-size: 12px;
  color: var(--text-tertiary);
  margin-top: 6px;
  line-height: 1.55;
}

.cron-hint {
  width: 100%;
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 12px 14px;
  margin-top: 8px;
  font-size: 12px;
}

.cron-hint-title {
  color: var(--text-secondary);
  font-weight: 600;
  margin-bottom: 8px;
  font-size: 12px;
}

.cron-hint-grid {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 5px 14px;
  margin-bottom: 10px;
  align-items: center;
}

.cron-hint-grid code {
  color: #C4B5FD;
  background: var(--accent-purple-soft);
  border: 1px solid var(--accent-purple-border);
  border-radius: var(--radius-xs);
  padding: 1px 6px;
  font-size: 11.5px;
}

.cron-hint-grid span {
  color: var(--text-secondary);
}

.cron-hint-format {
  color: var(--text-tertiary);
  font-size: 11.5px;
  border-top: 1px solid var(--border-subtle);
  padding-top: 8px;
}

.cron-hint-format strong {
  color: var(--text-secondary);
}

.switch-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.switch-desc {
  font-size: 12px;
  color: var(--text-tertiary);
}

/* ==================== 日志抽屉 ==================== */
.log-drawer-body {
  min-height: 120px;
}

.log-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 64px 0;
  color: var(--text-tertiary);
  gap: 12px;
}

.log-empty-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: var(--radius-lg);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  color: var(--text-faint);
}

.log-empty p {
  font-size: 13px;
}

.log-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.log-card {
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  padding: 14px 16px;
  box-shadow: var(--shadow-sm);
  transition: border-color 0.16s ease;
}

.log-card:hover {
  border-color: var(--border-hover);
}

.log-card--success {
  border-left: 3px solid var(--accent-green);
}

.log-card--failed {
  border-left: 3px solid var(--accent-red);
}

.log-card--running {
  border-left: 3px solid var(--accent-yellow);
}

.log-card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.log-card-left {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.log-status-pill {
  font-weight: 600;
  letter-spacing: 0.02em;
}

.log-status-text {
  font-size: 11.5px;
}

.log-trigger-pill {
  font-size: 11px;
}

.trigger-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  flex-shrink: 0;
}

.log-time {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.log-card-stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  padding: 10px 12px;
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  margin-bottom: 8px;
}

.stat-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.stat-label {
  font-size: 10.5px;
  color: var(--text-tertiary);
}

.stat-value {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.3;
}

.stat-value--success {
  color: var(--accent-green);
}

.stat-value--error {
  color: var(--accent-red);
}

.log-card-detail {
  margin-top: 6px;
}

.log-detail-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px;
  border-radius: var(--radius-xs);
  border: 1px solid transparent;
  background: transparent;
  font-family: inherit;
  font-size: 12px;
  font-weight: 500;
  color: var(--accent-primary);
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease;
}

.log-detail-toggle:hover {
  background: var(--accent-primary-soft);
  border-color: var(--accent-primary-border);
}

.log-detail-content {
  margin-top: 10px;
}

.log-items-title {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 6px;
  padding-bottom: 5px;
  border-bottom: 1px solid var(--border-subtle);
}

.log-item-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 4px;
  font-size: 12px;
  border-bottom: 1px solid var(--border-subtle);
}

.log-item-row:last-child {
  border-bottom: none;
}

.log-item-row--fail {
  background: var(--accent-red-soft);
  border-radius: var(--radius-xs);
  padding: 6px 8px;
  margin-bottom: 2px;
}

.log-item-idx {
  color: var(--text-tertiary);
  min-width: 22px;
  font-size: 11.5px;
}

.log-item-dir {
  flex: 1;
  min-width: 0;
  color: var(--text-primary);
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.log-item-status {
  font-size: 10.5px;
  padding: 1px 6px;
}

.log-item-msg {
  color: #FCA5A5;
  font-size: 11.5px;
  max-width: 160px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.log-detail-json {
  margin-top: 10px;
  background: var(--bg-canvas);
  color: var(--text-secondary);
  font-size: 11.5px;
  line-height: 1.55;
  padding: 12px 14px;
  border-radius: var(--radius-sm);
  overflow-x: auto;
  max-height: 300px;
  white-space: pre;
  border: 1px solid var(--border-subtle);
}

/* ==================== Element Plus 局部对齐 ==================== */
:deep(.el-input-group__prepend) {
  background: var(--bg-subtle);
  border-color: var(--border-default);
  box-shadow: 0 0 0 1px var(--border-default) inset;
  color: var(--text-tertiary);
  padding: 0 12px;
}

:deep(.el-drawer) {
  max-width: 100vw;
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

@media (prefers-reduced-motion: reduce) {
  .spin,
  .cron-row,
  .act-btn,
  .section-card,
  .log-card {
    transition: none !important;
    animation: none !important;
  }
}

/* ==================== 移动端响应式 ==================== */
@media (max-width: 768px) {
  .scheduler-body {
    padding: 12px 14px 24px;
  }

  .header-right {
    width: 100%;
  }

  .header-right .cinema-btn {
    flex: 1;
  }

  .cron-row {
    flex-wrap: wrap;
    gap: 10px;
    padding: 12px;
  }

  .cron-id-group {
    order: 1;
  }

  .cron-toggle {
    order: 2;
    margin-left: auto;
  }

  .cron-dir {
    order: 3;
    flex-basis: 100%;
  }

  .cron-mid {
    order: 4;
    flex-basis: 100%;
    flex-wrap: wrap;
    gap: 10px 14px;
  }

  .cron-actions {
    order: 5;
    width: 100%;
    justify-content: flex-end;
    padding-top: 8px;
    border-top: 1px solid var(--border-subtle);
  }

  .section-header {
    flex-wrap: wrap;
    padding: 13px 14px;
  }

  .section-body {
    padding: 14px;
  }

  .actions {
    flex-direction: column;
  }

  .actions .el-button {
    width: 100%;
    margin-left: 0 !important;
  }

  .run-times {
    grid-template-columns: 1fr;
    gap: 10px;
  }

  .log-card-stats {
    gap: 8px;
  }
}
</style>
