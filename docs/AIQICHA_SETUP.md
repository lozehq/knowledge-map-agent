# 爱企查工具 (`aiqicha_lookup`) 配置指南

## 概览

`aiqicha_lookup` 通过百度爱企查 (`aiqicha.baidu.com`) 查询企业的工商信息（统一社会信用代码、注册资本、法定代表人、注册地址、经营范围、经营状态、成立日期、行业等）。

## 核心架构（R5）

不调爱企查搜索接口（污染数据），而是：

1. **百度搜索引擎** (`site:aiqicha.baidu.com 公司名`) → 拿正确 PID
2. **直接抓 detail 页** (`/company_detail_<pid>`) → 解析 `window.pageData` JSON
3. **括号计数提取** → 精确切出 JSON 块（避免 regex 跨界截断）

无浏览器、无 Patchright，纯 `httpx` 实现。**速度快 10 倍，无 IP ban 风险**（请求分散到百度 + 爱企查两个域）。

## 反爬触发时的兜底：配置 Cookie

连续高频查询（>10 次/分钟）可能触发爱企查的"百度安全验证"。这时用浏览器导出的 Cookie 模拟真实用户：

### Step 1: 浏览器登录爱企查

在 Edge / Chrome 打开 https://aiqicha.baidu.com/ 并登录。

### Step 2: 导出 HAR

1. F12 打开开发者工具 → **Network** 面板
2. 清空过滤器（顶部搜索框留空）
3. 点 **Clear**（🚫）清空旧请求
4. 在地址栏访问任意公司详情页，例如  
   `https://aiqicha.baidu.com/company_detail_31610236813812`
5. 等页面完全加载
6. 右键任意请求行 → **Save all as HAR with content**

### Step 3: 提取 Cookie 字符串

```python
import json

with open('aiqicha.baidu.com_xxx.har', 'r', encoding='utf-8') as f:
    har = json.load(f)

cookies = {}
for entry in har['log']['entries']:
    if 'baidu.com' in entry['request']['url']:
        for c in entry['request'].get('cookies', []):
            cookies[c['name']] = c['value']

cookie_str = '; '.join(f'{k}={v}' for k, v in cookies.items())
print(cookie_str)
```

### Step 4: 配置环境变量

**本地开发**（`backend/.env` 或启动前导出）：

```bash
# Linux / macOS
export AIQICHA_COOKIE='BDUSS=xxx; BAIDUID=yyy; ...'

# Windows PowerShell
$env:AIQICHA_COOKIE='BDUSS=xxx; BAIDUID=yyy; ...'
```

**生产环境**（PM2 / `ecosystem.config.js`）：

```js
env: {
  PYTHONUNBUFFERED: '1',
  AIQICHA_COOKIE: 'BDUSS=xxx; BAIDUID=yyy; ...',
}
```

## 测试

```bash
cd backend
python -c "
import asyncio
from app.services.tools.aiqicha_lookup import execute
print(asyncio.run(execute(company_name='深圳市腾讯计算机系统有限公司')))
"
```

成功示例输出：
```json
{
  "ok": true,
  "result": {
    "companyName": "深圳市腾讯计算机系统有限公司",
    "legalPerson": "马化腾",
    "unifiedCode": "91440300708461136T",
    "regCapital": "6,500万(元)",
    "startDate": "1998-11-11",
    ...
  }
}
```

## 故障排查

| 错误 | 原因 | 解决 |
|------|------|------|
| `百度未找到 X 的爱企查链接` | 公司太小或不在爱企查 | 改用 `web_search` 工具 |
| `触发百度安全验证` | IP 被反爬 | 配置 `AIQICHA_COOKIE` 或更换 IP |
| `详情 HTTP 4xx/5xx` | 服务端故障 | 稍后重试 |
| `window.pageData 解析失败` | 爱企查改版 | 升级工具 |

## Cookie 寿命

百度 BDUSS 通常 30 天，但被识别为爬虫时会强制刷新。建议每周更新一次，或在用户主动登录后通过 HAR 重新导出。
