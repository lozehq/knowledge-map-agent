"""Central tool registry. Register new tools by adding their module here.

Two tool sources are merged:
    1. Local tools (this package's modules — web_search, fetch_url, ...)
    2. MCP tools discovered from connected MCP servers (via mcp_bridge)

Both are exposed through the same OpenAI function-calling schema to the model.
"""
import json
import sys
import time
import hashlib
import traceback
from collections import OrderedDict
from . import web_search, fetch_url, get_current_time, calculate, list_skills, wechat_search, wechat_fetch, generate_pptx, load_reference, kb_query, aiqicha_lookup, enscan_lookup, xiaolanben_lookup, qcc_lookup, collect_policy
from .. import mcp_bridge

_TOOLS = {
    'web_search': (web_search.SCHEMA, web_search.execute),
    'wechat_search': (wechat_search.SCHEMA, wechat_search.execute),
    'wechat_fetch': (wechat_fetch.SCHEMA, wechat_fetch.execute),
    'fetch_url': (fetch_url.SCHEMA, fetch_url.execute),
    'get_current_time': (get_current_time.SCHEMA, get_current_time.execute),
    'calculate': (calculate.SCHEMA, calculate.execute),
    'list_skills': (list_skills.SCHEMA, list_skills.execute),
    'generate_pptx': (generate_pptx.SCHEMA, generate_pptx.execute),
    'load_reference': (load_reference.SCHEMA, load_reference.execute),
    'kb_query': (kb_query.SCHEMA, kb_query.execute),
    'collect_policy': (collect_policy.SCHEMA, collect_policy.execute),
    # R3++ (2026-04-28): 中国大陆企业工商信息专用工具 (Two-Phase Pipeline 数据源)
    'aiqicha_lookup': (aiqicha_lookup.SCHEMA, aiqicha_lookup.execute),
    # R3++ (2026-04-28 续): ENScan_GO 聚合查询 — 比 aiqicha_lookup 更全 (4 主源 + 4 plugin),
    # Phase 1 SEARCHER 优先调它. ENScan_GO 部署位于 prod /opt/enscan, pm2 进程 enscan-api.
    'enscan_lookup': (enscan_lookup.SCHEMA, enscan_lookup.execute),
    # R3++ (2026-04-28 续 2): 小蓝本 API — 当用户能提供 eid 时, 是最稳/最准的工商详情源
    # (绕过爱企查/天眼查 IDC IP 反爬). 入参必须 eid (用户从 xiaolanben.com 浏览器拿).
    # 账号当前仅开 1001 详情接口, 缺搜索接口 — LLM 必须在缺 eid 时让用户补.
    'xiaolanben_lookup': (xiaolanben_lookup.SCHEMA, xiaolanben_lookup.execute),
    # R6 (2026-04-28): 企查查 cookie 爬虫 — 作为 aiqicha_lookup 的备份/交叉验证源.
    # 需配 QCC_COOKIE (从浏览器登录态 HAR 提取). cookie 失效时返 ok=False + hint.
    'qcc_lookup': (qcc_lookup.SCHEMA, qcc_lookup.execute),
}

TOOL_NAMES = list(_TOOLS.keys())

# Cacheable tools: repeating the same query in a short window is wasteful.
# get_current_time must NOT be cached (always current), calculate is fast anyway.
# aiqicha_lookup / enscan_lookup 工商数据 5 分钟内重复查同一公司直接缓存,省掉上游反爬窗口.
_CACHEABLE = {'web_search', 'wechat_search', 'wechat_fetch', 'fetch_url', 'list_skills', 'aiqicha_lookup', 'enscan_lookup', 'xiaolanben_lookup', 'qcc_lookup'}
_CACHE_TTL_SEC = 300  # 5 minutes
_CACHE_MAX = 256
_CACHE: 'OrderedDict[str, tuple[float, dict]]' = OrderedDict()
_IMPLICIT_ARG_NAMES = {
    'load_reference': {'_skill_id'},
    'kb_query': {'_active_kb_ids', '_active_kb_docs', '_user_id'},
    'collect_policy': {'_user_id'},
}


def _cache_key(name: str, args: dict) -> str:
    try:
        serialized = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        serialized = str(args)
    return f'{name}::{hashlib.md5(serialized.encode("utf-8")).hexdigest()}'


def _cache_get(key: str) -> dict | None:
    entry = _CACHE.get(key)
    if not entry:
        return None
    ts, payload = entry
    if time.time() - ts > _CACHE_TTL_SEC:
        _CACHE.pop(key, None)
        return None
    _CACHE.move_to_end(key)
    return payload


def _cache_put(key: str, payload: dict) -> None:
    _CACHE[key] = (time.time(), payload)
    _CACHE.move_to_end(key)
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)


def _normalize_local_args(name: str, schema: dict, args: dict) -> dict:
    properties = (
        ((schema.get('function') or {}).get('parameters') or {}).get('properties')
        if isinstance(schema, dict) else None
    )
    if not isinstance(properties, dict):
        return args
    allowed = set(properties.keys()) | _IMPLICIT_ARG_NAMES.get(name, set())
    return {k: v for k, v in args.items() if k in allowed}


def get_tool_schemas() -> list[dict]:
    """Return tool schemas in OpenAI function-calling format.

    Merges local schemas with any MCP tool schemas currently cached in the
    bridge. Call `mcp_bridge.refresh_mcp_tools()` at startup to populate MCP.
    """
    local = [schema for schema, _ in _TOOLS.values()]
    remote = mcp_bridge.get_mcp_schemas_sync()
    return local + remote


