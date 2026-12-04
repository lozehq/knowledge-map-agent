"""按需加载 skill reference 文件。

设计动机:`build_skill_system_prompt` 默认会把 references/* 全部 inline 进
system prompt,导致单次请求 system_len 很容易飙到 30K-90K 字符,在 ModelScope
等按"system+history+max_tokens 一次性预扣"的预付费网关上会立刻 429。

此工具让 skill 作者把"必备方法论"留在 SKILL.md 主体,把"深度细节 / 完整示例
/ 质检规则"放进 references/,LLM 看到 SKILL.md 末尾的"可加载参考资料"列表后
按需调用本工具拉取具体 reference,避免无差别 inline。

安全:_skill_id 由 chat.py 在 execute_tool 调用前后端注入,LLM 提交的 args 里
不会带这个字段(被 SCHEMA 屏蔽了);实际文件路径用 realpath + 前缀比对防穿透。
"""
import os
from ..skill_loader import SKILLS_DIR as _SKILLS_RAW

# R3++ 紧急修复 (2026-04-26): 之前这里独立用 dirname × 4 计算 _SKILLS_DIR,
# 但 load_reference.py 在 backend/app/services/tools/ (4 层深),
# 而 skill_loader.py 在 backend/app/services/ (3 层深), 同样 dirname × 4 在两个文件
# 算出来一个差一层 — 这里算成了 backend/skills (错), skill_loader 算成项目根/skills (对).
# 表象: chat 用 ai-knowledge-decomposition 技能 → 模型调 load_reference → 返回
#   "skill 'ai-knowledge-decomposition' 没有 references/ 目录" — 实际目录有 5 个 .md.
# 修复: 直接复用 skill_loader.SKILLS_DIR (单一真相), 以后路径改只需改一处.
_SKILLS_DIR = os.path.realpath(_SKILLS_RAW)
_MAX_CHARS = 30000


SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'load_reference',
        'description': (
            '加载当前 skill 的参考资料文件(references/ 下的 .md 文档),'
            '获取深度方法论 / 完整示例 / 质检规则等。'
            'SKILL.md 末尾会列出当前 skill 可加载的参考清单及用途。'
            '不要传入 SKILL.md; 当前 SKILL.md 主提示已经自动注入。'
            '只在确实需要深度细节时调用,避免重复加载相同 reference。'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'name': {
                    'type': 'string',
                    'description': 'references/ 下的参考文件名,例如 "decomposition-methodology.md"; 不要填写 "SKILL.md"',
                },
            },
            'required': ['name'],
        },
    },
}


async def execute(name: str = '', _skill_id: str = '') -> dict:
    """_skill_id 由 chat.py 在 execute_tool 调用前注入,LLM 不可见。"""
    if not _skill_id:
        return {'error': '当前会话没有关联 skill,无法加载参考资料'}
    if not name or not isinstance(name, str):
        return {'error': '参数 name 不能为空'}

    skill_dir = os.path.realpath(os.path.join(_SKILLS_DIR, _skill_id))
    ref_dir = os.path.realpath(os.path.join(skill_dir, 'references'))

    # skill_id 自身防穿透:必须落在 SKILLS_DIR 之下
    if not skill_dir.startswith(_SKILLS_DIR + os.sep):
        return {'error': '非法 skill 路径'}
    if not os.path.isdir(ref_dir):
        return {'error': f'skill "{_skill_id}" 没有 references/ 目录'}

    fpath = os.path.realpath(os.path.join(ref_dir, name))
    # 文件名防穿透:必须落在 ref_dir 之下
    if not fpath.startswith(ref_dir + os.sep):
        return {'error': '非法文件名(路径穿透)'}
    if not os.path.isfile(fpath):
        try:
            avail = sorted(f for f in os.listdir(ref_dir) if not f.startswith('.') and f.endswith('.md'))
        except OSError:
            avail = []
        if name == 'SKILL.md':
            return {
                'error': 'SKILL.md 是当前技能主提示,已经自动注入; load_reference 只能读取 references/ 下的可加载参考资料。',
                'available': avail,
            }
        return {'error': f'参考资料 "{name}" 不存在', 'available': avail}

    try:
        with open(fpath, 'r', encoding='utf-8') as f:
            content = f.read()
    except OSError as e:
        return {'error': f'读取失败: {e}'}

    truncated = len(content) > _MAX_CHARS
    return {
        'name': name,
        'skill': _skill_id,
        'char_count': len(content),
        'content': content[:_MAX_CHARS] + ('\n\n...[已截断]' if truncated else ''),
        'truncated': truncated,
    }
