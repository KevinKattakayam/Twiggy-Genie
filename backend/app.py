"""Development API and authenticated official MCP Streamable HTTP server."""
from contextlib import asynccontextmanager, closing
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import secrets
import sqlite3
import time
import threading
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from mcp.server.transport_security import TransportSecuritySettings
from mcp.server.fastmcp import Context, FastMCP
from pydantic import BaseModel, Field, StrictBool, StrictInt, StringConstraints, field_validator
from starlette.responses import JSONResponse
from starlette.routing import Mount
from backend.dev_api import connect, initialize
from backend.eta import dish_eta
from backend.search import literal_contains, normalized, query_match, rating_matches
from backend.policy import catalog_facts, evaluate, valid_price
from backend import accounts, commerce, proposals, recovery, restore_lab
from backend.http_observability import HTTPMetrics
from backend.genie import router as genie_router
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

ROOT = Path(__file__).resolve().parent.parent
DB = os.environ.get('TWIGGY_DEV_DB', str(ROOT / 'twiggy-dev.sqlite3'))
def postgres_enabled():
    return os.environ.get('TWIGGY_STORAGE_BACKEND','sqlite').strip().lower() == 'postgresql'

def fixture():
    if postgres_enabled():
        raise RuntimeError('PostgreSQL catalog access requires transactional authority')
    with closing(connect(DB)) as db:
        return commerce.catalog(db)

def catalog_source_in(db):
    table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_provenance'").fetchone()
    if table:
        rows = db.execute('SELECT source FROM catalog_provenance LIMIT 2').fetchall()
        if len(rows)!=1 or not isinstance(rows[0][0], str) or not rows[0][0].strip():
            raise RuntimeError('Catalog provenance is invalid')
        catalog=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='development_catalog'").fetchone()
        if catalog and 'source' in {row[1] for row in db.execute('PRAGMA table_info(development_catalog)')}:
            current=db.execute('SELECT source FROM development_catalog WHERE id=1').fetchone()
            if current and current[0]!=rows[0][0]:raise RuntimeError('Catalog provenance does not match the stored catalog')
        return rows[0][0]
    table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='development_catalog'").fetchone()
    if table:
        columns={row[1] for row in db.execute('PRAGMA table_info(development_catalog)')}
        if 'source' in columns:
            row=db.execute('SELECT source FROM development_catalog WHERE id=1').fetchone()
            if row and isinstance(row[0],str) and row[0].strip():return row[0]
    return 'unattributed-catalog'

def catalog_source():
    if postgres_enabled():
        from backend import postgres_app_storage
        return postgres_app_storage.catalog_info()['source']
    with closing(connect(DB)) as db:return catalog_source_in(db)
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]

class ProfileIn(BaseModel):
    diet: Literal['veg', 'jain', 'eggetarian', 'nonveg']
    allergens: list[Short] = Field(max_length=50)
    city: Short
    budget: int = Field(strict=True, ge=0, le=10000000)

class Result(BaseModel):
    status: Literal['OK', 'NOT_FOUND', 'REJECTED', 'NOT_IMPLEMENTED']
    message: str
    data: dict = Field(default_factory=dict)


def setup():
    expected = os.environ.get('TWIGGY_CATALOG_SOURCE')
    if postgres_enabled():
        from backend import postgres_app_storage
        postgres_app_storage.setup(json.loads((ROOT / 'data/fixtures/restaurants.json').read_text())['restaurants'],expected or 'synthetic-development-only')
        return
    if expected is not None and (not isinstance(expected, str) or not expected.strip() or len(expected) > 120):
        raise RuntimeError('Invalid catalog selection')
    if expected and expected != 'synthetic-development-only':
        if not Path(DB).is_file() or catalog_source() != expected:
            raise RuntimeError('The selected catalog database is missing or mismatched')
    initialize(DB)
    with closing(connect(DB)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS cart_items (user_id INTEGER NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity > 0), PRIMARY KEY(user_id,dish_id))')
    commerce.setup(DB, json.loads((ROOT / 'data/fixtures/restaurants.json').read_text())['restaurants'], source=expected)
    recovery.setup(DB)
    accounts.migration(DB)
    if expected and catalog_source() != expected:
        raise RuntimeError('Catalog selection does not match this database')


def profile_for_token(header: str | None):
    if not header or not header.startswith('Bearer ') or not header[7:]:
        return None
    if postgres_enabled():
        from backend import postgres_app_storage
        return postgres_app_storage.token_profile(header[7:])
    with closing(connect(DB)) as db:
        row = db.execute('SELECT u.id,u.diet,u.allergens,u.city,u.budget,u.address FROM users u JOIN tokens t ON t.user_id=u.id LEFT JOIN accounts a ON a.user_id=u.id LEFT JOIN account_sessions s ON s.token_hash=t.token_hash WHERE t.token_hash=? AND (a.user_id IS NULL OR s.expires_at>?)', (sha256(header[7:].encode()).hexdigest(), time.time())).fetchone()
    if row is None:
        return None
    return dict(id=row[0], diet=row[1], allergens=json.loads(row[2]), city=row[3], budget=row[4], address=row[5])


def allowed(user, dish):
    return (dish.get('available') is True and valid_price(dish)
            and evaluate(user['diet'], frozenset(user['allergens']), catalog_facts(dish)).allowed)



def public_dish(dish):
    # Malformed or missing allergen metadata is explicitly unknown on the wire.
    return {**dish, 'allergens':dish.get('allergens') if catalog_facts(dish).allergens is not None else None}


def find_dish(dish_id):
    return next(((r, d) for r in fixture() for d in r['dishes'] if d['id'] == dish_id), (None, None))

