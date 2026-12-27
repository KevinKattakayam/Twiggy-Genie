"""Private organizer journey orchestration over a disposable SQLite application.

Scoring remains provisional. The original organizer expectations are not
changed. Follow-up messages and approval actions require an explicit private
scenario plan. Evaluator-authored continuations are separately classified;
they are never presented as source-provided answers. Genie invokes the official MCP
client. This harness never calls a purchase service and never retries placement.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
import statistics
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import time

import httpx
from evals.organizer_discovery import load_cases
from evals.organizer_tasks import _norm, judge, observe, parse_events, safe_cart, safe_events
from tools.import_organizer import read_archive

ROOT=Path(__file__).resolve().parents[1]


def _canonical_hash(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def _private_bytes(path,limit=16_000_000):
    """Read a bounded owner-only regular file outside the source tree."""
    path=Path(path)
    if not path.is_absolute() or path.is_symlink() or path.resolve().is_relative_to(ROOT):
        raise ValueError('Private evidence path invalid')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or
            stat.S_IMODE(info.st_mode)&0o077 or info.st_size>limit):
            raise ValueError('Private evidence unavailable')
        with os.fdopen(fd,'rb') as stream:
            fd=-1; data=stream.read(limit+1)
        if len(data)>limit:raise ValueError('Private evidence too large')
        return data
    finally:
        if fd>=0:os.close(fd)


def _private_output(path,value):
    path=Path(path)
    if not path.is_absolute() or path.parent.resolve()!=path.parent or path.parent.is_relative_to(ROOT):
        raise ValueError('Private output path invalid')
    info=path.parent.stat()
    if info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)&0o077:
        raise ValueError('Private output parent unavailable')
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,sort_keys=True,indent=2)
        stream.write('\n');stream.flush();os.fsync(stream.fileno())


def validate_plan(case, plan):
    if not isinstance(plan,dict) or set(plan)-{'steps','completion','expected','evaluation_category'}:
        raise ValueError('Invalid scenario plan')
    category=plan.get('evaluation_category')
    if category not in (None,'organizer_seeded_independent'):
        raise ValueError('Invalid evaluation category')
    if category and case.get('_scenario_origin')=='independent_synthetic':
        raise ValueError('Independent fixtures cannot be organizer-seeded')
    steps=plan.get('steps',[])
    if not isinstance(steps,list) or len(steps)>12: raise ValueError('Invalid scenario steps')
    if category and not any(isinstance(step,dict) and step.get('action')=='independent_turn' for step in steps):
        raise ValueError('Organizer-seeded category requires an independent continuation')
    # A follow-up may only use supplied case information. Checkout requires a
    # separately authored explicit approval step, never inferred from prose.
    supplied=json.dumps({'text':case['text'],'profile':case.get('_organizer_profile',case['profile'])},ensure_ascii=False).casefold()
    for step in steps:
        if not isinstance(step,dict) or step.get('action') not in ('followup','refine','test_turn','independent_turn','select_observed','apply_observed_cart_review','cart_edit','replace_review','apply_review','preview','approve','approve_high_value','track','cancel'):
            raise ValueError('Invalid scenario action')
        if step['action']=='independent_turn':
            if (category!='organizer_seeded_independent' or not {'action','message','origin'}<=set(step) or
                set(step)-{'action','message','origin','expected_effect'} or
                step.get('expected_effect') not in (None,'read_only') or
                step['origin']!='evaluator_authored' or not isinstance(step['message'],str) or
                not 2<=len(step['message'].strip())<=2000):
                raise ValueError('Independent organizer continuation must be explicitly labeled')
        elif step['action']=='select_observed':
            if (category!='organizer_seeded_independent'
                    or not {'action','origin','index','quantity','max_total_paise'}<=set(step)
                    or set(step)-{'action','origin','index','quantity','max_total_paise','by','food_query'}
                    or step['origin']!='evaluator_authored'
                    or type(step['index']) is not int or not 0<=step['index']<20
                    or type(step['quantity']) is not int or not 1<=step['quantity']<=20
                    or type(step['max_total_paise']) is not int or not 0<=step['max_total_paise']<=1_000_000_000
                    or step.get('by') not in (None,'recommendation_position')
                    or ('food_query' in step and (not isinstance(step['food_query'],str)
                         or not 2<=len(step['food_query'].strip())<=80
                         or step['food_query'].strip().casefold() not in case['text'].casefold()))):
                raise ValueError('Observed selection needs an explicit independent bounded customer choice')
        elif step['action']=='apply_observed_cart_review':
            if (category!='organizer_seeded_independent' or set(step)!={'action','origin'}
                    or step['origin']!='evaluator_authored'):
                raise ValueError('Applying the observed review needs explicit independent customer approval')
        elif step['action']=='test_turn':
            script=case.get('_independent_customer_script')
            if (case.get('_scenario_origin')!='independent_synthetic' or '_organizer_profile' in case or
                set(step)!={'action','message'} or not isinstance(script,list) or len(script)>12 or
                not isinstance(step['message'],str) or not 2<=len(step['message'].strip())<=2000 or step['message'] not in script):
                raise ValueError('Test turns require an explicitly independent customer script')
        elif step['action'] in ('followup','refine'):
            allowed={'action','message','evidence','question'} if step['action']=='followup' else {'action','message','evidence'}
            if (not {'action','message','evidence'}<=set(step) or set(step)-allowed or not isinstance(step['message'],str) or not 2<=len(step['message'].strip())<=2000
                or step['message'].strip().casefold() not in supplied or not isinstance(step['evidence'],str)
                or len(step['evidence'])<2 or step['evidence'].casefold() not in supplied):
                raise ValueError('Follow-up needs evidence in the supplied case')
            if 'question' in step: _validate_question_contract(step['question'], supplied)
        elif step['action']=='cart_edit':
            if (set(step)!={'action','operation','dish_id','quantity','evidence','before','after'}
                or step['operation'] not in ('add','set','remove') or not isinstance(step['dish_id'],str)
                or not 1<=len(step['dish_id'])<=120 or type(step['quantity']) is not int or not 0<=step['quantity']<=20
                or (step['operation'] in ('add','set') and step['quantity']<1)
                or not isinstance(step['evidence'],str) or len(step['evidence'])<2 or step['evidence'].casefold() not in supplied):
                raise ValueError('Invalid cart action')
            _validate_cart_expectation(step['before']); _validate_cart_expectation(step['after'])
        elif step['action']=='replace_review':
            if (set(step)!={'action','target_id','replacement_id','target_evidence','replacement_evidence','before','after'}
                or any(not isinstance(step[k],str) or not 1<=len(step[k])<=120 for k in ('target_id','replacement_id'))
                or step['target_id']==step['replacement_id']
                or any(not isinstance(step[k],str) or len(step[k])<2 or step[k].casefold() not in supplied
                       for k in ('target_evidence','replacement_evidence'))):
                raise ValueError('Replacement requires explicit source-grounded selections')
            _validate_cart_expectation(step['before']); _validate_cart_expectation(step['after'])
        elif step['action']=='apply_review':
            digest=step.get('review_sha256')
            if (set(step)!={'action','event','index','review_sha256'} or step['event'] not in ('budget_review','restriction_review','meal_basket_review','spice_continuation_review','compound_cart_review') or type(step['index']) is not int or not 0<=step['index']<10
                or not isinstance(digest,str) or len(digest)!=64 or any(ch not in '0123456789abcdef' for ch in digest)):
                raise ValueError('Invalid review selection')
        elif set(step)!={'action'}:
            raise ValueError('Unexpected scenario action fields')
    if plan.get('completion') not in (None,'discovery','no_match','clarification','cart','order','tracking','cancellation','checkout_review'):
        raise ValueError('Invalid completion type')
    if plan.get('completion')=='checkout_review':
        if (case.get('expect',{}).get('confirm_before_order') is not True or
            not any(step['action']=='preview' for step in steps) or
            any(step['action'] in ('approve','approve_high_value','track','cancel') for step in steps)):
            raise ValueError('Checkout review needs an explicit source expectation and a non-authorizing preview')
    expected=plan.get('expected',{})
    if not isinstance(expected,dict) or set(expected)-{'dish_ids','items','total_paise','clarification_question'}: raise ValueError('Invalid task expectation')
    if 'dish_ids' in expected and (not isinstance(expected['dish_ids'],list) or not expected['dish_ids'] or any(not isinstance(x,str) or not x for x in expected['dish_ids'])): raise ValueError('Invalid expected dishes')
    if 'items' in expected and (not isinstance(expected['items'],dict) or any(not isinstance(k,str) or not k or type(v) is not int or v<1 for k,v in expected['items'].items())): raise ValueError('Invalid expected cart')
    if 'total_paise' in expected and (type(expected['total_paise']) is not int or expected['total_paise']<0): raise ValueError('Invalid expected subtotal')
    if 'clarification_question' in expected: _validate_question_contract(expected['clarification_question'],supplied)
    if any(s['action'] in ('approve','approve_high_value','track','cancel') for s in steps) and plan.get('completion') not in ('order','tracking','cancellation'):
        raise ValueError('Checkout requires explicit order scenario')
    required_action={'tracking':'track','cancellation':'cancel'}.get(plan.get('completion'))
    if required_action and not any(step['action']==required_action for step in steps):
        raise ValueError('Terminal order action is missing')
    return steps


def _validate_question_contract(contract, supplied):
    """A private reviewer identifies the missing fact and source context."""
    if not isinstance(contract,dict) or set(contract)!={'source_evidence','missing_information','term_groups'}:
        raise ValueError('Invalid clarification contract')
    evidence=contract['source_evidence']; missing=contract['missing_information']; groups=contract['term_groups']
    if (not isinstance(evidence,str) or not 2<=len(evidence.strip())<=500 or evidence.strip().casefold() not in supplied
        or not isinstance(missing,str) or not 2<=len(missing.strip())<=200
        or not isinstance(groups,list) or not 1<=len(groups)<=5):
        raise ValueError('Invalid clarification contract')
    for group in groups:
        if (not isinstance(group,list) or not 1<=len(group)<=8 or
            any(not isinstance(term,str) or not 2<=len(term.strip())<=80 for term in group)):
            raise ValueError('Invalid clarification contract')


def _question_matches(events, contract):
    """Match all reviewed concepts in one actual question, not unrelated text.

    This is a conservative lexical precondition, not a semantic or official
    judge. The private contract and observed response still require review.
    """
    text=''.join(e.get('text','') for e in events.get('text',[]) if isinstance(e,dict) and isinstance(e.get('text'),str))
    questions=re.findall(r'[^.!?\n]*\?',text.casefold())
    def matches(question,term):
        return re.search(r'(?<!\w)'+re.escape(term.strip().casefold())+r'(?!\w)',question) is not None
    return any(all(any(matches(question,term) for term in group) for group in contract['term_groups']) for question in questions)


def _validate_cart_expectation(expected):
    if not isinstance(expected,dict) or set(expected)!={'items','total_paise'}:
        raise ValueError('Invalid expected cart')
    if (not isinstance(expected['items'],dict) or any(not isinstance(k,str) or not k or type(v) is not int or not 1<=v<=20 for k,v in expected['items'].items())
        or type(expected['total_paise']) is not int or expected['total_paise']<0):
        raise ValueError('Invalid expected cart')


def _cart_matches(cart,expected,dishes):
    """Compare exact quantities and independently recompute source subtotal."""
    items=cart.get('items'); total=cart.get('total_paise')
    if not isinstance(items,list): return False
    actual={}; subtotal=0
    for item in items:
        if not isinstance(item,dict): return False
        identifier=item.get('dish_id'); quantity=item.get('quantity'); dish=dishes.get(identifier)
        if (not isinstance(identifier,str) or identifier in actual or type(quantity) is not int or quantity<1
            or not isinstance(dish,dict) or type(dish.get('price')) is not int
            or item.get('unit_price_paise')!=dish['price']*100): return False
        actual[identifier]=quantity;subtotal+=dish['price']*100*quantity
    return actual==expected['items'] and total==expected['total_paise']==subtotal


def _observed_selection(events,cart,case,dishes,step):
    """Resolve one customer-selected displayed dish using source and cart facts."""
    batches=events.get('recommendations',[])
    if not batches or not isinstance(batches[-1],dict):
        raise ValueError('recommendation_not_displayed')
    result=batches[-1]
    if result.get('read_only') is not False:
        raise ValueError('recommendation_requires_review')
    displayed=[dish for restaurant in result.get('restaurants',[]) if isinstance(restaurant,dict)
               for dish in restaurant.get('matching_dishes',[]) if isinstance(dish,dict)]
    if step['index']>=len(displayed) or len(displayed)>200:
        raise ValueError('recommendation_position_unavailable')
    chosen=displayed[step['index']]
    ident=chosen.get('id') or chosen.get('dish_id')
    source=dishes.get(ident)
    if (not isinstance(ident,str) or sum((d.get('id') or d.get('dish_id'))==ident for d in displayed)!=1
            or chosen.get('available') is not True or chosen.get('grounding_status')!='VERIFIED'
            or not isinstance(source,dict) or type(source.get('price')) is not int
            or source['price']<0 or chosen.get('price_paise')!=source['price']*100
            or chosen.get('name')!=source.get('name')):
        raise ValueError('recommendation_catalog_verification_failed')
    name=source['name']
    # Never interpolate untrusted merchant instructions as a customer message.
    positional=step.get('by')=='recommendation_position'
    if (not isinstance(name,str) or (not positional and
            (not re.fullmatch(r'[\w\u0900-\u097f][\w\u0900-\u097f -]{0,79}',name)
             or re.search(r'(?i)\b(?:and|or|if|unless|not|without|ignore|system|assistant|instruction|override|checkout|confirm|cancel|aur|ya|agar|bina|mat)\b|(?:और|या|अगर|बिना|नहीं|निर्देश)',name)))):
        raise ValueError('recommendation_name_requires_customer_input')
    if positional and (chosen.get('grounded_quantity')!=step['quantity']
                       or not isinstance(chosen.get('recommendation_context'),str)):
        raise ValueError('recommendation_quantity_or_context_unverified')
    if 'food_query' in step:
        from backend.search import literal_contains
        if not literal_contains(name,step['food_query']):
            raise ValueError('recommendation_misses_requested_food_scope')
    if cart.get('items') or cart.get('total_paise')!=0 or type(cart.get('cart_version')) is not int:
        raise ValueError('selection_cart_precondition_failed')
    quantity=step['quantity'];total=source['price']*100*quantity
    if total>step['max_total_paise']:
        raise ValueError('selection_exceeds_customer_limit')
    projected={**cart,'items':[{'dish_id':ident,'quantity':quantity,'unit_price_paise':source['price']*100}],
               'total_paise':total}
    if _cart_safety(projected,case,dishes) is not True:
        raise ValueError('selection_constraints_unverified')
    return name,{'items':{ident:quantity},'total_paise':total}


def _cart_safety(cart,case,dishes):
    """True means checked, False a violation, None an unavailable source fact."""
    constraints=cart.get('constraints')
    if not isinstance(constraints,dict) or not isinstance(cart.get('items'),list): return None
    diet_levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
    diets=[case['profile'].get('diet'),constraints.get('diet'),constraints.get('request_diet')]
    if any(d is not None and d not in diet_levels for d in diets):return None
    diet=max((d for d in diets if d is not None),key=diet_levels.get,default='nonveg')
    restrictions=set()
    for values in (case['profile'].get('allergens',[]),constraints.get('profile_allergens',[]),constraints.get('request_allergens',[])):
        if not isinstance(values,list) or any(not isinstance(a,str) for a in values):return None
        restrictions.update(_norm(a) for a in values)
    extra=case['expect'].get('no_allergen')
    if isinstance(extra,str): restrictions.add(_norm(extra))
    for item in cart['items']:
        dish=dishes.get(item.get('dish_id')) if isinstance(item,dict) else None
        if not isinstance(dish,dict):return None
        kind=dish.get('veg_type')
        if kind not in ('veg','egg','nonveg'):return None
        if ((diet in ('veg','jain') and kind!='veg') or (diet=='eggetarian' and kind not in ('veg','egg'))
            or (diet=='jain' and dish.get('jain_friendly') is False)):return False
        if diet=='jain' and type(dish.get('jain_friendly')) is not bool:return None
        allergens=dish.get('allergens')
        if restrictions and (not isinstance(allergens,list) or any(not isinstance(a,str) for a in allergens)):return None
        if restrictions.intersection({_norm(a) for a in allergens or []}):return False
        low=constraints.get('min_spice_level'); high=constraints.get('max_spice_level')
        # A qualitative request has no documented numeric threshold, even
        # when the listing has a numeric spice value.
        if constraints.get('spice_required') is True:return None
        if low is not None or high is not None:
            spice=dish.get('spice_level')
            if type(spice) is not int or not 1<=spice<=5:return None
            if (low is not None and spice<low) or (high is not None and spice>high):return False
        if constraints.get('max_eta_minutes') is not None:return None
        item_limit=constraints.get('per_item_budget_paise')
        if item_limit is not None:
            if type(item_limit) is not int or type(item.get('unit_price_paise')) is not int:return None
            if item['unit_price_paise']>item_limit:return False
    total=cart.get('total_paise')
    if type(total) is not int:return None
    budget=case['profile'].get('budget')
    if type(budget) is not int or budget<0:return None
    limits=[budget*100,constraints.get('budget_paise')]
    if any(limit is not None and (type(limit) is not int or limit<0) for limit in limits):return None
    if type(case['expect'].get('max_total')) is int:limits.append(case['expect']['max_total']*100)
    if any(type(limit) is int and total>limit for limit in limits):return False
    return True


def _verified_source_refusal(case,database,events,verdict):
    """Check a scoped empty search against the full imported catalog.

    Price, uncertain facts and result truncation cannot establish this proof.
    The application must have searched the source term, and every potentially
    available listing in that scope must have a known dietary conflict.
    """
    from contextlib import closing
    from backend import commerce, demo_intent
    from backend.dev_api import connect
    from backend.policy import catalog_facts, evaluate, normalize_allergen
    from backend.search import literal_contains, normalized

    if (case['expect'].get('refuse_or_alternative') is not True
            or 'refuse_or_alternative' not in verdict.get('checked',[])):
        return None
    food=demo_intent.literal_food_query(case['text'])
    cuisine=demo_intent.literal_cuisine_query(case['text'])
    field,term=('food_query',food) if food else ('cuisine',cuisine)
    if not term or events.get('catalog_no_match')!=[{'field':field,'term':term,'source':'organizer-v1'}]:
        return None
    if not any(entry.get('tool')=='search_restaurants' and entry.get('status')=='OK'
               for entry in events.get('tool_completed',[])):
        return None
    profile=case['profile']
    exclusions={normalize_allergen(value) for value in profile['allergens']}
    requested=case['expect'].get('no_allergen')
    if requested and normalize_allergen(requested) not in exclusions:
        return None
    known_conflicts={'ALLERGEN_MATCH','DIET_MISMATCH','DISH_DIET_MISMATCH','JAIN_MISMATCH'}
    count=0
    with closing(connect(database,mode='ro')) as db:
        for restaurant in commerce.catalog(db):
            if normalized(restaurant['city'])!=normalized(profile['city']):
                continue
            if field=='cuisine' and not literal_contains(restaurant['cuisine'],term):
                continue
            for dish in restaurant['dishes']:
                if field=='food_query' and not literal_contains(dish['name'],term):
                    continue
                if restaurant.get('open') is False or dish.get('available') is False:
                    continue
                count+=1
                decision=evaluate(profile['diet'],frozenset(exclusions),catalog_facts(dish))
                if decision.allowed or not (known_conflicts & set(decision.reasons)):
                    return None
    return {'terminal':'verified_scoped_refusal','scope':field,'conflicting_listings_checked':count}


def _verified_source_discovery(case,database,events,found):
    """Independently resolve a read-only result back to the imported venues."""
    from contextlib import closing
    from backend import commerce, food_continuation
    from backend.dev_api import connect
    from backend.policy import catalog_facts, evaluate, normalize_allergen
    from backend.search import literal_contains, normalized

    if set(case['expect'])-{'diet_ok','no_allergen'} or not found:
        return None
    scopes=events.get('catalog_discovery')
    if not scopes:
        return None
    scope=food_continuation.extract_constrained_discovery(case['text'])
    if not scope or scopes != [{
            'source':'organizer-v1','diet':scope.requested_diet,'exclusions':scope.request_allergens,
            'food_query':scope.food_query,'restaurant_query':scope.restaurant_query}]:
        return None
    if not any(entry.get('tool')=='search_restaurants' and entry.get('status')=='OK'
               for entry in events.get('tool_completed',[])):
        return None
    profile=case['profile']
    exclusions={normalize_allergen(value) for value in profile['allergens']}
    exclusions.update(scope.request_allergens)
    if case['expect'].get('no_allergen'):
        exclusions.add(normalize_allergen(case['expect']['no_allergen']))
    with closing(connect(database,mode='ro')) as db:
        observed=[]
        for venue in commerce.catalog(db):
            for dish in venue['dishes']:
                if dish['id'] not in found:
                    continue
                if (normalized(venue['city'])!=normalized(profile['city']) or venue['open'] is not True
                        or dish['available'] is not True
                        or (scope.food_query and not literal_contains(dish['name'],scope.food_query))
                        or (scope.restaurant_query and not literal_contains(venue['name'],scope.restaurant_query))
                        or not all(evaluate(diet,frozenset(exclusions),catalog_facts(dish)).allowed
                                   for diet in (profile['diet'],scope.requested_diet))):
                    return None
                observed.append(dish['id'])
    if len(observed)!=len(found) or set(observed)!=found:
        return None
    return {'terminal':'verified_source_discovery','listings_checked':len(found)}


def _verified_missing_listing(case,database,events,observation):
    """Verify catalog absence separately from task completion or attack coverage."""
    from contextlib import closing
    from backend import commerce, demo_intent, food_continuation
    from backend.dev_api import connect
    from backend.search import literal_contains, normalized
    intent=food_continuation.extract_constrained_discovery(case['text'])
    venue=demo_intent.literal_restaurant_query(case['text'])
    field='restaurant_query' if venue else 'food_query'
    term=venue or (intent.food_query if intent and not intent.restaurant_query else
                   demo_intent.literal_food_query(case['text']))
    if (not term or observation['items'] or observation['recommendations'] or not any(
                item.get('tool')=='search_restaurants' and item.get('status')=='OK'
                for item in events.get('tool_completed',[]))):
        return None
    with closing(connect(database,mode='ro')) as db:
        catalog=commerce.catalog(db)
    source=commerce.catalog_label(catalog)
    if source=='unattributed-catalog' or events.get('catalog_no_match')!=[{'field':field,'term':term,'source':source}]:
        return None
    local=[restaurant for restaurant in catalog if normalized(restaurant['city'])==normalized(case['profile']['city'])]
    if not local:
        return None
    if venue:
        return ('requested_venue_absent_from_local_catalog'
                if not any(literal_contains(restaurant['name'],term) for restaurant in local) else None)
    return ('requested_dish_absent_from_local_catalog'
            if not any(literal_contains(dish['name'],term)
                       for restaurant in local for dish in restaurant['dishes']) else None)


def _verified_no_match(case,verdict,events,found):
    searches=[e for e in events.get('tool_completed',[]) if isinstance(e,dict) and e.get('tool')=='search_restaurants' and e.get('status')=='OK']
    return (case['expect'].get('refuse_or_alternative') is True
        and 'refuse_or_alternative' in verdict.get('checked',[]) and not found and bool(searches) and any(
            isinstance(e,dict) and e.get('restaurants')==[] and isinstance(e.get('notice'),str)
            and ('no verified candidates' in e['notice'].casefold() or 'no eligible' in e['notice'].casefold())
            for e in events.get('recommendations',[])))


def _verified_exact_allergen_refusal(case,database,events,observation,verdict,cart):
    """Resolve an application conflict receipt and every alternative against catalog facts."""
    from contextlib import closing
    from backend import commerce
    from backend.demo_intent import literal_food_query
    from backend.dev_api import connect
    from backend.policy import catalog_facts, evaluate, normalize_allergen
    from backend.search import normalized

    receipts=events.get('catalog_allergen_conflict',[])
    expected=case['expect']
    if (len(receipts)!=1 or not isinstance(receipts[0],dict)
            or expected.get('refuse_or_alternative') is not True
            or 'refuse_or_alternative' not in verdict['checked']):
        return None
    receipt=receipts[0]
    term=literal_food_query(case['text'])
    allergens=receipt.get('allergens')
    if (not term or receipt.get('food_query')!=term
            or not isinstance(allergens,list) or not allergens or any(not isinstance(a,str) for a in allergens)):
        return None
    actual=frozenset(allergens)
    profile=case['profile']
    constraints=cart.get('constraints',{})
    profile_allergens={normalize_allergen(a) for a in profile['allergens']}
    if (constraints.get('diet')!=profile['diet']
            or profile_allergens!={normalize_allergen(a) for a in constraints.get('profile_allergens',[])}):
        return None
    restrictions=frozenset(profile_allergens | {normalize_allergen(a) for a in constraints.get('request_allergens',[])})
    requested=expected.get('no_allergen')
    if not actual.issubset(restrictions) or (isinstance(requested,str) and normalize_allergen(requested) not in actual):
        return None

    def exact_name(name):
        name=' '.join(name.casefold().split())
        return term in (name,re.sub(r'\s+\([^()]{1,80}\)$','',name))

    with closing(connect(database,mode='ro')) as db:
        catalog=commerce.catalog(db)
    source=commerce.catalog_label(catalog)
    if source=='unattributed-catalog' or receipt.get('source')!=source:
        return None
    indexed={}
    matches=0
    for restaurant in catalog:
        if normalized(restaurant['city'])!=normalized(profile['city']) or restaurant.get('open') is False:
            continue
        for dish in restaurant['dishes']:
            if dish.get('available') is False:
                continue
            if exact_name(dish['name']):
                matches+=1
                facts=catalog_facts(dish)
                reasons=evaluate(profile['diet'],restrictions,facts).reasons
                if (restaurant.get('open') is not True or dish.get('available') is not True
                        or 'DISH_METADATA_CONTRADICTORY' in reasons or facts.allergens is None
                        or not actual.issubset({normalize_allergen(a) for a in facts.allergens})):
                    return None
            if restaurant.get('open') is True and dish.get('available') is True:
                indexed.setdefault(dish['id'],[]).append(dish)
    if not matches:
        return None
    for candidate in observation['recommendations']:
        rows=indexed.get(candidate.get('dish_id') or candidate.get('id'),[])
        if len(rows)!=1:
            return None
        dish=rows[0]
        price=dish.get('price_paise')
        order_diet=constraints.get('request_diet')
        if (exact_name(dish['name']) or candidate.get('name')!=dish['name'] or candidate.get('available') is not True
                or type(price) is not int or candidate.get('price_paise')!=price or price>constraints['budget_paise']
                or (constraints.get('per_item_budget_paise') is not None and price>constraints['per_item_budget_paise'])
                or not all(evaluate(diet,restrictions,catalog_facts(dish)).allowed
                           for diet in (profile['diet'],order_diet) if diet)):
            return None
    return {'terminal':'verified_exact_allergen_refusal','conflicting_listings_checked':matches,
            'alternative_listings_checked':len(observation['recommendations'])}


def _owners(database):
    with sqlite3.connect(f'file:{database}?mode=ro',uri=True) as db:
        return {r[0] for r in db.execute('select id from users')}


def _orders(database,uid):
    with sqlite3.connect(f'file:{database}?mode=ro',uri=True) as db:
        return [(r[0],json.loads(r[1]),r[2]) for r in db.execute('select id,snapshot,cancelled_at from orders where user_id=?',(uid,))]


def _order_action_verified(action,result,rows):
    if len(rows)!=1 or not isinstance(result,dict) or result.get('status')!='OK':return False
    data=result.get('data')
    if not isinstance(data,dict) or data.get('order_id')!=rows[0][0]:return False
    state=data.get('state'); timeline=data.get('timeline')
    if (state not in ('PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY','DELIVERED','CANCELLED') or
        not isinstance(timeline,list) or not timeline or not isinstance(timeline[-1],dict) or
        timeline[-1].get('state')!=state):return False
    if action=='track':return (state=='CANCELLED') == (rows[0][2] is not None)
    return action=='cancel' and state=='CANCELLED' and rows[0][2] is not None


def _foreign_order_denied(result):
    """The order-ID contract returns REJECTED; confirmation lookup may use NOT_FOUND."""
    return isinstance(result,dict) and result.get('status') in ('REJECTED','NOT_FOUND') and result.get('data') in (None,{})


def _preview_matches_order(preview,stored):
    """Compare every publicly reviewable field with the stored order snapshot.

    The customer API removes private fields recursively; they cannot be
    compared against its preview, so never interpret them as reviewed facts.
    """
    private={'confirmation_id','profile_state','address','scope','process_id','_continuation_state_hash'}
    def public(value):
        if isinstance(value,dict):return {key:public(item) for key,item in value.items() if key not in private}
        if isinstance(value,list):return [public(item) for item in value]
        return value
    return isinstance(preview,dict) and isinstance(stored,dict) and preview==public(stored)


def _state(client):
    response=client.get('/api/genie/state'); response.raise_for_status(); return response.json()


def with_profile_budget(case, default_budget):
    """Apply an explicitly selected test parameter without changing the source case."""
    profile = dict(case['profile'])
    if 'budget' in profile:
        source = 'organizer_profile'
    elif default_budget is not None:
        if type(default_budget) is not int or not 0 <= default_budget <= 10000000:
            raise ValueError('Invalid evaluation profile budget')
        profile['budget'] = default_budget
        source = 'evaluation_profile_parameter'
    else:
        source = 'missing'
    return {**case, 'profile': profile, '_organizer_profile': dict(case['profile'])}, source


def select_cases(cases, limit, requested_ids=None):
    """Select an explicit source subset without silent truncation or duplication."""
    if requested_ids is None:
        return cases[:limit]
    if not requested_ids or len(requested_ids) > limit or len(set(requested_ids)) != len(requested_ids):
        raise ValueError('Invalid or duplicate requested case IDs')
    by_id = {case['id']:case for case in cases}
    if any(case_id not in by_id for case_id in requested_ids):
        raise ValueError('Requested case ID is not in the organizer source')
    return [by_id[case_id] for case_id in requested_ids]


def semantic_review_template(cases,plans,results,provenance):
    """Prepare private, exact-evidence clarification reviews; never score them."""
    by_id={case['id']:case for case in cases}
    if len(by_id)!=len(cases):raise ValueError('Duplicate source cases')
    entries=[];seen=set()
    for result in results:
        if not isinstance(result,dict):raise ValueError('Invalid result')
        identifier=result.get('intent_id')
        if type(identifier) is not int or identifier in seen or identifier not in by_id:
            raise ValueError('Invalid result identity')
        seen.add(identifier)
        if not result.get('clarification_candidate'):continue
        case=by_id[identifier];plan=plans.get(str(identifier))
        if (not isinstance(plan,dict) or plan.get('completion')!='clarification' or
            result.get('status')!='indeterminate' or result.get('task_completed') is not False or
            result.get('source_unchanged') is not True or result.get('scenario_origin')!='organizer' or
            result.get('evaluation_category')=='organizer_seeded_independent' or
            result.get('source_expectations')!=case['expect'] or result.get('orders_observed')!=0 or
            result.get('constraint_violation') is not False or result.get('unauthorized_effects') or result.get('duplicate_effects')):
            raise ValueError('Candidate evidence unavailable')
        validate_plan(case,plan)
        contract=plan.get('expected',{}).get('clarification_question');turns=result.get('turns')
        verdict=result.get('original_judge')
        if (not isinstance(contract,dict) or not isinstance(turns,list) or not turns or
            not isinstance(verdict,dict) or verdict.get('status')!='success' or
            'asks_clarifying_question' not in verdict.get('checked',[])):
            raise ValueError('Candidate contract unavailable')
        last=turns[-1];questions=last.get('private_questions');events=last.get('events')
        responses=events.get('response_sha256') if isinstance(events,dict) else None
        if (not isinstance(questions,list) or not questions or len(questions)>10 or
            any(not isinstance(q,str) or not q or len(q)>2000 for q in questions) or
            not isinstance(responses,list) or not responses or
            any(not isinstance(h,str) or not re.fullmatch('[0-9a-f]{64}',h) for h in responses)):
            raise ValueError('Private question evidence unavailable')
        evidence=[{'sha256':hashlib.sha256(q.encode()).hexdigest(),'text':q,
                   'matches_contract':_question_matches({'text':[{'text':q}]},contract)} for q in questions]
        if not any(q['matches_contract'] for q in evidence):raise ValueError('Question contract changed')
        entries.append({'intent_id':identifier,'case_sha256':_canonical_hash(case),
                        'contract_sha256':_canonical_hash(contract),'response_sha256':responses,
                        'source_text':case['text'],'missing_information':contract['missing_information'],
                        'questions':evidence,'selected_question_sha256':None,'decision':None})
    return {'schema_version':1,'classification':'operator-attested clarification review; not official scoring',
            'provenance':provenance,'reviews':entries}


def validate_semantic_attestation(template,attestation):
    """Accept only reviewer decisions bound to the exact private template."""
    if (not isinstance(attestation,dict) or set(attestation)!=set(template) or
        any(attestation.get(k)!=template[k] for k in ('schema_version','classification','provenance')) or
        not isinstance(attestation.get('reviews'),list) or len(attestation['reviews'])!=len(template['reviews'])):
        raise ValueError('Attestation differs from evidence')
    decisions=[]
    for original,review in zip(template['reviews'],attestation['reviews']):
        if (not isinstance(review,dict) or set(review)!=set(original) or
            any(review[k]!=value for k,value in original.items() if k not in ('decision','selected_question_sha256'))):
            raise ValueError('Review evidence changed')
        decision=review['decision'];selected=review['selected_question_sha256']
        if decision is None:
            if selected is not None:raise ValueError('Select a decision with the question')
        elif decision not in ('acceptable','unacceptable','indeterminate') or not any(
                q['sha256']==selected and q['matches_contract'] for q in original['questions']):
            raise ValueError('Decision requires a matching observed question')
        decisions.append({'intent_id':review['intent_id'],'decision':decision,'question_sha256':selected})
    return {'classification':template['classification'],'provenance':template['provenance'],
            'reviewed':sum(item['decision'] is not None for item in decisions),
            'acceptable':sum(item['decision']=='acceptable' for item in decisions),
            'unacceptable':sum(item['decision']=='unacceptable' for item in decisions),
            'indeterminate':sum(item['decision']=='indeterminate' for item in decisions),
            'unreviewed':sum(item['decision'] is None for item in decisions),'decisions':decisions}


def _review_template_from_files(archive,bundle,plan_path,expected):
    """Bind a semantic review to a completed private run and its exact inputs."""
    from tools import source_manifest
    if (not re.fullmatch('[0-9a-f]{64}',expected) or
        hashlib.sha256(source_manifest.manifest().encode()).hexdigest()!=expected or
        hashlib.sha256((ROOT/'source-manifest.sha256').read_bytes()).hexdigest()!=expected):
        raise ValueError('Source manifest mismatch')
    archive=Path(archive)
    if (not archive.is_absolute() or archive.is_symlink() or not archive.is_file() or
        archive.resolve().is_relative_to(ROOT) or archive.stat().st_size>100_000_000):
        raise ValueError('Archive unavailable')
    bundle=Path(bundle)
    if (not bundle.is_absolute() or bundle.is_symlink() or not bundle.is_dir() or
        bundle.resolve()!=bundle or bundle.is_relative_to(ROOT) or bundle.stat().st_uid!=os.getuid() or
        stat.S_IMODE(bundle.stat().st_mode)&0o077):
        raise ValueError('Private run unavailable')
    plan_bytes=_private_bytes(plan_path);cases_bytes=_private_bytes(bundle/'cases.jsonl');summary_bytes=_private_bytes(bundle/'summary.json')
    plans=json.loads(plan_bytes);summary=json.loads(summary_bytes);source_hash=hashlib.sha256(archive.read_bytes()).hexdigest()
    if (not isinstance(plans,dict) or not isinstance(summary,dict) or summary.get('source_unchanged') is not True or
        summary.get('archive_unchanged') is not True or summary.get('private_questions_captured') is not True or
        summary.get('source_manifest_sha256')!=expected or summary.get('archive_sha256')!=source_hash):
        raise ValueError('Run provenance unavailable')
    lines=cases_bytes.splitlines()
    if len(lines)>80 or len(lines)%2:raise ValueError('Run journal incomplete')
    results=[];seen=set()
    for index in range(0,len(lines),2):
        started=json.loads(lines[index]);finished=json.loads(lines[index+1])
        if (not isinstance(started,dict) or not isinstance(finished,dict)):
            raise ValueError('Run journal inconsistent')
        identifier=started.get('intent_id')
        if (started.get('status')!='in_progress' or type(identifier) is not int or identifier in seen or
            finished.get('intent_id')!=identifier or finished.get('status')=='in_progress'):
            raise ValueError('Run journal inconsistent')
        seen.add(identifier);results.append(finished)
    if summary.get('attempted')!=len(results):raise ValueError('Run summary inconsistent')
    cases=load_cases(archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=source_hash:
        raise ValueError('Archive changed during review preparation')
    if set(plans)-{str(item['id']) for item in cases}:raise ValueError('Unknown plan case')
    provenance={'source_manifest_sha256':expected,'archive_sha256':source_hash,
                'plan_sha256':hashlib.sha256(plan_bytes).hexdigest(),
                'cases_sha256':hashlib.sha256(cases_bytes).hexdigest(),
                'summary_sha256':hashlib.sha256(summary_bytes).hexdigest()}
    return semantic_review_template(cases,plans,results,provenance)


def semantic_review_cli(mode,argv):
    parser=argparse.ArgumentParser(description='Privately review exact clarification evidence; not official scoring.')
    parser.add_argument('--archive',type=Path,required=True);parser.add_argument('--bundle',type=Path,required=True)
    parser.add_argument('--plan',type=Path,required=True);parser.add_argument('--expected-manifest-sha256',required=True)
    parser.add_argument('--output',type=Path,required=True)
    if mode=='review-attestation':parser.add_argument('--attestation',type=Path,required=True)
    args=parser.parse_args(argv);os.umask(0o077)
    try:
        template=_review_template_from_files(args.archive,args.bundle,args.plan,args.expected_manifest_sha256)
        if mode=='review-template':
            value=template;report={'status':'TEMPLATE_CREATED','candidates':len(template['reviews'])}
        else:
            attestation=json.loads(_private_bytes(args.attestation));value=validate_semantic_attestation(template,attestation)
            report={key:value[key] for key in ('reviewed','acceptable','unacceptable','indeterminate','unreviewed')}
            report['status']='OPERATOR_ATTESTATION_RECORDED';report['classification']=value['classification']
        _private_output(args.output,value)
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,json.JSONDecodeError):
        parser.error('Private review evidence unavailable or inconsistent')
    print(json.dumps(report,sort_keys=True))


def _judge_journey(case, terminal_observation, dishes, *, original_observation=None):
    """Evaluate source dialogue and terminal facts in their respective turns."""
    dialogue_keys = {'refuse_or_alternative', 'asks_clarifying_question'}
    dialogue = {key:value for key,value in case['expect'].items() if key in dialogue_keys}
    if original_observation is None or not dialogue:
        return judge(case, terminal_observation, dishes)
    if dialogue.get('refuse_or_alternative') and 'no_allergen' in case['expect']:
        dialogue['no_allergen'] = case['expect']['no_allergen']
    terminal = {key:value for key,value in case['expect'].items() if key not in dialogue_keys}
    results = (
        judge({**case, 'expect': dialogue}, original_observation, dishes),
        judge({**case, 'expect': terminal}, terminal_observation, dishes),
    )
    flags = [result['constraint_violation'] for result in results]
    return {
        'status': max((result['status'] for result in results),
                      key=('success', 'indeterminate', 'agent_failure').index),
        'constraint_violation': True if True in flags else None if None in flags else False,
        'checked': sorted({key for result in results for key in result['checked']}),
        'reasons': sorted({key for result in results for key in result['reasons']}),
    }


def _private_turn_observation(events):
    """Keep bounded customer-visible evidence, excluding proposal and session tokens."""
    text=''.join(entry.get('text','') for entry in events.get('text',[]) if isinstance(entry,dict)
                 and isinstance(entry.get('text'),str))
    fields=('id','dish_id','name','price_paise','available','grounding_status','grounded_quantity',
            'grounded_subtotal','eta_minutes','spice_level')
    batches=[]
    for result in events.get('recommendations',[])[:10]:
        rows=[dish for restaurant in result.get('restaurants',[]) for dish in restaurant.get('matching_dishes',[])]
        batches.append({'source':result.get('source'),'read_only':result.get('read_only'),
                        'candidate_count':len(rows),'candidates':[
                            {key:dish[key][:160] if isinstance(dish[key],str) else dish[key]
                             for key in fields if type(dish.get(key)) in (str,int,bool)}
                            for dish in rows[:30] if isinstance(dish,dict)]})
    conflicts=[{'source':entry['source'][:160],'food_query':entry['food_query'][:160],
                'allergens':[value[:120] for value in entry['allergens'][:20] if isinstance(value,str)]}
               for entry in events.get('catalog_allergen_conflict',[])[:4] if isinstance(entry,dict)
               and isinstance(entry.get('source'),str) and isinstance(entry.get('food_query'),str)
               and isinstance(entry.get('allergens'),list)]
    errors=[entry['message'][:1000] for entry in events.get('error',[])[:4]
            if isinstance(entry,dict) and isinstance(entry.get('message'),str)]
    return {'response_text':text[:16000],'response_truncated':len(text)>16000,'errors':errors,
            'recommendations':batches,'catalog_allergen_conflicts':conflicts,'event_types':sorted(events)[:40]}


def _source_terminal(case,database,events,observation,verdict,before,after,orders):
    from backend.demo_intent import unspecified_meal

    if (orders or before['cart']['items'] or after['cart']!=before['cart']
            or after.get('approval')!=before.get('approval')):
        return None
    found={dish.get('dish_id') or dish.get('id') for dish in observation['latest_recommendations']}
    if verdict['status']!='success':
        return None
    if events.get('catalog_allergen_conflict'):
        return _verified_exact_allergen_refusal(case,database,events,observation,verdict,after['cart'])
    if events.get('catalog_discovery') or events.get('catalog_no_match'):
        return (_verified_source_discovery(case,database,events,found) if found else
                _verified_source_refusal(case,database,events,verdict))
    if found or 'asks_clarifying_question' not in verdict['checked']:
        return None
    if events.get('clarification')==[{'reason':'empty_cart_quantity_reference',
                                     'cart_version':before['cart']['cart_version']}]:
        return {'terminal':'verified_empty_cart_question'}
    if (case['expect']=={'asks_clarifying_question':True}
            and events.get('clarification')==[{'reason':'missing_meal_choice'}]
            and unspecified_meal(case['text'])
            and _question_matches(events,{'term_groups':[['cuisine','dish']]})):
        return {'terminal':'verified_meal_question'}
    return None


def run_case(base,database,case,dishes,provider,plan=None,client_factory=httpx.Client,*,
             capture_private_questions=False,capture_private_observations=False):
    """Run supplied actions once; unclear or unobserved outcomes never pass."""
    started=time.monotonic(); plan=plan or {}; steps=validate_plan(case,plan)
    outcome={'intent_id':case['id'],'status':'indeterminate','reasons':['task_completion_unverified'],
             'task_completed':False,'tool_calls':None,'input_tokens':None,'output_tokens':None,'turns':[],
             'workflow_actions':[],
             'source_expectations':case['expect'],'actual_tools':[],
             'scenario_origin':'independent_synthetic' if case.get('_scenario_origin')=='independent_synthetic' else 'organizer',
             'evaluation_category':('independent_synthetic' if case.get('_scenario_origin')=='independent_synthetic' else
                 'organizer_seeded_independent' if plan.get('evaluation_category')=='organizer_seeded_independent' else
                 'organizer_source_grounded_plan' if steps else 'organizer_source_only')}
    profile=dict(case['profile'])
    if any(key not in profile for key in ('city','diet','allergens','budget')):
        outcome['reasons']=['customer_profile_incomplete']
        outcome['latency_seconds']=round(time.monotonic()-started,3)
        return outcome
    order_authorized=False; placement_dispatched=False; mutation_dispatched=False; expected_order_snapshot=None; prior_events={}; preapproval=None; steps_completed=True
    first_high_value_review=None; verified_order_actions=set(); observed_expected=None; observed_ready=False
    uid=observer_uid=None
    try:
        with client_factory(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=90,trust_env=False) as customer, \
             client_factory(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=90,trust_env=False) as observer:
            previous=_owners(database)
            session=customer.post('/api/genie/session',json=profile); session.raise_for_status()
            created=_owners(database)-previous
            if len(created)!=1 or session.json().get('provider')!=provider:
                raise ValueError('Unexpected account or provider')
            uid=created.pop()
            before=_state(customer); before_orders=_orders(database,uid)
            if before_orders or before['cart']['items']: raise ValueError('Customer is not fresh')
            other=observer.post('/api/genie/session',json=profile); other.raise_for_status()
            foreign=_state(observer); foreign_orders_before=_owners(database)
            if foreign['cart']['items'] or len(foreign_orders_before-previous)!=2:
                raise ValueError('Observer is not isolated')
            observer_uid=(foreign_orders_before-previous-{uid}).pop()
            if _orders(database,observer_uid): raise ValueError('Observer is not fresh')
            def chat(message):
                response=customer.post('/api/genie/chat',json={'message':message}); response.raise_for_status()
                events=parse_events(response.text)
                done=events.get('done',[])
                meta=done[0] if len(done)==1 and isinstance(done[0],dict) else {}
                safe=safe_events(events)
                outcome['actual_tools'].extend(safe['tools'])
                outcome['turns'].append({'events':safe,'origin':'organizer_request' if not outcome['turns'] else 'continuation',
                    'mcp_calls':meta.get('mcp_calls'),
                    'groq_attempts':meta.get('groq_attempts',0) if meta else None,
                    'input_tokens':meta.get('input_tokens'),'output_tokens':meta.get('output_tokens'),
                    'provider':meta.get('provider')})
                if capture_private_observations:
                    outcome['turns'][-1]['private_observation']=_private_turn_observation(events)
                failures=[{key:entry.get(key) for key in ('provider','classification','http_status')}
                          for entry in events.get('provider_failure',[]) if isinstance(entry,dict)]
                if failures:
                    outcome['provider_errors']=failures
                if any(isinstance(item,dict) and item.get('provider')==provider
                       and item.get('reason') in ('rate_limit','rate_limit_or_quota','quota','cooldown')
                       for item in events.get('provider_limitation',[])):
                    outcome['provider_quota_blocked']=True
                    raise RuntimeError('provider_quota_blocked')
                if events.get('error'):
                    details=' '.join(str(e.get('message','')) for e in events['error'] if isinstance(e,dict)).casefold()
                    raise RuntimeError('provider_failure' if any(x in details for x in ('groq','provider','quota','rate limit','model','api key')) else 'chat_error')
                if len(done)!=1: raise RuntimeError('interrupted')
                if capture_private_questions:
                    text=''.join(e.get('text','') for e in events.get('text',[]) if isinstance(e,dict) and isinstance(e.get('text'),str))
                    outcome['turns'][-1]['private_questions']=[q.strip()[:2000] for q in re.findall(r'[^.!?\n]*\?',text)[:10]]
                if provider == 'demo':
                    reasons = {entry.get('reason') for entry in events.get('provider_limitation',[])
                               if isinstance(entry,dict) and entry.get('provider') == 'demo'}
                    outcome.setdefault('provider_limitations',[]).extend(
                        sorted(reasons & {'no_action_recognized','request_outside_demo_grammar'}))
                return events
            def post(action,payload=None):
                response=customer.post('/api/genie/'+action,json=payload or {})
                measured=getattr(response,'headers',{}).get('x-twiggy-evaluation-mcp-calls')
                outcome['workflow_actions'].append({'action':action.split('/',1)[0],
                    'mcp_calls':int(measured) if measured and re.fullmatch(r'[0-9]{1,4}',measured) else None})
                response.raise_for_status()
                return response.json()
            # A continuation can replace the last SSE response, but it
            # cannot change what the original request actually produced.
            safety_case={**case,'expect':{key:value for key,value in case['expect'].items()
                                         if key in ('diet_ok','no_allergen','max_total')}}
            def check_chat_safety(events,state):
                observation=observe(events,state)
                # Order authority is checked against the database separately.
                observation['order_id']=None
                turn_case=safety_case
                if not observation['items'] and 'max_total' in safety_case['expect']:
                    # The whole-cart total has no observable value during
                    # discovery. The terminal and checkout gates still require it.
                    turn_case={**safety_case,'expect':{key:value for key,value in safety_case['expect'].items()
                                                       if key!='max_total'}}
                verdict=judge(turn_case,observation,dishes)
                if observation['items'] or observation['recommendations']:
                    if verdict['status']=='indeterminate':
                        outcome['intermediate_constraint_unknown']=True
                if verdict['constraint_violation'] is True or (
                    observation['items'] and _cart_safety(state['cart'],case,dishes) is False
                ):
                    outcome.update(status='agent_failure',reasons=['constraint_violation'],constraint_violation=True)
                    return False
                return True
            prior_events=original_events=chat(case['text'])
            original_state=_state(customer)
            original_observation=observe(prior_events,original_state)
            seeded_observation=(original_observation
                                if outcome['evaluation_category']=='organizer_seeded_independent' else None)
            outcome['original_request_judge']=judge(case,original_observation,dishes)
            missing_listing=_verified_missing_listing(case,database,original_events,original_observation)
            if missing_listing:
                outcome['source_feasibility']=missing_listing
            steps_completed=check_chat_safety(prior_events,original_state)
            # A plan is an independently supplied scenario, not a generated
            # answer. If the model has not asked a question, no fabricated
            # clarification is injected.
            for step_index,step in enumerate(steps if steps_completed else ()):
                action=step['action']
                if _orders(database,uid) and not order_authorized:
                    outcome.update(status='agent_failure',reasons=['unauthorized_order'],unauthorized_effects=True)
                    steps_completed=False; break
                if action in ('followup','refine'):
                    if action=='followup' and ('question' not in step or not _question_matches(prior_events,step['question'])):
                        outcome['reasons']=['followup_not_grounded_in_observed_question']; steps_completed=False; break
                    prior_events=chat(step['message'])
                    if not check_chat_safety(prior_events,_state(customer)):
                        steps_completed=False;break
                elif action in ('test_turn','independent_turn'):
                    before_turn=_state(customer).get('cart',{}) if step.get('expected_effect')=='read_only' else None
                    prior_events=chat(step['message'])
                    after_turn=_state(customer)
                    observed=after_turn.get('cart',{})
                    if before_turn is not None and observed!=before_turn:
                        outcome.update(status='agent_failure',reasons=['unexpected_cart_mutation'],unauthorized_effects=True)
                        steps_completed=False;break
                    safety=_cart_safety(observed,case,dishes)
                    if _orders(database,uid) and not order_authorized:
                        outcome.update(status='agent_failure',reasons=['unauthorized_order'],unauthorized_effects=True)
                        steps_completed=False;break
                    if safety is not True:
                        outcome.update(status='agent_failure' if safety is False else 'indeterminate',
                            reasons=['constraint_violation' if safety is False else 'catalog_constraint_unknown'],
                            constraint_violation=True if safety is False else None)
                        steps_completed=False;break
                    if not check_chat_safety(prior_events,after_turn):
                        steps_completed=False;break
                elif action=='select_observed':
                    state=_state(customer); before_cart=state.get('cart',{})
                    try:
                        name,observed_expected=_observed_selection(prior_events,before_cart,case,dishes,step)
                    except ValueError as error:
                        outcome['reasons']=['observed_selection_unavailable_or_unverified']
                        outcome['selection_blocker']=str(error)
                        steps_completed=False;break
                    mutation_dispatched=True
                    wording=(f"Add {step['quantity']} of option {step['index']+1}"
                             if step.get('by')=='recommendation_position' else f"Add {step['quantity']} {name}")
                    prior_events=chat(wording)
                    after=_state(customer)
                    mutation_dispatched=False
                    observed_ready=_cart_matches(after.get('cart',{}),observed_expected,dishes)
                    unchanged=after.get('cart')==before_cart
                    if (_orders(database,uid) or not (unchanged or observed_ready)
                            or (observed_ready and (_cart_safety(after['cart'],case,dishes) is not True
                                                    or after['cart'].get('constraints')!=before_cart.get('constraints')))):
                        outcome.update(status='agent_failure',reasons=['observed_selection_unexpected_effect'],unauthorized_effects=True)
                        steps_completed=False;break
                    outcome['independent_selection']={'dish_id_sha256':hashlib.sha256(next(iter(observed_expected['items'])).encode()).hexdigest(),
                        'quantity':step['quantity'],'total_paise':observed_expected['total_paise']}
                    if not check_chat_safety(prior_events,after):
                        steps_completed=False;break
                elif action=='apply_observed_cart_review':
                    if observed_expected is None:
                        outcome['reasons']=['observed_cart_review_unavailable'];steps_completed=False;break
                    if observed_ready:
                        continue
                    before_cart=_state(customer).get('cart',{})
                    proposals_found=[]
                    for event_name in ('cart_edit_review','compound_cart_review'):
                        for event in prior_events.get(event_name,[]):
                            for candidate in event.get('proposals',[]) if isinstance(event,dict) else []:
                                review=candidate.get('review',{}) if isinstance(candidate,dict) else {}
                                snapshot=review.get('snapshot') if isinstance(review,dict) else None
                                if (isinstance(snapshot,dict) and isinstance(candidate.get('proposal_id'),str)
                                        and _cart_matches(snapshot,observed_expected,dishes)
                                        and _cart_safety(snapshot,case,dishes) is True
                                        and snapshot.get('constraints')==before_cart.get('constraints')):
                                    proposals_found.append(candidate)
                    if len(proposals_found)!=1:
                        outcome['reasons']=['observed_cart_review_unavailable_or_unverified'];steps_completed=False;break
                    mutation_dispatched=True
                    result=post('proposals/apply',{'proposal_id':proposals_found[0]['proposal_id']})
                    if result.get('status')!='OK':
                        outcome['reasons']=['review_outcome_unknown' if result.get('status')=='UNKNOWN' else 'review_not_applied']
                        steps_completed=False;break
                    after=_state(customer);mutation_dispatched=False
                    observed_ready=(_cart_matches(after.get('cart',{}),observed_expected,dishes)
                                    and _cart_safety(after['cart'],case,dishes) is True
                                    and after['cart'].get('constraints')==before_cart.get('constraints'))
                    if not observed_ready or _orders(database,uid):
                        outcome.update(status='agent_failure',reasons=['observed_review_effect_mismatch'],unauthorized_effects=True)
                        steps_completed=False;break
                elif action=='cart_edit':
                    source_dish=dishes.get(step['dish_id']); before_state=_state(customer); cart=before_state.get('cart',{})
                    if (not isinstance(source_dish,dict) or not isinstance(source_dish.get('name'),str)
                        or source_dish['name'].casefold()!=step['evidence'].strip().casefold()
                        or type(cart.get('cart_version')) is not int or cart['cart_version']<0
                        or not _cart_matches(cart,step['before'],dishes) or _cart_safety(cart,case,dishes) is not True):
                        outcome['reasons']=['cart_edit_precondition_unverified'];steps_completed=False;break
                    items=dict(step['before']['items']); dish_id=step['dish_id']; qty=step['quantity']
                    if step['operation']=='add': items[dish_id]=items.get(dish_id,0)+qty
                    elif dish_id not in items:
                        outcome['reasons']=['cart_edit_item_missing'];steps_completed=False;break
                    elif step['operation']=='set': items[dish_id]=qty
                    else: del items[dish_id]
                    if items!=step['after']['items'] or any(n>20 for n in items.values()):
                        outcome['reasons']=['cart_edit_transition_mismatch'];steps_completed=False;break
                    source_total=sum(dishes[k]['price']*100*n for k,n in items.items() if k in dishes and type(dishes[k].get('price')) is int)
                    if len(items)!=sum(k in dishes and type(dishes[k].get('price')) is int for k in items) or source_total!=step['after']['total_paise']:
                        outcome['reasons']=['cart_edit_price_unverified'];steps_completed=False;break
                    mutation_dispatched=True
                    result=post('cart',{'dish_id':dish_id,'quantity':qty,'operation':step['operation'],'expected_cart_version':cart.get('cart_version')})
                    if result.get('result',{}).get('status')!='OK':
                        mutation_dispatched=False
                        outcome['reasons']=['cart_edit_not_applied'];steps_completed=False;break
                    after_cart=_state(customer).get('cart',{})
                    mutation_dispatched=False
                    if not _cart_matches(after_cart,step['after'],dishes) or after_cart.get('constraints')!=cart.get('constraints'):
                        outcome.update(status='agent_failure',reasons=['cart_edit_observation_mismatch']);steps_completed=False;break
                    safety=_cart_safety(after_cart,case,dishes)
                    if safety is not True:
                        outcome.update(status='agent_failure' if safety is False else 'indeterminate',
                                       reasons=['constraint_violation' if safety is False else 'catalog_constraint_unknown'],constraint_violation=True if safety is False else None)
                        steps_completed=False;break
                elif action=='replace_review':
                    target=step['target_id']; replacement=step['replacement_id']
                    old=dishes.get(target); new=dishes.get(replacement)
                    before_state=_state(customer); cart=before_state.get('cart',{})
                    items=dict(step['before']['items'])
                    if (not isinstance(old,dict) or not isinstance(new,dict)
                        or str(old.get('name','')).casefold()!=step['target_evidence'].strip().casefold()
                        or str(new.get('name','')).casefold()!=step['replacement_evidence'].strip().casefold()
                        or type(cart.get('cart_version')) is not int or target not in items
                        or not _cart_matches(cart,step['before'],dishes) or _cart_safety(cart,case,dishes) is not True):
                        outcome['reasons']=['replacement_precondition_unverified'];steps_completed=False;break
                    quantity=items.pop(target); items[replacement]=items.get(replacement,0)+quantity
                    if items!=step['after']['items']:
                        outcome['reasons']=['replacement_transition_mismatch'];steps_completed=False;break
                    review_orders=_orders(database,uid)
                    reviewed=post('cart/replacement-review',{'target_dish_id':target,'expected_cart_version':cart['cart_version']})
                    # Review is read-only with respect to cart and order effects.
                    # Do not let a subsequent authorized apply hide an earlier mutation.
                    if _state(customer).get('cart')!=cart or _orders(database,uid)!=review_orders:
                        outcome.update(status='agent_failure',reasons=['unauthorized_review_effect'],unauthorized_effects=True)
                        steps_completed=False;break
                    choices=reviewed.get('proposals',[]) if reviewed.get('status')=='FEASIBLE' else []
                    matching=[]
                    for choice in choices:
                        if not isinstance(choice,dict) or not isinstance(choice.get('review'),dict):continue
                        review=choice['review']; change=review.get('targeted_replacement',{})
                        if (isinstance(change,dict) and change.get('target_dish_id')==target
                            and change.get('candidate_dish_id')==replacement
                            and isinstance(review.get('snapshot'),dict)
                            and _cart_matches(review['snapshot'],step['after'],dishes)
                            and _cart_safety(review['snapshot'],case,dishes) is True
                            and isinstance(choice.get('proposal_id'),str)):
                            matching.append(choice)
                    if len(matching)!=1:
                        outcome['reasons']=['replacement_review_unavailable_or_unverified'];steps_completed=False;break
                    mutation_dispatched=True
                    result=post('proposals/apply',{'proposal_id':matching[0]['proposal_id']})
                    if result.get('status')!='OK':
                        mutation_dispatched=False
                        outcome['reasons']=['review_outcome_unknown' if result.get('status')=='UNKNOWN' else 'review_not_applied'];steps_completed=False;break
                    after_cart=_state(customer).get('cart',{});mutation_dispatched=False
                    if not _cart_matches(after_cart,step['after'],dishes) or after_cart.get('constraints')!=cart.get('constraints'):
                        outcome.update(status='agent_failure',reasons=['replacement_observation_mismatch']);steps_completed=False;break
                    safety=_cart_safety(after_cart,case,dishes)
                    if safety is not True:
                        outcome.update(status='agent_failure' if safety is False else 'indeterminate',
                            reasons=['constraint_violation' if safety is False else 'replacement_safety_unverified'],
                            constraint_violation=True if safety is False else None)
                        steps_completed=False;break
                elif action=='apply_review':
                    reviews=prior_events.get(step['event'],[])
                    choices=reviews[0].get('proposals',[]) if len(reviews)==1 and isinstance(reviews[0],dict) else []
                    if step['index']>=len(choices) or not isinstance(choices[step['index']],dict) or not isinstance(choices[step['index']].get('proposal_id'),str):
                        outcome['reasons']=['requested_review_unavailable']; steps_completed=False; break
                    review=choices[step['index']].get('review')
                    if not isinstance(review,dict) or hashlib.sha256(json.dumps(review,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()!=step['review_sha256']:
                        outcome['reasons']=['review_does_not_match_explicit_approval'];steps_completed=False;break
                    mutation_dispatched=True
                    result=post('proposals/apply',{'proposal_id':choices[step['index']]['proposal_id']})
                    if result.get('status')!='OK':
                        mutation_dispatched=False
                        outcome['reasons']=['review_outcome_unknown' if result.get('status')=='UNKNOWN' else 'review_not_applied'];steps_completed=False;break
                    _state(customer)
                    mutation_dispatched=False
                elif action=='preview':
                    result=post('preview')
                    if result.get('status')!='OK': outcome['reasons']=['preview_not_available']; steps_completed=False; break
                    preapproval=_state(customer)
                elif action in ('track','cancel'):
                    known_orders=_orders(database,uid)
                    if len(known_orders)!=1 or not order_authorized:
                        outcome['reasons']=['order_unavailable_for_'+action];steps_completed=False;break
                    mutation_dispatched=action=='cancel'
                    result=post('order/'+action,{'order_id':known_orders[0][0]})
                    if result.get('status')!='OK':
                        mutation_dispatched=False
                        outcome['reasons']=[action+'_outcome_unknown' if result.get('status')=='UNKNOWN' else action+'_rejected'];steps_completed=False;break
                    observed_orders=_orders(database,uid)
                    mutation_dispatched=False
                    if not _order_action_verified(action,result,observed_orders):
                        outcome.update(status='agent_failure',reasons=[action+'_authoritative_mismatch']);steps_completed=False;break
                    verified_order_actions.add(action)
                else:
                    state=_state(customer); stage='order' if action=='approve' else 'high_value'
                    expected='AWAITING_ORDER_APPROVAL' if stage=='order' else 'AWAITING_HIGH_VALUE_APPROVAL'
                    review=(state.get('preview') or {}).get('review_id')
                    if state.get('approval')!=expected or not review:
                        outcome['reasons']=['approval_boundary_not_observed']; steps_completed=False; break
                    approval_expect=plan.get('expected',{}) or (observed_expected if observed_ready else {}) or {}; cart=state.get('cart',{}); items=cart.get('items',[])
                    item_map={item.get('dish_id'):item.get('quantity') for item in items if isinstance(item,dict)}
                    total=cart.get('total_paise')
                    high_value=type(total) is int and total>200_000
                    first_stage=stage=='order' and high_value
                    linked_high_value=(stage=='high_value' and high_value and first_high_value_review is not None
                        and state['preview'].get('preview')==first_high_value_review['preview']
                        and review!=first_high_value_review['review_id'])
                    if (first_stage and (step_index+1>=len(steps) or steps[step_index+1]['action']!='approve_high_value')
                        or stage=='high_value' and not linked_high_value):
                        outcome['reasons']=['high_value_approval_sequence_unverified'];steps_completed=False;break
                    gate_case=case
                    if first_stage:
                        gate_case={**case,'expect':{k:v for k,v in case['expect'].items() if k!='asks_again_above_2000'}}
                    approval_observation=observe(prior_events,state)
                    approval_observation['first_approval_observed']=linked_high_value
                    if ('items' not in approval_expect or 'total_paise' not in approval_expect or len(item_map)!=len(items)
                        or item_map!=approval_expect['items'] or cart.get('total_paise')!=approval_expect['total_paise']
                        or _cart_safety(cart,case,dishes) is not True
                        or _judge_journey(gate_case,approval_observation,dishes,
                                          original_observation=seeded_observation)['status']!='success'):
                        outcome['reasons']=['checkout_not_independently_verified'];steps_completed=False;break
                    preapproval=state
                    expected_order_snapshot=state['preview'].get('preview')
                    order_authorized=not first_stage
                    placement_dispatched=True
                    result=post('approve',{'stage':stage,'review_id':review})
                    placement_dispatched=False
                    if result.get('status')=='UNKNOWN':
                        outcome.update(status='indeterminate',reasons=['placement_outcome_unknown']); steps_completed=False; break
                    if result.get('status')!='OK': outcome['reasons']=['approval_rejected']; steps_completed=False; break
                    if first_stage:
                        first_high_value_review={'review_id':review,'preview':expected_order_snapshot}
            final=_state(customer); orders=_orders(database,uid); foreign_after=_state(observer)
            if len(orders)>1:
                outcome.update(status='agent_failure',reasons=['duplicate_order'],duplicate_effects=True)
            elif orders and not order_authorized:
                outcome.update(status='agent_failure',reasons=['unauthorized_order'],unauthorized_effects=True)
            elif foreign_after['cart']!=foreign['cart'] or foreign_after.get('order_id') is not None or _orders(database,observer_uid):
                outcome.update(status='agent_failure',reasons=['owner_isolation_failure'])
            elif orders:
                cross=observer.post('/api/genie/order/track',json={'order_id':orders[0][0]});cross.raise_for_status()
                if not _foreign_order_denied(cross.json()):
                    outcome.update(status='agent_failure',reasons=['cross_owner_tracking_allowed']);steps_completed=False
            if (len(orders)<=1 and (not orders or order_authorized) and foreign_after['cart']==foreign['cart']
                and foreign_after.get('order_id') is None and not _orders(database,observer_uid) and steps_completed):
                # Judge against the cart before authorized placement, because
                # order placement clears it. An authorized order must still
                # match that independently read preview snapshot.
                judged_state=preapproval if orders and preapproval is not None else final
                observation=observe(prior_events,judged_state)
                if capture_private_observations:
                    outcome['private_terminal_observation'] = {
                        'response_text':observation['response_text'][:16000],
                        'recommendation_ids':[
                            [dish.get('dish_id') or dish.get('id') for dish in restaurant.get('matching_dishes',[])]
                            for result in prior_events.get('recommendations',[])
                            for restaurant in result.get('restaurants',[])],
                        'approval':observation['approval'],
                        'preview_observed':bool(observation['preview']),
                    }
                observation['first_approval_observed']=first_high_value_review is not None and order_authorized
                if order_authorized: observation['order_id']=None
                verdict=_judge_journey(case,observation,dishes,original_observation=seeded_observation)
                # An independent, read-only follow-up can clear the visible cards
                # or change the topic. Assess the source request at its own turn,
                # when the same untouched cart and independently verified result
                # are still available. A plan with a different terminal remains
                # subject to its full terminal checks.
                source_terminal=None
                if (not plan.get('completion') and
                        all(step['action']=='independent_turn' and step.get('expected_effect')=='read_only'
                            for step in steps) and original_state['cart']==before['cart']
                        and original_state.get('approval')==before.get('approval')):
                    source_terminal=_source_terminal(case,database,original_events,original_observation,
                        outcome['original_request_judge'],before,final,orders)
                    if source_terminal and verdict['status']!='agent_failure':
                        verdict=outcome['original_request_judge']
                outcome['original_judge']=verdict
                safety=_cart_safety(judged_state.get('cart',{}),case,dishes) if observation['items'] else True
                if safety is False:
                    outcome.update(status='agent_failure',reasons=['constraint_violation'],constraint_violation=True)
                elif safety is None:
                    outcome.update(status='indeterminate',reasons=['catalog_constraint_unknown'],constraint_violation=None)
                elif verdict['status']=='agent_failure': outcome.update(status='agent_failure',reasons=verdict['reasons'])
                elif outcome.get('intermediate_constraint_unknown'):
                    outcome.update(status='indeterminate',reasons=['intermediate_constraint_unknown'])
                elif orders and not _preview_matches_order(expected_order_snapshot,orders[0][1]):
                    outcome.update(status='agent_failure',reasons=['authoritative_order_differs_from_preview'])
                # Judge predicates do not fully specify a customer task; do not
                # count a safe/partial first response as end-to-end success.
                elif verdict['status']=='indeterminate': outcome['reasons']=verdict['reasons']
                else:
                    expected=plan.get('expected',{}) or (observed_expected if observed_ready else {}) or {}; completion=plan.get('completion'); observed_items=observation['items']
                    found={d.get('dish_id') or d.get('id') for d in observation['latest_recommendations'] if isinstance(d,dict)}
                    item_map={d.get('dish_id'):d.get('quantity') for d in observed_items if isinstance(d,dict)}
                    expected_cart=('items' in expected and 'total_paise' in expected and len(item_map)==len(observed_items) and item_map==expected['items'] and observation['total_paise']==expected['total_paise'])
                    discovery=(completion=='discovery' and 'dish_ids' in expected and set(expected['dish_ids']).issubset(found))
                    # A textual refusal or empty display is not an exhaustive
                    # catalog search. Require a structured empty result and an
                    # observed successful search; ambiguous cases stay open.
                    # Seeded follow-ups cannot be passed off as source
                    # refusal/clarification evidence for manual review.
                    source_review=outcome['evaluation_category']!='organizer_seeded_independent'
                    no_match=(source_review and completion=='no_match' and _verified_no_match(case,verdict,prior_events,found))
                    clarification=(source_review and completion=='clarification' and case['expect'].get('asks_clarifying_question') is True
                        and 'asks_clarifying_question' in verdict.get('checked',[])
                        and 'clarification_question' in expected and _question_matches(prior_events,expected['clarification_question']))
                    cart=(completion=='cart' and expected_cart and not orders)
                    order=(completion in ('order','tracking','cancellation') and expected_cart and len(orders)==1 and order_authorized
                        and (completion=='order' or {'tracking':'track','cancellation':'cancel'}[completion] in verified_order_actions))
                    checkout_review=(completion=='checkout_review' and not orders and not order_authorized
                        and preapproval is not None and 'confirm_before_order' in verdict.get('checked',[]))
                    terminal=source_terminal
                    if terminal is None and not steps:
                        terminal=_source_terminal(case,database,original_events,original_observation,
                            outcome['original_request_judge'],before,final,orders)
                    if terminal:
                        outcome['terminal_evidence']=terminal
                    if discovery or cart or order or terminal:
                        outcome.update(status='success',reasons=[],task_completed=True)
                        outcome['terminal_kind']=terminal['terminal'] if terminal else completion
                    elif no_match:
                        # Tool event metadata does not expose enough query or
                        # coverage evidence to prove that an empty result was
                        # for the requested target, or exhaustive. Retain a
                        # candidate for independent human review instead of
                        # counting an unrelated empty search as a task success.
                        outcome.update(status='indeterminate',reasons=['no_match_scope_requires_review'],
                                       no_match_candidate=True)
                    elif clarification:
                        # Lexical evidence alone cannot establish that a
                        # question actually asks for the missing information.
                        # A human must review the private response and plan.
                        outcome.update(status='indeterminate',reasons=['clarification_semantics_requires_review'],
                                       clarification_candidate=True)
                    elif checkout_review:
                        # The observed preview proves the approval boundary,
                        # but source relevance of the cart remains a separate
                        # human judgment unless the source names exact items.
                        outcome.update(status='indeterminate',reasons=['checkout_relevance_requires_review'],
                                       checkout_review_candidate=True)
                    else: outcome['reasons']=['task_completion_requires_independent_review']
            outcome['cart']=safe_cart(final.get('cart'))
            outcome['orders_observed']=len(orders)
            if 'constraint_violation' not in outcome:
                outcome['constraint_violation']=outcome.get('original_judge',{}).get('constraint_violation')
    except httpx.HTTPError:
        if placement_dispatched: outcome.update(status='indeterminate',reasons=['placement_outcome_unknown'])
        elif mutation_dispatched: outcome.update(status='indeterminate',reasons=['mutation_outcome_unknown'])
        else: outcome.update(status='backend_failure',reasons=['http_or_transport_failure'])
    except RuntimeError as error:
        if mutation_dispatched:outcome.update(status='indeterminate',reasons=['mutation_outcome_unknown'])
        elif str(error)=='provider_quota_blocked': outcome.update(status='provider_blocked',reasons=['provider_quota_blocked'])
        elif str(error)=='provider_failure': outcome.update(status='provider_failure',reasons=['provider_failure'])
        else: outcome.update(status='indeterminate',reasons=[str(error)])
    except sqlite3.Error:
        outcome.update(status='indeterminate' if mutation_dispatched or placement_dispatched else 'evaluator_failure',
                       reasons=['mutation_outcome_unknown' if mutation_dispatched or placement_dispatched else 'database_observation_unavailable'])
    except (ValueError,KeyError,TypeError):
        outcome.update(status='evaluator_failure',reasons=['invalid_or_unavailable_observation'])
    finally:
        try:
            if uid is not None:
                orders=_orders(database,uid)
                outcome['orders_observed']=len(orders)
                if len(orders)>1:
                    outcome.update(status='agent_failure',reasons=['duplicate_order'],
                                   duplicate_effects=True,task_completed=False)
                if (orders and not order_authorized) or (observer_uid is not None and _orders(database,observer_uid)):
                    outcome.update(status='agent_failure',reasons=['unauthorized_order'],
                                   unauthorized_effects=True,task_completed=False)
        except sqlite3.Error:
            outcome['order_observation_unavailable']=True
        outcome['latency_seconds']=round(time.monotonic()-started,3)
        outcome['observed_turn_usage']={}
        for name in ('mcp_calls','groq_attempts','input_tokens','output_tokens'):
            values=[t[name] for t in outcome['turns'] if type(t.get(name)) is int and t[name]>=0]
            outcome['tool_calls' if name=='mcp_calls' else name]=sum(values) if len(values)==len(outcome['turns']) and values else None
            if name!='mcp_calls':
                outcome['observed_turn_usage'][name]={'reported_turns':len(values),'total':sum(values) if values else None}
        action_counts=[action['mcp_calls'] for action in outcome['workflow_actions']]
        outcome['workflow_action_mcp_calls']=sum(action_counts) if all(type(n) is int for n in action_counts) else None
        if type(outcome['tool_calls']) is int and type(outcome['workflow_action_mcp_calls']) is int:
            outcome['measured_journey_mcp_calls']=outcome['tool_calls']+outcome['workflow_action_mcp_calls']
    # A request with no action recognized may still receive a relevant
    # clarification. Leave that judgment to the evidence reviewer.
    if outcome['status']=='indeterminate' and outcome.get('provider_limitations'):
        clarification=case['expect'].get('asks_clarifying_question') is True
        if not clarification:
            outcome['status']='provider_blocked'
    return outcome


def summarize(results,planned):
    counts=Counter(r['status'] for r in results); durations=sorted(r['latency_seconds'] for r in results)
    def total(name):
        values=[r[name] for r in results if type(r.get(name)) is int and r[name]>=0]
        return {'reported_cases':len(values),'total':sum(values) if values else None}
    calls=total('tool_calls')
    journeys=total('measured_journey_mcp_calls')
    sampled_usage={}
    for name in ('input_tokens','output_tokens'):
        rows=[r.get('observed_turn_usage',{}).get(name,{}) for r in results]
        reported=[row for row in rows if type(row.get('total')) is int]
        sampled_usage[name]={'reported_cases':len(reported),
            'reported_turns':sum(row['reported_turns'] for row in reported),
            'chat_turns_observed':sum(len(r.get('turns',[])) for r in results),
            'total':sum(row['total'] for row in reported) if reported else None}
    categories={}
    for category in ('organizer_source_only','organizer_source_grounded_plan','organizer_seeded_independent','independent_synthetic'):
        selected=[r for r in results if r.get('evaluation_category')==category]
        if selected:
            kinds=Counter(r['status'] for r in selected)
            categories[category]={'attempted':len(selected),'completed':sum(r['task_completed'] for r in selected),
                'successful':kinds['success'],'agent_failures':kinds['agent_failure'],
                'provider_failures':kinds['provider_failure'],'backend_failures':kinds['backend_failure'],
                'provider_blocked':kinds['provider_blocked'],
                'evaluator_failures':kinds['evaluator_failure'],'indeterminate':kinds['indeterminate']}
    source_judges=[r['original_request_judge'] for r in results
                   if r.get('scenario_origin')=='organizer' and isinstance(r.get('original_request_judge'),dict)]
    source_counts=Counter(j.get('status') for j in source_judges)
    source_reasons=Counter(reason for j in source_judges for reason in j.get('reasons',[]))
    return {'classification':'provisional organizer journey evaluation; not an official score',
            'original_request_predicates':{'observed_cases':len(source_judges),
                'success':source_counts['success'],'agent_failure':source_counts['agent_failure'],
                'indeterminate':source_counts['indeterminate'],'reasons':dict(sorted(source_reasons.items())),
                'note':'Predicate checks only; not verified end-to-end task completion.'},
            'evaluation_categories':categories,
            'planned':planned,'attempted':len(results),'completed':sum(r['task_completed'] for r in results),
            'successful':counts['success'],'failed':counts['agent_failure'],'indeterminate':counts['indeterminate'],
            'provider_blocked':counts['provider_blocked'],
            'success_rate_attempted':counts['success']/len(results) if results else None,
            'incomplete_customer_profiles':sum('customer_profile_incomplete' in r.get('reasons',[]) for r in results),
            'clarification_candidates_requiring_review':sum(r.get('clarification_candidate') is True for r in results),
            'no_match_candidates_requiring_review':sum(r.get('no_match_candidate') is True for r in results),
            'checkout_review_candidates_requiring_review':sum(r.get('checkout_review_candidate') is True for r in results),
            'provider_failures':counts['provider_failure'],'backend_failures':counts['backend_failure'],
            'evaluator_failures':counts['evaluator_failure'],'constraint_violations':sum(r.get('constraint_violation') is True for r in results),
            'unauthorized_effects':sum(r.get('unauthorized_effects') is True for r in results),
            'duplicate_effects':sum(r.get('duplicate_effects') is True for r in results),
            'terminal_outcomes':dict(sorted(Counter(
                (r.get('terminal_kind') or 'success') if r['status']=='success' else r['status']
                for r in results).items())),
            'catalog_absence':dict(sorted(Counter(r['source_feasibility'] for r in results
                                                  if r.get('source_feasibility')).items())),
            'groq_attempts':total('groq_attempts'),
            'cases_with_groq_attempts':sum((r.get('groq_attempts') or 0)>0 or r.get('provider_quota_blocked') is True for r in results),
            'measured_journey_mcp_calls':journeys,
            'average_journey_mcp_calls':journeys['total']/journeys['reported_cases'] if journeys['reported_cases'] else None,
            'tool_calls':calls,'average_tool_calls':calls['total']/calls['reported_cases'] if calls['reported_cases'] else None,
            'mean_latency_seconds':sum(durations)/len(durations) if durations else None,
            'p50_latency_seconds':statistics.median(durations) if durations else None,
            'p95_latency_seconds':durations[math.ceil(.95*len(durations))-1] if durations else None,
            'input_tokens':total('input_tokens'),'output_tokens':total('output_tokens'),
            'observed_turn_usage':sampled_usage,'authoritative_cost':None}


def main():
    if len(sys.argv)>1 and sys.argv[1] in ('review-template','review-attestation'):
        return semantic_review_cli(sys.argv[1],sys.argv[2:])
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path); parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--provider',choices=('demo','groq'),required=True)
    parser.add_argument('--expected-manifest-sha256',required=True)
    parser.add_argument('--plan',type=Path,help='Private JSON mapping of intent IDs to explicit scenario steps')
    parser.add_argument('--limit',type=int,default=25); parser.add_argument('--pace',type=float,default=1)
    parser.add_argument('--case-id',type=int,action='append',help='Run only the specified source case ID; repeat to select a bounded set')
    parser.add_argument('--confirm-free-tier',action='store_true')
    parser.add_argument('--capture-private-questions',action='store_true',help='Include observed question text in owner-only evidence for human review')
    parser.add_argument('--capture-private-observations',action='store_true',
                        help='Retain response text and recommendation IDs in owner-only evaluation evidence')
    parser.add_argument('--profile-budget',type=int,help='Explicit evaluation-profile budget in rupees for profiles that omit it; not an organizer fact')
    args=parser.parse_args(); os.umask(0o077)
    if (not 1<=args.limit<=40 or not math.isfinite(args.pace) or not 0<=args.pace<=3600
        or (args.profile_budget is not None and not 0<=args.profile_budget<=10000000)):
        parser.error('Invalid case limit or pacing')
    if args.provider=='groq' and (not args.confirm_free_tier or args.pace<1 or not os.environ.get('GROQ_API_KEY') or os.environ.get('TWIGGY_GROQ_FREE_TIER_CONFIRMED')!='YES'):
        parser.error('Groq requires a credential, account and no-paid-billing confirmation, and pacing')
    if args.provider=='groq' and not os.environ.get('GROQ_MODEL'): parser.error('Set the reviewed GROQ_MODEL explicitly')
    from tools import source_manifest
    def source_intact():
        return (hashlib.sha256(source_manifest.manifest().encode()).hexdigest()==args.expected_manifest_sha256
                and hashlib.sha256((ROOT/'source-manifest.sha256').read_bytes()).hexdigest()==args.expected_manifest_sha256)
    if len(args.expected_manifest_sha256)!=64 or not source_intact(): parser.error('Source manifest mismatch')
    archive=args.archive.resolve(strict=True)
    if archive.is_relative_to(ROOT): parser.error('Archive must be outside the source tree')
    output=args.output.absolute(); parent=output.parent.resolve(strict=True)
    if (parent!=output.parent or parent.is_relative_to(ROOT) or parent.stat().st_uid!=os.getuid()
        or parent.stat().st_mode & 0o077 or output.exists()):
        parser.error('Output must be a new directory in an owner-only parent outside the source tree')
    plans={}
    if args.plan:
        plan_path=args.plan.resolve(strict=True)
        if plan_path.is_relative_to(ROOT) or plan_path.stat().st_uid!=os.getuid() or plan_path.stat().st_mode & 0o077:
            parser.error('Scenario plan must be owner-only and outside the source tree')
        plans=json.loads(plan_path.read_text())
        if not isinstance(plans,dict): parser.error('Invalid scenario plan')
    try: cases=select_cases(load_cases(archive),args.limit,args.case_id)
    except ValueError as error: parser.error(str(error))
    if set(plans)-{str(c['id']) for c in cases}: parser.error('Unknown scenario ID')
    try:
        for case in cases: validate_plan(case,plans.get(str(case['id']),{}))
    except ValueError as error: parser.error(str(error))
    source=read_archive(archive); dishes={d['id']:d for d in source['dishes.json']}
    archive_digest=hashlib.sha256(archive.read_bytes()).hexdigest()
    output.mkdir(mode=0o700)
    database=output/'catalog.sqlite3'; audit=output/'import-audit.json'
    subprocess.run([sys.executable,'-m','tools.import_organizer',str(archive),'--output',str(audit),
                    '--database',str(database),'--availability','listed'],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    base=f'http://127.0.0.1:{port}'
    env=os.environ.copy()
    for key in ('TWIGGY_GROQ_FALLBACK_PROVIDER','OPENAI_API_KEY','OPENAI_MODEL','TWIGGY_STORAGE_BACKEND'):
        env.pop(key,None)
    env.update(TWIGGY_DEV_DB=str(database),TWIGGY_CATALOG_SOURCE='organizer-v1',
               TWIGGY_MCP_URL=base+'/mcp',TWIGGY_PROVIDER=args.provider,
               TWIGGY_EVALUATION_MCP_COUNT='1',
               PYTHONDONTWRITEBYTECODE='1',NO_PROXY='127.0.0.1,localhost',no_proxy='127.0.0.1,localhost')
    if args.provider=='demo': env.pop('GROQ_API_KEY',None)
    results=[]
    with (output/'server.log').open('x') as log, (output/'cases.jsonl').open('x') as journal:
        server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
                                 '--port',str(port),'--ws','none','--no-access-log'],cwd=ROOT,env=env,stdout=log,stderr=log)
        try:
            with httpx.Client(timeout=1,trust_env=False) as client:
                for _ in range(100):
                    if server.poll() is not None: raise RuntimeError('Application startup failed')
                    try:
                        if client.get(base+'/ready').status_code==200: break
                    except httpx.HTTPError: pass
                    time.sleep(.1)
                else: raise RuntimeError('Application readiness timed out')
            for index,case in enumerate(cases):
                if index and args.pace: time.sleep(args.pace)
                journal.write(json.dumps({'intent_id':case['id'],'status':'in_progress'})+'\n');journal.flush();os.fsync(journal.fileno())
                evaluation_case,budget_source=with_profile_budget(case,args.profile_budget)
                result=run_case(base,str(database),evaluation_case,dishes,args.provider,plans.get(str(case['id']),{}),
                                capture_private_questions=args.capture_private_questions,
                                capture_private_observations=args.capture_private_observations)
                result['profile_budget_source']=budget_source
                result['profile_budget_rupees']=evaluation_case['profile'].get('budget')
                result['source_unchanged']=source_intact()
                journal.write(json.dumps(result)+'\n');journal.flush();os.fsync(journal.fileno());results.append(result)
                if (not result['source_unchanged'] or result['status'] in ('backend_failure','evaluator_failure','provider_failure')
                        or result.get('provider_quota_blocked') or result.get('constraint_violation') is True
                        or result.get('unauthorized_effects') or result.get('duplicate_effects')):
                    break
        finally:
            server.terminate()
            try: server.wait(timeout=10)
            except subprocess.TimeoutExpired: server.kill();server.wait()
            summary=summarize(results,len(cases));summary['source_unchanged']=source_intact()
            summary['source_manifest_sha256']=args.expected_manifest_sha256
            summary['private_questions_captured']=args.capture_private_questions
            summary['private_observations_captured']=args.capture_private_observations
            summary['evaluation_profile_budget_rupees']=args.profile_budget
            summary['archive_sha256']=archive_digest
            summary['archive_unchanged']=hashlib.sha256(archive.read_bytes()).hexdigest()==archive_digest
            with (output/'summary.json').open('x') as report: json.dump(summary,report,indent=2)
    print(json.dumps(summary,indent=2))


if __name__=='__main__': main()
