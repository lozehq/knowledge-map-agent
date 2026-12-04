"""Multi-engine web search.

P2 (2026-04): 从"按顺序遍历, 第一个有结果就 return"升级为"并行多引擎 → 合并去重 →
来源多样性排序"。保持向后兼容: 顶层 'engine' 字段保留 (取第一个成功的引擎),
新增 'engines_used' 数组; 每条 result 保留 'engine' (单个) 同时新增
'engines' 数组 + 'domain' + 'source_score'。

引擎路由 (用户裁定):
  - prefer 显式给定 → 只跑指定引擎 (保留旧语义, 不被合并稀释)
  - 中文 query (CJK 比例 ≥ 30%) → Tavily / Bing 中国 / 百度 / 搜狗 并行
  - 英文 query → Tavily / DuckDuckGo / Yandex / SearxNG 并行
  - 引擎按 _engine_health 评分排序, 失败的引擎在 cooldown 内降权

P4 (2026-04, Bug B 修复): 新增 Tavily AI Search 引擎.
  prod IDC IP 上 sogou/baidu/bing/360 几乎全被反爬 (实测 0 命中),
  剩下 sogou 8 条但全是 /link?... 跳转链接, 无法直接 fetch_url 验证 →
  LLM 只能挑 wechat 出的 mp.weixin.qq.com → 用户视觉上"全公众号"。
  Tavily 是专为 LLM/RAG 设计的搜索 API, IDC 友好, 返回真实目标 URL,
  content 字段是 LLM-ready 的 250-500 字 snippet, 已加 score 排序信号。
  免费层 1000 query/月, 邮箱注册无需信用卡。
  没配 TAVILY_API_KEY 时该引擎自动跳过, 不影响其他引擎。

Engines: Tavily / Bing China / Baidu / Sogou / 360 / DuckDuckGo / Yandex / SearxNG
"""
import math
import os
import sys
import json
import httpx
import re
import random
import asyncio
import time
from urllib.parse import quote_plus, unquote, urlparse, parse_qs
from html import unescape

UA_POOL = [
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Safari/605.1.15',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0',
    'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1',
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36',
]

# SearxNG public instances — configurable via env so operators can replace
# dead instances without a code change. Falls back to a known-good default
# list. Comma-separated in SEARXNG_INSTANCES env var.
_DEFAULT_SEARXNG_INSTANCES = [
    'https://searx.be',
    'https://search.inetol.net',
    'https://paulgo.io',
    'https://priv.au',
]
_env_instances = os.getenv('SEARXNG_INSTANCES', '').strip()
SEARXNG_INSTANCES = (
    [u.strip().rstrip('/') for u in _env_instances.split(',') if u.strip()]
    if _env_instances
    else list(_DEFAULT_SEARXNG_INSTANCES)
)

# Failure tracking: instances with recent failures get deprioritized so we
# try healthier endpoints first. Entry: {url: (fail_count, last_fail_ts)}
# Counter decays after _INSTANCE_COOLDOWN seconds so a temporarily-down
# endpoint can recover without manual intervention.
_INSTANCE_COOLDOWN = 300  # 5 min
_instance_health: dict[str, tuple[int, float]] = {}


def _instance_score(url: str) -> int:
    """Lower is healthier. Used to sort instances for tryout order."""
    entry = _instance_health.get(url)
    if not entry:
        return 0
    fails, ts = entry
    if time.time() - ts > _INSTANCE_COOLDOWN:
        return 0  # expired, treat as healthy
    return fails


def _mark_instance_fail(url: str) -> None:
    """Increment fail count. P4 (2026-04-28 review): cooldown 过期时 reset 计数,
    避免老 entry 累加 — 否则一个曾经失败 5 次的实例 cooldown 后再失败 1 次会
    立刻得 score=6 (>=3 bad),比从未失败的实例(只需 3 次)更严苛."""
    entry = _instance_health.get(url)
    if entry and time.time() - entry[1] > _INSTANCE_COOLDOWN:
        fails = 0  # cooldown 过期视作首次失败
    else:
        fails = entry[0] if entry else 0
    _instance_health[url] = (fails + 1, time.time())


def _mark_instance_ok(url: str) -> None:
    _instance_health.pop(url, None)

SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'web_search',
        # Imperative, trigger-first phrasing — many gateway models weigh the
        # function.description heavily when choosing to call a tool. Listing
        # *when you MUST* up front raises call-through rate vs. a neutral
        # "综合搜索引擎" intro. Keep it under 500 chars so small-ctx models
        # still see the whole thing.
        'description': (
            '【必须调用】场景:用户问题包含"最新/最近/今年/今天/本月/现在/目前/刚刚/正在/'
            '20XX年"、任何具体地区+政策/补贴/通知/公告/条例/细则、新闻事件、实时数据、'
            '陌生实体名、价格/排名/统计/榜单。【禁止】在没有搜索的情况下回答以上类别,'
            '否则输出必定过时或编造。自动在 Tavily/Valyu/Serper/Bing国内/百度/搜狗/360/'
            'DuckDuckGo/Yandex/SearxNG 之间切换。中文查询用中文关键词;政策类加年份。'
            '返回 title/url/snippet/engine。'
            '【URL 注意事项】带 www.sogou.com/link 的结果是搜狗跳转链接, '
            '不能直接 fetch_url, 只能用其 snippet; 真要拿原文请优先选 tavily/baidu/bing 出的直达 URL。'
            '公众号/官方号推文请改用 wechat_search。'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'query': {
                    'type': 'string',
                    'description': '搜索关键词,尽量具体。例如:"北京市2024人工智能产业政策"',
                },
                'max_results': {
                    'type': 'integer',
                    'description': '返回结果数量,默认 8,最大 15',
                    'default': 8,
                },
                'prefer': {
                    'type': 'string',
                    'description': '优先使用的引擎,可选: tavily/serper/valyu/tinyfish/bing/baidu/sogou/so360/duckduckgo/yandex/searxng。不填自动选择 (中文 query 默认并发 tavily+valyu+serper+bing+baidu, 英文 query 默认并发 serper+valyu+tavily+ddg+yandex)',
                },
            },
            'required': ['query'],
        },
    },
}


# ────────────────────────────────────────────────────────────────────────────
# P2 (2026-04): 多引擎并行合并 — 引擎健康度 / 语言路由 / 域名权威度评分
# ────────────────────────────────────────────────────────────────────────────


_ENGINE_REGISTRY: list[tuple[str, callable]] = []  # 延后填充, _search_* 在下方定义


def _register_engines() -> None:
    """在所有 _search_* 函数定义后调用一次。"""
    _ENGINE_REGISTRY.clear()
    _ENGINE_REGISTRY.extend([
        ('tavily', _search_tavily),   # P4 (2026-04): IDC 友好 + 真实 URL + LLM-ready content
        ('bocha', _search_bocha),     # R8 (2026-05-07): 国内对位 Tavily, 数据合规, summary 字段
        ('serper', _search_serper),   # R6 (2026-04-28): Google SERP, $1/1k, 比 Tavily 便宜 10x
        ('valyu', _search_valyu),     # R6 (2026-04-28): LLM-native, 内置 query 重写 + rerank
        ('tinyfish', _search_tinyfish),
        ('bing', _search_bing),
        ('baidu', _search_baidu),
        ('sogou', _search_sogou),
        ('so360', _search_so360),
        ('duckduckgo', _search_ddg),
        ('yandex', _search_yandex),
        ('searxng', _search_searxng),
    ])


# P2.1 (2026-04, 用户反馈"搜索要全面准确"):
# 引擎并发数从 3 → 5, 跨语言混合 (中文 query 也带 1 个国际, 英文 query 也带 1 个国内),
# 既不漏海外信息也不漏中国权威源, 同时给"来源多样性 re-rank"提供更多候选.
#
# P4 (2026-04, Bug B 修复): tavily 在两个列表都置顶 — prod IDC 上反爬最稳,
# 返回真实可访问 URL + LLM-ready content. 健康度差时仍能 graceful degrade 到其他引擎.
#
# R6 (2026-04-28): serper 优先级与 tavily 并列 (都是 IDC 友好 API), 没配 key 时自动跳过
# R6 (2026-04-28, 用户裁定): valyu 加入首档与 tavily 并列 (LLM-native search,
#   内置 query 重写 + rerank, 中文召回质量与 Tavily 互补). 占用 _ZH 第二位 +
#   _EN 第二位; 没配 VALYU_API_KEY 时该引擎抛 _EngineError 自动跳过.
# 中文 query 调度: tavily + bocha + valyu + serper + bing
# R8 (2026-05-07): bocha 加进第 2 位 — 国内对位 Tavily, 数据合规.
# baidu 从 top-5 移除 — baidu.com/link 跳转壳 + 国内 IDC 反爬严重, 让位给 LLM-friendly API.
# (baidu 仍在 _ENGINE_REGISTRY, 通过 _FALLBACK_ENGINES 兜底)
_ZH_ENGINES = ('tavily', 'bocha', 'valyu', 'serper', 'bing')
# 英文 query 调度: serper + valyu + tavily + 国际 2
_EN_ENGINES = ('serper', 'valyu', 'tavily', 'duckduckgo', 'yandex')
# 当首选里某些引擎健康度差时, 从这里补 (so360 / sogou / searxng 是兜底中的兜底)
# R8 (2026-05-07): baidu 从 _ZH_ENGINES 移到这里 — 仍可用但优先级降到 fallback.
_FALLBACK_ENGINES = ('baidu', 'so360', 'yandex', 'searxng', 'sogou')