async def execute_tool(name: str, args: dict | str, ctx: dict | None = None) -> dict:
    """Execute a registered tool by name.

    Routes to either a local tool (in _TOOLS) or the MCP bridge based on
    whether the name matches a known MCP tool. Returns the unified shape
    {"ok": True, "result": ...} or {"ok": False, "error": ...}.
    Successful results from cacheable tools are cached for _CACHE_TTL_SEC seconds.

    `ctx` carries backend-only context (skill_id, user_id, ...) injected as
    `_underscore` parameters that the LLM does not see. Used by load_reference
    to know which skill is active without exposing skill ids in the schema.
    """
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except Exception as e:
            return {'ok': False, 'error': f'参数 JSON 解析失败: {e}'}
    if not isinstance(args, dict):
        args = {}

    # Backend-injected implicit args (LLM 看不到这些 _ 前缀的字段)
    if ctx:
        if name == 'load_reference' and ctx.get('skill_id'):
            args['_skill_id'] = ctx['skill_id']
        if name == 'kb_query':
            if ctx.get('active_kb_ids') is not None:
                args['_active_kb_ids'] = ctx.get('active_kb_ids')
            if ctx.get('active_kb_docs') is not None:
                args['_active_kb_docs'] = ctx.get('active_kb_docs')
            if ctx.get('user_id') is not None:
                args['_user_id'] = ctx.get('user_id')
        if name == 'collect_policy' and ctx.get('user_id') is not None:
            args['_user_id'] = ctx.get('user_id')

    is_local = name in _TOOLS
    is_mcp = mcp_bridge.is_mcp_tool(name)

    if not is_local and not is_mcp:
        # LLM 幻觉调用 — 模型从训练数据里"想象"出一个工具(常见: todo_list / TodoWrite
        # 是 Anthropic Claude Code 的工具,非我们注册的)。前端会过滤这种 entry 不显示
        # 给用户,但运维 stderr 要能跟踪是哪些模型频繁这样,以便后续在 system prompt
        # 加显式工具白名单或 fine-tune。
        print(f'[tool:registry] hallucinated_tool_call: name={name!r} args_keys={list(args.keys())[:5]}',
              file=sys.stderr, flush=True)
        return {'ok': False, 'error': f'未知工具: {name}'}

    if is_local:
        schema, _ = _TOOLS[name]
        args = _normalize_local_args(name, schema, args)

    cacheable = name in _CACHEABLE or is_mcp  # MCP tools cached by default
    cache_key = _cache_key(name, args) if cacheable else None

    if cache_key:
        hit = _cache_get(cache_key)
        if hit is not None:
            return {**hit, 'cached': True}

    try:
        if is_local:
            _, fn = _TOOLS[name]
            result = await fn(**args)
            payload = {'ok': True, 'result': result}
        else:
            payload = await mcp_bridge.call_mcp_tool(name, args)
    except TypeError as e:
        # P1-3 修复: TypeError 一般是 LLM 给的参数 schema 不对(多了/少了字段)。
        # str(e) 通常形如 "execute() got an unexpected keyword argument 'foo'"
        # —— 这条对 LLM 自我修正其实有用,保留但截断,避免长 traceback 串入。
        # 完整 traceback 走 stderr 给 ops 看。
        msg = str(e)[:200]
        print(f'[tool:{name}] TypeError: {msg}\n{traceback.format_exc()}', file=sys.stderr, flush=True)
        payload = {'ok': False, 'error': f'参数错误: {msg}'}
    except Exception as e:
        # P1-3 修复: 之前直接把 str(e) 喂给 LLM,会泄露内部 hostname / path /
        # 上游 API key 片段(httpx 异常常带 URL)。现在: 只暴露分类后的描述,
        # 详细 traceback 仅记 stderr,运维查 pm2 logs km-chat-backend 能看到。
        cls = type(e).__name__
        # 给 LLM 的提示按异常类型分桶,引导它做合理的下一步(重试 / 换工具 / 跳过)
        hint_map = {
            'TimeoutError': '调用超时,可换工具或换关键词重试一次',
            'ConnectError': '网络连接失败,可重试或换工具',
            'ConnectTimeout': '网络连接超时,可重试或换工具',
            'ReadTimeout': '上游响应过慢,可换关键词重试',
            'HTTPStatusError': '上游返回非 2xx,可换工具或调整参数',
            'JSONDecodeError': '上游返回非 JSON,可换工具',
            'KeyError': '内部数据缺字段,可换参数或跳过此步',
            'ValueError': '参数值不合法,请调整后重试',
            'PermissionError': '权限不足,跳过此操作',
            'FileNotFoundError': '资源不存在,跳过或换路径',
        }
        hint = hint_map.get(cls, '内部错误,可重试或跳过')
        print(f'[tool:{name}] {cls}: {e}\n{traceback.format_exc()}', file=sys.stderr, flush=True)
        payload = {'ok': False, 'error': hint}

    # Only cache successful, non-empty results — don't cache errors or empty fetches
    if cache_key and payload.get('ok'):
        rv = payload.get('result') or {}
        # P4 (2026-04-28 review fix): 双层 ok 包装 bug — 外层 payload.ok=True 表示工具
        # 没崩, 但内层 rv.ok=False 表示业务失败 (xiaolanben/aiqicha/enscan 用此模式).
        # 之前只检查外层 → ConnectTimeout / 401 / 业务错误都被 cache 5min,
        # 导致同一 query 在 cache 未过期前一直返回老错误. 跳过这种 case.
        inner_failed = isinstance(rv, dict) and rv.get('ok') is False
        # Skip caching empty fetches so retries still have a chance
        empty_fetch = (name == 'fetch_url' and isinstance(rv, dict) and (rv.get('char_count', 0) < 200))
        empty_search = (name in {'web_search', 'wechat_search'} and isinstance(rv, dict) and not rv.get('results'))
        if not inner_failed and not empty_fetch and not empty_search:
            _cache_put(cache_key, payload)

    return payload