def authorized_dish_exists(uid,bearer_digest,dish_id):
    """Linearize the NOT_FOUND response with the bearer check in one read snapshot."""
    from backend import transaction_authority
    with closing(connect(DB)) as db:
        db.execute('BEGIN')
        if not transaction_authority.valid(db,uid,bearer_digest):raise commerce.Rejected('Authorization expired or revoked.')
        return any(d['id']==dish_id for restaurant in commerce.catalog(db) for d in restaurant['dishes'])


def configured_list(name):
    return [item.strip() for item in os.environ.get(name, '').split(',') if item.strip()]


mcp_hosts = configured_list('TWIGGY_MCP_HOSTS')
mcp_origins = configured_list('TWIGGY_MCP_ORIGINS')
if any(item == '*' for item in mcp_hosts + mcp_origins):
    raise ValueError('MCP host and origin settings require explicit values')
security = TransportSecuritySettings(
    allowed_hosts=['127.0.0.1:*', 'localhost:*', '[::1]:*', *mcp_hosts],
    allowed_origins=['http://127.0.0.1:*', 'http://localhost:*', 'http://[::1]:*', *mcp_origins],
)
mcp = FastMCP('Twiggy Genie', stateless_http=True, json_response=True, transport_security=security)

def user_for(ctx: Context):
    return ctx.request_context.request.scope['state']['twiggy_user']

def authority_for(ctx: Context):
    # This server-owned state is never populated from tool arguments. Missing
    # authority fails closed at the transaction boundary.
    return ctx.request_context.request.scope['state'].get('twiggy_bearer_digest','')

