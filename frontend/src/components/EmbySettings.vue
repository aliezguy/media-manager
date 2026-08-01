<script setup>
import { reactive, onMounted, ref } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus'
import { Connection, Setting } from '@element-plus/icons-vue'

const API_URL = ''
const loading = ref(false)
const config = reactive({
  emby_host: '',
  emby_api_key: '',
  emby_user_id: '',
  max_actors_per_media: 50,
  enable_emby_avatar_first: false,
  cd2_media_dir: '',
  cd2_organized_dir: '',
  emby_prefix: '',
  cd2_media_prefix: '',
  // ★ AI 模型统一配置（首选用于所有 AI 功能；翻译时按 首选→次选→三选 瀑布降级）
  ai_providers: [
    { name: '首选', base_url: '', api_key: '', model_name: '' },
    { name: '次选', base_url: '', api_key: '', model_name: '' },
    { name: '三选', base_url: '', api_key: '', model_name: '' }
  ]
})

onMounted(async () => {
  try {
    const res = await axios.get(`${API_URL}/api/config`)
    Object.assign(config, res.data)
  } catch(e) {}
})

const saveConfig = async () => {
  try {
    await axios.post(`${API_URL}/api/config`, config)
    ElMessage.success('配置已保存')
  } catch(e) { ElMessage.error('保存失败') }
}

const testConnection = async () => {
  loading.value = true
  try {
    await axios.post(`${API_URL}/api/libraries`, config)
    ElMessage.success('连接成功，API Key 有效')
    await saveConfig()
  } catch (e) { ElMessage.error('连接失败: ' + e.message) }
  finally { loading.value = false }
}
</script>

