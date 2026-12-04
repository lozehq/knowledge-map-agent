"""Render a ppt-course-designer JSON design into a downloadable .pptx.

Delegates the actual rendering to the skill's `generate_pptx.py` script in
a subprocess. Subprocess isolation + timeout prevents a pathological design
(infinite loop in layout fallback, huge image dimension) from taking down
the FastAPI worker. Also means we use whichever Python has `python-pptx`
installed without coupling the backend venv to the skill's deps graph.
"""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from .. import downloads

# Path layout on the production server. The local Windows dev environment
# doesn't have the venv or the skill scripts installed — the tool will fail
# gracefully there, which is fine: pptx generation is a production feature.
_SCRIPT = os.getenv('KM_PPTX_SCRIPT', '/opt/knowledge-map-agent/skills/ppt-course-designer/scripts/generate_pptx.py')
_VENV_PY = os.getenv('KM_PPTX_PYTHON', '/opt/knowledge-map-agent/backend/.venv/bin/python')
_FAILURE_DUMP_DIR = Path(os.getenv('KM_PPTX_FAILURE_DIR', '/tmp/pptx_failures'))
_TIMEOUT_SEC = 60
# Cap at 512KB — the biggest real designs I've seen are <80KB. Anything
# larger is either a bug or a DoS probe, and the subprocess would OOM
# before rendering anyway.
_MAX_DESIGN_BYTES = 512 * 1024

SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'generate_pptx',
        'description': (
            '把 ppt-course-designer 技能产出的 JSON 设计一键渲染为可下载的 .pptx 文件。'
            '仅在 ppt-course-designer 技能下调用。'
            '【硬性要求 - 任何一条不满足都会返回 error】'
            '(1) design 是对象(非字符串); '
            '(2) design.deck 含 scene/style/title; '
            '(3) design.pages 是非空数组(至少1页,典型5-15页); '
            '(4) 每个 page 含 page_type_hint(12种枚举之一:cover/toc/chapter/single_point/'
            'three_points/four_points/comparison/process/definition/data_highlight/quote/summary/closing) '
            '和 content 对象。'
            '【失败处理】如返回 {error:"..."},根据 error 立即在同一轮补全字段重新调用,禁止放弃或输出 bash 命令兜底。'
            '【成功处理】返回 {download_url, filename, size, pages},必须以 '
            '[📥 下载 xxx.pptx](url) Markdown 链接形式给用户。'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'design': {
                    'type': 'object',
                    'description': (
                        '完整 JSON 设计对象 (必需,非字符串)。'
                        '结构: {deck: {scene, style, title}, pages: [{page_type_hint, content}, ...]}。'
                        'pages 不能为空数组。'
                    ),
                    'properties': {
                        'deck': {
                            'type': 'object',
                            'description': '主题配置',
                            'properties': {
                                'scene': {
                                    'type': 'string',
                                    'description': '场景: proposal_mode (商业汇报) 或 courseware_mode (课件)',
                                },
                                'style': {
                                    'type': 'string',
                                    'description': '风格: black_gold / minimal_white / teaching_clear',
                                },
                                'title': {
                                    'type': 'string',
                                    'description': '整个 PPT 的主标题',
                                },
                            },
                            'required': ['scene', 'style', 'title'],
                        },
                        # OpenAI strict schema REQUIRES `items` on any array type.
                        # Previous revision declared `type: array` + `minItems: 1`
                        # but no items → 400 "array schema missing items". Describe
                        # each page element explicitly so the model also sees the
                        # required per-page shape at the schema level, not just in
                        # description prose (which it sometimes ignores).
                        'pages': {
                            'type': 'array',
                            'description': '页面列表 (非空,典型 5-15 页)',
                            'minItems': 1,
                            'items': {
                                'type': 'object',
                                'description': '单页定义',
                                'properties': {
                                    'page_type_hint': {
                                        'type': 'string',
                                        'description': (
                                            '页型枚举 (必填,12选1): cover / toc / chapter / '
                                            'single_point / three_points / four_points / '
                                            'comparison / process / definition / data_highlight / '
                                            'quote / summary / closing'
                                        ),
                                    },
                                    'content': {
                                        'type': 'object',
                                        'description': (
                                            '页面内容 (必填,字段依 page_type_hint 而异)。'
                                            '例:cover→{title,subtitle}; three_points→{title,points:[{title,desc},...]}; '
                                            'quote→{quote}; data_highlight→{title,value,unit,desc}'
                                        ),
                                    },
                                },
                                'required': ['page_type_hint', 'content'],
                            },
                        },
                    },
                    'required': ['deck', 'pages'],
                },
                'filename': {
                    'type': 'string',
                    'description': '建议文件名 (可选,不含 .pptx 后缀)。例:"2026杭州AI政策解读"',
                },
            },
            'required': ['design'],
        },
    },
}


