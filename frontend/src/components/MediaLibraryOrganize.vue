<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowLeft, FolderCog, KeyRound, LogOut } from 'lucide-vue-next'
import VersionCleanupWorkspace from './version-cleanup/VersionCleanupWorkspace.vue'
import VersionCleanupRecords from './version-cleanup/VersionCleanupRecords.vue'
import VersionCleanupRules from './version-cleanup/VersionCleanupRules.vue'
import type {
  OrganizeNavigationContext,
  OrganizeReturnState,
} from './version-cleanup/types'

const props = defineProps<{
  directoryContext?: OrganizeNavigationContext | null
}>()

const emit = defineEmits<{
  (e: 'return-to-cleanup', returnState: OrganizeReturnState): void
  (e: 'exit-directory-scope'): void
}>()

const activeTab = ref<'cleanup' | 'records' | 'rules'>('cleanup')
const recordsDefaultTab = ref<'tasks' | 'logs' | 'scans'>('tasks')
const adminKey = ref('')
const hasMutated = ref(false)
const resolvedLibraryRoot = ref('')
const resolvedLibraryLabel = ref('媒体库（待整理）')

watch(() => props.directoryContext, (ctx) => {
  hasMutated.value = false
  if (ctx) {
    activeTab.value = 'cleanup'
  }
}, { immediate: true })

const isFromDirectory = computed(() => Boolean(props.directoryContext))

function handleMutated() {
  hasMutated.value = true
}

function handleResolvedLibrary(info: { root_path: string; label: string }) {
  resolvedLibraryRoot.value = info.root_path || ''
  resolvedLibraryLabel.value = info.label || '媒体库（待整理）'
}

function handleExitScope() {
  emit('exit-directory-scope')
}

function handleReturnToDirectory() {
  if (!props.directoryContext?.returnState) return
  emit('return-to-cleanup', {
    ...props.directoryContext.returnState,
    needsMediaForceRefresh: hasMutated.value,
  })
}

function openRecords(tab: 'tasks' | 'logs' | 'scans' = 'logs') {
  recordsDefaultTab.value = tab
  activeTab.value = 'records'
}
</script>

<template>
  <div class="mlo-page">
    <header class="cinema-header mlo-header">
      <div class="title-wrap">
        <div class="title-icon"><FolderCog :size="18" /></div>
        <div class="cinema-header-title-group">
          <div class="cinema-header-title-row">
            <h1 class="cinema-title">媒体库整理</h1>
            <span v-if="isFromDirectory" class="cinema-pill cinema-pill--primary">来自：种子清理</span>
          </div>
          <p class="cinema-subtitle">
            针对媒体库（待整理）执行只读版本分析、残缺补全与可核验清理
          </p>
        </div>
      </div>

      <div class="cinema-header-actions mlo-actions">
        <button
          v-if="isFromDirectory"
          type="button"
          class="cinema-btn"
          data-testid="mlo-return-btn"
          @click="handleReturnToDirectory"
        >
          <ArrowLeft :size="14" />
          <span>返回原目录</span>
        </button>

        <div class="vc-key-box">
          <KeyRound :size="14" />
          <input
            v-model="adminKey"
            type="password"
            placeholder="自动化管理密钥（仅内存保留）"
            aria-label="自动化管理密钥"
            class="vc-key-input"
          />
        </div>
      </div>
    </header>

    <div class="mlo-content">
      <!-- 来自种子清理的目录范围锁定提示条 -->
      <section v-if="directoryContext" class="cinema-panel scope-lock-banner" data-testid="mlo-scope-banner">
        <div class="scope-lock-info">
          <div class="scope-lock-top">
            <span class="cinema-pill cinema-pill--primary">{{ resolvedLibraryLabel }}</span>
            <span v-if="resolvedLibraryRoot" class="cinema-mono scope-root-path">{{ resolvedLibraryRoot }}</span>
          </div>
          <div class="scope-lock-breadcrumb">
            <strong>{{ directoryContext.breadcrumbLabel }}</strong>
            <span class="scope-sep">·</span>
            <span class="scope-summary">{{ directoryContext.scopeSummary }}</span>
          </div>
        </div>
        <div class="scope-lock-actions">
          <button
            type="button"
            class="cinema-btn"
            data-testid="mlo-exit-scope-btn"
            @click="handleExitScope"
          >
            <LogOut :size="13" />
            <span>退出当前目录范围</span>
          </button>
        </div>
      </section>

      <nav class="workspace-tabs" aria-label="媒体库整理功能切换">
        <button
          type="button"
          class="ws-tab"
          :class="{ active: activeTab === 'cleanup' }"
          @click="activeTab = 'cleanup'"
        >
          版本清理
        </button>
        <button
          type="button"
          class="ws-tab"
          :class="{ active: activeTab === 'records' }"
          @click="activeTab = 'records'"
        >
          清理记录
        </button>
        <button
          type="button"
          class="ws-tab"
          :class="{ active: activeTab === 'rules' }"
          @click="activeTab = 'rules'"
        >
          规则设置
        </button>
      </nav>

      <VersionCleanupWorkspace
        v-if="activeTab === 'cleanup'"
        :admin-key="adminKey"
        :directory-context="directoryContext || null"
        default-library-id="cd2_media_dir"
        default-category="国产剧"
        :standalone-mode="!directoryContext"
        @mutated="handleMutated"
        @resolved-library="handleResolvedLibrary"
        @open-records="openRecords"
        @return-to-directory="handleReturnToDirectory"
      />
      <VersionCleanupRecords
        v-else-if="activeTab === 'records'"
        :admin-key="adminKey"
        :default-tab="recordsDefaultTab"
        @mutated="handleMutated"
      />
      <VersionCleanupRules
        v-else
        :admin-key="adminKey"
      />
    </div>
  </div>
