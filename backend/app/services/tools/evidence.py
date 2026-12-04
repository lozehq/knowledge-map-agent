"""P3 (2026-04): 证据化 tool result 的共享逻辑.

各 search/fetch 工具复用此模块的 source_type / confidence 计算, 让最终 LLM 看到统一的
evidence-shaped 结构. 不引入第二次 LLM extraction (避免二次幻觉) — 完全基于 URL 域名
查表 + 多源计数的纯函数判断.

设计原则:
  - 单向依赖: 复用 web_search._DOMAIN_TIER (那里维护着唯一权威表), 不重复定义.
    这样新加域名只改一处, 永远不会漂移.
  - 纯函数: classify_source(url) → (domain, source_type), compute_confidence(...)
    没有副作用, 可在任意工具的同步代码路径里调.
  - 字符串枚举 over int: source_type 用 'official_government' 这种描述性字符串,
    给 LLM 看比 tier=0 直观, 减少误读.

source_type 映射 (从 web_search._domain_tier 派生):
  tier 0 → 'official_government'      .gov.cn / .gov / .mil
  tier 1 → 'authoritative_source'     .edu / arxiv / wikipedia / github
  tier 2 → 'major_media'              新华社 / Reuters / Bloomberg / FT 等
  tier 3 → 'industry_media'           机器之心 / TechCrunch / Ars Technica 等
  tier 4 → 'community_or_unknown'     zhihu / stackoverflow / reddit / 默认
  tier 5 → 'wechat_pubacc'            mp.weixin.qq.com
  tier 6 → 'aggregated_blog'          csdn / cnblogs / jianshu / 等
  tier 7 → 'unknown'                  无 host

confidence 映射 (tier × hit_count):
  high   tier ≤ 1 (官方/权威源, 即使单引擎命中也算高可信)
       OR tier ≤ 3 且 hit_count ≥ 2 (主流/行业媒体多源交叉)
  medium tier ≤ 3 且 hit_count == 1 (主流/行业媒体单源)
       OR tier ≤ 5 且 hit_count ≥ 3 (公众号也多源出现可视为中等)
  low    其它一切 (单一公众号 / 自媒体博客 / 未知域名 / 未知)
"""
from urllib.parse import urlparse

from .web_search import _domain_tier  # 单向依赖, 不形成循环


_SOURCE_TYPE_BY_TIER: dict[int, str] = {
    0: 'official_government',
    1: 'authoritative_source',
    2: 'major_media',
    3: 'industry_media',
    4: 'community_or_unknown',
    5: 'wechat_pubacc',
    6: 'aggregated_blog',
    7: 'unknown',
}


def domain_of(url: str) -> str:
    """提取 URL 的 hostname (lowercase, 无 ':port' 后缀)."""
    if not url or not isinstance(url, str):
        return ''
    try:
        return (urlparse(url).hostname or '').lower()
    except Exception:
        return ''


def source_type_of(url: str) -> str:
    """根据 URL 返回 source_type 字符串. 用于 evidence-shaped tool result."""
    domain = domain_of(url)
    if not domain:
        return 'unknown'
    tier = _domain_tier(domain)
    return _SOURCE_TYPE_BY_TIER.get(tier, 'unknown')


def classify_source(url: str) -> tuple[str, str]:
    """根据 URL 返回 (domain, source_type). 单次调用代替两次查询."""
    domain = domain_of(url)
    if not domain:
        return ('', 'unknown')
    tier = _domain_tier(domain)
    return (domain, _SOURCE_TYPE_BY_TIER.get(tier, 'unknown'))


def compute_confidence(url: str, hit_count: int = 1) -> str:
    """根据 URL 域名权威度 + 多引擎/多源命中数, 返回 'high' / 'medium' / 'low'.

    Args:
        url: 完整 URL (用于查 _domain_tier)
        hit_count: 多少个独立信源(引擎/工具)命中了这条结果. 默认 1 (单源).

    Returns:
        'high' | 'medium' | 'low'
    """
    domain = domain_of(url)
    if not domain:
        return 'low'
    tier = _domain_tier(domain)
    hc = max(1, int(hit_count or 1))

    if tier <= 1:
        # 官方政府 / 学术 — 即使单引擎命中也是高可信
        return 'high'
    if tier <= 3 and hc >= 2:
        return 'high'
    if tier <= 3 and hc == 1:
        return 'medium'
    if tier <= 5 and hc >= 3:
        return 'medium'
    return 'low'


def evidence_fields(url: str, hit_count: int = 1) -> dict:
    """一次性返回 evidence-shaped 字段集合. 工具结果里直接 **dict 展开使用.

    Returns:
        {'domain': '...', 'source_type': '...', 'confidence': 'high|medium|low'}
    """
    domain, stype = classify_source(url)
    return {
        'domain': domain,
        'source_type': stype,
        'confidence': compute_confidence(url, hit_count),
    }


__all__ = [
    'domain_of', 'source_type_of', 'classify_source',
    'compute_confidence', 'evidence_fields',
]
