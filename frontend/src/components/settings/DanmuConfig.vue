<script setup lang="ts">
import { reactive, ref, onMounted } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus'
import { Save, MessageSquare, Link2, KeyRound, CircleCheck, CircleAlert } from 'lucide-vue-next'

const API_URL = ''

// 弹幕服务配置（与后端 config.yaml 键一致；保存只提交本 Tab 的键，后端浅合并）
const config = reactive({
  danmu_base_url: '',
  danmu_api_key: ''
})

// 连接状态：idle=未测 / ok=通 / fail=不通
const connState = ref<'idle' | 'ok' | 'fail'>('idle')
const checking = ref(false)

onMounted(async () => {
  try {
    const res = await axios.get(`${API_URL}/api/config`)
    const d = res.data || {}
    config.danmu_base_url = d.danmu_base_url || ''
    config.danmu_api_key = d.danmu_api_key || ''
  } catch (e) {}
})

const saveConfig = async () => {
  try {
    await axios.post(`${API_URL}/api/config`, { ...config })
    ElMessage.success('配置已保存')
  } catch (e) { ElMessage.error('保存失败') }
}

const testConnection = async () => {
  checking.value = true
  try {
    const res = await axios.get(`${API_URL}/api/danmu/status`)
    if (res.data?.configured) {
      connState.value = 'ok'
      ElMessage.success('连接成功')
    } else {
      connState.value = 'fail'
      ElMessage.warning('尚未配置完整（需同时填地址与密钥）')
    }
  } catch (e) {
    connState.value = 'fail'
    ElMessage.error('连接失败，请检查地址与网络')
  } finally {
    checking.value = false
  }
}
</script>

<template>
  <div class="danmu-root">
    <!-- ==================== 吸顶页头 ==================== -->
    <header class="cinema-header">
      <div class="cinema-header-title-group">
        <div class="cinema-header-title-row">
          <h1 class="cinema-title">弹幕服务</h1>
          <span
            v-if="connState === 'ok'"
            class="cinema-pill cinema-pill--success"
          >
            <CircleCheck :size="12" />
            <span>连接正常</span>
          </span>
          <span
            v-else-if="connState === 'fail'"
            class="cinema-pill cinema-pill--danger"
          >
            <CircleAlert :size="12" />
            <span>连接失败</span>
          </span>
        </div>
        <p class="cinema-subtitle">MisakaDanmaku 外部控制 API · 媒体弹幕管理页面数据源</p>
      </div>
      <div class="cinema-header-actions">
        <button
          type="button"
          class="cinema-btn"
          :class="{
            'btn-state-ok': connState === 'ok',
            'btn-state-fail': connState === 'fail'
          }"
          :disabled="checking"
          @click="testConnection"
        >
          <CircleCheck v-if="connState === 'ok'" :size="15" />
          <CircleAlert v-else-if="connState === 'fail'" :size="15" />
          <MessageSquare v-else :size="15" />
          <span>{{ checking ? '测试中…' : connState === 'ok' ? '连接正常' : connState === 'fail' ? '连接失败' : '测试连接' }}</span>
        </button>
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

    <!-- ==================== 弹幕服务连接面板 ==================== -->
    <div class="settings-body">
      <section class="cinema-panel config-section">
        <header class="section-head">
          <div class="section-icon section-icon--primary">
            <MessageSquare :size="18" />
          </div>
          <div class="section-meta">
            <h2 class="section-title">弹幕服务连接</h2>
            <p class="section-desc">
              「媒体弹幕管理」页面代理的外部弹幕服务，完整 API 文档见项目 <code class="inline-code">docs/danmu-api.md</code>
            </p>
          </div>
        </header>

        <div class="section-body">
          <div class="grid grid-cols-1 gap-x-6 gap-y-5 md:grid-cols-2">
            <div class="md:col-span-2">
              <label class="field-label"><Link2 :size="13" />服务地址 (Base URL)</label>
              <el-input
                v-model="config.danmu_base_url"
                class="mono-input"
                placeholder="https://danmu.2503.example.com:13360"
              />
              <p class="field-tip">弹幕服务外部控制 API 根地址（含协议与端口，末尾不带 /）</p>
            </div>
            <div class="md:col-span-2">
              <label class="field-label"><KeyRound :size="13" />API 密钥 (X-API-KEY)</label>
              <el-input
                v-model="config.danmu_api_key"
                type="password"
                show-password
                class="mono-input"
                placeholder="控制台生成的 API Key"
              />
              <p class="field-tip">调用弹幕服务全部接口所需密钥；仅存于 <code class="inline-code">config.yaml</code>（已 gitignore）</p>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped lang="postcss">
/* ==================== 页面布局 ==================== */
.danmu-root {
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

/* ==================== 测试按钮语义微调 ==================== */
.btn-state-ok {
  background: var(--accent-green-soft);
  border-color: var(--accent-green-border);
  color: #6EE7B7;
}

.btn-state-fail {
  background: var(--accent-red-soft);
  border-color: var(--accent-red-border);
  color: #FCA5A5;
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
