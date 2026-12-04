# 统一管理说明

本文档说明本项目当前的统一管理入口、环境变量治理、API Key 管理、服务启动、状态检查和常见恢复流程。

## 目标

统一管理的目标是把原来分散在脚本、`.env`、PM2、Docker、临时诊断文件里的配置与操作收敛到一个可审计、可备份、不会泄露密钥的流程里。

核心原则：

- 运行时密钥只放在 `backend/.env` 或本机未提交的本地凭据文件中。
- 不在日志、命令输出、文档、提交记录里打印真实密钥。
- 修改 `backend/.env` 前自动备份。
- 只改必要配置，不用历史脚本直接覆盖有效配置。
- 服务启动、状态检查、验证尽量通过 `scripts/kmctl.py` 完成。

## 统一入口

项目统一 CLI：

```bash
python scripts/kmctl.py <command>
```

常用命令：

```bash
python scripts/kmctl.py env validate
python scripts/kmctl.py env setup core
python scripts/kmctl.py env setup search
python scripts/kmctl.py env setup enterprise
python scripts/kmctl.py env import-local --dry-run
python scripts/kmctl.py env clear-ai
python scripts/kmctl.py status
python scripts/kmctl.py doctor
python scripts/kmctl.py check all
python scripts/kmctl.py start backend
python scripts/kmctl.py start frontend
python scripts/kmctl.py start scrape
python scripts/kmctl.py start enscan
```

## 环境变量文件

### 运行时环境

主运行时环境文件：

```text
backend/.env
```

该文件不应提交到 Git。

`.gitignore` 已保护：

```text
backend/.env
backend/.env.*
.env.deploy.local
服务器目录.TXT
.local/
```

### 模板文件

模板文件：

```text
backend/.env.example
```

模板可以提交，但不能包含真实密钥。当前模板默认不启用任何 AI 上游源，需要按实际供应商填写：

```env
# API_SOURCE_0_NAME=
# API_SOURCE_0_URL=
# API_SOURCE_0_KEY=
# API_SOURCE_0_MODELS=
```

## AI API Source 管理

### 加载规则

后端通过连续的 `API_SOURCE_N_*` 加载 AI 上游源：

```env
API_SOURCE_0_NAME=
API_SOURCE_0_URL=
API_SOURCE_0_KEY=
API_SOURCE_0_MODELS=

API_SOURCE_1_NAME=
API_SOURCE_1_URL=
API_SOURCE_1_KEY=
API_SOURCE_1_MODELS=
```

规则：

- 从 `API_SOURCE_0_NAME` 开始读取。
- 必须从 0 连续编号。
- 遇到第一个空 `API_SOURCE_N_NAME` 就停止。
- 每个 source 可以设置一个 key。
- 当前不使用 `API_SOURCE_N_KEYS` 这种多 key 字段。

### 配置 AI 源

推荐使用：

```bash
python scripts/kmctl.py env setup core
```

或使用本地临时脚本读取隐藏输入后写入 `backend/.env`。

不要把 key 直接写进命令行，例如不要这样做：

```bash
python some_script.py --key sk-xxxxx
```

原因：命令可能进入 shell history、IDE 任务记录或日志。

### 清除 AI 源

清除所有运行时 AI 上游配置：

```bash
python scripts/kmctl.py env clear-ai
```

该命令只删除：

```text
API_SOURCE_N_*
```

不会删除：

```text
TAVILY_API_KEY
BOCHA_API_KEY
AIQICHA_COOKIE
QCC_COOKIE
XIAOLANBEN_ACCESS_TOKEN
ENSCAN_API_BASE
PROXY_POOL_URL
MCP_*
```

执行后聊天和生成会不可用，直到重新配置 `API_SOURCE_*` 并重启后端。

### 余额不足和自动切换

后端已有 provider failover 机制：

```env
KM_PROVIDER_FAILOVER_ENABLED=1
KM_PROVIDER_FAILOVER_MAX_ATTEMPTS=3
```

会把这些错误视作可重试：

- 429 限流
- 网络错误
- 超时
- quota 不足
- balance insufficient
- 余额不足
- 额度用尽

但自动切换需要有可用备用源。例如，当前模型在 `API_SOURCE_1_MODELS` 中也存在，且 `API_SOURCE_1_KEY` 有效，才会成为跨源候选。

## 搜索和企业工具 API 管理

搜索类配置：

```bash
python scripts/kmctl.py env setup search
```

包含：

```text
TAVILY_API_KEY
TAVILY_API_KEYS
BOCHA_API_KEY
VALYU_API_KEY
SERPER_API_KEY
SERPER_API_KEYS
TINYFISH_API_KEY
SEARXNG_INSTANCES
```

RAG / 知识库检索增强配置：

```bash
python scripts/kmctl.py env setup rag
```

包含：

```text
KM_EMBEDDING_SOURCE_IDX
KM_EMBEDDING_MODEL
JINA_API_KEY
JINA_RERANK_MODEL
KM_RAG_RERANK_ENABLED
KM_RAG_RERANK_CANDIDATES
```

企业工具配置：

```bash
python scripts/kmctl.py env setup enterprise
```

包含：

