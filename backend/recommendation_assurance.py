"""Bounded, session-owned recommendation references and current-state checks.

Contexts are process-local and deliberately expire with their browser session.
An opaque reference is never sufficient without the owning session and current
state. This module never mutates a cart or authorizes checkout.
"""
from contextlib import closing
import json
import secrets
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from backend import allocation_verifier, catalog_revision, commerce, proposals, food_continuation, request_intelligence, request_store, intent_graph
from backend.dev_api import connect
from backend.search import literal_contains, normalized

TTL_SECONDS = 300
MAX_CANDIDATES = 20
POLICY_VERSION = 'recommendation-v1'


class RecommendationProposal(BaseModel):
    model_config = ConfigDict(extra='forbid')
    context_id: str = Field(min_length=16, max_length=100)
    candidate_ids: list[str] = Field(min_length=1, max_length=MAX_CANDIDATES)
    quantity: int = Field(default=1, strict=True, ge=1, le=20)
    ranking: Literal['catalog_order', 'lowest_subtotal', 'closest_spice', 'lowest_eta'] = 'catalog_order'
    spice_preference: int | None = Field(default=None, strict=True, ge=1, le=5)
    required_kind: Literal['veg','egg','meat'] | None = None

    @model_validator(mode='after')
    def validate_ids(self):
        if any(not isinstance(x,str) or not x or len(x)>120 for x in self.candidate_ids) or len(set(self.candidate_ids)) != len(self.candidate_ids):
            raise ValueError('Invalid candidate references')
        if (self.ranking == 'closest_spice') != (self.spice_preference is not None):
            raise ValueError('A spice preference is required only for spice ranking')
        return self


def _state(db, uid):
    user, conf, items, catalog, fingerprint = proposals.current(db, uid)
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_intents'").fetchone()
    row = db.execute('SELECT revision FROM meal_intents WHERE user_id=?', (uid,)).fetchone() if exists else None
    return user, conf, items, catalog, fingerprint, row[0] if row else 0


