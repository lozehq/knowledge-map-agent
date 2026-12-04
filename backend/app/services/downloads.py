"""In-memory download registry.

A token maps to a real file path on disk. Tokens are *capabilities*:
whoever holds the string can GET the file. They are only shown to the user
who triggered the tool (via the SSE stream), so in normal usage the token
never leaves that user's session. Cross-user replay requires actively
leaking the token (e.g. sharing a chat log) — same threat model as any
"anyone with the link" URL on Google Drive / Dropbox.

NOT persisted across backend restarts. Transient by design: a user who
wants the file again can re-run the tool. Avoids the complexity of cleaning
stale file rows from the DB after restarts / crashes.

Files live in `<tempdir>/km-downloads/{token}{suffix}` — survives FastAPI
worker death but gets GC'd on reboot by the OS (tmpfs or periodic tmpwatch).
"""
import os
import secrets
import time
import tempfile
import shutil
from pathlib import Path

_TTL_SEC = 24 * 3600
_DOWNLOADS: dict[str, dict] = {}


def _dir() -> Path:
    p = Path(tempfile.gettempdir()) / 'km-downloads'
    p.mkdir(parents=True, exist_ok=True)
    return p


def register(src_path: str, filename: str, mime: str = 'application/octet-stream') -> dict:
    """Move src_path into the downloads dir under a random token.

    Returns {token, download_url, filename, size, mime}. The source file is
    consumed (renamed/moved) — caller should not reuse src_path afterwards.
    """
    _cleanup_expired()
    token = secrets.token_urlsafe(32)
    suffix = Path(filename).suffix
    target = _dir() / f'{token}{suffix}'
    # os.replace is atomic on same filesystem, falls back to copy+unlink
    # across devices (e.g. tmpfs /tmp vs /opt bind-mount).
    try:
        os.replace(src_path, target)
    except OSError:
        shutil.copyfile(src_path, target)
        try:
            os.remove(src_path)
        except OSError:
            pass
    size = target.stat().st_size
    _DOWNLOADS[token] = {
        'path': str(target),
        'filename': filename,
        'mime': mime,
        'expires_at': time.time() + _TTL_SEC,
    }
    return {
        'token': token,
        'download_url': f'/api/chat/downloads/{token}',
        'filename': filename,
        'size': size,
        'mime': mime,
    }


def resolve(token: str) -> dict | None:
    """Look up an active download. Returns None if unknown or expired;
    expired entries are evicted as a side effect."""
    entry = _DOWNLOADS.get(token)
    if not entry:
        return None
    if time.time() > entry['expires_at']:
        _evict(token)
        return None
    # Extra safety: if the file was deleted on disk (OS-level cleanup),
    # don't hand out a 500 — treat as expired.
    if not os.path.exists(entry['path']):
        _evict(token)
        return None
    return entry


def _evict(token: str) -> None:
    entry = _DOWNLOADS.pop(token, None)
    if entry:
        try:
            os.remove(entry['path'])
        except OSError:
            pass


def _cleanup_expired() -> None:
    now = time.time()
    dead = [t for t, e in _DOWNLOADS.items() if now > e['expires_at']]
    for t in dead:
        _evict(t)
