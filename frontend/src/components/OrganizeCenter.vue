<script setup lang="ts">
import { ref } from 'vue'
import axios from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import OrganizePreview, { type PlanRow } from './OrganizePreview.vue'
import VersionCleanupRecords from './version-cleanup/VersionCleanupRecords.vue'

type Move = {src:string; dst:string; kind:string}
type Job = {id:number; active:boolean; title:string; mode:string; category:string; status:string; note:string;
  updated:string; due:string; rows:PlanRow[]; moves:Move[]; journal:Move[]}
type Settings = {drama:string; variety:string; watch:boolean; qb_id:string; qb_root:string; cleanup:boolean}
type Listing = {settings:Settings; instances:Record<string,string>; counts:Record<string,number>;
  clock:{last?:string; paused?:boolean; errors?:number}; rows:Job[]; total:number}
const modes: Record<string,string> = {preview:'模拟',manual:'半自动',auto:'全自动'}
const labels: Record<string,string> = {preview:'模拟',stabilizing:'观察中',ready:'待执行',review:'人工确认',
  waiting:'待补全',running:'执行中',checking:'等待 Emby',cleaning:'清理种子',done:'已完成',
  failed:'失败',blocked:'暂停核对',reversing:'回滚中',rolled_back:'已回滚',superseded:'已失效'}
const token = ref('')
const result = ref<Listing>()
const settings = ref<Settings>()
const active = ref<Job>()
const dialog = ref<InstanceType<typeof OrganizePreview>>()
const status = ref('')
const page = ref(1)
const busy = ref(false)
const date = (s?:string) => s?.replace('T',' ').slice(0,16)

async function request(path='',method='GET',data?:Settings) {
  return (await axios({url:'/api/automation/organize'+path,method,data,
    headers:{'X-Automation-Key':token.value},params:method==='GET'?{status:status.value,page:page.value}:undefined})).data
}
async function run(fn:()=>Promise<void>) {
  if (busy.value) return
  busy.value=true
  try { await fn() } catch(e) {
    if(e==='cancel'||e==='close') return
    const detail=axios.isAxiosError(e)?e.response?.data?.detail:null
    ElMessage.error(typeof detail==='string'?detail:'请求失败，请刷新核对任务状态')
  } finally { busy.value=false }
}
async function load(){
  const data:Listing=await request()
  result.value=data
  settings.value??={...data.settings}
  active.value=undefined
}
async function save(){
  if(!settings.value) return
  await ElMessageBox.confirm('开启监测后将重新扫描。开启监测且选择全自动的分类将在稳定后自动移动文件。清种仅移除已核验的任务。','保存并恢复调度',{type:'warning'})
  await request('','PUT',settings.value)
  await load()
  ElMessage.success('设置已保存')
}
async function scan(){
  const data=await request('/scan','POST')
  await load()
  ElMessage.info('已检查 '+data.count+' 部，异常 '+data.errors+' 部')
}
async function act(job:Job, op:string){
  const rollback=op==='rollback'
  const message=rollback?'按日志逆序恢复文件，已移除的 qB 任务不会重建。':
    op==='partial'?'保留全部冲突项，仅执行下方清单中的 '+job.moves.length+' 个移动。':
    op==='retry'?'重新检查任务和文件状态。已回滚的剧集将恢复调度。':'将按清单移动 '+job.moves.length+' 个文件。旧版与已核实的重复内容移入回收目录。'
  await ElMessageBox.confirm(message, job.title,{type:'warning',confirmButtonText:rollback?'确认回滚':'确认执行'})
  const response=await request('/'+job.id+'/'+op,'POST')
  await load()
  ElMessage.info(response.note||labels[response.status]||'已提交')
}
</script>

