"""Reconstruct a conservative dependency graph for an accepted meal basket.

This is evidence for a reviewed change, not an authorization or an alternative
state store. Checkout and proposal invalidation remain conservative.
"""
from collections import deque
from hashlib import sha256
import json
import time


def decision_id(owner, kind, token_hash):
    """A stable owner-scoped identity, never an actionable bearer token."""
    if (type(owner) is not int or kind not in {'proposal','preview','order'} or not isinstance(token_hash,str)
            or len(token_hash)!=64 or any(ch not in '0123456789abcdef' for ch in token_hash)):
        raise ValueError('Invalid decision identity.')
    return kind+':'+sha256((str(owner)+':'+kind+':'+token_hash).encode()).hexdigest()


def collect_decisions(db, owner, *, now=None):
    """Read active persisted decisions. Missing coverage fails closed."""
    if type(owner) is not int or not db.execute('SELECT 1 FROM users WHERE id=?',(owner,)).fetchone():
        raise ValueError('Unknown graph owner.')
    stamp=time.time() if now is None else now
    records=[]
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'cart_proposals' in tables:
        rows=db.execute('SELECT token_hash,state_hash,proposal FROM cart_proposals WHERE user_id=? AND consumed=0 AND expires_at>? ORDER BY token_hash LIMIT 257',(owner,stamp)).fetchall()
        if len(rows)>256: raise ValueError('Too many active proposal dependencies.')
        for token_hash,state_hash,raw in rows:
            proposal=json.loads(raw)
            if not isinstance(proposal,dict): raise ValueError('Malformed proposal dependency.')
            kind=proposal.get('kind')
            node_type={'meal_allocation':'allocation_proposal','meal_repair':'repair_proposal'}.get(kind,'proposal')
            records.append({'id':decision_id(owner,'proposal',token_hash),'type':node_type,
                            'source_digest':sha256(raw.encode()).hexdigest(),'state_hash':state_hash,
                            'has_verification':isinstance(proposal.get('verification'),dict)})
    if 'confirmations' in tables:
        rows=db.execute('SELECT token_hash,snapshot FROM confirmations WHERE user_id=? AND consumed=0 AND expires_at>? ORDER BY token_hash LIMIT 257',(owner,stamp)).fetchall()
        if len(rows)>256: raise ValueError('Too many active preview dependencies.')
        for token_hash,snapshot in rows:
            records.append({'id':decision_id(owner,'preview',token_hash),'type':'checkout_preview',
                            'source_digest':sha256(snapshot.encode()).hexdigest()})
    return sorted(records,key=lambda r:r['id'])


def collect_order_page(db, owner, *, after=None, limit=128):
    """Bounded archival retrieval; active graph reconstruction never scans history.

    The caller must use one read transaction for a consistent multi-page view.
    Cursors are owner-scoped by the SQL predicate and are not authorization.
    """
    if type(owner) is not int or not db.execute('SELECT 1 FROM users WHERE id=?',(owner,)).fetchone():
        raise ValueError('Unknown graph owner.')
    if type(limit) is not int or not 1<=limit<=256 or (after is not None and (not isinstance(after,str) or not after or len(after)>256)):
        raise ValueError('Invalid archival page.')
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orders'").fetchone():
        return {'records':[],'complete':True,'next_cursor':None,'consistency':'CALLER_TRANSACTION_REQUIRED'}
    rows=db.execute('SELECT id,snapshot FROM orders WHERE user_id=? AND (? IS NULL OR id>?) ORDER BY id LIMIT ?',
                    (owner,after,after,limit+1)).fetchall()
    records=[]
    for order_id,snapshot in rows[:limit]:
        if not isinstance(order_id,str) or not order_id or len(order_id)>256 or not isinstance(snapshot,str) or len(snapshot)>1_000_000:
            raise ValueError('Invalid historical order evidence.')
        try: parsed=json.loads(snapshot)
        except (ValueError,TypeError): raise ValueError('Invalid historical order evidence.') from None
        if not isinstance(parsed,dict): raise ValueError('Invalid historical order evidence.')
        records.append({'id':decision_id(owner,'order',sha256(order_id.encode()).hexdigest()),
                        'type':'order_decision','source_digest':sha256(snapshot.encode()).hexdigest()})
    more=len(rows)>limit
    return {'records':records,'complete':not more,'next_cursor':rows[limit-1][0] if more else None,
            'consistency':'CALLER_TRANSACTION_REQUIRED'}