# 单次 execute() 实际并发的引擎数 (在 _ZH_ENGINES / _EN_ENGINES 里取前 N).
# 5 = 用户裁定的"全面"; 真正不健康的引擎被 _engine_score 压到列表后部,
# fallback 时仍能从 _FALLBACK_ENGINES 补.
_PARALLEL_ENGINES_N = 5


# 引擎健康度跟踪 — 与 SearxNG 实例那套同构, 5 min cooldown 后失败计数清零
_ENGINE_COOLDOWN_SEC = 300
_engine_health: dict[str, tuple[int, float]] = {}


def _engine_score(name: str) -> int:
    entry = _engine_health.get(name)
    if not entry:
        return 0
    fails, ts = entry
    if time.time() - ts > _ENGINE_COOLDOWN_SEC:
        return 0
    return fails


def _mark_engine_fail(name: str) -> None:
    """Increment fail count. P4 (2026-04-28 review fix): cooldown 过期时 reset 计数,
    跟 _mark_instance_fail 同构修复. 之前实现是无条件 fails+1, 跟"5 min cooldown 后
    失败计数清零"的 module 注释不一致 — 让"曾经失败的引擎"被永久比"全新引擎"严苛.
    """
    entry = _engine_health.get(name)
    if entry and time.time() - entry[1] > _ENGINE_COOLDOWN_SEC:
        fails = 0  # cooldown 过期视作首次失败
    else:
        fails = entry[0] if entry else 0
    _engine_health[name] = (fails + 1, time.time())


def _mark_engine_ok(name: str) -> None:
    _engine_health.pop(name, None)


# 域名权威度: 越小越权威 (用于 source_score 反向加分).
# 不在表里的域名落入默认 tier 4 (中等).
# 设计取舍: 这个表必然不全, 但作为"排序信号"够用 — 真权威的进 tier 0-2,
# 已知低质量进 tier 5-6, 其余默认 4. 用户可通过 .env 的 SEARCH_DOMAIN_TIERS 扩展
# (留给未来 P12, 当前先 hardcode).
_DOMAIN_TIER: dict[str, int] = {
    # tier 0 — 政府 / 部委 / 监管
    'gov.cn': 0, 'gov': 0, 'mil.cn': 0,
    # tier 1 — 学术与一手数据源
    'edu.cn': 1, 'edu': 1, 'arxiv.org': 1, 'wikipedia.org': 1,
    'github.com': 1,
    # tier 2 — 主流权威媒体 (中)
    'xinhuanet.com': 2, 'people.com.cn': 2, 'cctv.com': 2,
    'gmw.cn': 2, 'chinanews.com': 2,
    'cri.cn': 2,                     # 国际广播电台 (覆盖 news.cri.cn 等)
    'sina.cn': 2, 'sina.com.cn': 2,  # 新浪财经/新闻 (覆盖 cj.sina.cn / finance.sina.cn)
    'news.qq.com': 2,                # 腾讯新闻 (注意! 不能用 qq.com — 那会让 gamebbs.qq.com 等论坛错配)
    'caixin.com': 2,                 # 财新 (深度财经报道)
    # tier 2 — 主流权威媒体 (外)
    'reuters.com': 2, 'bloomberg.com': 2, 'wsj.com': 2,
    'nytimes.com': 2, 'ft.com': 2, 'theguardian.com': 2,
    'apnews.com': 2, 'bbc.com': 2, 'bbc.co.uk': 2,
    # tier 3 — 行业垂直 (中)
    'jiqizhixin.com': 3, 'qbitai.com': 3, 'leiphone.com': 3,
    'infoq.cn': 3, 'cyzone.cn': 3, '36kr.com': 3,
    'jiemian.com': 3,                # 界面新闻
    'yicai.com': 3,                  # 第一财经
    'cls.cn': 3,                     # 财联社
    'stcn.com': 3,                   # 证券时报网
    'eastmoney.com': 3,              # 东方财富
    'investing.com': 3,
    # tier 3 — 行业垂直 (外)
    'techcrunch.com': 3, 'theverge.com': 3, 'arstechnica.com': 3,
    'wired.com': 3, 'engadget.com': 3,
    # tier 4 — Q&A / 论坛 / 数据库 / 半 ugc (中等可信度)
    'zhihu.com': 4, 'stackoverflow.com': 4, 'reddit.com': 4,
    'medium.com': 4,
    'xueqiu.com': 4,                 # 雪球 (投资者社区, 半 ugc)
    'qcc.com': 4, 'qichacha.com': 4, # 企查查
    'tianyancha.com': 4,             # 天眼查
    'qizhidao.com': 4,               # 企知道
    'gongsi.com.cn': 4,              # 公司在线
    'baike.baidu.com': 4,            # 百度百科 (半 ugc, 不算权威)
    # tier 5 — 公众号 (常为转载)
    'mp.weixin.qq.com': 5,
    # tier 6 — 个人博客集散
    'csdn.net': 6, 'cnblogs.com': 6, 'jianshu.com': 6,
    'segmentfault.com': 6,
}
_DEFAULT_TIER = 4


def _domain_tier(host: str) -> int:
    h = (host or '').lower().strip()
    if not h:
        return 7  # 没 host = 极差
    if h in _DOMAIN_TIER:
        return _DOMAIN_TIER[h]
    # 后缀匹配: 'a.b.gov.cn' 后缀命中 'gov.cn'
    for suffix, tier in _DOMAIN_TIER.items():
        if '.' in suffix and h.endswith('.' + suffix):
            return tier
    return _DEFAULT_TIER


def _source_score(host: str, hit_count: int) -> float:
    """单条结果的相关度评分 — 越大越靠前.

    score = (8 - tier) + log(1 + hit_count) * 2
        - (8-tier): tier 0 给 8 分, tier 7 给 1 分; 权威加分
        - log(1+hits)*2: 多引擎都命中加分, 但凸性递减 (hit=2 → 1.39, hit=3 → 1.85)
    设计意图: 一个 tier-0 单引擎结果 (8 分) 优于 tier-4 三引擎结果 (4+1.85≈5.85),
            但同 tier 内多引擎命中明显优于单引擎.
    """
    return (8 - _domain_tier(host)) + math.log(1 + hit_count) * 2.0


def _is_chinese_query(q: str) -> bool:
    """CJK 字符比例 ≥ 30% 视为中文 query."""
    if not q:
        return True  # 空 query 默认走中文路径(本系统主用户中文)
    non_space = [c for c in q if not c.isspace()]
    if not non_space:
        return True
    cjk = sum(1 for c in non_space
              if '一' <= c <= '鿿' or '㐀' <= c <= '䶿')
    return (cjk / len(non_space)) >= 0.3


def _select_engines_for_query(query: str, prefer: str) -> list[tuple[str, callable]]:
    """选 N 个最合适的引擎并行. 返回 [(name, fn), ...].

    prefer 显式给定 → 只跑该引擎 (保留旧语义, 调用方明确想要某引擎结果)
    中文 query → _ZH_ENGINES (含国内 3 + 国际 2) 取前 N=5
    英文 query → _EN_ENGINES (含国际 3 + 国内 2) 取前 N=5

    P2.1 (2026-04 用户反馈"全面准确"): 跨语言混合避免漏掉对方语言圈的权威源.
    引擎按健康度排序, 失败计数高的被推到列表后部, 不会被选中.
    """
    by_name = dict(_ENGINE_REGISTRY)
    if prefer:
        if prefer not in by_name:
            return []
        return [(prefer, by_name[prefer])]

    primary = _ZH_ENGINES if _is_chinese_query(query) else _EN_ENGINES
    # 按健康度排 (低 fail count 优先), 同分随机 tiebreak
    sorted_primary = sorted(primary, key=lambda n: (_engine_score(n), random.random()))
    selected = list(sorted_primary)

    # 健康度极差 (>=3 次失败) 的引擎不应被选中 — 用 fallback 补
    bad_in_primary = [n for n in selected if _engine_score(n) >= 3]
    if bad_in_primary:
        # 把不健康的从 selected 移到末尾(优先级降低但不删, 因为可能 cooldown 后恢复)
        selected = [n for n in selected if n not in bad_in_primary] + bad_in_primary
        # 从 _FALLBACK_ENGINES 补健康的
        for fb in _FALLBACK_ENGINES:
            if fb not in selected and _engine_score(fb) < 3:
                # 插到 selected 的前部, 顶替不健康的
                insert_at = max(0, len(selected) - len(bad_in_primary))
                selected.insert(insert_at, fb)

    return [(n, by_name[n]) for n in selected[:_PARALLEL_ENGINES_N] if n in by_name]


# ─── P2.1 (2026-04): 来源多样性 re-rank ────────────────────────────────────


