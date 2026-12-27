<script setup lang="ts">
import { ref, shallowRef, onMounted, onUnmounted, computed } from 'vue'
import type { Component } from 'vue'
import { LayoutGrid, Menu, X } from 'lucide-vue-next'

import Sidebar from './components/Sidebar.vue'
import { menuGroups } from './config/menu'
import type { MenuItem } from './config/menu'
import type {
  OrganizeNavigationContext,
  OrganizeReturnState,
} from './components/version-cleanup/types'

const isCollapse = ref(false)
const activeMenu = ref('dashboard')
const windowWidth = ref(window.innerWidth)
const mobileDrawerOpen = ref(false)

const isMobile = computed(() => windowWidth.value < 768)

// 单一数据源派生：拍平分组 → 组件解析 + 移动端导航
const menuItems = computed(() => menuGroups.flatMap(g => g.items))

// 移动端底部 4 个高频直达入口（其余 8 项收归「更多」分组抽屉）
const MOBILE_PRIMARY_KEYS = ['dashboard', 'rss', 'netdisk', 'qb'] as const
const mobilePrimaryItems = computed<MenuItem[]>(() =>
  MOBILE_PRIMARY_KEYS
    .map(key => menuItems.value.find(item => item.index === key))
    .filter((item): item is MenuItem => Boolean(item))
)

const isMoreMenuActive = computed(() =>
  !MOBILE_PRIMARY_KEYS.includes(activeMenu.value as (typeof MOBILE_PRIMARY_KEYS)[number])
)

const activeMenuLabel = computed(() =>
  menuItems.value.find(i => i.index === activeMenu.value)?.label ?? 'Media Manager'
)

const currentComponent = shallowRef<Component>(
  menuItems.value.find(i => i.index === activeMenu.value)?.component
  ?? menuItems.value[0]!.component // menuGroups 为静态非空配置，安全兜底
)

// 一次性跨页导航状态（仅存目录范围与返回态，严禁存管理员密钥或删除授权）
const organizeContext = ref<OrganizeNavigationContext | null>(null)
const cleanupReturnState = ref<OrganizeReturnState | null>(null)

const navigateToMenu = (index: string) => {
  activeMenu.value = index
  const item = menuItems.value.find(i => i.index === index)
  if (item) currentComponent.value = item.component
  mobileDrawerOpen.value = false
}

const handleSelect = (index: string) => {
  // 常规菜单点击进入时清除此前的一次性目录限制与返回上下文
  organizeContext.value = null
  cleanupReturnState.value = null
  navigateToMenu(index)
}

const handleOpenMediaOrganize = (ctx: OrganizeNavigationContext) => {
  organizeContext.value = ctx
  cleanupReturnState.value = null
  navigateToMenu('media-organize')
}

const handleReturnToCleanup = (state: OrganizeReturnState) => {
  organizeContext.value = null
  cleanupReturnState.value = state
  navigateToMenu('cleanup')
}

const handleExitDirectoryScope = () => {
  organizeContext.value = null
}

const handleReturnStateConsumed = () => {
  cleanupReturnState.value = null
}

const currentPageProps = computed<Record<string, unknown>>(() => {
  if (activeMenu.value === 'media-organize') {
    return { directoryContext: organizeContext.value }
  }
  if (activeMenu.value === 'cleanup') {
    return { returnState: cleanupReturnState.value }
  }
  return {}
})

const handleResize = () => {
  windowWidth.value = window.innerWidth
  if (window.innerWidth < 768) {
    isCollapse.value = true
  } else {
    mobileDrawerOpen.value = false
  }
}

onMounted(() => {
  handleResize()
  window.addEventListener('resize', handleResize)
})

onUnmounted(() => {
  window.removeEventListener('resize', handleResize)
})
</script>

