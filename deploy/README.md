# 部署说明

整体结构：前端放在 Vercel；后端、nginx（HTTPS）和证书续期放在你自己的一台 Linux 服务器上，用 Docker 运行。

```text
浏览器 ──> Vercel（前端页面）──/api/*──> https://api.你的域名 ──> nginx ──> 后端容器
                                                                   └─ data/（数据库 + PDF）、backups/
```

浏览器只访问 Vercel 的域名。`/api` 的请求由 Vercel 转发给后端，所以整站登录弹窗、跨域都不会出问题。

## 一、准备服务器

1. 一台 Linux 服务器（建议悉尼区，1 核 2G 起，磁盘 20G 以上），装好 Docker 和 Docker Compose 插件。
2. 给后端准备一个子域名，例如 `api.example.com`，在 DNS 里加一条 A 记录指向服务器 IP。
3. 防火墙放行 80 和 443 端口。

## 二、放代码和数据

```bash
git clone https://github.com/Project-Wollongong/ai-resource-cycle-tracker.git
cd ai-resource-cycle-tracker
mkdir -p data backups
sudo chown -R 1000:1000 data backups   # 容器里以 uid 1000 运行，需要写这两个目录
```

把本机的 `data/tracker.db` 和 `data/evidence/` 复制到服务器的 `data/` 下面（例如用 `rsync`）。复制前先停掉本机后端，避免复制到写了一半的数据库。

## 三、填写配置

`backend/.env`（从 `backend/.env.example` 复制）上线前至少要填：

| 变量 | 填什么 |
|---|---|
| `SITE_PASSWORD` | 整站登录密码，必须填，否则谁都能打开 |
| `ADMIN_API_TOKEN` | 设置页管理操作用的 token，和登录密码不要一样 |
| `CORS_ORIGINS` | 前端正式网址，例如 `https://tracker.vercel.app` |
| `ENABLE_SCHEDULER=true` | 每天收盘后自动跑流程 |
| `ENABLE_STARTUP_REFRESH=true` | 重启后补跑一次 |
| `ENABLE_BACKUP=true` | 每天备份；`BACKUP_DIR` 由 compose 固定为 `/app/backups` |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | 日报和失败告警 |

`deploy/.env`（从 `deploy/.env.example` 复制）：填 `API_DOMAIN=api.example.com`。

## 四、第一次申请 HTTPS 证书

nginx 启动时需要证书已经存在，所以第一次先单独申请：

```bash
cd deploy
docker compose run --rm -p 80:80 --entrypoint certbot certbot \
  certonly --standalone -d api.example.com --agree-tos -m 你的邮箱 --no-eff-email
```

之后 certbot 容器会每天检查两次，快到期时自动续期。续期后执行 `docker compose exec nginx nginx -s reload` 让 nginx 读到新证书（可以放进服务器的 crontab，每周一次）。

## 五、启动

```bash
cd deploy
docker compose up -d --build
curl https://api.example.com/api/health      # 应返回 {"status":"ok",...}
```

第一次上线如果数据库是空的，再执行：

```bash
docker compose exec backend python /app/scripts/run_pipeline.py
docker compose exec backend python /app/scripts/replay_signals.py --days 400
```

## 六、前端放到 Vercel

1. 在 Vercel 新建项目，导入这个 GitHub 仓库，**Root Directory 选 `frontend`**。
2. 在 Project Settings → Environment Variables 加 `BACKEND_URL=https://api.example.com`（不带结尾斜杠、不带 `/api`）。
3. 部署。构建、输出目录和转发规则都写在 `frontend/vercel.ts` 里，不用在网页上再配。没填 `BACKEND_URL` 或者不是 https，构建会直接报错，不会部署出一个连不上后端的页面。
4. 打开 Vercel 给的网址，浏览器会弹出登录框，输入 `SITE_USERNAME` / `SITE_PASSWORD`。

## 七、日常运维

- **备份**：每天 21:00（悉尼）在 `backups/` 里生成数据库快照，PDF 增量复制。要异地再存一份，在服务器上用 `rclone config` 配好云存储，把配置放进 `deploy/rclone/`，再在 `backend/.env` 填 `BACKUP_REMOTE`。
- **从备份恢复**：停掉后端，`gunzip -c backups/db/tracker-日期.db.gz > data/tracker.db`，再启动。
- **监控**：用外部监控服务（如 UptimeRobot）每 5 分钟访问一次 `https://api.example.com/api/health`。
- **看日志**：`docker compose logs -f backend`。
- **更新代码**：`git pull && docker compose up -d --build`。
