# 部署说明

整体结构：前端页面、后端、nginx（HTTPS）和证书续期都放在你自己的一台 Linux 服务器上，用 Docker 运行。

```text
浏览器 ──> https://你的域名 ──> nginx ──> 前端页面（打包在 nginx 镜像里）
                                └─ /api/* ──> 后端容器 ──> data/（数据库 + PDF）、backups/
```

页面和接口在同一个域名下，所以整站登录弹窗、跨域都不会出问题。

## 一、准备服务器

1. 一台 Linux 服务器（2 核 4G 起，磁盘 50G 以上），装好 Docker 和 Docker Compose 插件。
2. 在 DNS 里给主域名和 `www` 各加一条记录，指向服务器 IP。域名有邮箱的话，只改 A / www 记录，不要动 MX、TXT。
3. 防火墙放行 80 和 443 端口；22 端口只用密钥登录。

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
| `CORS_ORIGINS` | 网站正式网址，例如 `https://example.com` |
| `ENABLE_SCHEDULER=true` | 每天收盘后自动跑流程 |
| `ENABLE_STARTUP_REFRESH=true` | 重启后补跑一次 |
| `ENABLE_BACKUP=true` | 每天备份；`BACKUP_DIR` 由 compose 固定为 `/app/backups` |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | 日报和失败告警 |

`deploy/.env`（从 `deploy/.env.example` 复制）：填 `SITE_DOMAIN=example.com`（不带 https、不带 www）。

## 四、第一次申请 HTTPS 证书

nginx 启动时需要证书已经存在，所以第一次先单独申请：

```bash
cd deploy
docker compose run --rm -p 80:80 --entrypoint certbot certbot \
  certonly --standalone -d example.com -d www.example.com --agree-tos -m 你的邮箱 --no-eff-email
```

之后 certbot 容器会每天检查两次，快到期时自动续期。续期后执行 `docker compose exec nginx nginx -s reload` 让 nginx 读到新证书（可以放进服务器的 crontab，每周一次）。

## 五、启动

```bash
cd deploy
docker compose up -d --build
curl https://example.com/api/health      # 应返回 {"status":"ok",...}
```

然后在浏览器打开 `https://example.com`，弹出登录框，输入 `SITE_USERNAME` / `SITE_PASSWORD`。

第一次上线如果数据库是空的，再执行：

```bash
docker compose exec backend python /app/scripts/run_pipeline.py
docker compose exec backend python /app/scripts/replay_signals.py --days 400
```

## 六、日常运维

- **备份**：每天 21:00（悉尼）在 `backups/` 里生成数据库快照，PDF 增量复制。要异地再存一份，在服务器上用 `rclone config` 配好云存储，把配置放进 `deploy/rclone/`，再在 `backend/.env` 填 `BACKUP_REMOTE`。
- **从备份恢复**：停掉后端，`gunzip -c backups/db/tracker-日期.db.gz > data/tracker.db`，再启动。
- **监控**：用外部监控服务（如 UptimeRobot）每 5 分钟访问一次 `https://example.com/api/health`。
- **看日志**：`docker compose logs -f backend`。
- **更新代码**：`git pull && docker compose up -d --build`。
