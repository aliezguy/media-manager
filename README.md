一个简单的自动化管理工具，
emby库标签使用了硅基流动的api，模型为deepseek-ai/DeepSeek-V3，api url为https://api.siliconflow.cn
mp自动化订阅结束后自动添加个性化洗版，支持下载器 站点 质量 优先级规则配置，并可以设置多种洗版方案，对应国产剧 综艺等

## 媒体弹幕管理

「媒体与演员 → 媒体弹幕管理」页面代理 MisakaDanmaku 外部控制 API，**直接展示弹幕库原始数据**（不做本项目媒体匹配/汉化），支持：

- **弹幕库**：标题搜索过滤、详情抽屉查看「作品 → 数据源 → 分集」三级、删除分集/数据源/作品
- **搜索导入**：搜索 → 选择数据源 → 过滤分集/上移下移重排/一键重编序号 → `import/edited` 导入弹幕库，实时轮询进度

弹幕服务地址与 API 密钥在「基础配置 → 弹幕服务」配置（存 `backend/data/config.yaml`）。完整 API 文档见 `docs/danmu-api.md`。

## RSS 下载完成后通过 CD2 秒传

在「RSS 下载 → 秒传设置」点击「新增规则」。每条规则可分别填写群晖源目录（`source_root`）、定时重试目录（`scan_root`）、CD2 目标目录（`target_dir`）和 Cron，也可以编辑 `backend/data/config.yaml`。旧版单条配置自动显示为第一条规则。「完成后清理 qB」启用时，已完成的 RSS 下载按最深匹配目录归属规则，并优先由 qB 完成清单接管。

```yaml
rss_cd2_upload:
  rules:
    - id: 'default'
      name: '电视剧'
      enabled: true
      source_root: '/volume2/共享文件夹/网盘下载'
      scan_root: '/volume2/共享文件夹/待秒传'
      scan_source: false
      source_completed_only: false
      target_dir: '/115/网盘整理/网盘库待整理'
      cron_expression: '*/5 * * * *'
      nas_ssh_host: 'synology-rss'
      nas_ssh_port: null
```

`nas_ssh_host` 接受 OpenSSH 主机别名或 `用户名@主机`。端口为空时使用 SSH 配置。容器需要能使用已授权的密钥或 SSH agent、可信的 `known_hosts`，以及可选的 SSH 配置文件。群晖上的 SSH 账户需要能运行 `python3`（兼容 DSM 自带 Python 3.8），并有读取、移动和删除下载文件的权限。

### 源目录实时监听与完成目录声明

- **实时监控（`scan_source: true`）**：飞牛按 SSH 主机/用户/端口组合，对每台群晖只维护 **1 条长连接 SSH**，通过群晖原生 Linux `inotify` 实时监听源目录，空闲时零轮询。启动、断线重连和 `inotify` 队列溢出（`IN_Q_OVERFLOW`）时自动入队补扫；单条规则目录不可用时不影响同主机其他规则，并在恢复后自动补扫。
- **成品目录声明（`source_completed_only`，默认 `false`）**：文件系统事件本身无法证明任意外部程序已经永远结束写入。**仅对确认遵守“先写完再硬链接/原子移入成品”约定的目录（如 MoviePilot 整理目录）开启**；开启后硬链接创建和补扫发现的历史文件可进入首传。混有 qB 原始下载的目录请保持 `false`（旧规则默认 `false`），此时只有明确的原子改名入目录或经 qB 排除的写完关闭事件才触发首传，补扫发现的无完成证据文件会保留原处并在日志中汇总。所有候选文件在计算 SHA-1 前都会做两次单文件 `stat` 间隔稳定校验。
- **独立源目录与定时重试目录**：`source_root` 可单独使用（明确未命中时保留原处）。若配置了 `scan_root` 接收明确未命中文件，两个目录须互不重叠、位于群晖同一文件系统，并配置有效的北京时区重试 Cron。`scan_root` 仍按 Cron 定时重试；仅用于重试 RSS 清单的 Cron 用法同样保留。
- **手动主动扫描**：随时可在「秒传设置」点击单条规则的 **「扫描源目录」**（仅对已保存规则生效）或在「秒传记录」点击 **「主动扫描源目录」**，接口 `POST /api/rss/cd2-upload/scan-source` 会立即将扫描任务持久化入队并返回 `202`（即使当前正在上传/哈希也可入队，重复点击自动去重）。`source_completed_only: false` 的规则会保留缺少完成证据的历史文件，并在日志中汇总。

### 秒传判定、持久化队列与共享冷却

- **只尝试秒传**：沿用 CD2 的 128 KiB 前缀与 512 KiB 总校验上限（且小于文件大小），CD2 索取正文时立刻取消上传，绝不回退为普通全量上传。仅当取消 RPC 明确成功才判定为明确未命中并移入重试目录（保留相对路径、防覆盖）；取消失败或通道中断时任务转入 `verify_pending` 核对，绝不盲删或误移。
- **确认后直接删除**：收到匹配本次 `upload_id` 的 CD2 `Finish` 并持久化回执后，直接通过身份核验与固定 `delete_token` 删除群晖源路径，不走回收站、不补查网盘目录。应用中断重启后自动按阶段恢复（已确认完成仅补删、待移动仅补移、结果不明进入云端精确文件名+大小+SHA-1 核对）。
- **持久化队列与共享冷却**：队列存储在 `rss_cd2_source_jobs`，账号级限流冷却存储在 `rss_cd2_cooldowns`（按 CD2 连接与账号稳定标识，不含密码和令牌）。遇到 405/429/770004 限流时进入共享冷却，冷却到期自动恢复，重启不丢任务。
- **群晖固定命令部署**：`backend/services/rss_cd2_nas_files.py` 提供 `serve(allowed_root=...)` 入口。更新群晖 worker 时，在 SSH 授权密钥的固定命令中加入 `--allowed-root`，并由群晖管理员填写实际共享根目录。SSH 会话缺少此参数时 worker 会拒绝启动。客户端请求无法覆盖允许的目录。先核对新版 worker 与固定命令，再切换飞牛应用。

在「RSS 下载 → 秒传记录」可查看实时监听连接状态（已连接 / 重连中 / 部分规则失败）、队列活跃任务数、冷却状态及每次尝试的日志记录（支持按 `成功 / 未命中 / 等待重试 / 失败` 筛选）。

## 部署到飞牛 fnOS

在飞牛 Docker 中从本仓库的 `Dockerfile` 构建。前端和后端由同一容器提供，容器端口是 `8000`。可以在仓库根目录用下面的 Compose 配置，宿主机端口示例为 `18000`。

```yaml
services:
  media-manager:
    build: .
    restart: unless-stopped
    ports:
      - '18000:8000'
    volumes:
      - ./data:/app/backend/data
```

启动后通过 `http://飞牛地址:18000` 访问。迁移时把应用配置和 SQLite 数据复制到持久化的 `data` 目录。若使用 MySQL，配置容器能访问的数据库地址。RSS 投递需要容器能访问 qB 和 MoviePilot。媒体继续放在群晖时，秒传规则继续使用群晖 SSH 主机和路径，并将授权的 SSH 凭据与可信的 `known_hosts` 挂载到容器。启用飞牛上的自动任务前，先停用旧实例的自动任务，避免两个实例同时操作同一批文件。
