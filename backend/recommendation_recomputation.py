"""Conservative independent recomputation of previously verified candidates.

The dependency decision here is a fresh whole-state comparison, not graph
traversal. It never grants selection or approval authority.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
import secrets
import time
from backend import allocation_verifier,commerce,food_continuation,proposals,request_store,intent_graph,catalog_revision,request_intelligence
from backend.dev_api import connect
from backend.search import literal_contains, normalized


def candidate_identity(owner,context_id,candidate):
    raw=json.dumps([owner,'recommendation_candidate',[context_id,candidate]],sort_keys=True,separators=(',',':'),ensure_ascii=False)
    return 'recommendation_candidate:'+sha256(raw.encode()).hexdigest()


def _single_candidate_projection(owner, baseline, user, conf, items, catalog, revision):
    """Exact inputs for one read-only feasibility result, under a narrow contract.

    Keep all restaurant facts and all dish identities, including ordering, so
    catalog provenance and duplicate identity behavior cannot be overlooked.
    Only noncandidate dish *facts* are excluded. Never used for ranking,
    newly eligible candidates, selection, proposals, or checkout.
    """
    candidates=baseline.get('candidate_ids')
    if (baseline.get('owner') != owner or not isinstance(candidates,list) or len(candidates)!=1
            or baseline.get('requirements') is not None or baseline.get('request_state') is not None
            or baseline.get('draft_revision') is not None or items):
        return None
    candidate=candidates[0]
    graph=baseline.get('graph')
    try:
        intent_graph.recommendation_affected(graph, [])
        nodes=[n for n in graph['nodes'] if n['type']=='recommendation_candidate']
        if graph['owner']!=owner or len(nodes)!=1 or nodes[0]['id']!=candidate_identity(owner,baseline['context_id'],candidate):
            return None
        restaurants=[]; ids=[]
        for restaurant in catalog:
            projected={k:v for k,v in restaurant.items() if k!='dishes'};dishes=[]
            for dish in restaurant['dishes']:
                key=dish['id'];ids.append(key)
                dishes.append(dish if key==candidate else {'id':key})
            projected['dishes']=dishes;restaurants.append(projected)
        if len(ids)!=len(set(ids)) or ids.count(candidate)!=1:
            return None
        return sha256(commerce.canonical({'user':user,'constraints':conf,'items':items,
            'catalog':restaurants,'intent_revision':revision,'candidate':candidate,
            'context_id':baseline['context_id'],'quantity':baseline['quantity'],
            'required_kind':baseline['required_kind'],'graph':graph}).encode()).hexdigest()
    except (ValueError,KeyError,TypeError,AttributeError):
        return None


def _multi_evidence(owner, baseline, user, conf, items, catalog, intent_revision):
    """Validate the narrow fixed-pool, empty-cart feasibility dependency contract."""
    candidates=baseline.get('candidate_ids'); graph=baseline.get('graph')
    if (not isinstance(candidates,list) or len(candidates)<2 or len(set(candidates))!=len(candidates)
            or baseline.get('requirements') is not None or baseline.get('request_state') is not None
            or baseline.get('draft_revision') is not None or items):
        return None
    try:
        intent_graph.recommendation_affected(graph,[])
        if graph['owner']!=owner: return None
        nodes={n['id']:n for n in graph['nodes']}
        candidate_nodes={candidate:candidate_identity(owner,baseline['context_id'],candidate) for candidate in candidates}
        if {key for key,node in nodes.items() if node['type']=='recommendation_candidate'} != set(candidate_nodes.values()):
            return None
        facts={}
        for candidate,node_id in candidate_nodes.items():
            targets=[edge['target'] for edge in graph['edges'] if edge['source']==node_id and nodes[edge['target']]['type']=='catalog_fact']
            if len(targets)!=1: return None
            facts[candidate]=targets[0]
        index={}
        for restaurant in catalog:
            for dish in restaurant['dishes']:
                if dish['id'] in index: return None
                index[dish['id']]=(restaurant,dish)
        projections={}
        for candidate in candidates:
            if candidate not in index: return None
            restaurant,dish=index[candidate]
            if restaurant.get('id')!=baseline['restaurant_ids'].get(candidate): return None
            projections[candidate]=sha256(commerce.canonical({'restaurant':{k:v for k,v in restaurant.items() if k!='dishes'},'dish':dish}).encode()).hexdigest()
        common=sha256(commerce.canonical({'user':user,'constraints':conf,'items':items,
            'intent_revision':intent_revision,'owner':owner,'context':baseline['context_id'],
            'quantity':baseline['quantity'],'required_kind':baseline['required_kind'],'graph':graph,
            'candidate_ids':candidates}).encode()).hexdigest()
        return {'common':common,'projections':projections,'facts':facts,'nodes':candidate_nodes}
    except (KeyError,TypeError,ValueError,AttributeError):
        return None


def _multi_reusable(db, baseline, evidence, cached, binding):
    """Propagate complete historical catalog changes through existing graph edges."""
    if not evidence or not isinstance(cached,dict) or cached.get('common')!=evidence['common']:
        return set()
    changes=catalog_revision.changes_between(db,cached.get('binding'),binding)
    if changes is None or not changes: return set()
    changed_nodes=set()
    for revision in changes:
        for kind,identity,category in revision['details']:
            # Additions/removals and order can alter discovery; this slice
            # makes no ranking claim and conservatively recomputes all.
            if kind=='catalog' or category in ('added','removed'): return set()
            if kind=='dish':
                if identity in evidence['facts']: changed_nodes.add(evidence['facts'][identity])
            elif kind=='restaurant':
                changed_nodes.update(evidence['facts'][candidate] for candidate in baseline['candidate_ids']
                    if baseline['restaurant_ids'].get(candidate)==identity)
            else: return set()
    try:
        impacted=set(intent_graph.recommendation_affected(baseline['graph'],list(changed_nodes)))
        saved=cached.get('decisions'); previous=cached.get('projections')
        if not isinstance(saved,dict) or not isinstance(previous,dict) or set(saved)!=set(evidence['nodes']): return set()
        return {candidate for candidate,node in evidence['nodes'].items()
                if node not in impacted and previous.get(candidate)==evidence['projections'][candidate]}
    except (KeyError,TypeError,ValueError):
        return set()


def _dependency_impact(db, session, baseline, user, conf, items, catalog, *, request_stale):
    """Compare fresh dependency inputs and propagate them through candidate edges."""
    from backend.recommendation_assurance import ranking_inputs
    old=baseline.get('dependency_inputs')
    if not old:
        return None
    graph=baseline['graph']
    try:
        uid=session['uid']
        if graph['owner']!=uid:
            return None
        account={key:intent_graph.fact_digest(value) for key,value in user.items()}
        order={key:intent_graph.fact_digest(value) for key,value in conf.items() if key!='version'}
        candidates=baseline['candidate_ids']
        listings=intent_graph.catalog_facts(catalog,set(candidates)|items.keys())
        merchant=intent_graph.listing_changes(db,old['listings'],listings,old['catalog'],catalog_revision.current(db))
        common={
            'account':intent_graph.changed_fields(old['account'],account),
            'order':intent_graph.changed_fields(old['order'],order),
            'cart':old['cart']!=items or bool(items.keys() & merchant.keys()),
            'catalog_source':old['catalog_source']!=commerce.catalog_label(catalog),
            'request':request_stale,
        }
        nodes={node['id']:node for node in graph['nodes']}
        seeds={key for key,node in nodes.items() if node['type']=='state_binding' and any(common.values())}
        identities={dish:candidate_identity(uid,baseline['context_id'],dish) for dish in candidates}
        if set(identities.values())!={key for key,node in nodes.items() if node['type']=='recommendation_candidate'}:
            return None
        for edge in graph['edges']:
            if (nodes[edge['target']]['type']=='catalog_fact' and
                    any(edge['source']==identities[dish] for dish in merchant.keys() & identities.keys())):
                seeds.add(edge['target'])
        affected=set(intent_graph.recommendation_affected(graph,seeds))
        ranking_changed=intent_graph.fact_digest(ranking_inputs(db,session,old['ranking']))!=old['ranking_digest']
        return {'changed':common,'changed_candidate_listings':sorted(merchant.keys() & identities.keys()),
                'recheck_candidates':[dish for dish in candidates if identities[dish] in affected],
                'preserved_feasibility_candidates':[dish for dish in candidates if identities[dish] not in affected],
                'ranking_changed':ranking_changed,
                'scope':'previously_verified_candidates'}
    except (KeyError,TypeError,ValueError,AttributeError):
        return None


def recompute(db_path, session, baseline, *, now=None, force_full=False):
    owner=session.get('uid'); context=session.get('recommendation_context')
    if (type(owner) is not int or not isinstance(baseline,dict) or baseline.get('owner')!=owner
            or not isinstance(context,dict) or context.get('owner')!=owner
            or context.get('id')!=baseline.get('context_id')):
        return {'status':'REJECTED','reason':'context_not_owned','decisions':[]}
    stamp=time.monotonic() if now is None else now
    expired=stamp>=context['expires']
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN')
        user=commerce.profile(db,owner)
        db.execute('SAVEPOINT recommendation_policy_read')
        try: conf=commerce.settings(db,owner)
        finally:
            db.execute('ROLLBACK TO recommendation_policy_read')
            db.execute('RELEASE recommendation_policy_read')
        items=commerce.rows(db,owner); catalog=commerce.catalog(db)
        fingerprint=proposals.state_fingerprint(db,user,conf,items,catalog)
        snapshot_digest=sha256(commerce.canonical({'user':user,'constraints':conf,'items':items,'catalog':catalog}).encode()).hexdigest()
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_intents'").fetchone()
        meal=db.execute('SELECT revision FROM meal_intents WHERE user_id=?',(owner,)).fetchone() if exists else None
        changed=fingerprint!=baseline['fingerprint'] or (meal[0] if meal else 0)!=baseline['intent_revision']
        reason='context_expired' if expired else 'state_changed' if changed else None
        request_stale=False
        if context.get('request_revision')!=session.get('recommendation_request_revision'):
            request_stale=True;changed=True;reason=reason or 'context_revision_changed'
        if context.get('request_id'):
            try:
                draft=request_store._load(db,owner,context['request_id'],time.time())
                if draft['revision']!=baseline['draft_revision'] or draft['state']!=baseline['request_state']:
                    request_stale=True;changed=True;reason=reason or 'request_changed'
            except commerce.Rejected:
                request_stale=True;changed=True;reason=reason or 'request_unavailable'
        impact=_dependency_impact(db,session,baseline,user,conf,items,catalog,request_stale=request_stale)
        if impact and impact['ranking_changed']:
            changed=True
            reason=reason or 'ranking_preferences_changed'
        scoped_reusable=(set(impact['preserved_feasibility_candidates']) if impact and not force_full
                         and changed and not expired and not request_stale
                         and (items or baseline.get('request_state') is not None) else set())
        projection=_single_candidate_projection(owner,baseline,user,conf,items,catalog,meal[0] if meal else 0)
        cached=session.get('recommendation_recompute_cache')
        can_reuse=(not force_full and changed and not expired and not request_stale and projection is not None
                   and isinstance(cached,dict) and cached.get('projection')==projection
                   and cached.get('fingerprint')!=fingerprint and isinstance(cached.get('snapshot_digest'),str)
                   and cached.get('snapshot_digest')!=snapshot_digest
                   and cached.get('owner')==owner
                   and cached.get('context_id')==context['id'])
        if can_reuse:
            decisions=json.loads(json.dumps(cached['decisions']))
            for result in decisions:
                result.update(requires_revalidation=True,evidence_stale=True,
                              actionable_reference_stale=True,read_only_reusable=False)
            return {'status':'STALE','reason':reason,'decisions':decisions,
                    'dependency_impact':impact,
                    'authorization':'NOT_GRANTED','selective_preservation':'DISABLED',
                    'operational_recomputation':{'scope':'single_candidate_empty_cart_read_only',
                        'recomputed':0,'reused':1,'fallback':None,
                        'reused_feasibility_is_not_authorization':True}}
        multi=_multi_evidence(owner,baseline,user,conf,items,catalog,meal[0] if meal else 0)
        binding=catalog_revision.current(db)
        multi_cache=session.get('recommendation_multi_recompute_cache')
        reusable=(_multi_reusable(db,baseline,multi,multi_cache,binding)
                  if not force_full and changed and not expired and not request_stale and binding else set())
        lookup={}; duplicates=set()
        for restaurant in catalog:
            for dish in restaurant['dishes']:
                if dish['id'] in lookup: duplicates.add(dish['id'])
                else: lookup[dish['id']]=(restaurant,dish)
        decisions=[]
        for candidate in baseline['candidate_ids']:
            if candidate in reusable:
                result=json.loads(json.dumps(multi_cache['decisions'][candidate]))
                result.update(requires_revalidation=True,evidence_stale=True,
                              actionable_reference_stale=True,read_only_reusable=False)
                decisions.append(result)
                continue
            result={'id':candidate_identity(owner,context['id'],candidate),'candidate_id':candidate,
                    'requires_revalidation':bool(changed or expired),'evidence_stale':bool(changed or expired),
                    'actionable_reference_stale':bool(changed or expired),'read_only_reusable':False,
                    'fresh_feasibility':'UNKNOWN','reasons':[]}
            if candidate in scoped_reusable:
                result['fresh_feasibility']='VERIFIED'
                decisions.append(result)
                continue
            found=lookup.get(candidate)
            if candidate in duplicates:result['reasons']=['ambiguous_catalog_identity']
            elif found is None:result['reasons']=['catalog_missing']
            elif found[0].get('id')!=baseline['restaurant_ids'].get(candidate):result['reasons']=['restaurant_changed']
            elif request_stale:
                result['reasons']=['requirements_need_fresh_interpretation']
            elif ((found[0].get('open') is not True and found[0].get('open') is not False) or
                  (found[1].get('available') is not True and found[1].get('available') is not False)):
                result['reasons']=['availability_unknown']
            else:
                try:
                    req=food_continuation.FoodContinuation.model_validate(baseline['requirements']) if baseline['requirements'] is not None else None
                    if req and (req.budget_scope=='unknown' or req.spice_required):
                        result['reasons']=['unresolved_request_requirements']
                        decisions.append(result)
                        continue
                    if baseline.get('request_state') is not None:
                        state=request_intelligence.RequestState.model_validate(baseline['request_state'])
                        composed=request_intelligence.compose(user,conf,state)
                        if composed['status']=='REJECTED':
                            result.update(fresh_feasibility='REJECTED',reasons=composed['conflicts'])
                            decisions.append(result)
                            continue
                    scoped=proposals.narrow_order_constraints(conf,req.model_dump(),user=user) if req else dict(conf)
                    slot={'required_kind':baseline['required_kind']}
                    if req:
                        if req.required_kind and slot['required_kind'] and req.required_kind!=slot['required_kind']:
                            raise ValueError('Incompatible dish class')
                        if req.cuisine and req.cuisine_hard and not literal_contains(str(found[0].get('cuisine','')),req.cuisine):
                            raise ValueError('Requested cuisine differs')
                        if req.restaurant_requirement and req.restaurant_hard and not literal_contains(str(found[0].get('name','')),req.restaurant_requirement):
                            raise ValueError('Requested restaurant differs')
                        slot.update(diet=req.requested_diet,allergens=req.request_allergens,min_spice_level=req.min_spice_level,max_spice_level=req.max_spice_level,
                                    required_kind=req.required_kind or slot['required_kind'])
                    check=allocation_verifier.verify(user,scoped,catalog,[{'quantity':baseline['quantity'],'requirements':slot}],[candidate])
                    result['fresh_feasibility']={'VERIFIED':'VERIFIED','INVALID':'REJECTED','UNKNOWN':'UNKNOWN'}.get(check['status'],'UNKNOWN')
                    result['reasons']=check.get('reasons',[])
                    if check['status']=='VERIFIED':
                        prospective=dict(items);prospective[candidate]=prospective.get(candidate,0)+baseline['quantity']
                        try:commerce.snapshot(user,scoped,prospective,catalog)
                        except commerce.Rejected:result['fresh_feasibility']='REJECTED';result['reasons']=['current_cart_or_policy']
                except (ValueError,KeyError,TypeError,commerce.Rejected):result['reasons']=['unsupported_or_unknown_requirements']
            decisions.append(result)
    if not force_full:
        if multi is not None and binding is not None and not expired and not request_stale:
            session['recommendation_multi_recompute_cache']={'common':multi['common'],'binding':binding,
                'projections':multi['projections'],'decisions':{row['candidate_id']:json.loads(json.dumps(row)) for row in decisions}}
        else:
            session.pop('recommendation_multi_recompute_cache',None)
        if projection is not None and not expired and not request_stale and len(decisions)==1:
            session['recommendation_recompute_cache']={'owner':owner,'context_id':context['id'],
                'projection':projection,'fingerprint':fingerprint,'snapshot_digest':snapshot_digest,
                'decisions':json.loads(json.dumps(decisions))}
        else:
            session.pop('recommendation_recompute_cache',None)
    return {'status':'STALE' if changed or expired else 'CURRENT','reason':reason,'decisions':decisions,
            'dependency_impact':impact,
            'authorization':'NOT_GRANTED','selective_preservation':'DISABLED',
            'operational_recomputation':{'scope':'scoped_candidate_feasibility' if scoped_reusable else
                'fixed_candidate_empty_cart_read_only' if multi is not None else 'single_candidate_empty_cart_read_only',
                'recomputed':len(decisions)-len(reusable|scoped_reusable),'reused':len(reusable|scoped_reusable),
                'fallback':None if reusable or scoped_reusable else ('independent_full_recompute' if force_full else 'dependency_change_or_incomplete'),
                'reused_feasibility_is_not_authorization':True}}


def city_recommendations(db_path,session,requirements,*,force_full=False,require_empty_meal=False):
    """Fresh city discovery and ranking with bounded informational feasibility reuse.

    The entire city listing pool is rediscovered every call. Pools beyond the
    selective graph's 20-dish contract use full conservative recomputation.
    Ambiguous identities are rejected. The final verified set is rechecked
    using the production verifier and snapshot logic.
    No returned item is selection or checkout authority.
    """
    owner=session.get('uid')
    if type(owner) is not int or not isinstance(requirements,dict):raise commerce.Rejected('Invalid discovery request.')
    with closing(connect(db_path)) as db,db:
        db.execute('BEGIN')
        user=commerce.profile(db,owner)
        db.execute('SAVEPOINT city_policy_read')
        try:conf=commerce.settings(db,owner)
        finally:
            db.execute('ROLLBACK TO city_policy_read');db.execute('RELEASE city_policy_read')
        items=commerce.rows(db,owner);catalog=commerce.catalog(db)
        binding=catalog_revision.current(db)
        if items or binding is None:raise commerce.Rejected('City discovery requires an empty cart and current revision evidence.')
        meal_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_intents'").fetchone()
        meal=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(owner,)).fetchone() if meal_exists else None
        if require_empty_meal and meal is not None:
            try:
                meal_state=json.loads(meal[1])
                if not isinstance(meal_state,dict) or not isinstance(meal_state.get('slots'),list) or meal_state['slots']:
                    raise ValueError('Active or malformed meal plan')
            except (TypeError,ValueError):
                raise commerce.Rejected('Review the current meal plan before comparing city listings.') from None
        pool={};indexed={};seen_rest=set()
        customer_city=normalized(user['city'])
        for restaurant in catalog:
            rid=restaurant.get('id')
            if not isinstance(rid,str) or not rid or rid in seen_rest:raise commerce.Rejected('Ambiguous catalog identity.')
            seen_rest.add(rid)
            if not isinstance(restaurant.get('city'),str) or not restaurant['city'].strip() or not isinstance(restaurant.get('dishes'),list):
                raise commerce.Rejected('Catalog discovery facts are incomplete.')
            in_customer_city=normalized(restaurant['city'])==customer_city
            for dish in restaurant['dishes']:
                if not isinstance(dish,dict):raise commerce.Rejected('Catalog discovery facts are incomplete.')
                did=dish.get('id')
                if not isinstance(did,str) or not did or did in indexed:raise commerce.Rejected('Ambiguous catalog identity.')
                indexed[did]=(restaurant,dish)
                if in_customer_city:
                    pool[did]=rid
        try:
            admission=int(os.environ.get('TWIGGY_CITY_DISCOVERY_MAX_CANDIDATES','5000'))
        except ValueError:
            raise commerce.Rejected('City discovery resource configuration is invalid.') from None
        if not 20<=admission<=50000:
            raise commerce.Rejected('City discovery resource configuration is invalid.')
        if len(pool)>admission:
            raise commerce.Rejected('City discovery exceeds the configured resource limit; use a narrower search.')
        selective_scope=len(pool)<=20
        effective=dict(conf)
        requested_budget=requirements.get('budget_paise')
        current_budget=conf.get('budget_paise') if conf.get('budget_paise') is not None else user['budget']*100
        if requested_budget is not None:effective['budget_paise']=min(current_budget,requested_budget)
        eta=requirements.get('max_eta_minutes')
        if eta is not None:
            existing=conf.get('max_eta_minutes')
            effective['max_eta_minutes']=min(existing,eta) if existing is not None else eta
        slot={'diet':requirements.get('diet'),'allergens':requirements.get('allergens',[]),
              'min_spice_level':requirements.get('min_spice_level'),'max_spice_level':requirements.get('max_spice_level')}
        quantity=requirements['quantity']
        recovery=getattr(db,'recovery_binding',None)
        shared=sha256(commerce.canonical({'user':user,'conf':effective,'items':items,'request':requirements,
            'intent_revision':meal[0] if meal else 0,'recovery_binding':recovery}).encode()).hexdigest()
        graph=intent_graph.city_recommendation_graph(owner,pool) if selective_scope else None
        projections=({did:sha256(commerce.canonical({'restaurant':{k:v for k,v in indexed[did][0].items() if k!='dishes'},
                     'dish':indexed[did][1]}).encode()).hexdigest() for did in pool} if selective_scope else {})
        cached=session.get('city_recommendation_cache');reusable=set()
        fallback='no_valid_cache' if selective_scope else 'city_pool_exceeds_selective_scope';affected=[]
        if selective_scope and not force_full and isinstance(cached,dict) and cached.get('owner')==owner:
            try:
                old_pool=cached['pool'];old_graph=cached['graph']
                intent_graph.city_recommendation_affected(old_graph,old_pool,[])
                changes=catalog_revision.changes_between(db,cached['binding'],binding)
                if changes is None:raise ValueError('incomplete history')
                sources=set()
                if cached['shared']!=shared:sources.add('policy')
                for change in changes:
                    sources.add('pool')
                    for kind,entity,category in change['details']:
                        if kind=='dish':
                            sources.update(n['id'] for n in old_graph['nodes'] if n['type']=='dish_fact' and n['entity']==entity)
                        elif kind=='restaurant':
                            sources.update(n['id'] for n in old_graph['nodes'] if n['type']=='restaurant_fact' and n['entity']==entity)
                        elif kind!='catalog':raise ValueError('unknown change')
                affected=intent_graph.city_recommendation_affected(old_graph,old_pool,sources)
                affected_set=set(affected);old_nodes={n.get('entity'):n['id'] for n in old_graph['nodes'] if n['type']=='candidate'}
                old_decisions=cached['decisions'];old_projections=cached['projections']
                if not isinstance(old_decisions,dict) or set(old_decisions)!=set(old_pool):raise ValueError('incomplete decisions')
                reusable={did for did in pool if did in old_pool and old_pool[did]==pool[did]
                          and old_nodes.get(did) not in affected_set and old_projections.get(did)==projections[did]}
                fallback=None
            except (ValueError,KeyError,TypeError,AttributeError):fallback='incomplete_or_invalid_dependency_evidence'
        def verify(did):
            restaurant,dish=indexed[did]
            if ((restaurant.get('open') is not True and restaurant.get('open') is not False) or
                (dish.get('available') is not True and dish.get('available') is not False)):
                return {'candidate_id':did,'status':'UNKNOWN','reasons':['availability_unknown'],'food_subtotal_paise':None}
            checked=allocation_verifier.verify(user,effective,catalog,[{'quantity':quantity,'requirements':slot}],[did])
            status=checked['status'];reasons=checked['reasons']
            if status=='VERIFIED':
                try:commerce.snapshot(user,effective,{did:quantity},catalog)
                except commerce.Rejected:status='INVALID';reasons=['current_cart_or_policy']
            return {'candidate_id':did,'status':status,'reasons':reasons,'food_subtotal_paise':checked['subtotal_paise']}
        decisions=[]
        for did in sorted(pool):
            decisions.append(json.loads(json.dumps(cached['decisions'][did])) if did in reusable else verify(did))
        # An independent final check is authoritative, but shares the same
        # production domain verifier and is included in measured work.
        for decision in decisions:
            if decision['status']=='VERIFIED' and verify(decision['candidate_id'])!=decision:
                raise commerce.Rejected('Final verification changed; retry discovery.')
        ranked=sorted((row for row in decisions if row['status']=='VERIFIED'),key=lambda row:(row['food_subtotal_paise'],row['candidate_id']))
        selection_reference=None
        neutral_request=(requirements.get('budget_paise') is None and requirements.get('diet') is None
                         and not requirements.get('allergens') and requirements.get('min_spice_level') is None
                         and requirements.get('max_spice_level') is None and requirements.get('max_eta_minutes') is None)
        if not force_full and require_empty_meal:
            session.pop('city_selection_reference',None)
            if neutral_request and ranked:
                selection_reference=secrets.token_urlsafe(24)
                session['city_selection_reference']={'id':selection_reference,'owner':owner,
                    'expires':time.monotonic()+300,'fingerprint':proposals.state_fingerprint(db,user,conf,items,catalog),
                    'intent_revision':meal[0] if meal else 0,'cart_version':conf['version'],'quantity':quantity,
                    'request_revision':session.get('recommendation_request_revision',0),
                    'candidates':{r['candidate_id']:pool[r['candidate_id']] for r in ranked[:20]}}
        if not force_full and selective_scope:
            session['city_recommendation_cache']={'owner':owner,'binding':binding,'shared':shared,'pool':pool,'graph':graph,
                'projections':projections,'decisions':{row['candidate_id']:row for row in decisions}}
        elif not selective_scope:
            session.pop('city_recommendation_cache',None)
        return {'status':'OK','scope':'complete_city_listings_selective' if selective_scope else 'complete_city_listings_full_recompute','authorization':'NOT_GRANTED',
                'catalog_revision':binding,'city':user['city'],'quantity':quantity,'selection_reference':selection_reference,
                'listings':{did:{'dish_name':indexed[did][1]['name'],
                                  'restaurant_name':indexed[did][0]['name']} for did in pool},
                'candidates':decisions,'ranking':[r['candidate_id'] for r in ranked],
                'execution':{'discovered':len(pool),'recomputed':len(pool)-len(reusable),'reused':len(reusable),
                    'final_verifications':len(ranked),'ranking_rebuilt':True,'fallback':'full_reference' if force_full else fallback,
                    'transitively_affected_nodes':len(affected)}}
