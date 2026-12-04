"""P5 (2026-04): 工具参数级策略校验。

在 chat.py 调 execute_tool 之前对参数做语义校验, 拒绝时跳过实际工具执行,
直接给模型回一条 ok=False 的 tool_result, 让模型看到拒绝原因自我修正。

校验规则 (用户裁定):
  web_search / wechat_search:
    - query 不能为空 / 不能过短 (<2 字符)
    - query 不能与本轮已成功执行过的 query 完全相同 (归一化后比对) — 防原地打转
  fetch_url / wechat_fetch:
    - URL 必须以 http:// 或 https:// 开头
    - URL 必须**完整字符串命中**本轮 search 结果集合, 或用户原文中出现过的 URL
      (用户裁定: 严格模式, 不放宽到 host 或 path 前缀)

设计原则:
  - 纯函数: validate(name, args, state) → ValidationResult, 无副作用
  - 状态由 chat.py 显式持有 (TurnState dataclass), 跨 tool 循环多轮共享
  - 拒绝消息"对模型友好": 解释原因 + 给出可执行的下一步建议, 不是单纯报错
  - 不在这里做安全防御 (SSRF / path traversal): 那是 fetch_url 自己的职责; 这里只管"是否
    符合本轮的语义约束"
"""
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse


# ─── State ──────────────────────────────────────────────────────────────────


@dataclass
class TurnState:
    """单次 send_message 触发的整个 tool 循环内累积的状态。

    chat.py 在 send_message 入口构造一份, 跨多轮 tool_use 持续追加。下一次 send_message
    会重建一份新的 — 跨 user 消息的状态污染不算"本轮重复"。

    R3++ (2026-04-26) 加了三个 fetch 计数字段, 用于"读取充分性"检查:
      - search_returned: 所有 search 工具累计返回的 URL 数 (去重)
      - fetch_attempted: 实际触发 fetch_url/wechat_fetch 的 URL 数
      - fetch_succeeded: char_count >= 200 且非反爬 / 非空的 URL 数

    P7 (2026-04-28) verified_sources 机制:
      - verified_sources: dict[url -> {title, char_count, source_type, confidence}]
        只含 fetch 成功 (char_count >= 200) 的 URL + 他们的元数据.
        chat.py 在最后一轮 LLM 写答复前以 system note 注入这个表,
        强制 LLM 在输出中只引用这些 URL (Claude.ai 风格的 verified citation).
      - phase 末调 build_verified_sources_prompt(state) 生成 prompt 段.
    """
    user_text: str = ''
    used_queries: list[str] = field(default_factory=list)
    discovered_urls: set[str] = field(default_factory=set)
    user_provided_urls: set[str] = field(default_factory=set)
    search_returned: set[str] = field(default_factory=set)
    fetch_attempted: set[str] = field(default_factory=set)
    fetch_succeeded: set[str] = field(default_factory=set)
    warned_undercoverage: bool = False
    verified_sources: dict = field(default_factory=dict)

    def known_urls(self) -> set[str]:
        return self.discovered_urls | self.user_provided_urls

    def coverage_ratio(self) -> float:
        """fetch 成功率: succeeded / search_returned. 没搜过返回 1.0 (无需要求)"""
        n = len(self.search_returned)
        if n == 0:
            return 1.0
        return len(self.fetch_succeeded) / n

    def should_warn_undercoverage(self, threshold: float = 0.5) -> bool:
        """是否应该 inject 覆盖率不足警告.

        触发条件:
          - 搜过 ≥ 4 条 URL (太少不强求, 因为可能就这么多结果)
          - 成功 fetch 数 / 搜到数 < threshold
          - 还没 inject 过 warning (一次就够, 别每轮 inject)
        """
        if self.warned_undercoverage:
            return False
        if len(self.search_returned) < 4:
            return False
        return self.coverage_ratio() < threshold