<template>
  <section class="organize-center">
    <div class="line">
      <strong>整理中心</strong>
      <span class="hint">国产剧 · 综艺</span>
      <template v-if="!result">
        <el-input v-model="token" type="password" placeholder="自动化管理密钥" style="max-width:220px" @keyup.enter="run(load)" />
        <el-button :loading="busy" @click="run(load)">进入整理中心</el-button>
      </template>
      <template v-else>
        <el-button :loading="busy" @click="run(load)">刷新清单</el-button>
        <el-button type="primary" :disabled="busy" @click="run(scan)">扫描已完结目录</el-button>
        <el-button link @click="token='';result=undefined;settings=undefined;active=undefined">锁定</el-button>
      </template>
    </div>
    <template v-if="result && settings">
      <p v-if="result.clock.paused">连续扫描失败，已暂停。核对连接后保存设置可恢复。</p>
      <p class="hint">最近自动扫描 {{ date(result.clock.last)||'暂无' }} · 异常 {{ result.clock.errors||0 }} 部</p>
      <details>
        <summary>运行设置 · 国产剧 {{ modes[result.settings.drama] }} / 综艺 {{ modes[result.settings.variety] }} · 监测{{ result.settings.watch?'开启':'关闭' }}</summary>
        <div class="line">
          <label>国产剧 <select v-model="settings.drama"><option v-for="(v,k) in modes" :key="k" :value="k">{{v}}</option></select></label>
          <label>综艺 <select v-model="settings.variety"><option v-for="(v,k) in modes" :key="k" :value="k">{{v}}</option></select></label>
          <el-checkbox v-model="settings.watch">监测新增资源并调度全自动任务</el-checkbox>
        </div>
        <p class="hint">每 30 分钟检查目录，每天完整复查。选定 qB 后每分钟检查完成列表。文件稳定 10 分钟后可执行。回收目录长期保留，需手动清理。</p>
        <div class="line">
          <select v-model="settings.qb_id" aria-label="监测的下载器">
            <option value="">不监测 qB</option><option v-for="(name,id) in result.instances" :key="id" :value="id">{{name}}</option>
          </select>
          <el-checkbox v-model="settings.cleanup">Emby 确认后移除匹配种子，保留文件</el-checkbox>
          <el-input v-if="settings.qb_id" v-model="settings.qb_root" placeholder="qB 内对应已完结根目录的绝对路径" style="max-width:330px"/>
          <el-button :disabled="busy" @click="run(save)">保存运行设置</el-button>
        </div>
      </details>
      <div class="line">
        <select v-model="status" aria-label="筛选整理状态" @change="page=1;run(load)">
          <option value="">全部状态</option>
          <option v-for="(count,k) in result.counts" :key="k" :value="k">{{ labels[k] }} ({{ count }})</option>
        </select>
        <span class="hint">共 {{ result.total }} 条</span>
      </div>
      <article v-for="job in result.rows" :key="job.id">
        <div class="line">
          <el-tag :type="['failed','blocked','review'].includes(job.status)?'warning':job.status==='done'?'success':'info'">{{ labels[job.status] }}</el-tag>
          <b>{{job.title}}</b><span class="hint">{{job.category}} · {{modes[job.mode]}} · {{date(job.updated)}}</span>
          <el-button link type="primary" @click="active=active?.id===job.id?undefined:job">查看方案</el-button>
        </div>
        <p v-if="job.note || job.due" class="hint">{{ job.note }} {{job.due?'下次检查 '+date(job.due):''}}</p>
        <div v-if="active?.id===job.id">
          <div class="line">
            <el-button @click="dialog?.show(job.title,job.rows)">版本与集号差异</el-button>
            <el-button v-if="job.status==='ready'" type="primary" :disabled="busy" @click="run(()=>act(job,'execute'))">执行方案</el-button>
            <el-button v-if="job.status==='review' && job.mode!=='preview' && job.moves.length" :disabled="busy" @click="run(()=>act(job,'partial'))">跳过冲突，仅执行清单</el-button>
            <el-button v-if="job.journal.length && ['done','checking','blocked'].includes(job.status)" :disabled="busy" @click="run(()=>act(job,'rollback'))">回滚文件</el-button>
            <el-button v-if="(job.active && ['failed','rolled_back'].includes(job.status))||(job.status==='blocked'&&job.note.startsWith('Emby'))" :disabled="busy" @click="run(()=>act(job,'retry'))">重试</el-button>
          </div>
          <div v-for="row in job.rows" :key="row.season+row.version">S{{row.season}} · {{row.version}} · {{row.action}} · {{row.reason}}</div>
          <div class="paths">
            <p v-for="m in job.moves" :key="m.src">{{m.kind}} · {{m.src}} → {{m.dst}}</p>
          </div>
        </div>
      </article>
      <el-pagination v-if="result.total>20" small layout="prev, pager, next" :pager-count="5" v-model:current-page="page" :page-size="20" :total="result.total" @current-change="run(load)"/>
      <details class="vc-completion-entry">
        <summary>补全任务（与网盘媒体库「版本清理」共用记录，独立于自动整理开关）</summary>
        <div style="margin-top: 10px">
          <VersionCleanupRecords :admin-key="token" :compact="true" />
        </div>
      </details>
      <OrganizePreview ref="dialog"/>
    </template>
  </section>
</template>

<style scoped>
.organize-center { margin-bottom:18px; padding:12px 16px; border:1px solid var(--border-default); border-radius:12px; background:var(--bg-elevated); color:var(--text-primary); font-size:14px; overflow-wrap:anywhere }
.line { display:flex; flex-wrap:wrap; align-items:center; gap:8px 14px; padding:6px 0 }
.line>* { min-width:0; max-width:100%; margin:0 }
.hint,.paths { color:var(--text-secondary); font-size:13px }
article,details { border-top:1px solid var(--border-subtle); padding:10px 0 }
summary,select { cursor:pointer }
select { border:1px solid var(--border-default); border-radius:6px; padding:6px; color:inherit; background:var(--bg-canvas) }
.paths { max-height:240px; overflow:auto }
p { margin:6px 0 }
:deep(.el-checkbox__label) { white-space:normal }
</style>
