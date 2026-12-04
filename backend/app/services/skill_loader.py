import os, re, sys

SKILLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))), 'skills')

# P0 fix per 2026-04 audit (R3): skill_id 直接拼进 os.path.join(SKILLS_DIR, skill_id) 没有
# sanitize,允许 `../` 走出 SKILLS_DIR。一旦攻击者能控制 skill_id(目前来源 = 前端
# `?skill=` 参数),可以读 /opt/ 下任何带 SKILL.md 的目录,或扫描 references/ 文件。
# 修复: 严格白名单 — 只允许 [a-zA-Z0-9_-] 组成的扁平 id,长度 1-80。
# 同时 realpath 校验最终路径必须在 SKILLS_DIR 内(防御 symlink 攻击 + 双重保险)。
_SKILL_ID_PATTERN = re.compile(r'^[a-zA-Z0-9_-]{1,80}$')
_SKILLS_DIR_REAL = os.path.realpath(SKILLS_DIR)


def _validate_skill_id(skill_id: str) -> bool:
    """True if skill_id 是合法的扁平 id,不会让 path 走出 SKILLS_DIR。"""
    if not skill_id or not isinstance(skill_id, str):
        return False
    if not _SKILL_ID_PATTERN.match(skill_id):
        return False
    # realpath 二次校验: 即使匹配了正则,join 后的路径仍可能因 symlink 跑出去
    candidate = os.path.realpath(os.path.join(SKILLS_DIR, skill_id))
    return candidate.startswith(_SKILLS_DIR_REAL + os.sep) or candidate == _SKILLS_DIR_REAL

# mtime-based cache: one entry per skill directory. The signature is the
# max mtime of the skill's SKILL.md plus all files in its references/ dir.
# When the signature changes (file edited, reference added/removed, skill
# created), the cached entry is invalidated on next access.
#
# This avoids re-reading every SKILL.md from disk on every chat request —
# previously get_skill_by_id() called load_all_skills() which did an O(N)
# filesystem walk. Editing a skill file takes effect on the next request
# without a server restart.
_cache: dict[str, tuple[float, dict]] = {}  # {skill_id: (signature, skill_dict)}
_dir_cache: tuple[float, list[str]] = (0.0, [])  # (dir_mtime, [skill_ids])


_FRONTMATTER_RE = re.compile(r'\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n(.*)\Z', re.DOTALL)


def parse_skill_md(path):
    """读 SKILL.md, 拆 YAML frontmatter + body.

    P2 fix per 2026-04-27: 之前用 `content.split('---', 2)` + 简陋 `split(':', 1)` 解析:
      - description 里包含 `---` 会被截断
      - 不支持 multi-line YAML value (|/> block scalar)
      - 不支持 list / nested / quoting / 类型转换
    现在用 PyYAML safe_load + 严格 line-based regex:
      - frontmatter 必须从文件第一行开始 `^---\n...\n---\n`
      - body 是闭合 `---` 之后的所有内容
      - PyYAML 失败时不破坏 skill 加载, 退化成空 meta + 完整 body
    """
    with open(path, 'r', encoding='utf-8') as f:
        content = f.read()
    m = _FRONTMATTER_RE.match(content)
    if not m:
        return {}, content
    raw_yaml, body = m.group(1), m.group(2)
    try:
        import yaml
        meta = yaml.safe_load(raw_yaml) or {}
        if not isinstance(meta, dict):
            # frontmatter 是 list / scalar / null — 不算合法 SKILL frontmatter, 当作没有
            meta = {}
    except Exception as e:
        sys.stderr.write(f'[skill_loader] PyYAML parse failed for {path}: '
                         f'{type(e).__name__}: {str(e)[:120]}\n')
        meta = {}
    return meta, body


def _skill_signature(skill_dir: str) -> float:
    """Return the max mtime across SKILL.md + all reference files.

    Any edit to any tracked file bumps this number, which invalidates the cache.
    Returns 0.0 if SKILL.md is missing (skill was deleted).
    """
    skill_md = os.path.join(skill_dir, 'SKILL.md')
    if not os.path.isfile(skill_md):
        return 0.0
    sig = os.path.getmtime(skill_md)
    ref_dir = os.path.join(skill_dir, 'references')
    if os.path.isdir(ref_dir):
        sig = max(sig, os.path.getmtime(ref_dir))
        for fname in os.listdir(ref_dir):
            fpath = os.path.join(ref_dir, fname)
            if os.path.isfile(fpath) and not fname.startswith('.'):
                try:
                    sig = max(sig, os.path.getmtime(fpath))
                except OSError:
                    pass
    return sig