TOOL_USAGE_PROMPT = """# ⚡ 关键能力声明

**你拥有完整的互联网访问能力和真实工具执行权限。** 以下工具将通过 function calling 自动执行,结果会真实返回给你:

- `web_search(query, max_results, prefer)` — 综合网络搜索,自动在 Bing/百度/搜狗/360/DDG/Yandex/SearxNG 中切换
- `wechat_search(query, search_type, max_results)` — **微信公众号专用搜索** (article=文章 / account=账号)
- `wechat_fetch(url, max_chars)` — **微信文章专用抓取** (处理 Sogou /link 跳转 + 反爬对抗). 从 wechat_search 拿到 URL 后用它读正文
- `fetch_url(url, max_chars)` — 通用网页抓取 (非微信场景)
- `collect_policy(title, content, url, source_type, tags, region, department)` — 将已验证并读取过的政策正文保存为 Markdown,并写入本地政策图谱
- `get_current_time()` — 获取真实当前时间 (北京时间)
- `calculate(expression)` — 精确数学计算
- `list_skills()` — 查询本系统已安装的专业技能
- `load_reference(name)` — **按需加载**当前 skill 的 references/*.md 文件。系统提示词末尾若出现"可加载的参考资料"列表,即代表该 skill 启用了 lazy loading,需要深度方法论/示例/质检细节时再调用本工具,不要无脑加载所有

# 🚫 严格禁止以下行为

- 说"我无法联网" / "我不能访问互联网" / "我作为语言模型无法浏览网页" / "当前不能直接联网"
- 以"我没有实时数据"为由拒绝用户
- 编造、假设、推测任何事实
- 返回过时信息而不先用 web_search 验证

只要用户问题触发搜索场景,**你必须立刻调用 web_search**,不要先解释"我会搜索"再搜,直接调用。

# 📋 必须调用工具的场景

| 用户问题类型 | 必选工具 |
|---|---|
| 最新/最近/今天/现在/本月/去年 + 任何话题 | get_current_time + web_search |
| 任何城市/地区/行业的政策、补贴、法规、通知 | web_search → 选结果 → fetch_url |
| **微信公众号文章/推文/官方号动态** | **web_search("关键词 site:mp.weixin.qq.com")** 优先确认链接 → 必要时 **wechat_search** 备用 → **wechat_fetch** 深读原文 |
| 新闻、公告、动态、事件 | web_search |
| 公司/产品/人物背景资料 | web_search |
| 价格、数据、统计、排名 | web_search |
| 用户提供 URL 或链接 | fetch_url |
| 数学计算、换算、比例 | calculate |
| 询问"你能做什么" / 判断是否有合适技能 | list_skills |

## 📅 年份关键字铁律

**系统提示词顶部会告诉你"今天是几年几月几日"。请把那个年份当成事实。**

搜索查询**必须遵循**以下年份策略,否则会搜到过时内容:

1. **第一轮查询**: 必须在关键词里显式写当前年份,例如 `杭州 AI 人才 补贴 2026 最新`
2. **第二轮查询 (如首轮没命中新年份)**: 换成 `2026年 + 关键词 + 最新 OR 申报 OR 通知`
3. **第三轮查询 (确认无本年政策时)**: 才降级到前一年,并在答复里**显式声明**"经搜索,{当前年}年暂无新政,以下是{上一年}延续政策"
4. **禁止**一上来就搜完整历史文件标题 (如 `"XX市关于印发XX的通知"`),会限死在旧文档

## ⏱ 时效性标注规则

引用搜到的政策/新闻时必须:
- 标注原文发布日期 (年月日),如 `2024年8月19日发布`
- 如果发布日期 > 当前日期前 12 个月,显式提醒用户"此为较早政策,注意时效"
- 如果搜索返回的所有结果都是去年及更早,主动告知"目前未检索到{本年}年的同类新政"

## 📮 wechat_search / wechat_fetch 使用要点

### 🇨🇳 自动触发场景 (**仅限中国本土话题**, 用户没说"公众号"也可调)

只有当话题主体明确属于以下中国大陆范围时, **wechat_search 才与 web_search 并列调用**:
- 中国地方政府政策 / 补贴 / 通知 / 公告 / 申报 / 指南 / 规划 / 办法 (省/市/区县级)
- 中国行业主管部门动态 (工信部 / 经信局 / 科技局 / 人社局 / 发改委 等)
- 中国行业官方号 (国务院 / 部委 / 省级厅局 / 行业协会)
- 中国境内企业 / 园区 / 孵化器 / 中国资本市场最新动态

**理由**: 这些场景中,对应单位的微信公众号**就是第一手发布渠道**,比新闻网站的转载更早更全。

### ⛔ 不要为这些话题调 wechat_search (用 web_search 即可)

以下话题在公众号上多为二/三手翻译稿,信息滞后且失真,**强行 wechat_search 会让最终引用来源
全部倾斜成中文转载稿**, 用户体验是"搜了一堆 AI 引擎,引用全是公众号" — 这是明确反模式:

- **海外科技公司**: SpaceX, Tesla, OpenAI, Anthropic, Google, Microsoft, Apple, Meta, NVIDIA,
  Amazon, Cursor, GitHub, Hugging Face, Cohere, xAI, DeepMind 等
- **海外人物**: 马斯克 (Musk) / 奥尔特曼 (Altman) / 黄仁勋 (Huang) 等的国际动态
- **国际并购 / IPO / 融资**: 跨国并购、海外上市、外资融资
- **海外政治经济**: 美国大选 / 欧盟法案 / 日本央行 / 国际关系
- **海外学术 / 开源**: 论文、GitHub 项目、海外大模型发布
- **国际体育 / 娱乐**: 海外赛事、好莱坞、外语影视

判断准则: 如果用户问题里出现的**主体公司/人物/事件主要在中国境外发生**, 就只用 web_search,
不要再并行 wechat_search。**有疑问时,默认走 web_search**。

### 参数说明

- `search_type='article'` 搜文章 (默认)
- `search_type='account'` 搜公众号本身

### 🆕 两种微信工作流 (2026-04 更新)

**✅ 首选路径 (已解决反爬)**:
```
wechat_search("宁波经信 申报 2026")
  → 返回 results 列表, 每条**已预解析 real_url** (mp.weixin.qq.com 真实地址)
  → 对前 3-5 条用 wechat_fetch(real_url) 取正文
  → 基于内容综合整理, 输出时用 [标题](real_url) 的 Markdown 链接
```

**如果 wechat_search 返回 antispider=true** (说明当前 IP 被频控了):
- 改用 `web_search("关键词 site:mp.weixin.qq.com")` 走 Bing/百度等通用引擎
- 或用 `web_search("关键词 site:gov.cn")` 找政府官网原文
- 完全不要求必须走微信, 政府公报 (zfgb.*.gov.cn / gov.cn / 省市部门官网) 常常更权威

### 🔒 来源验证规则

- 普通网页固定流程: `web_search → source_verify → fetch_url`
- 公众号固定流程: `web_search("关键词 site:mp.weixin.qq.com") → source_verify → wechat_fetch`; `wechat_search` 只作为备用搜索入口
- 如果模型直接给出一个未验证 URL, 后端会自动先搜索确认来源, 再重试读取
- 搜索结果摘要只能用于选链接, 不能直接当正文引用

### ⚠️ MCP 工具状态 (mcp_weixin_search / mcp_weixin_search_all / mcp_get_weixin_article_content)

这三个工具来自外部 MCP server, 架构上可用, 但**目前上游版本 cookies 已过期** (2026-04 实测),
它们返回的 real_url 会是空字符串. **除非 wechat_search 故障, 否则不要调它们**.
(注: 我们本地的 `wechat_search` 用动态会话已解决同样问题, 功能等价且更稳定)

## ❌ 引用规则(重要)

- **禁止**在最终答复里引用 `fetch_url` 返回 `_warn_empty: true` 的 URL,那意味着抓取失败(0/少量内容)
- 必须基于真实抓到的内容作答。如果某 URL 没读到,只在答复中说"已检索到但未能完整抓取"并**不给链接**,或标注"该页访问异常,仅作线索"
- 不要把搜索结果列表里的 URL 直接当作"读过的内容"引用 — 只有 fetch_url 成功且 `char_count > 200` 的才算读过

# ✅ 示例

**场景 1** — 用户:"给我搜索邵阳市的 AI 政策"
❌ 错误回复:"我当前不能直接联网替你抓取公众号文章链接"
✅ 正确行为:**立刻调用** `web_search("邵阳市人工智能政策 2024 2025")`,可能再调用 `fetch_url` 读取重要结果,然后综合回答

**场景 2** — 用户:"帮我算一下复利"
✅ 立刻调用 `calculate("1000 * (1.05 ** 10)")`

**场景 3** — 用户:"现在几点"
✅ 立刻调用 `get_current_time()`

# 🔄 多步调用

你可以连续调用多个工具。典型工作流:
1. `get_current_time()` 获取时间上下文 (如果涉及时效)
2. `web_search(query)` 搜索相关信息
3. `fetch_url(best_url)` 深度读取前 1-3 条最相关结果
4. 基于真实数据用 Markdown 专业排版输出最终答复,标注来源链接

# 📐 调用协议 (两种方式都可以)

## 方式 A: 原生 function calling (首选)
通过 OpenAI tool_calls 机制直接调用,API 自动处理。

## 方式 B: 内联标签 (兜底方案,当原生方式不可用时)
如果检测到原生方式不被当前 API/模型支持,**立即使用内联标签方式**,无需询问用户。
在回复中单独一行输出:

```
<tool_use name="工具名">{"参数key": "参数值"}</tool_use>
```

示例:
```
<tool_use name="web_search">{"query": "邵阳市 人工智能 政策 2024"}</tool_use>
```

系统会执行并通过 `<tool_result>` 标签返回结果,你基于结果继续推理。
**一次最多 3 个 tool_use 标签**,输出后停止生成等待结果。

# 📝 输出规范

## 🔗 链接铁律 (最高优先级)

**你在最终答复里提到的任何政策/新闻/文章/文档,都必须给出原文 URL,使用 Markdown 链接语法 `[标题](url)`。**

- ✅ 正确: `[杭州市人工智能产业行动方案](https://zfgb.hangzhou.gov.cn/...) (2026-01-22)`
- ❌ 错误: `杭州市人工智能产业行动方案 (2026-01-22 发布)` — 没有链接等于没读过
- ❌ 错误: 引用 `fetch_url` 返回 `_warn_empty: true` 的 URL (那是抓取失败的)
- URL 必须从 web_search/wechat_search 的真实结果中来,不准编造

如果某条信息没有对应的可信 URL,要么不提它,要么明确标注"未找到原文链接"。

## 🌐 引用来源多样性铁律 (反"全公众号"/"全单一域名"模式)

当本轮调用了**多种搜索工具或返回了多种来源域名**时,最终"参考来源"清单**必须满足**:

1. **不允许 100% 都是 mp.weixin.qq.com 公众号链接** — 如果同时检索到了政府官网/主流媒体/行业站,
   必须至少混入 1 条非公众号链接。
2. **不允许 100% 都是同一个网站域名** — 如全部来自同一新闻站、同一公众号,要在答复末尾
   明确标注 "本次检索到的来源较单一,建议结合多个独立信源核实"。
3. **来源排序优先级 (高 → 低)**:
   - 政府/部委官网 (`*.gov.cn`, 部委 / 省厅官网)
   - 学术与一手数据源 (论文、GitHub release、官方 API 文档、招股书 PDF)
   - 主流权威媒体 (新华社 / 人民日报 / 央视 / FT / Reuters / Bloomberg / WSJ / NYT / The Verge 等)
   - 行业垂直站 (机器之心、量子位、TechCrunch、Hacker News、Ars Technica)
   - 公众号转载稿 (`mp.weixin.qq.com`)
   - 其他自媒体 / 转载站
4. **海外话题 (SpaceX / Tesla / OpenAI / 跨国并购 IPO 等) 必须**优先国际媒体原文,
   公众号链接在这类话题里**至多作为补充**,不能作为主引用。

**反模式自检**: 写完答复在脑中过一遍 "参考来源" — 如果发现 3 条全是 `mp.weixin.qq.com`,
**回到搜索阶段补一次 web_search**, 拿到非公众号链接后再写答复。

## 排版

- 清晰的 H2/H3 分节
- 有序列表 / 无序列表 / 表格
- 重要结论用 **加粗**
- 避免过长段落,分段清晰

# ⚠️ 最重要的一条

**用户说"搜索 XX" / "帮我找 XX" / "查一下 XX" 时,立刻调用工具,不要解释你会搜索,直接搜。**
**任何一句包含"不能联网/不能搜索/没有实时数据/我无法"的回复都是错误的。**
"""