<template>
  <div class="app-root">
    <!-- ==================== 桌面端布局 ==================== -->
    <div class="app-layout" v-if="!isMobile">
      <Sidebar
        :collapsed="isCollapse"
        :active-menu="activeMenu"
        :menu-groups="menuGroups"
        @select="handleSelect"
        @toggle-collapse="isCollapse = !isCollapse"
      />

      <el-main class="app-main">
        <component
          :is="currentComponent"
          :key="activeMenu"
          v-bind="currentPageProps"
          @open-media-organize="handleOpenMediaOrganize"
          @return-to-cleanup="handleReturnToCleanup"
          @exit-directory-scope="handleExitDirectoryScope"
          @return-state-consumed="handleReturnStateConsumed"
        />
      </el-main>
    </div>

    <!-- ==================== 移动端布局 ==================== -->
    <div class="mobile-layout" v-else>
      <!-- 顶部标题栏 -->
      <header class="mobile-header">
        <button
          type="button"
          class="mobile-menu-trigger"
          aria-label="打开导航菜单"
          @click="mobileDrawerOpen = true"
        >
          <Menu :size="18" />
        </button>
        <span class="mobile-title">{{ activeMenuLabel }}</span>
        <span class="mobile-header-spacer" aria-hidden="true"></span>
      </header>

      <!-- 主内容区 -->
      <main class="mobile-content">
        <component
          :is="currentComponent"
          :key="activeMenu"
          v-bind="currentPageProps"
          @open-media-organize="handleOpenMediaOrganize"
          @return-to-cleanup="handleReturnToCleanup"
          @exit-directory-scope="handleExitDirectoryScope"
          @return-state-consumed="handleReturnStateConsumed"
        />
      </main>

      <!-- 底部 4 主入口 + 更多 -->
      <nav class="mobile-tabbar safe-bottom" aria-label="移动端主导航">
        <button
          v-for="item in mobilePrimaryItems"
          :key="item.index"
          type="button"
          class="tabbar-item"
          :class="{ active: activeMenu === item.index && !mobileDrawerOpen }"
          @click="handleSelect(item.index)"
        >
          <component :is="item.icon" :size="19" />
          <span class="tabbar-label">{{ item.label }}</span>
        </button>

        <button
          type="button"
          class="tabbar-item"
          :class="{ active: isMoreMenuActive || mobileDrawerOpen }"
          :aria-expanded="mobileDrawerOpen"
          aria-controls="mobile-nav-drawer"
          @click="mobileDrawerOpen = !mobileDrawerOpen"
        >
          <LayoutGrid :size="19" />
          <span class="tabbar-label">更多</span>
        </button>
      </nav>

      <!-- 分组上拉导航抽屉 -->
      <Transition name="sheet-fade">
        <div
          v-if="mobileDrawerOpen"
          class="mobile-sheet-backdrop"
          @click.self="mobileDrawerOpen = false"
        >
          <section
            id="mobile-nav-drawer"
            class="mobile-sheet safe-bottom"
            role="dialog"
            aria-modal="true"
            aria-label="全部功能导航"
          >
            <div class="sheet-handle-bar" aria-hidden="true"></div>
            <div class="sheet-header">
              <span class="sheet-title">全部功能</span>
              <button
                type="button"
                class="sheet-close"
                aria-label="关闭导航菜单"
                @click="mobileDrawerOpen = false"
              >
                <X :size="17" />
              </button>
            </div>

            <div class="sheet-body">
              <div v-for="group in menuGroups" :key="group.title" class="sheet-group">
                <div class="sheet-group-title">{{ group.title }}</div>
                <div class="sheet-grid">
                  <button
                    v-for="item in group.items"
                    :key="item.index"
                    type="button"
                    class="sheet-item"
                    :class="{ active: activeMenu === item.index }"
                    @click="handleSelect(item.index)"
                  >
                    <component :is="item.icon" :size="16" class="sheet-item-icon" />
                    <span class="sheet-item-label">{{ item.label }}</span>
                  </button>
                </div>
              </div>
            </div>
          </section>
        </div>
      </Transition>
    </div>
  </div>
</template>

<style scoped>
/* ==================== 桌面端样式 ==================== */
.app-root {
  width: 100%;
  height: 100vh;
  overflow: hidden;
  background-color: var(--bg-canvas);
}

.app-layout {
  display: flex;
  height: 100%;
  background-color: var(--bg-canvas);
}

.app-main {
  flex: 1;
  min-width: 0;
  padding: 0;
  overflow-y: auto;
  overflow-x: hidden;
  -webkit-overflow-scrolling: touch;
  background-color: var(--bg-canvas);
}

