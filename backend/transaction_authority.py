"""Revalidate a trusted MCP bearer fingerprint in the active transaction.

The digest is obtained from the authenticated request by server middleware;
it is never accepted from model tool arguments or persisted here. SQLite's
write lock serializes this check with token revocation and the mutation.
"""
import re
import time


def valid(db,uid,digest):
    if type(uid) is not int or not isinstance(digest,str) or not re.fullmatch(r'[0-9a-f]{64}',digest):return False
    return db.execute('''SELECT 1 FROM tokens t JOIN users u ON u.id=t.user_id
        LEFT JOIN accounts a ON a.user_id=u.id LEFT JOIN account_sessions s ON s.token_hash=t.token_hash
        WHERE t.user_id=? AND t.token_hash=? AND (a.user_id IS NULL OR s.expires_at>?)''',
        (uid,digest,time.time())).fetchone() is not None