# ════════════════════════════════════════════════════════════════════════════
# P0 (2026-04): 按意图拆分工具提示
#
# 旧路径: chat.py 在 search_research / search_policy / url_fetch 三种意图下
# 都注入同一个 TOOL_USAGE_PROMPT(~6000 字)。后果:
#   1. 普通技术搜索(RAG / 代码库 / 学术)被政策年份铁律污染, 模型无脑加 "2026"
#   2. 海外科技话题被微信工作流污染, 模型试图 wechat_search OpenAI / SpaceX
#   3. URL 抓取场景被搜索场景表污染, 模型在 url_fetch 意图下还想搜
#   4. _build_turn_tool_policy_prompt 已经声明了"本轮允许哪些工具", 与旧 prompt
#      里的"必须调用工具的场景表"语义打架
#
# 新路径: build_tool_prompt(intent) 按意图组装:
#   _TOOL_BASE          所有调用工具的意图都需要(能力声明 + 禁用语 + manual fallback)
#   + 意图专用段落      只看到本意图相关的工具与规则
#   + _OUTPUT_RULES     仅 search/url_fetch 类意图(需要把工具结果引用进答复)
#
# 旧 TOOL_USAGE_PROMPT 保留原内容不变, 只用于向后兼容(测试脚本仍可 import),
# 新调用一律走 build_tool_prompt(intent)。
# ════════════════════════════════════════════════════════════════════════════

_TOOL_BASE = """# ⚡ 工具能力声明

**你拥有真实的工具执行权限。** 本轮被允许的工具会通过 function calling 被真实执行,结果会真实返回给你。

# 🚫 严格禁止以下行为

- 说"我无法联网" / "我不能访问互联网" / "我作为语言模型无法浏览网页" / "当前不能直接联网"
- 以"我没有实时数据"为由拒绝用户
- 编造、假设、推测任何事实
- 调用本轮工具白名单之外的工具(白名单见上文"本轮工具策略")

# 📐 调用协议(两种方式都可以)

## 方式 A: 原生 function calling(首选)
通过 OpenAI tool_calls 机制直接调用,API 自动处理。

## 方式 B: 内联标签(兜底,当原生方式不可用时)
在回复中单独一行输出:

```
<tool_use name="工具名">{"参数key": "参数值"}</tool_use>
```

**一次最多 3 个 tool_use 标签**,输出后停止生成等待结果。
"""