async def execute(design=None, filename: str = '') -> dict:
    if not isinstance(design, dict) or not design:
        return {'error': 'design 参数必须是包含 deck/pages 的 JSON 对象'}
    pages = design.get('pages')
    if not isinstance(pages, list) or not pages:
        return {'error': 'design.pages 不能为空'}

    # Budget check before spawning subprocess — refuse pathological payloads
    # early so we don't waste fork+exec on something that'll OOM anyway.
    try:
        serialized = json.dumps(design, ensure_ascii=False)
    except Exception as e:
        return {'error': f'design 不可 JSON 序列化: {e}'}
    if len(serialized.encode('utf-8')) > _MAX_DESIGN_BYTES:
        return {'error': f'JSON 超过 {_MAX_DESIGN_BYTES // 1024}KB 上限,请拆分或精简'}

    # Sanitize suggested filename: strip path separators (sandbox escape) +
    # cap length. Empty / whitespace-only falls back to a generic label.
    suggested = (filename or 'presentation').strip()
    suggested = suggested.replace('/', '_').replace('\\', '_').replace('..', '_')[:80]
    if not suggested:
        suggested = 'presentation'
    if not suggested.lower().endswith('.pptx'):
        out_name = f'{suggested}.pptx'
    else:
        out_name = suggested

    if not os.path.exists(_SCRIPT):
        return {'error': f'渲染脚本不存在: {_SCRIPT} (仅生产环境可用)'}
    python_bin = _VENV_PY if os.path.exists(_VENV_PY) else sys.executable

    workdir = Path(tempfile.mkdtemp(prefix='km-pptx-'))
    design_path = workdir / 'design.json'
    output_path = workdir / 'output.pptx'
    # R3++ (2026-04-26) 失败 design 持久化目录 — finally 块在 returncode != 0 时
    # 把 design.json 复制到这里供事后复现, 不删 workdir 里的临时文件. 这样运维
    # SSH 上去能直接 ls /tmp/pptx_failures/ 拿到 LLM 实际传的 design 跑一遍脚本
    # 复现真实异常 (而不是只看 4000 字截断的 traceback).
    failure_dump_dir = _FAILURE_DUMP_DIR
    failure_dump_dir.mkdir(parents=True, exist_ok=True)
    rendered_ok = False
    try:
        design_path.write_text(serialized, encoding='utf-8')
        proc = await asyncio.create_subprocess_exec(
            python_bin, _SCRIPT,
            '--input', str(design_path),
            '--output', str(output_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            return {'error': f'渲染超时 ({_TIMEOUT_SEC}s)'}

        if proc.returncode != 0:
            # R3++ (2026-04-26) 把截断从 400 字符提到 4000. Traceback 头是
            # 'Traceback (most recent call last):\n  File "/opt/knowledge-map-agent/skills/.../generate_pptx.py", line N, in funcname\n'
            # 路径含 CJK 占多字节 (UTF-8 一字 3 字节), 加上深嵌套调用栈, 400 字符常常
            # 在 File 路径里就被吃掉, line/exception type 都看不到. 4000 字符够装下完整
            # 5-10 层调用栈. 仍然给 LLM 看, 让它能根据真实异常调整 design.
            # 同时把脚本的 stdout 也保留 (脚本会 print [P01] cover - ... 标记进度,
            # 知道渲染挂在第几页有助于定位).
            stderr_text = (stderr or b'').decode('utf-8', 'replace').strip()
            stdout_text = (stdout or b'').decode('utf-8', 'replace').strip()
            combined = stderr_text or stdout_text
            if stderr_text and stdout_text:
                combined = f'STDOUT (progress markers):\n{stdout_text}\n\nSTDERR (traceback):\n{stderr_text}'
            return {'error': f'脚本失败 (exit={proc.returncode}):\n{combined[:4000]}'}
        if not output_path.exists():
            return {'error': '脚本退出 0 但未生成输出文件'}

        # Hand the file off to the downloads registry — it moves the file out
        # of workdir into its own storage and gives us a token+url.
        entry = downloads.register(
            str(output_path),
            out_name,
            mime='application/vnd.openxmlformats-officedocument.presentationml.presentation',
        )
        rendered_ok = True
        return {
            'download_url': entry['download_url'],
            'filename': entry['filename'],
            'size': entry['size'],
            'pages': len(pages),
        }
    finally:
        # R3++ 失败时保留 design.json 供复现 — 在删 workdir 之前先 dump 一份.
        # 成功时不 dump, /tmp 不要堆积. 失败时按时间戳 + uuid 命名避免冲突.
        if not rendered_ok and design_path.exists():
            try:
                import time as _t, shutil as _sh
                failure_dump_dir.mkdir(exist_ok=True, parents=True)
                ts = _t.strftime('%Y%m%d-%H%M%S')
                fail_name = f'failed-{ts}-{workdir.name[-8:]}.json'
                _sh.copy(str(design_path), str(failure_dump_dir / fail_name))
                # 限制保留: 只留最近 50 份失败 dump, 老的删掉
                dumps = sorted(failure_dump_dir.glob('failed-*.json'),
                               key=lambda p: p.stat().st_mtime, reverse=True)
                for old in dumps[50:]:
                    try:
                        old.unlink()
                    except OSError:
                        pass
            except OSError:
                pass  # dump 失败不影响主流程
        # Clean up scratch. Output file is already moved by registry.register,
        # but design.json + the (now empty) workdir still need to go.
        try:
            if design_path.exists():
                design_path.unlink()
            if output_path.exists():
                output_path.unlink()
            workdir.rmdir()
        except OSError:
            pass
