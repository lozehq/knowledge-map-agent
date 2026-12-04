from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
source = (ROOT / 'backend' / 'app' / 'services' / 'job_runner.py').read_text(encoding='utf-8')

assert "'thinkOn': True" in source, 'job_runner worker cfg must enable thinkOn by default'
assert "'cfg': {" in source, 'worker input cfg block missing'

print('ok: worker cfg enables thinkOn')
