"""Owner-bound, non-authorizing conversational context for authenticated users."""
import json
import time
from contextlib import closing

from backend import proposals
from backend.dev_api import connect

TTL = 1800


def _setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS chat_continuation_v1 (
        user_id INTEGER PRIMARY KEY REFERENCES users(id), revision INTEGER NOT NULL,
        fingerprint TEXT NOT NULL, history TEXT NOT NULL, expires_at REAL NOT NULL)''')


def _history(history):
    if not isinstance(history, list) or len(history) > 12:
        raise ValueError('Invalid conversation context')
    result = []
    for item in history:
        if (not isinstance(item, dict) or set(item) != {'role', 'content'} or
                item['role'] not in ('user', 'assistant') or
                not isinstance(item['content'], str) or len(item['content']) > 4000):
            raise ValueError('Invalid conversation context')
        result.append({'role': item['role'], 'content': item['content']})
    return result


def load(path, uid, *, now=None):
    stamp = time.time() if now is None else now
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _setup(db)
        row = db.execute('SELECT revision, fingerprint, history, expires_at FROM chat_continuation_v1 WHERE user_id=?', (uid,)).fetchone()
        if not row:
            return {'revision': 0, 'history': [], 'restored': False}
        revision, fingerprint, raw, expiry = row
        # Keep the revision even for stale context so a new conversation can
        # replace it without allowing an older concurrent session to overwrite it.
        if stamp >= expiry or fingerprint != proposals.current(db, uid)[-1]:
            return {'revision': revision, 'history': [], 'restored': False}
        history = _history(json.loads(raw))
        return {'revision': revision, 'history': history, 'restored': bool(history)}


def save(path, uid, expected_revision, history, *, expected_fingerprint=None, now=None):
    stamp = time.time() if now is None else now
    history = _history(history)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('Invalid revision')
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _setup(db)
        fingerprint = proposals.current(db, uid)[-1]
        if expected_fingerprint is not None and fingerprint != expected_fingerprint:
            raise ValueError('Account, cart or catalog changed during conversation')
        row = db.execute('SELECT revision FROM chat_continuation_v1 WHERE user_id=?', (uid,)).fetchone()
        if (row[0] if row else 0) != expected_revision:
            raise ValueError('Conversation changed in another session')
        revision = expected_revision + 1
        db.execute('''INSERT INTO chat_continuation_v1 VALUES(?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET revision=excluded.revision,
            fingerprint=excluded.fingerprint, history=excluded.history, expires_at=excluded.expires_at''',
            (uid, revision, fingerprint, json.dumps(history, ensure_ascii=False), stamp + TTL))
    return revision


def reset(path, uid, expected_revision):
    """Explicitly discard conversational context without touching cart authority."""
    return save(path, uid, expected_revision, [])