def _diversify_results(sorted_results: list[dict], max_per_type: int = 3) -> list[dict]:
    """按 source_type 多样性重排序后的结果列表.

    输入: 已按 source_score 降序排序的 results
    输出: 同一 source_type 最多 max_per_type 条进入"前段", 其余追加到末尾,
         保证 top K 不被单一类型(如全公众号 / 全 .gov.cn 子域名)占满.

    设计意图:
        即便 source_score 排前的全是 mp.weixin.qq.com (因为 hit_count 都 ≥3),
        也要在前 max_per_type 条之后强制让位给其它类型, 让模型看到来源多样性.
        这与 _OUTPUT_RULES "不允许 100% 全公众号"规则呼应 — 输出层面规则需要
        工具层提供"有多样性的候选"才能落地.

    Args:
        sorted_results: 已排序的 result 列表 (含 source_type 字段)
        max_per_type: 每种 source_type 的"前段配额". 默认 3.

    Returns:
        重排后的 result 列表. 不删任何条目, 只调整顺序.
    """
    type_counts: dict[str, int] = {}
    front: list[dict] = []
    overflow: list[dict] = []
    for r in sorted_results:
        t = r.get('source_type', 'unknown')
        if type_counts.get(t, 0) < max_per_type:
            front.append(r)
            type_counts[t] = type_counts.get(t, 0) + 1
        else:
            overflow.append(r)
    return front + overflow


# 部分引擎需要更长超时 — 例如 wechat 走 sogou 反爬 + real_url 解析, 比通用引擎慢一倍.
# 这里集中维护 per-engine 超时, 避免在每个调用点重复传参.
_PER_ENGINE_TIMEOUT_SEC: dict[str, float] = {
    'wechat': 22.0,    # sogou 反爬 + 4 路 real_url 解析
    'searxng': 18.0,   # 多实例兜底
    'tinyfish': 150.0,
}


async def _run_engine(name: str, fn: callable, query: str,
                       max_results: int, timeout_sec: float | None = None
                       ) -> tuple[str, list[dict], str | None]:
    """运行单个引擎. 返回 (name, results, error_or_None)。"""
    if timeout_sec is None:
        timeout_sec = _PER_ENGINE_TIMEOUT_SEC.get(name, 15.0)
    try:
        results = await asyncio.wait_for(fn(query, max_results), timeout=timeout_sec)
        if results:
            _mark_engine_ok(name)
            return (name, results, None)
        return (name, [], '空结果')
    except asyncio.TimeoutError:
        _mark_engine_fail(name)
        return (name, [], 'timeout')
    except _EngineError as e:
        _mark_engine_fail(name)
        return (name, [], str(e)[:80])
    except Exception as e:
        _mark_engine_fail(name)
        return (name, [], type(e).__name__)


def _merge_engine_results(
    engine_results: list[tuple[str, list[dict], str | None]],
) -> tuple[list[dict], list[str], dict[str, str]]:
    """合并 + 去重 + 评分排序.

    Returns:
        (merged_results, engines_used, errors_per_engine)
    """
    by_url: dict[str, dict] = {}
    engines_used: list[str] = []
    errors: dict[str, str] = {}

    for name, results, err in engine_results:
        if err:
            errors[name] = err
            continue
        engines_used.append(name)
        for r in results:
            url = (r.get('url') or '').strip()
            if not url or not url.startswith(('http://', 'https://')):
                continue
            slot = by_url.get(url)
            if slot:
                if name not in slot['_engines']:
                    slot['_engines'].append(name)
                # 缺字段补齐(同 URL 不同引擎的 snippet 可能互补, 取第一个非空)
                if not slot.get('snippet') and r.get('snippet'):
                    slot['snippet'] = r['snippet']
                if not slot.get('title') and r.get('title'):
                    slot['title'] = r['title']
            else:
                by_url[url] = {
                    'title': (r.get('title') or '')[:180],
                    'url': url,
                    'snippet': (r.get('snippet') or '')[:280],
                    'domain': (urlparse(url).hostname or '').lower(),
                    '_engines': [name],
                }

    # 计算 source_score + P3 evidence 字段, 整理输出格式
    # 延迟 import 避免在 web_search 加载时还没完成 _domain_tier 定义就被 evidence 调
    from .evidence import _SOURCE_TYPE_BY_TIER, compute_confidence
    out: list[dict] = []
    for item in by_url.values():
        engines = item['_engines']
        hit_count = len(engines)
        score = _source_score(item['domain'], hit_count)
        tier = _domain_tier(item['domain'])
        out.append({
            'title': item['title'],
            'url': item['url'],
            'snippet': item['snippet'],
            'domain': item['domain'],
            'engine': engines[0],          # 兼容旧字段(单个 engine, 取第一个命中)
            'engines': engines,             # 新字段: 所有命中引擎
            'hit_count': hit_count,         # 新字段: 多源命中数
            'source_score': round(score, 2),
            # P3 (2026-04) evidence-shaped 字段: 让 LLM 不必从 domain 字符串自己推断
            'source_type': _SOURCE_TYPE_BY_TIER.get(tier, 'unknown'),
            'confidence': compute_confidence(item['url'], hit_count),
        })

    # 排序: 主键 source_score 降序, 副键 title 字典序 (稳定排序避免随机扰动)
    out.sort(key=lambda r: (-r['source_score'], r['title']))
    return out, engines_used, errors


# P2.1.1 (2026-04, 用户裁定): 把 wechat_search 包装为"虚拟引擎",
# 中文 query 自动后台并发. 避免模型必须显式调两个工具才能拿到全局覆盖.
# 注意: 这里 import 是延迟到调用时, 避免模块加载顺序问题(wechat_search 不依赖 web_search,
# 反过来也不应在 import 时反依赖 wechat_search).
async def _wechat_as_engine(query: str, max_results: int) -> list[dict]:
    """wechat_search → web_search 引擎适配层.

    把 wechat_search 的结果转成 [{title, url, snippet}] 列表,
    使用 real_url 优先(真正的 mp.weixin.qq.com 文章页), 没有则用 sogou 跳转 url.
    被 _merge_engine_results 认作一个普通引擎, 走相同的去重 / source_score 排序.

    工具内部已有 20s 超时 + sogou 反爬重试; 外层 _run_engine 给它 22s 上限作为兜底.
    """
    from . import wechat_search as _ws  # 延迟 import 避免循环
    res = await _ws.execute(
        query=query,
        search_type='article',
        max_results=max_results,
        resolve_real_url=True,
    )
    if isinstance(res, dict) and res.get('error') and not res.get('results'):
        # 完全失败: 抛 _EngineError 让健康度计数 +1
        raise _EngineError(f'wechat: {str(res.get("error"))[:80]}')
    out: list[dict] = []
    for it in (res.get('results') or []):
        url = it.get('real_url') or it.get('url') or ''
        if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
            continue
        out.append({
            'title': (it.get('title') or '')[:180],
            'url': url,
            'snippet': (it.get('snippet') or '')[:280],
        })
    return out


async def execute(query: str, max_results: int = 8, prefer: str = '') -> dict:
    max_results = min(int(max_results or 8), 15)
    query = (query or '').strip()
    if not query:
        return {'error': '查询关键词为空', 'query': query}

    if not _ENGINE_REGISTRY:
        # 防御性: 如果模块顺序导致 _register_engines 没跑, 现场跑
        _register_engines()

    engines = _select_engines_for_query(query, prefer)
    if not engines:
        return {
            'error': f'未知引擎: {prefer}' if prefer else '无可用引擎',
            'query': query,
            'available': [n for n, _ in _ENGINE_REGISTRY],
        }

    # P2.1.1 (用户裁定 2026-04): 中文 query 自动并发 wechat_search 作为额外引擎,
    # 公众号结果直接合并进 web_search 的 results. 跳过条件:
    #   - prefer 显式指定其它引擎 (用户想要单一引擎结果, 不混入)
    #   - wechat 健康度极差 (>=3 fail in 5min)
    if not prefer and _is_chinese_query(query) and _engine_score('wechat') < 3:
        engines.append(('wechat', _wechat_as_engine))

    # 并行触发 — 任何引擎慢/失败不阻塞其他
    engine_results = await asyncio.gather(
        *(_run_engine(n, fn, query, max_results) for n, fn in engines),
        return_exceptions=False,
    )

    merged, engines_used, errors = _merge_engine_results(engine_results)

    if not merged:
        # 全部空: 走兜底 (尝试 _FALLBACK_ENGINES 里没用过的引擎)
        tried_names = {n for n, _, _ in engine_results}
        fallback_engines = [
            (n, dict(_ENGINE_REGISTRY)[n])
            for n in _FALLBACK_ENGINES
            if n not in tried_names and n in dict(_ENGINE_REGISTRY)
        ]
        if fallback_engines:
            fb_results = await asyncio.gather(
                *(_run_engine(n, fn, query, max_results) for n, fn in fallback_engines),
                return_exceptions=False,
            )
            merged_fb, used_fb, err_fb = _merge_engine_results(fb_results)
            merged.extend(merged_fb)
            engines_used.extend(used_fb)
            errors.update(err_fb)

    if not merged:
        err_summary = ' | '.join(f'{n}:{e}' for n, e in list(errors.items())[:6])
        return {
            'query': query,
            'engine': '',
            'engines_used': [],
            'count': 0,
            'results': [],
            'error': f'所有引擎都未返回结果 → {err_summary}' if err_summary else '所有引擎都未返回结果',
            'engines_tried': [n for n, _, _ in engine_results],
        }

    # P2.1 (2026-04): 来源多样性 re-rank — 同 source_type 最多 max_per_type 条进前段,
    # 防止 top-K 被单一类型(如全公众号 / 全 .gov.cn 子域名)占满, 落地"来源多样性铁律".
    # 在 max_results 截断之前 re-rank, 这样多样化后的前段一定进入返回结果.
    merged = _diversify_results(merged, max_per_type=3)

    final_results = merged[:max_results]

    # P4 (2026-04, Bug B 修复): 结果质量提示.
    # 当 top-K 中 (a) 不可访问跳转链接 (sogou.com 自身) 或 (b) confidence='low'
    # 占比 ≥ 70% 时, 给 LLM 一个明确的"质量警告"信号, 让它知道结果不可靠 →
    # 调用方可以选择换关键词重搜, 或显式声明信息来源不充分.
    quality_hint = _compute_quality_hint(final_results)

    return {
        'query': query,
        'engine': engines_used[0] if engines_used else '',  # 兼容旧字段
        'engines_used': engines_used,                        # 新字段
        'count': len(final_results),
        'results': final_results,
        # errors 只在有引擎失败时返回, 避免成功 case 的 result 多一个空字段
        **({'engine_errors': errors} if errors else {}),
        **({'result_quality_hint': quality_hint} if quality_hint else {}),
    }