# ─── Result ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    reject_reason: str = ''
    # 机器可读的拒绝码 — 便于运维日志聚合 / 后续 dashboards
    code: str = ''


_OK = ValidationResult(ok=True)


# ─── Trusted host 白名单 ────────────────────────────────────────────────────
#
# KM_FETCH_URL_TRUSTED_HOSTS=mp.weixin.qq.com,arxiv.org,.gov.cn 等.
# 两种条目语法:
#   - 普通字符串: 精确匹配 hostname (mp.weixin.qq.com 只匹配 "mp.weixin.qq.com",
#     不匹配 "www.mp.weixin.qq.com").
#   - 前导点 (.gov.cn): 匹配该后缀的所有 host. ".gov.cn" 匹配
#     "gov.cn" / "www.gov.cn" / "miit.gov.cn", 但不匹配 "gov.cn.evil.com" 或
#     "evilgov.cn".
# 命中的 host 跳过 "必须先搜索" 约束. SSRF / scheme 防护仍然走 (那是 fetch_url
# 自己的职责), 这里只放宽语义层校验.


def _trusted_hosts() -> frozenset[str]:
    raw = os.getenv('KM_FETCH_URL_TRUSTED_HOSTS') or ''
    return frozenset(h.strip().lower() for h in raw.split(',') if h.strip())


def _host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or '').lower()
    except Exception:
        return ''


def _is_trusted_host(url: str) -> bool:
    host = _host_of(url)
    if not host:
        return False
    for entry in _trusted_hosts():
        if entry.startswith('.'):
            base = entry[1:]
            if base and (host == base or host.endswith(entry)):
                return True
        elif host == entry:
            return True
    return False


# ─── URL 提取 ───────────────────────────────────────────────────────────────


# 比 chat.py 的 _URL_PATTERN 更严格: 必须有完整 scheme, 且尾部不带常见标点
# (避免把 "见 https://example.com,然后..." 里的逗号也吃进 URL)
_URL_EXTRACT_PATTERN = re.compile(
    r'https?://[^\s<>"\'\(\)（）\[\]【】，,。;；]+',
    re.IGNORECASE,
)


def extract_urls_from_text(text: str) -> set[str]:
    """从用户原文中提取 http/https URL, 用于 user_provided_urls 初始化。"""
    if not text or not isinstance(text, str):
        return set()
    return {m.group(0).rstrip('.') for m in _URL_EXTRACT_PATTERN.finditer(text)}


# ─── Validators ─────────────────────────────────────────────────────────────


def _normalize_query(q: str) -> str:
    """归一化用于"是否重复"判断: lowercase + 折叠空白."""
    return ' '.join((q or '').lower().split())


def _validate_search(args: dict, state: TurnState) -> ValidationResult:
    q_raw = args.get('query')
    if not isinstance(q_raw, str):
        return ValidationResult(
            False,
            'query 必须是字符串。请基于用户当前问题重新生成关键词。',
            'rejected_query_type',
        )
    q = q_raw.strip()
    if not q:
        return ValidationResult(
            False,
            'query 为空。请基于用户当前问题重新生成关键词。',
            'rejected_query_empty',
        )
    if len(q) < 2:
        return ValidationResult(
            False,
            f'query 过短: {q!r}, 至少需要 2 个字符。请提供更具体的关键词。',
            'rejected_query_too_short',
        )
    norm = _normalize_query(q)
    for prev in state.used_queries:
        if _normalize_query(prev) == norm:
            return ValidationResult(
                False,
                f'与本轮已用过的 query 完全相同 ({prev!r})。上一次搜索已经覆盖了这个关键词, '
                f'再搜一次只会得到相同结果。请换一种查询策略: '
                f'(a) 加上年份或地域限定; '
                f'(b) 改用英文或换语言; '
                f'(c) 加 site: 限定权威域名(如 site:gov.cn / site:arxiv.org); '
                f'(d) 拆成更小的子问题分别搜索。',
                'rejected_query_repeat',
            )
    return _OK


