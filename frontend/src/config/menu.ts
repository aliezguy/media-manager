/**
 * 全局菜单配置 — 单一数据源 (Single Source of Truth)
 *
 * 桌面侧边栏 (Sidebar.vue)、移动端底部 Tab 栏、页面组件切换 (App.vue)
 * 全部从这一份配置派生，禁止任何组件再写死菜单 label / icon / index。
 */
import type { Component } from 'vue'
import {
  LayoutDashboard, CalendarClock, Download, Brush, Tags, Users,
  Library, Settings, History, MessageSquare, Rss, HardDrive, FolderCog,
} from 'lucide-vue-next'

// 页面组件
import TagManager from '../components/TagManager.vue'
import BasicConfig from '../components/BasicConfig.vue'
import WashHistory from '../components/WashHistory.vue'
import QbManager from '../components/QbManager.vue'
import TorrentCleanup from '../components/TorrentCleanup.vue'
import MediaLibraryOrganize from '../components/MediaLibraryOrganize.vue'
import TaskDashboard from '../components/TaskDashboard.vue'
import ScheduledTasks from '../components/ScheduledTasks.vue'
import ActorLocalizationStudio from '../components/ActorLocalizationStudio.vue'
import ActorLibrary from '../components/ActorLibrary.vue'
import DanmuManager from '../components/DanmuManager.vue'
import RssManager from '../components/RssManager.vue'
import NetdiskLibrary from '../components/NetdiskLibrary.vue'

export interface MenuItem {
  /** 唯一索引，App.vue 组件切换 / 侧边栏选中态 / Tab 激活态共用 */
  index: string
  label: string
  /** 导航图标（统一使用 Lucide） */
  icon: Component
  /** 对应渲染的页面组件 */
  component: Component
}

export interface MenuGroup {
  title: string
  items: MenuItem[]
}

export const menuGroups: MenuGroup[] = [
  {
    title: '仪表盘',
    items: [
      { index: 'dashboard', label: '大盘', icon: LayoutDashboard, component: TaskDashboard },
    ],
  },
  {
    title: '任务工作流',
    items: [
      { index: 'scheduler', label: '定时扫描', icon: CalendarClock, component: ScheduledTasks },
      { index: 'rss', label: 'RSS下载', icon: Rss, component: RssManager },
      { index: 'netdisk', label: '网盘库', icon: HardDrive, component: NetdiskLibrary },
      { index: 'qb', label: '下载管理', icon: Download, component: QbManager },
      { index: 'cleanup', label: '种子清理', icon: Brush, component: TorrentCleanup },
      { index: 'media-organize', label: '媒体库整理', icon: FolderCog, component: MediaLibraryOrganize },
      { index: 'history', label: '追更洗版日志', icon: History, component: WashHistory },
    ],
  },
  {
    title: '媒体与演员',
    items: [
      { index: 'manager', label: '标签管理', icon: Tags, component: TagManager },
      { index: 'actor', label: '媒体信息汉化', icon: Users, component: ActorLocalizationStudio },
      { index: 'actorLib', label: '演员库', icon: Library, component: ActorLibrary },
      { index: 'danmu', label: '媒体弹幕管理', icon: MessageSquare, component: DanmuManager },
    ],
  },
  {
    title: '系统设置',
    items: [
      { index: 'config', label: '基础配置', icon: Settings, component: BasicConfig },
    ],
  },
]
