from ..config import API_SOURCES, EMBEDDING_MODEL


def _norm(value: str) -> str:
    return str(value or '').strip().lower()


def chat_models_for_source(source: dict, embedding_model: str | None = None) -> list[str]:
    hidden = _norm(EMBEDDING_MODEL if embedding_model is None else embedding_model)
    return [
        model for model in (source.get('models') or [])
        if _norm(model) != hidden
    ]


def _source_model_set(source: dict, key: str) -> set[str]:
    value = (source or {}).get(key)
    if isinstance(value, str):
        return {item.strip() for item in value.split(',') if item.strip()}
    if isinstance(value, (set, list, tuple)):
        return {str(item).strip() for item in value if str(item).strip()}
    return set()


def model_capabilities(model: str, *, source: dict | None = None, embedding_model: str | None = None) -> dict:
    selected_model = str(model or '').strip()
    active_embedding_model = EMBEDDING_MODEL if embedding_model is None else embedding_model
    is_embedding = _norm(selected_model) == _norm(active_embedding_model)
    source = source or {}
    source_models = set(source.get('models') or [])
    is_known = not source_models or selected_model in source_models
    is_chat = bool(selected_model and is_known and not is_embedding)
    tool_models = _source_model_set(source, 'tool_models') | _source_model_set(source, 'tool_capable_models')
    reasoning_models = _source_model_set(source, 'reasoning_models')
    vision_models = _source_model_set(source, 'vision_models')
    json_models = _source_model_set(source, 'json_models')
    if not reasoning_models:
        lower = selected_model.lower()
        is_reasoning = any(token in lower for token in ('glm-5.1', 'deepseek', 'reasoner', 'thinking', 'r1'))
    else:
        is_reasoning = selected_model in reasoning_models
    return {
        'chat': is_chat,
        'generation': is_chat,
        'embedding': is_embedding,
        'tools': is_chat and selected_model in tool_models,
        'reasoning': is_chat and is_reasoning,
        'vision': is_chat and selected_model in vision_models,
        'json': is_chat and (not json_models or selected_model in json_models),
    }


def chat_sources(sources: list[dict] | None = None, embedding_model: str | None = None, include_capabilities: bool = False) -> list[dict]:
    out = []
    for source in (API_SOURCES if sources is None else sources) or []:
        models = chat_models_for_source(source, EMBEDDING_MODEL if embedding_model is None else embedding_model)
        if models:
            item = {'name': source.get('name'), 'models': models}
            if include_capabilities:
                item['capabilities'] = {
                    model: model_capabilities(model, source=source, embedding_model=EMBEDDING_MODEL if embedding_model is None else embedding_model)
                    for model in models
                }
            out.append(item)
    return out


def validate_chat_model_selection(
    source_idx,
    model,
    *,
    sources: list[dict] | None = None,
    embedding_model: str | None = None,
) -> str | None:
    active_sources = API_SOURCES if sources is None else sources
    active_embedding_model = EMBEDDING_MODEL if embedding_model is None else embedding_model
    try:
        idx = int(source_idx)
    except (TypeError, ValueError):
        return 'sourceIdx 必须是非负整数'
    if idx < 0 or idx >= len(active_sources or []):
        return 'sourceIdx 无效,请刷新模型列表后重试'
    selected_model = str(model or '').strip()
    if not selected_model:
        return 'model 不能为空'
    if _norm(selected_model) == _norm(active_embedding_model):
        return f'{active_embedding_model} 是知识库向量模型,不能用于聊天;请选择聊天模型'
    source = active_sources[idx] or {}
    if selected_model not in chat_models_for_source(source, active_embedding_model):
        # R10 (2026-05-07): 老 chat session 残留的 model 名 (如 deepseek-v4-pro)
        # 通过 source.model_alias 在 ai_proxy 转发前还原成真实 model ID. validate
        # 这一层也认 alias key, 不然入口直接 400 reject 用户看到"服务调试中".
        # alias 表里有这个 key + 目标 model 也在 source.models 里 → 放行.
        alias_table = (source or {}).get('model_alias') or {}
        target = alias_table.get(selected_model)
        if target and target in chat_models_for_source(source, active_embedding_model):
            return None
        return f'聊天模型不可用: {selected_model}. 请刷新模型列表后重试'
    return None


def resolve_chat_model_with_fallback(
    source_idx,
    model,
    *,
    sources: list[dict] | None = None,
    embedding_model: str | None = None,
) -> tuple[str, bool, str | None]:
    """R10b (2026-05-07): chat 入口 model 解析 — 容忍老 session 孤儿名.

    Returns: ``(resolved_model, fallback_used, reason)``
        - 如果 model 通过 validate (在 source.MODELS 或 alias 表) → 原样返回.
          ``fallback_used=False, reason=None``.
        - 如果 model 既不在 MODELS 也不在 alias 表 → silently fallback 到
          source 第一个真实 chat model. ``fallback_used=True, reason='聊天模型不可用: xxx'``.
          调用方应该写 log 提醒运维, 但不应该 400.
        - 如果 source_idx 无效 / model 是 embedding model / source 无任何 chat model
          (非孤儿场景, 是更明确的错误) → 抛 ``ValueError`` 让 caller 400.

    设计动机:
      生产 DB 里有 130+ 条历史 chat_sessions / generations 记录的 model 名是
      旧网关时代的孤儿 (gpt-5.4-mini 等). 用户重发就 400 看到"服务调试中"严重
      误导. 这个 resolver 给 chat 入口提供 silent fallback 能力, 让老用户的
      老会话照常工作; 同时 log warning 方便运维清理 DB.

      jobs 路径 (跑 30 分钟的代价) 仍用原 validate + 400, 不应该 silent
      switch model 浪费用户时间.
    """
    err = validate_chat_model_selection(
        source_idx, model, sources=sources, embedding_model=embedding_model,
    )
    if err is None:
        return str(model).strip(), False, None

    # validate 失败的几种情况: 区分硬错误 vs 可 fallback 的孤儿名
    active_sources = API_SOURCES if sources is None else sources
    active_embedding_model = EMBEDDING_MODEL if embedding_model is None else embedding_model
    selected_model = str(model or '').strip()

    # 硬错误: source_idx 无效 / model 空 / 是 embedding model — 直接抛
    if 'sourceIdx' in err or '不能为空' in err or '知识库' in err:
        raise ValueError(err)

    # 剩下的 = 'xxx 不可用' 类孤儿名 → fallback 到 source 第一个真实 chat model
    try:
        idx = int(source_idx)
    except (TypeError, ValueError):
        raise ValueError(err)
    source = (active_sources or [{}])[idx] or {}
    candidates = chat_models_for_source(source, active_embedding_model)
    if not candidates:
        # source 完全没 chat model — 仍然抛, 不能瞎 fallback
        raise ValueError(f'{err} (source 无可用 chat 模型)')
    return candidates[0], True, f'{err} (原始名: {selected_model})'
