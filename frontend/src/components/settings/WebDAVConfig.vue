<script setup lang="ts">
import { reactive, onMounted } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus'
import {
  CloudUpload, Save, KeyRound, UserRound, FolderTree, Folder, Users, Link2
} from 'lucide-vue-next'

const API_URL = ''

// WebDAV 图片缓存配置（与后端 config.yaml 的 webdav_* 键一致；保存只提交本 Tab 的键，后端浅合并）
const config = reactive({
  webdav_base_url: '',
  webdav_username: '',
  webdav_password: '',
  webdav_root_path: '',
  webdav_media_root: 'library',
  webdav_people_root: 'library'
})

onMounted(async () => {
  try {
    const res = await axios.get(`${API_URL}/api/config`)
    const d = res.data || {}
    config.webdav_base_url = d.webdav_base_url || ''
    config.webdav_username = d.webdav_username || ''
    config.webdav_password = d.webdav_password || ''
    config.webdav_root_path = d.webdav_root_path || ''
    config.webdav_media_root = d.webdav_media_root || 'library'
    config.webdav_people_root = d.webdav_people_root || 'library'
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
  <div class="settings-root">
    <!-- ==================== 吸顶页头 ==================== -->
    <header class="cinema-header">
      <div class="cinema-header-title-group">
        <div class="cinema-header-title-row">
          <h1 class="cinema-title">WebDAV 图片缓存</h1>
        </div>
        <p class="cinema-subtitle">媒体海报 / 横图 / 季海报 / 演员头像统一存储</p>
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
      <!-- ==================== 连接设置 ==================== -->
      <section class="cinema-panel config-section">
        <header class="section-head">
          <div class="section-icon section-icon--primary">
            <CloudUpload :size="18" />
          </div>
          <div class="section-meta">
            <h2 class="section-title">WebDAV 连接</h2>
            <p class="section-desc">图片代理「WebDAV 缓存优先 → TMDB 兜底 → 自动回写」的存储端</p>
          </div>
        </header>

        <div class="section-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><Link2 :size="13" />服务地址 (Base URL)</label>
              <el-input
                v-model="config.webdav_base_url"
                class="mono-input"
                placeholder="http://192.0.2.135:5005"
              />
              <p class="field-tip">WebDAV 服务地址；未配置时图片代理接口返回 503，不影响其他功能</p>
            </div>
            <div>
              <label class="field-label"><UserRound :size="13" />账号</label>
              <el-input v-model="config.webdav_username" placeholder="WebDAV 用户名" />
              <p class="field-tip">Basic Auth 鉴权账号（可留空表示匿名）</p>
            </div>
            <div>
              <label class="field-label"><KeyRound :size="13" />密码</label>
              <el-input
                v-model="config.webdav_password"
                type="password"
                show-password
                placeholder="WebDAV 密码"
              />
              <p class="field-tip">Basic Auth 鉴权密码</p>
            </div>
            <div>
              <label class="field-label"><FolderTree :size="13" />服务内根目录 (Root Path)</label>
              <el-input
                v-model="config.webdav_root_path"
                class="mono-input"
                placeholder="/dav（可空）"
              />
              <p class="field-tip">WebDAV 服务内的根目录前缀；不配则平铺在根目录</p>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== 目录布局 ==================== -->
      <section class="cinema-panel config-section">
        <header class="section-head">
          <div class="section-icon section-icon--purple">
            <Folder :size="18" />
          </div>
          <div class="section-meta">
            <h2 class="section-title">目录布局</h2>
            <p class="section-desc">tv / movie 与 people 的上级目录可独立配置，代理按此拼接路径</p>
          </div>
        </header>

        <div class="section-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><Folder :size="13" />tv / movie 上级目录</label>
              <el-input
                v-model="config.webdav_media_root"
                class="mono-input"
                placeholder="library"
              />
              <p class="field-tip">
                如 <code class="inline-code">library</code> → <code class="inline-code">library/movie/2023/xxx-tmdb-123/poster.jpg</code>；改后需自行迁移已存文件
              </p>
            </div>
            <div>
              <label class="field-label"><Users :size="13" />people 上级目录</label>
              <el-input
                v-model="config.webdav_people_root"
                class="mono-input"
                placeholder="library"
              />
              <p class="field-tip">
                演员头像上级目录，如 <code class="inline-code">library</code> → <code class="inline-code">library/people/张/张译-tmdb-12345/folder.png</code>
              </p>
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

.inline-code {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 11.5px;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  color: var(--text-secondary);
}

.mono-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 13px;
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

  .cinema-header-actions {
    width: 100%;
  }

  .cinema-header-actions .cinema-btn {
    flex: 1;
  }
}
</style>