def build(owner, revision, cart_version, slots, assignment, *, decisions=()):
    if type(owner) is not int or type(revision) is not int or type(cart_version) is not int:
        raise ValueError('Invalid graph revision or owner.')
    nodes=[{'id':'account','type':'account_policy'},
           {'id':'order','type':'order_requirements'},
           {'id':'basket_budget','type':'shared_budget'},
           {'id':'basket','type':'basket_decision'},
           {'id':'checkout','type':'checkout_guard'}]
    edges=[{'source':'checkout','target':'basket','type':'depends_on'},
           {'source':'basket','target':'account','type':'depends_on'},
           {'source':'basket','target':'order','type':'depends_on'},
           {'source':'basket','target':'basket_budget','type':'depends_on'}]
    slot_ids=[s['id'] for s in slots]
    if len(set(slot_ids))!=len(slot_ids) or set(slot_ids)!=set(assignment):
        raise ValueError('Incomplete allocation graph.')
    for slot in slots:
        sid=slot['id']; dish=assignment[sid]
        for prefix,kind in (('slot','meal_slot'),('requirement','requirement'),('lock','lock'),('assignment','assignment')):
            node={'id':prefix+':'+sid,'type':kind}
            if prefix=='assignment': node['dish_id']=dish
            nodes.append(node)
        fact='catalog:'+dish
        if not any(n['id']==fact for n in nodes): nodes.append({'id':fact,'type':'catalog_fact'})
        for target in ('slot:'+sid,'requirement:'+sid,'lock:'+sid,fact,'account','order'):
            edges.append({'source':'assignment:'+sid,'target':target,'type':'depends_on'})
        edges.append({'source':'basket','target':'assignment:'+sid,'type':'depends_on'})
        edges.append({'source':'requirement:'+sid,'target':'slot:'+sid,'type':'scoped_to'})
    for decision in decisions:
        if decision.get('type') not in {'proposal','allocation_proposal','repair_proposal','checkout_preview','order_decision'}:
            raise ValueError('Unsupported persisted decision.')
        node=dict(decision); nodes.append(node)
        if node['type']=='order_decision':
            evidence='evidence:'+node['id']
            nodes.append({'id':evidence,'type':'order_evidence','source_digest':node['source_digest']})
            edges.append({'source':node['id'],'target':evidence,'type':'depends_on'})
            continue
        edges.append({'source':node['id'],'target':'basket','type':'depends_on'})
        if node.get('has_verification'):
            evidence='evidence:'+node['id']
            nodes.append({'id':evidence,'type':'decision_evidence','source_digest':node['source_digest']})
            edges.extend([{'source':node['id'],'target':evidence,'type':'depends_on'},
                          {'source':evidence,'target':'basket','type':'depends_on'}])
    for node in nodes: node['owner']=owner
    graph={'version':2,'owner':owner,'meal_revision':revision,'cart_version':cart_version,
           'nodes':sorted(nodes,key=lambda n:n['id']),
           'edges':sorted(edges,key=lambda e:(e['source'],e['type'],e['target']))}
    validate(graph)
    return graph