@mcp.tool()
def search_restaurants(ctx: Context, query: Annotated[str, Field(max_length=200)] = '', cuisine: Annotated[str, Field(max_length=120)] = '', max_price_paise: Annotated[int, Field(strict=True, ge=0)] | None = None, min_rating: Annotated[float, Field(strict=True, ge=0, le=5, allow_inf_nan=False)] | None = None, max_eta_minutes: Annotated[int, Field(strict=True, ge=0, le=1440)] | None = None, food_query: Annotated[str, Field(max_length=200)] = '', restaurant_query: Annotated[str, Field(max_length=120)] = '', min_spice_level: Annotated[int, Field(strict=True, ge=1, le=5)] | None = None, max_spice_level: Annotated[int, Field(strict=True, ge=1, le=5)] | None = None) -> Result:
    """Search the user's city; food_query and restaurant_query are separate literal name filters."""
    user = user_for(ctx)
    if postgres_enabled():
        from backend import postgres_app_storage
        try:user,conf,restaurants,source=postgres_app_storage.context(user['id'],authority_for(ctx))
        except commerce.Rejected:return Result(status='REJECTED',message='Authorization expired or revoked.')
    else:
        with closing(connect(DB)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            from backend import transaction_authority
            if not transaction_authority.valid(db,user['id'],authority_for(ctx)):
                return Result(status='REJECTED',message='Authorization expired or revoked.')
            user = commerce.profile(db, user['id'])
            conf = commerce.settings(db, user['id'])
            restaurants=commerce.catalog(db);source=catalog_source_in(db)
    item_cap = conf['per_item_budget_paise']
    if conf['spice_required']:
        return Result(status='OK', message='Spice information is unavailable; review the requirement before searching.', data={'restaurants':[], 'source':source})
    matches = []
    for r in restaurants:
        if normalized(r['city']) != normalized(user['city']) or r.get('open') is not True or (restaurant_query and not literal_contains(r['name'], restaurant_query)) or (cuisine and not literal_contains(r['cuisine'], cuisine)) or not rating_matches(r.get('rating'), min_rating):
            continue
        dishes = [d for d in r['dishes'] if allowed(user, d) and evaluate(user['diet'], frozenset(user['allergens'] + conf['request_allergens']), catalog_facts(d)).allowed and (not conf['request_diet'] or evaluate(conf['request_diet'], frozenset(user['allergens'] + conf['request_allergens']), catalog_facts(d)).allowed) and (item_cap is None or d['price_paise'] <= item_cap) and (not food_query or literal_contains(d['name'], food_query)) and (max_price_paise is None or d['price_paise'] <= max_price_paise) and query_match(query, r['name'], d['name']) is not None]
        spice_minimums = [v for v in (min_spice_level, conf.get('min_spice_level')) if v is not None]
        spice_maximums = [v for v in (max_spice_level, conf.get('max_spice_level')) if v is not None]
        if spice_minimums or spice_maximums:
            minimum = max(spice_minimums) if spice_minimums else None
            maximum = min(spice_maximums) if spice_maximums else None
            dishes = [d for d in dishes if type(d.get('spice_level')) is int and 1 <= d['spice_level'] <= 5
                      and (minimum is None or d['spice_level'] >= minimum)
                      and (maximum is None or d['spice_level'] <= maximum)]
        dishes = [{**public_dish(dish), 'eta_minutes':dish_eta(user, r, dish),
                   'query_match':query_match(query, r['name'], dish['name'])} for dish in dishes]
        eta_limits = [v for v in (max_eta_minutes, conf['max_eta_minutes']) if v is not None]
        if eta_limits:
            dishes = [d for d in dishes if d['eta_minutes'] is not None and d['eta_minutes'] <= min(eta_limits)]
        if dishes:
            matches.append({'id': r['id'], 'name': r['name'], 'city': r['city'], 'cuisine': r['cuisine'], 'rating': r['rating'], 'matching_dishes': dishes})
    message = (f'{source} catalog; availability may be simulated, not live stock. Cross-contact cannot be ruled out.'
               if matches else f'{source} catalog: no orderable results; availability or metadata may be unknown.')
    return Result(status='OK', message=message, data={'restaurants': matches, 'source': source})

@mcp.tool()
def get_menu(restaurant_id: str, ctx: Context, min_spice_level: Annotated[int, Field(strict=True, ge=1, le=5)] | None = None, max_spice_level: Annotated[int, Field(strict=True, ge=1, le=5)] | None = None) -> Result:
    """Return eligible catalog menu items for one restaurant, with source provenance."""
    user = user_for(ctx)
    if postgres_enabled():
        from backend import postgres_app_storage
        try:user,conf,restaurants,source=postgres_app_storage.context(user['id'],authority_for(ctx))
        except commerce.Rejected:return Result(status='REJECTED',message='Authorization expired or revoked.')
    else:
        with closing(connect(DB)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            from backend import transaction_authority
            if not transaction_authority.valid(db,user['id'],authority_for(ctx)):
                return Result(status='REJECTED',message='Authorization expired or revoked.')
            user = commerce.profile(db, user['id'])
            conf = commerce.settings(db, user['id'])
            restaurants=commerce.catalog(db);source=catalog_source_in(db)
    item_cap = conf['per_item_budget_paise']
    if conf['spice_required']:
        return Result(status='OK', message='Spice information is unavailable; review the requirement before searching.', data={'restaurant_id':restaurant_id, 'dishes':[], 'source':source})
    restaurant = next((r for r in restaurants if r['id'] == restaurant_id and normalized(r['city']) == normalized(user['city'])), None)
    if not restaurant or restaurant.get('open') is not True:
        return Result(status='NOT_FOUND', message='Restaurant not found')
    dishes = [{**public_dish(d), 'eta_minutes': dish_eta(user, restaurant, d)}
              for d in restaurant['dishes'] if allowed(user, d) and evaluate(user['diet'], frozenset(user['allergens'] + conf['request_allergens']), catalog_facts(d)).allowed and (not conf['request_diet'] or evaluate(conf['request_diet'], frozenset(user['allergens'] + conf['request_allergens']), catalog_facts(d)).allowed) and (item_cap is None or d['price_paise'] <= item_cap)]
    spice_minimums = [v for v in (min_spice_level, conf.get('min_spice_level')) if v is not None]
    spice_maximums = [v for v in (max_spice_level, conf.get('max_spice_level')) if v is not None]
    if spice_minimums or spice_maximums:
        minimum = max(spice_minimums) if spice_minimums else None
        maximum = min(spice_maximums) if spice_maximums else None
        dishes = [d for d in dishes if type(d.get('spice_level')) is int and 1 <= d['spice_level'] <= 5
                  and (minimum is None or d['spice_level'] >= minimum)
                  and (maximum is None or d['spice_level'] <= maximum)]
    if conf['max_eta_minutes'] is not None:
        dishes = [d for d in dishes if d['eta_minutes'] is not None and d['eta_minutes'] <= conf['max_eta_minutes']]
    message = (f'{source} catalog; availability may be simulated, not live stock. Cross-contact cannot be ruled out.'
               if dishes else f'{source} catalog: no orderable items; availability or metadata may be unknown.')
    return Result(status='OK', message=message, data={'restaurant_id': restaurant_id, 'dishes': dishes, 'source': source})

def result_call(fn, *args, **kwargs):
    try:
        return Result(status='OK', message='Simulated development commerce.', data=fn(*args,**kwargs))
    except commerce.Rejected as exc:
        return Result(status='REJECTED', message=str(exc))

@mcp.tool()
def view_cart(ctx: Context, operation_id: str | None = None, reconcile: bool = False) -> Result:
    """View the cart; an owner may explicitly reconcile an identified cart operation."""
    uid=user_for(ctx)['id'];authority=authority_for(ctx)
    if postgres_enabled():
        from backend import postgres_app_storage
        if reconcile and not operation_id:return Result(status='REJECTED',message='Operation identity is required.')
        return result_call(postgres_app_storage.cart,uid,authority,operation_id)
    if operation_id is not None or reconcile:
        if not operation_id:return Result(status='REJECTED',message='Operation identity is required.')
        from backend import cart_lifecycle
        try:
            data=(cart_lifecycle.reconcile(DB,uid,operation_id,bearer_digest=authority) if reconcile else
                  commerce.cart_operation_status(DB,uid,operation_id,bearer_digest=authority))
            if data.get('status')=='UNKNOWN':
                from backend import cart_edit_journal
                data=(cart_edit_journal.reconcile(DB,uid,operation_id,bearer_digest=authority) if reconcile else
                      cart_edit_journal.inspect(DB,uid,operation_id,bearer_digest=authority))
            return Result(status='OK',message='Owner-scoped operation evidence.',data=data)
        except (cart_lifecycle.Conflict,commerce.Rejected):
            return Result(status='REJECTED',message='Invalid operation identity.')
    return result_call(commerce.view, DB, uid, fixture(),bearer_digest=authority)

@mcp.tool()
def add_to_cart(dish_id: str, ctx: Context, quantity: StrictInt = 1,
                operation: Literal['add', 'set', 'remove', 'replace', 'constraints', 'restrict', 'clear_spice', 'fence'] = 'add',
                replace_dish_id: str | None = None, budget_paise: StrictInt | None = None,
                request_allergens: list[str] | None = None, max_eta_minutes: StrictInt | None = None,
                reset_constraints: StrictBool = False, expected_cart_version: StrictInt | None = None,
                proposal_id: str | None = None, per_item_budget_paise: StrictInt | None = None,
                clear_per_item_budget: StrictBool = False,
                request_diet: Literal['veg', 'jain', 'eggetarian'] | None = None,
                spice_required: StrictBool = False, clear_spice: StrictBool = False,
                min_spice_level: Annotated[int, Field(strict=True, ge=1, le=5)] | None = None,
                max_spice_level: Annotated[int, Field(strict=True, ge=1, le=5)] | None = None,
                operation_id: str | None = None, workflow_id: str | None = None) -> Result:
    """Edit your cart, fence prior versioned edits, or apply an owned reviewed proposal."""
    if postgres_enabled():
        from backend import postgres_app_storage
        if operation=='fence':
            if (dish_id or quantity!=1 or operation_id is not None or workflow_id is not None or proposal_id is not None
                or replace_dish_id is not None or budget_paise is not None or request_allergens is not None or max_eta_minutes is not None
                or reset_constraints or per_item_budget_paise is not None or clear_per_item_budget or request_diet is not None
                or spice_required or clear_spice or min_spice_level is not None or max_spice_level is not None):
                return Result(status='REJECTED',message='Invalid cart fence.')
            try:
                fenced=postgres_app_storage.fence_cart(user_for(ctx)['id'],authority_for(ctx))
                return Result(status='OK',message='Cart fenced against earlier versioned edits.',data=fenced['cart'])
            except commerce.Rejected as error:return Result(status='REJECTED',message=str(error))
        if operation=='restrict':
            if (dish_id or quantity!=1 or workflow_id is not None or operation_id is not None or proposal_id is not None
                or replace_dish_id is not None or budget_paise is not None or reset_constraints
                or per_item_budget_paise is not None or clear_per_item_budget or clear_spice):
                return Result(status='NOT_IMPLEMENTED',message='This combined restriction is unavailable on the selected storage backend.')
            return result_call(postgres_app_storage.restrict,user_for(ctx)['id'],authority_for(ctx),expected_cart_version,
                               request_allergens,request_diet,max_eta_minutes,spice_required,min_spice_level,max_spice_level)
        if (operation not in ('add','set','remove') or workflow_id is not None or proposal_id is not None or replace_dish_id is not None
            or budget_paise is not None or request_allergens is not None or max_eta_minutes is not None
            or reset_constraints or per_item_budget_paise is not None or clear_per_item_budget or request_diet is not None
            or spice_required or clear_spice or min_spice_level is not None or max_spice_level is not None):
            return Result(status='NOT_IMPLEMENTED',message='This operation is unavailable on the selected storage backend.')
        workflow=ctx.request_context.request.scope['state'].get('twiggy_workflow')
        if operation=='add':
            return result_call(postgres_app_storage.add,user_for(ctx)['id'],authority_for(ctx),dish_id,quantity,operation_id,expected_cart_version,workflow=workflow)
        return result_call(postgres_app_storage.edit,user_for(ctx)['id'],authority_for(ctx),dish_id,quantity,operation,operation_id,expected_cart_version,workflow=workflow)
    if proposal_id is not None:
        if (dish_id or quantity != 1 or operation != 'add' or replace_dish_id is not None
                or budget_paise is not None or request_allergens is not None or max_eta_minutes is not None
                or reset_constraints or expected_cart_version is not None or per_item_budget_paise is not None
                or clear_per_item_budget or request_diet is not None or spice_required or clear_spice
                or min_spice_level is not None or max_spice_level is not None
                or operation_id is not None or workflow_id is not None):
            return Result(status='REJECTED', message='Apply the reviewed proposal by itself.')
        if not proposal_id or len(proposal_id) > 120:
            return Result(status='REJECTED', message='Invalid proposal.')
        return result_call(proposals.apply, DB, user_for(ctx)['id'], proposal_id,bearer_digest=authority_for(ctx))
    uid=user_for(ctx)['id'];authority=authority_for(ctx)
    if operation in ('add', 'replace'):
        try:exists=authorized_dish_exists(uid,authority,dish_id)
        except commerce.Rejected:return Result(status='REJECTED',message='Authorization expired or revoked.')
        if not exists:return Result(status='NOT_FOUND', message='Dish not found.')
    if operation in ('set','remove') and (operation_id is not None or workflow_id is not None):
        # Only consume an existing server-prepared journal entry with its
        # recorded worker fence. MCP arguments never provide lease authority.
        from backend import cart_edit_journal
        if (replace_dish_id is not None or budget_paise is not None or request_allergens is not None or
                max_eta_minutes is not None or reset_constraints or per_item_budget_paise is not None or
                clear_per_item_budget or request_diet is not None or spice_required or clear_spice or
                min_spice_level is not None or max_spice_level is not None):
            return Result(status='REJECTED',message='Identified edit cannot change other requirements.')
        try:
            data=cart_edit_journal.apply(DB,uid,operation_id,workflow_id,dish_id,quantity,operation,expected_cart_version,require_lease=True,bearer_digest=authority)
            return Result(status='OK',message='Simulated development commerce.',data=data)
        except (cart_edit_journal.Conflict,commerce.Rejected):
            return Result(status='REJECTED',message='The cart operation is unavailable or needs recovery.')
    if operation_id is not None or workflow_id is not None:
        from backend import cart_lifecycle
        if (operation!='add' or replace_dish_id is not None or budget_paise is not None or
            request_allergens is not None or max_eta_minutes is not None or reset_constraints or
            per_item_budget_paise is not None or clear_per_item_budget or request_diet is not None or
            spice_required or clear_spice or min_spice_level is not None or max_spice_level is not None):
            return Result(status='REJECTED',message='Operation identity supports only version-bound cart additions.')
        try:
            prepared=cart_lifecycle.prepare(DB,uid,operation_id,workflow_id,dish_id,quantity,expected_cart_version,bearer_digest=authority)
            if prepared!='COMMITTED':cart_lifecycle.dispatch(DB,uid,operation_id,bearer_digest=authority)
        except cart_lifecycle.Conflict as error:
            return Result(status='REJECTED',message=str(error))
    return result_call(commerce.update_cart, DB, uid, fixture(), dish_id, quantity, operation, replace_dish_id, budget_paise, request_allergens, max_eta_minutes, reset_constraints, expected_cart_version, per_item_budget_paise, clear_per_item_budget, request_diet, spice_required, clear_spice, min_spice_level, max_spice_level, operation_id, workflow_id,bearer_digest=authority)

@mcp.tool()
def preview_order(ctx: Context) -> Result:
    """Validate the live cart and issue an expiring, single-use confirmation."""
    if postgres_enabled():
        from backend import postgres_app_storage
        return result_call(postgres_app_storage.preview,user_for(ctx)['id'],authority_for(ctx),workflow=ctx.request_context.request.scope['state'].get('twiggy_workflow'))
    return result_call(commerce.preview, DB, user_for(ctx)['id'], fixture(),bearer_digest=authority_for(ctx))

@mcp.tool()
def place_order(confirmation_id: str, ctx: Context, high_value_acknowledged_total_paise: StrictInt | None = None) -> Result:
    """Place a previewed simulated order; totals above 200000 paise require exact-total acknowledgement."""
    if postgres_enabled():
        from backend import postgres_app_storage
        return result_call(postgres_app_storage.place,user_for(ctx)['id'],authority_for(ctx),confirmation_id,high_value_acknowledged_total_paise,workflow=ctx.request_context.request.scope['state'].get('twiggy_workflow'))
    return result_call(commerce.place, DB, user_for(ctx)['id'], fixture(), confirmation_id, high_value_acknowledged_total_paise,bearer_digest=authority_for(ctx))

@mcp.tool()
def track_order(ctx: Context, order_id: str | None = None, confirmation_id: str | None = None) -> Result:
    """Return the owner's persistent, simulated order timeline."""
    if postgres_enabled():
        from backend import postgres_app_storage
        try:found=postgres_app_storage.track(user_for(ctx)['id'],authority_for(ctx),order_id,confirmation_id)
        except commerce.Rejected as error:return Result(status='REJECTED',message=str(error))
        return Result(status='OK',message='Simulated development commerce.',data=found) if found else Result(status='NOT_FOUND',message='No order found yet; the outcome may still be unknown.')
    if confirmation_id and not order_id:
        try:found = commerce.find_order_by_confirmation(DB, user_for(ctx)['id'], confirmation_id,bearer_digest=authority_for(ctx))
        except commerce.Rejected:return Result(status='REJECTED',message='Authorization expired or revoked.')
        return Result(status='OK', message='Simulated order found.', data=found) if found else Result(status='NOT_FOUND', message='No order found yet; the outcome may still be unknown.')
    if not order_id or confirmation_id:
        return Result(status='REJECTED', message='Provide one order ID or confirmation ID.')
    return result_call(commerce.track, DB, user_for(ctx)['id'], order_id,bearer_digest=authority_for(ctx))

@mcp.tool()
def cancel_order(order_id: str, ctx: Context, operation_id: str | None = None, workflow_id: str | None = None) -> Result:
    """Cancel the owner's simulated order while it is PLACED."""
    if postgres_enabled():
        from backend import postgres_app_storage
        if workflow_id is not None:return Result(status='NOT_IMPLEMENTED',message='Workflow-owned cancellation is unavailable on this backend.')
        return result_call(postgres_app_storage.cancel,user_for(ctx)['id'],authority_for(ctx),order_id,operation_id,workflow=ctx.request_context.request.scope['state'].get('twiggy_workflow'))
    uid=user_for(ctx)['id'];authority=authority_for(ctx)
    if operation_id is not None or workflow_id is not None:
        # IDs are references only: an existing server-prepared lease-bound
        # admission is required; model-supplied values grant no authority.
        from backend import order_cancel_journal
        try:return Result(status='OK',message='Simulated order cancelled.',data=order_cancel_journal.apply(DB,uid,operation_id,workflow_id,order_id,bearer_digest=authority))
        except (order_cancel_journal.Conflict,commerce.Rejected):return Result(status='REJECTED',message='Cancellation unavailable or requires recovery.')
    return result_call(commerce.track, DB, uid, order_id, None, True,bearer_digest=authority)

mcp_app = mcp.streamable_http_app()

class AuthenticateMCP:
    def __init__(self, app):
        self.app = app
    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            headers = dict(scope['headers'])
            try:
                authorization=headers.get(b'authorization', b'').decode('latin-1')
                profile = profile_for_token(authorization)
            except restore_lab.RecoveryBlocked:
                return await JSONResponse({'error':'Recovery admission unavailable'},status_code=503)(scope,receive,send)
            if not profile:
                return await JSONResponse({'error': 'Unauthorized'}, status_code=401, headers={'WWW-Authenticate': 'Bearer'})(scope, receive, send)
            scope.setdefault('state', {})['twiggy_user'] = profile
            scope['state']['twiggy_bearer_digest']=sha256(authorization[7:].encode()).hexdigest()
            workflow_names=(b'x-twiggy-workflow-id',b'x-twiggy-workflow-fence',b'x-twiggy-workflow-lease')
            if any(name in headers for name in workflow_names):
                scope['state']['twiggy_workflow']={key:headers.get(name,b'').decode('latin-1') for key,name in zip(('id','fence','secret'),workflow_names)}
        await self.app(scope, receive, send)

@asynccontextmanager
async def lifespan(app):
    setup()
    from backend import otel_local_export
    exporter=otel_local_export.configure()
    try:
        async with mcp.session_manager.run():
            yield
    finally:
        if exporter is not None:exporter.shutdown()

class PrivateAPIResponses:
    """Keep credentials and user responses out of browser and intermediary caches."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (postgres_enabled() and scope['type']=='http' and scope['path'].startswith('/api/genie/')
                and scope['path'] not in ('/api/genie/signup','/api/genie/login','/api/genie/logout','/api/genie/profile','/api/genie/state','/api/genie/chat','/api/genie/cart','/api/genie/cart/settle','/api/genie/cart/replacement-review','/api/genie/proposals/apply','/api/genie/proposals/decline','/api/genie/preview','/api/genie/decline','/api/genie/approve','/api/genie/approve/retry','/api/genie/recover','/api/genie/order/events','/api/genie/order/track','/api/genie/order/cancel')
                and scope['path'] not in ('/api/genie/cart-review-checkpoints', '/api/genie/voice/options', '/api/genie/voice/transcribe')
                and not re.fullmatch(r'/api/genie/cart-review-checkpoints/[A-Za-z0-9_-]{16,120}/(?:resume|delete)',scope['path'])
                and not re.fullmatch(r'/api/genie/cart/operations/[A-Za-z0-9_-]{16,80}/reconcile',scope['path'])):
            return await JSONResponse({'detail':'This customer capability is not yet available for PostgreSQL.'},status_code=503)(scope,receive,send)
        if scope['type'] != 'http' or not scope['path'].startswith(('/api/', '/mcp')):
            await self.app(scope, receive, send)
            return

        async def send_private(message):
            if message['type'] == 'http.response.start':
                headers = [(key, value) for key, value in message.get('headers', [])
                           if key.lower() != b'cache-control']
                message = {**message, 'headers':[*headers, (b'cache-control', b'no-store')]}
            await send(message)

        await self.app(scope, receive, send_private)


class ProductionAdmission:
    """Bound account creation, authentication and public evaluator issuance."""
    LIMITS = {'/api/genie/signup': 10, '/api/genie/login': 30, '/api/eval/token': 60,
              '/api/genie/chat': 20, '/api/genie/voice/transcribe': 10}

    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.windows = {}

    async def __call__(self, scope, receive, send):
        path = scope.get('path', '')
        if scope['type'] != 'http' or scope.get('method') != 'POST' or path not in self.LIMITS:
            return await self.app(scope, receive, send)
        now = time.monotonic()
        client = scope.get('client')
        address = client[0] if client else 'unknown'
        key = (address, path)
        with self.lock:
            self.windows = {k: v for k, v in self.windows.items() if now - v[0] < 60}
            start, count = self.windows.get(key, (now, 0))
            allowed = count < self.LIMITS[path] and (key in self.windows or len(self.windows) < 10000)
            if allowed:
                self.windows[key] = (start, count + 1)
            retry = max(1, int(60 - (now - start)) + 1)
        if not allowed:
            return await JSONResponse({'detail':'Request limit reached.'}, status_code=429,
                                      headers={'Retry-After':str(retry), 'Cache-Control':'no-store'})(scope, receive, send)
        return await self.app(scope, receive, send)


app = FastAPI(lifespan=lifespan)
app.add_middleware(PrivateAPIResponses)
app.add_middleware(HTTPMetrics)
if os.environ.get('TWIGGY_PRODUCTION') == '1':
    if postgres_enabled() or not os.path.isabs(DB) or not configured_list('TWIGGY_WEB_HOSTS') or not mcp_hosts:
        raise RuntimeError('Production requires an absolute SQLite path and explicit host settings')
    if not os.environ.get('TWIGGY_CATALOG_SOURCE'):
        raise RuntimeError('Production requires an explicit catalog source')
    if not os.environ.get('TWIGGY_WORKFLOW_ESTIMATED_TOKEN_LIMIT') or not os.environ.get('TWIGGY_WORKFLOW_OBSERVED_TOKEN_LIMIT'):
        raise RuntimeError('Production requires provider token limits')
    from backend.workflow_context import Workflow
    Workflow.start(1)
    app.add_middleware(ProductionAdmission)
web_hosts = configured_list('TWIGGY_WEB_HOSTS')
if web_hosts:
    if '*' in web_hosts:
        raise ValueError('Web host settings require explicit values')
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1','localhost',*web_hosts])


@app.exception_handler(restore_lab.RecoveryBlocked)
async def recovery_unavailable(request: Request, exc: restore_lab.RecoveryBlocked):
    return JSONResponse({'detail':'Recovery admission unavailable.'}, status_code=503)

@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse({'detail':'Invalid request fields.'}, status_code=422)

@app.get('/health')
def health():
    return {'status': 'ok', 'mode': 'development'}

@app.get('/api/catalog/source')
def catalog_info():
    if postgres_enabled():
        from backend import postgres_app_storage
        return postgres_app_storage.catalog_info()
    source = catalog_source()
    policy = None
    with closing(connect(DB)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_provenance'").fetchone():
            columns = {row[1] for row in db.execute('PRAGMA table_info(catalog_provenance)')}
            if 'availability_policy' in columns:
                policy = db.execute('SELECT availability_policy FROM catalog_provenance').fetchone()[0]
    return {'source':source, 'availability_policy':policy}


def browse_catalog():
    if postgres_enabled():
        from backend import postgres_app_storage
        return postgres_app_storage.browse_catalog()
    return fixture()


def browse_restaurant(restaurant):
    return {field: restaurant.get(field) for field in ('id', 'name', 'city', 'cuisine', 'rating', 'open')}


def browse_dish(dish):
    public = public_dish(dish)
    return {field: public.get(field) for field in (
        'id', 'name', 'price_paise', 'kind', 'jain_friendly', 'allergens', 'available', 'spice_level',
    )}


@app.get('/api/catalog/restaurants')
def browse_restaurants(
    city: Annotated[str, Field(max_length=120)] = '',
    cuisine: Annotated[str, Field(max_length=120)] = '',
    q: Annotated[str, Field(max_length=200)] = '',
    offset: Annotated[int, Field(ge=0)] = 0,
):
    restaurants = browse_catalog()
    cities = sorted({r['city'] for r in restaurants if r.get('city')}, key=str.casefold)
    local = [r for r in restaurants if not city or normalized(city) == normalized(r['city'])]
    cuisines = sorted({r['cuisine'] for r in local if r.get('cuisine')}, key=str.casefold)
    matches = [
        r for r in local
        if (not cuisine or normalized(cuisine) == normalized(r['cuisine']))
        and (not q or literal_contains(r['name'], q) or literal_contains(r.get('cuisine') or '', q)
             or any(literal_contains(d['name'], q) for d in r['dishes']))
    ]
    matches.sort(key=lambda r: (normalized(r['name']), r['id']))
    page_size = 18
    page = []
    for restaurant in matches[offset:offset + page_size]:
        dishes = [d for d in restaurant['dishes'] if d.get('available') is True and valid_price(d)]
        page.append({**browse_restaurant(restaurant), 'highlights': [browse_dish(d) for d in dishes[:2]]})
    return {'cities': cities, 'cuisines': cuisines, 'restaurants': page,
            'next_offset': offset + page_size if offset + page_size < len(matches) else None}


@app.get('/api/catalog/restaurants/{restaurant_id}')
def browse_menu(restaurant_id: str):
    restaurant = next((r for r in browse_catalog() if r['id'] == restaurant_id), None)
    if restaurant is None:
        raise HTTPException(404, 'This restaurant is no longer listed.')
    return {**browse_restaurant(restaurant), 'dishes': [browse_dish(d) for d in restaurant['dishes']]}

@app.get('/api/catalog/dish-labels')
def browse_dish_labels(id: Annotated[list[Short], Query(min_length=1, max_length=100)]):
    ids = set(id)
    return {'dishes': {dish['id']: dish['name'] for restaurant in browse_catalog()
                       for dish in restaurant['dishes'] if dish['id'] in ids}}


@app.get('/ready')
def ready():
    if postgres_enabled():
        try:
            from backend import postgres_app_storage
            dsn,epoch=postgres_app_storage._settings()
            with postgres_app_storage.connection(dsn) as db,postgres_app_storage.transaction(db):
                postgres_app_storage._guard(db,epoch);postgres_app_storage._catalog(db)
            return {'status':'ready','storage':'postgresql','capabilities':['accounts','authentication','profile_edit','order_restrictions','discovery','menu','identified_cart_addition','identified_cart_edit','simulated_preview','simulated_order','simulated_cancellation']}
        except Exception:return JSONResponse({'status':'unavailable'},status_code=503)
    try:
        with closing(connect(DB, mode='ro', timeout=1)) as db:
            commerce.catalog(db)
            db.execute('SELECT 1 FROM account_sessions LIMIT 1')
            required = {'users', 'tokens', 'accounts', 'account_sessions', 'delivery_points',
                        'cart_items', 'cart_settings', 'cart_item_limits', 'cart_order_diet',
                        'cart_unverified_spice', 'cart_spice_levels', 'cart_recovery_scope', 'contract_attempts',
                        'confirmations', 'orders', 'genie_recovery', 'genie_approval_retries', 'schema_migrations'}
            present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            applied = {row[0] for row in db.execute('SELECT name FROM schema_migrations')}
            migrations = {path.name for path in (ROOT / 'backend' / 'migrations').glob('*.sql')}
            if not required.issubset(present) or not migrations or not migrations.issubset(applied):
                return JSONResponse({'status':'unavailable'}, status_code=503)
    except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError):
        return JSONResponse({'status':'unavailable'}, status_code=503)
    return {'status':'ready'}


@app.post('/api/eval/token', status_code=201)
def eval_token(profile: ProfileIn):
    if postgres_enabled():
        from backend import postgres_app_storage
        return {'token':postgres_app_storage.issue_eval(profile)}
    token = secrets.token_urlsafe(32)
    with closing(connect(DB)) as db, db:
        cur = db.execute('INSERT INTO users(diet,allergens,city,budget) VALUES(?,?,?,?)', (profile.diet, json.dumps(profile.allergens), profile.city, profile.budget))
        db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)', (sha256(token.encode()).hexdigest(), cur.lastrowid))
    return {'token': token}

@app.get('/api/profile')
def get_profile(authorization: str | None = Header(default=None)):
    user = profile_for_token(authorization)
    if not user:
        raise HTTPException(status_code=401, detail='Unauthorized')
    return user

@app.get('/api/orders/{order_id}/local-event')
def postgres_local_order_event(order_id: str, authorization: str | None = Header(default=None)):
    """Owner-scoped local PostgreSQL event projection status, not merchant delivery."""
    if not postgres_enabled():
        raise HTTPException(status_code=404, detail='Not found')
    user=profile_for_token(authorization)
    if not user:
        raise HTTPException(status_code=401, detail='Unauthorized')
    from backend import postgres_order_outbox, postgres_app_storage
    try:
        return postgres_order_outbox.customer_status(user['id'],sha256(authorization[7:].encode()).hexdigest(),order_id)
    except postgres_app_storage.Rejected:
        raise HTTPException(status_code=401, detail='Unauthorized') from None
    except ValueError:
        raise HTTPException(status_code=400, detail='Invalid order identity') from None

# Route only supported PostgreSQL customer operations to their dedicated adapter;
# SQLite continues through its original handlers with unchanged semantics.
from fastapi import Cookie
from backend import genie as genie_module

@app.post('/api/genie/cart-review-checkpoints')
async def v24_save_cart_review(body: genie_module.CartReviewCheckpointSave,request: Request,x_twiggy_request: str | None=Header(default=None),twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.save_review_checkpoint(body,request,x_twiggy_request,twiggy_session)
    return await genie_module.save_cart_review_checkpoint(body,request,x_twiggy_request,twiggy_session)

@app.get('/api/genie/cart-review-checkpoints')
async def v24_list_cart_reviews(twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.list_review_checkpoints(twiggy_session)
    return await genie_module.list_cart_review_checkpoints(twiggy_session)

@app.post('/api/genie/cart-review-checkpoints/{checkpoint_id}/resume')
async def v24_resume_cart_review(checkpoint_id: str,body: genie_module.CartReviewCheckpointRevision,request: Request,x_twiggy_request: str | None=Header(default=None),twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.resume_review_checkpoint(checkpoint_id,body,request,x_twiggy_request,twiggy_session)
    return await genie_module.resume_cart_review_checkpoint(checkpoint_id,body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/cart-review-checkpoints/{checkpoint_id}/delete')
async def v24_delete_cart_review(checkpoint_id: str,body: genie_module.CartReviewCheckpointRevision,request: Request,x_twiggy_request: str | None=Header(default=None),twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.delete_review_checkpoint(checkpoint_id,body,request,x_twiggy_request,twiggy_session)
    return await genie_module.delete_cart_review_checkpoint(checkpoint_id,body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/cart/replacement-review')
async def v22_replacement_review(body: genie_module.TargetedRepair,request: Request,x_twiggy_request: str | None=Header(default=None),twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.replacement_review(body,request,x_twiggy_request,twiggy_session)
    return await genie_module.targeted_replacement_review(body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/proposals/apply')
async def v22_replacement_apply(body: genie_module.ProposalApproval,request: Request,x_twiggy_request: str | None=Header(default=None),twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.replacement_apply(body,request,x_twiggy_request,twiggy_session)
    return await genie_module.approve_proposal(body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/proposals/decline')
async def v22_replacement_decline(body: genie_module.ProposalApproval,request: Request,x_twiggy_request: str | None=Header(default=None),twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.replacement_decline(body,request,x_twiggy_request,twiggy_session)
    return await genie_module.decline_proposal(body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/chat')
async def v19_chat(body: genie_module.Chat, request: Request, x_twiggy_request: str | None=Header(default=None), twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.chat(body,request,x_twiggy_request,twiggy_session)
    return await genie_module.chat(body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/cart')
async def v19_cart(body: genie_module.CartEdit, request: Request, x_twiggy_request: str | None=Header(default=None), twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.edit(body,request,x_twiggy_request,twiggy_session)
    return await genie_module.edit_cart(body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/cart/settle')
async def v19_settle(body: genie_module.CartSettlement, request: Request, x_twiggy_request: str | None=Header(default=None), twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.settle(body,request,x_twiggy_request,twiggy_session)
    return await genie_module.settle_cart(body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/cart/operations/{operation_id}/reconcile')
async def v19_reconcile(operation_id: str, request: Request, x_twiggy_request: str | None=Header(default=None), twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.reconcile(operation_id,request,x_twiggy_request,twiggy_session)
    return await genie_module.reconcile_cart_operation(operation_id,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/preview')
async def v20_preview(request: Request, x_twiggy_request: str | None=Header(default=None), twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.preview(request,x_twiggy_request,twiggy_session)
    return await genie_module.preview(request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/decline')
async def v20_decline(request: Request, body: genie_module.Decline | None=None, x_twiggy_request: str | None=Header(default=None), twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.decline(body,request,x_twiggy_request,twiggy_session)
    return await genie_module.decline(request,body,x_twiggy_request,twiggy_session)

@app.post('/api/genie/approve')
async def v20_approve(body: genie_module.Approval, request: Request, x_twiggy_request: str | None=Header(default=None), twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.approve(body,request,x_twiggy_request,twiggy_session)
    return await genie_module.approve(body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/approve/retry')
async def v20_approve_retry(body: genie_module.ApprovalRetry, request: Request, x_twiggy_request: str | None=Header(default=None), twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.recover(request,x_twiggy_request,twiggy_session,review=body.review_id)
    return await genie_module.retry_approved_order(body,request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/recover')
async def v20_recover(request: Request, x_twiggy_request: str | None=Header(default=None), twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.recover(request,x_twiggy_request,twiggy_session)
    return await genie_module.recover(request,x_twiggy_request,twiggy_session)

@app.post('/api/genie/order/{action}')
async def v20_order(action: str,body: genie_module.OrderAction,request: Request,x_twiggy_request: str | None=Header(default=None),twiggy_session: str | None=Cookie(default=None)):
    if postgres_enabled():
        from backend import postgres_genie_v19
        return await postgres_genie_v19.order(action,body,request,x_twiggy_request,twiggy_session)
    return await genie_module.order(action,body,request,x_twiggy_request,twiggy_session)

app.include_router(genie_router)
from backend.group_tracking_stream import router as group_tracking_router
app.include_router(group_tracking_router)
from backend.speech import router as speech_router
app.include_router(speech_router)
app.mount('/assets', StaticFiles(directory=ROOT / 'frontend'), name='assets')

@app.get('/')
@app.get('/restaurants')
@app.get('/restaurants/{restaurant_id}')
@app.get('/genie')
@app.get('/cart')
@app.get('/checkout')
@app.get('/orders')
@app.get('/orders/{order_id}')
@app.get('/orders/{order_id}/confirmation')
@app.get('/group')
@app.get('/profile')
@app.get('/login')
@app.get('/register')
@app.get('/start')
def genie_home(restaurant_id: str = '', order_id: str = ''):
    return FileResponse(ROOT / 'frontend/index.html')

app.router.routes.append(Mount('/', app=AuthenticateMCP(mcp_app)))
