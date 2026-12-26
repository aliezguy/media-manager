一个简单的自动化管理工具，
emby库标签使用了硅基流动的api，模型为deepseek-ai/DeepSeek-V3，api url为https://api.siliconflow.cn
mp自动化订阅结束后自动添加个性化洗版，支持下载器 站点 质量 优先级规则配置，并可以设置多种洗版方案，对应国产剧 综艺等

## 媒体弹幕管理

「媒体与演员 → 媒体弹幕管理」页面代理 MisakaDanmaku 外部控制 API，**直接展示弹幕库原始数据**（不做本项目媒体匹配/汉化），支持：

- **弹幕库**：标题搜索过滤、详情抽屉查看「作品 → 数据源 → 分集」三级、删除分集/数据源/作品
- **搜索导入**：搜索 → 选择数据源 → 过滤分集/上移下移重排/一键重编序号 → `import/edited` 导入弹幕库，实时轮询进度

弹幕服务地址与 API 密钥在「基础配置 → 弹幕服务」配置（存 `backend/data/config.yaml`）。完整 API 文档见 `docs/danmu-api.md`。

## RSS 下载完成后通过 CD2 秒传

在「RSS 下载 → 秒传设置」点击「新增规则」。每条规则可分别填写群晖下载目录、定时扫描目录、CD2 目标目录和 Cron，也可以编辑 `backend/data/config.yaml`。旧版单条配置自动显示为第一条规则。「完成后清理 qB」启用时，已完成的 RSS 下载按最具体的目录匹配规则。

```yaml
rss_cd2_upload:
  rules:
    - id: 'default'
      name: '电视剧'
      enabled: true
      source_root: '/volume2/共享文件夹/网盘下载'
      scan_root: '/volume2/共享文件夹/待秒传'
      target_dir: '/115/网盘整理/网盘库待整理'
      cron_expression: '*/5 * * * *'
      nas_ssh_host: 'synology-rss'
      nas_ssh_port: null
```

`nas_ssh_host` 接受 OpenSSH 主机别名或 `用户名@主机`。端口为空时使用 SSH 配置。容器需要能使用已授权的密钥或 SSH agent、可信的 `known_hosts`，以及可选的 SSH 配置文件。群晖上的 SSH 账户需要能运行 `python3`，并有读取和删除下载文件的权限。

群晖通过 SSH 计算 SHA-1 并按请求读取校验片段。容器与群晖在同一台机器时，可以将 `nas_ssh_host` 留空并以相同绝对路径读写挂载下载目录。

每条规则按自己的北京时间 Cron 重试该规则的 RSS 文件，并递归检查 `scan_root` 中已下载完成的视频。扫描目录留空时只重试 RSS，Cron 留空时关闭定时检查。仅用于定时扫描的规则可以将 RSS 下载目录留空。同一群晖上，定时扫描会避开 RSS 下载目录，嵌套的扫描目录由更具体的规则处理。

CD2 每个文件最多读取 512 KiB 校验数据。程序收到对应上传任务的 `Finish` 状态后直接删除群晖源文件，省去上传后再查 115 目录和 SHA-1。秒传未完成、目标同名或完成状态未收到时保留原件。触发 115 访问限额或 SSH 暂时不可用时，队列暂停后重试。

在「RSS 下载 → 秒传记录」查看每次尝试的时间、源文件、目标路径、处理阶段和结果。可以按结果筛选失败、未命中和暂缓重试的记录。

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