def _compute_quality_hint(results: list[dict]) -> str:
    """检查 results 列表的质量, 返回 LLM 可读的 hint 字符串 (空字符串=无问题).

    触发条件:
      - sogou 跳转链接 (domain == 'www.sogou.com') 占比 ≥ 70%
        → 提示 "结果以搜狗跳转链接为主, URL 不可直接 fetch_url"
      - low confidence 占比 ≥ 70% (含上面的)
        → 提示 "结果可信度普遍低, 建议加更具体关键词重搜或显式 fetch_url 验证"
      - 结果数 < 3 → 不评估 (样本太小)
    """
    if len(results) < 3:
        return ''
    sogou_redirect_count = sum(
        1 for r in results
        if r.get('domain') == 'www.sogou.com'
    )
    low_conf_count = sum(
        1 for r in results
        if r.get('confidence') == 'low'
    )
    n = len(results)
    sogou_ratio = sogou_redirect_count / n
    low_ratio = low_conf_count / n

    hints: list[str] = []
    if sogou_ratio >= 0.7:
        hints.append(
            f'⚠️ {sogou_redirect_count}/{n} 条结果是 www.sogou.com/link 跳转链接, '
            '这些 URL 不能直接 fetch_url 访问, 只能用 snippet'
        )
    if low_ratio >= 0.7 and sogou_ratio < 0.7:  # 避免双重提示
        hints.append(
            f'⚠️ {low_conf_count}/{n} 条结果 confidence=low (来源权威度不足), '
            '若需准确事实建议: 加更具体关键词重搜 / 显式 fetch_url 高 confidence 的源 / '
            '不要直接复述 snippet 文字'
        )
    return ' | '.join(hints)


class _EngineError(Exception):
    pass


_MAX_HTML_BYTES = 1_500_000  # 1.5 MB — protects regex parsers from ReDoS / memory blow-up

# R6 (2026-04-28): curl_cffi 带 TLS+HTTP/2 浏览器指纹伪装, 绕开基于指纹的反爬
# (百度/搜狗/360 反爬主要看 TLS ClientHello 指纹, 不是 IP).
# 实测: httpx → 403 Forbidden / 验证码 → curl_cffi impersonate=chrome124 → 200 OK
# Failback: 如果 curl_cffi import 失败 (装包问题等), 退回原 httpx.
try:
    from curl_cffi.requests import AsyncSession as _CurlSession
    _HAS_CURL_CFFI = True
except ImportError:
    _CurlSession = None
    _HAS_CURL_CFFI = False

# curl_cffi 0.7.3 支持的浏览器指纹列表 (实测, 见 BrowserType enum), 随机选避免单一指纹被识别.
# 不要写不在此列表里的版本 (如 chrome131 / firefox133), 会抛 ImpersonateError fallback 到 httpx.
_CURL_IMPERSONATE_POOL = [
    'chrome124',     # 最新 stable Chrome
    'chrome123',
    'chrome120',
    'chrome119',
    'edge101',       # 最新 Edge
    'safari17_0',
]

# R6 (2026-04-28): jhao104/proxy_pool 集成 — 部署到 :5010 后, 反爬触发时自动换代理 IP 重试
# 部署: docker-compose -f deploy/docker-compose.scrape-stack.yml up -d
# 配置: 在 backend/.env 设 PROXY_POOL_URL=http://127.0.0.1:5010
# 不配置 PROXY_POOL_URL 时此功能自动禁用, _fetch_html 行为同 R6 之前.
_PROXY_POOL_URL = os.environ.get('PROXY_POOL_URL', '').strip().rstrip('/')
_PROXY_POOL_TIMEOUT = 5  # proxy_pool API 应该秒回, 太久就跳过


async def _get_proxy_from_pool() -> str | None:
    """从 jhao104/proxy_pool 拿一个 https 代理 IP. 失败返 None."""
    if not _PROXY_POOL_URL:
        return None
    try:
        async with httpx.AsyncClient(timeout=_PROXY_POOL_TIMEOUT) as c:
            r = await c.get(f'{_PROXY_POOL_URL}/get/?type=https')
        if r.status_code != 200:
            return None
        data = r.json()
        proxy = data.get('proxy') if isinstance(data, dict) else None
        if not proxy or not isinstance(proxy, str):
            return None
        # proxy_pool 返回 "host:port" 格式, 加 http:// 前缀
        if not proxy.startswith(('http://', 'https://')):
            proxy = f'http://{proxy}'
        return proxy
    except Exception:
        return None


async def _delete_proxy_from_pool(proxy: str) -> None:
    """通知 proxy_pool 删掉某个失败的代理 (它会清出池子, 不再分发)."""
    if not _PROXY_POOL_URL or not proxy:
        return
    # proxy_pool /delete API 期望 host:port 格式 (无 scheme)
    bare = proxy.replace('http://', '').replace('https://', '')
    try:
        async with httpx.AsyncClient(timeout=_PROXY_POOL_TIMEOUT) as c:
            await c.get(f'{_PROXY_POOL_URL}/delete/?proxy={bare}')
    except Exception:
        pass


async def _fetch_with_curl_cffi(
    url: str,
    headers: dict,
    cookies: dict,
    timeout: int,
    proxy: str | None = None,
) -> str:
    """单次 curl_cffi 抓取 (TLS 指纹伪装 + 可选代理). 内部 helper."""
    impersonate = random.choice(_CURL_IMPERSONATE_POOL)
    proxies = {'http': proxy, 'https': proxy} if proxy else None
    async with _CurlSession(impersonate=impersonate) as session:
        r = await session.get(
            url,
            headers=headers,
            cookies=cookies,
            timeout=timeout,
            allow_redirects=True,
            proxies=proxies,
        )
        status = r.status_code
        if status == 202:
            raise _EngineError('HTTP 202 (限流/验证码)')
        if status == 429:
            raise _EngineError('HTTP 429 (Too Many Requests)')
        if status >= 400:
            raise _EngineError(f'HTTP {status}')
        text = r.text
        if len(text) > _MAX_HTML_BYTES:
            text = text[:_MAX_HTML_BYTES]
        return text


async def _fetch_html(url: str, timeout: int = 20, cookies: dict | None = None) -> str:
    """抓 HTML.

    R6 (2026-04-28) 三级 fallback 策略:
      1. curl_cffi 直连 (TLS 浏览器指纹伪装) — 解决基于指纹的反爬 (90% case)
      2. curl_cffi + proxy_pool 代理 (如果配置了 PROXY_POOL_URL) — 解决 IP 黑名单 (5%)
      3. httpx 直连 (Python 默认 TLS) — curl_cffi 装载失败时的兜底 (5%)
    """
    headers = {
        'User-Agent': random.choice(UA_POOL),
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Accept-Encoding': 'gzip, deflate, br',
        'Cache-Control': 'no-cache',
        'Upgrade-Insecure-Requests': '1',
    }
    cookies_dict = cookies or {}

    # ── Tier 1: curl_cffi 直连 (90% 场景) ──
    if _HAS_CURL_CFFI:
        try:
            return await _fetch_with_curl_cffi(url, headers, cookies_dict, timeout)
        except _EngineError as engine_err:
            # 反爬触发 (HTTP 202/429/4xx). 如果配了 proxy_pool, 进 Tier 2 重试
            if _PROXY_POOL_URL:
                proxy = await _get_proxy_from_pool()
                if proxy:
                    print(f'[web_search:_fetch_html] {engine_err}, retrying with proxy {proxy}',
                          flush=True)
                    try:
                        return await _fetch_with_curl_cffi(
                            url, headers, cookies_dict, timeout, proxy=proxy,
                        )
                    except _EngineError:
                        # 该代理也被反爬 → 删除后让上层抛
                        await _delete_proxy_from_pool(proxy)
                        raise
                    except Exception as e:
                        await _delete_proxy_from_pool(proxy)
                        print(f'[web_search:_fetch_html] proxy {proxy} failed ({type(e).__name__})',
                              flush=True)
            raise  # 没 proxy 池 / 代理也被反爬 → 抛给上层 _run_engine 计 fail
        except Exception as e:
            # curl_cffi 偶尔崩 (SSL 握手失败等), 走 Tier 3 httpx fallback
            print(f'[web_search:_fetch_html] curl_cffi failed ({type(e).__name__}: {e}), '
                  f'fallback to httpx', flush=True)

    # ── Tier 3: httpx 直连兜底 (curl_cffi 不可用时) ──
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True,
                                  headers=headers, cookies=cookies_dict) as c:
        r = await c.get(url)
        if r.status_code == 202:
            raise _EngineError('HTTP 202 (限流/验证码)')
        if r.status_code == 429:
            raise _EngineError('HTTP 429 (Too Many Requests)')
        if r.status_code >= 400:
            raise _EngineError(f'HTTP {r.status_code}')
        text = r.text
        if len(text) > _MAX_HTML_BYTES:
            text = text[:_MAX_HTML_BYTES]
        return text


