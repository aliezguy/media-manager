<script setup lang="ts">
import { ref } from 'vue'

export interface PlanRow {
  season: number
  version: string
  action: string
  reason: string
  source: string[]
  media: string[]
  source_files: string[]
  media_files: string[]
  conflicts: string[]
  source_dirs: string[]
  media_dirs: string[]
  add: string[]
  keep: string[]
  missing: string[]
  issues: string[]
}

const visible = ref(false)
const title = ref('')
const rows = ref<PlanRow[]>([])

function show(name: string, plan: PlanRow[]) {
  title.value = name
  rows.value = plan
  visible.value = true
}
defineExpose({ show })
</script>

<template>
  <el-dialog v-model="visible" :title="'整理预览 · ' + title" width="min(880px, 94vw)" append-to-body>
    <el-alert title="方案生成时的目录快照 · 仅展示差异，实际执行状态请查看整理中心" type="info" :closable="false" />
    <el-table :data="rows" max-height="60vh" empty-text="未找到匹配的季目录，请核对年份和 TMDB ID">
      <el-table-column type="expand">
        <template #default="{ row }">
          <div class="inventory">
            <div>已完结 {{ row.source_dirs.join('、') }} · {{ row.source.join('、') || '无可识别内容' }}</div>
            <div>媒体库 {{ row.media_dirs.join('、') }} · {{ row.media.join('、') || '无可识别内容' }}</div>
            <details v-if="row.source_files.length || row.media_files.length">
              <summary>查看文件名</summary>
              <div v-for="file in row.source_files" :key="'src' + file">已完结 · {{ file }}</div>
              <div v-for="file in row.media_files" :key="'dst' + file">媒体库 · {{ file }}</div>
            </details>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="季 / 版本" min-width="120">
        <template #default="{ row }">{{ row.season >= 0 ? 'S' + row.season : '' }} {{ row.version }}</template>
      </el-table-column>
      <el-table-column label="建议" min-width="160">
        <template #default="{ row }">
          <el-tag :type="row.action === '人工确认' ? 'warning' : 'info'">{{ row.action }}</el-tag>
          <div>{{ row.reason }}</div>
        </template>
      </el-table-column>
      <el-table-column label="两端差异" min-width="170">
        <template #default="{ row }">
          <div v-if="row.missing.length">已完结缺集 · {{ row.missing.join('、') }}</div>
          <div v-if="row.add.length">已完结独有 · {{ row.add.join('、') }}</div>
          <div v-if="row.keep.length">媒体库独有 · {{ row.keep.join('、') }}</div>
          <div v-if="row.conflicts.length">同集文件不同 · {{ row.conflicts.join('、') }}</div>
          <div v-if="row.issues.length">需核对 · {{ row.issues.join('、') }}</div>
        </template>
      </el-table-column>
    </el-table>
  </el-dialog>
</template>

<style scoped>
.inventory { padding: 8px 20px; overflow-wrap: anywhere; line-height: 1.8; }
</style>