def _load_one_skill(skill_id: str) -> dict | None:
    """Read a single skill from disk and populate its cache entry."""
    # P0 fix per 2026-04 audit (R3): _load_one_skill 是 internal,但 load_all_skills
    # 会从 listdir 拿 skill_ids,虽然 listdir 不会返回 ../,加防御兜底以防被外部直接调。
    if not _validate_skill_id(skill_id):
        return None
    skill_dir = os.path.join(SKILLS_DIR, skill_id)
    skill_md = os.path.join(skill_dir, 'SKILL.md')
    if not os.path.isfile(skill_md):
        _cache.pop(skill_id, None)
        return None
    meta, body = parse_skill_md(skill_md)
    refs = _load_references(skill_dir)
    skill = {
        'id': skill_id,
        'name': meta.get('name', skill_id),
        'description': meta.get('description', ''),
        'prompt': body,
        'references': refs,
        'meta': meta,  # 暴露完整 frontmatter 给 build_skill_system_prompt 读 inline_references 等字段
    }
    _cache[skill_id] = (_skill_signature(skill_dir), skill)
    return skill


def load_all_skills():
    global _dir_cache
    if not os.path.isdir(SKILLS_DIR):
        return []
    # Directory mtime changes when a skill is added or removed; cheap check.
    dir_mtime = os.path.getmtime(SKILLS_DIR)
    prev_mtime, prev_ids = _dir_cache
    if dir_mtime != prev_mtime:
        skill_ids = sorted(
            name for name in os.listdir(SKILLS_DIR)
            if os.path.isfile(os.path.join(SKILLS_DIR, name, 'SKILL.md'))
        )
        _dir_cache = (dir_mtime, skill_ids)
    else:
        skill_ids = prev_ids

    result = []
    for sid in skill_ids:
        skill = get_skill_by_id(sid)
        if skill:
            result.append(skill)
    return result


# 接受作 reference 的文本格式. 实测 ppt-course-designer 用 .json 给 AI 看完整
# 课件结构示例; policy-collector 可能用 .csv 给政策清单. 这些都是合法的"AI 可读
# 文本资源", 跟 .md 同等对待. 二进制 (.png/.zip/.docx) 仍然过滤掉.
_REFERENCE_TEXT_EXTS = frozenset({'.md', '.txt', '.json', '.yaml', '.yml',
                                   '.toml', '.csv', '.tsv', '.xml', '.html'})


def _load_references(skill_dir):
    """加载 references/ 下的文本文件作为 skill 的可加载上下文.

    P3 fix per 2026-04-27: 之前对所有非 dotfile 调 open(utf-8) 然后 except pass,
    意味着 .png/.zip 等二进制会进入循环但 silent 失败 — refs 字典里不出现, 但日志
    没任何痕迹, debug 时找不到为什么 reference 没生效.
    现在用白名单 _REFERENCE_TEXT_EXTS, 二进制显式跳过并打 stderr 提示.
    白名单包含 .md/.json/.yaml/.csv 等常见文本格式 — ppt-course-designer 实际用
    .json 给 AI 喂完整课件结构示例, 这是合规使用.
    """
    refs = {}
    ref_dir = os.path.join(skill_dir, 'references')
    if not os.path.isdir(ref_dir):
        return refs
    for fname in os.listdir(ref_dir):
        fpath = os.path.join(ref_dir, fname)
        if not os.path.isfile(fpath):
            continue
        if fname.startswith('.'):
            continue
        ext = os.path.splitext(fname)[1].lower()
        if ext not in _REFERENCE_TEXT_EXTS:
            sys.stderr.write(f'[skill_loader] skipping non-text reference: {fpath} '
                             f'(ext={ext!r}, expected one of {sorted(_REFERENCE_TEXT_EXTS)})\n')
            continue
        try:
            with open(fpath, 'r', encoding='utf-8') as f:
                refs[fname] = f.read()
        except (OSError, UnicodeDecodeError) as e:
            sys.stderr.write(f'[skill_loader] failed to read {fpath}: '
                             f'{type(e).__name__}: {str(e)[:120]}\n')
    return refs


