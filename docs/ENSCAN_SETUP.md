# ENScan_GO MCP 接入指南

ENScan_GO 是国内企业信息聚合工具，支持天眼查/快查/风鸟等多数据源。

## 1. 安装 ENScan_GO

```bash
# 方式一：Go 编译安装
go install github.com/wgpsec/ENScan_GO@latest

# 方式二：下载预编译二进制
# https://github.com/wgpsec/ENScan_GO/releases
```

## 2. 配置数据源 Cookie

ENScan 需要配置各平台的登录 Cookie 才能获取企业数据。

创建配置文件 `~/.enscan/config.yaml`：

```yaml
# 天眼查 Cookie (必须登录后获取)
tianyancha:
  cookie: "your_tianyancha_cookie_here"

# 快查 Cookie
qcc:
  cookie: "your_qcc_cookie_here"

# 风鸟 Cookie  
fengniao:
  cookie: "your_fengniao_cookie_here"
```

### 获取 Cookie 方法

1. 浏览器登录 https://www.tianyancha.com/
2. F12 → Network → 随便点一个请求 → Headers → Cookie
3. 复制完整 Cookie 值到配置文件

## 3. 启动 MCP Server

ENScan_GO 内置 MCP Server 模式：

```bash
# 启动 MCP HTTP Server (默认端口 8810)
enscan mcp --port 8810

# 或指定配置文件
enscan mcp --port 8810 --config ~/.enscan/config.yaml
```

## 4. 配置后端环境变量

在 `backend/.env` 添加：

```env
# 启用 ENScan MCP
MCP_ENSCAN_ENABLED=1
MCP_ENSCAN_URL=http://127.0.0.1:8810/mcp
```

## 5. 重启后端

```bash
cd backend
python -m uvicorn app.main:app --reload --port 8091
```

## 6. 验证工具可用

启动后在终端会看到：

```
[mcp] discovered 8 tools from ENScan 企业信息 — ['search_company', 'get_company_info', 'get_shareholders', 'get_subsidiaries', 'get_icp', 'get_trademarks', 'get_patents', 'get_legal_cases']
[mcp] bridge ready: 10 MCP tools available
```

## ENScan 可用工具

| 工具名 | 功能 | 示例参数 |
|--------|------|----------|
| `enscan_search_company` | 搜索企业 | `{"keyword": "腾讯"}` |
| `enscan_get_company_info` | 工商基本信息 | `{"company": "腾讯科技"}` |
| `enscan_get_shareholders` | 股东信息 | `{"company": "腾讯科技"}` |
| `enscan_get_subsidiaries` | 子公司/对外投资 | `{"company": "腾讯科技", "depth": 2}` |
| `enscan_get_icp` | ICP 备案信息 | `{"company": "腾讯科技"}` |
| `enscan_get_trademarks` | 商标信息 | `{"company": "腾讯科技"}` |
| `enscan_get_patents` | 专利信息 | `{"company": "腾讯科技"}` |
| `enscan_get_legal_cases` | 司法案件 | `{"company": "腾讯科技"}` |

## 企业调查自动调用

当用户选择"企业调查"模板并开启联网工具时，模型会自动优先调用 `enscan_*` 工具获取结构化企业数据，相比 `web_search` 更精准。

---

*配置完成后，企业调查报告的数据准确性将显著提升。*