def validate(graph):
    if type(graph.get('version')) is not int or graph['version'] not in (1,2):
        raise ValueError('Unsupported intent graph version.')
    nodes=graph['nodes']; ids=[n['id'] for n in nodes]; known=set(ids)
    if len(ids)!=len(known): raise ValueError('Duplicate graph node.')
    if any(n.get('owner')!=graph['owner'] for n in nodes): raise ValueError('Cross-owner graph node.')
    edges=graph['edges']; seen=set()
    for edge in edges:
        key=(edge['source'],edge['type'],edge['target'])
        if edge['source'] not in known or edge['target'] not in known or key in seen:
            raise ValueError('Incomplete or duplicate graph edge.')
        if edge['type'] not in {'depends_on','scoped_to'}: raise ValueError('Unknown graph edge.')
        seen.add(key)
    kinds={n['id']:n['type'] for n in nodes}
    for key,kind in (('account','account_policy'),('order','order_requirements'),
                     ('basket','basket_decision'),('checkout','checkout_guard')):
        if kinds.get(key)!=kind: raise ValueError('Missing graph authority or decision.')
    for node in nodes:
        if node['type']=='meal_slot':
            if not node['id'].startswith('slot:') or kinds.get('assignment:'+node['id'][5:])!='assignment':
                raise ValueError('Missing scoped assignment.')
        if node['type'] in {'order_decision','order_evidence'}:
            digest=node.get('source_digest')
            if not isinstance(digest,str) or len(digest)!=64 or any(ch not in '0123456789abcdef' for ch in digest):
                raise ValueError('Missing order provenance.')
            if node['type']=='order_decision':
                evidence_id='evidence:'+node['id']
                evidence=next((item for item in nodes if item['id']==evidence_id),None)
                if ((node['id'],'depends_on',evidence_id) not in seen or evidence is None
                        or evidence.get('type')!='order_evidence' or evidence.get('source_digest')!=digest):
                    raise ValueError('Missing or inconsistent order evidence.')
        if node['type'] in {'proposal','allocation_proposal','repair_proposal','checkout_preview','decision_evidence'}:
            if (not isinstance(node.get('source_digest'),str) or len(node['source_digest'])!=64 or
                    any(ch not in '0123456789abcdef' for ch in node['source_digest'])):
                raise ValueError('Missing decision provenance.')
            if (node['id'],'depends_on','basket') not in seen:
                raise ValueError('Missing decision dependency.')
            if node.get('has_verification') and (node['id'],'depends_on','evidence:'+node['id']) not in seen:
                raise ValueError('Missing decision evidence.')
    required={('checkout','depends_on','basket'),('basket','depends_on','account'),('basket','depends_on','order')}
    if graph['version']==2 or 'basket_budget' in kinds:
        if kinds.get('basket_budget')!='shared_budget':
            raise ValueError('Invalid shared budget dependency.')
        required.add(('basket','depends_on','basket_budget'))
    for node in nodes:
        if node['type']!='assignment': continue
        if not node['id'].startswith('assignment:') or not isinstance(node.get('dish_id'),str):
            raise ValueError('Invalid assignment graph node.')
        sid=node['id'][len('assignment:'):]
        for prefix,kind in (('slot','meal_slot'),('requirement','requirement'),('lock','lock')):
            if kinds.get(prefix+':'+sid)!=kind: raise ValueError('Missing scoped dependency.')
        fact='catalog:'+node['dish_id']
        if kinds.get(fact)!='catalog_fact': raise ValueError('Missing catalog dependency.')
        required.add(('basket','depends_on',node['id']))
        required.add(('requirement:'+sid,'scoped_to','slot:'+sid))
        required.update((node['id'],'depends_on',target) for target in
                        ('slot:'+sid,'requirement:'+sid,'lock:'+sid,fact,'account','order'))
    if not required<=seen: raise ValueError('Incomplete graph dependency coverage.')
    # Detect dependency cycles independently of scope annotation edges.
    adjacency={node:[] for node in ids}
    for edge in edges:
        if edge['type']=='depends_on': adjacency[edge['source']].append(edge['target'])
    visiting=set(); done=set()
    def visit(node):
        if node in visiting: raise ValueError('Cyclic graph dependency.')
        if node in done: return
        visiting.add(node)
        for target in adjacency[node]: visit(target)
        visiting.remove(node); done.add(node)
    for node in ids: visit(node)


def affected(graph, changed, *, owner=None, meal_revision=None, cart_version=None):
    validate(graph)
    if ((owner is not None and owner!=graph['owner']) or
        (meal_revision is not None and meal_revision!=graph['meal_revision']) or
        (cart_version is not None and cart_version!=graph['cart_version'])):
        raise ValueError('Stale or cross-owner graph.')
    known={node['id'] for node in graph['nodes']}
    if not set(changed)<=known: raise ValueError('Unknown changed dependency.')
    reverse={node:[] for node in known}
    for edge in graph['edges']:
        if edge['type']=='depends_on': reverse[edge['target']].append(edge['source'])
    visited=set(changed); queue=deque(changed)
    while queue:
        for dependent in reverse[queue.popleft()]:
            if dependent not in visited: visited.add(dependent); queue.append(dependent)
    return sorted(visited-set(changed))


