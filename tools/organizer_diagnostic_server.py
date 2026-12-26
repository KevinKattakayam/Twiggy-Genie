"""Explicit private loopback server for a fresh organizer evaluation database."""
import argparse
import asyncio
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import sqlite3

import uvicorn
from backend import diagnostics
from evals.organizer_discovery import load_cases


def bind_organizer_sessions(inner, database, journal, correlation, sessions, cases):
    index = 0
    used = set()
    lock = asyncio.Lock()

    class Collector:
        def __init__(self, intent_id): self.intent_id = intent_id
        def append(self, record):
            # Assistant prose is unnecessary for this evaluation, even in synthetic form.
            safe = {k: v for k, v in record.items() if k != 'assistant_text'}
            journal.append({**safe, 'correlation_id': correlation, 'intent_id': self.intent_id})

    async def isolated(scope, receive, send):
        nonlocal index
        if scope['type'] != 'http' or scope['path'] != '/api/genie/chat' or scope['method'] != 'POST':
            return await inner(scope, receive, send)
        async with lock:
            parts = []
            while True:
                part = await receive()
                parts.append(part)
                if part['type'] != 'http.request' or not part.get('more_body', False): break
            async def replay():
                if parts: return parts.pop(0)
                return await receive()
            cookie = SimpleCookie()
            try: cookie.load(dict(scope.get('headers', [])).get(b'cookie', b'').decode('latin1'))
            except Exception: cookie = SimpleCookie()
            sid = cookie.get('twiggy_session')
            session = sessions.get(sid.value) if sid else None
            try:
                body = json.loads(b''.join(p.get('body', b'') for p in parts))
                with sqlite3.connect(database) as db:
                    owners = db.execute('select id from users').fetchall()
                eligible = (index < len(cases) and session and sid.value not in used
                            and len(owners) == index + 1 and (session['uid'],) in owners
                            and body.get('message') == cases[index]['text'])
            except (ValueError, TypeError, AttributeError, KeyError, sqlite3.Error):
                eligible = False
            if not eligible:
                return await inner(scope, replay, send)
            used.add(sid.value)
            intent_id = cases[index]['id']
            index += 1
            token = diagnostics.COLLECTOR.set(Collector(intent_id))
            try: return await inner(scope, replay, send)
            finally: diagnostics.COLLECTOR.reset(token)
    return isolated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, type=Path)
    parser.add_argument('--journal', required=True, type=Path)
    parser.add_argument('--archive', required=True, type=Path)
    parser.add_argument('--ids', required=True)
    parser.add_argument('--correlation', required=True)
    parser.add_argument('--port', required=True, type=int)
    args = parser.parse_args()
    if not re.fullmatch('[0-9a-f]{32}', args.correlation): parser.error('Invalid correlation')
    try: ids = [int(x) for x in args.ids.split(',')]
    except ValueError: parser.error('Invalid intent IDs')
    cases = load_cases(args.archive)
    selected = [case for case in cases if case['id'] in ids]
    if not ids or len(ids) != len(set(ids)) or [c['id'] for c in selected] != ids:
        parser.error('IDs must be unique and in archive order')
    if (args.database.resolve().parent != args.journal.parent.resolve()
            or Path(os.environ.get('TWIGGY_DEV_DB', '')).resolve() != args.database.resolve()
            or os.environ.get('TWIGGY_CATALOG_SOURCE') != 'organizer-v1'):
        parser.error('Use the same private organizer database in the environment')
    with sqlite3.connect(f'file:{args.database.resolve()}?mode=ro', uri=True) as db:
        if db.execute('select source from catalog_provenance').fetchone() != ('organizer-v1',) or db.execute('select count(*) from users').fetchone()[0]:
            raise RuntimeError('Requires a fresh organizer database')
    journal = diagnostics.PrivateJournal(args.journal)
    from backend import app, genie
    wrapped = bind_organizer_sessions(app.app, args.database, journal, args.correlation, genie.SESSIONS, selected)
    try: uvicorn.run(wrapped, host='127.0.0.1', port=args.port, workers=1, access_log=False, log_level='warning')
    finally: journal.close()


if __name__ == '__main__': main()
