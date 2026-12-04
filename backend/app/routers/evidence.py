"""Evidence corpus endpoint — Two-Phase Pipeline 的 Phase 2 数据源.

R3++ (2026-04-27): GET /api/evidence/:jobId 把该 job 的所有 Phase 1 corpus
按时间顺序 dump 成一段文本/JSON,Phase 2 (Extractor Agent) 拿这个作为
"原始资料"输入,LLM 严格基于 corpus 提取信息生成报告 JSON,而不是依赖
模型的训练记忆。

格式选项 (?format=):
  - text (默认): 紧凑文本 dump,每条一段 "[#N tool query] title — snippet (URL)",
                fetch_url 类附 full_text. 直接拼进 prompt 用. ~50KB 以内
  - json: 结构化数组,Phase 2 想自定义重组时用 (当前不需要)

鉴权: 用户只能拉自己 own 的 job 的 corpus,防止 enum jobId 偷窃别人调研结果.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from ..database import async_session
from ..middleware.auth import get_current_user
from ..models.evidence import Evidence
from ..models.generation import Generation

router = APIRouter(prefix='/api/evidence', tags=['Evidence Corpus'])


# 单次 dump 文本上限 ~80KB,避免某些 job corpus 几百 KB 把 Phase 2 prompt 撑爆.
# 取舍: 80K 字符 ≈ 20K tokens,加上 system + schema prompt 还能塞进 100K context 模型.
_TEXT_DUMP_MAX = 80_000
_SEARCH_ONLY_TOOLS = {'web_search', 'wechat_search'}

# R6 (2026-04-28): 工具权威度排序 — 工商查询工具的结果永远在最前, web_search 噪音在后.
# 真实事故复盘: job 55 (长沙新视界) 的 ev#86-88 用 site: 限定后拿到了完整工商数据,
# 但因为按时间序排在末段 + LLM "lost in the middle", AI 写报告时漏看, 全部标"未公开披露".
# 改成按工具权威度排序后, 即使 80KB 截断, 截掉的也是低质量噪音, 工商关键证据永远保留.
_TOOL_PRIORITY = {
    'aiqicha_lookup': 0,    # 爱企查间接搜索 (15+ 工商字段)
    'xiaolanben_lookup': 0, # 小蓝本 (30+ 工商字段)
    'qcc_lookup': 0,        # 启信宝
    'enscan_lookup': 1,     # ICP/APP/小程序补充
    'fetch_url': 2,         # AI 主动选的关键 URL
    'wechat_fetch': 3,      # 公众号原文
    'wechat_search': 4,     # 公众号搜索
    'web_search': 5,        # 通用搜索 (最易噪音)
}


def _evidence_priority(e) -> tuple[int, str]:
    """返回 (tier, retrieved_at) — sort key, 越小越优先."""
    tier = _TOOL_PRIORITY.get(e.tool_name, 9)
    # web_search 中含 site: 限定的提升优先级 (低于 fetch_url 但高于普通 web_search)
    if e.tool_name == 'web_search' and e.query and 'site:' in e.query.lower():
        tier = 4
    # 空内容降级 (空 snippet 且空 full_text 的证据无价值)
    if not ((e.snippet or '').strip() or (e.full_text or '').strip()):
        tier += 10
    # 时间作为 tie-break, 同 tier 早的优先 (历史顺序保留)
    ts = e.retrieved_at.isoformat() if e.retrieved_at else ''
    return (tier, ts)


def _dedup_key(e) -> tuple[str, str, str, str]:
    """Stable dedup signature for one evidence row.

    Critical fix (2026-05-02 audit on job 108 长沙新视界): the previous key
    was `(tool, query[:200], snippet[:80])`. fetch_url rows have `query=None`
    and (typically) `snippet=None` because snippet is the search-result
    excerpt, while `full_text` holds the fetched body. That collapsed *every*
    fetch_url row into a single bucket regardless of URL, causing the first
    fetch_url evidence to silently swallow all later fetches of different
    URLs. On job 108 this destroyed 10 of 12 fetch_url rows — including the
    m.qcc.com mobile page which contained the full 9-shareholder list
    (黄剑苹, 李志林, 唐福华, 尹莹, 张路平, 白皓天, 杨勇刚, 王月馨, 额滴神)
    plus 黄剑苹's 9.7561% beneficial share. The "winning" survivor was a
    140-char "百度安全验证" antispider error page, so the Phase 2 extractor
    saw `主要股东（未公开，待核验）` and produced placeholder graph nodes
    instead of the real shareholder list.

    Including url in the key preserves each unique (tool, url) fetch as a
    distinct bucket while still collapsing exact-duplicate retries.
    """
    snippet_head = (e.snippet or '')[:80].strip()
    url = (e.url or '')[:200]
    return (e.tool_name or '', (e.query or '')[:200], url, snippet_head)


# Markers indicating the page body is an antispider gate / paywall / SSRF
# rejection. These rows should LOSE the per-bucket tiebreak so a successful
# retry of the same URL survives instead of the failed first attempt.
# (Job 108 had aiqicha fetched 3 times: first attempt 反爬 140 chars, two
# retries succeeded with 6644 + 6634 chars. Without this list, chronology
# kept the failed attempt and dropped both real-content retries.)
_LOW_QUALITY_MARKERS = (
    '百度安全验证', '安全验证', '验证码',
    'cloudflare', 'access denied', '请登录', '请先登录',
    'ssrf 拒绝', 'ssrf 错误', '禁止访问内网',
    '403 forbidden', 'rate limit', '频率限制',
    '抓取失败', 'fetch failed',
)


def _content_quality_score(e) -> int:
    """Tiebreak score among rows that share the same dedup key.

    Higher score wins. The score is roughly the number of useful body bytes
    minus a fixed penalty if the page looks like an antispider/paywall gate
    (50_000 — much larger than the per-row 8KB body cap so blocked rows
    always lose to a successful retry, regardless of body length).
    """
    full = e.full_text or ''
    snip = e.snippet or ''
    title = e.title or ''
    score = len(full) + len(snip)
    head = (title + ' ' + full[:500]).lower()
    if any(m.lower() in head for m in _LOW_QUALITY_MARKERS):
        score -= 50_000
    return score


def _dedupe_and_rank(rows: list) -> list:
    """Bucket rows by dedup_key; pick highest-quality candidate per bucket;
    sort survivors by tool authority + chronology.

    Behaviour change vs the original first-wins implementation: when the
    agent retried the same URL and got different bodies, the successful
    retry now survives (job 108 case). For genuinely identical retries
    (same query+url+snippet hash), the tiebreak is content length — still
    deterministic for the common case.
    """
    bucketed: dict = {}
    for e in rows:
        k = _dedup_key(e)
        winner = bucketed.get(k)
        if winner is None or _content_quality_score(e) > _content_quality_score(winner):
            bucketed[k] = e
    unique = list(bucketed.values())
    unique.sort(key=_evidence_priority)
    return unique


def _is_phase2_corpus_row(e) -> bool:
    if (e.full_text or '').strip():
        return True
    return (e.tool_name or '') not in _SEARCH_ONLY_TOOLS


def _build_text_dump(rows: list) -> dict:
    ranked_rows = _dedupe_and_rank(list(rows))
    corpus_rows = [e for e in ranked_rows if _is_phase2_corpus_row(e)]
    excluded_search_only_count = len(ranked_rows) - len(corpus_rows)
    parts: list[str] = []
    total_chars = 0
    truncated = False
    for i, e in enumerate(corpus_rows, start=1):
        if total_chars >= _TEXT_DUMP_MAX:
            truncated = True
            break
        block_lines: list[str] = []
        ts = e.retrieved_at.strftime('%Y-%m-%d %H:%M:%S') if e.retrieved_at else ''
        head = f'[#{i} {e.tool_name}'
        if e.query:
            head += f" query='{e.query[:120]}'"
        head += f'] ({e.source_type} · {ts})'
        block_lines.append(head)
        if e.title:
            block_lines.append(e.title)
        if e.url:
            block_lines.append(f'URL: {e.url}')
        if e.snippet:
            block_lines.append(e.snippet)
        if e.full_text:
            ft = e.full_text[:8000]
            if len(e.full_text) > 8000:
                ft += '…[本条已截断]'
            block_lines.append(ft)
        block = '\n'.join(block_lines)
        if total_chars + len(block) + 2 > _TEXT_DUMP_MAX:
            truncated = True
            break
        parts.append(block)
        total_chars += len(block) + 2

    dump_text = '\n\n'.join(parts)
    if truncated:
        dump_text += f'\n\n…[corpus 共 {len(rows)} 条,因长度限制只展示前 {len(parts)} 条]'

    return {
        'uniqueCount': len(ranked_rows),
        'returnedCount': len(parts),
        'excludedSearchOnlyCount': excluded_search_only_count,
        'truncated': truncated,
        'text': dump_text,
    }


@router.get('/{job_id}')
async def get_evidence(
    job_id: int,
    format: str = Query('text', pattern='^(text|json)$'),  # 2026-05-08 P3: regex= deprecated in FastAPI 0.115+
    user=Depends(get_current_user),
):
    """拉 job_id 对应的所有 Phase 1 corpus,按时间序返回 text dump 或 JSON 数组.

    格式说明 — text dump 每条形如:
        [#1 web_search query='长沙新视界 工商'] (search · 2026-04-27 23:15:12)
        Title here
        URL: https://...
        Snippet here, may span 2 sentences.

    Phase 2 prompt 直接拼这段当 user content,LLM 据此提取信息.
    """
    async with async_session() as db:
        # 校验 job 归属
        gen = (await db.execute(
            select(Generation).where(Generation.id == job_id)
        )).scalar_one_or_none()
        if not gen:
            raise HTTPException(404, detail=f'job {job_id} 不存在')
        if gen.user_id != user['user_id'] and (user.get('role') or 'user') != 'admin':
            raise HTTPException(403, detail='无权访问该 job 的 corpus')

        rows = (await db.execute(
            select(Evidence)
            .where(Evidence.job_id == job_id)
            .order_by(Evidence.retrieved_at.asc(), Evidence.id.asc())
        )).scalars().all()

    if format == 'json':
        return {
            'jobId': job_id,
            'count': len(rows),
            'evidence': [
                {
                    'id': e.id,
                    'sourceType': e.source_type,
                    'toolName': e.tool_name,
                    'query': e.query,
                    'url': e.url,
                    'title': e.title,
                    'snippet': e.snippet,
                    'fullText': e.full_text,
                    'retrievedAt': e.retrieved_at.isoformat() if e.retrieved_at else None,
                }
                for e in rows
            ],
        }

    dump = _build_text_dump(list(rows))

    return {
        'jobId': job_id,
        'count': len(rows),
        **dump,
    }