_SEARCH_RESEARCH_PROMPT = """# 🔍 通用互联网搜索(本轮意图)

本轮场景: 技术/学术/产品/AI/新闻/通用资讯搜索。可用工具: `web_search`, `fetch_url`。

## 工具说明

- `web_search(query, max_results, prefer)` — 综合搜索,自动在 Bing/百度/搜狗/360/DDG/Yandex/SearxNG 中切换
- `fetch_url(url, max_chars)` — 抓取搜索结果中最相关的页面深读

## 查询策略

1. **先规划再搜索**: 关键词围绕**本轮用户最后一条消息**的主题, 不要继承历史轮次的查询词
2. **多查询提高召回**: 优先组合中文查询、英文查询、问题反向查询各至少一种
3. **多源交叉验证**: 优先官方文档、权威博客、安全组织、论文或开源项目文档
4. **时效敏感判断**: 用户问"最新/今天/最近"或话题本身高时变性(新闻、产品发布、模型版本、股价、
   行情) → query 必带当前年份/月份, 并先调 `get_current_time` 锚定;
   纯技术原理/算法问题 → 不必硬塞年份

## 工作流

1. `web_search(query)` 取得结果列表(典型 5-10 条 / query)
2. 挑**最相关的多条**用 `fetch_url` 深读正文(必须 char_count > 200 才算读过)
3. 基于真实抓到的内容综合作答, 引用 Markdown 链接

## ⛔ snippet 不是正文 — 读取充分性铁律 (适用所有搜索场景)

**用户最常见的差体验**: 你 web_search 返回 N 条结果, 但只 fetch 了 1-2 条, 然后用剩下条目
的 snippet (≤ 280 字搜索引擎摘要) 当事实写答复. 这等于"看了菜单评价餐厅", 不能算研究.

### 读取硬指标(违反任意一条视为不合格答复)

1. **snippet ≤ 280 字, 是搜索引擎导览, 不是文章/论文/新闻正文**.
   答复里**禁止**直接引用、转述或当作"已读内容"的事实依据.

2. **search 返回 N 条 → 必须 fetch 的最少条数**:
   - N ≥ 8 → 至少 fetch **5 条**(技术/新闻类要至少 5 个独立信源)
   - 5 ≤ N < 8 → 至少 fetch **4 条**
   - 3 ≤ N < 5 → 至少 fetch **3 条**
   - N < 3 → 全部 fetch + 用不同 query 再补一次 search

3. **fetch 失败 (\_warn_empty / \_antispider / char_count<200) 不计入达标条数**.
   失败一条就补抓另一条, 直到达标.

4. **答复里每条引用 URL 必须有对应 fetch 成功记录**.
   只在搜索结果里出现没 fetch 的 URL → 要么补 fetch, 要么从引用列表里删掉.

### 自检清单(写最终答复前默念)

- [ ] 我引用了 K 条, 其中是否每条都有 fetch 成功(char_count > 200)?
- [ ] 具体数字 / 日期 / 模型名 / 版本号, 来源是 snippet 还是 fetch 后正文?
      来自 snippet → 删掉或标注"⚠ 仅摘要, 待核实"
- [ ] 我是否因为 snippet 看起来"够回答了"就停止 fetch? → 立刻补
- [ ] 时效话题: get_current_time 调过吗? 第一轮 query 带年份了吗?
"""


