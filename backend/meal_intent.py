"""Owner-scoped, revisioned meal slots; profile and cart policy stay authoritative."""
from contextlib import closing
from hashlib import sha256
import json
import re
import time
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from backend import catalog_revision, commerce, contract_recovery
from backend.policy import normalize_allergen


class Requirements(BaseModel):
    model_config = ConfigDict(extra='forbid')
    diet: Literal['veg','jain','eggetarian'] | None = None
    required_kind: Literal['veg','egg','meat'] | None = None
    allergens: list[str] = Field(default_factory=list,max_length=20)
    budget_paise: int | None = Field(default=None,strict=True,ge=0,le=1_000_000_000)
    min_spice_level: int | None = Field(default=None,strict=True,ge=1,le=5)
    max_spice_level: int | None = Field(default=None,strict=True,ge=1,le=5)

    @model_validator(mode='after')
    def valid_requirements(self):
        if any(not isinstance(a,str) or not a.strip() or len(a)>120 for a in self.allergens): raise ValueError('Invalid allergen')
        if self.min_spice_level is not None and self.max_spice_level is not None and self.min_spice_level>self.max_spice_level: raise ValueError('Invalid spice range')
        if ((self.diet in ('veg','jain') and self.required_kind in ('egg','meat')) or
                (self.diet=='eggetarian' and self.required_kind=='meat')):
            raise ValueError('Dish class conflicts with the meal diet.')
        if 'allergens' in self.model_fields_set:
            self.allergens=sorted({normalize_allergen(a) for a in self.allergens})
        return self
from backend.dev_api import connect


class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(strict=True, ge=0)
    operation: Literal['add_slot','remove_slot','set_quantity','select','lock','unlock','set_requirements']
    slot_id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,40}$')
    quantity: int | None = Field(default=None, strict=True, ge=1, le=20)
    dish_id: str | None = Field(default=None, min_length=1, max_length=120)
    requirements: Requirements | None = None

    @model_validator(mode='after')
    def exact_fields(self):
        if (self.operation in ('add_slot','set_quantity')) != (self.quantity is not None):
            raise ValueError('Quantity is required only for add or quantity edits.')
        if (self.operation == 'select') != (self.dish_id is not None):
            raise ValueError('Dish is required only for selection.')
        if (self.operation == 'set_requirements') != (self.requirements is not None):
            raise ValueError('Requirements are required only for a requirements edit.')
        return self


def setup(db):
    db.execute('CREATE TABLE IF NOT EXISTS meal_intents (user_id INTEGER PRIMARY KEY REFERENCES users(id), revision INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0), state TEXT NOT NULL)')


def read(db_path, uid):
    with closing(connect(db_path)) as db:
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():
            raise commerce.Rejected('Profile not found.')
        setup(db)
        row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        return {'revision':row[0], **json.loads(row[1])} if row else {'revision':0,'slots':[]}


def _update_requirements(slot, requirements):
    values={**(slot.get('requirements') or {}),**requirements.model_dump(exclude_unset=True)}
    try:
        slot['requirements']=Requirements.model_validate(values).model_dump()
    except ValidationError as error:
        raise commerce.Rejected(error.errors()[0]['msg']) from None
    slot['requirements_source']='explicit_user_slot'


def _revalidate_draft(user, conf, catalog, slots, *, protected=()):
    """Drop only incompatible, unlocked draft selections. Report locked conflicts."""
    from backend import allocation_verifier
    local={**conf,'budget_paise':1_000_000_000}
    impact=[]
    for slot in slots:
        dish=slot.get('dish_id')
        if not dish:
            continue
        verdict=allocation_verifier.verify(user,local,catalog,[slot],[dish])
        if verdict['status']=='VERIFIED':
            continue
        if slot['id'] in protected:
            raise commerce.Rejected('A newly selected or locked meal cannot be verified.')
        if not slot['locked']:
            slot['dish_id']=None
        impact.append({'slot_id':slot['id'],'dish_id':dish,
                       'status':'LOCKED_CONFLICT' if slot['locked'] else 'SELECTION_INVALIDATED',
                       'verification':verdict})
    return impact


