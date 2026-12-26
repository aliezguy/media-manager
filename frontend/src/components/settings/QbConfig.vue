<template>
  <div class="qb-config">
    <div class="qb-inner">
      <!-- ==================== 实例配置页头 ==================== -->
      <div class="configs-header">
        <div class="min-w-0">
          <h3 class="configs-title">qBittorrent 实例列表</h3>
          <p class="configs-subtitle">管理下载器连接实例与启用状态</p>
        </div>
        <button type="button" class="btn-add" @click="showAddDialog">
          <el-icon :size="15"><Plus /></el-icon>
          新增实例
        </button>
      </div>

      <!-- ==================== 实例卡片列表 ==================== -->
      <div class="config-cards">
        <div v-for="cfg in qbConfigs" :key="cfg.id" class="config-card">
          <div class="cfg-left">
            <div class="cfg-icon-box" :class="{ active: cfg.active }">
              <el-icon :size="18"><Monitor /></el-icon>
            </div>
          </div>
          <div class="cfg-body">
            <div class="cfg-name-row">
              <span class="cfg-name">{{ cfg.name }}</span>
              <span class="cfg-status-pill" :class="cfg.active ? 'is-on' : 'is-off'">
                {{ cfg.active ? '已启用' : '已停用' }}
              </span>
            </div>
            <div class="cfg-url cinema-mono">{{ cfg.host }}</div>
            <div class="cfg-user">{{ cfg.username || '未设置用户名' }}</div>
          </div>
          <div class="cfg-right">
            <el-switch
              v-model="cfg.active"
              class="cfg-switch"
              @change="updateConfig(cfg)"
            />
            <div class="cfg-actions">
              <button type="button" class="ac-btn" @click.stop="editConfig(cfg)" title="编辑">
                <el-icon :size="15"><Edit /></el-icon>
              </button>
              <el-popconfirm
                title="确定删除该配置吗？"
                @confirm="deleteConfig(cfg.id)"
              >
                <template #reference>
                  <button type="button" class="ac-btn ac-btn-warn" title="删除">
                    <el-icon :size="15"><Delete /></el-icon>
                  </button>
                </template>
              </el-popconfirm>
            </div>
          </div>
        </div>

        <div v-if="!qbConfigs.length" class="empty-state">
          <div class="empty-icon-box">
            <el-icon :size="28"><Setting /></el-icon>
          </div>
          <p class="empty-title">暂无实例</p>
          <p class="empty-desc">点击上方按钮新增 qBittorrent 实例配置</p>
        </div>
      </div>
    </div>

    <!-- ==================== 新增/编辑实例弹窗 ==================== -->
    <el-dialog
      v-model="dialogVisible"
      :title="isEdit ? '编辑实例' : '新增实例'"
      width="500px"
    >
      <el-form :model="currentConfig" label-width="100px">
        <el-form-item label="名称" required>
          <el-input v-model="currentConfig.name" placeholder="例如: 家中主下载机" />
        </el-form-item>
        <el-form-item label="地址" required>
          <el-input v-model="currentConfig.host" class="mono-input" placeholder="http://192.168.1.10:8080" />
        </el-form-item>
        <el-form-item label="用户名">
          <el-input v-model="currentConfig.username" />
        </el-form-item>
        <el-form-item label="密码">
          <el-input v-model="currentConfig.password" type="password" show-password />
        </el-form-item>
        <el-form-item label="激活">
          <el-switch v-model="currentConfig.active" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveQbConfig">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { Monitor, Setting, Plus, Edit, Delete } from '@element-plus/icons-vue'
import axios from 'axios'

// ==================== Type Definitions ====================

/** qBittorrent 实例配置 */
interface QbConfig {
  id: string
  name: string
  host: string
  username: string
  password?: string
  active: boolean
}

/** 实例配置编辑表单（id 在编辑时才有） */
type ConfigForm = Omit<QbConfig, 'id'> & { id?: string }

const API_URL = ''

// ==================== Reactive State ====================
const qbConfigs = ref<QbConfig[]>([])
const loading = ref(false)

const dialogVisible = ref(false)
const isEdit = ref(false)
const currentConfig = ref<ConfigForm>({
  name: '',
  host: '',
  username: 'admin',
  password: '',
  active: true
})

// ==================== Data Fetching ====================
const fetchConfigs = async (autoLoad = false) => {
  loading.value = true
  try {
    const res = await axios.get<QbConfig[]>(`${API_URL}/api/qb/configs`)
    qbConfigs.value = res.data
    if (autoLoad && qbConfigs.value.length) {
      // 无需自动选中（种子管理页负责实例选择），仅保证列表加载完成
    }
  } catch (err) {
    ElMessage.error('获取配置失败')
  } finally {
    loading.value = false
  }
}

// ==================== Config CRUD ====================
const showAddDialog = () => {
  isEdit.value = false
  currentConfig.value = { name: '', host: '', username: 'admin', password: '', active: true }
  dialogVisible.value = true
}

