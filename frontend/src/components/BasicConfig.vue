<script setup lang="ts">
import { ref, shallowRef } from 'vue'
import type { Component } from 'vue'
import {
  Server, Cloud, Settings, Download, FolderTree, CloudUpload, Database, Languages, MessageSquare
} from 'lucide-vue-next'

import EmbyConfig from './settings/EmbyConfig.vue'
import CD2Config from './settings/CD2Config.vue'
import MPConfig from './settings/MPConfig.vue'
import QbConfig from './settings/QbConfig.vue'
import CategoryConfig from './settings/CategoryConfig.vue'
import WebDAVConfig from './settings/WebDAVConfig.vue'
import DatabaseConfig from './settings/DatabaseConfig.vue'
import LocalizationConfig from './settings/LocalizationConfig.vue'
import AutomationPanel from './AutomationPanel.vue'
import DanmuConfig from './settings/DanmuConfig.vue'

// ==================== Tab 定义（水平页签，单一数据源） ====================
interface ConfigTab {
  key: string
  label: string
  icon: Component
  component: Component
}

const tabs: ConfigTab[] = [
  { key: 'emby', label: 'Emby & AI', icon: Server, component: EmbyConfig },
  { key: 'cd2', label: 'CD2 挂载', icon: Cloud, component: CD2Config },
  { key: 'mp', label: 'MoviePilot & 策略', icon: Settings, component: MPConfig },
  { key: 'qb', label: '下载器 qB', icon: Download, component: QbConfig },
  { key: 'category', label: '分类规则', icon: FolderTree, component: CategoryConfig },
  { key: 'webdav', label: 'WebDAV 图片缓存', icon: CloudUpload, component: WebDAVConfig },
  { key: 'database', label: '数据库', icon: Database, component: DatabaseConfig },
  { key: 'localization', label: 'AI·汉化', icon: Languages, component: LocalizationConfig },
  { key: 'telegram', label: 'Telegram 通知', icon: MessageSquare, component: AutomationPanel },
  { key: 'danmu', label: '弹幕服务', icon: MessageSquare, component: DanmuConfig }
]

const activeKey = ref(tabs[0].key)
// shallowRef 避免对整个组件做深响应式代理（配合 KeepAlive 缓存各页签实例）
const activeComponent = shallowRef<Component>(tabs[0].component)

const selectTab = (key: string) => {
  activeKey.value = key
  const tab = tabs.find(t => t.key === key)
  if (tab) activeComponent.value = tab.component
}

// 键盘方向键切换页签（无障碍）
const onTabKeydown = (e: KeyboardEvent) => {
  const idx = tabs.findIndex(t => t.key === activeKey.value)
  if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
    e.preventDefault()
    const dir = e.key === 'ArrowRight' ? 1 : -1
    const next = tabs[(idx + dir + tabs.length) % tabs.length]
    selectTab(next.key)
    // 焦点跟随激活页签
    const btns = (e.currentTarget as HTMLElement).querySelectorAll<HTMLButtonElement>('[role="tab"]')
    btns[(idx + dir + tabs.length) % tabs.length]?.focus()
  }
}
</script>

<template>
  <div class="basic-config">
    <!-- ==================== 页头 + 水平 Tab 导航 ==================== -->
    <header class="config-header">
      <div class="header-left">
        <h1 class="config-title">基础配置</h1>
        <p class="config-subtitle">Emby · CD2 · MoviePilot · qB · 分类 · WebDAV · 数据库 · AI汉化</p>
      </div>

      <div
        class="tab-bar"
        role="tablist"
        aria-label="基础配置页签"
        @keydown="onTabKeydown"
      >
        <button
          v-for="tab in tabs"
          :key="tab.key"
          type="button"
          role="tab"
          :aria-selected="activeKey === tab.key"
          :class="['tab-btn', { active: activeKey === tab.key }]"
          @click="selectTab(tab.key)"
        >
          <component :is="tab.icon" :size="15" />
          <span>{{ tab.label }}</span>
        </button>
      </div>
    </header>

    <!-- ==================== 页签内容（KeepAlive 保活，切换不丢表单数据） ==================== -->
    <div class="config-content">
      <KeepAlive>
        <component :is="activeComponent" />
      </KeepAlive>
    </div>
  </div>
</template>

<style scoped lang="postcss">
.basic-config {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  background-color: var(--bg-canvas);
}

/* ==================== 页头 ==================== */
.config-header {
  position: sticky;
  top: 0;
  z-index: 40;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 20px;
  padding: 14px 24px;
  background: var(--bg-overlay);
  backdrop-filter: blur(14px) saturate(130%);
  -webkit-backdrop-filter: blur(14px) saturate(130%);
  border-bottom: 1px solid var(--border-subtle);
}

.header-left {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.config-title {
  font-size: 18px;
  font-weight: 600;
  line-height: 1.25;
  letter-spacing: -0.02em;
  color: var(--text-primary);
}

.config-subtitle {
  font-size: 12px;
  line-height: 1.4;
  color: var(--text-tertiary);
}

/* ==================== 水平分段 Tab 栏 ==================== */
.tab-bar {
  display: inline-flex;
  max-width: 100%;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  border: 1px solid var(--border-default);
  overflow-x: auto;
  scrollbar-width: none;
}

.tab-bar::-webkit-scrollbar {
  display: none;
}

.tab-btn {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
  padding: 6px 12px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  font-family: inherit;
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.tab-btn svg {
  color: var(--text-tertiary);
  transition: color 0.16s ease;
}

.tab-btn:hover {
  color: var(--text-primary);
  background: rgba(255, 255, 255, 0.04);
}

.tab-btn:hover svg {
  color: var(--text-secondary);
}

.tab-btn:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--accent-primary-border);
}

.tab-btn.active {
  color: var(--text-primary);
  background: var(--bg-active);
  border-color: var(--border-default);
  box-shadow: var(--specular-top);
  font-weight: 600;
}

.tab-btn.active svg {
  color: var(--accent-primary);
}

/* ==================== 页签内容区 ==================== */
.config-content {
  position: relative;
  z-index: 1;
  min-height: 0;
  flex: 1;
  overflow-y: auto;
  background-color: var(--bg-canvas);
}

@media (max-width: 768px) {
  .config-header {
    padding: 12px 14px;
    gap: 10px 14px;
  }

  .config-title {
    font-size: 16px;
  }

  .tab-bar {
    width: 100%;
  }

  .tab-btn {
    padding: 6px 10px;
    font-size: 12px;
  }
}
</style>