def edit(db_path, uid, change):
    if not isinstance(change,Edit): change=Edit.model_validate(change)
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        try: contract_recovery.assert_clear(db,uid)
        except contract_recovery.Pending as error: raise commerce.Rejected(str(error)) from None
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): raise commerce.Rejected('Profile not found.')
        setup(db)
        row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        revision,state=(row[0],json.loads(row[1])) if row else (0,{'slots':[]})
        if revision != change.expected_revision: raise commerce.Rejected('Meal intent changed; review it again.')
        slots=state['slots']; slot=next((s for s in slots if s['id']==change.slot_id),None)
        if change.operation=='add_slot':
            if slot or len(slots)>=4: raise commerce.Rejected('Meal slot already exists or the four-slot limit was reached.')
            slots.append({'id':change.slot_id,'quantity':change.quantity,'dish_id':None,'locked':False,'source':'explicit_user'})
        else:
            if slot is None: raise commerce.Rejected('Meal slot not found.')
            if change.operation=='unlock':
                if not slot['locked']: raise commerce.Rejected('Meal slot is not locked.')
                slot['locked']=False
            elif change.operation=='lock':
                if not slot['dish_id'] or slot['locked']: raise commerce.Rejected('Select an unlocked dish first.')
                slot['locked']=True
            elif slot['locked']:
                raise commerce.Rejected('Unlock this meal before changing it.')
            elif change.operation=='remove_slot': slots.remove(slot)
            elif change.operation=='set_quantity': slot['quantity']=change.quantity
            elif change.operation=='set_requirements':
                _update_requirements(slot,change.requirements)
            elif change.operation=='select':
                user=commerce.profile(db,uid); conf=commerce.settings(db,uid)
                # A selection is a draft, never a cart mutation. Check current
                # mandatory policy, budget and ETA before accepting it.
                commerce.snapshot(user,conf,{change.dish_id:slot['quantity']},commerce.catalog(db))
                from backend import allocation_verifier
                trial={**slot,'dish_id':change.dish_id}
                if allocation_verifier.verify(user,conf,commerce.catalog(db),[trial],[change.dish_id])['status']!='VERIFIED':
                    raise commerce.Rejected('Dish does not meet this meal requirement or evidence is unknown.')
                slot['dish_id']=change.dish_id
        conf=commerce.settings(db,uid)
        if sum(s['quantity'] for s in slots)>20:
            raise commerce.Rejected('At most 20 portions are supported.')
        draft=[]
        if change.operation in {'set_quantity','set_requirements','lock'} and slot.get('dish_id'):
            draft=_revalidate_draft(commerce.profile(db,uid),conf,commerce.catalog(db),[slot],
                                    protected={slot['id']} if change.operation=='lock' else ())
        db.execute('UPDATE cart_settings SET version=? WHERE user_id=?',(conf['version']+1,uid))
        db.execute('INSERT INTO meal_intents(user_id,revision,state) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET revision=excluded.revision,state=excluded.state',
                   (uid,revision+1,json.dumps(state,sort_keys=True,separators=(',',':'))))
        return {'revision':revision+1,**state,'cart_version':conf['version']+1,
                **({'draft_selection_impact':draft} if draft else {})}


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(strict=True,ge=0)
    candidates: dict[str,list[str]] = Field(max_length=4)


class ExitRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(strict=True,ge=0)
    expected_cart_version: int = Field(strict=True,ge=0)
    confirm_exit: Literal[True]

    @model_validator(mode='before')
    @classmethod
    def explicit_confirmation(cls, value):
        if not isinstance(value,dict) or value.get('confirm_exit') is not True:
            raise ValueError('Explicit exit confirmation is required.')
        return value


def exit_planning(db_path,uid,request):
    """Explicitly discard meal planning while keeping cart and restrictions."""
    if not isinstance(request,ExitRequest): request=ExitRequest.model_validate(request)
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        try: contract_recovery.assert_clear(db,uid)
        except contract_recovery.Pending as error: raise commerce.Rejected(str(error)) from None
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): raise commerce.Rejected('Profile not found.')
        setup(db)
        row=db.execute('SELECT revision FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        revision=row[0] if row else 0
        conf=commerce.settings(db,uid)
        if revision!=request.expected_revision or conf['version']!=request.expected_cart_version:
            raise commerce.Rejected('Meal intent or cart changed; review before exiting.')
        for table in ('meal_allocations','meal_allocation_fingerprints'):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                db.execute(f'DELETE FROM {table} WHERE user_id=?',(uid,))
        # Retain a monotonic revision so stale edits cannot recreate old state.
        db.execute("INSERT INTO meal_intents(user_id,revision,state) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET revision=excluded.revision,state=excluded.state",
                   (uid,revision+1,'{"slots":[]}'))
        db.execute('UPDATE cart_settings SET version=version+1 WHERE user_id=?',(uid,))
        return {'status':'EXITED','revision':revision+1,'cart_version':conf['version']+1}


def plan(db_path, uid, request):
    from backend import planning, allocation_verifier
    if not isinstance(request,PlanRequest): request=PlanRequest.model_validate(request)
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): raise commerce.Rejected('Profile not found.')
        setup(db)
        row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        revision,state=(row[0],json.loads(row[1])) if row else (0,{'slots':[]})
        if revision!=request.expected_revision: raise commerce.Rejected('Meal intent changed; review it again.')
        slots=state['slots']
        if not slots or set(request.candidates)!= {s['id'] for s in slots}: raise commerce.Rejected('Supply candidates for each meal slot.')
        candidates=[]
        for slot in slots:
            choices=request.candidates[slot['id']]
            if not 1<=len(choices)<=20 or any(not isinstance(x,str) or not x or len(x)>120 for x in choices):
                raise commerce.Rejected('Invalid meal candidates.')
            if slot['locked']:
                if slot['dish_id'] not in choices: raise commerce.Rejected('Locked meal is not in the candidate list; review the lock.')
                choices=[slot['dish_id']]
            candidates.append(choices)
        user=commerce.profile(db,uid); conf=commerce.settings(db,uid); catalog=commerce.catalog(db)
        indexed={dish['id']:(restaurant,dish) for restaurant in catalog for dish in restaurant['dishes']}
        unavailable_locked=[]
        for slot in slots:
            if slot['locked']:
                found=indexed.get(slot['dish_id'])
                if (not found or found[0].get('open') is not True or found[1].get('available') is not True
                        or found[0]['city'].casefold()!=user['city'].casefold()):
                    unavailable_locked.append(slot['id'])
        if unavailable_locked:
            return {'status':'NEEDS_USER_DECISION','reason':'locked_selection_unavailable',
                    'slot_ids':unavailable_locked,'intent_revision':revision,
                    'search_complete':False,'checked':0}
        try:
            result=planning.plan_basket(user,conf,catalog,candidates,quantities=[s['quantity'] for s in slots],
                slot_validator=lambda choice: allocation_verifier.verify(user,conf,catalog,slots,choice),hybrid=True)
        except ValueError as error: raise commerce.Rejected(str(error)) from None
        result['intent_revision']=revision
        result['cart_version']=conf['version']
        if result['status']=='INFEASIBLE' and result['search_complete']:
            from backend.conflict_diagnosis import diagnose_slot_budgets
            result['diagnosis']=diagnose_slot_budgets(user,conf,catalog,slots,candidates)
        if result['status']=='FEASIBLE':
            checked=allocation_verifier.verify(user,conf,catalog,slots,result['slot_assignments'])
            result['verification']=checked
            if checked['status']!='VERIFIED' or checked['subtotal_paise']!=result['snapshot']['total_paise']:
                result={'status':'UNKNOWN','verification':checked,'intent_revision':revision,'cart_version':conf['version'],
                        'search_complete':result['search_complete'],'checked':result['checked']}
        return result


