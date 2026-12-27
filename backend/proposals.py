"""User-bound, short-lived review proposals against the current catalog."""
from contextlib import closing
from hashlib import sha256
import json
import os
import re
import secrets
import time

from backend import commerce, planning, food_continuation, contract_recovery, allocation_verifier, meal_intent, request_store, request_intelligence
from backend.dev_api import connect
from backend.policy import normalize_allergen
from backend.search import normalized

TTL = 300
PROCESS_ID = secrets.token_urlsafe(24)


def targeted_candidate_limit():
    """Bound interactive search; invalid operator configuration fails closed."""
    raw=os.environ.get('TWIGGY_TARGETED_REPAIR_CANDIDATES','200')
    if not re.fullmatch(r'[0-9]{1,4}',raw) or not 1<=int(raw)<=1000:
        raise commerce.Rejected('Targeted repair candidate limit is invalid.')
    return int(raw)


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS proposal_scopes (
        scope_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
        revision INTEGER NOT NULL, process_id TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS cart_proposals (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id),
        state_hash TEXT NOT NULL,
        proposal TEXT NOT NULL,
        expires_at REAL NOT NULL,
        consumed INTEGER NOT NULL DEFAULT 0
    )""")


def advance_scope(db_path, uid, session_id):
    scope = sha256(session_id.encode()).hexdigest()
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        setup(db)
        db.execute("""INSERT INTO proposal_scopes(scope_hash,user_id,revision,process_id)
                      VALUES(?,?,1,?) ON CONFLICT(scope_hash) DO UPDATE SET
                      revision=revision+1,process_id=excluded.process_id""", (scope, uid, PROCESS_ID))
    return scope


def state_fingerprint(db, user, conf, items, catalog):
    """Conservative binding: any catalog revision requires a fresh review."""
    from backend import catalog_revision
    revision = catalog_revision.current(db)
    if revision is None:
        raise commerce.Rejected('Catalog revision evidence is unavailable; fresh review is required.')
    state={'user':user, 'constraints':conf, 'items':items,
           'catalog':catalog, 'catalog_revision':revision}
    binding=getattr(db,'recovery_binding',None)
    if binding is not None: state['recovery_binding']=binding
    return sha256(commerce.canonical(state).encode()).hexdigest()


def current(db, uid):
    user = commerce.profile(db, uid)
    conf = commerce.settings(db, uid)
    items = commerce.rows(db, uid)
    catalog = commerce.catalog(db)
    fingerprint = state_fingerprint(db, user, conf, items, catalog)
    return user, conf, items, catalog, fingerprint


def repair_impact(before, after, search, *, user=None, conf=None, catalog=None):
    """Create a bounded, evidence-based change record from reviewed snapshots."""
    old = {item['dish_id']:item for item in before['items']}
    new = {item['dish_id']:item for item in after['items']}
    changes = []
    for dish_id in sorted(set(old) | set(new)):
        previous = old.get(dish_id, {}).get('quantity', 0)
        proposed = new.get(dish_id, {}).get('quantity', 0)
        changes.append({'dish_id':dish_id, 'before_quantity':previous, 'after_quantity':proposed,
                        'preserved_quantity':min(previous, proposed)})
    prior_total = before.get('total_paise')
    listed_before = prior_total if type(prior_total) is int else before.get('listed_subtotal_paise')
    next_total = after.get('total_paise')
    prior_eta, next_eta = before.get('eta_minutes'), after.get('eta_minutes')
    individual=[]
    if user is not None and conf is not None and catalog is not None:
        for dish_id,item in sorted(old.items()):
            checked=allocation_verifier.verify(user,conf,catalog,
                [{'quantity':item['quantity'],'requirements':{}}],[dish_id])
            individual.append({'dish_id':dish_id,'quantity':item['quantity'],
                               'status':checked['status'],'reasons':checked['reasons'],
                               'scope':'individual_item_only'})
    return {'cart_version':before.get('cart_version'), 'changes':changes,
            'trigger':before.get('review_reason'),
            'individual_checks':individual,
            'whole_cart_status':'REQUIRES_REVIEW' if before.get('checkout_ready') is False else 'CURRENT',
            'before_listed_subtotal_paise':listed_before,
            'after_food_subtotal_paise':next_total,
            'listed_subtotal_delta_paise':next_total-listed_before if type(listed_before) is int and type(next_total) is int else None,
            'subtotal_delta_paise':next_total-prior_total if type(prior_total) is int and type(next_total) is int else None,
            'eta_delta_minutes':next_eta-prior_eta if type(prior_eta) is int and type(next_eta) is int else None,
            'constraints':after['constraints'], 'search_checked':search['checked'],
            'search_complete':search['search_complete'],
            'minimum_change_proven_in_supplied_candidates':search['minimum_change_proven'],
            'fees_and_taxes':'not modelled', 'approval_required':True}


def clarification_fingerprint(db_path, uid):
    """Capture one consistent user/cart/catalog state for a pending question."""
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        return current(db, uid)[-1]


def scope_revision(db_path, uid, scope):
    with closing(connect(db_path)) as db:
        row = db.execute('SELECT revision FROM proposal_scopes WHERE scope_hash=? AND user_id=? AND process_id=?',
                         (scope, uid, PROCESS_ID)).fetchone()
        if not row:
            raise commerce.Rejected('Conversation expired; request the budget again.')
        return row[0]


def requirement_change_impact(user, before_conf, after_conf, items, catalog):
    """Read-only, independently checked impact of retaining the current cart.

    This does not search for replacements or assert anything about locks.
    """
    ordered=sorted(items.items())
    def check(entries):
        if not entries:
            return {'status':'EMPTY','reasons':[],'subtotal_paise':0}
        return allocation_verifier.verify(user,after_conf,catalog,
            [{'quantity':quantity,'requirements':{}} for _,quantity in entries],
            [dish for dish,_ in entries])
    whole=check(ordered)
    individuals=[{'dish_id':dish,'quantity':quantity,**check([(dish,quantity)])}
                 for dish,quantity in ordered]
    fields=('request_diet','request_allergens','budget_paise','per_item_budget_paise',
            'min_spice_level','max_spice_level','max_eta_minutes','spice_required')
    changed=[{'field':key,'before':before_conf.get(key),'after':after_conf.get(key)}
             for key in fields if before_conf.get(key)!=after_conf.get(key)]
    outcome={'VERIFIED':'COMPATIBLE','INVALID':'RECONCILIATION_REQUIRED',
             'UNKNOWN':'NEEDS_INFORMATION','EMPTY':'EMPTY_CART'}.get(whole['status'],'NEEDS_INFORMATION')
    return {'version':1,'outcome':outcome,'changed_requirements':changed,
            'current_cart_version':before_conf['version'],'proposed_cart_version':after_conf['version'],
            'whole_cart':whole,'individual_items':individuals,
            'lock_status':'NOT_EVALUATED','replacement_search':'NOT_SEARCHED',
            'approval_required':True,'cart_mutated':False}


def ordinary_repair_meal_revision(db, uid):
    """Fence generic cart repair from meal locks and concurrent intent changes."""
    exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_intents'").fetchone()
    row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone() if exists else None
    if not row: return 0
    try:
        state=json.loads(row[1]); slots=state['slots']
        if not isinstance(slots,list) or any(not isinstance(slot,dict) or type(slot.get('locked')) is not bool for slot in slots): raise ValueError()
    except (ValueError,TypeError,KeyError):
        raise commerce.Rejected('Meal state requires review before cart repair.') from None
    if any(slot.get('locked') is True for slot in slots):
        raise commerce.Rejected('A meal selection is locked. Review meal repair instead.')
    return row[0]


def _request_fields(state):
    """Compare all requirement values independently of harmless edit ordering."""
    return sorted((item.field,commerce.canonical(item.value),item.hard) for item in state.requirements)


def narrow_order_constraints(conf, raw, *, user=None):
    """Combine validated user-request restrictions without weakening existing ones."""
    if raw is None:
        return dict(conf)
    intent = food_continuation.FoodContinuation.model_validate(raw)
    result = dict(conf)
    ranks = {None:0, 'nonveg':0, 'eggetarian':1, 'veg':2, 'jain':3}
    if ranks[intent.requested_diet] > ranks[result.get('request_diet')]:
        result['request_diet'] = intent.requested_diet
    result['request_allergens'] = sorted({normalize_allergen(a) for a in result['request_allergens'] + intent.request_allergens})
    if intent.budget_paise is not None:
        if intent.budget_scope == 'unknown':
            raise commerce.Rejected('Clarify the requested budget scope.')
        field = 'budget_paise' if intent.budget_scope == 'food_subtotal' else 'per_item_budget_paise'
        old = result.get(field)
        if field == 'budget_paise' and old is None:
            if not isinstance(user,dict) or type(user.get('budget')) is not int or user['budget']<0:
                raise commerce.Rejected('Account budget is unavailable.')
            old=user['budget']*100
        result[field] = min(old, intent.budget_paise) if old is not None else intent.budget_paise
    if intent.max_eta_minutes is not None:
        old = result['max_eta_minutes']
        result['max_eta_minutes'] = min(old, intent.max_eta_minutes) if old is not None else intent.max_eta_minutes
    if intent.min_spice_level is not None:
        result['min_spice_level'] = max(result.get('min_spice_level') or 1, intent.min_spice_level)
    if intent.max_spice_level is not None:
        result['max_spice_level'] = min(result.get('max_spice_level') or 5, intent.max_spice_level)
    if (result.get('min_spice_level') is not None and result.get('max_spice_level') is not None
            and result['min_spice_level'] > result['max_spice_level']):
        raise commerce.Rejected('The requested spice range conflicts with the current-order spice requirement.')
    result['spice_required'] = bool(result.get('spice_required') or intent.spice_required)
    if intent.min_spice_level is not None:
        result['spice_required'] = False
    return result


def revise_applied_constraints(conf, raw, removed, *, user):
    """Replace only explicit current-order fields. Profile policy stays independent."""
    intent=food_continuation.FoodContinuation.model_validate(raw or {})
    if (intent.food_query or intent.restaurant_query or intent.required_kind or intent.cuisine
            or intent.restaurant_requirement or intent.catalog_context or intent.quantity!=1
            or intent.spice_required or intent.budget_scope=='unknown'):
        raise commerce.Rejected('Resolve unsupported requirements before review.')
    current={normalize_allergen(value) for value in conf['request_allergens']}
    excluded={normalize_allergen(value) for value in intent.request_allergens}
    remove={normalize_allergen(value) for value in removed}
    profile={normalize_allergen(value) for value in user['allergens']}
    if remove & profile:
        raise commerce.Rejected('That allergen is excluded by your profile. This revision only changes the current order.')
    if remove & excluded or not remove<=current:
        raise commerce.Rejected('Specify which current-order exclusion you want to keep or withdraw.')
    result={**conf,'request_allergens':sorted((current | excluded)-remove)}
    if intent.requested_diet is not None:
        result['request_diet']=intent.requested_diet
    if intent.budget_paise is not None:
        field='budget_paise' if intent.budget_scope=='food_subtotal' else 'per_item_budget_paise'
        result[field]=intent.budget_paise
    for field in ('min_spice_level','max_spice_level','max_eta_minutes'):
        value=getattr(intent,field)
        if value is not None:
            result[field]=value
    if intent.min_spice_level is not None:
        result['spice_required']=False
    if (result['min_spice_level'] is not None and result['max_spice_level'] is not None
            and result['min_spice_level']>result['max_spice_level']):
        raise commerce.Rejected('The revised spice range conflicts with the current-order limit.')
    return result


def proposal_constraints(conf,proposal,*,user):
    if proposal.get('applied_revision'):
        return revise_applied_constraints(conf,proposal.get('order_restrictions'),
                                          proposal.get('remove_order_allergens',[]),user=user)
    return narrow_order_constraints(conf,proposal.get('order_restrictions'),user=user)


def create(db_path, uid, kind, slots=None, *, now=None, scope=None, intent=None, budget_change=None, expected_state_hash=None, expected_scope_revision=None, target=None, order_restrictions=None, expected_cart_version=None, min_spice_level=None, max_spice_level=None, meal_revision=None, meal_assignment=None, meal_candidates=None, preserve_meal_slots=frozenset(), recommendation=None, targeted_filters=None, cart_edit=None, compound_operations=None, compound_requirements=None, applied_revision=False, remove_order_allergens=()):
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        try:
            contract_recovery.assert_clear(db, uid)
        except contract_recovery.Pending as error:
            raise commerce.Rejected(str(error)) from None
        setup(db)
        stamp = time.time() if now is None else now
        db.execute('DELETE FROM cart_proposals WHERE user_id=? AND expires_at<=?', (uid, stamp))
        user, conf, items, catalog, fingerprint = current(db, uid)
        if expected_cart_version is not None and expected_cart_version != conf['version']:
            raise commerce.Rejected('Cart changed; find repair choices again.')
        if expected_state_hash is not None and expected_state_hash != fingerprint:
            raise commerce.Rejected('Cart, profile or catalog changed; request the budget again.')
        discovery = None
        if kind == 'alternatives':
            search = intent or {}
            result = planning.single_limit_alternatives(user, conf, catalog, items,
                query=search.get('query', ''), cuisine=search.get('cuisine', ''),
                min_rating=search.get('min_rating'), quantity=search.get('quantity', 1),
                food_query=search.get('food_query') or '', restaurant_query=search.get('restaurant_query') or '')
            names = {(restaurant['id'], dish['id']): (restaurant['name'], dish['name'])
                     for restaurant in catalog for dish in restaurant['dishes']}
            proposals = [
                {'kind': kind, 'limit': option['limit'], 'value': option['proposed'],
                 'candidate': {**option, 'restaurant_name': names[(option['restaurant_id'], option['dish_id'])][0],
                               'name': names[(option['restaurant_id'], option['dish_id'])][1]}}
                for option in result['alternatives']
            ]
        elif kind in {'budgets','budget_reconciliation'}:
            change = budget_change or {}
            if change.get('expected_cart_version') != conf['version']:
                raise commerce.Rejected('Cart changed; review the budget again.')
            whole, per_item = change.get('budget_paise'), change.get('per_item_budget_paise')
            clear = change.get('clear_per_item_budget', False)
            if ((whole is None and per_item is None and not clear) or (clear and per_item is not None)
                    or type(clear) is not bool or any(value is not None and
                       (type(value) is not int or not 0 <= value <= 1_000_000_000) for value in (whole, per_item))):
                raise commerce.Rejected('Invalid budget change.')
            trial = narrow_order_constraints(conf, order_restrictions,user=user)
            if whole is not None: trial['budget_paise'] = whole
            if clear: trial['per_item_budget_paise'] = None
            elif per_item is not None: trial['per_item_budget_paise'] = per_item
            trial['version'] += 1
            try:
                checked = commerce.snapshot(user, trial, items, catalog, require_items=False)
            except commerce.Rejected as error:
                if order_restrictions is None and kind != 'budget_reconciliation':
                    raise
                checked = commerce.cart_for_review(user, trial, items, catalog, error)
            try:
                before = commerce.snapshot(user, conf, items, catalog, require_items=False)
            except commerce.Rejected as error:
                before = commerce.cart_for_review(user, conf, items, catalog, error)
            impact = requirement_change_impact(user,conf,trial,items,catalog) if kind == 'budget_reconciliation' else None
            if (impact is not None and impact['whole_cart']['status'] in {'UNKNOWN','INVALID'}
                    and checked.get('checkout_ready') is not False):
                raise commerce.Rejected('The cart cannot be independently verified under this budget.')
            result = {'status':('RECONCILIATION_REQUIRED' if kind=='budget_reconciliation' and checked.get('checkout_ready') is False else 'FEASIBLE'), 'search_complete':True}
            proposals = [{'kind':kind, 'budget_paise':whole, 'per_item_budget_paise':per_item,
                          'clear_per_item_budget':clear, 'order_restrictions':order_restrictions, 'before':before,
                          'snapshot':checked}]
            if impact is not None: proposals[0]['requirement_impact']=impact
        elif kind in {'clear_diet', 'remove_allergen'}:
            trial = dict(conf)
            if kind == 'clear_diet':
                if not conf['request_diet']:
                    raise commerce.Rejected('No order-only diet is set.')
                trial['request_diet'] = None
                selected = conf['request_diet']
            else:
                if not isinstance(target, str) or not target.strip() or len(target) > 120:
                    raise commerce.Rejected('Choose an order-only allergen to remove.')
                selected = normalize_allergen(target)
                if selected not in conf['request_allergens']:
                    raise commerce.Rejected('That order-only allergen is no longer set.')
                trial['request_allergens'] = [a for a in conf['request_allergens'] if a != selected]
            trial['version'] += 1
            try:
                before = commerce.snapshot(user, conf, items, catalog, require_items=False)
            except commerce.Rejected as error:
                before = commerce.cart_for_review(user, conf, items, catalog, error)
            try:
                after = commerce.snapshot(user, trial, items, catalog, require_items=False)
            except commerce.Rejected as error:
                after = commerce.cart_for_review(user, trial, items, catalog, error)
            result = {'status':'FEASIBLE', 'search_complete':True}
            proposals = [{'kind':kind, 'target':selected, 'before':before, 'snapshot':after}]
        elif kind == 'clear_eta':
            if conf['max_eta_minutes'] is None:
                raise commerce.Rejected('No order ETA limit is set.')
            trial = {**conf, 'max_eta_minutes':None, 'version':conf['version'] + 1}
            try:
                before = commerce.snapshot(user, conf, items, catalog, require_items=False)
            except commerce.Rejected as error:
                before = commerce.cart_for_review(user, conf, items, catalog, error)
            checked = commerce.snapshot(user, trial, items, catalog, require_items=False)
            result = {'status':'FEASIBLE', 'search_complete':True}
            proposals = [{'kind':'clear_eta', 'before':before, 'snapshot':checked}]
        elif kind == 'clear_spice':
            if not conf['spice_required'] and conf.get('min_spice_level') is None and conf.get('max_spice_level') is None:
                raise commerce.Rejected('No current-order spice requirement is set.')
            trial = {**conf, 'spice_required':False, 'min_spice_level':None, 'max_spice_level':None, 'version':conf['version'] + 1}
            try:
                before = commerce.snapshot(user, conf, items, catalog, require_items=False)
            except commerce.Rejected as error:
                before = commerce.cart_for_review(user, conf, items, catalog, error)
            checked = commerce.snapshot(user, trial, items, catalog, require_items=False)
            result = {'status':'FEASIBLE', 'search_complete':True}
            proposals = [{'kind':'clear_spice', 'before':before, 'snapshot':checked}]
        elif kind == 'spice':
            if (min_spice_level is None and max_spice_level is None) or any(
                    value is not None and (type(value) is not int or not 1 <= value <= 5)
                    for value in (min_spice_level, max_spice_level)):
                raise commerce.Rejected('Specify a numeric spice bound from 1 to 5.')
            if min_spice_level is not None and max_spice_level is not None and min_spice_level > max_spice_level:
                raise commerce.Rejected('Minimum spice level cannot exceed maximum.')
            trial = dict(conf)
            trial['min_spice_level'] = max(conf.get('min_spice_level') or 1, min_spice_level) if min_spice_level is not None else conf.get('min_spice_level')
            trial['max_spice_level'] = min(conf.get('max_spice_level') or 5, max_spice_level) if max_spice_level is not None else conf.get('max_spice_level')
            if (trial['min_spice_level'] is not None and trial['max_spice_level'] is not None
                    and trial['min_spice_level'] > trial['max_spice_level']):
                raise commerce.Rejected('The requested range conflicts with the existing current-order spice requirement.')
            trial['spice_required'] = False
            trial['version'] = conf['version'] + 1
            try:
                before = commerce.snapshot(user, conf, items, catalog, require_items=False)
            except commerce.Rejected as error:
                before = commerce.cart_for_review(user, conf, items, catalog, error)
            try:
                checked = commerce.snapshot(user, trial, items, catalog, require_items=False)
            except commerce.Rejected as error:
                checked = commerce.cart_for_review(user, trial, items, catalog, error)
            proposals = [{'kind':'spice', 'min_spice_level':trial['min_spice_level'],
                          'max_spice_level':trial['max_spice_level'], 'before':before, 'snapshot':checked}]
            result = {'status':'FEASIBLE' if checked.get('checkout_ready', True) else 'CONSTRAINT_CONFLICT', 'search_complete':True}
        elif kind in {'meal_allocation','meal_repair'}:
            meal_intent.setup(db)
            row = db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?', (uid,)).fetchone()
            if not row or type(meal_revision) is not int or row[0] != meal_revision:
                raise commerce.Rejected('Meal intent changed; review it again.')
            state = json.loads(row[1]); meal_slots = state.get('slots', [])
            original_assignment = None
            accepted_quantities = {}
            removed_slots = []
            prior_checks = {}
            repair_search = None
            if kind == 'meal_repair':
                reconciliation=meal_intent.allocation_state(db,uid)
                if reconciliation['status'] not in {'CONSISTENT','REQUIRES_REVALIDATION','SUPERSEDED','REQUIRES_RECONCILIATION'} or not (
                        'verification' in reconciliation or 'slot_changes' in reconciliation):
                    raise commerce.Rejected('Reconcile the current cart and accepted meals before repair.')
                original_assignment=reconciliation['assignment']
                accepted_quantities=reconciliation['accepted_quantities']
                prior_checks={entry['slot_id']:entry['verification'] for entry in reconciliation.get('slot_verification',[])}
                if not meal_slots:
                    raise commerce.Rejected('Add a meal or exit meal planning to review the cart.')
                removed_slots=reconciliation.get('slot_changes',{}).get('removed',[])
                slot_ids={s['id'] for s in meal_slots}
                if not preserve_meal_slots.issubset(slot_ids.intersection(original_assignment)):
                    raise commerce.Rejected('The selected meals changed. Request repair again.')
                original_choice=[original_assignment.get(s['id']) for s in meal_slots]
                if any(s['locked'] and s['id'] in original_assignment and
                       s['dish_id'] != original_assignment[s['id']] for s in meal_slots):
                    raise commerce.Rejected('Locked meal differs from the accepted allocation.')
                repair_slots=[{**s,'locked':True,'dish_id':original_assignment[s['id']]}
                              if s['id'] in preserve_meal_slots else s for s in meal_slots]
                indexed={d['id']:(r,d) for r in catalog for d in r['dishes']}
                unavailable_locked=[s['id'] for s in repair_slots if s['locked'] and
                    (s['dish_id'] not in indexed or indexed[s['dish_id']][0].get('open') is not True
                     or indexed[s['dish_id']][1].get('available') is not True)]
                if unavailable_locked:
                    return {'status':'NEEDS_USER_DECISION','reason':'locked_selection_unavailable',
                            'search_complete':False,'checked':0,'proposals':[], 'locked_slot_ids':unavailable_locked}
                local_conf={**conf,'budget_paise':1_000_000_000}
                locked_checks=[(s['id'],allocation_verifier.verify(user,local_conf,catalog,[s],[s['dish_id']]))
                               for s in repair_slots if s['locked']]
                locked_conflicts=[sid for sid,verdict in locked_checks if verdict['status']=='INVALID']
                locked_unknown=[sid for sid,verdict in locked_checks if verdict['status']=='UNKNOWN']
                if locked_conflicts:
                    return {'status':'NEEDS_USER_DECISION','reason':'locked_selection_conflict',
                            'search_complete':False,'checked':0,'proposals':[],'locked_slot_ids':locked_conflicts}
                if locked_unknown:
                    return {'status':'UNKNOWN','reason':'locked_selection_missing_information',
                            'search_complete':False,'checked':0,'proposals':[],'locked_slot_ids':locked_unknown,
                            'missing_evidence':True}
                if meal_candidates is None:
                    from backend import proactive_repair
                    candidate_lists, discovery = proactive_repair.discover_meal_candidates(
                        user,conf,catalog,repair_slots,original_choice,max_checks=targeted_candidate_limit())
                    discovery['slot_candidates']=dict(zip((s['id'] for s in meal_slots),candidate_lists))
                else:
                    if not isinstance(meal_candidates,dict) or set(meal_candidates)!=slot_ids:
                        raise commerce.Rejected('Supply candidates for every meal slot.')
                    candidate_lists=[]
                    for slot,original in zip(repair_slots,original_choice):
                        choices=meal_candidates[slot['id']]
                        if not isinstance(choices,list) or not 1<=len(choices)<=20 or any(not isinstance(x,str) or not x or len(x)>120 for x in choices):
                            raise commerce.Rejected('Invalid meal candidates.')
                        candidate_lists.append([slot['dish_id']] if slot['locked'] else
                                               list(dict.fromkeys(([original] if original else [])+choices)))
                if not all(candidate_lists):
                    incomplete=discovery and (discovery['truncated'] or discovery['missing_evidence'])
                    return {'status':'UNKNOWN' if incomplete else 'INFEASIBLE',
                            'search_complete':not incomplete,'checked':0,'proposals':[],'discovery':discovery}
                repair_search=planning.plan_basket(user,conf,catalog,candidate_lists,original=items,
                    quantities=[s['quantity'] for s in meal_slots],original_assignment=original_choice,
                    original_quantities=[accepted_quantities.get(s['id'],s['quantity']) for s in meal_slots],
                    return_alternatives=True,return_pareto=True,
                    slot_validator=lambda choice: allocation_verifier.verify(user,conf,catalog,repair_slots,choice),hybrid=True)
                if repair_search['status']!='FEASIBLE':
                    diagnosis=None
                    discovery_incomplete=discovery and (discovery['truncated'] or discovery['missing_evidence'])
                    if repair_search['status']=='INFEASIBLE' and repair_search['search_complete'] and not discovery_incomplete:
                        from backend.conflict_diagnosis import diagnose_slot_budgets
                        diagnosis=diagnose_slot_budgets(user,conf,catalog,repair_slots,candidate_lists)
                    return {'status':'UNKNOWN' if discovery_incomplete else repair_search['status'],
                            'search_complete':repair_search['search_complete'],'checked':repair_search['checked'],
                            'proposals':[], 'conflicts':repair_search.get('conflicts',{}),
                            'pareto':repair_search.get('pareto'),'diagnosis':diagnosis, 'discovery':discovery,
                            'missing_evidence':repair_search['missing_evidence'] or bool(discovery and discovery['missing_evidence'])}
                meal_assignment=dict(zip((s['id'] for s in meal_slots),repair_search['slot_assignments']))
            if (not isinstance(meal_assignment, dict) or len(meal_slots) == 0
                    or set(meal_assignment) != {s['id'] for s in meal_slots}
                    or any(not isinstance(v,str) or not v or len(v)>120 for v in meal_assignment.values())):
                raise commerce.Rejected('Provide one dish for every meal slot.')
            # An ambiguous listing cannot supply a previous price or ingredient
            # comparison, even when one of its records looks usable.
            unique=planning._catalog_index(catalog)
            ambiguous_items=set(items)-unique.keys()
            if ambiguous_items:
                review_catalog=[{**venue,'dishes':[dish for dish in venue['dishes'] if dish['id'] in unique]}
                                for venue in catalog]
                before=commerce.cart_for_review(user,conf,items,review_catalog,'Previous catalog listing is missing or ambiguous.')
            else:
                try: before = commerce.snapshot(user, conf, items, catalog, require_items=False)
                except commerce.Rejected as error: before = commerce.cart_for_review(user, conf, items, catalog, error)
            result = repair_search or {'status':'FEASIBLE','search_complete':False,'checked':1}
            options=(repair_search.get('alternatives') if repair_search else None) or [
                {'slot_assignments':[meal_assignment[s['id']] for s in meal_slots],'objectives':[]}]
            if repair_search:
                options=[dict(option) for option in options]
                for candidate in repair_search['pareto']['alternatives']:
                    present=next((item for item in options if item['slot_assignments']==candidate['slot_assignments']),None)
                    if present: present['objectives']=present.get('objectives',[])+['nondominated_in_checked_space']
                    else: options.append({**candidate,'objectives':['nondominated_in_checked_space']})
            proposals=[]
            for option in options:
                assignment=option['slot_assignments']
                option_assignment=dict(zip((s['id'] for s in meal_slots),assignment))
                verified=allocation_verifier.verify(user,conf,catalog,meal_slots,assignment)
                if verified['status']!='VERIFIED':
                    raise commerce.Rejected('The complete meal allocation could not be verified.')
                proposed_items={}
                for slot,dish in zip(meal_slots,assignment):
                    proposed_items[dish]=proposed_items.get(dish,0)+slot['quantity']
                checked=commerce.snapshot(user,conf,proposed_items,catalog)
                if checked['total_paise']!=verified['subtotal_paise']:
                    raise commerce.Rejected('Meal allocation total could not be verified.')
                old_eta,new_eta=before.get('eta_minutes'),checked.get('eta_minutes')
                proposals.append({'kind':kind,'items':proposed_items,'before':before,'snapshot':checked,
                    'meal_revision':meal_revision,'meal_state':state,'meal_assignment':option_assignment,
                    'original_assignment':original_assignment,'verification':verified,
                    'search_complete':result['search_complete'],'objectives':option.get('objectives',[]),
                    'solver_contract':result.get('solver_contract'),
                    'pareto_status':repair_search['pareto']['status'] if repair_search else None,
                    'candidate_generation_complete':False if repair_search else None,
                    'pareto_returned_truncated':repair_search['pareto']['returned_truncated'] if repair_search else None,
                    'preserved_quantities':option.get('preserved_quantities'),
                    'preserved_assignments':option.get('preserved_assignments'),
                    'preserved_assigned_quantities':option.get('preserved_assigned_quantities'),
                    'changed_assignments':option['changed_assignments']+len(removed_slots) if 'changed_assignments' in option else None,
                    'eta_change_minutes':new_eta-old_eta if type(old_eta) is int and type(new_eta) is int else None,
                    'slot_impact':[{'slot_id':s['id'],'before':original_assignment.get(s['id']) if original_assignment else None,
                                    'after':option_assignment[s['id']], 'quantity':s['quantity'],
                                    'before_quantity':accepted_quantities.get(s['id'],0) if repair_search else None,
                                    'quantity_delta':s['quantity']-accepted_quantities.get(s['id'],0) if repair_search else None,
                                    'before_check':prior_checks.get(s['id']),
                                    'locked':s['locked'],'requirements':s.get('requirements')} for s in meal_slots]
                                   +[{'slot_id':sid,'before':original_assignment[sid],'after':None,
                                      'quantity':0,'before_quantity':accepted_quantities[sid],
                                      'quantity_delta':-accepted_quantities[sid],'locked':False} for sid in removed_slots],
                    'impact':repair_impact(before,checked,{**result,'minimum_change_proven':
                        result['minimum_change_proven'] and assignment==result['slot_assignments']}) if repair_search else None,
                    'trigger_reason':before.get('review_reason'),'checked':result['checked'],'approval_required':True})
        elif kind == 'conversational_requirements':
            req=food_continuation.FoodContinuation.model_validate(order_restrictions)
            if (req.food_query or req.restaurant_query or req.required_kind or req.cuisine or req.restaurant_requirement
                or req.catalog_context or req.quantity!=1 or req.spice_required or req.budget_scope=='unknown'):
                raise commerce.Rejected('Resolve unsupported requirements before review.')
            revisions={'applied_revision':True,'remove_order_allergens':list(remove_order_allergens)} if applied_revision else {}
            trial=proposal_constraints(conf,{'order_restrictions':req.model_dump(),**revisions},user=user)
            if applied_revision and trial==conf:raise commerce.Rejected('The revised requirements already match this order.')
            trial['version']+=1
            try:before=commerce.snapshot(user,conf,items,catalog,require_items=False)
            except commerce.Rejected as error:before=commerce.cart_for_review(user,conf,items,catalog,error)
            try:after=commerce.snapshot(user,trial,items,catalog,require_items=False)
            except commerce.Rejected as error:after=commerce.cart_for_review(user,trial,items,catalog,error)
            impact=requirement_change_impact(user,conf,trial,items,catalog)
            result={'status':'FEASIBLE' if after.get('checkout_ready') is not False else 'RECONCILIATION_REQUIRED','search_complete':True}
            proposals=[{'kind':kind,'before':before,'snapshot':after,'order_restrictions':req.model_dump(),
                        'requirement_impact':impact,'approval_required':True,**revisions}]
        elif kind == 'request_requirements':
            if not isinstance(recommendation,dict): raise commerce.Rejected('Request unavailable.')
            draft=request_store._load(db,uid,recommendation['request_id'],stamp)
            if draft['revision'] != recommendation['request_revision']:
                raise commerce.Rejected('Request changed; review it again.')
            state=request_intelligence.RequestState.model_validate(draft['state'])
            req=food_continuation.FoodContinuation.model_validate(recommendation['requirements'])
            expected=request_intelligence.from_food_continuation(req,1)
            if (state.unresolved or request_intelligence.compose(user,conf,state)['status'] != 'READY'
                    or _request_fields(state) != _request_fields(expected)
                    or req.catalog_context or req.spice_required):
                raise commerce.Rejected('Resolve the request before reviewing restrictions.')
            trial=narrow_order_constraints(conf,req.model_dump(),user=user); trial['version']+=1
            try: before=commerce.snapshot(user,conf,items,catalog,require_items=False)
            except commerce.Rejected as error: before=commerce.cart_for_review(user,conf,items,catalog,error)
            try: after=commerce.snapshot(user,trial,items,catalog,require_items=False)
            except commerce.Rejected as error: after=commerce.cart_for_review(user,trial,items,catalog,error)
            impact=requirement_change_impact(user,conf,trial,items,catalog)
            result={'status':'FEASIBLE','search_complete':False,'checked':1}
            proposals=[{'kind':kind,'before':before,'snapshot':after,'order_restrictions':req.model_dump(),
                        'request_id':draft['request_id'],'request_revision':draft['revision'],
                        'requirement_impact':impact,'approval_required':True}]
        elif kind == 'recommendation_selection':
            if not isinstance(recommendation,dict): raise commerce.Rejected('Recommendation unavailable.')
            draft=request_store._load(db,uid,recommendation['request_id'],stamp)
            if draft['revision'] != recommendation['request_revision']:
                raise commerce.Rejected('Request changed; search again.')
            state=request_intelligence.RequestState.model_validate(draft['state'])
            composed=request_intelligence.compose(user,conf,state)
            req=food_continuation.FoodContinuation.model_validate(recommendation['requirements'])
            candidate=recommendation['candidate_id']; quantity=recommendation['quantity']
            expected=request_intelligence.from_food_continuation(req,1)
            actual_fields=_request_fields(state)
            expected_fields=_request_fields(expected)
            if (composed['status'] != 'READY' or composed['quantity'] != quantity or req.quantity != quantity
                    or actual_fields != expected_fields or req.catalog_context or req.spice_required
                    or narrow_order_constraints(conf,req.model_dump(),user=user) != conf):
                raise commerce.Rejected('Request restrictions need review before selecting.')
            existing_meal=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_intents'").fetchone()
            meal=db.execute('SELECT revision FROM meal_intents WHERE user_id=?',(uid,)).fetchone() if existing_meal else None
            if (meal[0] if meal else 0) != recommendation['intent_revision']:
                raise commerce.Rejected('Meal intent changed; search again.')
            check=allocation_verifier.verify(user,conf,catalog,[{'quantity':quantity,'requirements':{
                'diet':req.requested_diet,'allergens':req.request_allergens,
                'min_spice_level':req.min_spice_level,'max_spice_level':req.max_spice_level}}],[candidate])
            if check['status'] != 'VERIFIED': raise commerce.Rejected('Recommendation cannot be verified.')
            proposed_items=dict(items); proposed_items[candidate]=proposed_items.get(candidate,0)+quantity
            checked=commerce.snapshot(user,conf,proposed_items,catalog)
            before=commerce.snapshot(user,conf,items,catalog,require_items=False)
            result={'status':'FEASIBLE','search_complete':False,'checked':1}
            proposals=[{'kind':kind,'items':proposed_items,'before':before,'snapshot':checked,
                        'request_id':draft['request_id'],'request_revision':draft['revision'],
                        'intent_revision':recommendation['intent_revision'], 'approval_required':True}]
        elif kind == 'compound_cart':
            from backend.compound_cart import Intent
            parsed=Intent.model_validate({'operations':compound_operations,'requirements':compound_requirements})
            meal_revision_guard=ordinary_repair_meal_revision(db,uid)
            if recommendation is not None:
                draft=request_store._load(db,uid,recommendation['request_id'],stamp)
                if (draft['revision'] != recommendation['request_revision']
                        or meal_revision_guard != recommendation['intent_revision']):
                    raise commerce.Rejected('The referenced request changed; search again.')
            requirements=parsed.requirements.model_dump() if parsed.requirements else None
            revisions={'applied_revision':True,'remove_order_allergens':list(remove_order_allergens)} if applied_revision else {}
            trial=proposal_constraints(conf,{'order_restrictions':requirements,**revisions},user=user)
            indexed={};counts={}
            for restaurant in catalog:
                for dish in restaurant['dishes']:
                    counts[dish['id']]=counts.get(dish['id'],0)+1
                    indexed.setdefault(normalized(dish['name'].strip()),[]).append((dish['id'],restaurant.get('city')))
            proposed=dict(items)
            def resolve(name, *, current_only, bound_id=None):
                # Existing items may need removal after a location change.
                # New choices, however, must be resolved in the customer's
                # actual city; a same-named dish elsewhere is not a local
                # ambiguity and must not prevent a valid reviewed edit.
                choices=[did for did,city in indexed.get(normalized(name.strip()),[])
                         if counts[did]==1 and (bound_id is None or bound_id==did) and (did in proposed if current_only else
                             isinstance(city,str) and normalized(city)==normalized(user['city']))]
                if len(choices)!=1: raise commerce.Rejected('A named dish is missing or ambiguous. Please specify the exact item.')
                return choices[0]
            protected={}
            for op in parsed.operations:
                if op.negated:
                    matches=indexed.get(normalized(op.target.strip()),[])
                    in_cart=any(dish in items and (op.target_id is None or op.target_id==dish)
                                for dish,_ in matches)
                    did=resolve(op.target,current_only=in_cart,bound_id=op.target_id)
                    protected[did]=items.get(did,0)
            for op in parsed.operations:
                if op.negated:
                    continue
                old=resolve(op.target,current_only=op.operation!='add',bound_id=op.target_id)
                if old in protected:
                    raise commerce.Rejected('The request both changes and protects the same item. Which action should I keep?')
                if op.operation=='remove': del proposed[old]
                elif op.operation=='set': proposed[old]=op.quantity
                elif op.operation=='add': proposed[old]=proposed.get(old,0)+op.quantity
                elif op.operation in ('increase', 'decrease'):
                    quantity = proposed[old] + (op.quantity if op.operation == 'increase' else -op.quantity)
                    if quantity < 0:
                        raise commerce.Rejected('The requested reduction exceeds the current quantity.')
                    if quantity:
                        proposed[old] = quantity
                    else:
                        del proposed[old]
                else:
                    new=resolve(op.replacement,current_only=False,bound_id=op.replacement_id)
                    if new in protected:
                        raise commerce.Rejected('The replacement would change a dish you asked to leave alone.')
                    if new==old: raise commerce.Rejected('Choose a different replacement.')
                    proposed[new]=proposed.get(new,0)+proposed.pop(old)
                if any(type(q) is not int or not 1<=q<=20 for q in proposed.values()) or sum(proposed.values())>20:
                    raise commerce.Rejected('The requested quantities exceed the cart limit.')
            if proposed==items and trial==conf: raise commerce.Rejected('The requested changes do not alter the cart.')
            try: before=commerce.snapshot(user,conf,items,catalog,require_items=False)
            except commerce.Rejected as error: before=commerce.cart_for_review(user,conf,items,catalog,error)
            after=commerce.snapshot(user,trial,proposed,catalog,require_items=False)
            ordered=sorted(proposed.items())
            verification=(allocation_verifier.verify(user,trial,catalog,[{'quantity':q,'requirements':{}} for _,q in ordered], [d for d,_ in ordered])
                          if ordered else {'status':'VERIFIED','subtotal_paise':0})
            if verification['status']!='VERIFIED' or verification['subtotal_paise']!=after['total_paise']:
                raise commerce.Rejected('The complete proposed cart could not be independently verified.')
            result={'status':'FEASIBLE','search_complete':True}
            proposals=[{'kind':kind,'items':proposed,'before':before,'snapshot':after,
                        'verification':verification,'ordinary_meal_revision':meal_revision_guard,'order_restrictions':requirements,**revisions}]
            if protected:
                proposals[0]['protected_items']=protected
            if recommendation is not None:
                proposals[0]['recommendation_dependency'] = recommendation
        elif kind == 'cart_edit':
            if (not isinstance(cart_edit,dict) or set(cart_edit)!={'operation','quantity'}
                    or target not in items or cart_edit['operation'] not in ('set','remove')):
                raise commerce.Rejected('Choose a current item and a valid change.')
            old_quantity=items[target]; operation=cart_edit['operation']; quantity=cart_edit['quantity']
            if operation=='remove':
                if quantity is not None:raise commerce.Rejected('Removal does not take a quantity.')
                proposed=dict(items); del proposed[target]; new_quantity=0
            else:
                if type(quantity) is not int or not 1<=quantity<=20 or quantity==old_quantity:
                    raise commerce.Rejected('Choose a different quantity from 1 to 20.')
                proposed={**items,target:quantity};new_quantity=quantity
            try:before=commerce.snapshot(user,conf,items,catalog,require_items=False)
            except commerce.Rejected as error:before=commerce.cart_for_review(user,conf,items,catalog,error)
            try:after=commerce.snapshot(user,conf,proposed,catalog,require_items=False)
            except commerce.Rejected as error:
                if new_quantity>old_quantity:raise
                after=commerce.cart_for_review(user,conf,proposed,catalog,error)
            result={'status':'FEASIBLE' if after.get('checkout_ready') is not False else 'RECONCILIATION_REQUIRED','search_complete':True}
            proposals=[{'kind':'cart_edit','items':proposed,'before':before,'snapshot':after,
                        'cart_change':{'dish_id':target,'operation':operation,'before_quantity':old_quantity,'after_quantity':new_quantity}}]
        elif kind == 'targeted_repair':
            # Preserve every unaffected cart entry. The selected item is
            # replaced as a whole quantity; candidate facts and the complete
            # resulting basket are independently verified before review.
            meal_revision_guard=ordinary_repair_meal_revision(db,uid)
            if not isinstance(target,str) or target not in items:
                raise commerce.Rejected('Choose a current cart item to replace.')
            filters=targeted_filters or {}
            if (not isinstance(filters,dict) or set(filters)-{'lower_price','lower_spice','cuisine'}
                or any(type(filters.get(k,False)) is not bool for k in ('lower_price','lower_spice'))
                or not isinstance(filters.get('cuisine',''),str) or len(filters.get('cuisine',''))>120):
                raise commerce.Rejected('Invalid replacement preferences.')
            from collections import Counter
            occurrences=Counter(d['id'] for r in catalog for d in r['dishes'])
            indexed={d['id']:(r,d) for r in catalog for d in r['dishes'] if occurrences[d['id']]==1}
            if target not in indexed:raise commerce.Rejected('Current item is unavailable for comparison.')
            old=indexed[target][1]; old_price=old.get('price_paise');old_spice=old.get('spice_level')
            missing=(filters.get('lower_price') and (type(old_price) is not int or old_price<0)) or (filters.get('lower_spice') and (type(old_spice) is not int or not 1<=old_spice<=5))
            eligible=sorted(((r,d) for r in catalog if r.get('open') is True and isinstance(r.get('city'),str) and normalized(r['city'])==normalized(user['city'])
                for d in r['dishes'] if d.get('available') is True and d['id']!=target and occurrences[d['id']]==1),key=lambda pair:pair[1]['id'])
            candidates=eligible[:targeted_candidate_limit()];checked_count=0; choices=[]
            unknown=bool(missing) or any(count>1 for count in occurrences.values()) or any(
                isinstance(r.get('city'),str) and normalized(r['city'])==normalized(user['city']) and (r.get('open') is None or any(d.get('available') is None for d in r['dishes'])) for r in catalog)
            try:before=commerce.snapshot(user,conf,items,catalog,require_items=False)
            except commerce.Rejected as error:before=commerce.cart_for_review(user,conf,items,catalog,error)
            if not missing:
                for restaurant,dish in candidates:
                    if filters.get('cuisine'):
                        if not isinstance(restaurant.get('cuisine'),str):unknown=True;continue
                        if normalized(restaurant['cuisine'])!=normalized(filters['cuisine'].strip()):continue
                    price=dish.get('price_paise');spice=dish.get('spice_level')
                    if filters.get('lower_price'):
                        if type(price) is not int or price<0:unknown=True;continue
                        if price>=old_price:continue
                    if filters.get('lower_spice'):
                        if type(spice) is not int or not 1<=spice<=5:unknown=True;continue
                        if spice>=old_spice:continue
                    proposed=dict(items);quantity=proposed.pop(target);proposed[dish['id']]=proposed.get(dish['id'],0)+quantity
                    ordered=sorted(proposed.items());checked_count+=1
                    verification=allocation_verifier.verify(user,conf,catalog,
                        [{'quantity':qty,'requirements':{}} for _,qty in ordered],[key for key,_ in ordered])
                    if verification['status']=='UNKNOWN':unknown=True;continue
                    if verification['status']!='VERIFIED':continue
                    try:snapshot=commerce.snapshot(user,conf,proposed,catalog)
                    except commerce.Rejected:continue
                    if snapshot['total_paise']!=verification['subtotal_paise']:unknown=True;continue
                    choices.append((snapshot['total_paise'],dish['id'],proposed,snapshot,verification))
            choices.sort(key=lambda choice:(choice[0],choice[1]))
            complete=len(eligible)<=len(candidates) and len(choices)<=5
            result={'status':'FEASIBLE' if choices else 'UNKNOWN' if unknown or not complete else 'INFEASIBLE',
                    'checked':checked_count,'search_complete':complete,'missing_evidence':unknown}
            search={'checked':checked_count,'search_complete':complete,'minimum_change_proven':False}
            proposals=[{'kind':'repair','items':proposed,'before':before,'snapshot':snapshot,
                        'search_complete':complete,'minimum_change_proven':False,'repair_evidence':None,
                        'verification':verification,'ordinary_meal_revision':meal_revision_guard,
                        'targeted_replacement':{'target_dish_id':target,'candidate_dish_id':candidate,'preferences':filters},
                        'impact':repair_impact(before,snapshot,search,user=user,conf=conf,catalog=catalog)}
                       for _,candidate,proposed,snapshot,verification in choices[:5]]
        elif kind in {'basket', 'repair'}:
            ordinary_meal_revision=ordinary_repair_meal_revision(db,uid) if kind=='repair' else None
            result = planning.plan_basket(user, conf, catalog, slots, original=items if kind == 'repair' else None)
            proposals = []
            if result['status'] == 'FEASIBLE':
                proposed_items = {item['dish_id']: item['quantity'] for item in result['snapshot']['items']}
                verification = None
                if kind == 'repair':
                    ordered=sorted(proposed_items.items())
                    verification=allocation_verifier.verify(user,conf,catalog,
                        [{'quantity':quantity,'requirements':{}} for _,quantity in ordered],
                        [dish_id for dish_id,_ in ordered])
                    if verification['status'] != 'VERIFIED' or verification['subtotal_paise'] != result['snapshot']['total_paise']:
                        return {'status':'UNKNOWN','search_complete':result['search_complete'],
                                'checked':result['checked'],'proposals':[],
                                'missing_evidence':True,'conflicts':{'independent_verification':1}}
                try:
                    before = commerce.snapshot(user, conf, items, catalog, require_items=False)
                except commerce.Rejected as error:
                    before = commerce.cart_for_review(user, conf, items, catalog, error)
                proposals.append({'kind': kind, 'items': proposed_items, 'before': before,
                                  'snapshot': result['snapshot'],
                                  'search_complete': result['search_complete'],
                                  'minimum_change_proven': result['minimum_change_proven'],
                                  'repair_evidence':result['repair_evidence'],
                                  'verification':verification,
                                  'impact':repair_impact(before, result['snapshot'], result,user=user,conf=conf,catalog=catalog) if kind == 'repair' else None})
                if kind=='repair': proposals[-1]['ordinary_meal_revision']=ordinary_meal_revision
        else:
            raise ValueError('Unsupported proposal type.')
        output = []
        if scope is not None:
            record = db.execute('SELECT revision,process_id FROM proposal_scopes WHERE scope_hash=? AND user_id=?',
                                (scope, uid)).fetchone()
            if not record or record[1] != PROCESS_ID:
                raise ValueError('The conversation expired. Start a new review.')
            if expected_scope_revision is not None and record[0] != expected_scope_revision:
                raise commerce.Rejected('Conversation changed; request the budget again.')
        for proposal in proposals:
            if scope is not None:
                proposal['scope'] = scope
                proposal['revision'] = record[0]
                proposal['process_id'] = PROCESS_ID
                if kind == 'alternatives' or (kind == 'budgets' and intent is not None):
                    proposal['intent'] = intent
            token = secrets.token_urlsafe(32)
            db.execute('INSERT INTO cart_proposals VALUES(?,?,?,?,?,0)',
                       (sha256(token.encode()).hexdigest(), uid, fingerprint,
                        commerce.canonical(proposal), stamp + TTL))
            output.append({'proposal_id': token, 'expires_at': commerce.timestamp(stamp + TTL),
                           'review': proposal})
        return {'status': result['status'], 'search_complete': result['search_complete'],
                'checked': result.get('checked'), 'proposals': output,
                'conflicts':result.get('conflicts', {}),
                'missing_evidence':result.get('missing_evidence', False),
                'candidate_combinations':result.get('candidate_combinations'),
                **({'discovery':discovery} if discovery is not None else {})}


def apply(db_path, uid, token, *, now=None, workflow_authority=None, bearer_digest=None):
    digest = sha256(token.encode()).hexdigest()
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise commerce.Rejected('Authorization expired or revoked.')
        from backend import approval_workflow_fences
        try:workflow_authority=approval_workflow_fences.validate(db,uid,'proposal',digest,workflow_authority)
        except approval_workflow_fences.FenceConflict:raise commerce.Rejected('Workflow lease is stale or cancelled.') from None
        try:
            contract_recovery.assert_clear(db, uid, allowed_hash=digest)
        except contract_recovery.Pending as error:
            raise commerce.Rejected(str(error)) from None
        setup(db)
        record = db.execute('SELECT state_hash,proposal,expires_at,consumed FROM cart_proposals '
                            'WHERE token_hash=? AND user_id=?', (digest, uid)).fetchone()
        if not record or record[3]:
            raise commerce.Rejected('Proposal is invalid or already used.')
        if (time.time() if now is None else now) >= record[2]:
            raise commerce.Rejected('Proposal expired; request a new review.')
        user, conf, items, catalog, fingerprint = current(db, uid)
        if fingerprint != record[0]:
            raise commerce.Rejected('Cart, profile or catalog changed; request a new review.')
        proposal = json.loads(record[1])
        dependency = proposal.get('recommendation_dependency')
        if proposal['kind']=='compound_cart' and dependency:
            draft=request_store._load(db,uid,dependency['request_id'],time.time() if now is None else now)
            if draft['revision'] != dependency['request_revision']:
                raise commerce.Rejected('The referenced request changed; search again.')
        if proposal['kind'] in {'recommendation_selection','request_requirements'}:
            draft=request_store._load(db,uid,proposal['request_id'],time.time() if now is None else now)
            if draft['revision'] != proposal['request_revision']:
                raise commerce.Rejected('Request changed; search again.')
            if proposal['kind'] == 'recommendation_selection':
                exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_intents'").fetchone()
                meal=db.execute('SELECT revision FROM meal_intents WHERE user_id=?',(uid,)).fetchone() if exists else None
                if (meal[0] if meal else 0) != proposal['intent_revision']:
                    raise commerce.Rejected('Meal intent changed; search again.')
        if proposal['kind']=='budget_reconciliation':
            trial=narrow_order_constraints(conf,proposal.get('order_restrictions'),user=user)
            if proposal['budget_paise'] is not None: trial['budget_paise']=proposal['budget_paise']
            if proposal['clear_per_item_budget']: trial['per_item_budget_paise']=None
            elif proposal['per_item_budget_paise'] is not None: trial['per_item_budget_paise']=proposal['per_item_budget_paise']
            trial['version']+=1
            if requirement_change_impact(user,conf,trial,items,catalog)!=proposal.get('requirement_impact'):
                raise commerce.Rejected('Budget impact changed; request a new review.')
        if proposal['kind'] in {'request_requirements','conversational_requirements'}:
            trial=proposal_constraints(conf,proposal,user=user)
            trial['version']+=1
            if requirement_change_impact(user,conf,trial,items,catalog)!=proposal.get('requirement_impact'):
                raise commerce.Rejected('Requirement impact changed; request a new review.')
        if 'scope' in proposal:
            scope = db.execute('SELECT revision,process_id FROM proposal_scopes WHERE scope_hash=? AND user_id=?',
                               (proposal['scope'], uid)).fetchone()
            if not scope or scope[0] != proposal['revision'] or scope[1] != PROCESS_ID or proposal['process_id'] != PROCESS_ID:
                raise commerce.Rejected('Conversation changed; request a new review.')
        if proposal['kind'] in {'repair','compound_cart'}:
            if proposal.get('ordinary_meal_revision') != ordinary_repair_meal_revision(db,uid):
                raise commerce.Rejected('Meal intent changed; request a new repair review.')
            ordered=sorted(proposal['items'].items())
            if any(items.get(dish,0)!=quantity or proposal['items'].get(dish,0)!=quantity
                   for dish,quantity in proposal.get('protected_items',{}).items()):
                raise commerce.Rejected('A protected cart item changed; request a new review.')
            verification_conf=proposal_constraints(conf,proposal,user=user) if proposal['kind']=='compound_cart' else conf
            check=allocation_verifier.verify(user,verification_conf,catalog,
                [{'quantity':quantity,'requirements':{}} for _,quantity in ordered],
                [dish_id for dish_id,_ in ordered]) if ordered else {'status':'VERIFIED','subtotal_paise':0}
            if check['status'] != 'VERIFIED' or check['subtotal_paise'] != proposal['snapshot']['total_paise']:
                raise commerce.Rejected('Repair could not be independently reverified.')
        if proposal['kind'] in {'meal_allocation','meal_repair'}:
            meal_intent.setup(db)
            meal_row = db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
            if not meal_row or meal_row[0] != proposal['meal_revision'] or json.loads(meal_row[1]) != proposal['meal_state']:
                raise commerce.Rejected('Meal intent changed; request a new review.')
            if proposal['kind']=='meal_repair':
                accepted=meal_intent.allocation_state(db,uid)
                if accepted.get('assignment') != proposal['original_assignment'] or accepted['status'] not in {'CONSISTENT','REQUIRES_REVALIDATION','SUPERSEDED','REQUIRES_RECONCILIATION'} or not (
                        'verification' in accepted or 'slot_changes' in accepted):
                    raise commerce.Rejected('Accepted allocation changed; request a new review.')
            meal_slots = json.loads(meal_row[1])['slots']
            assignment = [proposal['meal_assignment'][slot['id']] for slot in meal_slots]
            verification = allocation_verifier.verify(user,conf,catalog,meal_slots,assignment)
            if verification['status'] != 'VERIFIED' or verification['subtotal_paise'] != proposal['snapshot']['total_paise']:
                raise commerce.Rejected('Meal allocation could not be reverified.')
        from backend import proposal_reconstruction_evidence
        proposal_capture=proposal_reconstruction_evidence.capture_before(db,uid,digest,proposal)
        if proposal['kind'] == 'alternatives':
            conf[proposal['limit']] = proposal['value']
        elif proposal['kind'] == 'clear_diet':
            conf['request_diet'] = None
        elif proposal['kind'] == 'remove_allergen':
            conf['request_allergens'] = [a for a in conf['request_allergens'] if a != proposal['target']]
        elif proposal['kind'] == 'clear_spice':
            conf['spice_required'] = False
            conf['min_spice_level'] = None
            conf['max_spice_level'] = None
        elif proposal['kind'] == 'spice':
            conf['spice_required'] = False
            conf['min_spice_level'] = proposal['min_spice_level']
            conf['max_spice_level'] = proposal['max_spice_level']
        elif proposal['kind'] == 'clear_eta':
            conf['max_eta_minutes'] = None
        elif proposal['kind'] == 'compound_cart':
            conf = verification_conf
            items = proposal['items']
        elif proposal['kind'] in {'request_requirements','conversational_requirements'}:
            conf = proposal_constraints(conf,proposal,user=user)
        elif proposal['kind'] in {'budgets','budget_reconciliation'}:
            conf = narrow_order_constraints(conf, proposal.get('order_restrictions'),user=user)
            if proposal['budget_paise'] is not None: conf['budget_paise'] = proposal['budget_paise']
            if proposal['clear_per_item_budget']: conf['per_item_budget_paise'] = None
            elif proposal['per_item_budget_paise'] is not None: conf['per_item_budget_paise'] = proposal['per_item_budget_paise']
        else:
            items = proposal['items']
        conf['version'] += 1
        try:
            checked = commerce.snapshot(user, conf, items, catalog, require_items=False)
        except commerce.Rejected as error:
            if proposal['kind'] not in {'clear_diet', 'remove_allergen', 'spice', 'request_requirements', 'conversational_requirements', 'budget_reconciliation', 'cart_edit'} and not (proposal['kind'] == 'budgets' and proposal.get('order_restrictions')):
                raise
            checked = commerce.cart_for_review(user, conf, items, catalog, error)
        if proposal['kind'] not in {'alternatives', 'budgets', 'budget_reconciliation', 'clear_eta', 'clear_spice', 'clear_diet', 'remove_allergen', 'spice', 'request_requirements', 'conversational_requirements'}:
            expected = proposal['snapshot']
            if checked['items'] != expected['items'] or checked['total_paise'] != expected['total_paise']:
                raise commerce.Rejected('Proposal is stale; request a new review.')
        db.execute('DELETE FROM cart_items WHERE user_id=?', (uid,))
        db.executemany('INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,?)',
                       [(uid, dish, quantity) for dish, quantity in items.items()])
        db.execute('UPDATE cart_settings SET version=?,budget_paise=?,max_eta_minutes=? WHERE user_id=?',
                   (conf['version'], conf['budget_paise'], conf['max_eta_minutes'], uid))
        if proposal['kind'] == 'clear_diet':
            db.execute('DELETE FROM cart_order_diet WHERE user_id=?', (uid,))
        if proposal['kind'] == 'remove_allergen':
            db.execute('UPDATE cart_settings SET request_allergens=? WHERE user_id=?', (commerce.canonical(conf['request_allergens']), uid))
        if proposal['kind'] == 'clear_spice':
            db.execute('DELETE FROM cart_unverified_spice WHERE user_id=?', (uid,))
            db.execute('DELETE FROM cart_spice_levels WHERE user_id=?', (uid,))
        if proposal['kind'] == 'spice':
            db.execute('DELETE FROM cart_unverified_spice WHERE user_id=?', (uid,))
            db.execute('INSERT INTO cart_spice_levels(user_id,min_spice_level,max_spice_level) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET min_spice_level=excluded.min_spice_level,max_spice_level=excluded.max_spice_level', (uid, proposal['min_spice_level'], proposal['max_spice_level']))
        if proposal['kind'] in {'budgets','budget_reconciliation','request_requirements','conversational_requirements','compound_cart'}:
            db.execute('UPDATE cart_settings SET request_allergens=? WHERE user_id=?', (commerce.canonical(conf['request_allergens']), uid))
            if conf.get('request_diet'):
                db.execute('INSERT INTO cart_order_diet VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET request_diet=excluded.request_diet', (uid, conf['request_diet']))
            if conf.get('spice_required'):
                db.execute('INSERT OR IGNORE INTO cart_unverified_spice VALUES(?)', (uid,))
            else:
                db.execute('DELETE FROM cart_unverified_spice WHERE user_id=?', (uid,))
            if conf.get('min_spice_level') is None and conf.get('max_spice_level') is None:
                db.execute('DELETE FROM cart_spice_levels WHERE user_id=?', (uid,))
            else:
                db.execute('INSERT INTO cart_spice_levels(user_id,min_spice_level,max_spice_level) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET min_spice_level=excluded.min_spice_level,max_spice_level=excluded.max_spice_level', (uid, conf.get('min_spice_level'), conf.get('max_spice_level')))
            db.execute('INSERT INTO cart_item_limits(user_id,per_item_budget_paise) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET per_item_budget_paise=excluded.per_item_budget_paise', (uid, conf['per_item_budget_paise']))
        db.execute('UPDATE cart_proposals SET consumed=1 WHERE token_hash=? AND user_id=?', (digest, uid))
        if proposal['kind'] in {'meal_allocation','meal_repair'}:
            db.execute('CREATE TABLE IF NOT EXISTS meal_allocations (user_id INTEGER PRIMARY KEY REFERENCES users(id), intent_revision INTEGER NOT NULL, cart_version INTEGER NOT NULL, assignment TEXT NOT NULL)')
            meal_intent.ensure_allocation_quantities(db)
            quantities={slot['id']:slot['quantity'] for slot in proposal['meal_state']['slots']}
            db.execute('INSERT INTO meal_allocations(user_id,intent_revision,cart_version,assignment,accepted_quantities) VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET intent_revision=excluded.intent_revision,cart_version=excluded.cart_version,assignment=excluded.assignment,accepted_quantities=excluded.accepted_quantities',
                       (uid, proposal['meal_revision'], conf['version'], commerce.canonical(proposal['meal_assignment']),commerce.canonical(quantities)))
            db.execute('CREATE TABLE IF NOT EXISTS meal_allocation_fingerprints (user_id INTEGER PRIMARY KEY REFERENCES users(id), state_hash TEXT NOT NULL)')
            db.execute('INSERT INTO meal_allocation_fingerprints(user_id,state_hash) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET state_hash=excluded.state_hash', (uid,current(db,uid)[-1]))
            meal_intent.bind_allocation_dependencies(db,uid,proposal['meal_revision'],proposal['meal_state']['slots'],
                                                     proposal['meal_assignment'],user,conf,catalog)
        # The proposal digest is its stable operation identity. This record
        # and the authoritative mutation commit together; it stores no raw
        # proposal token, prompt, model text or customer requirement payload.
        binding = getattr(db, 'recovery_binding', None)
        db.execute('INSERT INTO proposal_operation_outcomes_v1 VALUES(?,?,?,?,?,?,?,?,?)',
                   (uid, digest, record[0], proposal['kind'], conf['version'],
                    commerce.canonical(binding) if binding is not None else None,
                    workflow_authority[0] if workflow_authority is not None else None,
                    workflow_authority[2] if workflow_authority is not None else None,
                    time.time() if now is None else now))
        if proposal['kind'] in {'meal_allocation','meal_repair'}:
            from backend import decision_receipt
            decision_receipt.record_allocation_outcome(db, uid, digest, proposal, user, conf, catalog, checked)
        contract_recovery.applied(db, uid, digest)
        proposal_reconstruction_evidence.capture_committed(db,uid,digest,proposal_capture)
        if proposal['kind'] in {'budgets','request_requirements','spice'}:
            checked['_continuation_state_hash'] = current(db, uid)[-1]
        return checked


def recover_outcome(db_path, uid, token):
    """Return owner-bound committed evidence, never replay a proposal.

    A missing record is unknown: an operation may still be in flight, or
    evidence may be unavailable. Current cart contents do not prove an outcome.
    """
    if not isinstance(token, str) or not 1 <= len(token) <= 256:
        raise commerce.Rejected('Invalid proposal identity.')
    digest = sha256(token.encode()).hexdigest()
    with closing(connect(db_path, mode='ro')) as db:
        row = db.execute('SELECT proposal_kind,result_cart_version,recovery_binding FROM proposal_operation_outcomes_v1 '
                         'WHERE user_id=? AND proposal_hash=?', (uid, digest)).fetchone()
        if not row:
            return {'status':'UNKNOWN'}
        binding = getattr(db, 'recovery_binding', None)
        if row[2] != (commerce.canonical(binding) if binding is not None else None):
            return {'status':'UNKNOWN'}
        return {'status':'COMMITTED','proposal_kind':row[0],'result_cart_version':row[1]}


def recover_latest_outcome(db_path, uid):
    """Inspect the owner's latest reserved proposal without replay or bearer storage."""
    with closing(connect(db_path, mode='ro')) as db:
        row = db.execute('SELECT o.proposal_kind,o.result_cart_version,o.recovery_binding '
                         'FROM contract_attempts a LEFT JOIN proposal_operation_outcomes_v1 o '
                         'ON o.user_id=a.user_id AND o.proposal_hash=a.proposal_hash WHERE a.user_id=?', (uid,)).fetchone()
        if not row or row[0] is None:
            return {'status':'UNKNOWN'}
        binding = getattr(db, 'recovery_binding', None)
        if row[2] != (commerce.canonical(binding) if binding is not None else None):
            return {'status':'UNKNOWN'}
        return {'status':'COMMITTED','proposal_kind':row[0],'result_cart_version':row[1]}


def decline(db_path, uid, token):
    digest = sha256(token.encode()).hexdigest()
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        try:
            contract_recovery.assert_clear(db, uid)
        except contract_recovery.Pending as error:
            raise commerce.Rejected(str(error)) from None
        setup(db)
        changed = db.execute('UPDATE cart_proposals SET consumed=1 WHERE token_hash=? AND user_id=? AND consumed=0',
                             (digest, uid)).rowcount
        if not changed:
            raise commerce.Rejected('Proposal is invalid or already used.')
