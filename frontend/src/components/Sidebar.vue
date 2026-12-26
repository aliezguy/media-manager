<script setup lang="ts">
import { PanelLeftClose, PanelLeftOpen, Clapperboard } from 'lucide-vue-next'
import type { MenuGroup } from '../config/menu'

// 纯展示组件 (Dumb Component)：菜单数据由父组件 App.vue 通过 menuGroups prop 注入
withDefaults(defineProps<{
  collapsed?: boolean
  activeMenu?: string
  menuGroups: MenuGroup[]
}>(), {
  collapsed: false,
  activeMenu: '',
})

defineEmits(['select', 'toggle-collapse'])

const VERSION = 'v1.0.0'
</script>

<template>
  <aside
    class="cinema-sidebar"
    :class="collapsed ? 'is-collapsed' : 'is-expanded'"
  >
    <!-- ==================== 品牌区 ==================== -->
    <div class="sidebar-brand" :class="{ centered: collapsed }">
      <div class="brand-mark" aria-hidden="true">
        <Clapperboard :size="15" />
      </div>
      <div v-if="!collapsed" class="brand-text">
        <span class="brand-title">Media Manager</span>
      </div>
    </div>

    <!-- ==================== 分组导航 ==================== -->
    <nav class="sidebar-nav" aria-label="主导航">
      <div v-for="group in menuGroups" :key="group.title" class="nav-group">
        <div v-if="!collapsed" class="nav-group-title">
          {{ group.title }}
        </div>
        <div v-else class="nav-group-divider"></div>

        <button
          v-for="item in group.items"
          :key="item.index"
          type="button"
          class="nav-item"
          :class="[
            { active: item.index === activeMenu },
            { centered: collapsed }
          ]"
          :title="collapsed ? item.label : undefined"
          :aria-current="item.index === activeMenu ? 'page' : undefined"
          @click="$emit('select', item.index)"
        >
          <span v-if="item.index === activeMenu" class="active-rail" aria-hidden="true"></span>
          <component
            :is="item.icon"
            class="nav-icon"
            :size="17"
          />
          <span v-if="!collapsed" class="nav-label">{{ item.label }}</span>
        </button>
      </div>
    </nav>

    <!-- ==================== 底部操作与版本 ==================== -->
    <div class="sidebar-footer">
      <button
        type="button"
        class="collapse-btn"
        :class="{ centered: collapsed }"
        :title="collapsed ? '展开侧边栏' : '折叠侧边栏'"
        @click="$emit('toggle-collapse')"
      >
        <component :is="collapsed ? PanelLeftOpen : PanelLeftClose" :size="16" />
        <span v-if="!collapsed">收起侧边栏</span>
      </button>
      <div class="sidebar-version" :class="{ centered: collapsed }">
        <span class="cinema-mono">{{ VERSION }}</span>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.cinema-sidebar {
  display: flex;
  flex-direction: column;
  height: 100%;
  flex-shrink: 0;
  overflow: hidden;
  background: var(--bg-subtle);
  border-right: 1px solid var(--border-subtle);
  transition: width 0.22s cubic-bezier(0.22, 1, 0.36, 1);
}

.cinema-sidebar.is-expanded {
  width: 224px;
}

.cinema-sidebar.is-collapsed {
  width: 64px;
}

/* ==================== 品牌区 ==================== */
.sidebar-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 54px;
  padding: 0 14px;
  flex-shrink: 0;
  border-bottom: 1px solid var(--border-subtle);
}

.sidebar-brand.centered {
  justify-content: center;
  padding: 0;
}

.brand-mark {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  flex-shrink: 0;
  border-radius: 8px;
  background: var(--bg-elevated);
  border: 1px solid var(--border-hover);
  box-shadow: var(--specular-top);
  color: var(--accent-primary);
}

.brand-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.brand-title {
  font-size: 14.5px;
  font-weight: 600;
  letter-spacing: -0.02em;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* ==================== 导航列表 ==================== */
.sidebar-nav {
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 12px 10px;
}

.nav-group {
  margin-bottom: 16px;
}

.nav-group:last-child {
  margin-bottom: 4px;
}

.nav-group-title {
  padding: 0 10px 6px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--text-faint);
  user-select: none;
}

.nav-group-divider {
  height: 1px;
  margin: 4px 10px 10px;
  background: var(--border-subtle);
}

.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  height: 36px;
  margin: 2px 0;
  padding: 0 10px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
}

.nav-item.centered {
  justify-content: center;
  padding: 0;
}

.nav-item:hover {
  background: rgba(255, 255, 255, 0.04);
  color: var(--text-primary);
}

.nav-item:hover .nav-icon {
  color: var(--text-primary);
}

.nav-item.active {
  background: var(--bg-active);
  border-color: var(--border-default);
  box-shadow: var(--specular-top);
  color: var(--text-primary);
  font-weight: 600;
}

.nav-item.active .nav-icon {
  color: var(--accent-primary);
}

.active-rail {
  position: absolute;
  left: -1px;
  top: 50%;
  transform: translateY(-50%);
  width: 2.5px;
  height: 18px;
  border-radius: 0 2px 2px 0;
  background: var(--accent-primary);
}

.nav-icon {
  flex-shrink: 0;
  color: var(--text-tertiary);
  transition: color 0.15s ease;
}

.nav-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ==================== 底部区 ==================== */
.sidebar-footer {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px;
  flex-shrink: 0;
  border-top: 1px solid var(--border-subtle);
}

.collapse-btn {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  height: 34px;
  padding: 0 10px;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-tertiary);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.collapse-btn.centered {
  justify-content: center;
  padding: 0;
}

.collapse-btn:hover {
  background: rgba(255, 255, 255, 0.04);
  color: var(--text-secondary);
}

.sidebar-version {
  padding: 0 10px 2px;
  font-size: 11px;
  color: var(--text-faint);
}

.sidebar-version.centered {
  padding: 0;
  text-align: center;
}

@media (prefers-reduced-motion: reduce) {
  .cinema-sidebar,
  .nav-item,
  .nav-icon,
  .collapse-btn {
    transition: none !important;
  }
}
</style>