def ensure_allocation_quantities(db):
    """Extend the existing allocation record, without creating a second store."""
    columns={row[1] for row in db.execute('PRAGMA table_info(meal_allocations)')}
    if columns and 'accepted_quantities' not in columns:
        db.execute('ALTER TABLE meal_allocations ADD COLUMN accepted_quantities TEXT')


def bind_allocation_dependencies(db, uid, revision, slots, assignment, user, conf, catalog):
    from backend import intent_graph
    if not any(row[1]=='dependency_evidence' for row in db.execute('PRAGMA table_info(meal_allocations)')):
        db.execute('ALTER TABLE meal_allocations ADD COLUMN dependency_evidence TEXT')
    evidence={
        'owner':uid,'intent_revision':revision,'cart_version':conf['version'],
        'assignment':assignment,'catalog_revision':catalog_revision.current(db),
        'recovery_binding':getattr(db,'recovery_binding',None),
        'facts':intent_graph.allocation_facts(user,conf,slots,assignment,catalog),
    }
    raw=commerce.canonical(evidence)
    if not any(row[1]=='dependency_sha256' for row in db.execute('PRAGMA table_info(meal_allocation_fingerprints)')):
        db.execute('ALTER TABLE meal_allocation_fingerprints ADD COLUMN dependency_sha256 TEXT')
    db.execute('UPDATE meal_allocations SET dependency_evidence=? WHERE user_id=?',(raw,uid))
    db.execute('UPDATE meal_allocation_fingerprints SET dependency_sha256=? WHERE user_id=?',
               (sha256(raw.encode()).hexdigest(),uid))