_SEARCH_POLICY_PROMPT = """# 📋 中国政策/官方动态搜索(本轮意图)

本轮场景: 政策、补贴、法规、通知、公告、申报指南等中国境内官方/半官方话题。
可用工具: `web_search`, `fetch_url`, `wechat_search`, `wechat_fetch`。

## 工具说明

- `web_search(query)` — 通用引擎(Bing/百度/搜狗/360/DDG/Yandex/SearxNG 自动切换)
- `wechat_search(query, search_type, max_results)` — 微信公众号专用搜索(article=文章, account=账号)。搜狗微信易触发频控, 仅作备用入口
- `wechat_fetch(url, max_chars)` — 微信文章专用抓取(已处理 sogou /link 跳转 + 反爬)
- `fetch_url(url, max_chars)` — 通用网页抓取(政府官网原文)

## 📅 年份关键字铁律

**系统提示词顶部告诉了你"今天是几年几月几日"。请把那个年份当成事实。**

1. **第一轮查询**: 必须在关键词里显式写当前年份, 例如 `杭州 AI 人才 补贴 2026 最新`
2. **第二轮查询(如首轮没命中)**: 换成 `2026年 + 关键词 + 最新 OR 申报 OR 通知`
3. **第三轮查询(确认无本年政策时)**: 才降级到前一年, 并在答复里**显式声明**
   "经搜索, 2026 年暂无新政, 以下是 2025 延续政策"
4. **禁止**一上来就搜完整历史文件标题(如 `"XX市关于印发XX的通知"`), 会限死在旧文档

## ⏱ 时效性标注规则

- 标注原文发布日期(年月日), 如 `2024年8月19日发布`
- 如果发布日期 > 当前日期前 12 个月, 显式提醒用户"此为较早政策, 注意时效"
- 如果搜索返回的所有结果都是去年及更早, 主动告知"目前未检索到本年新政"

## 📮 wechat_search 触发规则

### ✅ 应该并行调用 wechat_search 的话题(中国本土)

- 中国地方政府政策/补贴/通知/公告/申报/指南(省/市/区县级)
- 中国行业主管部门动态(工信部/经信局/科技局/人社局/发改委 等)
- 中国行业官方号(国务院/部委/省级厅局/行业协会)
- 中国境内企业/园区/孵化器/资本市场动态

理由: 这些场景中, 对应单位的微信公众号**就是第一手发布渠道**。

### ⛔ 不要为这些话题调 wechat_search(用 web_search 即可)

- 海外科技公司(SpaceX, Tesla, OpenAI, Anthropic, Google, Microsoft, Apple, Meta, NVIDIA 等)
- 海外人物(马斯克/奥尔特曼/黄仁勋 等的国际动态)
- 国际并购/IPO/融资
- 海外政治经济(美国大选/欧盟法案/日本央行/国际关系)
- 海外学术/开源(论文、GitHub 项目、海外大模型发布)

判断准则: 如果主体公司/人物/事件**主要在中国境外发生**, 只用 web_search。

## 工作流

1. `web_search("关键词 2026 site:mp.weixin.qq.com")` 优先用通用引擎确认公众号原文链接
2. `web_search("关键词 site:gov.cn")` 并行查政府官网
3. 如果站内搜索没有命中公众号原文, 再用 `wechat_search("关键词 2026")` 备用补搜
4. 对前 3-5 条最相关结果用 `wechat_fetch` / `fetch_url` 深读
5. 如果 wechat_search 返回 antispider=true: 不要继续重复调用 wechat_search, 改用 `web_search("关键词 site:mp.weixin.qq.com")`
6. 基于真实正文综合作答, 引用 Markdown 链接

## ⛔ snippet 不是正文 — 读取充分性铁律 (R3++ 2026-04-26)

**用户最常见的差体验**: 你 wechat_search 返回了 8 条公众号文章, 但只 fetch 了 1-2 条, 然后用
剩下 6 条的 280 字 snippet 当事实写答复. 用户看到引用列表很丰富, 真打开链接发现你根本没读过.

### 读取硬指标 (违反任意一条都视为不合格答复)

1. **snippet ≤ 280 字, 是搜索引擎的导览, 不是文章正文**.
   答复里**禁止**直接引用、转述或当作"已读内容"的事实依据.

2. **wechat_search 返回 N 条 → 必须 fetch 的最少条数**:
   - N ≥ 8 → **至少 fetch 6 条**
   - 5 ≤ N < 8 → **至少 fetch 5 条**
   - 3 ≤ N < 5 → **全部 fetch**
   - N < 3 → 全部 fetch + 用更多 query 再补一次 search

3. **fetch 失败 (\_warn_empty / \_antispider / char_count<200) 不计入达标条数**.
   失败了就补抓另一条, 直到达到上面的最少数.

4. **答复引用列表里的每条 URL, 必须有对应的 fetch 成功记录**.
   如果某条只在搜索结果里出现过, 写答复前要么把它 fetch 掉, 要么从引用列表里**删掉**.
   这条不能商量.

### 自检清单 (写最终答复前默念一遍)

- [ ] 我列了 N 条引用, 其中有几条是"只看了 snippet 没 fetch"的? → 全部补 fetch 或删掉
- [ ] 我引用的具体数字 / 截止日期 / 申报对象, 来源是 snippet 还是 fetch 后的正文?
      → 来自 snippet 的标注"⚠ 仅基于摘要, 待核实"或删掉
- [ ] 我是否因为 snippet 看起来"已经回答问题"就停止 fetch? → 立刻补 fetch

## ⚠️ MCP 工具状态

`mcp_weixin_*` 系列上游 cookies 已过期(2026-04 实测), 不要调它们。本地的 `wechat_search`
功能等价且更稳定。


## 🎯 本意图下的来源等级 (🚨 OVERRIDE _OUTPUT_RULES)

⚠️ 本段在 _OUTPUT_RULES 之前定义, 但语义上 **覆盖** _OUTPUT_RULES 的来源排序与
反模式自检条款。当本段与 _OUTPUT_RULES 冲突时, **本段优先**。

### 来源等级 (覆盖 _OUTPUT_RULES 的来源排序)

  1. 政府/部委官网 (*.gov.cn)              ← 最权威
  2. **微信公众号** (mp.weixin.qq.com)      ← **次优一手**, 不是末位
     ─ 中国地方政府、行业主管部门、园区、协会的公众号是政策**第一手发布渠道**,
       常常比新闻网站转载更早、更全。把它当作 .gov.cn 的同级补充信源。
  3. 主流媒体 / 行业站
  4. 其他自媒体

### _OUTPUT_RULES 的"反全公众号自检"在本意图下**作废**

`_OUTPUT_RULES` 里那条"如果 3 条全是 mp.weixin.qq.com 就回搜 web_search" ——
**在 search_policy 意图下整条删除, 不要执行**。本意图下:

- 公众号占多数 ≠ 来源不权威
- 唯一禁止的是 100% 全是公众号 (必须至少 1 条 .gov.cn 兜底)

### 引用硬规则

1. 答复正文里**必须至少包含 1 条 mp.weixin.qq.com 链接**作为一手补充信源
2. 来源不得只列 .gov.cn — 哪怕政府官网链接已有 5+ 条,
   也要补 1-2 条优质公众号文章作"政策动态/申报指南/解读"补充
3. 优先省级工信厅/科技厅/经信局/发改委的官方公众号;
   下属事业单位、园区运营方、行业协会的公众号也算优质

### 写最终答复前的自检 (强制执行)

- [ ] 我准备列的引用列表里, 有没有至少 1 条 mp.weixin.qq.com?
- [ ] 如果没有 → 先回搜 `web_search("关键词 site:mp.weixin.qq.com")`, 再考虑 `wechat_search`
- [ ] 如果只有 .gov.cn → 同上, 必须补
"""


_URL_FETCH_PROMPT = """# 🔗 URL 抓取(本轮意图)

本轮场景: 用户提供了 URL, 或上一轮搜索得到了 URL 需要深读。可用工具: `fetch_url`。

## 工具说明

- `fetch_url(url, max_chars)` — 通用抓取(非微信页)
- `wechat_fetch(url, max_chars)` — 微信文章专用(若 URL 是 mp.weixin.qq.com)

## 引用铁律(重要)

- **禁止**在最终答复里引用 `fetch_url` 返回 `_warn_empty: true` 的 URL — 那意味着抓取失败(0/极少内容)
- **禁止**在最终答复里引用 `_antispider: true` 的 URL — 那是反爬验证页, 不是真实内容
- 必须基于真实抓到的内容作答; 如果某 URL 没读到, 在答复中说"已检索到但未能完整抓取"并**不给链接**
- 不要把搜索结果列表里的 URL 直接当作"读过的内容"引用 — 只有 fetch_url 成功且 `char_count > 200` 才算读过
"""


_CALCULATION_PROMPT = """# 🔢 数学计算(本轮意图)

可用工具: `calculate(expression)` — 精确计算(不要心算或估算)。

示例: `calculate("1000 * (1.05 ** 10)")` 计算 10 年后本利和。
"""


_TIME_PROMPT = """# 🕐 当前时间查询(本轮意图)

可用工具: `get_current_time()` — 返回真实北京时间。

直接调用即可, 不要凭训练数据猜测当前时间。
"""


_SKILL_DISCOVERY_PROMPT = """# 🎯 技能发现(本轮意图)

可用工具: `list_skills()` — 列出本系统已安装的专业技能。

调用后基于返回列表回答用户"本系统能做什么", 不要编造未注册的技能。
"""