```text
AIQICHA_COOKIE
QCC_COOKIE
XIAOLANBEN_ACCESS_ID
XIAOLANBEN_ACCESS_TOKEN
ENSCAN_API_BASE
KM_ENSCAN_BIN
KM_ENSCAN_CWD
PROXY_POOL_URL
```

## 配置导入

可以从本地安全文件或历史配置中导入缺失项：

```bash
python scripts/kmctl.py env import-local --dry-run
python scripts/kmctl.py env import-local
```

默认行为：

- 只导入白名单 key。
- 不导入 SSH 密码。
- 不覆盖已有真实值。
- 跳过 placeholder。
- 写入前备份 `backend/.env`。

如果确实要覆盖已有值：

```bash
python scripts/kmctl.py env import-local --overwrite
```

## 配置验证

离线验证：

```bash
python scripts/kmctl.py env validate
```

会检查：

- 是否缺失
- 是否是 placeholder
- 是否已配置

不会打印真实密钥。

项目整体轻量检查：

```bash
python scripts/kmctl.py check all
```

包括：

- required env
- recommended env
- 关键文件
- 命令可用性
- 端口状态
- kmctl 自测

## 服务启动

### 后端

```bash
python scripts/kmctl.py start backend
```

行为：

- 如果有 PM2 且已有 `km-chat-backend`，会尝试 restart。
- 如果没有 PM2，则本地运行 `backend/run.py`。

后端读取 `.env` 是进程启动时读取，修改 `backend/.env` 后必须重启后端。

### 前端

```bash
python scripts/kmctl.py start frontend
```

等价于：

```bash
npm --prefix frontend run dev
```

默认 Vite 端口：

```text
5173
```

### Docker scrape stack

```bash
python scripts/kmctl.py start scrape
```

依赖 Docker Desktop / Docker daemon 正常运行。

包含服务：

```text
proxy_pool  5010
searxng     8888
icp_query   16181
```

如果出现：

```text
failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine
```

说明 Docker Desktop Linux daemon 未启动。

### ENScan_GO

```bash
python scripts/kmctl.py start enscan
```

查找顺序：

```text
KM_ENSCAN_BIN
tools/enscan/enscan.exe
tools/enscan/enscan
bin/enscan.exe
bin/enscan
/opt/enscan/enscan-v2.0.5-linux-amd64
/opt/enscan/enscan
```

启动命令：

```text
<enscan-binary> --api
```

默认端口：

```text
31000
```

健康检查：

```text
http://127.0.0.1:31000/status
```

## 状态检查

```bash
python scripts/kmctl.py status
```

会显示：

- `python`
- `node`
- `npm`
- `pm2`
- `docker`
- `docker-compose`
- `enscan`
- 核心端口状态

常见端口：

```text
backend      8091
vite         5173
own_mcp      8092
weixin_mcp   8809
enscan_mcp   8810
enscan_api   31000
icp_query    16181
proxy_pool   5010
searxng      8888
```

## 密钥安全规范

不要把密钥写入：

- 聊天记录
- 终端命令行
- 文档
- Git tracked 文件
- issue / commit message
- 截图
- `服务器目录.TXT`

推荐放置：

```text
backend/.env
.env.deploy.local
.local/*
```

这些路径必须保持 gitignored。

如果密钥已经出现在聊天或日志中，建议到供应商控制台轮换。

## SSH / 部署凭据

模板文件：

```text
.env.deploy.local.example
```

真实凭据文件：

```text
.env.deploy.local
```

真实凭据文件不提交。

`服务器目录.TXT` 只允许保存无密钥的路径和说明，不保存 `SSH_PASS` 明文。

## 推荐日常流程

### 新机器初始化

```bash
python scripts/kmctl.py env init
python scripts/kmctl.py env setup core
python scripts/kmctl.py env setup search
python scripts/kmctl.py env setup enterprise
python scripts/kmctl.py env validate
python scripts/kmctl.py check all
```

### 修改 AI key

```bash
python scripts/kmctl.py env setup core
python scripts/kmctl.py env validate
python scripts/kmctl.py start backend
```

如果后端已经在运行，需要重启当前后端进程。

### 清空旧 AI 源后重新配置

```bash
python scripts/kmctl.py env clear-ai
python scripts/kmctl.py env setup core
python scripts/kmctl.py env validate
python scripts/kmctl.py start backend
```

### 启动工具链

```bash
python scripts/kmctl.py start enscan
python scripts/kmctl.py start scrape
python scripts/kmctl.py status
```

## 当前已收敛的内容

已统一到 `kmctl` 的能力：

- `.env` 初始化
- 分组配置
- 本地配置导入
- API key 离线验证
- AI source 清空
- 后端启动
- 前端启动
- Docker scrape stack 启动
- ENScan_GO 启动
- 端口状态检查
- 基础 doctor/check
- kmctl 自测

## 后续建议

- 增加 `env validate --live` 到正式 CLI 子命令，统一真实小流量探测。
- 增加 AI source 多 key 池管理，例如 `env add-ai-source` 或 `env add-siliconflow-key`。
- 增加 provider 余额/配额定时健康检查。
- 把旧部署脚本中直接 `sed` 修改 `.env` 的逻辑迁移到 `kmctl`。
- 持续清理历史 provider 文档和原型残留，但不要误删归档任务和回归测试。