<template>
  <div class="settings-container">
    <!-- ==================== Emby 连接设置 ==================== -->
    <div class="section-card">
      <div class="section-header">
        <span class="section-icon">
          <el-icon :size="18"><Connection /></el-icon>
        </span>
        <span class="section-title">Emby 连接设置</span>
      </div>

      <div class="section-body">
        <el-form label-position="top" size="large">
          <el-row :gutter="40">
            <el-col :xs="24" :sm="12">
              <el-form-item label="Emby 服务器地址 (URL)">
                <el-input
                  v-model="config.emby_host"
                  placeholder="http://192.168.1.5:8096"
                />
                <div class="tip">内网 IP 或域名，包含端口号</div>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="12">
              <el-form-item label="外网访问 URL (可选)">
                <el-input disabled placeholder="暂未启用" />
                <div class="tip">用于远程封面图加载等功能</div>
              </el-form-item>
            </el-col>
          </el-row>

          <el-row :gutter="40">
            <el-col :xs="24" :sm="12">
              <el-form-item label="Emby API Key">
                <el-input
                  v-model="config.emby_api_key"
                  type="password"
                  show-password
                />
                <div class="tip">在 Emby 后台 → 高级 → API 密钥 中生成</div>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="12">
              <el-form-item label="Emby 用户 ID">
                <el-input v-model="config.emby_user_id" />
                <div class="tip">打开用户详情页，浏览器地址栏最后的 ID</div>
              </el-form-item>
            </el-col>
          </el-row>

          <!-- Divider -->
          <div class="section-divider">
            <span class="divider-label">CD2 网盘设置</span>
          </div>

          <el-row :gutter="40">
            <el-col :xs="24" :sm="12">
              <el-form-item label="媒体库根路径（左侧）">
                <el-input
                  v-model="config.cd2_media_dir"
                  placeholder="/CLOUD_DRIVE_ID/emby库/电视剧/"
                />
                <div class="tip">CD2 文件概览左侧「媒体库（待整理）」的根路径</div>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="12">
              <el-form-item label="已完结根路径（右侧）">
                <el-input
                  v-model="config.cd2_organized_dir"
                  placeholder="/CLOUD_DRIVE_ID/网盘整理/完结整理/电视剧/"
                />
                <div class="tip">CD2 文件概览右侧「已完结（已整理）」的根路径</div>
              </el-form-item>
            </el-col>
          </el-row>

          <el-row :gutter="40">
            <el-col :xs="24" :sm="12">
              <el-form-item label="Emby 路径前缀">
                <el-input
                  v-model="config.emby_prefix"
                  placeholder="/volume3/emby影院/cloud-drive/"
                />
                <div class="tip">Emby 服务器上挂载的云端存储根路径（用于 CD2 ↔ Emby 路径互转）</div>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="12">
              <el-form-item label="CD2 路径前缀">
                <el-input
                  v-model="config.cd2_media_prefix"
                  placeholder="/CLOUD_DRIVE_ID/emby库/"
                />
                <div class="tip">CD2 中挂载的媒体库根路径（与 Emby 前缀对应）</div>
              </el-form-item>
            </el-col>
          </el-row>

          <!-- Divider -->
          <div class="section-divider">
            <span class="divider-label">智能服务</span>
          </div>

          <div class="subsection-label">AI 模型配置（多级 Fallback）</div>

          <div
            v-for="(p, idx) in config.ai_providers || []"
            :key="idx"
            class="provider-card"
          >
            <div class="provider-header">
              <span class="provider-priority">{{ ['首选', '次选', '三选'][idx] || ('Provider ' + (idx + 1)) }}</span>
              <span class="provider-tag">优先级 {{ idx + 1 }}</span>
            </div>
            <el-row :gutter="24">
              <el-col :xs="24" :sm="12">
                <el-form-item label="名称（用于日志标识）">
                  <el-input v-model="p.name" placeholder="如：硅基流动 / OpenAI官方" />
                </el-form-item>
              </el-col>
              <el-col :xs="24" :sm="12">
                <el-form-item label="模型名称 (Model)">
                  <el-input v-model="p.model_name" placeholder="deepseek-ai/DeepSeek-V3" />
                </el-form-item>
              </el-col>
              <el-col :xs="24" :sm="24">
                <el-form-item label="接口地址 (Base URL)">
                  <el-input v-model="p.base_url" placeholder="https://api.siliconflow.cn/v1（留空使用 OpenAI 默认地址）" />
                </el-form-item>
              </el-col>
              <el-col :xs="24" :sm="24">
                <el-form-item label="API Key">
                  <el-input v-model="p.api_key" type="password" show-password placeholder="sk-..." />
                </el-form-item>
              </el-col>
            </el-row>
          </div>
          <div class="tip multi-model-tip">
            所有 AI 功能（翻译 / 推荐 / 推理 / 打标）统一使用<b>首选</b> Provider；翻译人名、角色名时额外按 <b>首选 → 次选 → 三选</b> 瀑布降级，当前 API 限流或报错自动切换下一个。缺少 API Key 或模型名的 Provider 会自动跳过；三项均未配置时 AI 功能将禁用。
          </div>

          <el-row :gutter="40">
            <el-col :xs="24" :sm="12">
              <el-form-item label="最大入库演员数">
                <el-input-number
                  v-model="config.max_actors_per_media"
                  :min="1"
                  :max="200"
                  :step="5"
                  controls-position="right"
                  style="width: 100%"
                />
                <div class="tip">抓取全量构建匹配字典，回写 Emby 和入库时截断到此数量</div>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="12">
              <el-form-item label="Emby 原生头像优先 (L0.5)">
                <div class="switch-row">
                  <el-switch v-model="config.enable_emby_avatar_first" />
                  <span class="switch-hint">{{ config.enable_emby_avatar_first ? '已开启 - 优先使用 Emby 头像' : '已关闭 - 走豆瓣/TMDB 获取' }}</span>
                </div>
                <div class="tip">开启后在演员画像解析时，L0.5 优先通过 Emby API 获取头像，命中则跳过豆瓣和 TMDB 外部请求。适用于 TMDB 代理不稳定 (503) 的网络环境。</div>
              </el-form-item>
            </el-col>
          </el-row>

          <!-- Actions -->
          <div class="actions">
            <button
              type="button"
              class="btn-pill btn-pill-blue"
              :disabled="loading"
              @click="testConnection"
            >
              <el-icon v-if="loading" :size="15" class="is-loading"><Connection /></el-icon>
              <el-icon v-else :size="15"><Connection /></el-icon>
              测试连接
            </button>
            <button type="button" class="btn-pill btn-pill-green" @click="saveConfig">
              <el-icon :size="15"><Setting /></el-icon>
              保存所有设置
            </button>
          </div>
        </el-form>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* ==================== Layout ==================== */
