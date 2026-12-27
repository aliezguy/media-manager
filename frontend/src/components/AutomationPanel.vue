<script setup lang="ts">
import {computed, reactive, ref, watch} from 'vue'
import {ElMessage, ElMessageBox} from 'element-plus'
import axios from 'axios'
import draggable from 'vuedraggable'

const props = withDefaults(defineProps<{view?: string}>(), {view:'telegram'})
const key = ref('')
const view = ref(props.view)
const cfg = ref<any>()
const sources = ref<any>({})
const list = ref<any>({rows:[],total:0})
const form = reactive({series:'',season:'',missing:true,path:''})
const filter = ref<Record<string, any>>({page:1})
const events: Record<string,string> = {
  organize_error:'整理异常 / 待确认',organize_daily:'整理日报',
  rss_ok:'RSS 已投递',rss_error:'RSS 异常 / 待核实',cd2_ok:'CD2 已确认',cd2_move:'已移入重试',
  cd2_error:'CD2 异常',monitor:'群晖监控断开 / 恢复',danmu_ok:'弹幕成功',danmu_error:'弹幕异常 / 待确认'
}
const labels: Record<string,string> = {
  queued:'排队中',pending:'等待发送',sent:'已发送',failed:'失败',cancelled:'已取消',success:'已核实',
  checking:'对账中',missing:'等待重试',review:'待确认',ignored:'已忽略',paused:'暂停',export_failed:'导出失败',
  preparing:'生成预览',ready:'待执行',running:'执行中',done:'结束',existing:'已有弹幕',matched:'可匹配',
  skipped:'已跳过',applied:'已加入'
}
const times = {delay:'首次延迟（分钟）',retry:'重试间隔（分钟）',limit:'最大尝试次数',refresh_hours:'刷新间隔（小时）',refresh_days:'刷新天数'}
const tg = computed(()=>cfg.value.telegram)
const auto = computed(()=>cfg.value.variety)
const mode = computed(()=>view.value==='auto'?'scan':view.value)
const date = (s:string)=>s?.replace('T',' ').slice(0,19) || '—'
const error = ref('')
async function run(fn:()=>Promise<void>) {
  error.value=''
  try { await fn() } catch(e:any) {
    if (['cancel','close'].includes(e)) return
    const msg=e.response?.data?.detail
    error.value=typeof msg==='string'?msg:'操作失败，请检查输入格式及服务连接'
    ElMessage.error(error.value)
  }
}
async function api(path:string,method='GET',data?:any,params?:any) {
  return (await axios({url:'/api/automation'+path,headers:{'X-Automation-Key':key.value},method,data,params})).data
}
async function load() {
  const params=Object.fromEntries(Object.entries(filter.value).filter(([,v])=>v!==''))
  list.value=await api('/list','GET',null,{view:mode.value,...params})
}
async function options(){
  sources.value=await api('/sources')
  const enabled=sources.value.providers
  if(enabled) auto.value.providers=[...new Set([...auto.value.providers.filter((p:string)=>enabled.includes(p)),...enabled])]
}
async function unlock(){
  cfg.value=await api('')
  await load()
  if(view.value==='auto') await options()
}
function change(name:string,params={}){
  view.value=name
  filter.value={page:1,...params}
  list.value={rows:[],total:0}
  if(cfg.value) run(async()=>{await load(); if(name==='auto') await options()})
}
watch(()=>props.view,v=>change(v))
async function save(name:string){
  await api('/'+name,'PUT',cfg.value[name])
  cfg.value=await api('')
  ElMessage.success('已保存')
  await load()
}
async function job(row:any,action:string,index=-1){
  if(action==='start') await ElMessageBox.confirm('将按当前规则复核并处理 '+row.count+' 集，是否继续？','批量补全')
  await api('/job/'+row.id,'POST',{action,index})
  await load()
}
async function bind(row:any){
  await ElMessageBox.confirm(row.show+' 第 '+row.season+' 季，共 '+row.total+' 集。'+
    (row.binding.paused?'暂停本季。':'重新核对本季，保留人工单集选择和已有文件。'),'确认影响范围')
  const {method,...body}=row.binding
  if(body.mediaId!=null) body.mediaId=String(body.mediaId)
  await api('/season/'+row.season_key,'PUT',body,{expected:row.total})
  await load()
}
async function preview(){
  await api('/preview','POST',null,{series:form.series,season:form.season||undefined,missing:form.missing})
  await load()
}
async function mapping(){
  const paths=await api('/mapping','POST',auto.value,{path:form.path})
  await ElMessageBox.alert(paths.join(' · ') || '请先选择导出格式','路径预览')
}
</script>

