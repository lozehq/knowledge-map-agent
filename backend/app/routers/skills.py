"""Skills API.

P2 (2026-04): 在原有 list / get 基础上加 mtime / cache 状态字段, 给前端
SkillsView 页面展示"上次更新时间 / 缓存命中状态 / references 数量"等元信息.

2026-05-04 (commit 5h Phase 1): 加 PUT /api/skills/{id} 支持前端"编辑"按钮
直接改 SKILL.md. "试运行" 故意没有 backend endpoint — 通过 navigate 到
/chat/new?skill=<id> 复用聊天通路即可,不重复造一个一次性 LLM 调用入口.

2026-05-12: 加 PUT /api/skills/{id}/references/{filename} (编辑参考文件) +
DELETE /api/skills/{id} (整 skill 目录删除, 不可逆).
"""
import os
import re
import shutil
import stat
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends, HTTPException
from ..middleware.auth import get_current_user
from ..services import skill_loader as _sl
from ..services.skill_loader import load_all_skills, get_skill_by_id, _validate_skill_id

router = APIRouter(prefix='/api/skills', tags=['技能'])


def _format_mtime(ts: float) -> str:
    """Unix ts → ISO 8601 (Asia/Shanghai). 0 / None → 空串."""
    if not ts:
        return ''
    return datetime.fromtimestamp(ts, tz=timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')


_SAFE_DEFAULT_META = {'mtime': 0.0, 'mtime_iso': '', 'ref_count': 0, 'cached': False}


def _skill_metadata(skill_id: str) -> dict:
    """计算 skill 的 mtime / cache / ref 统计, 不读 SKILL.md 全文(性能).

    防御性: skill_id 为 None / 非字符串 / 非法格式 时返回安全默认, 不抛异常.
    路径校验最终由 skill_loader._validate_skill_id 在 get_skill_by_id 里做,
    本函数只是做一层入口防御 + os.path.isdir 校验.
    """
    if not isinstance(skill_id, str) or not skill_id:
        return dict(_SAFE_DEFAULT_META)
    skill_dir = os.path.join(_sl.SKILLS_DIR, skill_id)
    if not os.path.isdir(skill_dir):
        return dict(_SAFE_DEFAULT_META)
    sig = _sl._skill_signature(skill_dir)
    cached_entry = _sl._cache.get(skill_id)
    cached = cached_entry is not None and cached_entry[0] == sig
    ref_dir = os.path.join(skill_dir, 'references')
    ref_count = 0
    if os.path.isdir(ref_dir):
        ref_count = sum(
            1 for f in os.listdir(ref_dir)
            if not f.startswith('.') and os.path.isfile(os.path.join(ref_dir, f))
        )
    return {
        'mtime': sig,
        'mtime_iso': _format_mtime(sig),
        'ref_count': ref_count,
        'cached': cached,
    }


@router.get('')
async def list_skills(user=Depends(get_current_user)):
    """列表视图: id / name / description + mtime / ref_count / cache 状态.

    不返回 prompt 全文(那部分在 GET /api/skills/{id} 单独取), 让首屏列表快.
    """
    skills = load_all_skills()
    out = []
    for s in skills:
        meta = _skill_metadata(s['id'])
        out.append({
            'id': s['id'],
            'name': s['name'],
            'description': s['description'],
            **meta,
        })
    return {
        'skills': out,
        'total': len(out),
        'cache_size': len(_sl._cache),
    }


@router.get('/{skill_id}')
async def get_skill(skill_id: str, user=Depends(get_current_user)):
    """详情视图: 含 SKILL.md 完整 prompt + 全部 references 内容 + 元信息."""
    skill = get_skill_by_id(skill_id)
    if not skill:
        raise HTTPException(status_code=404, detail='技能不存在')
    meta = _skill_metadata(skill_id)
    # references 是 dict {filename: content}, 给前端转成数组方便展示顺序
    refs = skill.get('references') or {}
    ref_list = [
        {'name': name, 'content': content, 'size': len(content)}
        for name, content in refs.items()
    ]
    return {
        'id': skill['id'],
        'name': skill['name'],
        'description': skill['description'],
        'prompt': skill.get('prompt', ''),
        'references': ref_list,
        'meta': skill.get('meta', {}),
        **meta,
    }


# ─────────────────────────────────────────────────────────────────────────
# 2026-05-04 (commit 5h Phase 1): PUT /api/skills/{skill_id}
# Closes the "SkillsPage 编辑" frontend stub. Writes SKILL.md atomically.
# 不允许通过 PUT 创建新 skill (避免恶意 ../escape 创建任意目录) —— 必须先在
# 文件系统上有一个空 skill 目录 + SKILL.md 占位; 前端 UI 也只对已存在 skill
# 显示编辑按钮.
# ─────────────────────────────────────────────────────────────────────────


_SKILL_NAME_MAX = 100
_SKILL_DESC_MAX = 600
_SKILL_PROMPT_MAX = 200_000  # 200KB — 远超过任何合理 skill 的体量, 防内存炸


def _yaml_quote(s: str) -> str:
    """Quote a string safely for use as a YAML scalar value.

    PyYAML's default safe-dump will quote when needed, but our SKILL.md
    files prefer compact double-quoted strings for human readability.
    Escape backslash + double-quote, wrap in `"`. Newlines are forbidden
    in name/description (frontend already validates) but we still escape
    them defensively as `\\n` to keep the frontmatter parseable.
    """
    if s is None:
        return '""'
    escaped = s.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', '')
    return f'"{escaped}"'


def _build_skill_md(name: str, description: str, prompt_body: str, extra_meta: dict | None = None) -> str:
    """Reassemble a SKILL.md from the editable parts + preserved frontmatter.

    The frontend edit form only exposes name / description / prompt body;
    other frontmatter keys (e.g. inline_references — see build_skill_system_prompt
    in skill_loader for what those control) MUST round-trip untouched, otherwise
    skills with carefully tuned references/* loading break the moment a user
    saves the prompt body. We pass the original `extra_meta` dict (everything
    except name + description) and serialize it back verbatim above body.
    """
    lines = ['---']
    lines.append(f'name: {_yaml_quote(name)}')
    lines.append(f'description: {_yaml_quote(description)}')
    if extra_meta:
        for k, v in extra_meta.items():
            if k in ('name', 'description'):
                continue  # already written
            # Best-effort reserialize: scalars get quoted, lists/dicts go via
            # yaml.safe_dump (one-line flow style). If the original frontmatter
            # had multi-line block scalars they'll be flattened — acceptable
            # tradeoff vs. building a full YAML round-tripper.
            if isinstance(v, (str, int, float, bool)) or v is None:
                if isinstance(v, str):
                    lines.append(f'{k}: {_yaml_quote(v)}')
                else:
                    lines.append(f'{k}: {v if v is not None else "null"}')
            else:
                try:
                    import yaml
                    rendered = yaml.safe_dump(v, default_flow_style=True, allow_unicode=True).strip()
                    lines.append(f'{k}: {rendered}')
                except Exception:
                    # Last resort: skip the key rather than corrupting the file.
                    continue
    lines.append('---')
    # Body content gets a single newline separator + the prompt as-is. We
    # don't strip trailing whitespace because skill authors sometimes use
    # explicit trailing newlines for prompt formatting cues.
    return '\n'.join(lines) + '\n' + (prompt_body or '')


@router.put('/{skill_id}')
async def update_skill(skill_id: str, payload: dict, user=Depends(get_current_user)):
    """Update an existing skill's name / description / prompt body.

    Body: {name?: str, description?: str, prompt?: str}
    Missing keys preserve current value. Frontmatter keys other than name/
    description (e.g. inline_references) round-trip untouched.

    Path safety: skill_id is validated by `_validate_skill_id` (whitelist
    [A-Za-z0-9_-]{1,80}) + a defensive realpath check ensuring the SKILL.md
    we resolve actually lives under SKILLS_DIR. Without both we'd be open
    to symlink-walk attacks where someone planted a symlink in skills/.
    """
    if not _validate_skill_id(skill_id):
        raise HTTPException(400, '非法 skill_id')

    skill_dir = os.path.join(_sl.SKILLS_DIR, skill_id)
    skill_md_path = os.path.join(skill_dir, 'SKILL.md')

    # Realpath defense: make sure the resolved file is inside SKILLS_DIR.
    # Belt-and-suspenders with _validate_skill_id, but cheap insurance.
    real_md = os.path.realpath(skill_md_path)
    real_root = os.path.realpath(_sl.SKILLS_DIR)
    if not real_md.startswith(real_root + os.sep) and real_md != real_root:
        raise HTTPException(400, 'skill_id 路径校验失败')

    if not os.path.isfile(skill_md_path):
        # PUT only updates existing skills — 404 is more honest than silent-
        # create when the directory doesn't exist (which would imply we just
        # made up a new skill the user probably didn't intend).
        raise HTTPException(404, '技能不存在')

    # Load current state to preserve unspecified fields.
    current = get_skill_by_id(skill_id)
    if not current:
        raise HTTPException(404, '技能不存在或加载失败')

    name = payload.get('name', current.get('name', skill_id))
    description = payload.get('description', current.get('description', ''))
    prompt_body = payload.get('prompt', current.get('prompt', ''))

    if not isinstance(name, str) or not name.strip():
        raise HTTPException(400, 'name 不能为空')
    if len(name) > _SKILL_NAME_MAX:
        raise HTTPException(400, f'name 不能超过 {_SKILL_NAME_MAX} 字符')
    if not isinstance(description, str):
        raise HTTPException(400, 'description 必须是字符串')
    if len(description) > _SKILL_DESC_MAX:
        raise HTTPException(400, f'description 不能超过 {_SKILL_DESC_MAX} 字符')
    if not isinstance(prompt_body, str):
        raise HTTPException(400, 'prompt 必须是字符串')
    if len(prompt_body) > _SKILL_PROMPT_MAX:
        raise HTTPException(400, f'prompt 不能超过 {_SKILL_PROMPT_MAX // 1000}K 字符')

    # Newlines in name/description trip up the YAML 1-line scalar — reject
    # rather than silently strip, so the user sees what we did with their input.
    if '\n' in name or '\r' in name:
        raise HTTPException(400, 'name 不能包含换行')
    if '\n' in description.split('\n', 1)[0] and len(description.split('\n', 1)) > 1:
        # Allow newlines in description but warn — actually let's just reject:
        # description shows in tooltips and 1-line cards on the frontend, and
        # multiline values would force a YAML block scalar which our quote
        # function doesn't emit.
        raise HTTPException(400, 'description 不能包含换行 (展示位是单行)')

    # Preserve all frontmatter keys other than name/description by passing
    # the rest of meta through. inline_references in particular must survive.
    extra_meta = {k: v for k, v in (current.get('meta') or {}).items() if k not in ('name', 'description')}
    new_content = _build_skill_md(name.strip(), description.strip(), prompt_body, extra_meta)

    # Atomic write: write to a temp file in the same directory, then os.replace.
    # Same-dir is required for POSIX rename atomicity and to avoid cross-device
    # link errors. On failure the original SKILL.md stays intact.
    tmp_path = skill_md_path + '.tmp'
    try:
        with open(tmp_path, 'w', encoding='utf-8') as f:
            f.write(new_content)
        os.replace(tmp_path, skill_md_path)
    except OSError as e:
        # Clean up tmp if rename failed; surface a 500 with the OS error so
        # ops can debug (e.g. permission errors on the skills/ mount).
        try:
            if os.path.isfile(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise HTTPException(500, f'写入 SKILL.md 失败: {e}')

    # Force cache invalidation by deleting the cached entry. Strictly speaking
    # the mtime-based signature in skill_loader would auto-invalidate on next
    # access, but the new file's mtime might equal the old (sub-second writes
    # on some filesystems) so we evict explicitly.
    _sl._cache.pop(skill_id, None)

    # Reload + return canonical view (same shape as GET /api/skills/{id}).
    refreshed = get_skill_by_id(skill_id)
    if not refreshed:
        raise HTTPException(500, '保存后重新加载技能失败,请检查 SKILL.md 格式')
    meta = _skill_metadata(skill_id)
    return {
        'id': refreshed['id'],
        'name': refreshed['name'],
        'description': refreshed['description'],
        'prompt': refreshed.get('prompt', ''),
        **meta,
    }


# ─────────────────────────────────────────────────────────────────────────
# 2026-05-12: PUT /api/skills/{skill_id}/references/{filename}
# 前端 SkillsPage references 列表之前是纯展示, 用户报告"无法查看和编辑这些".
# 查看走 GET /api/skills/{id} 已返回 content; 这里补编辑通路.
#
# 安全约束 (与 PUT /api/skills/{id} 同款):
#   - skill_id 走 _validate_skill_id 白名单
#   - filename 走独立白名单 ^[a-zA-Z0-9._-]{1,120}\.md$, 不允许 / 或 .. 或非 .md
#   - 必须是已存在的文件 (不创建新 reference, 避免被滥用为任意 .md 写入)
#   - realpath 二重校验: 解析后路径必须仍在 SKILLS_DIR/<skill_id>/references/ 下
#   - content 大小复用 _SKILL_PROMPT_MAX (200KB)
# ─────────────────────────────────────────────────────────────────────────


_REF_FILENAME_PATTERN = re.compile(r'^[a-zA-Z0-9._-]{1,120}\.md$')


def _validate_reference_filename(filename: str) -> bool:
    """True if filename 是合法的扁平 .md 名, 不会让路径走出 references/."""
    if not filename or not isinstance(filename, str):
        return False
    # 显式拦截 path traversal / 绝对路径 / 隐藏文件; 正则再兜一层
    if '/' in filename or '\\' in filename or filename.startswith('.') or '..' in filename:
        return False
    return bool(_REF_FILENAME_PATTERN.match(filename))


@router.put('/{skill_id}/references/{filename}')
async def update_skill_reference(
    skill_id: str,
    filename: str,
    payload: dict,
    user=Depends(get_current_user),
):
    """Update an existing reference file under skills/<skill_id>/references/.

    Body: {content: str}
    Returns: {name, content, size, mtime_iso}
    """
    if not _validate_skill_id(skill_id):
        raise HTTPException(400, '非法 skill_id')
    if not _validate_reference_filename(filename):
        raise HTTPException(400, '非法 reference filename')

    content = payload.get('content', '')
    if not isinstance(content, str):
        raise HTTPException(400, 'content 必须是字符串')
    if len(content) > _SKILL_PROMPT_MAX:
        raise HTTPException(400, f'content 不能超过 {_SKILL_PROMPT_MAX // 1000}K 字符')

    skill_dir = os.path.join(_sl.SKILLS_DIR, skill_id)
    ref_dir = os.path.join(skill_dir, 'references')
    ref_path = os.path.join(ref_dir, filename)

    # Realpath defense — 跟 PUT /skills/{id} 同款, 防 symlink-walk.
    real_ref = os.path.realpath(ref_path)
    real_ref_dir = os.path.realpath(ref_dir)
    # references 路径必须严格在 references/ 目录里 (不能等于目录本身)
    if not real_ref.startswith(real_ref_dir + os.sep):
        raise HTTPException(400, 'reference 路径校验失败')
    real_root = os.path.realpath(_sl.SKILLS_DIR)
    if not real_ref.startswith(real_root + os.sep):
        raise HTTPException(400, 'reference 路径校验失败')

    if not os.path.isfile(ref_path):
        # 只允许编辑已存在的 reference, 不允许创建. 减少安全面 + 与产品语义一致
        # (references 是 skill 作者预置的, 编辑界面不该被当成"创建任意 .md").
        raise HTTPException(404, 'reference 文件不存在')

    # Atomic write — 同目录 tmp + os.replace, 失败时清理 tmp, 原文件保留.
    tmp_path = ref_path + '.tmp'
    try:
        with open(tmp_path, 'w', encoding='utf-8') as f:
            f.write(content)
        os.replace(tmp_path, ref_path)
    except OSError as e:
        try:
            if os.path.isfile(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise HTTPException(500, f'写入 reference 失败: {e}')

    # 失效 skill cache, 下次 GET /api/skills/{id} 会重新读 references/.
    _sl._cache.pop(skill_id, None)

    return {
        'name': filename,
        'content': content,
        'size': len(content),
        'mtime_iso': _format_mtime(os.path.getmtime(ref_path)),
    }


# ─────────────────────────────────────────────────────────────────────────
# 2026-05-12: DELETE /api/skills/{skill_id}
# 删除整个 skills/<skill_id>/ 目录. 不可逆. 前端走"输入 skill_id 确认"的模态
# 兜底, 这里只做路径安全 + 原子执行. 产品语义: 这些技能是仓库里管理的资源,
# 删除后靠 git 恢复, 后端不搞回收站.
# ─────────────────────────────────────────────────────────────────────────


def _rmtree_onerror(func, path, _exc_info):
    """Windows 下 git 克隆出来的文件有时带只读位, shutil.rmtree 会 PermissionError.

    onerror 回调: 清掉只读位再重试一次. 仍失败则原样抛, 让外层 OSError 分支处理.
    POSIX 上只读位不影响目录内文件删除, 这个分支基本不会触发.
    """
    try:
        os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass
    func(path)


@router.delete('/{skill_id}')
async def delete_skill(skill_id: str, user=Depends(get_current_user)):
    """Delete the entire skills/<skill_id>/ directory (SKILL.md + references/ + assets/ + scripts/).

    Safety:
      - skill_id 走 _validate_skill_id 白名单
      - realpath 二重校验: 解析后的目录必须仍严格在 SKILLS_DIR 下, 且不等于 SKILLS_DIR 本身
      - 目录不存在 → 404 (不 silently succeed)
      - shutil.rmtree with onerror → 清只读位后 retry, 兜 Windows git-checkout 场景

    Cache invalidation:
      - _cache.pop(skill_id) — 单 skill 条目立即失效
      - _dir_cache 重置为 (0.0, []) — 下次 list_skills 会重读目录 (目录 mtime 已变, 但显式重置更稳)
    """
    if not _validate_skill_id(skill_id):
        raise HTTPException(400, '非法 skill_id')

    skill_dir = os.path.join(_sl.SKILLS_DIR, skill_id)

    # Realpath 二重校验 — 跟 PUT /skills/{id} 同款
    real_dir = os.path.realpath(skill_dir)
    real_root = os.path.realpath(_sl.SKILLS_DIR)
    if real_dir == real_root:
        # 等于根目录 — 绝对禁止 (正则已经挡了, 这是 belt-and-suspenders)
        raise HTTPException(400, 'skill_id 路径校验失败')
    if not real_dir.startswith(real_root + os.sep):
        raise HTTPException(400, 'skill_id 路径校验失败')

    if not os.path.isdir(skill_dir):
        raise HTTPException(404, '技能不存在')

    try:
        shutil.rmtree(skill_dir, onerror=_rmtree_onerror)
    except OSError as e:
        raise HTTPException(500, f'删除技能目录失败: {e}')

    # 显式失效缓存. _dir_cache 是 module-level tuple, 需要 rebind 不是 mutate.
    _sl._cache.pop(skill_id, None)
    _sl._dir_cache = (0.0, [])

    return {'ok': True, 'id': skill_id}