def _strip(html: str) -> str:
    return re.sub(r'<[^>]+>', '', html)


def _clean(html: str) -> str:
    return _strip(unescape(html)).strip()


# ─────── Tavily AI Search API ───────
# P4 (2026-04, Bug B): prod IDC IP 上唯一稳定且返回真实可访问 URL + LLM-ready content 的引擎.
# 免费层 1000 query/月, 邮箱注册无需信用卡 (这点比 Brave 友好).
# 申请 key: https://tavily.com (注册后 Dashboard 显示, 格式 tvly-XXX).
#
# R9 (2026-05-07): 多 key 池 + 自动轮换. 单 key 月底配额 (432) 用尽时整个引擎
# 之前是 hard-fail, 切到 _engine_health cooldown 也无济于事 — quota 错误不会随
# 时间自愈, 只能切下一个 key. 现在按 key 索引各自维护健康度, 432/433 立即切下个,
# 池子全死才抛 _EngineError 让 _run_engine 计入引擎级 cooldown.
#
# .env 配置:
#   TAVILY_API_KEY=tvly-xxx          # 主 key (legacy 兼容; 也可单独使用)
#   TAVILY_API_KEY_2=tvly-yyy        # 备用 1
#   TAVILY_API_KEY_3=tvly-zzz        # 备用 2 (...更多用 _4 / _5 ...)
#   # 或一行 csv:
#   TAVILY_API_KEYS=tvly-aaa,tvly-bbb,tvly-ccc
# 没配 key 时 _search_tavily 抛 _EngineError 'TAVILY_API_KEY 未配置 (.env)'.

_TAVILY_ENDPOINT = 'https://api.tavily.com/search'

# Per-key 健康度: {api_key: (cooldown_until_ts, last_status_code)}
# 进程重启清零 — 重启即视为给所有 key 一次重试机会.
_TAVILY_KEY_HEALTH: dict[str, tuple[float, int]] = {}

# Cooldown 时长按错误类型分级. quota 错误最长 (24h, 等下月配额刷新或升级 plan);
# 其他错误较短让恢复时间快. 数字够大覆盖典型故障窗口, 又不至于在 plan 升级后
# 还卡着不让用 (24h 是上限).
_TAVILY_COOLDOWN_BY_STATUS = {
    432: 86400,  # 月配额耗尽 — 等下月 (实际可能等更短, 但 plan 升级后下次调用会清掉)
    433: 86400,  # PayGo 用尽
    401: 3600,   # key 无效 — 给管理员 1h 改正
    429: 60,     # 限频 — 短间隔后再试
}
_TAVILY_COOLDOWN_DEFAULT = 30  # 5xx / 网络错误 / 其它 4xx


def _load_tavily_keys() -> list[str]:
    """收集 Tavily API key 池. 顺序: TAVILY_API_KEY → TAVILY_API_KEYS (csv) →
    TAVILY_API_KEY_2..N. 去重保序, 过滤空白."""
    pool: list[str] = []
    seen: set[str] = set()

    def _add(k: str) -> None:
        k = (k or '').strip()
        if k and k not in seen:
            pool.append(k)
            seen.add(k)

    _add(os.environ.get('TAVILY_API_KEY', ''))
    csv = os.environ.get('TAVILY_API_KEYS', '').strip()
    if csv:
        for k in csv.split(','):
            _add(k)
    # 数字编号 _2 ... _16 (上限 16 — 真实场景顶天 5-6 个, 16 给运维操作余地)
    for i in range(2, 17):
        _add(os.environ.get(f'TAVILY_API_KEY_{i}', ''))
    return pool


def _is_tavily_key_in_cooldown(key: str) -> bool:
    entry = _TAVILY_KEY_HEALTH.get(key)
    if not entry:
        return False
    cooldown_until, _ = entry
    return time.time() < cooldown_until


def _mark_tavily_key_fail(key: str, status_code: int) -> None:
    cd = _TAVILY_COOLDOWN_BY_STATUS.get(status_code, _TAVILY_COOLDOWN_DEFAULT)
    _TAVILY_KEY_HEALTH[key] = (time.time() + cd, status_code)


def _mark_tavily_key_ok(key: str) -> None:
    _TAVILY_KEY_HEALTH.pop(key, None)


def _redact_tavily_key(key: str) -> str:
    if not key:
        return '(empty)'
    if len(key) <= 12:
        return key[:4] + '***'
    return f'{key[:8]}…{key[-4:]}'


async def _search_tavily(query: str, max_results: int) -> list[dict]:
    """Tavily AI Search — 专为 LLM/RAG 设计, IDC 友好, URL 直达目标站.

    R9 (2026-05-07): 池化调用 — 顺序试 _load_tavily_keys() 返回的每个 key,
    跳过 cooldown 内的; 收到 432/433 立即标记长 cooldown 并切下一个; 全池失败
    才抛 _EngineError. 详见上面 'R9 多 key 池' 注释段.

    错误处理 (per Tavily docs):
      - 401: api_key 无效 → 当前 key 长 cooldown, 切下一个
      - 429: 限频 → 当前 key 短 cooldown, 切下一个
      - 432: 月配额 (1000) 用尽 → 当前 key 24h cooldown, 切下一个
      - 433: PayGo 用尽 → 同上
      - 5xx / 网络错误: 当前 key 短 cooldown, 切下一个
      - 全池都不可用 → 抛 _EngineError 让引擎级 cooldown 兜底
    """
    keys = _load_tavily_keys()
    if not keys:
        raise _EngineError('TAVILY_API_KEY 未配置 (.env)')

    body_template = {
        'query': query,
        'search_depth': 'basic',  # 省 quota: 1 credit/call vs advanced 2 credits/call
        'max_results': min(max(int(max_results), 1), 20),  # Tavily max 20
        'topic': 'general',
        'include_answer': False,    # 我们自己生成回答, 不要 Tavily 的 LLM 摘要
        'include_images': False,
        'include_raw_content': False,
    }

    last_err = ''
    tried = 0
    skipped_in_cooldown: list[str] = []

    async with httpx.AsyncClient(timeout=15) as client:
        for key in keys:
            if _is_tavily_key_in_cooldown(key):
                skipped_in_cooldown.append(_redact_tavily_key(key))
                continue
            tried += 1
            body = {'api_key': key, **body_template}
            try:
                r = await client.post(_TAVILY_ENDPOINT, json=body)
            except httpx.RequestError as e:
                _mark_tavily_key_fail(key, 0)  # 0 = 网络错误, 走默认短 cooldown
                last_err = f'{_redact_tavily_key(key)} 网络错误: {type(e).__name__}: {str(e)[:80]}'
                continue

            if r.status_code in (401, 429, 432, 433) or r.status_code >= 500:
                _mark_tavily_key_fail(key, r.status_code)
                last_err = f'{_redact_tavily_key(key)} HTTP {r.status_code}: {r.text[:120]}'
                continue
            if r.status_code >= 400:
                # 其它 4xx (如 400 bad request) — 通常不是 key 的问题, 短 cooldown 后让其它 key 也试,
                # 万一是 query 触发的所有 key 都会同样失败, 池子轮空抛错走引擎级 cooldown.
                _mark_tavily_key_fail(key, r.status_code)
                last_err = f'{_redact_tavily_key(key)} HTTP {r.status_code}: {r.text[:120]}'
                continue

            try:
                data = r.json()
            except ValueError:
                _mark_tavily_key_fail(key, 0)
                last_err = f'{_redact_tavily_key(key)} 非 JSON: {r.text[:120]}'
                continue

            # 成功: 清掉该 key 的 cooldown 标记, 解析返回
            _mark_tavily_key_ok(key)
            items = (data or {}).get('results') or []
            results: list[dict] = []
            for it in items[:max_results]:
                url_ = (it.get('url') or '').strip()
                if not url_ or not url_.startswith(('http://', 'https://')):
                    continue
                title = (it.get('title') or '').strip()
                if not title:
                    continue
                # Tavily content 字段是 LLM-ready 长 snippet, 截到 280 字与其他引擎对齐
                results.append({
                    'title': title[:180],
                    'url': url_,
                    'snippet': (it.get('content') or '').strip()[:280],
                })
            return results

    # 走到这里 = 池子里没一个 key 能成功
    if tried == 0 and skipped_in_cooldown:
        raise _EngineError(
            f'Tavily 池子 {len(keys)} 个 key 全在 cooldown 内: {",".join(skipped_in_cooldown)}'
        )
    raise _EngineError(
        f'Tavily 池子 {len(keys)} 个 key 全失败 (试 {tried} 个); 末次错误: {last_err}'
    )


# ─────── Bocha (国内对位 Tavily 的 LLM-friendly 搜索 API) ───────
# R8 (2026-05-07): 国内 IDC 反爬基础设施第二条腿. Tavily 海外 API 偶发不稳/超
# 配额时, Bocha 是国内合规备份. 核心价值跟 Tavily 一样: 数据合规, 真实直达 URL,
# summary 字段是 LLM-ready 长摘要.
#
# 申请 key: https://open.bochaai.com/api-keys (微信扫码登录).
# 注册即用, 无需信用卡, 个人开发者免费额度参见官网公告.
# 格式: 一般是 sk- 开头的若干字节字符串.
#
# 配置: 在 backend/.env 写 BOCHA_API_KEY=sk-xxx
# 没配时 _search_bocha 抛 _EngineError, 健康度计数 → cooldown 后再试.

