import secrets
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession
from ..database import get_db
from ..middleware.auth import get_current_user
from ..models.generation import Generation
from ..services.pdf_export import render_html_to_pdf

router = APIRouter(prefix='/api/generations', tags=['生成记录'])

# 单独的 router 用于 PUBLIC 分享接口 — 这条路径不挂 get_current_user 依赖,
# 任何人持 token 都能查 HTML. 路径 /api/share/{token} 跟 /api/generations/...
# 完全解耦, 用 token 的不可枚举性做"通过 URL 知情即可访问"语义.
public_router = APIRouter(prefix='/api/share', tags=['公开分享'])

# secrets.token_urlsafe(16) → 22 字符 base64url, ~96 bits 熵. 不可枚举.
def _new_share_token() -> str:
    return secrets.token_urlsafe(16)

# P2 fix per 2026-04 audit: 防止 ?limit=1000000 慢查询 / ?offset=100000000 拖库。
# 50 行已经覆盖一屏列表;offset 10000 (=200 页) 也远超用户翻页耐受。
_LIST_LIMIT_MAX = 50
_LIST_LIMIT_MIN = 1
_LIST_OFFSET_MAX = 10000
_LIST_OFFSET_MIN = 0
# HTML 字段大小上限。500KB 足够装一份长的 HTML 报告 (含 base64 图片几张),
# 超过基本是异常 / 滥用 (上传 100MB minified bundle 之类)。
_HTML_MAX_BYTES = 500 * 1024


def _clamp(v: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, v))


@router.get('')
async def list_generations(limit: int = 20, offset: int = 0, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    # P2 fix per 2026-04 audit: 钳到合理范围,避免攻击者用大 limit/offset 慢查询。
    limit = _clamp(limit, _LIST_LIMIT_MIN, _LIST_LIMIT_MAX)
    offset = _clamp(offset, _LIST_OFFSET_MIN, _LIST_OFFSET_MAX)
    result = await db.execute(
        select(Generation)
        .where(Generation.user_id == user['user_id'])
        .order_by(desc(Generation.created_at))
        .limit(limit).offset(offset)
    )
    rows = result.scalars().all()
    # R3++ (2026-04-26 续): 历史列表多返回 status / progress / error_msg / share_token,
    # 让 HistoryView 能把"进行中/失败/排队中"标签和进度条画出来. 老记录默认 status='done'
    # 走 schema 默认值, 不影响展示.
    return {'items': [{
        'id': r.id,
        'input': (r.input_text or '')[:80],
        'type': r.template_type,
        'model': r.model_used,
        'time': str(r.created_at),
        'status': r.status or 'done',
        'progress': r.progress or '',
        'errorMsg': r.error_msg or '',
        'shareToken': r.share_token or '',
        'sourceIdx': r.source_idx,
        'enableTools': bool(r.enable_tools),
        'orchestrator': bool(r.orchestrator),
    } for r in rows]}

@router.get('/{gen_id}')
async def get_generation(gen_id: int, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Generation).where(Generation.id == gen_id, Generation.user_id == user['user_id']))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail='记录不存在')
    return {'id': row.id, 'input': row.input_text, 'type': row.template_type, 'model': row.model_used, 'html': row.result_html, 'tokens': row.tokens_used, 'duration': row.duration_ms, 'time': str(row.created_at)}

@router.post('')
async def save_generation(request: dict, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    # P2 fix per 2026-04 audit: 限制 HTML 大小,防 100MB+ payload 撑爆 SQLite。
    html = request.get('html', '') or ''
    html_bytes = len(html.encode('utf-8', errors='replace')) if isinstance(html, str) else 0
    if html_bytes > _HTML_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f'HTML 内容过大 ({html_bytes} bytes),上限 {_HTML_MAX_BYTES} bytes (~500KB)',
        )
    gen = Generation(
        user_id=user['user_id'],
        input_text=request.get('input', ''),
        template_type=request.get('type', ''),
        model_used=request.get('model', ''),
        result_html=html,
        tokens_used=request.get('tokens', 0),
        duration_ms=request.get('duration', 0),
        share_token=_new_share_token(),  # R3++ 每条记录都默认带 share_token
    )
    db.add(gen)
    await db.commit()
    await db.refresh(gen)
    return {'ok': True, 'id': gen.id, 'share_token': gen.share_token}

@router.delete('/{gen_id}')
async def delete_generation(gen_id: int, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Generation).where(Generation.id == gen_id, Generation.user_id == user['user_id']))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail='记录不存在')
    await db.delete(row)
    await db.commit()
    return {'ok': True}


# R3++ (2026-04-26): 老记录(2026-04-26 之前生成)没有 share_token. 这个端点给
# 已登录的"原作者"按需 lazy 生成一个并写回 DB. 调用方: ResultView "复制分享链接"
# 按钮在发现 store.shareTokens 没值时调一次. 之后用户分享出去的 URL 永远稳定.
@router.post('/{gen_id}/share')
async def ensure_share_token(gen_id: int, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Generation).where(Generation.id == gen_id, Generation.user_id == user['user_id']))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail='记录不存在')
    if not row.share_token:
        row.share_token = _new_share_token()
        await db.commit()
        await db.refresh(row)
    return {'ok': True, 'share_token': row.share_token}


# 公开分享端点 — 不要 get_current_user, 任何人持 token 都能看 HTML.
# 安全模型: token 是 ~96 bits 不可枚举, 知情即可访问. 用户撤销分享需要
# 删除整条记录 (后续可加 share_enabled 软撤销, 这里先最小可用).
@public_router.get('/{token}')
async def get_shared_generation(token: str, db: AsyncSession = Depends(get_db)):
    # 早期长度过滤 — 攻击者枚举短 token 时直接 404, 不进 DB.
    if not token or len(token) < 8 or len(token) > 64:
        raise HTTPException(status_code=404, detail='分享链接无效')
    result = await db.execute(select(Generation).where(Generation.share_token == token))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail='分享链接无效或已撤销')
    # 只回 HTML 渲染所需字段, 不暴露 user_id / tokens_used 等内部数据.
    return {
        'html': row.result_html,
        'input': row.input_text,
        'type': row.template_type,
        'time': str(row.created_at),
        'status': row.status or 'done',
        'progress': row.progress or '',
        'streamText': row.stream_text or '',
        'thinkText': row.think_text or '',
        'errorMsg': row.error_msg or '',
    }


@public_router.get('/{token}/pdf')
async def download_shared_generation_pdf(token: str, db: AsyncSession = Depends(get_db)):
    if not token or len(token) < 8 or len(token) > 64:
        raise HTTPException(status_code=404, detail='分享链接无效')
    result = await db.execute(select(Generation).where(Generation.share_token == token))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail='分享链接无效或已撤销')
    if not row.result_html:
        raise HTTPException(status_code=409, detail='当前分享暂无可导出的 HTML 结果')
    try:
        pdf = await render_html_to_pdf(row.result_html, title=(row.input_text or '分享方案')[:80])
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f'PDF 生成失败: {type(exc).__name__}: {str(exc)[:200]}')
    filename = quote('shared-result.pdf')
    return Response(
        content=pdf,
        media_type='application/pdf',
        headers={'Content-Disposition': f"attachment; filename*=UTF-8''{filename}"},
    )
