"""Conservative independent scan of persisted decision bindings.

This path does not traverse the intent graph or grant authorization. It checks
only the recorded classes described below; a matching binding is not approval.
"""
from hashlib import sha256
import json
import time
from backend import allocation_verifier, commerce, proposals, catalog_revision


def _identity(owner, kind, token_hash):
    return kind+':'+sha256((str(owner)+':'+kind+':'+token_hash).encode()).hexdigest()


def recompute(db, owner, *, now=None):
    if type(owner) is not int or not db.execute('SELECT 1 FROM users WHERE id=?',(owner,)).fetchone():
        raise ValueError('Unknown decision owner.')
    stamp=time.time() if now is None else now
    user=commerce.profile(db,owner); conf=commerce.settings(db,owner)
    items=commerce.rows(db,owner); catalog=commerce.catalog(db)
    fingerprint=proposals.state_fingerprint(db,user,conf,items,catalog)
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    intent=(db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(owner,)).fetchone()
            if 'meal_intents' in tables else None)
    out=[]
    if 'cart_proposals' in tables:
        rows=db.execute('SELECT token_hash,state_hash,proposal FROM cart_proposals WHERE user_id=? AND consumed=0 AND expires_at>? ORDER BY token_hash LIMIT 257',(owner,stamp)).fetchall()
        if len(rows)>256: raise ValueError('Too many proposals to recompute.')
        for token_hash,saved_hash,raw in rows:
            proposal=json.loads(raw); kind=proposal.get('kind'); stale=saved_hash!=fingerprint
            feasibility='NOT_EVALUATED'
            if kind in {'meal_allocation','meal_repair'}:
                if not intent or proposal.get('meal_revision')!=intent[0] or proposal.get('meal_state')!=json.loads(intent[1]):
                    stale=True
                else:
                    slots=json.loads(intent[1]).get('slots',[]); assignment=proposal.get('meal_assignment')
                    if isinstance(assignment,dict) and set(assignment)=={s['id'] for s in slots}:
                        feasibility=allocation_verifier.verify(user,conf,catalog,slots,[assignment[s['id']] for s in slots])['status']
            # Session/process scope and active human approval are deliberately
            # not reconstructed here. Never treat a matching state as authority.
            out.append({'id':_identity(owner,'proposal',token_hash),'kind':kind,
                        'binding':'STALE' if stale else 'STATE_MATCH_ONLY',
                        'feasibility':feasibility,'authorization':'REVIEW_REQUIRED'})
    if 'confirmations' in tables:
        rows=db.execute('SELECT token_hash,snapshot FROM confirmations WHERE user_id=? AND consumed=0 AND expires_at>? ORDER BY token_hash LIMIT 257',(owner,stamp)).fetchall()
        if len(rows)>256: raise ValueError('Too many previews to recompute.')
        try: current=commerce.canonical(commerce.snapshot(user,conf,items,catalog))
        except commerce.Rejected: current=None
        revision = catalog_revision.current(db)
        for token_hash,saved in rows:
            bound = (db.execute('SELECT generation,revision FROM confirmation_catalog_revisions WHERE token_hash=?', (token_hash,)).fetchone()
                     if 'confirmation_catalog_revisions' in tables else None)
            revision_matches = revision is not None and bound == (revision['generation'],revision['revision'])
            out.append({'id':_identity(owner,'preview',token_hash),'kind':'checkout_preview',
                        'binding':'STALE' if saved!=current or not revision_matches else 'STATE_MATCH_ONLY',
                        'feasibility':'NOT_EVALUATED','authorization':'REVIEW_REQUIRED'})
    return sorted(out,key=lambda r:r['id'])
