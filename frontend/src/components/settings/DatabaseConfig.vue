<script setup lang="ts">
import { reactive, onMounted } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus'
import {
  Database, Save, Server, UserRound, KeyRound, Box
} from 'lucide-vue-next'

const API_URL = ''

// 数据库配置（与后端 config.yaml 的 db_* 键一致；保存只提交本 Tab 的键，后端浅合并）
const config = reactive({
  db_type: 'sqlite',
  db_host: '',
  db_port: '',
  db_user: '',
  db_password: '',
  db_name: ''
})

onMounted(async () => {
  try {
    const res = await axios.get(`${API_URL}/api/config`)
    const d = res.data || {}
    config.db_type = d.db_type || 'sqlite'
    config.db_host = d.db_host || ''
    config.db_port = d.db_port || ''
    config.db_user = d.db_user || ''
    config.db_password = d.db_password || ''
    config.db_name = d.db_name || ''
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
          <h1 class="cinema-title">数据库</h1>
          <span
            class="cinema-pill cinema-mono"
            :class="config.db_type === 'mysql' ? 'cinema-pill--success' : ''"
          >
            {{ config.db_type === 'mysql' ? 'MySQL' : 'SQLite' }}
          </span>
        </div>
        <p class="cinema-subtitle">P4 双库兼容 · 生产 MySQL，默认 SQLite</p>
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
      <!-- ==================== 数据库连接 ==================== -->
      <section class="cinema-panel config-section">
        <header class="section-head">
          <div class="section-icon section-icon--green">
            <Database :size="18" />
          </div>
          <div class="section-meta">
            <h2 class="section-title">数据库连接</h2>
            <p class="section-desc">类型切换需重启后端生效；MySQL 未配置时自动回落 SQLite</p>
          </div>
        </header>

        <div class="section-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div>
              <label class="field-label"><Box :size="13" />数据库类型</label>
              <el-select v-model="config.db_type" class="w-full">
                <el-option label="SQLite（内置，无需连接信息）" value="sqlite" />
                <el-option label="MySQL" value="mysql" />
              </el-select>
              <p class="field-tip">sqlite 使用本地文件，忽略下方连接信息；mysql 需填 host / port / 账号 / 库名</p>
            </div>
            <div>
              <label class="field-label"><Server :size="13" />主机 (Host)</label>
              <el-input
                v-model="config.db_host"
                class="mono-input"
                placeholder="192.0.2.135"
              />
              <p class="field-tip">MySQL 服务器地址</p>
            </div>
            <div>
              <label class="field-label"><Server :size="13" />端口 (Port)</label>
              <el-input
                v-model="config.db_port"
                class="mono-input"
                placeholder="3306"
              />
              <p class="field-tip">MySQL 端口</p>
            </div>
            <div>
              <label class="field-label"><UserRound :size="13" />用户名</label>
              <el-input
                v-model="config.db_user"
                class="mono-input"
                placeholder="root"
              />
              <p class="field-tip">MySQL 登录账号</p>
            </div>
            <div>
              <label class="field-label"><KeyRound :size="13" />密码</label>
              <el-input
                v-model="config.db_password"
                type="password"
                show-password
                placeholder="数据库密码"
              />
              <p class="field-tip">MySQL 登录密码</p>
            </div>
            <div>
              <label class="field-label"><Database :size="13" />数据库名</label>
              <el-input
                v-model="config.db_name"
                class="mono-input"
                placeholder="media-ai"
              />
              <p class="field-tip">目标库名，如 <code class="inline-code">media-ai</code></p>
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