def _validate_fetch(args: dict, state: TurnState) -> ValidationResult:
    url_raw = args.get('url')
    if not isinstance(url_raw, str):
        return ValidationResult(
            False,
            'url 必须是字符串。',
            'rejected_url_type',
        )
    url = url_raw.strip()
    if not url:
        return ValidationResult(
            False,
            'url 为空。',
            'rejected_url_empty',
        )
    if not url.startswith(('http://', 'https://')):
        return ValidationResult(
            False,
            'url 必须以 http:// 或 https:// 开头。',
            'rejected_url_scheme',
        )

    # KM_FETCH_URL_TRUSTED_HOSTS 命中的 host 跳过 "必须先搜索" 约束.
    # 适用场景: 微信公众号 (mp.weixin.qq.com) 等已知正文源, 即使模型没先搜索也允许直接 fetch.
    if _is_trusted_host(url):
        return _OK

    # 严格模式 (用户裁定): 完整字符串命中已知集合.
    known = state.known_urls()
    if url in known:
        return _OK

    if not known:
        return ValidationResult(
            False,
            f'该链接尚未通过搜索结果验证: {url} 。'
            f'系统会先搜索确认来源后再重试读取；如果本轮还没有搜索结果，请先搜索标题、主题或来源站点后再读取正文。',
            'rejected_url_no_known',
        )

    # 给一个简短的"近似已知 URL"提示, 帮模型从已知集合里挑
    target_host = (urlparse(url).hostname or '').lower()
    same_host_examples = [u for u in known if (urlparse(u).hostname or '').lower() == target_host]
    hint = ''
    if same_host_examples:
        # 有同域名的已知 URL → 模型可能去掉 query string 或改了 path, 这种情况下
        # 严格模式仍然拒, 但提示模型可以原样使用同源已知 URL.
        sample = same_host_examples[0]
        hint = f' 同域名下本轮已搜到的 URL 例如: {sample}, 直接 fetch 这个会通过校验。'

    return ValidationResult(
        False,
        f'该链接尚未出现在本轮已验证的搜索结果中: {url} 。'
        f'系统会先搜索确认来源后再重试读取；如果仍未命中，请改用更完整的标题、域名或关键词重新搜索。'
        f'{hint}',
        'rejected_url_unknown',
    )


_MP_WEIXIN_HOST = 'mp.weixin.qq.com'


def rewrite_tool_call(name: str, args: dict) -> tuple[str, dict]:
    """在 validate / execute 之前重写工具调用.

    当前规则:
      - fetch_url(url=https://mp.weixin.qq.com/...) → wechat_fetch(url=...)
        微信文章直接走 fetch_url 几乎一定被反爬挡, wechat_fetch 专门处理
        Referer / Edge UA / 反爬识别. 重写后无需模型显式知道两个工具的差异.

    其它工具与非微信 host 原样返回 (name, args). 调用方应该用返回值替换原 spec.
    """
    safe_args = args if isinstance(args, dict) else {}
    if name == 'fetch_url':
        url = safe_args.get('url') if isinstance(safe_args.get('url'), str) else ''
        if _host_of(url) == _MP_WEIXIN_HOST:
            return 'wechat_fetch', dict(safe_args)
    return name, dict(safe_args) if isinstance(args, dict) else args


def validate(name: str, args: dict, state: TurnState) -> ValidationResult:
    """对单个 tool_call 的参数做策略校验。

    Returns:
        ValidationResult(ok=True) — 放行, chat.py 继续调 execute_tool
        ValidationResult(ok=False, reject_reason=..., code=...) —
            chat.py 跳过 execute_tool, 把 reject_reason 作为 fake tool_result 喂回模型
    """
    if not isinstance(args, dict):
        # 调用方应已在更上层把 args (str) → json 解析过, 这里是兜底
        return ValidationResult(
            False,
            '参数解析失败,期望 JSON 对象。',
            'rejected_args_invalid',
        )

    if name in ('web_search', 'wechat_search'):
        return _validate_search(args, state)
    if name in ('fetch_url', 'wechat_fetch'):
        return _validate_fetch(args, state)

    # 其它工具暂不做参数级校验, 由 execute_tool 自己处理 (calculate / get_current_time /
    # list_skills / load_reference / generate_pptx — 它们的参数错误在 execute 层会抛
    # TypeError, registry 已经做了友好转换).
    return _OK