_BOCHA_ENDPOINT = 'https://api.bochaai.com/v1/web-search'


async def _search_bocha(query: str, max_results: int) -> list[dict]:
    """Bocha Web Search API — 国内对位 Tavily 的 LLM-native 搜索.

    平替 Bing Web Search API (响应字段也对齐 Bing): data.webPages.value[].name/url/
    snippet/summary. summary 字段是 250-500 字 LLM-ready 长摘要 (跟 Tavily content
    字段对齐). URL 都是真实直达, IDC 友好, 不存在 baidu.com/link 这种跳转壳.

    错误处理:
      - 401: api_key 无效 → 抛 _EngineError
      - 402/403: 配额耗尽 / 未付款 → 抛 _EngineError 提示用户充值
      - 429: 限频 → 抛 _EngineError
      - 5xx: Bocha 服务端故障 → 抛 _EngineError
      - key 未配 → 抛 _EngineError
    """
    api_key = os.environ.get('BOCHA_API_KEY', '').strip()
    if not api_key:
        raise _EngineError('BOCHA_API_KEY 未配置 (.env)')

    body = {
        'query': query,
        'freshness': 'noLimit',  # noLimit / oneDay / oneWeek / oneMonth / oneYear
        'summary': True,         # 长摘要, 跟 Tavily content 对齐
        'count': min(max(int(max_results), 1), 50),  # Bocha 上限 50
    }
    headers = {
        'Authorization': f'Bearer {api_key}',
        'Content-Type': 'application/json',
    }

    async with httpx.AsyncClient(timeout=15) as client:
        try:
            r = await client.post(_BOCHA_ENDPOINT, json=body, headers=headers)
        except httpx.RequestError as e:
            raise _EngineError(f'Bocha 网络错误: {type(e).__name__}: {str(e)[:80]}')

    if r.status_code == 401:
        raise _EngineError('Bocha 401 (api_key 无效)')
    if r.status_code in (402, 403):
        raise _EngineError(f'Bocha {r.status_code} (配额耗尽 / 未付款, 充值: open.bochaai.com)')
    if r.status_code == 429:
        raise _EngineError('Bocha 429 (限频)')
    if r.status_code >= 400:
        raise _EngineError(f'Bocha HTTP {r.status_code}: {r.text[:160]}')

    try:
        data = r.json()
    except ValueError:
        raise _EngineError(f'Bocha 非 JSON: {r.text[:160]}')

    # Bocha 响应结构 (跟 Bing API 对齐):
    # { "code": 200, "msg": "success", "data": {
    #     "webPages": { "value": [ {"name", "url", "snippet", "summary"}, ... ] },
    #     ... (images / videos 我们暂不解析)
    # }}
    # 防御性提取: 多种可能的嵌套路径都试 (api 版本变了不至于全 0).
    inner = data
    if isinstance(inner.get('data'), dict):
        inner = inner['data']
    items = []
    if isinstance(inner.get('webPages'), dict):
        items = inner['webPages'].get('value') or []
    elif isinstance(inner.get('results'), list):
        items = inner['results']
    elif isinstance(inner.get('value'), list):
        items = inner['value']

    results: list[dict] = []
    for it in items[:max_results]:
        if not isinstance(it, dict):
            continue
        url_ = (it.get('url') or it.get('displayUrl') or '').strip()
        if not url_ or not url_.startswith(('http://', 'https://')):
            continue
        title = (it.get('name') or it.get('title') or '').strip()
        if not title:
            continue
        # Bocha summary 字段优先 (LLM-ready 长摘要), 退而求其次 snippet.
        snippet = (it.get('summary') or it.get('snippet') or '').strip()
        results.append({
            'title': title[:180],
            'url': url_,
            'snippet': snippet[:280],
        })
    return results


# ─────── Serper.dev (Google SERP API, 价格最便宜的方案) ───────
# R6 (2026-04-28): 加 Serper.dev 作为 Tavily 的高性价比替代/补充
#   - 价格: $1 / 1000 次 (Tavily $9.6/1000, Brave $5/1000, SerpAPI $50/1000)
#   - 注册 https://serper.dev 送 2500 次免费试用 (无需信用卡)
#   - 数据源: Google 实时 SERP, 国际信息最全
#   - IDC 友好: 标准 REST API, 不会反爬
#
# 配置: 在 backend/.env 里写 SERPER_API_KEY=xxx
# 没配时 _search_serper 抛 _EngineError, 不影响其他引擎.

_SERPER_ENDPOINT = 'https://google.serper.dev/search'
_SERPER_KEY_HEALTH: dict[str, tuple[float, int]] = {}
_SERPER_COOLDOWN_BY_STATUS = {
    401: 3600,
    403: 3600,
    429: 60,
}
_SERPER_COOLDOWN_DEFAULT = 30


def _load_serper_keys() -> list[str]:
    pool: list[str] = []
    seen: set[str] = set()

    def _add(k: str) -> None:
        k = (k or '').strip()
        if k and k not in seen:
            pool.append(k)
            seen.add(k)

    _add(os.environ.get('SERPER_API_KEY', ''))
    csv = os.environ.get('SERPER_API_KEYS', '').strip()
    if csv:
        for k in csv.split(','):
            _add(k)
    for i in range(2, 17):
        _add(os.environ.get(f'SERPER_API_KEY_{i}', ''))
    return pool


def _is_serper_key_in_cooldown(key: str) -> bool:
    entry = _SERPER_KEY_HEALTH.get(key)
    if not entry:
        return False
    cooldown_until, _ = entry
    return time.time() < cooldown_until


def _mark_serper_key_fail(key: str, status_code: int) -> None:
    cd = _SERPER_COOLDOWN_BY_STATUS.get(status_code, _SERPER_COOLDOWN_DEFAULT)
    _SERPER_KEY_HEALTH[key] = (time.time() + cd, status_code)


def _mark_serper_key_ok(key: str) -> None:
    _SERPER_KEY_HEALTH.pop(key, None)


def _redact_serper_key(key: str) -> str:
    if not key:
        return '(empty)'
    if len(key) <= 12:
        return key[:4] + '***'
    return f'{key[:8]}…{key[-4:]}'


async def _search_serper(query: str, max_results: int) -> list[dict]:
    """Serper.dev — Google SERP API, $1/1000 次 (最便宜).

    返回 organic[].title/link/snippet/date, 与 Tavily 类似但来自 Google 索引.
    比 Tavily 在国际信息上更全 (特别是技术/学术/海外公司).

    错误处理:
      - 401/403: api_key 无效
      - 429: 限频
      - 5xx: Serper 服务端故障
      - key 未配: 抛 _EngineError (健康度计数 → cooldown)
    """
    keys = _load_serper_keys()
    if not keys:
        raise _EngineError('SERPER_API_KEY 未配置 (.env)')

    body = {
        'q': query,
        'num': min(max(int(max_results), 1), 20),
        'gl': 'cn',  # geo location: 优先中国相关结果
        'hl': 'zh-cn',  # 界面语言
    }
    last_err = ''
    tried = 0
    skipped_in_cooldown: list[str] = []

    async with httpx.AsyncClient(timeout=15) as client:
        for api_key in keys:
            if _is_serper_key_in_cooldown(api_key):
                skipped_in_cooldown.append(_redact_serper_key(api_key))
                continue
            tried += 1
            headers = {
                'X-API-KEY': api_key,
                'Content-Type': 'application/json',
            }
            try:
                r = await client.post(_SERPER_ENDPOINT, json=body, headers=headers)
            except httpx.RequestError as e:
                _mark_serper_key_fail(api_key, 0)
                last_err = f'{_redact_serper_key(api_key)} 网络错误: {type(e).__name__}: {str(e)[:80]}'
                continue

            if r.status_code in (401, 403, 429) or r.status_code >= 500:
                _mark_serper_key_fail(api_key, r.status_code)
                last_err = f'{_redact_serper_key(api_key)} HTTP {r.status_code}: {r.text[:120]}'
                continue
            if r.status_code >= 400:
                _mark_serper_key_fail(api_key, r.status_code)
                last_err = f'{_redact_serper_key(api_key)} HTTP {r.status_code}: {r.text[:120]}'
                continue

            try:
                data = r.json()
            except ValueError:
                _mark_serper_key_fail(api_key, 0)
                last_err = f'{_redact_serper_key(api_key)} 非 JSON: {r.text[:120]}'
                continue

            _mark_serper_key_ok(api_key)
            items = (data or {}).get('organic') or []
            results: list[dict] = []
            for it in items[:max_results]:
                url_ = (it.get('link') or '').strip()
                if not url_ or not url_.startswith(('http://', 'https://')):
                    continue
                title = (it.get('title') or '').strip()
                if not title:
                    continue
                snippet = (it.get('snippet') or '').strip()
                date = (it.get('date') or '').strip()
                if date:
                    snippet = f'{snippet} ({date})'
                results.append({
                    'title': title[:180],
                    'url': url_,
                    'snippet': snippet[:280],
                })
            return results

    if tried == 0 and skipped_in_cooldown:
        raise _EngineError(
            f'Serper 池子 {len(keys)} 个 key 全在 cooldown 内: {",".join(skipped_in_cooldown)}'
        )
    raise _EngineError(
        f'Serper 池子 {len(keys)} 个 key 全失败 (试 {tried} 个); 末次错误: {last_err}'
    )