def _allocation_dependency_impact(db, uid, row, revision, slots, assignment, user, conf, catalog):
    from backend import intent_graph
    if not row[4]:
        return None
    try:
        saved=json.loads(row[4])
        if (saved['owner']!=uid or saved['intent_revision']!=row[0] or
                saved['cart_version']!=row[1] or saved['assignment']!=assignment or
                saved['recovery_binding']!=getattr(db,'recovery_binding',None)):
            return None
        binding=catalog_revision.current(db)
        if binding is None or saved['catalog_revision'] is None:
            return None
        graph=intent_graph.build(uid,revision,conf['version'],slots,assignment)
        facts=intent_graph.allocation_facts(user,conf,slots,assignment,catalog)
        if (saved['facts']['constraints'].keys()!=facts['constraints'].keys() or
                saved['facts']['listings'].keys()!=facts['listings'].keys()):
            return None
        result=intent_graph.allocation_changes(db,graph,saved['facts'],facts,saved['catalog_revision'],binding)
        result['preserved_slots']=[slot['id'] for slot in slots
                                   if 'assignment:'+slot['id'] not in result['affected']]
        result['approval_requires_review']=(conf['version']!=row[1] or revision!=row[0] or
                                            binding!=saved['catalog_revision'] or bool(result['affected']))
        return result
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def allocation_state(db, uid):
    """Compare the accepted slot assignment with actual cart, then recheck facts."""
    from collections import Counter
    from backend import allocation_verifier
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_allocations'").fetchone():
        return {'status':'NONE'}
    columns={r[1] for r in db.execute('PRAGMA table_info(meal_allocations)')}
    quantity_column='accepted_quantities' if 'accepted_quantities' in columns else 'NULL'
    dependency_column='dependency_evidence' if 'dependency_evidence' in columns else 'NULL'
    row=db.execute(f'SELECT intent_revision,cart_version,assignment,{quantity_column},{dependency_column} FROM meal_allocations WHERE user_id=?',(uid,)).fetchone()
    if not row: return {'status':'NONE'}
    intent=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
    assignment=json.loads(row[2])
    if not intent: return {'status':'SUPERSEDED','assignment':assignment}
    slots=json.loads(intent[1])['slots']
    # A legacy row lacks the per-slot quantities originally accepted. They
    # can be reconstructed only while the intent revision still matches;
    # equal dish totals cannot prove how portions were assigned to slots.
    if not row[3] and intent[0]!=row[0]:
        return {'status':'REQUIRES_RECONCILIATION','assignment':assignment,
                'reason':'accepted_quantities_unavailable'}
    quantities=json.loads(row[3]) if row[3] else {s['id']:s['quantity'] for s in slots}
    if (not isinstance(quantities,dict) or set(quantities)!=set(assignment) or
            any(type(q) is not int or q<1 or q>20 for q in quantities.values())):
        return {'status':'REQUIRES_RECONCILIATION','assignment':assignment}
    expected=Counter()
    for sid,dish in assignment.items():
        expected[dish]+=quantities[sid]
    actual=commerce.rows(db,uid)
    if dict(expected)!=actual: return {'status':'REQUIRES_RECONCILIATION','assignment':assignment}
    current_slots={s['id'] for s in slots}
    if set(assignment)!=current_slots:
        return {'status':'REQUIRES_RECONCILIATION','assignment':assignment,'accepted_quantities':quantities,
                'slot_changes':{'added':sorted(current_slots-assignment.keys()),
                                'removed':sorted(assignment.keys()-current_slots)}}
    user=commerce.profile(db,uid); conf=commerce.settings(db,uid); catalog=commerce.catalog(db)
    fingerprint_columns={r[1] for r in db.execute('PRAGMA table_info(meal_allocation_fingerprints)')}
    anchor_column='dependency_sha256' if 'dependency_sha256' in fingerprint_columns else 'NULL'
    saved=(db.execute(f'SELECT state_hash,{anchor_column} FROM meal_allocation_fingerprints WHERE user_id=?',
                      (uid,)).fetchone() if fingerprint_columns else None)
    evidence_bound=(saved and saved[1] and isinstance(row[4],str) and
                    sha256(row[4].encode()).hexdigest()==saved[1])
    dependencies=(_allocation_dependency_impact(db,uid,row,intent[0],slots,assignment,user,conf,catalog)
                  if evidence_bound else None)
    evidence={'dependencies':dependencies} if dependencies is not None else {}
    verified=allocation_verifier.verify(user,conf,catalog,slots,[assignment[s['id']] for s in slots])
    local_conf={**conf,'budget_paise':1_000_000_000}
    per_slot=[{'slot_id':s['id'],'dish_id':assignment[s['id']],'locked':s['locked'],
               'verification':allocation_verifier.verify(user,local_conf,catalog,[s],[assignment[s['id']]])}
              for s in slots]
    requirement_status=('COMPATIBLE' if verified['status']=='VERIFIED' else
                        'LOCKED_CONFLICT' if any(x['locked'] and x['verification']['status']=='INVALID' for x in per_slot) else
                        'MISSING_INFORMATION' if verified['status']=='UNKNOWN' else 'REQUIRES_RECONCILIATION')
    quantity_changes=[{'slot_id':s['id'],'accepted_quantity':quantities[s['id']],
                       'requested_quantity':s['quantity'],'delta':s['quantity']-quantities[s['id']]}
                      for s in slots if quantities[s['id']]!=s['quantity']]
    if quantity_changes:
        return {'status':'REQUIRES_RECONCILIATION','requirement_status':requirement_status,
                'assignment':assignment,'accepted_quantities':quantities,'quantity_changes':quantity_changes,
                'verification':verified,'slot_verification':per_slot,**evidence}
    if intent[0]!=row[0]:
        return {'status':'SUPERSEDED','requirement_status':requirement_status,'assignment':assignment,
                'accepted_quantities':quantities,'verification':verified,'slot_verification':per_slot,**evidence}
    if verified['status']!='VERIFIED':
        return {'status':'REQUIRES_REVALIDATION','requirement_status':requirement_status,'assignment':assignment,'accepted_quantities':quantities,
                'verification':verified,'slot_verification':per_slot,**evidence}
    from backend import proposals
    current_hash=proposals.state_fingerprint(db,user,conf,actual,catalog)
    legacy_match=row[4] is None and saved and saved[1] is None and saved[0]==current_hash
    scoped_match=saved and dependencies is not None and not dependencies['affected']
    return {'status':'CONSISTENT' if conf['version']==row[1] and (legacy_match or scoped_match) else 'REQUIRES_REVALIDATION',
            'assignment':assignment,'accepted_quantities':quantities,'verification':verified,'accepted_cart_version':row[1],
            'cart_version':conf['version'],**evidence}


def reconciliation(db_path, uid):
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): raise commerce.Rejected('Profile not found.')
        return allocation_state(db,uid)