def serialize(graph):
    validate(graph)
    return json.dumps(graph,sort_keys=True,separators=(',',':'))


def fact_digest(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()


def catalog_facts(catalog, ids):
    """Project actual listings and their restaurant evidence by dish identity."""
    ids=set(ids)
    facts={}
    ambiguous=set()
    for restaurant in catalog:
        for dish in restaurant['dishes']:
            key=dish['id']
            if key not in ids:
                continue
            if key in facts:
                ambiguous.add(key)
            facts[key]={
                'restaurant_id':restaurant['id'],
                'digest':fact_digest([{k:v for k,v in restaurant.items() if k!='dishes'},dish]),
            }
    return {key: None if key in ambiguous else facts.get(key) for key in sorted(ids)}


def allocation_facts(user, conf, slots, assignment, catalog):
    """Keep field-level constraint evidence without retaining private values."""
    scoped={
        'account':{key:value for key,value in user.items() if key!='budget'},
        'order':{key:value for key,value in conf.items() if key not in {'version','budget_paise'}},
        'basket_budget':{'profile_budget':user.get('budget'),'request_budget':conf.get('budget_paise')},
    }
    for slot in slots:
        sid=slot['id']
        scoped['requirement:'+sid]=slot.get('requirements') or {}
        scoped['slot:'+sid]={'quantity':slot['quantity'],'dish_id':slot.get('dish_id')}
        scoped['lock:'+sid]={'locked':slot['locked']}
    return {
        'constraints':{node:{key:fact_digest(value) for key,value in fields.items()}
                       for node,fields in scoped.items()},
        'listings':catalog_facts(catalog,assignment.values()),
    }


def changed_fields(previous, current):
    return sorted(key for key in previous.keys() | current.keys()
                  if key not in previous or key not in current or previous[key]!=current[key])


def listing_changes(db, previous, current, before_catalog, after_catalog):
    """Return changed listing identities, including changes later reverted."""
    from backend import catalog_revision
    changes={key:['listing'] for key in changed_fields(previous,current)}
    for key,value in current.items():
        if value is None:
            changes[key]=['listing_unavailable_or_ambiguous']
    if before_catalog==after_catalog and after_catalog is not None:
        return changes
    # Bound synchronous history reads and never infer unchanged evidence from
    # matching current values outside the retained slice.
    distance=(after_catalog['revision']-before_catalog['revision']
              if after_catalog and before_catalog else -1)
    history=(catalog_revision.changes_between(db,before_catalog,after_catalog)
             if 0<distance<=256 else None)
    if history is None:
        for key in current:
            changes.setdefault(key,[]).append('history_unavailable')
    else:
        for entry in history:
            for kind, identity, field in entry['details']:
                if kind=='catalog' and field!='candidate_order' or kind not in {'catalog','dish','restaurant'}:
                    for key in current:
                        changes.setdefault(key,[]).append('unclassified_catalog_change')
                    continue
                for key,fact in current.items():
                    if (kind=='dish' and identity==key or
                            kind=='restaurant' and fact and identity==fact['restaurant_id']):
                        changes.setdefault(key,[]).append(field)
    return changes


def allocation_changes(db, graph, previous, current, before_catalog, after_catalog):
    """Propagate actual facts plus intervening ledger changes through assignments."""
    changes={}
    for node, fields in current['constraints'].items():
        changed=changed_fields(previous['constraints'].get(node,{}),fields)
        if changed:
            changes[node]=changed
    changes.update({'catalog:'+key:fields for key,fields in listing_changes(
        db,previous['listings'],current['listings'],before_catalog,after_catalog).items()})
    return {
        'changed':{node:sorted(set(fields)) for node,fields in changes.items()},
        'affected':affected(graph,changes),
    }


def recommendation_evidence_graph(owner, context, candidates, catalog):
    """Describe current verified recommendation dependencies; never grants authority.

    The context is ephemeral; recovery must obtain fresh evidence. The complete
    account/cart/catalog fingerprint is intentionally conservative: selective
    reuse is not supported by this evidence-only projection.
    """
    if type(owner) is not int or context.get('owner')!=owner:
        raise ValueError('Invalid recommendation owner.')
    context_id=context.get('id'); fingerprint=context.get('fingerprint')
    if not isinstance(context_id,str) or not isinstance(fingerprint,str) or len(fingerprint)!=64:
        raise ValueError('Missing recommendation binding.')
    def digest(value):
        return sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
    def identity(kind,value): return kind+':'+digest([owner,kind,value])
    cid=identity('recommendation_context',context_id)
    state_id=identity('state_binding',fingerprint)
    nodes=[{'id':cid,'type':'recommendation_context','owner':owner},
           {'id':state_id,'type':'state_binding','owner':owner,'digest':fingerprint}]
    edges=[{'source':cid,'target':state_id,'type':'depends_on'}]
    indexed={}; duplicates=set()
    for restaurant in catalog:
        for dish in restaurant.get('dishes',[]):
            key=dish.get('id')
            if key in indexed: duplicates.add(key)
            else: indexed[key]=(restaurant,dish)
    seen=set()
    for row in candidates:
        if row.get('status')!='VERIFIED': continue
        candidate=row.get('candidate_id')
        if candidate in seen or candidate in duplicates or candidate not in indexed:
            raise ValueError('Invalid verified recommendation identity.')
        seen.add(candidate); restaurant,dish=indexed[candidate]
        if context.get('restaurant_ids',{}).get(candidate)!=restaurant.get('id'):
            raise ValueError('Recommendation restaurant binding changed.')
        restaurant_facts={key:value for key,value in restaurant.items() if key!='dishes'}
        fact_digest=digest({'restaurant':restaurant_facts,'dish':dish})
        candidate_id=identity('recommendation_candidate',[context_id,candidate])
        fact_id=identity('catalog_fact',[candidate,fact_digest])
        evidence_id=identity('recommendation_evidence',[context_id,candidate,digest(row)])
        nodes.extend([{'id':candidate_id,'type':'recommendation_candidate','owner':owner},
                      {'id':fact_id,'type':'catalog_fact','owner':owner,'digest':fact_digest},
                      {'id':evidence_id,'type':'recommendation_evidence','owner':owner,'digest':digest(row)}])
        edges.extend([{'source':candidate_id,'target':cid,'type':'depends_on'},
                      {'source':candidate_id,'target':fact_id,'type':'depends_on'},
                      {'source':candidate_id,'target':evidence_id,'type':'depends_on'}])
    if len({node['id'] for node in nodes})!=len(nodes): raise ValueError('Duplicate recommendation graph identity.')
    return {'version':1,'scope':'ephemeral_verified_evidence','owner':owner,
            'cart_version':context.get('cart_version'),'intent_revision':context.get('intent_revision'),
            'request_revision':context.get('draft_revision'),'authorization':'NOT_GRANTED',
            'selective_invalidation':'DISABLED',
            'nodes':sorted(nodes,key=lambda n:n['id']),
            'edges':sorted(edges,key=lambda e:(e['source'],e['type'],e['target']))}


def recommendation_affected(graph, changed):
    """Traverse only a well-formed ephemeral recommendation evidence graph."""
    if graph.get('scope')!='ephemeral_verified_evidence' or graph.get('authorization')!='NOT_GRANTED':
        raise ValueError('Invalid recommendation graph.')
    nodes=graph.get('nodes',[]); owner=graph.get('owner'); ids={n.get('id') for n in nodes}
    if len(ids)!=len(nodes) or any(n.get('owner')!=owner for n in nodes) or not set(changed)<=ids:
        raise ValueError('Invalid recommendation graph nodes.')
    kinds={node['id']:node.get('type') for node in nodes}
    contexts=[key for key,value in kinds.items() if value=='recommendation_context']
    states=[key for key,value in kinds.items() if value=='state_binding']
    if len(contexts)!=1 or len(states)!=1 or any(value not in {'recommendation_context','state_binding','recommendation_candidate','catalog_fact','recommendation_evidence'} for value in kinds.values()):
        raise ValueError('Incomplete recommendation dependencies.')
    for node in nodes:
        if node['type'] in {'state_binding','catalog_fact','recommendation_evidence'}:
            digest=node.get('digest')
            if not isinstance(digest,str) or len(digest)!=64 or any(ch not in '0123456789abcdef' for ch in digest):
                raise ValueError('Missing recommendation digest.')
    reverse={key:[] for key in ids};seen=set()
    for edge in graph.get('edges',[]):
        key=(edge.get('source'),edge.get('type'),edge.get('target'))
        if key[1]!='depends_on' or key[0] not in ids or key[2] not in ids or key in seen:
            raise ValueError('Invalid recommendation graph edge.')
        seen.add(key);reverse[key[2]].append(key[0])
    required={(contexts[0],'depends_on',states[0])}
    for candidate,kind in kinds.items():
        if kind!='recommendation_candidate': continue
        required.add((candidate,'depends_on',contexts[0]))
        facts=[target for source,_,target in seen if source==candidate and kinds[target]=='catalog_fact']
        evidence=[target for source,_,target in seen if source==candidate and kinds[target]=='recommendation_evidence']
        if len(facts)!=1 or len(evidence)!=1:
            raise ValueError('Missing candidate-specific dependency.')
    if not required<=seen or len(seen)!=1+3*sum(kind=='recommendation_candidate' for kind in kinds.values()):
        raise ValueError('Incomplete recommendation dependency coverage.')
    found=set(changed);queue=deque(changed)
    while queue:
        for value in reverse[queue.popleft()]:
            if value not in found:found.add(value);queue.append(value)
    return sorted(found-set(changed))


def city_recommendation_graph(owner, pool):
    """Build the bounded city-discovery dependency slice; no authorization."""
    if type(owner) is not int or not isinstance(pool,dict) or len(pool)>20:
        raise ValueError('Invalid city graph scope')
    def key(kind,value):
        return kind+':'+sha256(json.dumps([owner,kind,value],sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
    nodes=[{'id':x,'type':x,'owner':owner} for x in ('policy','pool','discovery','ranking','result')]
    edges=[{'source':'discovery','target':'pool','type':'depends_on'},
           {'source':'ranking','target':'discovery','type':'depends_on'},
           {'source':'result','target':'ranking','type':'depends_on'}]
    restaurants={}
    for dish,rid in sorted(pool.items()):
        if not isinstance(dish,str) or not dish or not isinstance(rid,str) or not rid:raise ValueError('Invalid identity')
        did=key('dish_fact',dish);cid=key('candidate',dish)
        if rid not in restaurants:
            restaurants[rid]=key('restaurant_fact',rid)
            nodes.append({'id':restaurants[rid],'type':'restaurant_fact','owner':owner,'entity':rid})
        nodes.extend([{'id':did,'type':'dish_fact','owner':owner,'entity':dish},
                      {'id':cid,'type':'candidate','owner':owner,'entity':dish}])
        for target in (did,restaurants[rid],'policy'):
            edges.append({'source':cid,'target':target,'type':'depends_on'})
        edges.append({'source':'ranking','target':cid,'type':'depends_on'})
    return {'scope':'city_listings_bounded_v1','owner':owner,'authorization':'NOT_GRANTED',
            'nodes':sorted(nodes,key=lambda n:n['id']),'edges':sorted(edges,key=lambda e:(e['source'],e['target']))}


def city_recommendation_affected(graph,pool,changed):
    """Validate the complete declared graph then traverse dependent edges."""
    expected=city_recommendation_graph(graph.get('owner'),pool)
    if graph!=expected:raise ValueError('Incomplete city graph')
    ids={node['id'] for node in graph['nodes']}
    if not isinstance(changed,(list,set,tuple)) or not set(changed)<=ids:raise ValueError('Unknown city graph source')
    reverse={key:[] for key in ids}
    for edge in graph['edges']:reverse[edge['target']].append(edge['source'])
    found=set(changed);queue=deque(changed)
    while queue:
        for node in reverse[queue.popleft()]:
            if node not in found:found.add(node);queue.append(node)
    return sorted(found-set(changed))