<template>
<section class="automation">
  <form v-if="!cfg" @submit.prevent="run(unlock)" class="box">
    <h3>{{view==='telegram'?'Telegram 通知':'综艺弹幕自动化'}}</h3>
    <p>输入容器的 AUTOMATION_ADMIN_KEY 管理密钥，仅在当前页面使用。</p>
    <div class="line"><input v-model="key" type="password" placeholder="管理密钥" autocomplete="off">
      <button class="primary">进入管理</button></div>
  </form>
  <p v-if="error" role="alert">{{error}}</p>
  <template v-if="cfg">
    <div v-if="props.view!==view" class="line"><button @click="change(props.view)">← 返回</button></div>
    <template v-if="view==='telegram'">
      <div class="box">
        <div class="line"><h3>Telegram 通知</h3><el-switch v-model="tg.enabled"/>
          <small>机器人 {{cfg.token?'已配置':'未配置'}} · 仅出站</small></div>
        <div class="grid">
          <label>Chat ID<input v-model.trim="tg.chat" placeholder="支持负数群组 ID"></label>
          <label>出站代理 {{cfg.proxy_override?'（环境变量优先）':''}}<input v-model.trim="tg.proxy" placeholder="http://host:port，不含凭据"></label>
        </div>
        <div class="grid"><label v-for="(label,k) in events" :key="k"><input type="checkbox" v-model="tg.events[k]"> {{label}}</label></div>
        <h4>静音的 CD2 规则</h4>
        <div class="line"><label v-for="(name,id) in cfg.rules" :key="id"><input type="checkbox" v-model="tg.muted" :value="id"> {{name}}</label></div>
        <div class="line"><button class="primary" @click="run(()=>save('telegram'))">保存通知设置</button>
          <button @click="run(async()=>{await api('/test','POST');await load()})">向已保存目标发送测试</button></div>
      </div>
      <h3>发送历史</h3>
    </template>
    <template v-if="view==='auto'">
      <div class="box">
        <div class="line"><h3>综艺自动追更</h3><el-switch v-model="auto.enabled"/>
          <button @click="change('telegram')">通知设置</button><button @click="run(options)">重新读取来源</button></div>
        <p>按季追加 {{cfg.append?'已声明验证':'未验证，将待确认'}} · 刷新 {{cfg.refresh?'已声明安全':'未验证，将跳过'}}</p>
        <label>Emby 监控库（空选不处理）</label>
        <el-select v-model="auto.libraries" multiple placeholder="选择综艺媒体库">
          <el-option v-for="(name,id) in sources.libraries" :key="id" :label="String(name)" :value="String(id)"/>
        </el-select>
        <small v-if="sources.libraries===null">读取 Emby 失败</small>
        <div class="line"><label><input type="checkbox" v-model="auto.auto_bind"> 自动绑定唯一匹配</label>
          <small>来源优先级 · 拖动排序</small></div>
        <draggable v-model="auto.providers" :item-key="(v:string)=>v" class="line" :delay="150" :delay-on-touch-only="true">
          <template #item="{element}"><button class="drag">⠿ {{element}}</button></template>
        </draggable>
        <small v-if="sources.providers===null">未能读取启用平台</small>
        <label>排除词（英文逗号分隔）<input v-model="auto.exclude"></label>
        <h4>北京时间计划</h4>
        <div class="grid"><label v-for="(name,k) in times" :key="k">{{name}}<input type="number" v-model.number="auto[k]"></label>
          <label>新集 Cron<input v-model="auto.missing">下次 {{date(cfg.schedule.missing)}}</label>
          <label><input type="checkbox" v-model="auto.history"> 历史缺失自动补全 Cron<input v-model="auto.history_cron">
            下次 {{auto.history?date(cfg.schedule.history_cron):'未启用'}}</label></div>
        <div class="line"><h4>额外导出</h4><label><input type="checkbox" v-model="auto.xml"> XML</label>
          <label><input type="checkbox" v-model="auto.ass"> ASS</label><small>允许根目录 {{cfg.root||'未设置'}}</small></div>
        <div class="grid"><label>Emby 路径前缀<input v-model="auto.prefix"></label>
          <label>容器目标目录<input v-model="auto.directory"></label>
          <label>示例本地视频或 STRM 路径<input v-model="form.path"></label></div>
        <div class="line"><button @click="run(mapping)">预览路径</button><button class="primary" @click="run(()=>save('variety'))">保存自动追更</button></div>
      </div>
      <div class="box">
        <h3>历史补全</h3>
        <div class="line"><input v-model="form.series" placeholder="Emby 剧 ID，空为全部"><input v-model="form.season" type="number" placeholder="季号，可选">
          <label><input type="checkbox" v-model="form.missing"> 仅缺失</label><button @click="run(preview)">生成匹配预览</button></div>
        <small>按已保存设置执行。预览完成后查看候选，再确认执行。</small>
      </div>
    </template>
    <div class="line filters">
      <template v-if="['group','episode','preview'].includes(view)">
        <input v-model="filter.show" placeholder="节目名称"><input v-model="filter.season" type="number" placeholder="季">
        <input v-if="view!=='group'" v-model="filter.number" type="number" placeholder="集">
      </template>
      <select v-if="view==='telegram'" v-model="filter.event"><option value="">全部事件</option><option v-for="(label,k) in {...events,test:'测试'}" :key="k" :value="k">{{label}}</option></select>
      <template v-if="view!=='group'">
        <select v-model="filter.status"><option value="">全部状态</option><option v-for="(label,k) in labels" :key="k" :value="k">{{label}}</option></select>
        <input v-model="filter.start" type="datetime-local" aria-label="起始时间"><input v-model="filter.end" type="datetime-local" aria-label="结束时间">
      </template>
      <button @click="filter.page=1;run(load)">查询 / 刷新</button>
    </div>
    <details class="box" v-for="row in list.rows" :key="row.id||row.season_key">
      <summary>
        <strong v-if="view==='group'">{{row.show}} · S{{row.season}}　入库 {{row.total}} / 匹配 {{row.matched}} / 缺失 {{row.total-row.matched-row.review}} / 待确认 {{row.review}}</strong>
        <template v-else>
          <strong>{{labels[row.status]||row.status}} · </strong>
          <span v-if="view==='telegram'">{{events[row.event]||'测试'}} {{cfg.rules[row.rule]}} {{row.message}}</span>
          <span v-else-if="view==='auto'">{{row.trigger}} · {{row.count}} 集</span>
          <span v-else>{{row.show||row.item}} · S{{row.season}}E{{row.number}} {{row.data.meta?.title}}</span>
          <small>　{{date(row.created)}}　{{row.reason||row.error}}</small>
        </template>
      </summary>
      <div v-if="view==='group'" class="box">
        <div class="line"><button @click="change('episode',{season_key:row.season_key})">逐集对照</button>
          {{row.binding.method}}<label><input type="checkbox" v-model="row.binding.paused"> 暂停整季</label></div>
        <div class="grid"><label>平台<input v-model="row.binding.provider"></label><label>平台节目 ID<input v-model="row.binding.mediaId"></label>
          <label>库内作品 ID（可选）<input v-model.number="row.binding.animeId" type="number" @change="row.binding.animeId ||= null"></label>
          <label>本季过滤词<input v-model="row.binding.exclude" placeholder="默认沿用全局"></label></div>
        <button @click="run(()=>bind(row))">预览并保存整季</button>
      </div>
      <template v-else>
        <p>{{view==='telegram'?'发送尝试':'异常累计'}} {{row.attempts}} 次 · 下次 {{date(row.due)}} · #{{row.id}}</p>
        <button v-if="view==='telegram' && row.status==='failed'" @click="run(async()=>{await api('/retry/'+row.id,'POST');await load()})">重试通知</button>
        <div v-if="view==='auto'" class="line">
          <button @click="change('preview',{batch:row.identity})">查看匹配</button>
          <button v-if="row.status==='failed'" @click="run(()=>job(row,'retry'))">重试扫描</button>
          <button v-else-if="row.status==='ready'" @click="run(()=>job(row,'start'))">执行补全</button>
          <button v-if="row.status==='cancelled'" @click="run(()=>job(row,'resume'))">续跑</button>
          <button v-else-if="row.status!=='done'" @click="run(()=>job(row,'cancel'))">取消</button>
        </div>
        <template v-if="['episode','preview'].includes(view)">
          <p>Emby {{row.item}} · {{row.data.meta?.air}} · {{row.data.meta?.seconds}} 秒 · {{row.trigger}} · 外部任务 {{row.data.task||'—'}} · 进度 {{row.data.progress??'—'}}%</p>
          <p v-if="row.data.meta">剧 ID {{row.data.meta.series}} · TMDB {{row.data.meta.tmdb||'—'}} · 版本
            <span v-for="v in row.data.meta.versions" :key="v.id">{{v.id}}（{{v.seconds}} 秒） </span></p>
          <p v-if="row.data.reconciled">对账发现 {{row.data.reconciled.count}} 条，仍需核实外部任务</p>
          <p v-if="row.data.result">{{row.data.result.provider}} · {{row.data.result.title}} · {{row.data.result.count}} 条</p>
          <p>导出 {{row.data.exports||'—'}} · 通知 {{labels[row.notification]||'—'}}</p>
          <div v-if="view==='episode'" class="line"><button @click="run(()=>job(row,'retry'))">重试 / 对账</button>
            <button @click="run(()=>job(row,'rematch'))">重新匹配</button><button @click="run(()=>job(row,'ignore'))">忽略</button></div>
          <p v-for="(c,i) in row.data.candidates" :key="String(i)">
            {{c.provider}} · {{c.work}} ({{c.mediaId}}) · {{c.title}} {{c.episodeId}} {{c.dates?.join(" ")}} {{c.duration?c.duration+" 秒":""}} {{c.reason}}
            <button v-if="view==='episode' && c.episodeId" @click="run(()=>job(row,'select',Number(i)))">选此视频并复核</button>
          </p>
        </template>
      </template>
    </details>
    <div class="line"><small>共 {{list.total}} 条 · 第 {{filter.page}} 页</small>
      <button :disabled="filter.page<=1" @click="filter.page--;run(load)">上一页</button>
      <button :disabled="filter.page*30>=list.total" @click="filter.page++;run(load)">下一页</button></div>
  </template>
</section>
</template>

<style scoped>
.automation,.box{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;min-width:0;overflow-wrap:anywhere;color:var(--text-primary);font-size:14px}
.box{padding:16px;border:1px solid var(--border-default);border-radius:12px;background:var(--bg-surface)}
details.box{display:block}
summary,button{cursor:pointer}
.line{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr))}
small,p{color:var(--text-secondary);line-height:1.7}
p,details[open] summary{margin:10px 0}
button,input:not([type=checkbox]),select{color:inherit;background:var(--bg-subtle);padding:9px 12px;border:1px solid var(--border-default);border-radius:8px;min-width:0;max-width:100%;box-sizing:border-box}
label input:not([type=checkbox]){display:block;width:100%;margin-top:6px}
button.primary{color:white;background:#3065c9}
button:hover{border-color:#598bea}
button:disabled{opacity:.45}
.drag{cursor:grab}
.filters input{flex:1 1 130px}
@media(max-width:600px){.box{padding:12px}.line>input:not([type=checkbox]){width:100%}button{min-height:40px}}
</style>