class BatchEdit(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision: int = Field(strict=True,ge=0)
    expected_cart_version: int = Field(strict=True,ge=0)
    operations: list[Edit] = Field(min_length=0,max_length=12)
    budget_paise: int | None = Field(default=None,strict=True,ge=0,le=1_000_000_000)
    request_allergens: list[str] = Field(default_factory=list,max_length=20)
    expected_impact_hash: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')

    @model_validator(mode='after')
    def validate_batch(self):
        if not self.operations and self.budget_paise is None and not self.request_allergens:
            raise ValueError('A requirement change is required.')
        if any(op.expected_revision != self.expected_revision for op in self.operations):
            raise ValueError('Each operation must use the reviewed revision.')
        if any(not a.strip() or len(a)>120 for a in self.request_allergens):
            raise ValueError('Invalid order exclusion.')
        return self


def _counterfactual_state(db,uid,revision,state,conf):
    """Conservative owner-bound state, evaluated in the current transaction."""
    return sha256(commerce.canonical({'owner':uid,'revision':revision,'intent':state,
        'user':commerce.profile(db,uid),'constraints':conf,'items':commerce.rows(db,uid),
        'catalog':commerce.catalog(db),'allocation':allocation_state(db,uid)}).encode()).hexdigest()


def batch(db_path,uid,request,*,apply=False,counterfactual=None):
    """Validate or atomically apply a reviewed sequence of scoped edits."""
    if not isinstance(request,BatchEdit): request=BatchEdit.model_validate(request)
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        try: contract_recovery.assert_clear(db,uid)
        except contract_recovery.Pending as error: raise commerce.Rejected(str(error)) from None
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): raise commerce.Rejected('Profile not found.')
        setup(db); row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        revision,state=(row[0],json.loads(row[1])) if row else (0,{'slots':[]})
        original_state=json.loads(json.dumps(state))
        conf=commerce.settings(db,uid)
        if revision!=request.expected_revision or conf['version']!=request.expected_cart_version:
            raise commerce.Rejected('Meal intent or cart changed; review again.')
        if counterfactual is not None and _counterfactual_state(db,uid,revision,state,conf)!=counterfactual.get('state_hash'):
            raise commerce.Rejected('Counterfactual evidence is stale; diagnose again.')
        slots=state['slots']
        accepted=allocation_state(db,uid)
        for op in request.operations:
            slot=next((s for s in slots if s['id']==op.slot_id),None)
            if op.operation=='add_slot':
                if slot or len(slots)>=4: raise commerce.Rejected('Duplicate meal or four-slot limit.')
                slots.append({'id':op.slot_id,'quantity':op.quantity,'dish_id':None,'locked':False,'source':'explicit_user'})
            elif slot is None: raise commerce.Rejected('Meal slot not found.')
            elif op.operation=='unlock':
                if not slot['locked']: raise commerce.Rejected('Meal is not locked.')
                slot['locked']=False
            elif op.operation=='lock':
                if not slot['dish_id'] and accepted.get('assignment') and slot['id'] in accepted['assignment']:
                    slot['dish_id']=accepted['assignment'][slot['id']]
                if slot['locked'] or not slot['dish_id']: raise commerce.Rejected('Select an unlocked meal first.')
                slot['locked']=True
            # A lock protects the dish. Reviewed policy and quantity changes
            # may create a conflict, but must never silently change that dish.
            elif slot['locked'] and op.operation not in ('set_requirements','set_quantity'):
                raise commerce.Rejected('Unlock this meal before changing it.')
            elif op.operation=='remove_slot': slots.remove(slot)
            elif op.operation=='set_quantity': slot['quantity']=op.quantity
            elif op.operation=='set_requirements':
                _update_requirements(slot,op.requirements)
            elif op.operation=='select':
                from backend import allocation_verifier
                user=commerce.profile(db,uid); catalog=commerce.catalog(db)
                if allocation_verifier.verify(user,conf,catalog,[slot],[op.dish_id])['status']!='VERIFIED':
                    raise commerce.Rejected('Selected meal cannot be verified.')
                slot['dish_id']=op.dish_id
        if sum(s['quantity'] for s in slots)>20: raise commerce.Rejected('At most 20 portions are supported.')
        user=commerce.profile(db,uid)
        allowed_kinds={'nonveg':{'veg','egg','meat'},'eggetarian':{'veg','egg'},
                       'veg':{'veg'},'jain':{'veg'}}
        for slot in slots:
            required=(slot.get('requirements') or {}).get('required_kind')
            if required and any(required not in allowed_kinds.get(diet,set())
                    for diet in (user['diet'],conf.get('request_diet')) if diet):
                raise commerce.Rejected('A meal class conflicts with an account or current-order diet.')
        proposed_allergens=sorted({normalize_allergen(a) for a in conf['request_allergens']+request.request_allergens})
        proposed_conf={**conf,'request_allergens':proposed_allergens,
                       'budget_paise':request.budget_paise if request.budget_paise is not None else conf['budget_paise']}
        if counterfactual is not None:
            from backend import allocation_verifier
            assignment=counterfactual.get('assignment')
            if not isinstance(assignment,dict) or set(assignment)!={s['id'] for s in slots}:
                raise commerce.Rejected('Counterfactual assignment is incomplete.')
            catalog=commerce.catalog(db); choice=[assignment[s['id']] for s in slots]
            verified=allocation_verifier.verify(user,proposed_conf,catalog,slots,choice)
            if verified['status']!='VERIFIED': raise commerce.Rejected('Counterfactual can no longer be verified.')
            items={}
            for slot,dish in zip(slots,choice):items[dish]=items.get(dish,0)+slot['quantity']
            snapshot=commerce.snapshot(user,proposed_conf,items,catalog)
            if snapshot['total_paise']!=verified['subtotal_paise']:
                raise commerce.Rejected('Counterfactual totals changed.')
        # Keep the accepted cart and quantities until a repair is approved.
        preserve_accepted=(accepted.get('assignment') is not None and
            accepted.get('verification') is not None and
            all(op.operation in ('set_requirements','set_quantity','lock','unlock') for op in request.operations) and
            [s['id'] for s in original_state['slots']]==[s['id'] for s in slots])
        impact=None
        impact_hash=None
        if preserve_accepted:
            from backend import allocation_verifier, intent_graph, decision_recomputation
            catalog=commerce.catalog(db); assignment=accepted['assignment']
            whole=allocation_verifier.verify(user,proposed_conf,catalog,slots,[assignment[s['id']] for s in slots])
            # Shared budget is evaluated on the whole basket; otherwise a
            # single-slot check could incorrectly label an unaffected meal.
            local_conf={**proposed_conf,'budget_paise':1_000_000_000}
            impacts=[]
            for slot in slots:
                verdict=allocation_verifier.verify(user,local_conf,catalog,[slot],[assignment[slot['id']]])
                impacts.append({'slot_id':slot['id'],'dish_id':assignment[slot['id']],
                                'quantity':slot['quantity'],'accepted_quantity':accepted['accepted_quantities'][slot['id']],
                                'quantity_delta':slot['quantity']-accepted['accepted_quantities'][slot['id']], 'locked':slot['locked'],
                                'verification':verdict})
            quantity_changed=any(x['quantity_delta'] for x in impacts)
            impact={'status':('REQUIRES_RECONCILIATION' if quantity_changed and whole['status']=='VERIFIED' else
                              'COMPATIBLE' if whole['status']=='VERIFIED' else
                              'LOCKED_CONFLICT' if any(x['locked'] and x['verification']['status']=='INVALID' for x in impacts) else
                              'MISSING_INFORMATION' if whole['status']=='UNKNOWN' else 'REQUIRES_RECONCILIATION'),
                    'basket_verification':whole,'assignments':impacts}
            try:
                stamp=time.time()
                decisions=intent_graph.collect_decisions(db,uid,now=stamp)
                graph=intent_graph.build(uid,revision,conf['version'],original_state['slots'],assignment,decisions=decisions)
                reference=decision_recomputation.recompute(db,uid,now=stamp)
                if {item['id'] for item in reference}!={item['id'] for item in decisions}:
                    raise ValueError('Decision coverage differs.')
            except (ValueError,TypeError,KeyError):
                raise commerce.Rejected('Decision dependency evidence is incomplete; review again.') from None
            previous={s['id']:s for s in original_state['slots']}
            changed=['requirement:'+s['id'] for s in slots
                     if s.get('requirements')!=previous[s['id']].get('requirements')]
            changed += ['slot:'+s['id'] for s in slots if s['quantity']!=previous[s['id']]['quantity']]
            changed += ['lock:'+s['id'] for s in slots if s['locked']!=previous[s['id']]['locked']]
            if proposed_conf['budget_paise']!=conf['budget_paise']:
                changed.append('basket_budget')
            if proposed_conf['request_allergens']!=conf['request_allergens']:
                changed.append('order')
            impact['dependencies']={'changed':sorted(changed),'affected':intent_graph.affected(graph,changed,owner=uid,
                                    meal_revision=revision,cart_version=conf['version']),
                                    'graph_revision':{'meal':revision,'cart':conf['version']},
                                    'persisted_decision_count':len(decisions),
                                    'graph_digest':sha256(intent_graph.serialize(graph).encode()).hexdigest(),
                                    'recomputed_decisions':len(reference),
                                    'stale_bindings':sum(item['binding']=='STALE' for item in reference),
                                    'authorization':'REVIEW_REQUIRED',
                                    'mode':'conservative_evidence_only'}
            impact_hash=sha256(commerce.canonical({'owner':uid,'revision':revision,'state':original_state,
                'proposed_state':state,'user':user,'constraints':conf,'proposed_constraints':proposed_conf,
                'items':commerce.rows(db,uid),'catalog':catalog,'assignment':assignment,'impact':impact}).encode()).hexdigest()
            if apply and request.expected_impact_hash!=impact_hash:
                raise commerce.Rejected('Meal change impact changed; review it again.')
        draft=[]
        basket_verification=None
        if not preserve_accepted and any(slot.get('dish_id') for slot in slots):
            from backend import allocation_verifier
            catalog=commerce.catalog(db)
            protected={op.slot_id for op in request.operations if op.operation in {'select','lock'}}
            # An accepted allocation remains repair evidence until a new
            # proposal is approved. Clearing conflicts applies only to drafts.
            if accepted['status']=='NONE':
                draft=_revalidate_draft(user,proposed_conf,catalog,slots,protected=protected)
            if all(slot.get('dish_id') for slot in slots):
                basket_verification=allocation_verifier.verify(user,proposed_conf,catalog,slots,[s['dish_id'] for s in slots])
                if protected and basket_verification['status']!='VERIFIED':
                    raise commerce.Rejected('The selected meals cannot be verified together under the proposed requirements.')
            if accepted['status']=='NONE' and (draft or request.expected_impact_hash):
                impact_hash=sha256(commerce.canonical({'owner':uid,'revision':revision,'state':original_state,
                    'proposed_state':state,'constraints':conf,'proposed_constraints':proposed_conf,
                    'catalog_revision':catalog_revision.current(db),
                    'user':user,'draft':draft,'basket_verification':basket_verification}).encode()).hexdigest()
        if apply and request.expected_impact_hash!=impact_hash:
            raise commerce.Rejected('Meal change impact changed; review it again.')
        if apply:
            if preserve_accepted:
                ensure_allocation_quantities(db)
                db.execute('UPDATE meal_allocations SET accepted_quantities=? WHERE user_id=?',
                           (commerce.canonical(accepted['accepted_quantities']),uid))
            db.execute('INSERT INTO meal_intents(user_id,revision,state) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET revision=excluded.revision,state=excluded.state',
                (uid,revision+1,json.dumps(state,sort_keys=True,separators=(',',':'))))
            db.execute('UPDATE cart_settings SET version=version+1,budget_paise=?,request_allergens=? WHERE user_id=?',
                (request.budget_paise if request.budget_paise is not None else conf['budget_paise'],commerce.canonical(proposed_allergens),uid))
        return {'revision':revision+1 if apply else revision,'slots':slots,'cart_version':conf['version']+int(apply),
                'budget_paise':request.budget_paise if request.budget_paise is not None else conf['budget_paise'],
                'request_allergens':proposed_allergens, **({'impact':impact} if impact else {}),
                **({'impact_hash':impact_hash} if impact_hash else {}),
                **({'draft_selection_impact':draft} if draft else {}),
                **({'draft_basket_verification':basket_verification} if basket_verification else {})}