const editConfig = (row: QbConfig) => {
  isEdit.value = true
  currentConfig.value = { ...row }
  dialogVisible.value = true
}

const saveQbConfig = async () => {
  try {
    if (isEdit.value) {
      await axios.put(`${API_URL}/api/qb/configs/${currentConfig.value.id}`, currentConfig.value)
    } else {
      await axios.post(`${API_URL}/api/qb/configs`, currentConfig.value)
    }
    ElMessage.success('保存成功')
    dialogVisible.value = false
    fetchConfigs()
  } catch (err) {
    ElMessage.error('保存失败')
  }
}

const updateConfig = async (row: QbConfig) => {
  try {
    await axios.put(`${API_URL}/api/qb/configs/${row.id}`, row)
    ElMessage.success('更新成功')
  } catch (err) {
    ElMessage.error('更新失败')
    fetchConfigs()
  }
}

const deleteConfig = async (id: string) => {
  try {
    await axios.delete(`${API_URL}/api/qb/configs/${id}`)
    ElMessage.success('删除成功')
    fetchConfigs()
  } catch (err) {
    ElMessage.error('删除失败')
  }
}

onMounted(() => {
  fetchConfigs()
})
</script>

<style scoped lang="postcss">
/* ==================== 页面根容器 ==================== */
.qb-config {
  min-height: 100%;
  background: var(--bg-canvas);
}

.qb-inner {
  max-width: 1080px;
  margin: 0 auto;
  padding: 20px 24px 40px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* ==================== 实例配置页头 ==================== */
.configs-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 16px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--border-subtle);
}

.configs-title {
  font-size: 17px;
  font-weight: 600;
  line-height: 1.25;
  letter-spacing: -0.02em;
  color: var(--text-primary);
  margin: 0;
}

.configs-subtitle {
  margin-top: 2px;
  font-size: 12px;
  color: var(--text-tertiary);
}

/* ==================== 实例卡片列表 ==================== */
.config-cards {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
}

/* 实例卡片 — Obsidian Cinema 面板 */
.config-card {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 15px 18px;
  background: var(--bg-surface);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--specular-top), 0 1px 2px rgba(0, 0, 0, 0.35);
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.config-card:hover {
  border-color: var(--border-hover);
  background: #161A23;
}

.cfg-left {
  flex-shrink: 0;
}

.cfg-icon-box {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 40px;
  border-radius: var(--radius-sm);
  color: var(--text-tertiary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.cfg-icon-box.active {
  color: var(--accent-green);
  background: var(--accent-green-soft);
  border-color: var(--accent-green-border);
}

.cfg-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.cfg-name-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.cfg-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.cfg-status-pill {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: var(--radius-xs);
  font-size: 11px;
  font-weight: 500;
  border: 1px solid;
}

.cfg-status-pill.is-on {
  color: #6EE7B7;
  background: var(--accent-green-soft);
  border-color: var(--accent-green-border);
}

.cfg-status-pill.is-off {
  color: var(--text-tertiary);
  background: rgba(255, 255, 255, 0.04);
  border-color: var(--border-default);
}

.cfg-url {
  font-size: 12.5px;
  color: var(--text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.cfg-user {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.cfg-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.cfg-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.cfg-switch {
  --el-switch-on-color: var(--accent-green);
}

/* ==================== 按钮 ==================== */
.btn-add {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: var(--accent-primary);
  color: #FFFFFF;
  font-size: 13px;
  font-weight: 500;
  font-family: inherit;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.16s ease;
}

.btn-add:hover {
  background: var(--accent-primary-hover);
}

.ac-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.ac-btn:hover {
  color: var(--text-primary);
  background: var(--bg-active);
  border-color: var(--border-hover);
}

.ac-btn-warn:hover {
  color: #FCA5A5;
  background: var(--accent-red-soft);
  border-color: var(--accent-red-border);
}

/* ==================== 空状态 ==================== */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 52px 16px;
  gap: 6px;
  border: 1px dashed var(--border-default);
  border-radius: var(--radius-lg);
  background: var(--bg-surface);
}

.empty-icon-box {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: var(--radius-md);
  margin-bottom: 6px;
  color: var(--text-tertiary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
}

.empty-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
  margin: 0;
}

.empty-desc {
  font-size: 12.5px;
  color: var(--text-tertiary);
  margin: 0;
}

.mono-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 12.5px;
}

/* ==================== 移动端响应式 ==================== */
@media (max-width: 768px) {
  .qb-inner {
    padding: 12px 12px 32px;
  }

  .config-card {
    flex-wrap: wrap;
    padding: 14px;
  }

  .cfg-right {
    width: 100%;
    justify-content: space-between;
    padding-top: 10px;
    border-top: 1px solid var(--border-subtle);
  }
}
</style>
