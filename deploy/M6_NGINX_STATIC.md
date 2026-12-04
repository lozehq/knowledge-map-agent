# M6 — Nginx 静态文件加速

> 2026-05-09 — 让 nginx 直接 serve `/dist/*` 和 `/static/*`, 把 JS/CSS/字体
> 请求从 FastAPI ASGI 路径上摘掉. **零代码改动**, 仅 nginx 配置 + 部署步骤.

## 为什么做

### 现状 (M6 前)

```
浏览器 GET /dist/assets/index-abc123.js
        │
        ▼
   nginx :80 (或 :443)
        │
        ▼  proxy_pass http://127.0.0.1:8001
   FastAPI / uvicorn worker
        │
        ▼  StaticFiles middleware
   open() + read() + Cache-Control header
        │
        ▼
   响应 (经 ASGI 序列化)
```

每个静态资源请求都要:
1. 占用一个 uvicorn worker 协程 (限额内, 抢走 API 请求的并发槽)
2. 走完整 ASGI 栈 (中间件链 7-8 层 — security headers / CORS / cache headers / SlowAPI / OTel / ...)
3. Python 把文件 chunk 化推到 Starlette response, 远不如 nginx sendfile() 高效

bundle 体积现在大约 ~2 MB (gzip 后 ~600 KB). 一个用户冷启动下载 30+ 个文件,
全部走 FastAPI 等于让 worker 干 30+ 次 "本来 nginx 一指头就能搞定" 的事.

### 目标 (M6 后)

```
浏览器 GET /dist/assets/index-abc123.js
        │
        ▼
   nginx :80
        │
        ▼  location ^~ /dist/  →  alias /opt/.../frontend/dist/
   sendfile() 直接吐  + Cache-Control: public, immutable, 1y
        │
        ▼
   响应 (零 Python 介入)


浏览器 GET /api/chat/sessions
        │
        ▼
   nginx :80
        │
        ▼  location /  →  proxy_pass http://127.0.0.1:8001
   FastAPI  (worker 现在专心干 API)
```

预期收益:
- **单 worker QPS 翻倍** (去掉静态请求的占用)
- **静态资源 TTFB < 5ms** (本地磁盘 cache, 无 Python 开销)
- **gzip 由 nginx 处理** (比 Starlette 的 GZip middleware 更高效)
- **HTTP/2 multiplexing** 由 nginx 直接支持 (FastAPI/uvicorn 默认不开 HTTP/2)

### 为什么 main.py 的 StaticFiles 挂载不删?

留作 dev fallback. 本地 `.venv/Scripts/python.exe -m uvicorn app.main:app` 跑起来
没 nginx, 用户访问 `http://localhost:8001/dist/` 仍能看到前端. 删了的话, 每次
本地调试都得 docker run nginx, 太重.

生产 nginx 的 `location ^~ /dist/` 会 **优先匹配**, FastAPI 的 mount 永远不会被
触发 (nginx 不会 proxy 到 backend). 所以保留 mount 没有性能代价, 但能挽救
"忘了配 nginx 直接 uvicorn 跑" 的日子.

## 部署步骤

### 0. 备份当前 nginx 配置

```bash
ssh root@YOUR_SERVER_IP
cp /etc/nginx/sites-enabled/default /etc/nginx/sites-enabled/default.bak.$(date +%Y%m%d)
# 或者 nginx -T > ~/nginx.conf.full.bak.$(date +%Y%m%d) 全量备份
```

### 1. 拷贝示例配置

```bash
# 在仓库 root
scp deploy/nginx.conf.example root@YOUR_SERVER_IP:/etc/nginx/sites-available/km-chat
```

### 2. 调整路径 (如部署目录不同)

示例文件假设部署在 `/opt/knowledge-map-agent/`. 如果实际部署目录不同, 改这三处 `alias`:

```
alias /opt/knowledge-map-agent/frontend/dist/;       # 出现 3 次 (含嵌套 location)
alias /opt/knowledge-map-agent/backend/static/;
```

### 3. 启用 + 测试 + reload

```bash
ssh root@YOUR_SERVER_IP

# 启用 (sites-enabled 是 sites-available 的 symlink)
ln -sf /etc/nginx/sites-available/km-chat /etc/nginx/sites-enabled/km-chat

# 语法 check (绝不省略, 配错直接 nginx 起不来)
nginx -t

# reload (零 downtime, 旧 worker 处理完现有请求才退)
nginx -s reload
```

### 4. 验证

```bash
# (1) 静态文件应该 < 10ms 返回 + 带 immutable header
curl -sI http://YOUR_SERVER_IP/dist/assets/index-abc123.js | head -10
# 期望:
#   HTTP/1.1 200 OK
#   Cache-Control: public, max-age=31536000, immutable
#   Content-Type: application/javascript
#   X-Content-Type-Options: nosniff
#   (没有 X-Process-Time 或类似 FastAPI 的 header)

# (2) /static/fonts 应该带 ACAO:* (iframe srcdoc 字体加载必备)
curl -sI http://YOUR_SERVER_IP/static/fonts/SomeFont-400.woff2 | grep -i access-control
# 期望: Access-Control-Allow-Origin: *

# (3) API 仍正常反代
curl -sI http://YOUR_SERVER_IP/api/auth/me
# 期望: 401 (未登录) 或 200 (带 token), 不是 nginx 404

# (4) SSE 不被 buffer (新 chat 创建一个 stream 看是不是逐 token 出来)
curl -N -H "Authorization: Bearer $TOKEN" http://YOUR_SERVER_IP/api/chat/...

# (5) FastAPI 日志里不应再看到 /dist/ 或 /static/ 请求
ssh root@YOUR_SERVER_IP "tail -100 /root/.pm2/logs/km-chat-backend-out.log | grep -E '/dist|/static'"
# 期望: 空 (nginx 拦下了, 不到 FastAPI)
```

### 5. 监控 24h

观察 PM2 上 km-chat-backend 的 CPU + memory:
```bash
pm2 monit
```
应该看到 worker CPU 用量下降 (估计 20-40%, 取决于静态请求占比).

## 回滚

如果新 nginx 配置出问题:

```bash
# 单 location 回滚 — 注释掉 ^~ /dist/ 和 ^~ /static/ block, reload
# nginx 走默认 location /, 全部反代到 FastAPI, 行为回到 M6 前

# 全量回滚 — 还原备份
cp /etc/nginx/sites-enabled/default.bak.YYYYMMDD /etc/nginx/sites-enabled/default
rm /etc/nginx/sites-enabled/km-chat
nginx -t && nginx -s reload
```

代码层面无需回滚 — 没改 main.py, FastAPI 的 StaticFiles 挂载一直在.

## 已知限制 / 后续

1. **nginx 配置里的安全 header 是 main.py 的复制品**. 如果未来新增/改了
   security_headers middleware, 记得同步到 nginx 配置. 长期看应该把这些 header
   抽到独立 `headers.conf` 用 `include` 复用.

2. **CSP (M7) 没在这里配**. 等 M7 决议后单独加 `Content-Security-Policy` header
   到 nginx 全局.

3. **HTTP/2 + TLS 还没启**. 当前是 :80. 上 https 时取消注释 `listen 443 ssl http2`
   + 配 ssl_certificate. M6 不依赖 TLS, 是独立工作.

4. **gzip 在 nginx 层做了, FastAPI 不需要再 GZip middleware**. 当前 main.py 没装
   GZip middleware, 所以不冲突. 如果未来加了 (例如想压 SSE), 需要确认 nginx 不
   重复压.