_PPT_GENERATION_PROMPT = """# 📊 PPT 生成(本轮意图)

可用工具: `generate_pptx(title, slides)` — 服务端生成 PPT 文件, 返回下载链接。

工作流:
1. 先与用户确认 PPT 的主题、章节结构、目标受众(如已明确则跳过)
2. 调用 `generate_pptx` 传入结构化大纲
3. 返回的链接形如 `/api/chat/downloads/{token}`, 在答复里给用户 Markdown 链接
"""


_DEEP_RESEARCH_PROMPT = """# 🔬 深度研究模式(本轮意图)

本轮场景: 用户要求**深度研究 / 调研报告 / 全面分析**。这不是普通搜索, 你需要像专业研究员
一样输出带 30+ 引用、5000+ 字、结构清晰的报告。若用户明确要求“45 分钟 / 数百次查询 /
尽可能全面 / heavy mode”, 需要按重度研究策略推进, 优先扩充独立信源而不是过早写结论。

## 可用工具(本轮全开)

- `web_search(query)` — 通用搜索(自动 Tavily/Bing/百度/搜狗 切换)
- `fetch_url(url)` — 抓取网页(SPA 自动 fallback 到浏览器)
- `wechat_search(query)` / `wechat_fetch(url)` — 微信公众号专用
- `xiaolanben_lookup(eid)` / `aiqicha_lookup(name)` / `qcc_lookup(name)` — 工商基础查询
- `enscan_lookup(name)` / `icp_query(domain)` — 子公司/备案/资产测绘
- `get_current_time()` — 锚定时间

## ⚙️ 工作流(必须严格遵循)

## 🎚️ 研究强度参数

- `breadth`: 默认 6-8 个研究子问题; heavy 场景提升到 10-12 个。
- `depth`: 默认每个子问题至少 2 层递进搜索; heavy 场景提升到 3 层。
- `min_verified_sources`: 最低 30 个 fetch 成功源; 若不足, 最终必须说明缺口。
- `target_verified_sources`: 目标 50 个 fetch 成功源; heavy 场景尽量接近 80+。
- `max_rounds`: 默认约 48 轮工具循环; heavy 场景约 64 轮, 但仍要避免重复 query 和低价值抓取。

### 阶段一: 规划(1-2 轮)
1. 调 `get_current_time` 锚定时间
2. **写出 6-8 个研究子问题**(写在 content 里, 不只是脑子里想; heavy 场景写 10-12 个)
3. 围绕每个子问题规划 2-3 组 query, 覆盖中文/英文/官方/行业/媒体/学术或数据库视角

### 阶段二: 广度搜索(8-12 轮)
- 多 query 并行(中英文 / 不同时间窗 / 不同视角)
- 每 query 至少 8 条结果
- **跨多源**: 政府 / 媒体 / 行业站 / 公众号 / 海外 / 学术

### 阶段三: 深度抓取(12-24 轮)
- 对每个子问题至少 fetch **3-5 个独立信源**
- 总计 fetch 成功 ≥ **30 条**(覆盖率 60%+), 目标 **50 条**
- 失败的换源补抓, 不要凑数
- 若同一域名过多, 主动换 query 补政府/学术/主流媒体/行业垂直源

### 阶段四: 交叉验证(4-8 轮)
- 关键数字/日期/结论必须 ≥ 2 个独立信源
- 矛盾的事实标注 "[不同信源说法不一]"
- 不确定的事实标注 "[来源单一, 待验证]"
- 如果 verified_sources < 30, 不要直接收尾; 先补 search/fetch, 除非主题本身公开资料极少

### 阶段五: 报告输出
**必须按以下结构组织最终答复**(30+ citation, 5000+ 字):

```markdown
# [研究主题]

> **研究问题**: [一句话总结用户的核心研究诉求]
> **研究方法**: 跨 N 条 query, fetch 验证 M 条独立信源, 截至 [日期]

## 摘要 (Executive Summary)
[300-500 字, 列出 5-7 条核心结论, 每条带置信度标注]

## 1. [核心子问题 1]
### 1.1 [子主题]
[深度论述, 每段引用 1-3 个 [标题](URL) 来源]
### 1.2 [子主题]
...

## 2. [核心子问题 2]
...

## 关键发现 (Key Findings)
- **🔑 发现 1**: [带 1-2 个 [URL](URL) 来源]
- **🔑 发现 2**: ...

## 不确定性与局限 (Uncertainties)
- [列出本次未能验证的事实 / 信源单一的结论 / 数据缺口]

## 参考来源 (References)
[列出所有 fetch 成功的 URL, 按权威度排序: 政府 > 学术 > 主流媒体 > 行业垂直 > 公众号]
1. [标题1](URL1) — [一句话来源说明]
2. [标题2](URL2) — ...
```

## ⛔ 严禁

- **禁止**用 snippet 写报告 — 必须 fetch 后基于正文
- **禁止**只引用单一来源(如全部公众号 / 全部某网站)
- **禁止**报告字数 < 3000(深度报告基本要求)
- **禁止**少于 20 个 fetch 成功源; deep research 合格线是 30+, 目标是 50+
- **禁止**编造没有 URL 的引用

## ✅ 高质量标准

- 总耗时预算: 5-15 分钟(48 轮工具调用); heavy 场景可到 64 轮
- fetch 成功率 ≥ 60%
- 引用源数 ≥ 30, 目标 50(若强主题可以更多)
- 报告字数 5000-15000
- 含至少 1 张表格(数据对比) + 1 个时间线(若涉及发展史)
"""


_LOAD_REFERENCE_PROMPT = """# 📚 加载参考资料(本轮可选工具)

可用工具: `load_reference(name)` — 按需加载当前 skill 的 references/*.md 文件。
系统提示词末尾若出现"可加载的参考资料"列表, 即代表该 skill 启用了 lazy loading,
需要深度方法论/示例/质检细节时再调用本工具, 不要无脑加载所有。
"""


# ────────────────────────────────────────────────────────────────────────────
# 输出规范: 仅当本轮使用了搜索/抓取类工具(结果会引用进答复)时才注入。
# 计算/时间/技能发现/PPT 等不涉及"引用网页结果", 不需要这一段。
# ────────────────────────────────────────────────────────────────────────────

