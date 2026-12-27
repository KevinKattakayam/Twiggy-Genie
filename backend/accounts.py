"""Local account identity and expiring MCP credentials."""
from contextlib import closing
from hashlib import scrypt
from hmac import compare_digest
import json
from pathlib import Path
import secrets
import sqlite3
import time
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from backend.dev_api import connect
from backend import commerce, contract_recovery
from backend.recovery import digest

SESSION_SECONDS = 8 * 60 * 60
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class Profile(BaseModel):
    diet: Literal['veg', 'jain', 'eggetarian', 'nonveg']
    city: Text
    address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    allergens: list[Text] = Field(max_length=50)
    budget: int = Field(strict=True, ge=0, le=10_000_000)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)

    @model_validator(mode='after')
    def complete_point(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError('Supply both coordinates or neither.')
        return self


class Credentials(BaseModel):
    username: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r'^[a-zA-Z0-9_]{3,40}$')]
    password: str = Field(min_length=12, max_length=128, repr=False)


class Signup(Credentials):
    profile: Profile


def migration(path):
    """Apply additive SQLite migrations once, retaining pre-ledger databases."""
    files = sorted(Path(__file__).with_name('migrations').glob('*.sql'))
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY)')
        applied = {row[0] for row in db.execute('SELECT name FROM schema_migrations')}
        for file in files:
            if file.name in applied:
                continue
            statement = ''
            for line in file.read_text().splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ''
            if statement.strip():
                raise ValueError(f'Incomplete migration: {file.name}')
            db.execute('INSERT INTO schema_migrations(name) VALUES(?)', (file.name,))


def password_key(password, salt):
    return scrypt(password.encode(), salt=salt, n=2**17, r=8, p=1, maxmem=160*1024**2, dklen=32)


def signup(path, body):
    salt = secrets.token_bytes(16)
    password_hash = salt.hex() + ':' + password_key(body.password, salt).hex()
    profile = body.profile
    try:
        with closing(connect(path)) as db, db:
            row = db.execute('INSERT INTO users(diet,allergens,city,budget,address) VALUES(?,?,?,?,?)',
                             (profile.diet,json.dumps(profile.allergens),profile.city,profile.budget,profile.address))
            db.execute('INSERT INTO accounts VALUES(?,?,?)', (row.lastrowid, body.username.lower(), password_hash))
            save_point(db, row.lastrowid, profile)
    except sqlite3.IntegrityError:
        # Same public response for existing and newly created usernames.
        return


def login(path, body):
    with closing(connect(path)) as db:
        row = db.execute('SELECT user_id,password_hash FROM accounts WHERE username=?', (body.username.lower(),)).fetchone()
    salt, key = row[1].split(':') if row else ('00'*16, '00'*32)
    valid = compare_digest(password_key(body.password, bytes.fromhex(salt)), bytes.fromhex(key))
    if not row or not valid:
        return None
    uid = row[0]
    token = secrets.token_urlsafe(32)
    expiry = time.time() + SESSION_SECONDS
    with closing(connect(path)) as db, db:
        db.execute('INSERT INTO tokens VALUES(?,?)', (digest(token),uid))
        db.execute('INSERT INTO account_sessions VALUES(?,?)', (digest(token),expiry))
    return uid, token, expiry


def revoke(path, token):
    with closing(connect(path)) as db, db:
        db.execute('DELETE FROM tokens WHERE token_hash=? AND token_hash IN (SELECT token_hash FROM account_sessions)',
                   (digest(token),))


def save_point(db, uid, profile):
    db.execute('DELETE FROM delivery_points WHERE user_id=?', (uid,))
    if profile.latitude is not None:
        db.execute('INSERT INTO delivery_points VALUES(?,?,?)', (uid,profile.latitude,profile.longitude))


def update_profile(path, uid, profile):
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        try:
            contract_recovery.assert_clear(db, uid)
        except contract_recovery.Pending as error:
            raise commerce.Rejected(str(error)) from None
        db.execute('UPDATE users SET diet=?,allergens=?,city=?,budget=?,address=? WHERE id=?',
                   (profile.diet,json.dumps(profile.allergens),profile.city,profile.budget,profile.address,uid))
        save_point(db, uid, profile)
        db.execute('UPDATE cart_settings SET version=version+1 WHERE user_id=?', (uid,))
        try:
            commerce.snapshot(commerce.profile(db, uid), commerce.settings(db, uid),
                              commerce.rows(db, uid), commerce.catalog(db), require_items=False)
        except commerce.Rejected:
            # Keep the customer's selections visible for repair. Checkout
            # independently revalidates them against the new profile.
            return True
        return False