def get_skill_by_id(skill_id):
    if not skill_id:
        return None
    # P0 fix per 2026-04 audit (R3): path traversal 防御 — 拒绝 ../ / 绝对路径 / 非法字符。
    if not _validate_skill_id(skill_id):
        return None
    skill_dir = os.path.join(SKILLS_DIR, skill_id)
    current_sig = _skill_signature(skill_dir)
    if current_sig == 0.0:
        _cache.pop(skill_id, None)
        return None
    cached = _cache.get(skill_id)
    if cached and cached[0] == current_sig:
        return cached[1]
    return _load_one_skill(skill_id)

def _parse_inline_list(raw):
    """Parse the inline_references frontmatter value.

    Accepts:
      - 'none' / 'false' / '[]' → empty set (no references inlined)
      - 'all' / unset           → None      (legacy: inline everything)
      - 'a.md, b.md'            → {'a.md', 'b.md'}
      - '["a.md", "b.md"]'      → {'a.md', 'b.md'}  (loose JSON-ish)
    """
    if raw is None:
        return None  # legacy default: inline all
    s = str(raw).strip()
    if not s or s.lower() in ('all',):
        return None
    if s.lower() in ('none', 'false', '[]', '0'):
        return set()
    s = s.strip('[]')
    items = [it.strip().strip('"').strip("'") for it in s.split(',')]
    return {it for it in items if it}


def build_skill_system_prompt(skill):
    """Build the system prompt for a skill.

    The frontmatter `inline_references` field controls which references/* files
    are inlined into the system prompt:
      - omitted        → inline all (向后兼容,但成本高)
      - "none"/"[]"    → inline none, list each as load_reference candidate
      - "a.md, b.md"   → only inline these two; the rest become load candidates

    References that aren't inlined still appear at the bottom of the prompt as
    a one-line summary so the model knows they exist and can pull them via the
    `load_reference` tool when needed (cuts ~50-90% prompt tokens for skills
    with heavy references/).
    """
    if not skill:
        return ''
    prompt = skill['prompt']
    refs = skill.get('references') or {}
    if not refs:
        return prompt

    meta = skill.get('meta') or {}
    inline_set = _parse_inline_list(meta.get('inline_references'))

    inlined = []
    listed = []
    for name, content in refs.items():
        if inline_set is None or name in inline_set:
            inlined.append((name, content))
        else:
            # 取每个 reference 的第一个非空段落开头作为简介.
            # P1 fix per 2026-04-27: 之前只跳 `#` markdown 标题和 `---` 分隔符行,
            # 但 YAML frontmatter 内部的 `name:`/`description:`/`stage:` 字段都不以
            # # 或 --- 开头, 它们被错误当作"第一段实质内容"取走 — 实际效果是 routing
            # 摘要变成 `name: course-requirement-persona-definition` 这种英文 ID,
            # 对 LLM 选哪个 reference 没任何信息量. 加状态机正确跳过 frontmatter 块.
            #
            # 严格定义: frontmatter 必须 *文件第一行* 就是 `---`. 否则视为没有 frontmatter
            # (中间出现的 `---` 是 markdown 水平分隔线, 不该启动状态机).
            lines = content.splitlines()
            start_idx = 0
            if lines and lines[0].strip() == '---':
                # 找闭合 ---
                for i in range(1, len(lines)):
                    if lines[i].strip() == '---':
                        start_idx = i + 1
                        break
            first_line = ''
            for raw in lines[start_idx:]:
                ln = raw.strip()
                # 跳 markdown 标题和零散的 --- 水平分隔线
                if ln and not ln.startswith('#') and ln != '---':
                    first_line = ln[:80]
                    break
            listed.append((name, first_line or content[:80].replace('\n', ' ')))

    if inlined:
        prompt += '\n\n--- 参考资料 ---'
        for name, content in inlined:
            prompt += f'\n\n### {name}\n{content}'
    if listed:
        prompt += '\n\n## 可加载的参考资料(用 load_reference 工具按需获取,不会自动 inline)'
        for name, summary in listed:
            prompt += f'\n- `{name}` — {summary}'
    return prompt