def prepare_budget_counterfactual(db_path,uid,request,slot_id,*,scope='slot'):
    """Recompute a scoped-budget witness and produce an unapproved batch."""
    from backend.conflict_diagnosis import diagnose_slot_budgets
    if scope not in ('slot','order'): raise commerce.Rejected('Unsupported budget scope.')
    if not isinstance(request,PlanRequest): request=PlanRequest.model_validate(request)
    with closing(connect(db_path)) as db,db:
        db.execute('BEGIN IMMEDIATE');setup(db)
        row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        if not row or row[0]!=request.expected_revision: raise commerce.Rejected('Meal intent changed; diagnose again.')
        state=json.loads(row[1]);slots=state['slots']; conf=commerce.settings(db,uid); user=commerce.profile(db,uid)
        if set(request.candidates)!={s['id'] for s in slots}: raise commerce.Rejected('Supply candidates for every meal.')
        pools=[]
        for slot in slots:
            choices=request.candidates[slot['id']]
            if not 1<=len(choices)<=20: raise commerce.Rejected('Invalid candidates.')
            if slot.get('locked'):
                if slot['dish_id'] not in choices: raise commerce.Rejected('Locked selection missing.')
                choices=[slot['dish_id']]
            pools.append(choices)
        state_hash=_counterfactual_state(db,uid,row[0],state,conf)
        diagnosis=diagnose_slot_budgets(user,conf,commerce.catalog(db),slots,pools)
        if diagnosis['status']!='SUBSET_MINIMAL_CONFLICT': raise commerce.Rejected('A verified budget resolution is unavailable.')
        key='order:budget_paise' if scope=='order' else f'slot:{slot_id}:budget_paise'
        witness=next((w for w in diagnosis['informational_counterfactuals'] if w['hypothetical_removed_constraint']==key),None)
        slot=next((s for s in slots if s['id']==slot_id),None)
        if not witness or (scope=='slot' and not slot): raise commerce.Rejected('A verified budget resolution is unavailable.')
        sufficient=witness['sufficient_for_witness_paise']
        if scope=='order':
            if sufficient<=witness['current_shared_budget_paise']: raise commerce.Rejected('Budget increase unavailable.')
            change={'expected_revision':row[0],'expected_cart_version':conf['version'],'operations':[], 'budget_paise':sufficient}
        else:
            requirements={**slot['requirements'],'budget_paise':sufficient}
            if sufficient<=witness['current_slot_budget_paise']: raise commerce.Rejected('Budget increase unavailable.')
            change={'expected_revision':row[0],'expected_cart_version':conf['version'],
                    'operations':[{'expected_revision':row[0],'operation':'set_requirements','slot_id':slot_id,'requirements':requirements}]}
        counterfactual={'state_hash':state_hash,'assignment':witness['assignment']}
    preview=batch(db_path,uid,change,apply=False,counterfactual=counterfactual)
    if preview.get('impact_hash'): change['expected_impact_hash']=preview['impact_hash']
    return {'batch':change,'counterfactual':counterfactual,'preview':preview,'witness':witness,'slot_id':slot_id}