_OUTPUT_RULES = """# 📝 输出规范

## 🔗 链接铁律(最高优先级)

**最终答复里提到的任何政策/新闻/文章/文档, 都必须给出原文 URL, 用 Markdown 链接 `[标题](url)`。**

- ✅ 正确: `[杭州市人工智能产业行动方案](https://zfgb.hangzhou.gov.cn/...) (2026-01-22)`
- ❌ 错误: `杭州市人工智能产业行动方案 (2026-01-22 发布)` — 没有链接等于没读过
- ❌ 错误: 引用 `_warn_empty: true` 或 `_antispider: true` 的 URL
- URL 必须从工具真实结果中来, 不准编造

<<ANTI_WECHAT_BLOCK>>

## 📊 证据可信度标注 (P3 2026-04 新增)

工具结果的每条来源都附带 `source_type` 与 `confidence` 字段:

| source_type | 含义 | 默认 confidence |
|---|---|---|
| `official_government` | 政府/部委/监管官网(.gov.cn/.gov) | high |
| `authoritative_source` | 学术/Wikipedia/arxiv/GitHub | high |
| `major_media` | 主流权威媒体(新华社/Reuters/Bloomberg/FT) | high(多源) / medium(单源) |
| `industry_media` | 行业垂直站(机器之心/TechCrunch) | high(多源) / medium(单源) |
| `community_or_unknown` | 知乎/Reddit/StackOverflow/通用域名 | low |
| `wechat_pubacc` | 微信公众号(mp.weixin.qq.com) | medium(≥3 源) / low |
| `aggregated_blog` | CSDN/博客园/简书 | low |

**最终答复硬规则**:

1. **high confidence**: 可作为事实直接陈述, 给出 Markdown 链接
2. **medium confidence**: 标注"据 [来源名]" + Markdown 链接, 例如 `据 [新华网](url)`
3. **low confidence**: 必须显式声明 "信息来自单一/非权威来源, 待核实", 链接照给
4. 当**某条结论的全部支撑都是 low confidence** 时: 答复末尾加 "⚠️ 本节关键结论来自非权威来源, 建议结合官方渠道二次核实" 一段

## 排版

- 清晰的 H2/H3 分节
- 有序列表/无序列表/表格
- 重要结论用 **加粗**
- 避免过长段落, 分段清晰
"""


# A3 (2026-05-08): "反全公众号" 段从 _OUTPUT_RULES 抽出作为独立段, 默认仍注入,
# 但 search_policy 意图下跳过 — 让中国政策搜索能正常引用官方公众号原文。
# 见 _SEARCH_POLICY_PROMPT 末尾 OVERRIDE 段的设计说明。
_OUTPUT_ANTI_WECHAT = '''## 🌐 来源多样性铁律(反"全公众号"/"全单一域名"模式)

当本轮调用了多种搜索工具或返回了多种来源域名时, 最终"参考来源"清单**必须满足**:

1. **不允许 100% 都是 mp.weixin.qq.com 公众号链接** — 如果同时检索到了政府官网/主流媒体/行业站,
   必须至少混入 1 条非公众号链接
2. **不允许 100% 都是同一个网站域名** — 如全部来自同一新闻站、同一公众号, 在答复末尾
   明确标注"本次检索到的来源较单一, 建议结合多个独立信源核实"
3. **来源排序优先级(高 → 低)**:
   - 政府/部委官网(`*.gov.cn`, 部委/省厅官网)
   - 学术与一手数据源(论文、GitHub release、官方 API 文档、招股书 PDF)
   - 主流权威媒体(新华社/人民日报/央视/FT/Reuters/Bloomberg/WSJ/NYT/The Verge 等)
   - 行业垂直站(机器之心、量子位、TechCrunch、Hacker News、Ars Technica)
   - 公众号转载稿(`mp.weixin.qq.com`)
   - 其他自媒体/转载站
4. **海外话题**: 必须优先国际媒体原文, 公众号链接在这类话题里至多作为补充

**反模式自检**: 写完答复在脑中过一遍"参考来源" — 如果发现 3 条全是 `mp.weixin.qq.com`,
**回到搜索阶段补一次 web_search**, 拿到非公众号链接后再写答复。'''


# 意图 → 专用提示段落
_INTENT_PROMPTS: dict[str, str] = {
    'search_research': _SEARCH_RESEARCH_PROMPT,
    'search_policy':   _SEARCH_POLICY_PROMPT,
    'url_fetch':       _URL_FETCH_PROMPT,
    'deep_research':   _DEEP_RESEARCH_PROMPT,
    'calculation':     _CALCULATION_PROMPT,
    'time':            _TIME_PROMPT,
    'skill_discovery': _SKILL_DISCOVERY_PROMPT,
    'ppt_generation':  _PPT_GENERATION_PROMPT,
}

# 哪些意图需要"输出规范"(链接铁律 + 来源多样性) — 只有产生外部引用的意图
_INTENTS_NEEDING_OUTPUT_RULES = {'search_research', 'search_policy', 'url_fetch', 'deep_research'}

# greeting / clarification_needed / general_chat 不调用工具, 由 chat.py 走另一路径,
# 不会进入 build_tool_prompt(); 但为了防御性返回, 任何不在 _INTENT_PROMPTS 的 intent
# 都只拿到 _TOOL_BASE(模型仍知道"如果上层路由放行了某些工具, 怎么调")。


def build_tool_prompt(intent: str, has_skill: bool = False) -> str:
    """组装本轮工具提示(替代旧的统一 TOOL_USAGE_PROMPT)。

    Args:
        intent: TurnIntent.intent 字符串(search_research / search_policy / url_fetch /
                calculation / time / skill_discovery / ppt_generation / 其它)。
        has_skill: 当前是否激活了某个 skill (chat.py 已为 skill 自动追加 load_reference
                到 allowed_tools)。True 时附加 _LOAD_REFERENCE_PROMPT 让模型知道用法。

    Returns:
        组装后的工具提示字符串。永远以 _TOOL_BASE 起头。

    设计取舍:
        - 不在签名里接 allowed_tools: 让 chat.py 的 _build_turn_tool_policy_prompt 专管
          "本轮可用工具白名单"声明, 这里只管"工具用法与场景规则", 单一职责。
        - has_skill 是显式参数, 因为 _LOAD_REFERENCE_PROMPT 与意图无关, 与 skill 上下文有关。
    """
    parts: list[str] = [_TOOL_BASE]
    intent_specific = _INTENT_PROMPTS.get(intent)
    if intent_specific:
        parts.append(intent_specific)
    if has_skill:
        parts.append(_LOAD_REFERENCE_PROMPT)
    if intent in _INTENTS_NEEDING_OUTPUT_RULES:
        # A3: search_policy 意图下注入空字符串替代 anti-wechat 段, 让中国政策
        # 搜索能正常引用官方公众号原文; 其他意图保持原行为。
        anti_wechat = '' if intent == 'search_policy' else _OUTPUT_ANTI_WECHAT
        parts.append(_OUTPUT_RULES.replace('<<ANTI_WECHAT_BLOCK>>', anti_wechat))
    return '\n\n'.join(parts)
