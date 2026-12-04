from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.database import async_session, init_db  # noqa: E402
from app.services import policy_vault  # noqa: E402
from app.services.policy_repository import export_legacy_graph_shape, import_legacy_record  # noqa: E402


def _load_json(path: Path, fallback: Any) -> Any:
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return fallback


def _load_legacy_records() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    doc_dir = policy_vault._DOC_JSON_DIR
    if not doc_dir.exists():
        return records
    for path in sorted(doc_dir.glob('*.json')):
        raw = _load_json(path, {})
        if isinstance(raw, dict) and isinstance(raw.get('document'), dict):
            records.append(raw)
    return records


def _legacy_counts(records: list[dict[str, Any]]) -> dict[str, int]:
    return {
        'documents': len(records),
        'nodes': len(_load_json(policy_vault._NODES_PATH, [])),
        'edges': len(_load_json(policy_vault._EDGES_PATH, [])),
        'evidence': len(_load_json(policy_vault._EVIDENCE_PATH, [])),
    }


def _find_orphan_edges() -> list[str]:
    nodes = _load_json(policy_vault._NODES_PATH, [])
    edges = _load_json(policy_vault._EDGES_PATH, [])
    valid_node_ids = {str(node.get('id') or '') for node in nodes if isinstance(node, dict)}
    orphan_ids: list[str] = []
    for edge in edges if isinstance(edges, list) else []:
        if not isinstance(edge, dict):
            continue
        if str(edge.get('source') or '') not in valid_node_ids or str(edge.get('target') or '') not in valid_node_ids:
            orphan_ids.append(str(edge.get('id') or '<missing-id>'))
    return orphan_ids


async def _apply(records: list[dict[str, Any]]) -> dict[str, int]:
    await init_db()
    imported = 0
    async with async_session() as db:
        async with db.begin():
            for record in records:
                await import_legacy_record(db, record)
                imported += 1
    return {'imported': imported}


async def _verify(records: list[dict[str, Any]]) -> dict[str, Any]:
    await init_db()
    async with async_session() as db:
        graph = await export_legacy_graph_shape(db)
    return {
        'legacy': _legacy_counts(records),
        'db_graph': {
            'documents': len(graph.get('documents') or []),
            'nodes': len(graph.get('nodes') or []),
            'edges': len(graph.get('edges') or []),
            'evidence': len(graph.get('evidence') or []),
        },
        'orphan_edges': _find_orphan_edges(),
    }


async def main() -> int:
    parser = argparse.ArgumentParser(description='Migrate legacy policy vault JSON records into DB tables.')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--dry-run', action='store_true')
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--verify', action='store_true')
    args = parser.parse_args()

    records = _load_legacy_records()
    payload: dict[str, Any]
    if args.dry_run:
        payload = {
            'mode': 'dry-run',
            'counts': _legacy_counts(records),
            'record_files': len(records),
            'orphan_edges': _find_orphan_edges(),
        }
    elif args.apply:
        payload = {'mode': 'apply', **(await _apply(records))}
    else:
        payload = {'mode': 'verify', **(await _verify(records))}

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))