.settings-container {
  max-width: 1000px;
  margin: 0 auto;
  padding: 16px 20px;
}

/* ==================== Section Card ==================== */
.section-card {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-xl);
  overflow: hidden;
}

.section-header {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 16px 24px;
  border-bottom: 1px solid var(--border-color);
}

.section-icon {
  color: var(--accent-blue);
  display: flex;
}

.section-title {
  font-size: 17px;
  font-weight: 700;
  color: var(--text-primary);
}

.section-body {
  padding: 24px;
}

/* ==================== Tip ==================== */
.tip {
  font-size: 12px;
  color: var(--text-tertiary);
  margin-top: 5px;
  line-height: 1.5;
}

.switch-row {
  display: flex;
  align-items: center;
  gap: 12px;
  height: 40px;
}

.switch-hint {
  font-size: 13px;
  color: var(--text-secondary);
}

/* ==================== AI 多模型 Provider 卡片 ==================== */
.subsection-label {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-secondary);
  margin: 6px 0 14px;
}

.provider-card {
  background: rgba(0, 0, 0, 0.03);
  border: 1px dashed var(--border-color);
  border-radius: 10px;
  padding: 16px 16px 4px;
  margin-bottom: 14px;
}

.provider-header {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}

.provider-priority {
  font-size: 13px;
  font-weight: 700;
  color: var(--accent-blue);
  padding: 2px 12px;
  border-radius: 999px;
  border: 1px solid var(--accent-blue);
}

.provider-tag {
  font-size: 12px;
  color: var(--text-tertiary);
}

.multi-model-tip {
  margin-bottom: 22px;
  line-height: 1.6;
}

/* ==================== Divider ==================== */
.section-divider {
  display: flex;
  align-items: center;
  gap: 14px;
  margin: 28px 0 20px;
}
.section-divider::before,
.section-divider::after {
  content: '';
  flex: 1;
  height: 1px;
  background: var(--border-color);
}
.divider-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-tertiary);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

/* ==================== Actions ==================== */
.actions {
  margin-top: 32px;
  display: flex;
  justify-content: flex-end;
  gap: 12px;
}

/* Pill buttons (component-scoped) */
.btn-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 10px 22px;
  border: none;
  border-radius: var(--radius-full);
  font-size: 14px;
  font-weight: 600;
  font-family: inherit;
  cursor: pointer;
  transition: all 0.2s;
  white-space: nowrap;
}
.btn-pill:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.btn-pill-blue {
  background: var(--accent-blue);
  color: #fff;
}
.btn-pill-blue:hover:not(:disabled) {
  background: #2563eb;
  box-shadow: var(--shadow-glow-blue);
}

.btn-pill-green {
  background: var(--accent-green);
  color: #fff;
}
.btn-pill-green:hover:not(:disabled) {
  background: #059669;
  box-shadow: var(--shadow-glow-green);
}

/* ==================== Mobile ==================== */
@media screen and (max-width: 768px) {
  .settings-container {
    padding: 8px;
  }

  .section-header {
    padding: 12px 16px;
  }

  .section-body {
    padding: 16px;
  }

  .section-title {
    font-size: 15px;
  }

  .actions {
    flex-direction: column;
  }

  .btn-pill {
    justify-content: center;
    width: 100%;
    padding: 12px;
  }
}
</style>
