"""SQLite development commerce. Every mutation and checkout owns a DB transaction."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import secrets
import time

from backend.dev_api import connect
from backend import contract_recovery
from backend.eta import dish_eta
from backend.policy import catalog_facts, evaluate, normalize_allergen, valid_price
from backend.search import normalized

PREVIEW_TTL_SECONDS = 300
HIGH_VALUE_PAISE = 200_000
STEP_SECONDS = 60
STATES = ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED')

def catalog_label(restaurants):
    values=[r.get('catalog_source') for r in restaurants]
    if any(not isinstance(value,str) or not value.strip() for value in values):return 'unattributed-catalog'
    labels=set(values)
    if len(labels)==1:
        label=next(iter(labels))
        if isinstance(label,str) and label.strip():return label
    return 'unattributed-catalog'

class Rejected(Exception):
    pass

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)

def timestamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()

def setup(db_path, restaurants, source=None):
    explicit_source=source is not None
    if source is None:source='synthetic-development-only'
    if not isinstance(source, str) or not source.strip():
        raise ValueError('Catalog source label is required')
    with closing(connect(db_path)) as db, db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS development_catalog (id INTEGER PRIMARY KEY CHECK(id=1), restaurants TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'synthetic-development-only');
        CREATE TABLE IF NOT EXISTS cart_operations_v1 (
            user_id INTEGER NOT NULL REFERENCES users(id), operation_id TEXT NOT NULL,
            workflow_id TEXT NOT NULL, request_hash TEXT NOT NULL, result_version INTEGER NOT NULL,
            created_at INTEGER NOT NULL, PRIMARY KEY(user_id,operation_id)
        );
        CREATE TABLE IF NOT EXISTS cart_settings (
            user_id INTEGER PRIMARY KEY REFERENCES users(id), version INTEGER NOT NULL DEFAULT 0,
            budget_paise INTEGER, request_allergens TEXT NOT NULL DEFAULT '[]', max_eta_minutes INTEGER
        );
        CREATE TABLE IF NOT EXISTS cart_item_limits (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            per_item_budget_paise INTEGER CHECK(per_item_budget_paise IS NULL OR per_item_budget_paise BETWEEN 0 AND 1000000000)
        );
        CREATE TABLE IF NOT EXISTS cart_order_diet (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            request_diet TEXT NOT NULL CHECK(request_diet IN ('veg','jain','eggetarian'))
        );
        CREATE TABLE IF NOT EXISTS cart_unverified_spice (
            user_id INTEGER PRIMARY KEY REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS cart_spice_levels (
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            min_spice_level INTEGER CHECK(min_spice_level IS NULL OR min_spice_level BETWEEN 1 AND 5),
            max_spice_level INTEGER CHECK(max_spice_level IS NULL OR max_spice_level BETWEEN 1 AND 5),
            CHECK(min_spice_level IS NOT NULL OR max_spice_level IS NOT NULL),
            CHECK(min_spice_level IS NULL OR max_spice_level IS NULL OR min_spice_level <= max_spice_level)
        );
        CREATE TABLE IF NOT EXISTS contract_attempts (
            user_id INTEGER PRIMARY KEY REFERENCES users(id), proposal_hash TEXT NOT NULL,
            expires_at REAL NOT NULL, outcome TEXT CHECK(outcome IN ('APPLIED','REJECTED'))
        );
        CREATE TABLE IF NOT EXISTS confirmations (
            token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
            snapshot TEXT NOT NULL, expires_at REAL NOT NULL, consumed INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS confirmation_catalog_revisions (
            token_hash TEXT PRIMARY KEY REFERENCES confirmations(token_hash),
            generation TEXT NOT NULL, revision INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS confirmation_recovery_bindings (
            token_hash TEXT PRIMARY KEY REFERENCES confirmations(token_hash),
            deployment TEXT NOT NULL, database_id TEXT NOT NULL, epoch INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
            confirmation_hash TEXT NOT NULL UNIQUE REFERENCES confirmations(token_hash),
            snapshot TEXT NOT NULL, placed_at REAL NOT NULL, cancelled_at REAL
        );
        ''')
        from backend import cart_lifecycle,cart_outbox
        cart_lifecycle.setup(db);cart_outbox.setup(db)
        columns = {row[1] for row in db.execute('PRAGMA table_info(development_catalog)')}
        if 'source' not in columns:
            db.execute("ALTER TABLE development_catalog ADD COLUMN source TEXT NOT NULL DEFAULT 'synthetic-development-only'")
            stored = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()
            if stored:
                provenance=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_provenance'").fetchone()
                rows=db.execute('SELECT source FROM catalog_provenance').fetchall() if provenance else []
                known=rows[0][0] if len(rows)==1 and isinstance(rows[0][0],str) and rows[0][0].strip() else 'unattributed-catalog'
                db.execute('UPDATE development_catalog SET source=? WHERE id=1', (known,))
        existing = db.execute('SELECT source FROM development_catalog WHERE id=1').fetchone()
        if existing and existing[0] != source and (explicit_source or existing[0]!='unattributed-catalog'):
            raise ValueError('Catalog source does not match the existing database')
        db.execute('INSERT OR IGNORE INTO development_catalog(id,restaurants,source) VALUES(1,?,?)', (canonical(restaurants), source))
        from backend import catalog_revision
        catalog_revision.setup(db)
    # Direct local users of setup, as well as app startup, must receive the
    # same ordered schema migrations before proposal transactions run.
    from backend import accounts, recovery
    recovery.setup(db_path)
    accounts.migration(db_path)

def catalog(db):
    columns = {row[1] for row in db.execute('PRAGMA table_info(development_catalog)')}
    row = db.execute(('SELECT restaurants,source FROM development_catalog WHERE id=1' if 'source' in columns
                      else 'SELECT restaurants FROM development_catalog WHERE id=1')).fetchone()
    if not row:
        raise Rejected('Catalog is unavailable.')
    restaurants = json.loads(row[0])
    source = row[1] if len(row) > 1 else 'unattributed-catalog'
    return [{**restaurant, 'catalog_source':source} for restaurant in restaurants]

def profile(db, uid):
    row = db.execute('SELECT id,diet,allergens,city,budget,address FROM users WHERE id=?', (uid,)).fetchone()
    if not row:
        raise Rejected('Profile not found.')
    point = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_points'").fetchone():
        point = db.execute('SELECT latitude,longitude FROM delivery_points WHERE user_id=?', (uid,)).fetchone()
    return dict(latitude=point[0] if point else None, longitude=point[1] if point else None, id=row[0], diet=row[1], allergens=json.loads(row[2]), city=row[3], budget=row[4], address=row[5])

def settings(db, uid):
    db.execute('INSERT OR IGNORE INTO cart_settings(user_id) VALUES (?)', (uid,))
    row = db.execute('SELECT version,budget_paise,request_allergens,max_eta_minutes FROM cart_settings WHERE user_id=?', (uid,)).fetchone()
    item_limit = db.execute('SELECT per_item_budget_paise FROM cart_item_limits WHERE user_id=?', (uid,)).fetchone()
    order_diet = db.execute('SELECT request_diet FROM cart_order_diet WHERE user_id=?', (uid,)).fetchone()
    return dict(version=row[0], budget_paise=row[1], request_allergens=json.loads(row[2]), max_eta_minutes=row[3],
                per_item_budget_paise=item_limit[0] if item_limit else None, request_diet=order_diet[0] if order_diet else None,
                spice_required=db.execute('SELECT 1 FROM cart_unverified_spice WHERE user_id=?', (uid,)).fetchone() is not None,
                min_spice_level=(lambda row: row[0] if row else None)(db.execute('SELECT min_spice_level FROM cart_spice_levels WHERE user_id=?', (uid,)).fetchone()),
                max_spice_level=(lambda row: row[0] if row else None)(db.execute('SELECT max_spice_level FROM cart_spice_levels WHERE user_id=?', (uid,)).fetchone()))

def rows(db, uid):
    return dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=? ORDER BY dish_id', (uid,)).fetchall())

def snapshot(user, conf, items, restaurants, require_items=True):
    if require_items and not items:
        raise Rejected('Cart is empty.')
    if items and conf.get('spice_required'):
        raise Rejected('A qualitative spice request has no confirmed numeric level. Review it before adding or ordering.')
    indexed = {}
    for restaurant in restaurants:
        for dish in restaurant['dishes']:
            dish_id=dish['id']
            if dish_id not in items:
                continue
            if dish_id in indexed:
                raise Rejected('A cart dish has ambiguous catalog evidence.')
            indexed[dish_id]=(restaurant,dish)
    chosen = []
    estimates = []
    restaurant_id = None
    restrictions = frozenset(user['allergens'] + conf['request_allergens'])
    for dish_id, quantity in sorted(items.items()):
        found = indexed.get(dish_id)
        if not found:
            raise Rejected('A cart dish is no longer available.')
        restaurant, dish = found
        if (restaurant.get('open') is not True or dish.get('available') is not True or normalized(restaurant['city']) != normalized(user['city'])):
            raise Rejected('Restaurant or dish is unavailable.')
        if restaurant_id is not None and restaurant_id != restaurant['id']:
            raise Rejected('Cart must contain dishes from one restaurant.')
        restaurant_id = restaurant['id']
        if type(quantity) is not int or not 1 <= quantity <= 20:
            raise Rejected('Invalid quantity.')
        facts = catalog_facts(dish)
        verdict = evaluate(user['diet'], restrictions, facts)
        requested_verdict = evaluate(conf['request_diet'], restrictions, facts) if conf.get('request_diet') else verdict
        if not verdict.allowed or not requested_verdict.allowed:
            raise Rejected('Dish conflicts with dietary restrictions or has insufficient metadata: ' + ', '.join(verdict.reasons + requested_verdict.reasons))
        if not valid_price(dish):
            raise Rejected('Dish price is unavailable.')
        required_spice = conf.get('min_spice_level')
        if required_spice is not None:
            listed_spice = dish.get('spice_level')
            if type(listed_spice) is not int or not 1 <= listed_spice <= 5:
                raise Rejected('Spice level is unknown, so this dish cannot meet the current-order spice requirement.')
            if listed_spice < required_spice:
                raise Rejected('Dish is below the current-order minimum spice level.')
        if conf.get('max_spice_level') is not None:
            listed_spice = dish.get('spice_level')
            if type(listed_spice) is not int or not 1 <= listed_spice <= 5:
                raise Rejected('Spice level is unknown, so this dish cannot meet the current-order spice range.')
            if listed_spice > conf['max_spice_level']:
                raise Rejected('Dish is above the current-order maximum spice level.')
        per_item_limit = conf.get('per_item_budget_paise')
        if per_item_limit is not None and dish['price_paise'] > per_item_limit:
            raise Rejected('Dish price exceeds the per-dish budget.')
        estimates.append(dish_eta(user, restaurant, dish))
        chosen.append({'dish_id':dish_id, 'name':dish['name'], 'restaurant_id':restaurant['id'], 'restaurant_name':restaurant['name'], 'quantity':quantity, 'unit_price_paise':dish['price_paise'], 'kind':dish['kind'], 'jain_friendly':facts.jain_friendly, 'allergens':dish['allergens'] if facts.allergens is not None else None})
        cuisine = restaurant.get('cuisine')
        if isinstance(cuisine, str) and 1 <= len(cuisine.strip()) <= 60:
            # Captured alongside the order snapshot; never reconstruct historical
            # preference evidence from a later, possibly changed catalog.
            chosen[-1]['restaurant_cuisine'] = cuisine.strip()
        if 'availability_source' in dish:
            chosen[-1]['availability_source'] = dish['availability_source']
        if 'spice_level' in dish:
            level = dish['spice_level']
            chosen[-1]['spice_level'] = level if type(level) is int and 1 <= level <= 5 else None
    eta = max(estimates) if estimates and None not in estimates else None
    if items and conf['max_eta_minutes'] is not None:
        if eta is None:
            raise Rejected('ETA is unavailable, so the requested time limit cannot be verified.')
        if eta > conf['max_eta_minutes']:
            raise Rejected('Estimated delivery exceeds the requested time limit.')
    if sum(items.values()) > 20:
        raise Rejected('Cart is limited to 20 items.')
    total = sum(i['unit_price_paise'] * i['quantity'] for i in chosen)
    budget = conf['budget_paise'] if conf['budget_paise'] is not None else user['budget'] * 100
    if total > budget:
        raise Rejected('Cart total exceeds the applicable budget.')
    allergen_facts_known = all(catalog_facts(indexed[item['dish_id']][1]).allergens is not None for item in chosen)
    evidence = {
        'diet': {'status':'met' if chosen else 'unknown', 'scope':'profile and current order'},
        'allergens': {'status':('unknown' if not allergen_facts_known else 'met') if chosen else 'unknown',
                      'scope':'profile and current order', 'cross_contact':'unknown'},
        'budget': {'status':'met' if chosen else 'unknown', 'scope':'whole order', 'total_paise':total, 'limit_paise':budget},
        'per_item_budget': {'status':'not_requested' if conf.get('per_item_budget_paise') is None else ('met' if chosen else 'unknown'),
                            'scope':'each dish', 'limit_paise':conf.get('per_item_budget_paise')},
        'eta': {'status':'not_requested' if conf['max_eta_minutes'] is None else ('unknown' if eta is None else 'met'),
                'scope':'whole order', 'minutes':eta, 'limit_minutes':conf['max_eta_minutes']},
        'spice': {'status':'unknown' if conf.get('spice_required') else ('not_requested' if conf.get('min_spice_level') is None and conf.get('max_spice_level') is None else 'met'),
                  'scope':'current order', 'source':'listed catalog value'},
        'availability': {'status':'met' if chosen else 'unknown', 'scope':'current catalog listing',
                         'live_stock':'unknown'},
    }
    return {'cart_version':conf['version'], 'items':chosen, 'total_paise':total, 'subtotal_paise':total, 'fees':'not modelled',
            'constraint_evidence':evidence,
            'constraints':{'diet':user['diet'], 'request_diet':conf.get('request_diet'), 'spice_required':conf.get('spice_required', False), 'min_spice_level':conf.get('min_spice_level'), 'max_spice_level':conf.get('max_spice_level'), 'profile_allergens':user['allergens'], 'request_allergens':conf['request_allergens'], 'budget_paise':budget, 'budget_source':'request' if conf['budget_paise'] is not None else 'profile_default', 'max_eta_minutes':conf['max_eta_minutes'], 'per_item_budget_paise':conf.get('per_item_budget_paise')},
            'profile_state':{'city':user['city'], 'address':user['address'], 'default_budget_rupees':user['budget'], 'latitude':user.get('latitude'), 'longitude':user.get('longitude')},
            'eta':eta if eta is not None else 'unavailable', 'eta_minutes':eta, 'fees_and_taxes':'not modelled', 'source': catalog_label(restaurants)}

def cart_for_review(user, conf, items, restaurants, reason):
    """Show current catalog listings separately from an invalid checkout quote."""
    indexed = {}
    for restaurant in restaurants:
        for dish in restaurant['dishes']:
            dish_id=dish['id']
            if dish_id in items:
                indexed[dish_id]=None if dish_id in indexed else dish
    listed_items = []
    for dish_id, quantity in sorted(items.items()):
        dish = indexed.get(dish_id)
        listed_items.append({'dish_id':dish_id, 'name':dish.get('name', 'Unavailable item') if dish else 'Unavailable item',
                             'quantity':quantity, 'unit_price_paise':None,
                             'listed_unit_price_paise':dish['price_paise'] if dish and valid_price(dish) else None})
    listed_subtotal = (sum(item['listed_unit_price_paise'] * item['quantity'] for item in listed_items)
                       if all(item['listed_unit_price_paise'] is not None for item in listed_items) else None)
    constraints = snapshot(user, conf, {}, restaurants, require_items=False)['constraints']
    return {
        'cart_version':conf['version'], 'checkout_ready':False, 'review_reason':str(reason),
        'items':listed_items, 'listed_subtotal_paise':listed_subtotal,
        'constraints':constraints, 'total_paise':None, 'subtotal_paise':None,
        'eta_minutes':None, 'source':catalog_label(restaurants),
        'constraint_evidence':{
            'diet':{'status':'unknown','scope':'profile and current order'},
            'allergens':{'status':'unknown','scope':'profile and current order','cross_contact':'unknown'},
            'budget':{'status':'conflict' if 'budget' in str(reason).casefold() else 'unknown','scope':'whole order'},
            'per_item_budget':{'status':'unknown','scope':'each dish'},
            'eta':{'status':'unknown','scope':'whole order'},
            'spice':{'status':'unknown','scope':'current order','source':'listed catalog value'},
            'availability':{'status':'conflict' if 'unavailable' in str(reason).casefold() else 'unknown','scope':'current catalog listing','live_stock':'unknown'},
        },
    }


def update_cart(db_path, uid, restaurants, dish_id, quantity, operation, replace_dish_id, budget_paise, request_allergens, max_eta_minutes, reset_constraints, expected_cart_version=None, per_item_budget_paise=None, clear_per_item_budget=False, request_diet=None, spice_required=False, clear_spice=False, min_spice_level=None, max_spice_level=None, operation_id=None, workflow_id=None, *, bearer_digest=None):
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Rejected('Authorization expired or revoked.')
        journal_hash=None
        if operation_id is not None or workflow_id is not None:
            import re
            if (not isinstance(operation_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id) or
                not isinstance(workflow_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',workflow_id) or
                operation!='add' or type(expected_cart_version) is not int or expected_cart_version<0 or
                replace_dish_id is not None or budget_paise is not None or request_allergens is not None or
                max_eta_minutes is not None or reset_constraints or per_item_budget_paise is not None or
                clear_per_item_budget or request_diet is not None or spice_required or clear_spice or
                min_spice_level is not None or max_spice_level is not None):
                raise Rejected('Operation identity supports only version-bound cart additions.')
            journal_hash=sha256(canonical({'version':1,'workflow_id':workflow_id,'dish_id':dish_id,
                'quantity':quantity,'expected_cart_version':expected_cart_version}).encode()).hexdigest()
            from backend import cart_lifecycle
            pending_row=db.execute('SELECT request_hash,state FROM cart_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
            if pending_row and pending_row[0]!=journal_hash:
                raise Rejected('Operation is not dispatchable.')
            stored=db.execute('SELECT request_hash,result_version FROM cart_operations_v1 WHERE user_id=? AND operation_id=?',
                              (uid,operation_id)).fetchone()
            if stored:
                if stored[0]!=journal_hash:raise Rejected('Operation identity conflicts with an earlier request.')
                user=profile(db,uid);conf=settings(db,uid);items=rows(db,uid);current=catalog(db)
                try: result=snapshot(user,conf,items,current,require_items=False)
                except Rejected as reason:result=cart_for_review(user,conf,items,current,reason)
                return {**result,'operation':{'id':operation_id,'status':'COMMITTED',
                        'result_cart_version':stored[1],'replayed':True}}
            if pending_row and (pending_row[1] not in ('DISPATCH_PENDING','COMMITTED_PENDING_ACK','COMMITTED')
                                or not cart_lifecycle.binding_matches(db,uid,operation_id)):
                raise Rejected('Operation is not dispatchable.')
            if not cart_lifecycle.workflow_binding_matches(db,uid,operation_id,workflow_id):
                raise Rejected('Workflow lease is stale or cancelled.')
            if db.execute('SELECT count(*) FROM cart_operations_v1 WHERE user_id=?',(uid,)).fetchone()[0]>=1000:
                raise Rejected('Cart operation retention limit reached.')
        try:
            contract_recovery.assert_clear(db, uid, allowed_cart_operation=operation_id)
        except contract_recovery.Pending as error:
            raise Rejected(str(error)) from None
        restaurants = catalog(db)
        user = profile(db, uid)
        conf = settings(db, uid)
        items = rows(db, uid)
        if operation == 'fence' and (dish_id or quantity != 1 or replace_dish_id is not None or budget_paise is not None
                or request_allergens is not None or max_eta_minutes is not None or reset_constraints
                or expected_cart_version is not None or per_item_budget_paise is not None or clear_per_item_budget
                or request_diet is not None or spice_required or clear_spice or min_spice_level is not None or max_spice_level is not None):
            raise Rejected('A cart check cannot edit items or restrictions.')
        if expected_cart_version is not None and conf['version'] != expected_cart_version:
            raise Rejected('Cart changed in another session. Review it and try again.')
        original_qty = items.get(dish_id, 0)
        cart_evidence_before = None
        if journal_hash is not None:
            from backend import cart_reconstruction_evidence
            cart_evidence_before = cart_reconstruction_evidence.capture_before(db,uid)
        if reset_constraints:
            if conf['request_allergens'] or conf['max_eta_minutes'] is not None or conf['request_diet'] or conf['spice_required'] or conf['min_spice_level'] is not None or conf['max_spice_level'] is not None:
                raise Rejected('Order restrictions cannot be cleared without review.')
            conf.update(budget_paise=None, request_allergens=[], max_eta_minutes=None, per_item_budget_paise=None)
        if type(spice_required) is not bool or type(clear_spice) is not bool:
            raise Rejected('Invalid spice requirement.')
        if spice_required and clear_spice:
            raise Rejected('Conflicting spice changes.')
        if clear_spice and operation != 'clear_spice':
            raise Rejected('Review spice removal separately.')
        if spice_required:
            conf['spice_required'] = True
        if clear_spice:
            conf['spice_required'] = False
            conf['min_spice_level'] = None
            conf['max_spice_level'] = None
        if min_spice_level is not None or max_spice_level is not None:
            if any(value is not None and (type(value) is not int or not 1 <= value <= 5) for value in (min_spice_level, max_spice_level)):
                raise Rejected('Spice levels must be integers from 1 to 5.')
            if min_spice_level is None and max_spice_level is None:
                raise Rejected('Specify a minimum or maximum spice level.')
            if min_spice_level is not None and max_spice_level is not None and min_spice_level > max_spice_level:
                raise Rejected('Minimum spice level cannot exceed maximum spice level.')
            if operation != 'restrict':
                raise Rejected('A current-order spice requirement must be added as a restriction.')
            conf['min_spice_level'] = max(conf['min_spice_level'] or 1, min_spice_level) if min_spice_level is not None else conf['min_spice_level']
            conf['max_spice_level'] = min(conf['max_spice_level'] or 5, max_spice_level) if max_spice_level is not None else conf['max_spice_level']
            if conf['min_spice_level'] is not None and conf['max_spice_level'] is not None and conf['min_spice_level'] > conf['max_spice_level']:
                raise Rejected('The requested spice range conflicts with the existing order requirement.')
            if min_spice_level is not None:
                conf['spice_required'] = False
        if request_diet is not None:
            levels = {'eggetarian': 1, 'veg': 2, 'jain': 3}
            if request_diet not in levels:
                raise Rejected('Invalid order diet.')
            if conf['request_diet'] and levels[request_diet] < levels[conf['request_diet']]:
                raise Rejected('Order diet cannot be relaxed without review.')
            conf['request_diet'] = request_diet
        if clear_per_item_budget and per_item_budget_paise is not None:
            raise Rejected('Choose a per-dish budget or clear it, not both.')
        if clear_per_item_budget:
            conf['per_item_budget_paise'] = None
        if per_item_budget_paise is not None:
            if type(per_item_budget_paise) is not int or not 0 <= per_item_budget_paise <= 1_000_000_000:
                raise Rejected('Invalid per-dish budget.')
            conf['per_item_budget_paise'] = per_item_budget_paise
        if budget_paise is not None:
            if type(budget_paise) is not int or not 0 <= budget_paise <= 1_000_000_000:
                raise Rejected('Invalid budget.')
            conf['budget_paise'] = budget_paise
        if request_allergens is not None:
            if len(request_allergens) > 50 or any(not a.strip() or len(a) > 120 for a in request_allergens):
                raise Rejected('Invalid request allergens.')
            conf['request_allergens'] = sorted({normalize_allergen(a) for a in request_allergens + conf['request_allergens']})
        if max_eta_minutes is not None:
            if type(max_eta_minutes) is not int or not 0 <= max_eta_minutes <= 1440:
                raise Rejected('Invalid ETA limit.')
            conf['max_eta_minutes'] = min(max_eta_minutes, conf['max_eta_minutes']) if conf['max_eta_minutes'] is not None else max_eta_minutes
        if operation == 'fence':
            pass  # Increment the version without changing items or constraints.
        elif operation == 'clear_spice':
            if not clear_spice or dish_id or request_diet is not None or request_allergens is not None or max_eta_minutes is not None or budget_paise is not None or per_item_budget_paise is not None or clear_per_item_budget or reset_constraints:
                raise Rejected('Remove only the spice requirement in this action.')
        elif operation == 'restrict':
            if reset_constraints or budget_paise is not None or per_item_budget_paise is not None or clear_per_item_budget:
                raise Rejected('Restrictions cannot change budgets or reset constraints.')
            if dish_id or (request_diet is None and request_allergens is None and max_eta_minutes is None and not spice_required and min_spice_level is None and max_spice_level is None):
                raise Rejected('Specify an order restriction without a dish.')
        elif operation == 'constraints':
            if dish_id or (budget_paise is None and per_item_budget_paise is None and not clear_per_item_budget):
                raise Rejected('Specify the budget change without a dish.')
        elif operation == 'add':
            if not 1 <= quantity <= 20:
                raise Rejected('Invalid quantity.')
            items[dish_id] = items.get(dish_id, 0) + quantity
        elif operation == 'set':
            if dish_id not in items or not 0 <= quantity <= 20:
                raise Rejected('Dish is not in the cart or quantity is invalid.')
            if quantity == 0:
                del items[dish_id]
            else:
                items[dish_id] = quantity
        elif operation == 'remove':
            if dish_id not in items:
                raise Rejected('Dish is not in the cart.')
            del items[dish_id]
        elif operation == 'replace':
            if not replace_dish_id or replace_dish_id not in items or dish_id == replace_dish_id or not 1 <= quantity <= 20:
                raise Rejected('Invalid replacement.')
            del items[replace_dish_id]
            items[dish_id] = items.get(dish_id, 0) + quantity
        else:
            raise Rejected('Unknown cart operation.')
        # Validate proposed state before touching the persisted cart.
        conf['version'] += 1
        try:
            result = snapshot(user, conf, items, restaurants, require_items=False)
        except Rejected as reason:
            reduces_only = (operation in ('remove', 'set') and items.get(dish_id, 0) < original_qty
                            and not reset_constraints and budget_paise is None and request_allergens is None
                            and max_eta_minutes is None and per_item_budget_paise is None and not clear_per_item_budget and min_spice_level is None and max_spice_level is None)
            if not reduces_only and operation not in ('restrict', 'fence'):
                raise
            result = cart_for_review(user, conf, items, restaurants, reason)
        db.execute('DELETE FROM cart_items WHERE user_id=?', (uid,))
        db.executemany('INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,?)', [(uid, dish, qty) for dish, qty in items.items()])
        db.execute('UPDATE cart_settings SET version=?,budget_paise=?,request_allergens=?,max_eta_minutes=? WHERE user_id=?', (conf['version'],conf['budget_paise'],canonical(conf['request_allergens']),conf['max_eta_minutes'],uid))
        db.execute('INSERT INTO cart_item_limits(user_id,per_item_budget_paise) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET per_item_budget_paise=excluded.per_item_budget_paise', (uid, conf['per_item_budget_paise']))
        if conf['spice_required']:
            db.execute('INSERT OR IGNORE INTO cart_unverified_spice VALUES(?)', (uid,))
        else:
            db.execute('DELETE FROM cart_unverified_spice WHERE user_id=?', (uid,))
        if conf['min_spice_level'] is None and conf['max_spice_level'] is None:
            db.execute('DELETE FROM cart_spice_levels WHERE user_id=?', (uid,))
        else:
            db.execute('INSERT INTO cart_spice_levels(user_id,min_spice_level,max_spice_level) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET min_spice_level=excluded.min_spice_level,max_spice_level=excluded.max_spice_level', (uid, conf['min_spice_level'], conf['max_spice_level']))
        if conf['request_diet']:
            db.execute('INSERT INTO cart_order_diet VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET request_diet=excluded.request_diet', (uid, conf['request_diet']))
        if journal_hash is not None:
            db.execute('INSERT INTO cart_operations_v1(user_id,operation_id,workflow_id,request_hash,result_version,created_at) VALUES(?,?,?,?,?,?)',
                       (uid,operation_id,workflow_id,journal_hash,conf['version'],int(time.time())))
            db.execute("UPDATE cart_dispatch_v1 SET state='COMMITTED_PENDING_ACK',updated_at=? WHERE user_id=? AND operation_id=?",(int(time.time()),uid,operation_id))
            from backend import cart_outbox
            cart_outbox.enqueue(db,uid,operation_id,conf['version'])
            cart_reconstruction_evidence.capture_committed(db,uid,operation_id,workflow_id,dish_id,quantity,'add',expected_cart_version,journal_hash,cart_evidence_before)
            result={**result,'operation':{'id':operation_id,'status':'COMMITTED',
                    'result_cart_version':conf['version'],'replayed':False}}
        return result

def cart_operation_status(db_path,uid,operation_id,*,bearer_digest=None):
    """Owner-scoped committed evidence; absence never proves noncommitment."""
    import re
    if not isinstance(operation_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id):
        raise Rejected('Invalid operation identity.')
    with closing(connect(db_path)) as db:
        if bearer_digest is not None:
            db.execute('BEGIN')
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Rejected('Authorization expired or revoked.')
        row=db.execute('SELECT result_version FROM cart_operations_v1 WHERE user_id=? AND operation_id=?',
                       (uid,operation_id)).fetchone()
        if not row:return {'status':'UNKNOWN'}
        return {'status':'COMMITTED','operation_id':operation_id,'result_cart_version':row[0]}


def view(db_path, uid, restaurants, *, bearer_digest=None):
    with closing(connect(db_path)) as db, db:
        if bearer_digest is not None:
            db.execute('BEGIN IMMEDIATE')
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Rejected('Authorization expired or revoked.')
        user, conf, items, restaurants = profile(db, uid), settings(db, uid), rows(db, uid), catalog(db)
        try:
            return snapshot(user, conf, items, restaurants, require_items=False)
        except Rejected as reason:
            return cart_for_review(user, conf, items, restaurants, reason)


def assert_meal_allocation_current(db, uid):
    """Checkout must not use a stale accepted scoped meal assignment."""
    from backend import meal_intent
    state = meal_intent.allocation_state(db, uid)
    if state['status'] not in ('NONE', 'CONSISTENT'):
        raise Rejected('The accepted meal allocation needs reconciliation before checkout.')

def preview(db_path, uid, restaurants, now=None, *, bearer_digest=None):
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Rejected('Authorization expired or revoked.')
        try:
            contract_recovery.assert_clear(db, uid)
        except contract_recovery.Pending as error:
            raise Rejected(str(error)) from None
        now = time.time() if now is None else now
        assert_meal_allocation_current(db, uid)
        from backend import catalog_revision
        binding = catalog_revision.current(db)
        if binding is None:
            raise Rejected('Catalog revision evidence is unavailable; fresh review is required.')
        snap = snapshot(profile(db, uid), settings(db, uid), rows(db, uid), catalog(db))
        token = secrets.token_urlsafe(32)
        expiry = now + PREVIEW_TTL_SECONDS
        db.execute('INSERT INTO confirmations(token_hash,user_id,snapshot,expires_at) VALUES(?,?,?,?)', (sha256(token.encode()).hexdigest(),uid,canonical(snap),expiry))
        db.execute('INSERT INTO confirmation_catalog_revisions VALUES(?,?,?)', (sha256(token.encode()).hexdigest(), binding['generation'], binding['revision']))
        recovery_binding=getattr(db,'recovery_binding',None)
        if recovery_binding is not None:
            db.execute('INSERT INTO confirmation_recovery_bindings VALUES(?,?,?,?)', (sha256(token.encode()).hexdigest(),recovery_binding['deployment'],recovery_binding['database'],recovery_binding['epoch']))
        return {'confirmation_id':token, 'expires_at':timestamp(expiry), 'preview':snap, 'high_value_acknowledgement_required':snap['total_paise'] > HIGH_VALUE_PAISE, 'warnings':['Synthetic development data; fees and taxes are not modelled.', 'Menu data cannot rule out cross-contact.', 'A preview does not prove human approval.']}

def place(db_path, uid, restaurants, confirmation_id, acknowledgement=None, now=None, *, workflow_authority=None, bearer_digest=None):
    digest = sha256(confirmation_id.encode()).hexdigest()
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Rejected('Authorization expired or revoked.')
        try:
            contract_recovery.assert_clear(db, uid)
        except contract_recovery.Pending as error:
            raise Rejected(str(error)) from None
        now = time.time() if now is None else now
        record = db.execute('SELECT snapshot,expires_at,consumed FROM confirmations WHERE token_hash=? AND user_id=?', (digest,uid)).fetchone()
        if not record:
            raise Rejected('Confirmation is invalid.')
        saved, expiry, consumed = record
        if consumed:
            order = db.execute('SELECT id FROM orders WHERE confirmation_hash=? AND user_id=?', (digest,uid)).fetchone()
            if not order:
                raise Rejected('Confirmation already used.')
            return {'order_id':order[0], 'retry':True}
        from backend import approval_workflow_fences
        try:workflow_authority=approval_workflow_fences.validate(db,uid,'checkout',digest,workflow_authority)
        except approval_workflow_fences.FenceConflict:raise Rejected('Workflow lease is stale or cancelled.') from None
        if now >= expiry:
            raise Rejected('Confirmation expired.')
        recovery_binding=getattr(db,'recovery_binding',None)
        if recovery_binding is not None:
            saved_recovery=db.execute('SELECT deployment,database_id,epoch FROM confirmation_recovery_bindings WHERE token_hash=?',(digest,)).fetchone()
            if saved_recovery != (recovery_binding['deployment'],recovery_binding['database'],recovery_binding['epoch']):
                raise Rejected('Preview is stale; review the cart again.')
        from backend import catalog_revision
        binding = catalog_revision.current(db)
        saved_binding = db.execute('SELECT generation,revision FROM confirmation_catalog_revisions WHERE token_hash=?', (digest,)).fetchone()
        if binding is None or saved_binding != (binding['generation'], binding['revision']):
            raise Rejected('Preview is stale; review the cart again.')
        assert_meal_allocation_current(db, uid)
        live = snapshot(profile(db, uid), settings(db, uid), rows(db, uid), catalog(db))
        if canonical(live) != saved:
            raise Rejected('Preview is stale; review the cart again.')
        if live['total_paise'] > HIGH_VALUE_PAISE and (type(acknowledgement) is not int or acknowledgement != live['total_paise']):
            raise Rejected('High-value order requires acknowledgement of the exact total in paise.')
        from backend import placement_reconstruction_evidence
        placement_capture=placement_reconstruction_evidence.capture_before(db,uid,digest)
        order_id = secrets.token_urlsafe(18)
        db.execute('INSERT INTO orders(id,user_id,confirmation_hash,snapshot,placed_at) VALUES(?,?,?,?,?)', (order_id,uid,digest,saved,now))
        db.execute('UPDATE confirmations SET consumed=1 WHERE token_hash=? AND user_id=?', (digest,uid))
        from backend import checkout_decision_evidence
        checkout_decision_evidence.record(db,uid,order_id,digest,live,binding,acknowledgement)
        db.execute('DELETE FROM cart_items WHERE user_id=?', (uid,))
        db.execute('UPDATE cart_settings SET version=version+1,budget_paise=NULL,request_allergens=?,max_eta_minutes=NULL WHERE user_id=?', ('[]',uid))
        db.execute('DELETE FROM cart_item_limits WHERE user_id=?', (uid,))
        db.execute('DELETE FROM cart_order_diet WHERE user_id=?', (uid,))
        db.execute('DELETE FROM cart_unverified_spice WHERE user_id=?', (uid,))
        db.execute('DELETE FROM cart_spice_levels WHERE user_id=?', (uid,))
        for table in ('meal_allocations','meal_allocation_fingerprints'):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                db.execute(f'DELETE FROM {table} WHERE user_id=?', (uid,))
        placement_reconstruction_evidence.capture_committed(db,uid,digest,order_id,now,placement_capture)
        return {'order_id':order_id, 'retry':False, 'state':'PLACED', 'snapshot':live, 'simulated':True,
                'decision_evidence':checkout_decision_evidence.inspect(db,uid,order_id)}

def order_status(row, now):
    order_id, stored, placed, cancelled = row
    index = min(max(0, int((now-placed)//STEP_SECONDS)), len(STATES)-1)
    timeline = [{'state':STATES[i], 'at':timestamp(placed + i*STEP_SECONDS)} for i in range(index+1)]
    state = STATES[index]
    if cancelled is not None:
        index = min(max(0, int((cancelled-placed)//STEP_SECONDS)), len(STATES)-1)
        timeline = [{'state':STATES[i], 'at':timestamp(placed + i*STEP_SECONDS)} for i in range(index+1)]
        timeline.append({'state':'CANCELLED', 'at':timestamp(cancelled)})
        state = 'CANCELLED'
    return {'order_id':order_id, 'state':state, 'timeline':timeline, 'snapshot':json.loads(stored), 'simulated':True}


def order_status_in_transaction(db, row, now):
    current = order_status(row, now)
    if current['snapshot'].get('restaurant_partitions'):
        from backend.group_checkout import tracked_status
        return tracked_status(db,row,now)
    return current


def track(db_path, uid, order_id, now=None, cancel=False, *, bearer_digest=None):
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE' if cancel else 'BEGIN')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Rejected('Authorization expired or revoked.')
        now = time.time() if now is None else now
        row = db.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE id=? AND user_id=?', (order_id,uid)).fetchone()
        if not row:
            raise Rejected('Order not found.')
        current = order_status_in_transaction(db, row, now)
        if cancel:
            # An admitted identified cancellation must be reconciled under the
            # same database lock before a separate manual cancellation begins.
            if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_cancellation_operations_v1'").fetchone()
                    and db.execute("SELECT 1 FROM order_cancellation_operations_v1 WHERE user_id=? AND order_id=? AND state IN ('PREPARED','DISPATCH_PENDING')",(uid,order_id)).fetchone()):
                raise Rejected('An earlier cancellation requires recovery.')
            if current['state'] != 'PLACED':
                raise Rejected('Cancellation is available only while the simulated order is PLACED.')
            db.execute('UPDATE orders SET cancelled_at=? WHERE id=? AND user_id=? AND cancelled_at IS NULL', (now,order_id,uid))
            current = order_status_in_transaction(db, (row[0],row[1],row[2],now), now)
        from backend import checkout_decision_evidence, order_lifecycle_outbox
        current['local_event_delivery']=order_lifecycle_outbox.status_in_transaction(db,uid,order_id)['status']
        current['decision_evidence']=checkout_decision_evidence.inspect(db,uid,order_id)
        return current

def find_order_by_confirmation(db_path, uid, confirmation_id, *, bearer_digest=None):
    """Read-only recovery: absence does not establish that placement cannot still commit."""
    digest = sha256(confirmation_id.encode()).hexdigest()
    with closing(connect(db_path)) as db:
        db.execute('BEGIN')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Rejected('Authorization expired or revoked.')
        row = db.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE confirmation_hash=? AND user_id=?', (digest, uid)).fetchone()
        if not row:
            return None
        from backend import checkout_decision_evidence
        current = order_status_in_transaction(db, row, time.time())
        current['decision_evidence'] = checkout_decision_evidence.inspect(db,uid,row[0])
        return current
