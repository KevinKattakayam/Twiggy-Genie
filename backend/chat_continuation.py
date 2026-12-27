"""Owner-bound, non-authorizing conversational context for authenticated users."""
import json
import time
from contextlib import closing
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from backend import compound_cart, discovery_clarification, food_continuation, proposals, request_intelligence
from backend.dev_api import connect

TTL = 1800


class BudgetQuestion(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    amount_paise: int = Field(ge=0, le=1_000_000_000)
    continuation_required: bool
    food_intent: food_continuation.FoodContinuation | None
    deadline: float


class RecommendationReferences(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    candidates: list[str] = Field(min_length=1, max_length=20)
    restaurant_ids: dict[str, str]
    requirements: food_continuation.FoodContinuation | None
    request_state: request_intelligence.RequestState | None
    request_id: str | None
    draft_revision: int | None
    intent_revision: int
    cart_version: int
    coverage: Literal['UNKNOWN', 'TRUNCATED']
    deadline: float


class QuantityQuestion(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    operation: Literal['add', 'set', 'subtract', 'remove']
    quantity: int = Field(ge=0, le=20)
    cart_version: int = Field(ge=0)
    deadline: float


class RecommendationRevision(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    request_id: str
    request_revision: int
    intent_revision: int


class CompoundReview(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    intent: compound_cart.Intent
    message: str = Field(max_length=2000)
    fingerprint: str
    cart_version: int
    recommendation: RecommendationRevision | None = None
    deadline: float
    applied_revision: bool = False
    correction_pending: bool = False
    correction_wording: str | None = Field(default=None,max_length=2000)


class ReplacementQuestion(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    lower_price: bool
    lower_spice: bool
    cuisine: str
    fingerprint: str
    cart_version: int
    deadline: float


class PendingIntent(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    budget: BudgetQuestion | None = None
    recommendations: RecommendationReferences | None = None
    quantity: QuantityQuestion | None = None
    compound_review: CompoundReview | None = None
    replacement: ReplacementQuestion | None = None
    discovery: discovery_clarification.PendingDiscovery | None = None


def capture(session, fingerprint):
    """Copy intent and server-observed references without review capabilities."""
    pending = session.get('pending_budget')
    context = session.get('recommendation_context')
    edit = session.get('pending_quantity')
    monotonic, wall = time.monotonic(), time.time()
    budget = recommendations = None
    if (pending and not pending.get('invalidated') and pending['state_hash'] == fingerprint
            and pending['expires_at'] > monotonic):
        budget = BudgetQuestion(amount_paise=pending['amount_paise'],
            continuation_required=pending['continuation_required'], food_intent=pending['food_intent'],
            deadline=wall + pending['expires_at'] - monotonic)
    if context and context['fingerprint'] == fingerprint and context['expires'] > monotonic and context['candidates']:
        fields = {name: context[name] for name in RecommendationReferences.model_fields if name != 'deadline'}
        recommendations = RecommendationReferences.model_validate({
            **fields, 'deadline':wall + context['expires'] - monotonic})
    quantity = None
    if (edit and edit.get('continuation_fingerprint') == fingerprint
            and edit['created_at'] + 300 > monotonic):
        quantity = QuantityQuestion(
            operation=edit['operation'], quantity=edit['quantity'], cart_version=edit['cart_version'],
            deadline=wall + edit['created_at'] + 300 - monotonic)
    review = session.get('compound_review_draft')
    if review and (review.deadline <= wall or review.fingerprint != fingerprint):
        review = None
    replacement = session.get('pending_replacement')
    if replacement and (replacement.deadline<=wall or replacement.fingerprint!=fingerprint):
        replacement=None
    discovery = session.get('pending_discovery')
    if discovery and (discovery.deadline <= wall or discovery.fingerprint != fingerprint):
        discovery = None
    return PendingIntent(budget=budget,recommendations=recommendations,quantity=quantity,
                         compound_review=review,replacement=replacement,discovery=discovery)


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
            return {'revision': 0, 'history': [], 'restored': False, 'intent':PendingIntent()}
        revision, fingerprint, raw, expiry = row
        # Keep the revision even for stale context so a new conversation can
        # replace it without allowing an older concurrent session to overwrite it.
        if stamp >= expiry or fingerprint != proposals.current(db, uid)[-1]:
            return {'revision': revision, 'history': [], 'restored': False, 'intent':PendingIntent()}
        payload = json.loads(raw)
        history = _history(payload if isinstance(payload, list) else payload['history'])
        intent = PendingIntent.model_validate({} if isinstance(payload, list) else payload['intent'])
        return {'revision':revision, 'history':history, 'restored':bool(history),
                'intent':intent, 'fingerprint':fingerprint}


def save(path, uid, expected_revision, history, *, intent=None, expected_fingerprint=None, now=None):
    stamp = time.time() if now is None else now
    history = _history(history)
    payload = history
    if intent is not None and any(getattr(intent, field) is not None for field in PendingIntent.model_fields):
        payload = {'history': history, 'intent': intent.model_dump(mode='json')}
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
            (uid, revision, fingerprint, json.dumps(payload, ensure_ascii=False), stamp + TTL))
    return revision


def reset(path, uid, expected_revision):
    """Explicitly discard conversational context without touching cart authority."""
    return save(path, uid, expected_revision, [])


def discard_compound_review(path, uid, expected_revision, review):
    """Remove a durable draft when its owning customer confirms or declines."""
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _setup(db)
        row = db.execute('SELECT revision,history FROM chat_continuation_v1 WHERE user_id=?',(uid,)).fetchone()
        if row and row[0] == expected_revision:
            payload = json.loads(row[1])
            if (isinstance(payload,dict)
                    and payload['intent'].get('compound_review') == review.model_dump(mode='json')):
                payload['intent'].pop('compound_review')
                db.execute('UPDATE chat_continuation_v1 SET revision=revision+1,history=? WHERE user_id=?',
                           (json.dumps(payload,ensure_ascii=False),uid))
                return row[0]+1
    return None