def issue(db_path, session, results, *, allow_selection=False, requirements=None, quantity_confirmed=False, existing_request=None, now=None,
          expected_fingerprint=None, expected_intent_revision=None):
    """Issue references only from the authorized, server-observed result."""
    now = time.monotonic() if now is None else now
    if type(session.get('uid')) is not int or not isinstance(results,dict): raise ValueError('Invalid session or results')
    # Only server-constructed, already parsed request state is accepted here;
    # model proposals and HTTP clients cannot create or weaken requirements.
    if requirements is not None and not isinstance(requirements,food_continuation.FoodContinuation):
        raise ValueError('Invalid request requirements')
    found=[]; seen=set(); restaurant_ids={}
    for restaurant in results.get('restaurants',[]):
        if not isinstance(restaurant,dict) or not isinstance(restaurant.get('id'),str): continue
        for dish in restaurant.get('matching_dishes',[]):
            if isinstance(dish,dict) and isinstance(dish.get('id'),str) and dish['id'] not in seen:
                found.append(dish['id']); seen.add(dish['id']); restaurant_ids[dish['id']]=restaurant['id']
    with closing(connect(db_path)) as db, db:
        # settings() may lazily insert a row. Acquire the write reservation
        # before reading so competing updates cannot cause a read-to-write
        # upgrade failure halfway through recommendation verification.
        db.execute('BEGIN IMMEDIATE')
        user, conf, _, _, fingerprint, revision = _state(db, session['uid'])
        if ((expected_fingerprint is not None and fingerprint != expected_fingerprint)
                or (expected_intent_revision is not None and revision != expected_intent_revision)):
            raise commerce.Rejected('Recommendation state changed; search again.')
        try:
            requirements_saved = (requirements is not None and
                not (requirements.required_kind or requirements.cuisine or requirements.restaurant_requirement) and
                proposals.narrow_order_constraints(conf, requirements.model_dump(),user=user) == conf)
        except commerce.Rejected:
            requirements_saved = False
    request_revision = session.get('recommendation_request_revision', 0) + 1
    if existing_request is not None:
        draft=request_store.read(db_path,session['uid'],existing_request['request_id'])
        if draft['revision'] != existing_request['revision']:
            raise commerce.Rejected('Request changed; search again.')
        request_state=request_intelligence.RequestState.model_validate(draft['state'])
        if requirements is None or request_intelligence.continuation_from_state(request_state) != requirements:
            raise commerce.Rejected('Request details changed; search again.')
        quantity_confirmed='quantity_provenance' not in request_state.unresolved
    else:
        request_state = (request_intelligence.from_food_continuation(requirements, 1)
                         if requirements is not None else None)
        if request_state is not None and quantity_confirmed:
            request_state=request_state.model_copy(update={'unresolved':[x for x in request_state.unresolved if x != 'quantity_provenance']})
        draft = request_store.create(db_path, session['uid'], request_state.model_dump()) if request_state else None
    session['recommendation_request_revision'] = request_revision
    context={'id':secrets.token_urlsafe(24), 'owner':session['uid'], 'created':now,
             'expires':now+TTL_SECONDS, 'fingerprint':fingerprint, 'intent_revision':revision,
             'catalog_source':results.get('source'),
             'cart_version':conf['version'], 'candidates':found[:MAX_CANDIDATES],
             'requirements':requirements.model_dump() if requirements is not None else None,
             'request_state':request_state.model_dump() if request_state is not None else None,
             'request_id':draft['request_id'] if draft else None,
             'draft_revision':draft['revision'] if draft else None,
             'clarification_id':secrets.token_urlsafe(24) if draft else None,
             'request_revision':request_revision,
             'requirements_saved':requirements_saved,
             'restaurant_ids':{candidate:restaurant_ids[candidate] for candidate in found[:MAX_CANDIDATES]},
             # Only an explicitly bounded request known to add no new
             # requirements may make a recommendation card selectable.
             'read_only':(not (allow_selection and quantity_confirmed and requirements_saved and not request_state.unresolved)
                          if requirements is not None else not allow_selection or bool(results.get('read_only'))),
             'coverage':'TRUNCATED' if len(found)>MAX_CANDIDATES else 'UNKNOWN'}
    session['recommendation_context']=context
    return {'context_id':context['id'], 'candidate_ids':list(context['candidates']),
            'search_coverage':context['coverage'], 'expires_in_seconds':TTL_SECONDS}


def answer_quantity(db_path, session, *, context_id, request_id, expected_revision,
                    clarification_id, quantity, now=None):
    """Confirm a portion count and recheck the previously searched candidates.

    This operation changes only the owner-bound draft, never the cart. The
    caller must hold the session lock. Old references are invalidated.
    """
    if type(quantity) is not int or not 1 <= quantity <= 20:
        return {'status':'REJECTED','reason':'invalid_quantity'}
    ctx=session.get('recommendation_context')
    if (not isinstance(ctx,dict) or ctx.get('id') != context_id or ctx.get('owner') != session.get('uid')
            or ctx.get('request_id') != request_id or ctx.get('draft_revision') != expected_revision
            or ctx.get('clarification_id') != clarification_id or not ctx.get('candidates')):
        return {'status':'REJECTED','reason':'clarification_not_current'}
    current=verify(db_path,session,{'context_id':context_id,'candidate_ids':ctx['candidates'],
                                   'quantity':ctx['requirements']['quantity']},now=now)
    if current.get('status') != 'OK': return current
    clarification=current['request_intelligence']['clarification']
    if clarification.get('reason') != 'quantity_provenance':
        return {'status':'REJECTED','reason':'clarification_not_current'}
    state=current['request_intelligence']['state']
    state['revision'] += 1
    for requirement in state['requirements']:
        if requirement['field'] == 'quantity':
            requirement['value']=quantity
            requirement['revision']=state['revision']
    state['unresolved'].remove('quantity_provenance')
    try:
        updated=request_store.revise(db_path,session['uid'],request_id,expected_revision,state)
    except commerce.Rejected:
        return {'status':'STALE','reason':'request_changed'}
    ctx['requirements']['quantity']=quantity
    ctx['request_state']=updated['state']
    ctx['draft_revision']=updated['revision']
    # Only previously reviewed order restrictions may authorize a selection;
    # the draft itself never becomes an order or account policy.
    ctx['read_only']=not (ctx['requirements_saved'] and not state['unresolved'])
    ctx['id']=secrets.token_urlsafe(24)
    ctx['clarification_id']=secrets.token_urlsafe(24)
    session['recommendation_request_revision'] += 1
    ctx['request_revision']=session['recommendation_request_revision']
    return verify(db_path,session,{'context_id':ctx['id'],'candidate_ids':ctx['candidates'],
                                  'quantity':quantity},now=now)