def evaluate_spice_impact(db_path,uid,request,slot_id,*,max_assignments=100):
    """Read-only comparison of supported minimum-spice requirements.

    Candidate pools are caller supplied, not a complete catalog. Both answers
    still require an explicit customer choice and a reviewed requirement edit.
    """
    from itertools import product
    from math import prod
    from backend import allocation_verifier
    if not isinstance(request,PlanRequest): request=PlanRequest.model_validate(request)
    with closing(connect(db_path)) as db,db:
        db.execute('BEGIN IMMEDIATE');setup(db)
        row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        if not row or row[0]!=request.expected_revision: raise commerce.Rejected('Meal intent changed; compare again.')
        state=json.loads(row[1]);slots=state['slots'];slot=next((s for s in slots if s['id']==slot_id),None)
        if not slot or set(request.candidates)!={s['id'] for s in slots}: raise commerce.Rejected('Meal choices unavailable.')
        req=slot.get('requirements') or {}
        if req.get('min_spice_level') is not None:
            raise commerce.Rejected('This comparison requires an unresolved compatible minimum spice.')
        pools=[]
        for item in slots:
            choices=request.candidates[item['id']]
            if not 1<=len(choices)<=20 or any(not isinstance(x,str) or not x or len(x)>120 for x in choices):
                raise commerce.Rejected('Invalid candidate choices.')
            choices=sorted(set(choices))
            if item.get('locked'):
                if item['dish_id'] not in choices: raise commerce.Rejected('Locked selection missing.')
                choices=[item['dish_id']]
            pools.append(choices)
        conf=commerce.settings(db,uid); user=commerce.profile(db,uid);catalog=commerce.catalog(db)
        state_hash=_counterfactual_state(db,uid,row[0],state,conf)
        space=prod(len(x) for x in pools)
        if space>max_assignments:
            return {'classification':'EVALUATION_BUDGET_EXHAUSTED','space':space,'complete':False}
        indexed=[d['id'] for r in catalog for d in r['dishes']]
        if any(indexed.count(x)!=1 for pool in pools for x in pool):
            return {'classification':'INSUFFICIENT_EVIDENCE','space':space,'complete':False}
        facts={d['id']:(r,d) for r in catalog for d in r['dishes']}
        if any(type(facts[x][0].get('open')) is not bool or type(facts[x][1].get('available')) is not bool for pool in pools for x in pool):
            return {'classification':'INSUFFICIENT_EVIDENCE','space':space,'complete':False}
        outcomes=[];answers={};missing=set()
        for minimum in range(1,(req.get('max_spice_level') or 5)+1):
            trial=json.loads(json.dumps(slots));target=next(s for s in trial if s['id']==slot_id)
            target['requirements']={**(target.get('requirements') or {}),'min_spice_level':minimum}
            verified=[];unknown=False
            for choice in product(*pools):
                check=allocation_verifier.verify(user,conf,catalog,trial,choice)
                if check['status']=='UNKNOWN':
                    unknown=True;missing.update(check.get('reasons',[]));continue
                if check['status']!='VERIFIED':continue
                items={}
                for s,d in zip(trial,choice):items[d]=items.get(d,0)+s['quantity']
                try:snapshot=commerce.snapshot(user,conf,items,catalog)
                except commerce.Rejected:unknown=True;continue
                if snapshot['total_paise']!=check['subtotal_paise']:unknown=True;continue
                verified.append({'assignment':dict(zip((s['id'] for s in trial),choice)),'subtotal_paise':check['subtotal_paise']})
            outcomes.append({'minimum_spice':minimum,'verified_count':len(verified),'unknown':unknown,
                             'decisions':verified})
            if verified:answers[str(minimum)]=verified[0]['assignment']
        complete=not any(x['unknown'] for x in outcomes)
        vectors=[[(tuple(sorted(d['assignment'].items())),d['subtotal_paise']) for d in o['decisions']] for o in outcomes]
        merchant={'spice_unknown','ALLERGEN_DATA_UNKNOWN','price_unknown','dish_missing','dish_kind_unknown','eta_unknown'}
        classification=(('MERCHANT_INFORMATION_REQUIRED' if missing.intersection(merchant) else 'INSUFFICIENT_EVIDENCE') if not complete else
                        'DECISION_EQUIVALENT_WITHIN_SUPPLIED_CHOICES' if all(v==vectors[0] for v in vectors[1:]) else 'DECISION_CHANGING')
        return {'classification':classification,'space':space,'complete':complete,'candidate_generation_complete':False,
                'outcomes':outcomes,'missing_evidence':sorted(missing),'state_hash':state_hash,'answers':answers,'revision':row[0],
                'cart_version':conf['version'],'slot_id':slot_id,'requirement':req}


