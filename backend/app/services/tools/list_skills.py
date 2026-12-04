"""List available skills - helps the AI proactively recommend a skill to the user."""
from ..skill_loader import load_all_skills

SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'list_skills',
        'description': (
            '列出系统中所有已安装的业务技能,以及每个技能的适用场景。'
            '用户问"你能做什么"、或者你判断当前任务可以用某个专业技能处理时,先调用此工具了解可用选项。'
        ),
        'parameters': {'type': 'object', 'properties': {}},
    },
}


async def execute() -> dict:
    skills = load_all_skills()
    return {
        'count': len(skills),
        'skills': [
            {'id': s['id'], 'name': s['name'], 'description': s['description']}
            for s in skills
        ],
    }
