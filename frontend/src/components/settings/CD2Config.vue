<script setup lang="ts">
import { reactive, onMounted } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus'
import {
  Cloud, Save, FolderTree, Folder, HardDrive, Link2,
  Server, KeyRound, UserRound
} from 'lucide-vue-next'

const API_URL = ''

// CD2 挂载相关配置（与后端 config.yaml 对应键一致；保存只提交本 Tab 的键，后端浅合并）
const config = reactive({
  cd2_host: '',
  cd2_port: '',
  cd2_username: '',
  cd2_password: '',
  cd2_media_dir: '',
  cd2_organized_dir: '',
  emby_prefix: '',
  cd2_media_prefix: '',
  netdisk_library_root: '',
  netdisk_emby_root: ''
})

onMounted(async () => {
  try {
    const res = await axios.get(`${API_URL}/api/config`)
    const d = res.data || {}
    config.cd2_host = d.cd2_host || ''
    config.cd2_port = d.cd2_port || ''
    config.cd2_username = d.cd2_username || ''
    config.cd2_password = d.cd2_password || ''
    config.cd2_media_dir = d.cd2_media_dir || ''
    config.cd2_organized_dir = d.cd2_organized_dir || ''
    config.emby_prefix = d.emby_prefix || ''
    config.cd2_media_prefix = d.cd2_media_prefix || ''
    config.netdisk_library_root = d.netdisk_library_root || ''
    config.netdisk_emby_root = d.netdisk_emby_root || ''
  } catch (e) {}
})

const saveConfig = async () => {
  try {
    await axios.post(`${API_URL}/api/config`, { ...config })
    ElMessage.success('配置已保存')
  } catch (e) { ElMessage.error('保存失败') }
}
</script>

<template>
  <div class="cd2-root">
    <!-- ==================== 吸顶操作栏 ==================== -->
    <div class="sticky-bar">
      <div class="min-w-0">
        <h1 class="page-title">CD2 挂载</h1>
        <p class="page-subtitle">云盘目录映射 · 路径前缀用于 CD2 ↔ Emby 双向转换</p>
      </div>
      <div class="sticky-actions">
        <button
          type="button"
          class="btn btn-primary"
          @click="saveConfig"
        >
          <Save :size="15" />
          <span>保存配置</span>
        </button>
      </div>
    </div>

    <!-- ==================== CD2 连接卡片 ==================== -->
    <div class="content">
      <section class="config-panel">
        <header class="card-head">
          <div class="icon-badge">
            <Server :size="18" />
          </div>
          <div class="min-w-0 flex-1">
            <h2 class="card-title">CD2 连接</h2>
            <p class="card-desc">CloudDrive2 gRPC 服务地址与鉴权</p>
          </div>
        </header>

        <div class="card-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><Server :size="13" />CD2 地址 (Host)</label>
              <el-input v-model="config.cd2_host" class="mono-input" placeholder="192.0.2.173" />
              <p class="field-tip">CloudDrive2 gRPC 服务地址</p>
            </div>
            <div>
              <label class="field-label"><Server :size="13" />端口 (Port)</label>
              <el-input v-model="config.cd2_port" class="mono-input" placeholder="19797" />
              <p class="field-tip">gRPC 端口</p>
            </div>
            <div>
              <label class="field-label"><UserRound :size="13" />账号</label>
              <el-input v-model="config.cd2_username" placeholder="CD2 登录账号" />
              <p class="field-tip">CD2 登录账号（用于 GetToken 鉴权）</p>
            </div>
            <div>
              <label class="field-label"><KeyRound :size="13" />密码</label>
              <el-input v-model="config.cd2_password" type="password" show-password placeholder="CD2 密码" />
              <p class="field-tip">CD2 登录密码</p>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== CD2 网盘设置卡片 ==================== -->
      <section class="config-panel">
        <header class="card-head">
          <div class="icon-badge green">
            <Cloud :size="18" />
          </div>
          <div class="min-w-0 flex-1">
            <h2 class="card-title">CD2 网盘设置</h2>
            <p class="card-desc">云盘目录映射 · 路径前缀用于 CD2 ↔ Emby 双向转换</p>
          </div>
        </header>

        <div class="card-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><Folder :size="13" />媒体库根路径（左侧）</label>
              <el-input v-model="config.cd2_media_dir" class="mono-input" placeholder="/CLOUD_DRIVE_ID/emby库/电视剧/" />
              <p class="field-tip">CD2 文件概览左侧「媒体库（待整理）」的根路径</p>
            </div>
            <div>
              <label class="field-label"><FolderTree :size="13" />已完结根路径（右侧）</label>
              <el-input v-model="config.cd2_organized_dir" class="mono-input" placeholder="/CLOUD_DRIVE_ID/网盘整理/完结整理/电视剧/" />
              <p class="field-tip">CD2 文件概览右侧「已完结（已整理）」的根路径</p>
            </div>
            <div>
              <label class="field-label"><HardDrive :size="13" />Emby 路径前缀</label>
              <el-input v-model="config.emby_prefix" class="mono-input" placeholder="/volume3/emby影院/cloud-drive/" />
              <p class="field-tip">Emby 服务器上挂载的云端存储根路径（用于 CD2 ↔ Emby 路径互转）</p>
            </div>
            <div>
              <label class="field-label"><Link2 :size="13" />CD2 路径前缀</label>
              <el-input v-model="config.cd2_media_prefix" class="mono-input" placeholder="/CLOUD_DRIVE_ID/emby库/" />
              <p class="field-tip">CD2 中挂载的媒体库根路径（与 Emby 前缀对应）</p>
            </div>
            <div>
              <label class="field-label"><Folder :size="13" />网盘库根路径</label>
              <el-input v-model="config.netdisk_library_root" class="mono-input" placeholder="/CLOUD_DRIVE_ID/网盘库/" />
              <p class="field-tip">网盘库页面的浏览起点；资源会按此路径映射到 Emby 库</p>
            </div>
            <div>
              <label class="field-label"><FolderTree :size="13" />正式 Emby 库根路径</label>
              <el-input v-model="config.netdisk_emby_root" class="mono-input" placeholder="/CLOUD_DRIVE_ID/emby库/" />
              <p class="field-tip">网盘库资源执行“移动到 Emby 库”时的目标根路径</p>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped lang="postcss">
/* ==================== 根容器 ==================== */
.cd2-root {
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

.icon-badge.green {
  color: var(--accent-green);
  background: var(--accent-green-soft);
  border-color: var(--accent-green-border);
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

:deep(.el-input__password) {
  color: var(--text-tertiary);
}

:deep(.el-input__password:hover) {
  color: var(--text-primary);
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
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease, opacity 0.16s ease;
}

.btn:disabled {
  opacity: 0.48;
  cursor: not-allowed;
}

.btn-primary {
  background: var(--accent-primary);
  border-color: transparent;
}

.btn-primary:hover:not(:disabled) {
  background: var(--accent-primary-hover);
}

/* ==================== 响应式 & 无障碍 ==================== */
@media (max-width: 768px) {
  .cd2-root {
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
}

@media (prefers-reduced-motion: reduce) {
  .btn {
    transition: none !important;
  }
}
</style>