# ─────── Valyu AI Search ───────
# R6 (2026-04-28): 加 Valyu 作为第三个 LLM-native search API.
# Valyu 与 Tavily/Serper 的差异化定位:
#   - Tavily : LLM-ready content snippet, 偏综合 SERP, $9.6/1k
#   - Serper : Google 原始 SERP, 国际信息全, $1/1k
#   - Valyu  : 默认走"内置 LLM 重写 + rerank", 关掉 fast_mode 时召回更准;
#              支持 included_sources 白名单 (比 site: 限定更精确, 不会被引擎自由发挥);
#              支持 start_date/end_date 时间窗 (政策类时效查询利器);
#              支持 relevance_threshold 阈值过滤低相关结果.
# 价格档位以 Plan 为准 (注册 https://valyu.ai), 免费层够日常验证.
#
# 配置: 在 backend/.env 写 VALYU_API_KEY=val_xxx
# 没配时 _search_valyu 抛 _EngineError, 不影响其他引擎.

_VALYU_ENDPOINT = 'https://api.valyu.ai/v1/search'


async def _search_valyu(query: str, max_results: int) -> list[dict]:
    """Valyu AI Search — LLM-native, 内置 query 重写 + rerank.

    与 Tavily 的两个关键差异:
      1. 默认 LLM 重写 query (fast_mode=False), 模糊查询召回更准;
         我们走默认路径让 Valyu 帮 LLM 优化 query.
      2. 返回字段是 results[].title/url/content (LLM-ready snippet).

    与 Serper 的差异:
      - Serper 给原始 Google SERP, Valyu 给重写后的语义检索结果.
      - 中文 query 上 Valyu 优势更明显 (Serper 偏国际).

    错误码 (per Valyu docs):
      - 401: api_key 无效
      - 402: 余额不足 (PayGo 用尽)
      - 403: 权限拒绝
      - 429: 限频 (响应头带 Retry-After / X-RateLimit-Reset)
      - 5xx: 服务端故障
      - key 未配: 抛 _EngineError (健康度计数 → cooldown)
    """
    api_key = os.environ.get('VALYU_API_KEY', '').strip()
    if not api_key:
        raise _EngineError('VALYU_API_KEY 未配置 (.env)')

    body = {
        'query': query,
        # Valyu max 20, 跟 Tavily 对齐. 默认 5 太少, 给 max(1, max_results)
        'max_num_results': min(max(int(max_results), 1), 20),
        # fast_mode=False (默认) 让 Valyu 跑 LLM query 重写 + rerank, 召回更准.
        # 真要省 quota / 求低延迟可以 toggle 这里, 但 R6 的瓶颈是召回质量不是延迟.
        'fast_mode': False,
    }
    headers = {
        'x-api-key': api_key,
        'Content-Type': 'application/json',
    }

    async with httpx.AsyncClient(timeout=20) as client:
        try:
            r = await client.post(_VALYU_ENDPOINT, json=body, headers=headers)
        except httpx.RequestError as e:
            raise _EngineError(f'Valyu 网络错误: {type(e).__name__}: {str(e)[:80]}')

    if r.status_code == 401:
        raise _EngineError('Valyu 401 (api_key 无效)')
    if r.status_code == 402:
        raise _EngineError('Valyu 402 (余额不足, 充值或等下个计费周期)')
    if r.status_code == 403:
        raise _EngineError('Valyu 403 (权限拒绝, 检查 plan 是否含 search 权限)')
    if r.status_code == 429:
        retry = r.headers.get('Retry-After', '?')
        raise _EngineError(f'Valyu 429 (限频, Retry-After={retry}s)')
    if r.status_code >= 400:
        raise _EngineError(f'Valyu HTTP {r.status_code}: {r.text[:160]}')

    try:
        data = r.json()
    except ValueError:
        raise _EngineError(f'Valyu 非 JSON: {r.text[:160]}')

    # Valyu 的返回 envelope: {success, error, tx_id, query, results: [...]}
    # success=False 时 error 字段说明原因 (e.g., "no results found").
    if isinstance(data, dict) and data.get('success') is False:
        err_msg = (data.get('error') or '未知错误')[:120]
        raise _EngineError(f'Valyu success=False: {err_msg}')

    items = (data or {}).get('results') or []
    results: list[dict] = []
    for it in items[:max_results]:
        url_ = (it.get('url') or '').strip()
        if not url_ or not url_.startswith(('http://', 'https://')):
            continue
        title = (it.get('title') or '').strip()
        if not title:
            continue
        # Valyu 的 content 字段是 LLM-ready snippet (250-500 字), 截到 280 与其他引擎对齐
        results.append({
            'title': title[:180],
            'url': url_,
            'snippet': (it.get('content') or '').strip()[:280],
        })
    return results


# ─────── Bing (cn) ───────
async def _search_bing(query: str, max_results: int) -> list[dict]:
    url = f'https://cn.bing.com/search?q={quote_plus(query)}&setlang=zh-CN&cc=cn'
    html = await _fetch_html(url)
    results = []
    for block in re.finditer(r'<li class="b_algo"[^>]*>(.*?)</li>', html, re.DOTALL):
        b = block.group(1)
        a = re.search(r'<h2[^>]*>.*?<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', b, re.DOTALL)
        if not a:
            continue
        url_, title_html = a.group(1), a.group(2)
        sn = re.search(r'<p[^>]*>(.*?)</p>', b, re.DOTALL)
        snippet_html = sn.group(1) if sn else ''
        title = _clean(title_html)
        snippet = _clean(snippet_html)
        if url_ and title:
            results.append({'title': title[:180], 'url': url_, 'snippet': snippet[:280]})
        if len(results) >= max_results:
            break
    return results


# ─────── Baidu ───────
async def _resolve_baidu_real_url(client: httpx.AsyncClient, baidu_link: str) -> str:
    """从 baidu.com/link?url=... 跳转 URL 拿到真实目标 URL.

    实现: HEAD 请求 + 不跟随重定向, 从 Location 头取真实 URL.
    Baidu 对搜索结果做了 302 跳转混淆 (跟 sogou.com/link 同款), 不解析的话
    evidence 里都是 baidu.com/link?url=... 跳转壳, fetch_url 反爬命中率高.

    失败 (网络错 / 非 3xx / Location 缺失) 返回空字符串, 调用方继续用原 baidu URL.
    """
    try:
        r = await client.head(baidu_link, follow_redirects=False, timeout=5.0)
    except (httpx.HTTPError, OSError):
        return ''
    if r.status_code in (301, 302, 303, 307, 308):
        loc = r.headers.get('Location') or r.headers.get('location') or ''
        return loc.strip()
    return ''


async def _search_baidu(query: str, max_results: int) -> list[dict]:
    url = f'https://www.baidu.com/s?wd={quote_plus(query)}&rn={max_results}'
    html = await _fetch_html(url)
    results = []
    for block in re.finditer(
        r'<div[^>]+class="result[^"]*c-container[^"]*"[^>]*>(.*?)(?=<div[^>]+class="result|<div[^>]+id="content_bottom")',
        html, re.DOTALL,
    ):
        b = block.group(1)
        a = re.search(r'<h3[^>]*>.*?<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', b, re.DOTALL)
        if not a:
            continue
        url_, title_html = a.group(1), a.group(2)
        sn = re.search(r'<span[^>]+class="[^"]*content-right[^"]*"[^>]*>(.*?)</span>', b, re.DOTALL)
        snippet_html = sn.group(1) if sn else ''
        if not snippet_html:
            sn2 = re.search(r'<div[^>]+class="c-abstract[^"]*"[^>]*>(.*?)</div>', b, re.DOTALL)
            snippet_html = sn2.group(1) if sn2 else ''
        title = _clean(title_html)
        snippet = _clean(snippet_html)
        if url_ and title:
            results.append({'title': title[:180], 'url': url_, 'snippet': snippet[:280]})
        if len(results) >= max_results:
            break

    # R8 (2026-05-07): 并发解析 baidu.com/link → 真实目标 URL.
    # 不解析的话 evidence 都是跳转壳, 后续 fetch_url 经过 baidu 中转极易反爬.
    # 失败的条目保留原 baidu URL (allow_redirects=True 时 fetch_url 仍可能 follow).
    if results:
        async with httpx.AsyncClient(timeout=8.0) as client:
            sem = asyncio.Semaphore(5)

            async def _resolve_one(item: dict) -> None:
                if 'baidu.com/link' not in (item.get('url') or ''):
                    return
                async with sem:
                    real = await _resolve_baidu_real_url(client, item['url'])
                if real and real.startswith(('http://', 'https://')):
                    item['url'] = real

            await asyncio.gather(
                *(_resolve_one(it) for it in results),
                return_exceptions=True,
            )
    return results