# ─── State updaters ─────────────────────────────────────────────────────────


def record_tool_execution(
    state: TurnState,
    name: str,
    args: dict,
    result: dict,
) -> None:
    """工具执行后的副作用归档。chat.py 在每个 execute_tool 后调用一次。

    成功的 search → query 记入 used_queries, 结果 URL 记入 discovered_urls。
    成功的 fetch  → 抓到的 final url (可能经过 sogou redirect, 与入参 url 不同)
                    也记入 discovered_urls, 让后续 fetch 同源页(如锚点链接)能通过校验。

    失败的 (ok=False) 不记: 防止模型故意提交一个失败的 query 把字典污染过,
    然后下一轮再"故意重复"被 P5 拒绝陷入死循环。
    """
    if not result.get('ok'):
        return
    rv = result.get('result')
    if not isinstance(rv, dict):
        return

    if name in ('web_search', 'wechat_search'):
        q = (args or {}).get('query', '')
        if isinstance(q, str) and q.strip():
            state.used_queries.append(q.strip())
        for r in rv.get('results') or []:
            if isinstance(r, dict):
                # R3++ (2026-04-26) CRITICAL FIX: wechat_search 返回的每条结果有
                # 两个 URL — 'url' (搜狗 /link?url=...) 和 'real_url' (mp.weixin.qq.com/s?...).
                # registry.py 文档明确告诉 LLM 调用 wechat_fetch(real_url), 但之前
                # 这里只把 sogou url 加进 discovered_urls. 等 LLM 按指令传 real_url 时,
                # _validate_fetch 找不到匹配, 整条工作流 100% 死锁. 现在两个都注册.
                for key in ('url', 'real_url'):
                    u = r.get(key)
                    if isinstance(u, str) and u.startswith(('http://', 'https://')):
                        state.discovered_urls.add(u)
                        # R3++ 覆盖率追踪: 优先记 real_url (LLM 实际会 fetch 这个),
                        # 没有 real_url 才记 url. 不重复计数同一文章.
                # search_returned 只计真正会被 fetch 的 URL — 优先 real_url.
                primary = r.get('real_url') or r.get('url')
                if isinstance(primary, str) and primary.startswith(('http://', 'https://')):
                    state.search_returned.add(primary)
    elif name in ('fetch_url', 'wechat_fetch'):
        # 覆盖率追踪: 不管成功失败, 只要 LLM 调了, 都记 fetch_attempted.
        # 看 char_count 和 _antispider/_warn_empty 决定 fetch_succeeded.
        attempted_url = (args or {}).get('url')
        if isinstance(attempted_url, str) and attempted_url.startswith(('http://', 'https://')):
            state.fetch_attempted.add(attempted_url)
        u = rv.get('url')
        if isinstance(u, str) and u.startswith(('http://', 'https://')):
            state.discovered_urls.add(u)
            char_count = rv.get('char_count', 0) or 0
            antispider = bool(rv.get('antispider') or rv.get('_antispider'))
            warn_empty = bool(rv.get('_warn_empty'))
            if char_count >= 200 and not antispider and not warn_empty:
                state.fetch_succeeded.add(u)
                # P7: 记入 verified_sources 供后续 prompt 注入
                state.verified_sources[u] = {
                    'title': (rv.get('title') or '')[:120],
                    'char_count': char_count,
                    'source_type': rv.get('source_type') or '',
                    'confidence': rv.get('confidence') or '',
                    'domain': rv.get('domain') or '',
                    'via_browser': bool(rv.get('_via_browser')),
                }
                sogou_from = rv.get('_sogou_redirect_from') or rv.get('sogou_url')
                if isinstance(sogou_from, str) and sogou_from.startswith(('http://', 'https://')):
                    state.fetch_succeeded.add(sogou_from)
                    state.fetch_attempted.add(sogou_from)