def evaluate_proactive_repair(db_path,uid,request,assignment,scenarios=None):
    from backend import proactive_repair
    if not isinstance(request,PlanRequest):request=PlanRequest.model_validate(request)
    with closing(connect(db_path)) as db,db:
        db.execute('BEGIN IMMEDIATE');setup(db)
        row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        if not row or row[0]!=request.expected_revision:raise commerce.Rejected('Meal intent changed; review again.')
        slots=json.loads(row[1])['slots'];conf=commerce.settings(db,uid)
        try:result=proactive_repair.evaluate(commerce.profile(db,uid),conf,commerce.catalog(db),slots,assignment,request.candidates,scenarios)
        except (ValueError,KeyError,TypeError):raise commerce.Rejected('Scenario evaluation unavailable.') from None
        return {**result,'intent_revision':row[0],'cart_version':conf['version']}


def compare_proactive_repairs(db_path,uid,request,assignments,scenarios):
    from backend import proactive_repair
    if not isinstance(request,PlanRequest):request=PlanRequest.model_validate(request)
    with closing(connect(db_path)) as db,db:
        db.execute('BEGIN IMMEDIATE');setup(db)
        row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        if not row or row[0]!=request.expected_revision:raise commerce.Rejected('Meal intent changed; review again.')
        conf=commerce.settings(db,uid);slots=json.loads(row[1])['slots']
        try:result=proactive_repair.compare(commerce.profile(db,uid),conf,commerce.catalog(db),slots,assignments,request.candidates,scenarios)
        except (ValueError,KeyError,TypeError):raise commerce.Rejected('Scenario comparison unavailable.') from None
        return {**result,'intent_revision':row[0],'cart_version':conf['version']}


def allocation_receipt(db_path,uid,revision,assignment):
    from backend import decision_receipt
    with closing(connect(db_path)) as db,db:
        db.execute('BEGIN IMMEDIATE');setup(db)
        row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        if not row or row[0]!=revision:raise commerce.Rejected('Meal intent changed; review again.')
        state=json.loads(row[1]);conf=commerce.settings(db,uid)
        state_hash=_counterfactual_state(db,uid,row[0],state,conf)
        try:
            receipt=decision_receipt.issue(uid,commerce.profile(db,uid),conf,commerce.catalog(db),state['slots'],assignment,row[0],state_hash,
                                           db=db,intent_state=state)
            identity,receipt=decision_receipt.store(db,uid,receipt)
        except (ValueError,KeyError,TypeError,commerce.Rejected):raise commerce.Rejected('Receipt unavailable for this decision.') from None
        return {'receipt_id':identity,'receipt':receipt,'verification':decision_receipt.verify_authoritative(
            db,receipt,uid,revision=row[0],intent_state=state,current_fingerprint=state_hash)}


def read_allocation_receipt(db_path,uid,identity):
    from backend import decision_receipt
    with closing(connect(db_path)) as db,db:
        db.execute('BEGIN IMMEDIATE');setup(db)
        row=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        if not row:raise commerce.Rejected('Receipt unavailable.')
        state=json.loads(row[1]);conf=commerce.settings(db,uid)
        try:receipt=decision_receipt.load(db,uid,identity)
        except (ValueError,TypeError,json.JSONDecodeError):raise commerce.Rejected('Receipt unavailable.') from None
        current=_counterfactual_state(db,uid,row[0],state,conf)
        return {'receipt_id':identity,'receipt':receipt,'verification':decision_receipt.verify_authoritative(
            db,receipt,uid,revision=row[0],intent_state=state,current_fingerprint=current)}
