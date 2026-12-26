<script setup lang="ts">
import { ref, onMounted } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus'
import { Settings2, Save } from 'lucide-vue-next'

const API_URL = import.meta.env.VITE_API_URL || ''

// 分类策略 YAML 文件
const activeTab = ref('category_yaml')
const fileContent = ref('')
const loading = ref(false)

const loadFile = async () => {
  loading.value = true
  try {
    const res = await axios.get(`${API_URL}/api/editor/${activeTab.value}`)
    fileContent.value = res.data.content
  } catch (e) {
    ElMessage.error('加载文件失败')
  } finally {
    loading.value = false
  }
}

const saveFile = async () => {
  try {
    await axios.post(`${API_URL}/api/editor/${activeTab.value}`, {
      content: fileContent.value
    })
    ElMessage.success('保存成功！配置已更新')
  } catch (e) {
    ElMessage.error('保存失败')
  }
}

onMounted(loadFile)
</script>

<template>
  <div class="category-root">
    <div class="cinema-panel console" v-loading="loading">
      <!-- ==================== 控制台顶栏 ==================== -->
      <header class="console-header">
        <div class="header-left">
          <div class="section-icon">
            <Settings2 :size="17" />
          </div>
          <div class="header-meta">
            <div class="header-title-row">
              <h1 class="header-title">策略配置编辑器</h1>
              <span class="cinema-pill cinema-mono">category.yaml</span>
            </div>
            <p class="header-desc">直接编辑分类策略规则文件，保存后立即生效</p>
          </div>
        </div>

        <div class="header-actions">
          <button
            type="button"
            class="cinema-btn cinema-btn--primary"
            :disabled="loading"
            @click="saveFile"
          >
            <Save :size="15" />
            <span>保存配置</span>
          </button>
        </div>
      </header>

      <!-- ==================== YAML 编辑区 ==================== -->
      <div class="editor-area">
        <el-input
          v-model="fileContent"
          type="textarea"
          :rows="25"
          placeholder="// 策略配置 · 加载中..."
          class="editor-input"
        />
      </div>

      <!-- ==================== 底部状态栏 ==================== -->
      <footer class="status-bar">
        <div class="status-left">
          <span class="status-dot" :class="{ 'is-loading': loading }"></span>
          <span class="status-text cinema-mono">{{ loading ? 'Loading...' : 'System Ready' }}</span>
        </div>
        <div class="status-labels cinema-mono">
          <span>YAML</span>
          <span class="status-sep" aria-hidden="true">·</span>
          <span>UTF-8</span>
        </div>
      </footer>
    </div>
  </div>
</template>

<style scoped lang="postcss">
/* ==================== 根容器 ==================== */
.category-root {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  padding: 16px 24px 20px;
}

/* ==================== 黑曜石配置控制台 ==================== */
.console {
  display: flex;
  flex-direction: column;
  flex: 1;
  width: 100%;
  min-height: 0;
  overflow: hidden;
  background: var(--bg-surface);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
}

/* ==================== 控制台顶栏 ==================== */
.console-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px 16px;
  flex-wrap: wrap;
  padding: 14px 20px;
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-subtle);
}

.header-left {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.section-icon {
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-sm);
  color: #93B4FF;
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
}

.header-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.header-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.header-title {
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.015em;
  color: var(--text-primary);
  line-height: 1.3;
}

.header-desc {
  font-size: 12px;
  color: var(--text-tertiary);
  line-height: 1.4;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

/* ==================== YAML 编辑区 ==================== */
.editor-area {
  flex: 1;
  min-height: 0;
  width: 100%;
  background: var(--bg-subtle);
  padding: 16px 20px;
  overflow: hidden;
  transition: box-shadow 0.16s ease;
}

.editor-area:focus-within {
  box-shadow: inset 0 0 0 1px var(--accent-primary-border);
}

.editor-area :deep(.el-textarea) {
  display: block;
  width: 100%;
  height: 100%;
}

.editor-area :deep(.el-textarea__inner) {
  width: 100%;
  height: 100%;
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  line-height: 1.65;
  color: var(--text-primary);
  caret-color: var(--accent-primary);
  background-color: transparent !important;
  border: none !important;
  border-radius: 0 !important;
  box-shadow: none !important;
  outline: none !important;
  padding: 0;
  resize: none;
  scrollbar-width: thin;
  scrollbar-color: rgba(255, 255, 255, 0.14) transparent;
}

.editor-area :deep(.el-textarea__inner:focus),
.editor-area :deep(.el-textarea__inner:focus-visible) {
  background-color: transparent !important;
  border: none !important;
  box-shadow: none !important;
  outline: none !important;
}

.editor-area :deep(.el-textarea__inner::placeholder) {
  color: var(--text-faint);
}

.editor-area :deep(.el-textarea__inner::-webkit-scrollbar) {
  width: 5px;
  height: 5px;
}

.editor-area :deep(.el-textarea__inner::-webkit-scrollbar-track) {
  background: transparent;
}

.editor-area :deep(.el-textarea__inner::-webkit-scrollbar-thumb) {
  background: rgba(255, 255, 255, 0.14);
  border-radius: 999px;
}

.editor-area :deep(.el-textarea__inner::-webkit-scrollbar-thumb:hover) {
  background: rgba(255, 255, 255, 0.28);
}

.console :deep(.el-loading-mask) {
  background-color: var(--bg-overlay);
  backdrop-filter: blur(4px);
}

/* ==================== 底部状态栏 ==================== */
.status-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 20px;
  background: var(--bg-surface);
  border-top: 1px solid var(--border-subtle);
}

.status-left {
  display: flex;
  align-items: center;
  gap: 7px;
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: var(--accent-green);
  flex-shrink: 0;
}

.status-dot.is-loading {
  background: var(--accent-yellow);
}

.status-text {
  font-size: 11px;
  color: var(--text-tertiary);
  letter-spacing: 0.02em;
}

.status-labels {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  color: var(--text-tertiary);
  text-transform: uppercase;
  letter-spacing: 0.06em;
}

.status-sep {
  color: var(--text-faint);
}

/* ==================== 移动端响应式 ==================== */
@media (max-width: 768px) {
  .category-root {
    padding: 10px 12px 14px;
  }

  .console-header {
    padding: 12px 14px;
  }

  .header-actions {
    width: 100%;
  }

  .header-actions .cinema-btn {
    flex: 1;
  }

  .editor-area {
    padding: 12px 14px;
  }

  .status-bar {
    padding: 8px 14px;
  }
}
</style>
