"""Local-only development API; not the required production or MCP server."""
from contextlib import closing
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
DIETS = {'veg', 'jain', 'eggetarian', 'nonveg'}


def connect(path, *, mode='create', timeout=10):
    from backend.recovery_admission import connect as admitted_connect
    return admitted_connect(path, mode=mode, timeout=timeout)


def initialize(path):
    with closing(connect(path)) as db, db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY, diet TEXT NOT NULL, allergens TEXT NOT NULL,
            city TEXT NOT NULL, budget INTEGER NOT NULL, address TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS tokens (
            token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id)
        );
        ''')


def create_handler(database):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Never log authorization headers, bodies, or request paths.
            pass

        def reply(self, status, payload):
            body = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def user(self):
            header = self.headers.get('Authorization', '')
            if not header.startswith('Bearer ') or not header[7:]:
                return None
            digest = sha256(header[7:].encode()).hexdigest()
            with closing(connect(database)) as db:
                row = db.execute('SELECT u.id,u.diet,u.allergens,u.city,u.budget,u.address FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token_hash=?', (digest,)).fetchone()
            if row is None:
                return None
            return dict(id=row[0], diet=row[1], allergens=json.loads(row[2]), city=row[3], budget=row[4], address=row[5])

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/health':
                return self.reply(200, {'status': 'ok', 'mode': 'local-development'})
            if path == '/api/profile':
                profile = self.user()
                return self.reply(200, profile) if profile else self.reply(401, {'error': 'Unauthorized'})
            self.reply(404, {'error': 'Not found'})

        def do_POST(self):
            if urlsplit(self.path).path != '/api/eval/token':
                return self.reply(404, {'error': 'Not found'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length <= 0 or length > 16384:
                    raise ValueError()
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError()
                diet, allergens, city, budget = (data.get(k) for k in ('diet', 'allergens', 'city', 'budget'))
                if (not isinstance(diet, str) or diet not in DIETS or
                    not isinstance(allergens, list) or len(allergens) > 50 or
                    any(not isinstance(a, str) or not a.strip() or len(a) > 100 for a in allergens) or
                    not isinstance(city, str) or not city.strip() or len(city) > 120 or
                    type(budget) is not int or budget < 0 or budget > 10000000):
                    raise ValueError()
            except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
                return self.reply(400, {'error': 'Invalid profile'})
            token = secrets.token_urlsafe(32)
            with closing(connect(database)) as db, db:
                cur = db.execute('INSERT INTO users(diet,allergens,city,budget) VALUES(?,?,?,?)', (diet, json.dumps(allergens), city.strip(), budget))
                db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)', (sha256(token.encode()).hexdigest(), cur.lastrowid))
            self.reply(201, {'token': token})
    return Handler


def main():
    db = os.environ.get('TWIGGY_DEV_DB', str(ROOT / 'twiggy-dev.sqlite3'))
    initialize(db)
    server = ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('PORT', '8001'))), create_handler(db))
    print(f'Local development API listening on http://127.0.0.1:{server.server_port}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