/* ==================== 移动端样式 ==================== */
.mobile-layout {
  display: flex;
  flex-direction: column;
  height: 100vh;
  height: 100dvh;
  background-color: var(--bg-canvas);
  position: relative;
}

.mobile-header {
  height: 48px;
  padding: 0 12px;
  background: var(--bg-overlay);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  display: flex;
  align-items: center;
  justify-content: space-between;
  z-index: 20;
  flex-shrink: 0;
  border-bottom: 1px solid var(--border-subtle);
}

.mobile-menu-trigger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-secondary);
  cursor: pointer;
}

.mobile-menu-trigger:active {
  background: var(--bg-elevated);
  color: var(--text-primary);
}

.mobile-header-spacer {
  width: 34px;
  height: 34px;
}

.mobile-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.015em;
}

.mobile-content {
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  -webkit-overflow-scrolling: touch;
  background-color: var(--bg-canvas);
}

/* 底部 5 槽位 Tab 栏 */
.mobile-tabbar {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  align-items: center;
  background: rgba(14, 16, 21, 0.94);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
  border-top: 1px solid var(--border-subtle);
  min-height: 56px;
  padding-top: 4px;
  flex-shrink: 0;
  z-index: 25;
}

.tabbar-item {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  height: 48px;
  border: none;
  background: transparent;
  color: var(--text-tertiary);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: color 0.16s ease;
}

.tabbar-item:active {
  opacity: 0.78;
}

.tabbar-item.active {
  color: var(--accent-primary);
}

.tabbar-item.active::before {
  content: '';
  position: absolute;
  top: -4px;
  left: 50%;
  transform: translateX(-50%);
  width: 20px;
  height: 2px;
  border-radius: 0 0 2px 2px;
  background: var(--accent-primary);
}

.tabbar-label {
  font-size: 10.5px;
  line-height: 1.1;
  font-weight: 500;
  white-space: nowrap;
}

.tabbar-item.active .tabbar-label {
  font-weight: 600;
}

/* ==================== 移动端分组上拉抽屉 ==================== */
.mobile-sheet-backdrop {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: flex;
  align-items: flex-end;
  background: rgba(5, 6, 8, 0.72);
  backdrop-filter: blur(4px);
}

.mobile-sheet {
  width: 100%;
  max-height: 82vh;
  display: flex;
  flex-direction: column;
  background: var(--bg-surface);
  border-top: 1px solid var(--border-hover);
  border-radius: 16px 16px 0 0;
  box-shadow: 0 -16px 48px rgba(0, 0, 0, 0.65);
  overflow: hidden;
}

.sheet-handle-bar {
  width: 36px;
  height: 4px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.16);
  margin: 10px auto 4px;
  flex-shrink: 0;
}

.sheet-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 16px 12px;
  border-bottom: 1px solid var(--border-subtle);
  flex-shrink: 0;
}

.sheet-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
}

.sheet-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  cursor: pointer;
}

.sheet-body {
  overflow-y: auto;
  padding: 14px 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.sheet-group-title {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-faint);
  margin-bottom: 8px;
  padding-left: 2px;
}

.sheet-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.sheet-item {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.sheet-item.active {
  background: var(--accent-primary-soft);
  border-color: var(--accent-primary-border);
  color: var(--text-primary);
  font-weight: 600;
}

.sheet-item.active .sheet-item-icon {
  color: var(--accent-primary);
}

.sheet-item-icon {
  flex-shrink: 0;
  color: var(--text-tertiary);
}

.sheet-item-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 抽屉动画 */
.sheet-fade-enter-active,
.sheet-fade-leave-active {
  transition: opacity 0.2s ease;
}

.sheet-fade-enter-active .mobile-sheet,
.sheet-fade-leave-active .mobile-sheet {
  transition: transform 0.24s cubic-bezier(0.22, 1, 0.36, 1);
}

.sheet-fade-enter-from,
.sheet-fade-leave-to {
  opacity: 0;
}

.sheet-fade-enter-from .mobile-sheet,
.sheet-fade-leave-to .mobile-sheet {
  transform: translateY(100%);
}
</style>