# ─────── Sogou ───────
async def _search_sogou(query: str, max_results: int) -> list[dict]:
    url = f'https://www.sogou.com/web?query={quote_plus(query)}'
    html = await _fetch_html(url)
    results = []
    for block in re.finditer(
        r'<div[^>]+class="[^"]*\bvrwrap\b[^"]*"[^>]*>(.*?)</div>\s*</div>',
        html, re.DOTALL,
    ):
        b = block.group(1)
        a = re.search(r'<h3[^>]*>.*?<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', b, re.DOTALL)
        if not a:
            continue
        url_, title_html = a.group(1), a.group(2)
        if url_.startswith('/link?'):
            url_ = 'https://www.sogou.com' + url_
        sn = re.search(r'<div[^>]+class="[^"]*(?:fz-mid|str-info)[^"]*"[^>]*>(.*?)</div>', b, re.DOTALL)
        snippet_html = sn.group(1) if sn else ''
        title = _clean(title_html)
        snippet = _clean(snippet_html)
        if url_ and title:
            results.append({'title': title[:180], 'url': url_, 'snippet': snippet[:280]})
        if len(results) >= max_results:
            break
    return results


# ─────── 360 搜索 ───────
async def _search_so360(query: str, max_results: int) -> list[dict]:
    url = f'https://www.so.com/s?q={quote_plus(query)}&rn={max_results}'
    html = await _fetch_html(url)
    results = []
    for block in re.finditer(
        r'<li[^>]+class="res-list[^"]*"[^>]*>(.*?)</li>',
        html, re.DOTALL,
    ):
        b = block.group(1)
        a = re.search(r'<h3[^>]*class="res-title[^"]*"[^>]*>.*?<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', b, re.DOTALL)
        if not a:
            continue
        url_, title_html = a.group(1), a.group(2)
        sn = re.search(r'<p[^>]*class="res-desc[^"]*"[^>]*>(.*?)</p>', b, re.DOTALL)
        snippet_html = sn.group(1) if sn else ''
        title = _clean(title_html)
        snippet = _clean(snippet_html)
        if url_ and title:
            results.append({'title': title[:180], 'url': url_, 'snippet': snippet[:280]})
        if len(results) >= max_results:
            break
    return results


# ─────── DuckDuckGo ───────
async def _search_ddg(query: str, max_results: int) -> list[dict]:
    url = f'https://html.duckduckgo.com/html/?q={quote_plus(query)}'
    html = await _fetch_html(url)
    results = []
    for m in re.finditer(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?'
        r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
        html, re.DOTALL,
    ):
        href, title_html, snippet_html = m.group(1), m.group(2), m.group(3)
        link = _ddg_unwrap(href)
        title = _clean(title_html)
        snippet = _clean(snippet_html)
        if link and title:
            results.append({'title': title[:180], 'url': link, 'snippet': snippet[:280]})
        if len(results) >= max_results:
            break
    return results


def _ddg_unwrap(href: str) -> str:
    if href.startswith('//duckduckgo.com/l/'):
        m = re.search(r'[?&]uddg=([^&]+)', href)
        if m:
            return unquote(m.group(1))
    if href.startswith('http'):
        return href
    if href.startswith('//'):
        return 'https:' + href
    return href


def _tinyfish_event_text(event) -> str:
    if isinstance(event, str):
        return event
    if isinstance(event, bytes):
        return event.decode('utf-8', errors='ignore')
    if isinstance(event, dict):
        parts = []
        for key in ('data', 'content', 'text', 'delta', 'output', 'result', 'message'):
            if key in event:
                parts.append(_tinyfish_event_text(event[key]))
        return '\n'.join(p for p in parts if p)
    for attr in ('data', 'content', 'text', 'delta', 'output', 'result', 'message'):
        if hasattr(event, attr):
            return _tinyfish_event_text(getattr(event, attr))
    return ''


def _extract_tinyfish_json(text: str):
    decoder = json.JSONDecoder()
    for m in re.finditer(r'[\[{]', text or ''):
        try:
            value, _ = decoder.raw_decode(text[m.start():])
        except ValueError:
            continue
        if isinstance(value, (list, dict)):
            return value
    return None


def _normalize_tinyfish_results(data, max_results: int) -> list[dict]:
    if isinstance(data, dict):
        items = data.get('results') or data.get('result') or data.get('items') or data.get('data') or []
    else:
        items = data
    if not isinstance(items, list):
        return []
    results: list[dict] = []
    for it in items[:max_results]:
        if not isinstance(it, dict):
            continue
        url_ = (it.get('url') or it.get('link') or it.get('href') or '').strip()
        title = (it.get('title') or it.get('name') or '').strip()
        if not url_ or not title or not url_.startswith(('http://', 'https://')):
            continue
        snippet = (it.get('snippet') or it.get('description') or it.get('posted') or '').strip()
        results.append({
            'title': title[:180],
            'url': url_,
            'snippet': snippet[:280],
        })
    return results


def _search_tinyfish_sync(query: str, max_results: int) -> list[dict]:
    try:
        from tinyfish import TinyFish
    except ImportError:
        raise _EngineError('tinyfish Python 包未安装')

    client = TinyFish(timeout=150.0)
    url = f'https://duckduckgo.com/?q={quote_plus(query)}'
    limit = min(max(int(max_results), 1), 15)
    goal = (
        f'Extract the first {limit} organic search results. For each, get the full title text, '
        'the URL it links to, and a concise snippet if visible. Return only a JSON array with '
        'keys: title, url, snippet.'
    )
    chunks: list[str] = []
    data = None
    try:
        with client.agent.stream(url=url, goal=goal) as stream:
            for event in stream:
                payload = event.get('result_json') if isinstance(event, dict) else getattr(event, 'result_json', None)
                if payload is not None:
                    data = payload
                    break
                text = _tinyfish_event_text(event)
                if text:
                    chunks.append(text)
    except Exception as e:
        raise _EngineError(f'TinyFish 执行失败: {type(e).__name__}: {str(e)[:120]}')

    if data is None:
        data = _extract_tinyfish_json('\n'.join(chunks))
    if data is None:
        raise _EngineError('TinyFish 未返回 JSON')
    results = _normalize_tinyfish_results(data, limit)
    if not results:
        raise _EngineError('TinyFish JSON 中没有有效搜索结果')
    return results


async def _search_tinyfish(query: str, max_results: int) -> list[dict]:
    if not os.environ.get('TINYFISH_API_KEY', '').strip():
        raise _EngineError('TINYFISH_API_KEY 未配置 (.env)')
    return await asyncio.to_thread(_search_tinyfish_sync, query, max_results)


# ─────── Yandex ───────
async def _search_yandex(query: str, max_results: int) -> list[dict]:
    url = f'https://yandex.com/search/?text={quote_plus(query)}'
    html = await _fetch_html(url)
    results = []
    for block in re.finditer(r'<li[^>]+class="[^"]*serp-item[^"]*"[^>]*>(.*?)</li>', html, re.DOTALL):
        b = block.group(1)
        a = re.search(r'<a[^>]+class="[^"]*Link[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', b, re.DOTALL)
        if not a:
            continue
        url_, title_html = a.group(1), a.group(2)
        if not url_.startswith('http'):
            continue
        sn = re.search(r'<span[^>]*>(?:<span[^>]*>)?([^<]{40,400})', b)
        snippet_html = sn.group(1) if sn else ''
        title = _clean(title_html)
        snippet = _clean(snippet_html)
        if url_ and title:
            results.append({'title': title[:180], 'url': url_, 'snippet': snippet[:280]})
        if len(results) >= max_results:
            break
    return results


# ─────── SearxNG 公共实例 ───────
async def _search_searxng(query: str, max_results: int) -> list[dict]:
    """Try up to 3 SearxNG instances, preferring healthier ones.

    Instances are sorted by failure score (recent fails push them down).
    Scores decay after _INSTANCE_COOLDOWN so dead endpoints can recover
    automatically without code changes.
    """
    if not SEARXNG_INSTANCES:
        raise _EngineError('SearxNG 实例列表为空 (检查 SEARXNG_INSTANCES env)')

    # Sort by health score (ascending), random tiebreak so we don't always
    # hit the same instance first when scores are equal.
    sorted_instances = sorted(
        SEARXNG_INSTANCES,
        key=lambda u: (_instance_score(u), random.random()),
    )

    last_err: Exception | None = None
    for base in sorted_instances[:3]:  # try top 3 healthiest
        try:
            url = f'{base}/search?q={quote_plus(query)}&format=json&language=zh-CN'
            headers = {
                'User-Agent': random.choice(UA_POOL),
                'Accept': 'application/json',
            }
            async with httpx.AsyncClient(timeout=18, follow_redirects=True, headers=headers) as c:
                r = await c.get(url)
                if r.status_code == 429:
                    _mark_instance_fail(base)
                    last_err = _EngineError(f'{base}: 429')
                    continue
                if r.status_code >= 400:
                    _mark_instance_fail(base)
                    last_err = _EngineError(f'{base}: HTTP {r.status_code}')
                    continue
                data = r.json()
                results = []
                for item in data.get('results', [])[:max_results]:
                    results.append({
                        'title': (item.get('title') or '')[:180],
                        'url': item.get('url') or '',
                        'snippet': (item.get('content') or '')[:280],
                    })
                if results:
                    _mark_instance_ok(base)
                    return results
                # Empty result — not an error, but don't reward either
        except Exception as e:
            _mark_instance_fail(base)
            last_err = e
            continue
    if last_err:
        raise _EngineError(f'SearxNG 全部实例失败: {last_err}')
    return []


# 在所有 _search_* 函数定义后注册引擎. 这是模块加载副作用,
# 但因为 _ENGINE_REGISTRY 是空 list, 多次调用是幂等的.
_register_engines()
