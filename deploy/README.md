# 反反爬基础设施部署 (R6, 2026-04-28)

一键部署 3 个本地服务，覆盖反反爬 + ICP 备案两个层面。

## 包含的服务

| 服务 | 端口 | 用途 |
|------|------|------|
| **proxy-pool** (jhao104) | 5010 | 免费代理 IP 池，反爬触发时自动换 IP |
| **searxng** (自托管) | 8888 | 元搜索引擎，替代公共 SearxNG 实例（限速不可控）|
| **ymicp** (HG-ha/ICP_Query) | 16181 | ICP 备案查询，自动过工信部滑块 |

外加 2 个 Redis (proxy-pool + searxng 各自的存储)。

## 启动

```bash
# 在项目根目录
docker-compose -f deploy/docker-compose.scrape-stack.yml up -d

# 查看运行状态
docker-compose -f deploy/docker-compose.scrape-stack.yml ps

# 看日志（任一服务）
docker logs -f proxy-pool
docker logs -f searxng
docker logs -f ymicp
```

## 验证服务

```bash
# Proxy pool（首次启动后等 1-2 分钟让它先抓+验证一批代理）
curl http://127.0.0.1:5010/get/?type=https
# 期望: {"check_count":N,"fail_count":0,"https":true,"proxy":"1.2.3.4:8080","region":"...","source":"...","type":"https"}

# SearXNG（先编辑配置启用 JSON 输出 — 见下文）
curl 'http://127.0.0.1:8888/search?q=test&format=json'

# ICP_Query
curl 'http://127.0.0.1:16181/query/web?search=baidu.com'
```

## SearXNG JSON API 启用（首次部署需要做一次）

```bash
# 编辑容器内的 settings.yml
docker exec -it searxng vi /etc/searxng/settings.yml

# 在 server: 段下加入 'json'：
# search:
#   formats:
#     - html
#     - json   # ← 加这一行

# 重启使生效
docker restart searxng
```

## 接入到我们的 backend

部署完成后，编辑 `backend/.env` 加上：

```bash
# Proxy pool（反爬触发时自动重试）
PROXY_POOL_URL=http://127.0.0.1:5010

# 用自托管 SearXNG 替代默认的 4 个公共实例
SEARXNG_INSTANCES=http://127.0.0.1:8888

# (可选) Tavily/Serper 等付费 SERP API
# TAVILY_API_KEY=tvly-...
# SERPER_API_KEY=...
```

然后编辑 `tools/enscan/config.yaml`：

```yaml
app:
  miit_api: 'http://127.0.0.1:16181'   # ← 填这里
```

重启 backend 和 enscan-api：

```bash
# Backend
pm2 restart km-chat-backend     # 生产环境
# 或本地开发: 重启 python run.py

# ENScan
pm2 restart enscan-api          # 生产环境
# 或本地: 杀掉 enscan.exe 进程, 重新运行 enscan.exe --api
```

## 资源占用

| 服务 | RAM | 磁盘 |
|------|-----|------|
| proxy-redis | ~10 MB | < 100 MB |
| proxy-pool | ~80 MB | 可忽略 |
| searxng-redis | ~10 MB | < 100 MB |
| searxng | ~80 MB | 可忽略 |
| ymicp | ~150 MB | < 500 MB（含验证码 ML 模型）|

总计：**~330 MB RAM**，能在 1G VPS 上稳跑。

## 故障排查

### proxy-pool 拿不到代理（返 `{"code": 0, "src": null}`）

刚启动还没抓到。等 2-3 分钟再试，或看日志：
```bash
docker logs proxy-pool | tail -100
```

如果一直没结果，免费代理网站可能被屏蔽，试改用商业代理（参 `proxy_pool` README）。

### SearXNG 返 HTML 不返 JSON

`formats:` 没改对。重新编辑 `/etc/searxng/settings.yml` 在 `search:` 下加 `formats: [html, json]`。

### ymicp 偶尔超时

工信部官方接口本身有概率慢响应。我们 enscan 默认 timeout 90s 应该够用。

## 关停

```bash
docker-compose -f deploy/docker-compose.scrape-stack.yml down

# 同时清数据卷（彻底清空 Redis 缓存）
docker-compose -f deploy/docker-compose.scrape-stack.yml down -v
```
