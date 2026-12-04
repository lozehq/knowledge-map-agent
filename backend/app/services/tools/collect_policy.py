from __future__ import annotations

from typing import Any

SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'collect_policy',
        'description': (
            '将已经验证并读取过的政策正文保存到本地政策库，生成 Markdown 文件和可追溯政策图谱节点。'
            '优先在 fetch_url/wechat_fetch 成功后传入 content，避免重复抓取；只有尚未读取正文时才传 url。'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'title': {
                    'type': 'string',
                    'description': '政策文件标题。传 content 时必填。',
                },
                'content': {
                    'type': 'string',
                    'description': '已读取到的政策正文或结构化文本。优先传这个字段。',
                },
                'url': {
                    'type': 'string',
                    'description': '来源 URL。未传 content 时会尝试重新抓取该 URL。',
                },
                'source_type': {
                    'type': 'string',
                    'enum': ['web', 'wechat', 'file', 'manual'],
                    'description': '来源类型。',
                },
                'tags': {
                    'type': 'array',
                    'items': {'type': 'string'},
                    'description': '可选标签，如 AI大模型、算力券、场景创新。',
                },
                'region': {
                    'type': 'string',
                    'description': '可选地区提示，如 湖南省、长沙市。',
                },
                'department': {
                    'type': 'string',
                    'description': '可选发布部门提示。',
                },
                'max_chars': {
                    'type': 'integer',
                    'description': '仅 url 模式使用，抓取最大正文长度。',
                    'default': 30000,
                },
                'use_browser': {
                    'type': 'boolean',
                    'description': '仅 url 模式使用，是否强制浏览器渲染读取。',
                    'default': False,
                },
            },
        },
    },
}


async def execute(
    title: str | None = None,
    content: str | None = None,
    url: str | None = None,
    source_type: str = 'web',
    tags: list[str] | None = None,
    region: str | None = None,
    department: str | None = None,
    max_chars: int = 30000,
    use_browser: bool = False,
    _user_id: int | None = None,
) -> dict[str, Any]:
    clean_title = (title or '').strip()
    clean_content = (content or '').strip()
    clean_url = (url or '').strip()
    clean_source_type = source_type if source_type in {'web', 'wechat', 'file', 'manual'} else 'web'

    if clean_content:
        from ..policy_vault import collect_policy_from_text

        if not clean_title:
            clean_title = clean_content.splitlines()[0][:120] if clean_content.splitlines() else '未命名政策文件'
        return await collect_policy_from_text(
            title=clean_title,
            content=clean_content,
            source_url=clean_url,
            source_type=clean_source_type,
            tags=list(tags or []),
            region_hint=region,
            department_hint=department,
            user_id=_user_id,
        )

    if clean_url:
        from ..policy_vault import collect_policy_from_url

        return await collect_policy_from_url(
            url=clean_url,
            user_id=_user_id,
            title_hint=clean_title or None,
            source_type=clean_source_type,
            tags=list(tags or []),
            region_hint=region,
            department_hint=department,
            max_chars=max(1000, min(int(max_chars or 30000), 200000)),
            use_browser=bool(use_browser),
        )

    return {
        'ok': False,
        'error': '必须提供 content，或提供 url 让系统抓取后保存。',
    }