def ranking_inputs(db, session, ranking):
    """Resolve current soft ranking signals separately from hard eligibility."""
    if ranking!='catalog_order':
        return None,None,[]
    from backend import contextual_ranking, customer_preferences, learned_preferences
    uid=session['uid']
    tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    preferences=learned=None
    if 'customer_preferences_v1' in tables:
        try:
            saved=customer_preferences.read_in_transaction(db,uid)
            if saved['enabled']:
                preferences=saved
        except (customer_preferences.PreferenceConflict,ValueError,TypeError):
            pass
    if 'preference_learning_v1' in tables:
        try:
            inferred=learned_preferences.infer_in_transaction(db,uid)
            if inferred['settings']['enabled']:
                learned=inferred
        except (ValueError,TypeError):
            pass
    rules=contextual_ranking.active_rules(session.get('context_ranking_context'),session.get('context_ranking_rules',[]))
    return preferences,learned,rules


def verify(db_path, session, proposal, *, now=None):
    """Reload current facts and independently check every proposed candidate."""
    proposal = proposal if isinstance(proposal,RecommendationProposal) else RecommendationProposal.model_validate(proposal)
    now = time.monotonic() if now is None else now
    ctx=session.get('recommendation_context')
    if not isinstance(ctx,dict) or ctx.get('id')!=proposal.context_id or ctx.get('owner')!=session.get('uid'):
        return {'status':'REJECTED','reason':'context_not_owned','candidates':[]}
    if now>=ctx['expires']:
        return {'status':'STALE','reason':'context_expired','candidates':[]}
    if ctx.get('request_revision') != session.get('recommendation_request_revision'):
        return {'status':'STALE','reason':'request_changed','candidates':[]}
    if any(x not in ctx['candidates'] for x in proposal.candidate_ids):
        return {'status':'REJECTED','reason':'candidate_outside_context','candidates':[]}
    req=food_continuation.FoodContinuation.model_validate(ctx['requirements']) if ctx.get('requirements') is not None else None
    if req is not None and proposal.quantity != req.quantity:
        return {'status':'REJECTED','reason':'request_quantity_mismatch','candidates':[]}
    with closing(connect(db_path)) as db, db:
        # The independently verified snapshot includes lazily initialized
        # settings, so take the write reservation before any reads.
        db.execute('BEGIN IMMEDIATE')
        user,conf,items,catalog,fingerprint,revision = _state(db,session['uid'])
        if fingerprint!=ctx['fingerprint'] or revision!=ctx['intent_revision']:
            return {'status':'STALE','reason':'state_changed','candidates':[]}
        indexed={}; ambiguous=set()
        for restaurant in catalog:
            for dish in restaurant['dishes']:
                if dish['id'] in indexed: ambiguous.add(dish['id'])
                else: indexed[dish['id']]=(restaurant,dish)
        request_state = None
        if ctx.get('request_id'):
            try:
                draft=request_store._load(db, session['uid'], ctx['request_id'], time.time())
            except commerce.Rejected:
                return {'status':'STALE','reason':'request_unavailable','candidates':[]}
            if draft['revision'] != ctx['draft_revision']:
                return {'status':'STALE','reason':'request_changed','candidates':[]}
            request_state=request_intelligence.RequestState.model_validate(draft['state'])
            if request_state.model_dump() != ctx['request_state']:
                return {'status':'STALE','reason':'request_changed','candidates':[]}
        composition = request_intelligence.compose(user, conf, request_state) if request_state else None
        # Preferences are opt-in soft ranking signals only. Eligibility below
        # continues to use authoritative account, order and catalog facts.
        preferences,learned,active_context=ranking_inputs(db,session,proposal.ranking)
        rank_digest=intent_graph.fact_digest([preferences,learned,active_context])
        catalog_binding=catalog_revision.current(db)
        output=[]
        for candidate in proposal.candidate_ids:
            if composition and composition['status'] == 'REJECTED':
                output.append({'candidate_id':candidate,'status':'REJECTED',
                               'reasons':composition['conflicts']}); continue
            if candidate in ambiguous:
                output.append({'candidate_id':candidate,'status':'AMBIGUOUS','reasons':['duplicate_catalog_identity']}); continue
            found=indexed.get(candidate)
            if found is None:
                output.append({'candidate_id':candidate,'status':'UNKNOWN','reasons':['catalog_missing']}); continue
            restaurant,dish=found
            if restaurant['id'] != ctx['restaurant_ids'].get(candidate):
                output.append({'candidate_id':candidate,'status':'STALE','reasons':['restaurant_changed']}); continue
            if (restaurant.get('open') is not True and restaurant.get('open') is not False) or (dish.get('available') is not True and dish.get('available') is not False):
                output.append({'candidate_id':candidate,'status':'UNKNOWN','reasons':['availability_unknown']}); continue
            slot={'required_kind':proposal.required_kind}
            request_conf=dict(conf)
            if req is not None:
                if req.budget_scope=='unknown':
                    output.append({'candidate_id':candidate,'status':'UNKNOWN','reasons':['budget_scope_unresolved']}); continue
                if req.required_kind and proposal.required_kind and req.required_kind!=proposal.required_kind:
                    output.append({'candidate_id':candidate,'status':'REJECTED','reasons':['incompatible_dish_classes']}); continue
                if req.cuisine and req.cuisine_hard and not literal_contains(str(restaurant.get('cuisine','')),req.cuisine):
                    output.append({'candidate_id':candidate,'status':'REJECTED','reasons':['requested_cuisine']}); continue
                if req.restaurant_requirement and req.restaurant_hard and not literal_contains(str(restaurant.get('name','')),req.restaurant_requirement):
                    output.append({'candidate_id':candidate,'status':'REJECTED','reasons':['requested_restaurant']}); continue
                if req.required_kind:slot['required_kind']=req.required_kind
                request_conf=proposals.narrow_order_constraints(conf,req.model_dump(),user=user)
                slot.update(diet=req.requested_diet,allergens=req.request_allergens,
                            min_spice_level=req.min_spice_level,max_spice_level=req.max_spice_level)
                if req.spice_required:
                    output.append({'candidate_id':candidate,'status':'UNKNOWN','reasons':['qualitative_spice_unresolved']}); continue
                if req.max_eta_minutes is not None:
                    previous=request_conf.get('max_eta_minutes')
                    request_conf['max_eta_minutes']=min(previous,req.max_eta_minutes) if previous is not None else req.max_eta_minutes
            check=allocation_verifier.verify(user,request_conf,catalog,[{'quantity':proposal.quantity,'requirements':slot}],[candidate])
            if check['status']!='VERIFIED':
                output.append({'candidate_id':candidate,'status':'UNKNOWN' if check['status']=='UNKNOWN' else 'REJECTED','reasons':check['reasons']}); continue
            prospective=dict(items); prospective[candidate]=prospective.get(candidate,0)+proposal.quantity
            try:
                snap=commerce.snapshot(user,request_conf,prospective,catalog)
            except commerce.Rejected:
                output.append({'candidate_id':candidate,'status':'REJECTED','reasons':['current_cart_or_policy']}); continue
            selected=next(x for x in snap['items'] if x['dish_id']==candidate)
            unknown=['cross_contact','live_stock','fees_and_taxes']
            if ctx['read_only'] and req is None: unknown.append('unsaved_request_constraints')
            if req is not None and 'quantity_provenance' in request_state.unresolved: unknown.append('quantity_provenance')
            if req is not None and req.catalog_context: unknown.append('meal_category_unavailable')
            if selected['allergens'] is None: unknown.append('allergen_metadata')
            if selected.get('spice_level') is None: unknown.append('spice_level')
            if snap['eta_minutes'] is None: unknown.append('eta')
            output.append({'candidate_id':candidate,'status':'CONDITIONAL' if req is not None and ctx['read_only'] else 'VERIFIED','restaurant_id':restaurant['id'],
                'restaurant_name':restaurant['name'],'restaurant_cuisine':restaurant.get('cuisine'),'name':dish['name'],'kind':selected['kind'],
                'jain_friendly':selected['jain_friendly'],'allergens':selected['allergens'],
                'quantity':proposal.quantity,'unit_price_paise':selected['unit_price_paise'],
                'food_subtotal_paise':selected['unit_price_paise']*proposal.quantity,
                'cart_total_if_added_paise':snap['total_paise'],'spice_level':selected.get('spice_level'),
                'eta_minutes':snap['eta_minutes'],'availability_source':selected.get('availability_source','source'),
                'constraint_evidence':snap['constraint_evidence'],
                'request_constraint_evidence':({
                    'diet':'met' if req.requested_diet else 'not_requested',
                    'allergens':'met' if req.request_allergens else 'not_requested',
                    'numeric_spice':'met' if req.min_spice_level is not None or req.max_spice_level is not None else 'not_requested',
                    'eta':'met' if req.max_eta_minutes is not None else 'not_requested',
                    'quantity':'checked_with_assumption_noted' if 'quantity_provenance' in request_state.unresolved else 'explicitly_confirmed',
                    'meal_category':'unknown' if req.catalog_context else 'not_requested',
                    'scope':'candidate_and_prospective_cart'} if req is not None else None),
                'unknown_facts':unknown,'catalog_source':snap['source'],
                'ranking_reason':'catalog result order','approval_required_for_order':True})
    explicit_soft=bool(req and ((req.cuisine and not req.cuisine_hard) or (req.restaurant_requirement and not req.restaurant_hard)))
    if proposal.ranking=='catalog_order' and ((preferences and any((preferences['cuisines'],preferences['preferred_spice'] is not None,preferences['preferred_budget_paise'] is not None,preferences.get('favorite_dish_ids')))) or (learned and (learned['frequent_dishes'] or learned['frequent_cuisines'] or learned['preferred_spice'] is not None or learned['median_food_subtotal_paise'] is not None)) or active_context or explicit_soft):
        preferences=preferences or {'cuisines':[],'preferred_spice':None,'preferred_budget_paise':None,'favorite_dish_ids':[]}
        cuisines={normalized(c) for c in preferences['cuisines']}
        favorites=set(preferences.get('favorite_dish_ids',[]))
        frequent={item['dish_id']:item['order_count'] for item in (learned or {}).get('frequent_dishes',[])}
        inferred_cuisines={normalized(item['cuisine']) for item in (learned or {}).get('frequent_cuisines',[])} if not cuisines else set()
        inferred_spice=(learned or {}).get('preferred_spice') if preferences['preferred_spice'] is None else None
        inferred_budget=(learned or {}).get('median_food_subtotal_paise') if preferences['preferred_budget_paise'] is None else None
        def preference_score(row):
            cuisine=row.get('restaurant_cuisine')
            restaurant_name=row.get('restaurant_name')
            request_cuisine_penalty=0 if not req or not req.cuisine or req.cuisine_hard or isinstance(cuisine,str) and literal_contains(cuisine,req.cuisine) else 1
            request_restaurant_penalty=0 if not req or not req.restaurant_requirement or req.restaurant_hard or isinstance(restaurant_name,str) and literal_contains(restaurant_name,req.restaurant_requirement) else 1
            cuisine_penalty=0 if not cuisines or isinstance(cuisine,str) and normalized(cuisine) in cuisines else 1
            spice=row.get('spice_level');target=preferences['preferred_spice']
            spice_unknown=target is not None and type(spice) is not int
            spice_distance=abs(spice-target) if target is not None and type(spice) is int else 0
            # The preference and learned historical median both represent a
            # whole food subtotal, not just the newly suggested dish.
            price=row.get('cart_total_if_added_paise');budget=preferences['preferred_budget_paise']
            budget_penalty=0 if budget is None or type(price) is int and price<=budget else 1
            favorite_penalty=0 if not favorites or row.get('candidate_id') in favorites else 1
            context_penalty=0 if not active_context or isinstance(cuisine,str) and any(normalized(cuisine)==normalized(rule['cuisine']) for rule in active_context) else 1
            inferred_cuisine_penalty=0 if not inferred_cuisines or isinstance(cuisine,str) and normalized(cuisine) in inferred_cuisines else 1
            inferred_spice_unknown=inferred_spice is not None and type(spice) is not int
            inferred_spice_distance=abs(spice-inferred_spice) if inferred_spice is not None and type(spice) is int else 0
            inferred_budget_penalty=0 if inferred_budget is None or type(price) is int and price<=inferred_budget else 1
            return ({'VERIFIED':0,'CONDITIONAL':1}.get(row['status'],2),request_cuisine_penalty,request_restaurant_penalty,cuisine_penalty,budget_penalty,spice_unknown,spice_distance,favorite_penalty,context_penalty,inferred_cuisine_penalty,inferred_spice_unknown,inferred_spice_distance,inferred_budget_penalty,-frequent.get(row.get('candidate_id'),0))
        output.sort(key=preference_score)
        for row in output:
            if row['status'] in ('VERIFIED','CONDITIONAL'):
                reasons=[]
                cuisine=row.get('restaurant_cuisine')
                name=row.get('restaurant_name')
                if req and req.cuisine and not req.cuisine_hard and isinstance(cuisine,str) and literal_contains(cuisine,req.cuisine):
                    reasons.append('matches your requested cuisine preference')
                if req and req.restaurant_requirement and not req.restaurant_hard and isinstance(name,str) and literal_contains(name,req.restaurant_requirement):
                    reasons.append('matches your requested restaurant preference')
                if cuisines and isinstance(cuisine,str) and normalized(cuisine) in cuisines:
                    reasons.append('matches a saved cuisine preference')
                if row.get('candidate_id') in favorites:
                    reasons.append('saved as a favorite dish')
                spice=row.get('spice_level')
                if preferences['preferred_spice'] is not None and type(spice) is int:
                    distance=abs(spice-preferences['preferred_spice'])
                    reasons.append('matches your saved spice preference' if distance==0 else f'listed spice differs from your saved preference by {distance}')
                price=row.get('cart_total_if_added_paise')
                if preferences['preferred_budget_paise'] is not None and type(price) is int and price<=preferences['preferred_budget_paise']:
                    reasons.append('resulting food subtotal fits your saved preferred budget')
                if active_context and isinstance(cuisine,str):
                    matching={rule['trigger'] for rule in active_context if normalized(cuisine)==normalized(rule['cuisine'])}
                    labels={'breakfast':'breakfast','lunch':'lunch','afternoon':'afternoon',
                            'dinner':'dinner','late_night':'late-night','rain':'provider-reported rain'}
                    reasons.extend('matches your '+labels[trigger]+' cuisine preference' for trigger in sorted(matching))
                if inferred_cuisines and isinstance(cuisine,str) and normalized(cuisine) in inferred_cuisines:
                    reasons.append('matches a cuisine from your eligible order history')
                if inferred_spice is not None and type(spice) is int and spice==inferred_spice:
                    reasons.append('matches a spice level from your eligible order history')
                if inferred_budget is not None and type(price) is int and price<=inferred_budget:
                    reasons.append('resulting food subtotal fits your historical median')
                if frequent.get(row.get('candidate_id'),0):
                    reasons.append('selected repeatedly in your eligible order history')
                suffix=' (after eligibility checks)' if row['status']=='VERIFIED' else ' (conditional; additional review required)'
                row['ranking_reason']=('; '.join(reasons) if reasons else 'no current ranking preference matched') + suffix
    elif proposal.ranking=='lowest_subtotal':
        output.sort(key=lambda x:({'VERIFIED':0,'CONDITIONAL':1}.get(x['status'],2), x.get('food_subtotal_paise',0),x['candidate_id']))
        for row in output:
            if row['status'] in ('VERIFIED','CONDITIONAL'): row['ranking_reason']='lower known food subtotal, then candidate ID'
    elif proposal.ranking in ('closest_spice','lowest_eta'):
        field='spice_level' if proposal.ranking=='closest_spice' else 'eta_minutes'
        def score(row):
            value=row.get(field)
            known=type(value) is int
            distance=abs(value-proposal.spice_preference) if known and field=='spice_level' else value if known else 0
            return ({'VERIFIED':0,'CONDITIONAL':1}.get(row['status'],2),not known,distance,row['candidate_id'])
        output.sort(key=score)
        for row in output:
            if row['status'] in ('VERIFIED','CONDITIONAL'):
                row['ranking_reason']=('closer known listed spice level' if field=='spice_level' else 'lower known estimated whole-cart ETA') if type(row.get(field)) is int else 'preference value unknown; ranked after known values'
    clarification = request_intelligence.clarification(composition) if request_state is not None else None
    if clarification and clarification['reason'] == 'quantity_provenance':
        clarification.update({'clarification_id':ctx['clarification_id'], 'request_id':ctx['request_id'],
                              'expected_revision':ctx['draft_revision'],
                              'answer_schema':{'type':'integer','minimum':1,'maximum':20}})
    graph=intent_graph.recommendation_evidence_graph(session['uid'],ctx,output,catalog)
    # Retain only the bounded comparison baseline in this session. It is never
    # authority, and disappears on session replacement or process restart.
    verified_ids=[row['candidate_id'] for row in output if row['status']=='VERIFIED']
    session['recommendation_recomputation_baseline']={
        'owner':session['uid'],'context_id':ctx['id'],'fingerprint':ctx['fingerprint'],
        'intent_revision':ctx['intent_revision'],'draft_revision':ctx.get('draft_revision'),
        'request_state':json.loads(json.dumps(ctx.get('request_state'))),
        'requirements':json.loads(json.dumps(ctx.get('requirements'))),
        'restaurant_ids':dict(ctx['restaurant_ids']),'quantity':proposal.quantity,
        'required_kind':proposal.required_kind,
        'candidate_ids':verified_ids,
        'dependency_inputs':{
            'account':{k:intent_graph.fact_digest(v) for k,v in user.items()},
            'order':{k:intent_graph.fact_digest(v) for k,v in conf.items() if k!='version'},
            'cart':dict(items),'catalog':catalog_binding,
            'listings':intent_graph.catalog_facts(catalog,set(verified_ids)|items.keys()),
            'ranking':proposal.ranking,'ranking_digest':rank_digest,
            'catalog_source':commerce.catalog_label(catalog),
        },
        'graph':graph}
    return {'schema_version':'recommendation_evidence_v1','status':'OK','context_id':ctx['id'],
            'decision_graph':graph,
            'cart_version':ctx['cart_version'],'intent_revision':ctx['intent_revision'],
            'policy_version':POLICY_VERSION,'search_coverage':ctx['coverage'],'read_only':ctx['read_only'],
            'request_revision':ctx['request_revision'],
            'request_id':ctx.get('request_id'), 'draft_revision':ctx.get('draft_revision'),
            'request_intelligence':({'state':request_state.model_dump(), 'composition':composition,
                                     'clarification':clarification}
                                    if request_state is not None else None),
            'request_requirements':({'source':'server_interpretation_of_user_request','scope':'conversation',
                                     'quantity_provenance':'explicit_or_one_portion_assumption' if 'quantity_provenance' in request_state.unresolved else 'explicitly_confirmed',
                                     'review':'restrictions_present_in_order' if ctx['requirements_saved'] else 'restrictions_not_established_as_saved',
                                     'values':ctx['requirements']} if req is not None else None),
            'search_scope':'authorized_search_results','candidates':output}