</template>

<style scoped>
.mlo-page {
  min-height: 100%;
  background: var(--bg-canvas);
  color: var(--text-primary);
  display: flex;
  flex-direction: column;
}

.mlo-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.title-wrap {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.title-icon {
  width: 38px;
  height: 38px;
  border-radius: var(--radius-md);
  background: var(--accent-primary-soft);
  border: 1px solid var(--accent-primary-border);
  color: var(--accent-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.mlo-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.vc-key-box {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-tertiary);
}

.vc-key-input {
  border: none;
  outline: none;
  background: transparent;
  color: var(--text-primary);
  font-size: 12.5px;
  width: 190px;
}

.mlo-content {
  padding: 16px 24px 36px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-width: 1440px;
  width: 100%;
  margin: 0 auto;
}

.scope-lock-banner {
  padding: 12px 16px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  border-color: var(--accent-primary-border);
  background: linear-gradient(135deg, rgba(94, 139, 255, 0.08), var(--bg-surface));
}

.scope-lock-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}

.scope-lock-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.scope-root-path {
  font-size: 12px;
  color: var(--text-tertiary);
  word-break: break-all;
}

.scope-lock-breadcrumb {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 13.5px;
  color: var(--text-primary);
}

.scope-sep {
  color: var(--text-faint);
}

.scope-summary {
  font-size: 12.5px;
  color: var(--text-secondary);
}

.scope-lock-actions {
  flex-shrink: 0;
}

.workspace-tabs {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px;
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  border: 1px solid var(--border-subtle);
  align-self: flex-start;
  max-width: 100%;
  overflow-x: auto;
}

.ws-tab {
  padding: 7px 14px;
  border-radius: var(--radius-sm);
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.ws-tab:hover {
  color: var(--text-primary);
}

.ws-tab.active {
  background: var(--bg-active);
  color: var(--text-primary);
  font-weight: 600;
}

@media (max-width: 768px) {
  .mlo-content {
    padding: 12px 12px calc(76px + env(safe-area-inset-bottom, 0px));
  }
  .vc-key-input {
    width: 150px;
  }
  .mlo-actions {
    width: 100%;
    justify-content: space-between;
  }
}
</style>