# ─── P7 (2026-04-28): verified_sources prompt 构造器 ─────────────────────


def build_verified_sources_prompt(state: TurnState, max_sources: int = 20) -> str:
    """构造 "本轮已验证的可引用源" prompt 段, 供 LLM 写最终答复前参考.

    设计亮点 (对齐 Claude.ai 的 server-side citation):
      - 只列出 fetch 成功 (char_count >= 200) 的 URL
      - 附带 title / source_type / confidence / via_browser 代 LLM 选源优先级
      - 明确告诉 LLM: 最终答复里的 [标题](URL) 只允许出现这个清单里的 URL
      - 代替原有靠 LLM 自己记住哪些 URL 读过的脆弱设计

    返回空串 = 本轮还没 fetch 成功任何 URL (chat.py 会跳过注入).
    """
    if not state.verified_sources:
        return ''

    items = list(state.verified_sources.items())
    # 优先级: 高 confidence 优先, 同 confidence 下长文本优先
    _conf_order = {'high': 3, 'medium': 2, 'low': 1, '': 0}
    items.sort(key=lambda kv: (
        -_conf_order.get(str(kv[1].get('confidence', '')), 0),
        -int(kv[1].get('char_count', 0) or 0),
    ))
    items = items[:max_sources]

    lines = []
    for url, meta in items:
        title = (meta.get('title') or '').strip() or '(无标题)'
        chars = int(meta.get('char_count', 0) or 0)
        conf = (meta.get('confidence') or '').strip()
        stype = (meta.get('source_type') or '').strip()
        via_browser = meta.get('via_browser')
        tags = []
        if conf:
            tags.append(f'置信={conf}')
        if stype:
            tags.append(f'类型={stype}')
        if via_browser:
            tags.append('浏览器渲染')
        tags.append(f'{chars}字')
        tag_str = f' [{", ".join(tags)}]' if tags else ''
        lines.append(f'- [{title}]({url}){tag_str}')

    sources_block = '\n'.join(lines)
    skipped = len(state.verified_sources) - len(items)
    skip_note = f'\n(还有 {skipped} 个低优先级源未列出)' if skipped > 0 else ''

    return (
        '\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\n'
        '## \U0001f516 本轮已验证的可引用源 (Verified Sources)\n\n'
        f'以下 {len(items)} 个 URL 已由 fetch_url / wechat_fetch 抵达且抹取了 ≥ 200 字有效正文, '
        f'**允许作为引用来源**:\n\n'
        f'{sources_block}{skip_note}\n\n'
        '### 引用铁律 (最高优先级)\n\n'
        '1. 你在最终答复里的所有 [标题](URL) 链接, **必须**是以上清单中出现的 URL\n'
        '2. 不准引用仅出现在 search 结果里但没 fetch 过的 URL\n'
        '3. 不准凭空构造 URL\n'
        '4. 如果某条信息的来源不在清单, **要么补调 fetch_url 补上, 要么别写进答复**\n'
        '5. 所有事实表格必须加最后一列 `信息源`, 每一行放 1-2 个可点击 Markdown 链接, 不能留空\n'
        '6. 关键结论段落后也必须跟随可点击来源链接, 形式如 `来源: [标题](URL)`\n'
        '7. 输出末尾加一个 `## 参考来源` section, 列出你实际引用过的 URL (清单子集)\n'
        '\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550'
    )


# ─── Public API exports ──────────────────────────────────────


__all__ = [
    'TurnState',
    'ValidationResult',
    'validate',
    'extract_urls_from_text',
    'record_tool_execution',
    'build_verified_sources_prompt',
]
