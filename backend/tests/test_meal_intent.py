import json
import asyncio
from pathlib import Path
import tempfile
import unittest
from copy import deepcopy
from backend import commerce, meal_intent, allocation_verifier, proposals
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from backend.dev_api import connect, initialize

FIXTURE=json.loads((Path(__file__).parents[2]/'data/fixtures/restaurants.json').read_text())['restaurants']

class MealIntentTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=str(Path(self.tmp.name)/'db.sqlite3')
        initialize(self.db)
        with connect(self.db) as db:
            db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL, quantity INTEGER NOT NULL, PRIMARY KEY(user_id,dish_id))')
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','["peanut"]','Pune',1000),(2,'veg','[]','Pune',1000)])
        commerce.setup(self.db,FIXTURE)
    def tearDown(self): self.tmp.cleanup()
    def edit(self,rev,op,slot,**kw): return meal_intent.edit(self.db,1,{'expected_revision':rev,'operation':op,'slot_id':slot,**kw})
    def spice_catalog(self,first=1,second=3):
        with connect(self.db) as db:
            catalog=commerce.catalog(db)
            for restaurant in catalog:
                for dish in restaurant['dishes']:
                    if dish['id']=='d1':dish['spice_level']=first
                    if dish['id']=='d4':dish['spice_level']=second
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))

    def test_spice_impact_changes_assignments_without_mutation(self):
        self.edit(0,'add_slot','meal',quantity=1);self.spice_catalog()
        result=meal_intent.evaluate_spice_impact(self.db,1,{'expected_revision':1,'candidates':{'meal':['d1','d4']}},'meal')
        self.assertEqual(result['classification'],'DECISION_CHANGING')
        self.assertEqual([x['verified_count'] for x in result['outcomes']],[2,1,1,0,0])
        self.assertEqual([{tuple(sorted(d['assignment'].items())) for d in x['decisions']} for x in result['outcomes']],
                         [{(('meal','d1'),),(('meal','d4'),)},{(('meal','d4'),)},{(('meal','d4'),)},set(),set()])
        self.assertEqual(meal_intent.read(self.db,1)['revision'],1)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])

    def test_spice_impact_equivalence_unknown_and_bounded(self):
        self.edit(0,'add_slot','meal',quantity=1);self.spice_catalog(5,5)
        request={'expected_revision':1,'candidates':{'meal':['d1','d4']}}
        result=meal_intent.evaluate_spice_impact(self.db,1,request,'meal')
        self.assertEqual(result['classification'],'DECISION_EQUIVALENT_WITHIN_SUPPLIED_CHOICES')
        self.assertFalse(result['candidate_generation_complete'])
        self.assertEqual(meal_intent.evaluate_spice_impact(self.db,1,request,'meal',max_assignments=1)['classification'],'EVALUATION_BUDGET_EXHAUSTED')
        self.spice_catalog(3,None)
        self.assertEqual(meal_intent.evaluate_spice_impact(self.db,1,request,'meal')['classification'],'MERCHANT_INFORMATION_REQUIRED')

    def test_spice_impact_customer_answer_requires_fresh_review(self):
        from backend import genie
        from starlette.requests import Request
        self.edit(0,'add_slot','meal',quantity=1);self.spice_catalog()
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/meal-intent/spice-impact',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        async def exercise():
            session={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
            genie.SESSIONS['spice-owner']=session
            genie.SESSIONS['spice-stranger']={'uid':2,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
            try:
                with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'):
                    body=genie.SpiceImpactRequest(expected_revision=1,slot_id='meal',candidates={'meal':['d1','d4']})
                    result=await genie.review_spice_impact(body,request,'1','spice-owner')
                    answer=genie.SpiceImpactAnswer(clarification_id=result['clarification_id'],minimum_spice=3)
                    denied=await genie.answer_spice_impact(answer,request,'1','spice-stranger')
                    self.assertEqual(denied['status'],'REJECTED')
                    with connect(self.db) as db:
                        catalog=commerce.catalog(db)
                        next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['price_paise']+=1
                        db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
                    stale=await genie.answer_spice_impact(answer,request,'1','spice-owner')
                    self.assertEqual(stale['status'],'REJECTED')
                    result=await genie.review_spice_impact(body,request,'1','spice-owner')
                    answer=genie.SpiceImpactAnswer(clarification_id=result['clarification_id'],minimum_spice=3)
                    review=await genie.answer_spice_impact(answer,request,'1','spice-owner')
                    self.assertEqual(review['status'],'REVIEW_REQUIRED');self.assertEqual(meal_intent.read(self.db,1)['revision'],1)
                    applied=await genie.apply_meal_operation(genie.MealOperationReview(review_id=review['review_id']),request,'1','spice-owner')
                    self.assertEqual(applied['status'],'OK')
                    self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['min_spice_level'],3)
                    self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
            finally:
                genie.SESSIONS.pop('spice-owner',None);genie.SESSIONS.pop('spice-stranger',None)
        asyncio.run(exercise())

    def test_proactive_dish_loss_is_read_only_and_respects_lock(self):
        self.edit(0,'add_slot','first',quantity=1);self.edit(1,'add_slot','second',quantity=1)
        self.edit(2,'select','second',dish_id='d4');self.edit(3,'lock','second')
        with connect(self.db) as db:before=commerce.canonical(commerce.catalog(db))
        result=meal_intent.evaluate_proactive_repair(self.db,1,
            {'expected_revision':4,'candidates':{'first':['d1','d4'],'second':['d4']}},
            {'first':'d1','second':'d4'})
        by_id={x['dish_id']:x for x in result['scenarios']}
        self.assertEqual(by_id['d1']['status'],'VERIFIED_REPAIR')
        self.assertEqual(by_id['d1']['preserved_portions'],1)
        self.assertEqual(by_id['d4']['status'],'LOCKED_CUSTOMER_INTERVENTION_REQUIRED')
        self.assertFalse(result['actionable'])
        with connect(self.db) as db:self.assertEqual(commerce.canonical(commerce.catalog(db)),before)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
        self.assertEqual(meal_intent.read(self.db,1)['revision'],4)

    def test_proactive_common_scenarios_compare_verified_baskets_without_mutation(self):
        self.edit(0,'add_slot','meal',quantity=1)
        with connect(self.db) as db:
            db.execute('UPDATE cart_settings SET budget_paise=30000 WHERE user_id=1')
            before=commerce.canonical(commerce.catalog(db))
            catalog=commerce.catalog(db)
        restaurant=next(r['id'] for r in catalog if any(d['id']=='d1' for d in r['dishes']))
        scenarios=[{'type':'DISH_UNAVAILABLE','dish_id':'d1'},
                   {'type':'DISH_PRICE_INCREASE','dish_id':'d1','increase_paise':10000},
                   {'type':'RESTAURANT_UNAVAILABLE','restaurant_id':restaurant}]
        result=meal_intent.compare_proactive_repairs(self.db,1,{'expected_revision':1,'candidates':{'meal':['d1','d4']}},
            [{'meal':'d1'},{'meal':'d4'}],scenarios)
        first,second=result['baskets']
        self.assertEqual([x['status'] for x in first['scenarios']][:2],['VERIFIED_REPAIR','VERIFIED_REPAIR'])
        self.assertEqual(second['scenarios'][0]['status'],'NO_REPAIR_NEEDED')
        self.assertEqual(result['ranking_status'],'INCOMPARABLE_OR_INCOMPLETE')
        self.assertFalse(result['actionable'])
        with connect(self.db) as db:self.assertEqual(commerce.canonical(commerce.catalog(db)),before)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])

    def test_scenario_pareto_ranking_uses_common_applicability(self):
        self.edit(0,'add_slot','meal',quantity=1)
        with connect(self.db) as db:catalog=commerce.catalog(db)
        restaurant=next(r['id'] for r in catalog if any(d['id']=='d1' for d in r['dishes']))
        result=meal_intent.compare_proactive_repairs(self.db,1,{'expected_revision':1,'candidates':{'meal':['d1','d4']}},
            [{'meal':'d1'},{'meal':'d4'}],[{'type':'RESTAURANT_UNAVAILABLE','restaurant_id':restaurant}])
        self.assertEqual(result['ranking_status'],'PARETO_WITHIN_COMPARED_SET')
        first,second=result['baskets']
        self.assertEqual((first['verified_coverage'],second['verified_coverage']),(0,0))
        # Independent fixture totals: d1 is 24900 paise; d4 is 20000.
        self.assertEqual((first['initial_subtotal_paise'],second['initial_subtotal_paise']),(24900,20000))
        self.assertEqual((first['nondominated_in_compared_set'],second['nondominated_in_compared_set']),(False,True))

    def test_scenario_missing_replacement_facts_does_not_claim_infeasibility(self):
        self.edit(0,'add_slot','meal',quantity=1)
        with connect(self.db) as db:
            catalog=commerce.catalog(db)
            next(d for r in catalog for d in r['dishes'] if d['id']=='d1')['allergens']=None
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        result=meal_intent.evaluate_proactive_repair(self.db,1,{'expected_revision':1,'candidates':{'meal':['d1','d4']}},
            {'meal':'d4'},[{'type':'DISH_UNAVAILABLE','dish_id':'d4'}])
        self.assertEqual(result['scenarios'][0]['status'],'UNKNOWN_OR_INCOMPLETE')

    def test_allocation_receipt_recomputes_evidence_and_detects_tampering(self):
        from backend import decision_receipt
        from copy import deepcopy
        self.edit(0,'add_slot','meal',quantity=1)
        result=meal_intent.allocation_receipt(self.db,1,1,{'meal':'d4'})
        receipt=result['receipt'];self.assertEqual(result['verification']['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        self.assertEqual(result['verification']['authenticity'],'NOT_ESTABLISHED')
        self.assertEqual(decision_receipt.verify(receipt,2)['status'],'OWNER_MISMATCH')
        changed=deepcopy(receipt);changed['payload']['food_subtotal_paise']+=1
        self.assertEqual(decision_receipt.verify(changed,1)['status'],'DIGEST_MISMATCH')
        changed['sha256']=decision_receipt.digest(changed['payload'])
        self.assertEqual(decision_receipt.verify(changed,1)['status'],'INCONSISTENT_DECISION')
        changed=deepcopy(receipt);changed['payload']['created_at_unix']+=1
        changed['sha256']=decision_receipt.digest(changed['payload'])
        self.assertEqual(decision_receipt.verify(changed,1)['authenticity'],'NOT_ESTABLISHED')
        changed=deepcopy(receipt);changed['payload']['slots'][0]['quantity']=2
        changed['sha256']=decision_receipt.digest(changed['payload'])
        self.assertEqual(decision_receipt.verify(changed,1)['status'],'INCONSISTENT_DECISION')
        changed=deepcopy(receipt);changed['payload']['version']=2
        self.assertEqual(decision_receipt.verify(changed,1)['status'],'UNSUPPORTED_SCHEMA')
        self.assertEqual(decision_receipt.verify(receipt,1,current_fingerprint='different')['freshness'],'STALE')

    def test_durable_receipt_is_idempotent_owner_bound_and_historically_verifiable(self):
        self.edit(0,'add_slot','meal',quantity=1)
        first=meal_intent.allocation_receipt(self.db,1,1,{'meal':'d4'})
        second=meal_intent.allocation_receipt(self.db,1,1,{'meal':'d4'})
        self.assertEqual(first['receipt_id'],second['receipt_id'])
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM allocation_receipts_v1').fetchone()[0],1)
        recovered=meal_intent.read_allocation_receipt(self.db,1,first['receipt_id'])
        self.assertEqual(recovered['verification']['freshness'],'CURRENT')
        with self.assertRaises(commerce.Rejected):meal_intent.read_allocation_receipt(self.db,2,first['receipt_id'])
        with connect(self.db) as db:
            catalog=commerce.catalog(db)
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        stale=meal_intent.read_allocation_receipt(self.db,1,first['receipt_id'])['verification']
        self.assertEqual((stale['status'],stale['freshness'],stale['authenticity']),
                         ('VERIFIED_AGAINST_CAPTURED_EVIDENCE','STALE','NOT_ESTABLISHED'))

    def test_receipt_distinguishes_review_from_commit_and_survives_proposal_cleanup(self):
        state = self.edit(0, 'add_slot', 'meal', quantity=1)
        assignment = {'meal': 'd4'}
        quote = proposals.create(self.db, 1, 'meal_allocation', meal_revision=1,
                                 meal_assignment=assignment, expected_cart_version=state['cart_version'], now=100)
        reviewed = meal_intent.allocation_receipt(self.db, 1, 1, assignment)
        self.assertEqual(reviewed['verification']['execution'], 'NOT_ESTABLISHED')
        proposals.apply(self.db, 1, quote['proposals'][0]['proposal_id'], now=101)
        with connect(self.db) as db:
            db.execute('DELETE FROM cart_proposals WHERE user_id=1')
        committed = meal_intent.allocation_receipt(self.db, 1, 1, assignment)
        self.assertEqual(committed['verification']['execution'], 'CART_CHANGE_COMMITTED')
        self.assertEqual(committed['verification']['authorization'], 'NOT_GRANTED')
        self.assertNotEqual(committed['receipt_id'], reviewed['receipt_id'])
        with connect(self.db) as db:
            db.execute("UPDATE proposal_operation_outcomes_v1 SET result_cart_version=result_cart_version+1 WHERE user_id=1")
        changed = meal_intent.read_allocation_receipt(self.db, 1, committed['receipt_id'])
        self.assertEqual(changed['verification']['status'], 'INCONSISTENT_EVIDENCE')
        self.assertEqual(changed['verification']['execution'], 'OUTCOME_EVIDENCE_UNAVAILABLE')

    def test_recomputed_digest_cannot_replace_selected_facts_under_existing_reference(self):
        from backend import decision_receipt
        self.edit(0, 'add_slot', 'meal', quantity=1)
        issued = meal_intent.allocation_receipt(self.db, 1, 1, {'meal': 'd4'})
        altered = issued['receipt']
        altered['payload']['catalog_evidence'][0]['dishes'][0]['name'] = 'Changed listing'
        altered['sha256'] = decision_receipt.digest(altered['payload'])
        self.assertEqual(decision_receipt.verify(altered, 1)['status'], 'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        with connect(self.db) as db:
            db.execute('UPDATE allocation_receipts_v1 SET content=? WHERE receipt_id=?',
                       (json.dumps(altered), issued['receipt_id']))
        with self.assertRaises(commerce.Rejected):
            meal_intent.read_allocation_receipt(self.db, 1, issued['receipt_id'])

    def test_conversational_spice_request_emits_verified_choices_without_mutation(self):
        from backend import genie
        from starlette.requests import Request
        self.edit(0,'add_slot','meal',quantity=1)
        with connect(self.db) as db:
            catalog=commerce.catalog(db)
            for restaurant in catalog:
                for dish in restaurant['dishes']:
                    dish['spice_level']=3 if dish['id']=='d4' else 1
                    dish['allergens']=[];dish['available']=True
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/chat',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        async def exercise():
            session={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
            genie.SESSIONS['conversation-owner']=session
            try:
                with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'):
                    stream=await genie.chat(genie.Chat(message='make my meal spicy'),request,'1','conversation-owner')
                    events=[x async for x in stream.body_iterator]
                    self.assertTrue(any('event: spice_impact' in x for x in events),events)
                    self.assertEqual(meal_intent.read(self.db,1)['revision'],1)
                    self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
            finally:genie.SESSIONS.pop('conversation-owner',None)
        asyncio.run(exercise())
    def test_three_slots_quantity_and_independent_verification(self):
        self.edit(0,'add_slot','first',quantity=2); self.edit(1,'add_slot','second',quantity=1); self.edit(2,'add_slot','third',quantity=1)
        result=meal_intent.plan(self.db,1,{'expected_revision':3,'candidates':{'first':['d4'],'second':['d1'],'third':['d4']}})
        self.assertEqual(result['status'],'FEASIBLE'); self.assertEqual(result['verification']['status'],'VERIFIED')
        self.assertEqual(result['verification']['subtotal_paise'],84900)
        self.assertEqual(sum(x['quantity'] for x in result['snapshot']['items']),4)
    def test_bounded_reviewed_repair_uses_real_persisted_allocation(self):
        catalog=deepcopy(FIXTURE)
        source=next(d for r in catalog for d in r['dishes'] if d['id']=='d4')
        place=next(r for r in catalog if any(d['id']=='d4' for d in r['dishes']))
        place['dishes'] += [{**deepcopy(source),'id':f'candidate-{i:02}'} for i in range(11)]
        with connect(self.db) as db:
            db.execute('UPDATE users SET budget=10000 WHERE id=1')
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        self.edit(0,'add_slot','first',quantity=1); self.edit(1,'select','first',dish_id='d4'); self.edit(2,'lock','first')
        for revision,name in enumerate(('second','third','fourth'),start=3): self.edit(revision,'add_slot',name,quantity=1)
        assignment={name:'d4' for name in ('first','second','third','fourth')}
        initial=proposals.create(self.db,1,'meal_allocation',meal_revision=6,expected_cart_version=6,meal_assignment=assignment)
        proposals.apply(self.db,1,initial['proposals'][0]['proposal_id'])
        change={'expected_revision':6,'expected_cart_version':7,'operations':[{'expected_revision':6,
                'operation':'set_quantity','slot_id':'second','quantity':2}]}
        review=meal_intent.batch(self.db,1,change);change['expected_impact_hash']=review['impact_hash']
        meal_intent.batch(self.db,1,change,apply=True)
        candidates=[f'candidate-{i:02}' for i in range(11)]
        result=proposals.create(self.db,1,'meal_repair',meal_revision=7,expected_cart_version=8,
            meal_candidates={'first':['d4'],'second':candidates,'third':candidates,'fourth':candidates})
        self.assertEqual(result['status'],'FEASIBLE')
        option=result['proposals'][0]; detail=option['review']; contract=detail['solver_contract']
        self.assertEqual((contract['solver_mode'],contract['declared_search_space']),('BOUNDED_BEST_FIRST',1728))
        self.assertFalse(contract['search_complete']);self.assertEqual(detail['verification']['status'],'VERIFIED')
        self.assertEqual(detail['meal_assignment'],assignment)
        self.assertEqual({i['dish_id']:i['quantity'] for i in commerce.view(self.db,1,catalog)['items']},{'d4':4})
        proposals.apply(self.db,1,option['proposal_id'])
        self.assertEqual(sum(i['quantity'] for i in commerce.view(self.db,1,catalog)['items']),5)
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,option['proposal_id'])

    def test_catalog_repair_keeps_explicitly_preserved_meal_in_every_offer(self):
        token=self.reviewed_allocation()
        proposals.apply(self.db,1,token)
        with connect(self.db) as db:
            catalog=commerce.catalog(db)
            venue=next(r for r in catalog if any(d['id']=='d1' for d in r['dishes']))
            original=next(d for d in venue['dishes'] if d['id']=='d1')
            venue['dishes'].append({**original,'id':'new-catalog-item','price_paise':19987})
            original['available']=False
            venue['dishes'].append({**original,'available':True,'price_paise':1})
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        repair=proposals.create(self.db,1,'meal_repair',meal_revision=2,expected_cart_version=3,
                                preserve_meal_slots=frozenset({'first'}))
        self.assertEqual(repair['status'],'FEASIBLE',repair)
        self.assertIn('new-catalog-item',repair['discovery']['slot_candidates']['second'])
        alternatives=[option['review'] for option in repair['proposals']]
        self.assertTrue(all(review['meal_assignment']['first']=='d4' and review['meal_assignment']['second']!='d1'
                            for review in alternatives))
        selected=next(option for option in repair['proposals']
                      if option['review']['meal_assignment']['second']=='new-catalog-item')
        self.assertEqual(selected['review']['verification']['subtotal_paise'],59987)
        self.assertIsNone(selected['review']['before']['listed_subtotal_paise'])
        self.assertIn('dish_identity_ambiguous',selected['review']['slot_impact'][1]['before_check']['reasons'])
        with connect(self.db) as db:self.assertEqual(commerce.rows(db,1),{'d4':2,'d1':1})
        proposals.apply(self.db,1,selected['proposal_id'])
        self.assertEqual({i['dish_id']:i['quantity'] for i in commerce.view(self.db,1,catalog)['items']},
                         {'d4':2,'new-catalog-item':1})

    def test_repair_reviews_added_and_removed_slots_without_releasing_other_choices(self):
        proposals.apply(self.db,1,self.reviewed_allocation())
        edit={'expected_revision':2,'expected_cart_version':3,'operations':[
            {'expected_revision':2,'operation':'remove_slot','slot_id':'second'},
            {'expected_revision':2,'operation':'add_slot','slot_id':'third','quantity':3}]}
        review=meal_intent.batch(self.db,1,edit)
        edit['expected_impact_hash']=review.get('impact_hash')
        updated=meal_intent.batch(self.db,1,edit,apply=True)
        repair=proposals.create(self.db,1,'meal_repair',meal_revision=updated['revision'],
                                expected_cart_version=updated['cart_version'],preserve_meal_slots=frozenset({'first'}))
        proposal=repair['proposals'][0]
        impact={entry['slot_id']:entry for entry in proposal['review']['slot_impact']}
        self.assertEqual((impact['first']['before'],impact['first']['after']),('d4','d4'))
        self.assertEqual((impact['second']['after'],impact['second']['quantity_delta']),(None,-1))
        self.assertEqual((impact['third']['before'],impact['third']['quantity_delta']),(None,3))
        with connect(self.db) as db:self.assertEqual(commerce.rows(db,1),{'d4':2,'d1':1})
        proposals.apply(self.db,1,proposal['proposal_id'])
        self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'CONSISTENT')
    def test_revisions_owner_isolation_and_locks(self):
        self.edit(0,'add_slot','one',quantity=1)
        self.edit(1,'select','one',dish_id='d4'); self.edit(2,'lock','one')
        with self.assertRaises(commerce.Rejected): self.edit(2,'set_quantity','one',quantity=2)
        with self.assertRaises(commerce.Rejected): self.edit(3,'remove_slot','one')
        self.assertEqual(meal_intent.read(self.db,2),{'revision':0,'slots':[]})
        self.assertTrue(meal_intent.read(self.db,1)['slots'][0]['locked'])
        self.edit(3,'unlock','one'); self.edit(4,'set_quantity','one',quantity=2)
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['quantity'],2)
    def test_selected_allergen_conflict_rejected_without_mutation(self):
        self.edit(0,'add_slot','meal',quantity=1)
        with self.assertRaises(commerce.Rejected): self.edit(1,'select','meal',dish_id='d2')
        self.assertEqual(meal_intent.read(self.db,1)['revision'],1)
    def test_meal_edit_invalidates_existing_preview(self):
        commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        preview=commerce.preview(self.db,1,FIXTURE,now=1000)
        self.edit(0,'add_slot','meal',quantity=1)
        with self.assertRaises(commerce.Rejected): commerce.place(self.db,1,FIXTURE,preview['confirmation_id'],now=1001)
    def test_verifier_rejects_incomplete_or_locked_mismatch(self):
        self.assertEqual(allocation_verifier.verify({}, {}, [], [{'id':'a'}], [])['status'],'INVALID')
        self.assertEqual(allocation_verifier.verify({'allergens':[],'diet':'veg','budget':10}, {'request_allergens':[],'budget_paise':None}, [], [{'id':'a','locked':True,'dish_id':'d','quantity':1}], ['different'])['status'],'INVALID')

    def test_jain_negative_and_missing_facts_are_distinct(self):
        user={'allergens':[],'diet':'veg','budget':1000,'city':'Pune'}
        conf={'request_allergens':[],'budget_paise':100000,'per_item_budget_paise':None}
        slot={'id':'meal','locked':False,'quantity':1,'requirements':{'diet':'jain'}}
        self.assertEqual(allocation_verifier.verify(user,conf,FIXTURE,[slot],['d1'])['status'],'INVALID')
        self.assertEqual(allocation_verifier.verify(user,conf,FIXTURE,[slot],['d3'])['status'],'UNKNOWN')

    def test_budget_applies_to_entire_multi_slot_basket(self):
        self.edit(0,'add_slot','first',quantity=2); self.edit(1,'add_slot','second',quantity=2)
        with connect(self.db) as db: db.execute('UPDATE users SET budget=500 WHERE id=1')
        result=meal_intent.plan(self.db,1,{'expected_revision':2,'candidates':{'first':['d4'],'second':['d4']}})
        self.assertEqual(result['status'],'INFEASIBLE')
        self.assertEqual(result['conflicts'],{'budget':1})
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])

    def test_initial_allocation_reports_scoped_budget_diagnosis_without_mutation(self):
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'set_requirements','meal',requirements={'budget_paise':1000})
        result=meal_intent.plan(self.db,1,{'expected_revision':2,'candidates':{'meal':['d4']}})
        self.assertEqual(result['status'],'INFEASIBLE')
        self.assertEqual(result['diagnosis']['conflict'],['slot:meal:budget_paise'])
        self.assertFalse(result['diagnosis']['actionable'])
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])

    def test_verified_budget_counterfactual_review_applies_only_requirement(self):
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'set_requirements','meal',requirements={'budget_paise':1000})
        review=meal_intent.prepare_budget_counterfactual(self.db,1,{'expected_revision':2,'candidates':{'meal':['d4']}},'meal')
        self.assertEqual(review['witness']['sufficient_for_witness_paise'],20000)
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['budget_paise'],1000)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
        with self.assertRaises(commerce.Rejected):
            meal_intent.batch(self.db,2,review['batch'],apply=True,counterfactual=review['counterfactual'])
        meal_intent.batch(self.db,1,review['batch'],apply=True,counterfactual=review['counterfactual'])
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['budget_paise'],20000)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
        with self.assertRaises(commerce.Rejected):
            meal_intent.batch(self.db,1,review['batch'],apply=True,counterfactual=review['counterfactual'])

    def test_verified_budget_counterfactual_rejects_catalog_change_atomically(self):
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'set_requirements','meal',requirements={'budget_paise':1000})
        review=meal_intent.prepare_budget_counterfactual(self.db,1,{'expected_revision':2,'candidates':{'meal':['d4']}},'meal')
        with connect(self.db) as db:
            catalog=commerce.catalog(db)
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        with self.assertRaises(commerce.Rejected):
            meal_intent.batch(self.db,1,review['batch'],apply=True,counterfactual=review['counterfactual'])
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['budget_paise'],1000)

    def test_verified_budget_counterfactual_rejects_changed_account_policy(self):
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'set_requirements','meal',requirements={'budget_paise':1000})
        review=meal_intent.prepare_budget_counterfactual(self.db,1,{'expected_revision':2,'candidates':{'meal':['d4']}},'meal')
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=1',('["peanut","milk"]',))
        with self.assertRaises(commerce.Rejected):
            meal_intent.batch(self.db,1,review['batch'],apply=True,counterfactual=review['counterfactual'])
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['budget_paise'],1000)
        self.assertEqual(meal_intent.read(self.db,1)['revision'],2)

    def test_parallel_counterfactual_transactions_are_revision_fenced(self):
        import threading
        from backend.dev_api import connect as real_connect
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'set_requirements','meal',requirements={'budget_paise':1000})
        review=meal_intent.prepare_budget_counterfactual(self.db,1,{'expected_revision':2,'candidates':{'meal':['d4']}},'meal')
        gate=threading.Barrier(2,timeout=10);attempts=[];guard=threading.Lock()
        class TracedConnection:
            def __init__(self,path):self.connection=real_connect(path)
            def __getattr__(self,name):return getattr(self.connection,name)
            def __enter__(self):self.connection.__enter__();return self
            def __exit__(self,*args):return self.connection.__exit__(*args)
            def execute(self,sql,*args):
                if sql=='BEGIN IMMEDIATE':
                    with guard:attempts.append(threading.get_ident())
                    gate.wait()
                return self.connection.execute(sql,*args)
        def worker():
            try:
                meal_intent.batch(self.db,1,review['batch'],apply=True,counterfactual=review['counterfactual'])
                return 'APPLIED'
            except commerce.Rejected:return 'REJECTED'
        with patch.object(meal_intent,'connect',side_effect=TracedConnection):
            with ThreadPoolExecutor(max_workers=2) as pool: outcomes=list(pool.map(lambda _:worker(),range(2)))
        self.assertEqual(len(set(attempts)),2)
        self.assertEqual(sorted(outcomes),['APPLIED','REJECTED'])
        self.assertEqual(meal_intent.read(self.db,1)['revision'],3)
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['budget_paise'],20000)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])

    def test_shared_budget_counterfactual_review_preserves_policy_and_cart(self):
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'set_requirements','meal',requirements={'diet':'jain'})
        meal_intent.batch(self.db,1,{'expected_revision':2,'expected_cart_version':2,'operations':[],
                                     'budget_paise':1000},apply=True)
        review=meal_intent.prepare_budget_counterfactual(self.db,1,{'expected_revision':3,'candidates':{'meal':['d4']}},'order',scope='order')
        self.assertEqual(review['witness']['current_shared_budget_paise'],1000)
        self.assertEqual(review['witness']['sufficient_for_witness_paise'],20000)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['constraints']['budget_paise'],1000)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
        meal_intent.batch(self.db,1,review['batch'],apply=True,counterfactual=review['counterfactual'])
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['constraints']['budget_paise'],20000)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['constraints']['profile_allergens'],['peanut'])
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['diet'],'jain')
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
        with self.assertRaises(commerce.Rejected):
            meal_intent.batch(self.db,1,review['batch'],apply=True,counterfactual=review['counterfactual'])

    def test_slot_named_order_is_not_shared_budget_scope(self):
        self.edit(0,'add_slot','order',quantity=1)
        self.edit(1,'set_requirements','order',requirements={'budget_paise':1000})
        review=meal_intent.prepare_budget_counterfactual(self.db,1,{'expected_revision':2,'candidates':{'order':['d4']}},'order')
        self.assertEqual(review['batch']['operations'][0]['slot_id'],'order')
        self.assertNotIn('budget_paise',review['batch'])
        meal_intent.batch(self.db,1,review['batch'],apply=True,counterfactual=review['counterfactual'])
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['budget_paise'],20000)

    def test_counterfactual_handler_review_decline_expiry_and_approval(self):
        from backend import genie
        from starlette.requests import Request
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'set_requirements','meal',requirements={'budget_paise':1000})
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/meal-intent/counterfactual/review',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        async def exercise():
            session={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
            genie.SESSIONS['counterfactual-owner']=session
            try:
                with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'):
                    body=genie.BudgetCounterfactualReview(expected_revision=2,candidates={'meal':['d4']},slot_id='meal')
                    review=await genie.review_budget_counterfactual(body,request,'1','counterfactual-owner')
                    self.assertEqual(meal_intent.read(self.db,1)['revision'],2)
                    declined=await genie.decline_meal_operation(genie.MealOperationReview(review_id=review['review_id']),request,'1','counterfactual-owner')
                    self.assertEqual(declined['status'],'OK')
                    review=await genie.review_budget_counterfactual(body,request,'1','counterfactual-owner')
                    session['meal_operation_review']['expires_at']=0
                    expired=await genie.apply_meal_operation(genie.MealOperationReview(review_id=review['review_id']),request,'1','counterfactual-owner')
                    self.assertEqual(expired['status'],'REJECTED')
                    review=await genie.review_budget_counterfactual(body,request,'1','counterfactual-owner')
                    applied=await genie.apply_meal_operation(genie.MealOperationReview(review_id=review['review_id']),request,'1','counterfactual-owner')
                    self.assertEqual(applied['status'],'OK')
                    self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['budget_paise'],20000)
                    self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
                    again=await genie.apply_meal_operation(genie.MealOperationReview(review_id=review['review_id']),request,'1','counterfactual-owner')
                    self.assertEqual(again['status'],'REJECTED')
            finally: genie.SESSIONS.pop('counterfactual-owner',None)
        asyncio.run(exercise())

    def test_reviewed_batch_is_atomic_and_preserves_existing_exclusions(self):
        self.edit(0,'add_slot','existing',quantity=1)
        operations=[{'expected_revision':1,'operation':'add_slot','slot_id':'new','quantity':2},
                    {'expected_revision':1,'operation':'set_requirements','slot_id':'missing','requirements':{'diet':'jain'}}]
        data={'expected_revision':1,'expected_cart_version':1,'operations':operations,'budget_paise':50000}
        with self.assertRaises(commerce.Rejected): meal_intent.batch(self.db,1,data,apply=True)
        self.assertEqual([s['id'] for s in meal_intent.read(self.db,1)['slots']],['existing'])
        operations[1]['slot_id']='new'
        preview=meal_intent.batch(self.db,1,data,apply=False)
        self.assertEqual(len(preview['slots']),2)
        self.assertEqual(len(meal_intent.read(self.db,1)['slots']),1)
        applied=meal_intent.batch(self.db,1,data,apply=True)
        self.assertEqual((applied['revision'],applied['cart_version']),(2,2))
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['constraints']['profile_allergens'],['peanut'])
        with self.assertRaises(commerce.Rejected): meal_intent.batch(self.db,1,data,apply=True)

    def test_batch_rechecks_new_exclusion_against_selected_meal(self):
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'select','meal',dish_id='d1')
        data={'expected_revision':2,'expected_cart_version':2,
              'operations':[{'expected_revision':2,'operation':'set_quantity','slot_id':'meal','quantity':1}],
              'request_allergens':['milk']}
        with self.assertRaises(commerce.Rejected): meal_intent.batch(self.db,1,data,apply=True)
        self.assertEqual(meal_intent.read(self.db,1)['revision'],2)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['constraints']['request_allergens'],[])

    def test_reviewed_locked_requirement_edit_is_verified_and_atomic(self):
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'select','meal',dish_id='d4')
        self.edit(2,'lock','meal')
        operation={'expected_revision':3,'operation':'set_requirements','slot_id':'meal',
                   'requirements':{'diet':'jain','allergens':['milk'],'budget_paise':20000}}
        data={'expected_revision':3,'expected_cart_version':3,'operations':[operation]}
        preview=meal_intent.batch(self.db,1,data)
        self.assertEqual((preview['slots'][0]['dish_id'],preview['slots'][0]['locked']),('d4',True))
        self.assertNotIn('requirements',meal_intent.read(self.db,1)['slots'][0])
        result=meal_intent.batch(self.db,1,data,apply=True)
        self.assertEqual((result['revision'],result['cart_version']),(4,4))
        self.assertEqual(result['slots'][0]['requirements']['diet'],'jain')
        self.assertTrue(result['slots'][0]['locked'])
        with self.assertRaises(commerce.Rejected): meal_intent.batch(self.db,1,data,apply=True)

        incompatible={'expected_revision':4,'expected_cart_version':4,'operations':[
            {'expected_revision':4,'operation':'set_requirements','slot_id':'meal',
             'requirements':{'budget_paise':19999}}]}
        with self.assertRaises(commerce.Rejected): meal_intent.batch(self.db,1,incompatible,apply=True)
        self.assertEqual(meal_intent.read(self.db,1)['revision'],4)
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['diet'],'jain')
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['constraints']['profile_allergens'],['peanut'])

    def test_unavailable_locked_meal_requires_user_decision(self):
        self.edit(0,'add_slot','meal',quantity=1); self.edit(1,'select','meal',dish_id='d4'); self.edit(2,'lock','meal')
        with connect(self.db) as db:
            catalog=commerce.catalog(db); catalog[0]['dishes'][3]['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        result=meal_intent.plan(self.db,1,{'expected_revision':3,'candidates':{'meal':['d4','d1']}})
        self.assertEqual((result['status'],result['slot_ids']),('NEEDS_USER_DECISION',['meal']))
        self.assertTrue(meal_intent.read(self.db,1)['slots'][0]['locked'])

    def test_strict_eta_with_no_coordinates_remains_unknown(self):
        self.edit(0,'add_slot','meal',quantity=1)
        with connect(self.db) as db: db.execute('UPDATE cart_settings SET max_eta_minutes=30 WHERE user_id=1')
        result=meal_intent.plan(self.db,1,{'expected_revision':1,'candidates':{'meal':['d4']}})
        self.assertEqual(result['status'],'UNKNOWN')

    def reviewed_allocation(self):
        self.edit(0,'add_slot','first',quantity=2); self.edit(1,'add_slot','second',quantity=1)
        review=proposals.create(self.db,1,'meal_allocation',meal_revision=2,
            meal_assignment={'first':'d4','second':'d1'},expected_cart_version=2)
        return review['proposals'][0]['proposal_id']

    def test_scoped_allocation_preserves_unrelated_catalog_and_invalidates_approval(self):
        from backend import catalog_revision
        proposals.apply(self.db,1,self.reviewed_allocation())
        old=commerce.preview(self.db,1,FIXTURE)['confirmation_id']
        with connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            unrelated=next(d for r in menu for d in r['dishes'] if d['id'] not in {'d1','d4'})
            unrelated['price_paise']+=1
            self.assertEqual(catalog_revision.replace_catalog(db,menu)['completeness'],'complete')
        retained=meal_intent.reconciliation(self.db,1)
        self.assertEqual(retained['status'],'CONSISTENT')
        self.assertEqual(retained['dependencies']['preserved_slots'],['first','second'])
        self.assertTrue(retained['dependencies']['approval_requires_review'])
        with self.assertRaises(commerce.Rejected):
            commerce.place(self.db,1,FIXTURE,old)
        fresh=commerce.preview(self.db,1,FIXTURE)['confirmation_id']
        with connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            changed=next(d for r in menu for d in r['dishes'] if d['id']=='d1')
            changed['price_paise']+=1
            catalog_revision.replace_catalog(db,menu)
            changed['price_paise']-=1
            catalog_revision.replace_catalog(db,menu)
        stale=meal_intent.reconciliation(self.db,1)
        self.assertEqual(stale['status'],'REQUIRES_REVALIDATION')
        self.assertEqual(stale['dependencies']['preserved_slots'],['first'])
        self.assertEqual(stale['dependencies']['affected'],['assignment:second','basket','checkout'])
        with self.assertRaises(commerce.Rejected):
            commerce.place(self.db,1,FIXTURE,fresh)

    def test_requirement_patch_preserves_other_constraints_and_draft_selections(self):
        self.edit(0,'add_slot','first',quantity=1)
        self.edit(1,'set_requirements','first',requirements={'allergens':['peanut'],'budget_paise':50000})
        self.edit(2,'select','first',dish_id='d4')
        self.edit(3,'add_slot','second',quantity=1)
        self.edit(4,'select','second',dish_id='d1')
        result=self.edit(5,'set_requirements','first',requirements={'budget_paise':1})
        first,second=result['slots']
        self.assertIsNone(first['dish_id'])
        self.assertEqual(first['requirements']['allergens'],['peanut'])
        self.assertEqual(second['dish_id'],'d1')
        self.assertEqual([entry['slot_id'] for entry in result['draft_selection_impact']],['first'])

    def test_allocation_cannot_fall_back_to_legacy_when_scoped_evidence_disappears(self):
        proposals.apply(self.db,1,self.reviewed_allocation())
        with connect(self.db) as db:
            db.execute('UPDATE meal_allocations SET dependency_evidence=NULL WHERE user_id=1')
        self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'REQUIRES_REVALIDATION')
        with self.assertRaises(commerce.Rejected):
            commerce.preview(self.db,1,FIXTURE)

    def test_reviewed_incompatible_requirements_preserve_then_repair_allocation(self):
        self.edit(0,'add_slot','first',quantity=1)
        self.edit(1,'select','first',dish_id='d4')
        self.edit(2,'lock','first')
        self.edit(3,'add_slot','second',quantity=1)
        self.edit(4,'add_slot','third',quantity=1)
        token=proposals.create(self.db,1,'meal_allocation',meal_revision=5,
            meal_assignment={'first':'d4','second':'d1','third':'d4'},expected_cart_version=5)['proposals'][0]['proposal_id']
        proposals.apply(self.db,1,token)
        old_preview=commerce.preview(self.db,1,FIXTURE,now=1000)['confirmation_id']
        change={'expected_revision':5,'expected_cart_version':6,'budget_paise':60000,'request_allergens':['milk'],
                'operations':[{'expected_revision':5,'operation':'set_requirements','slot_id':'second',
                               'requirements':{'diet':'jain'}}]}
        review=meal_intent.batch(self.db,1,change)
        self.assertEqual(review['impact']['status'],'REQUIRES_RECONCILIATION')
        self.assertEqual(review['impact']['dependencies']['affected'],
            ['assignment:first','assignment:second','assignment:third','basket','checkout'])
        self.assertEqual([x['verification']['status'] for x in review['impact']['assignments']],['VERIFIED','INVALID','VERIFIED'])
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['total_paise'],64900)
        with self.assertRaises(commerce.Rejected): meal_intent.batch(self.db,1,change,apply=True)
        change['expected_impact_hash']=review['impact_hash']
        meal_intent.batch(self.db,1,change,apply=True)
        self.assertEqual(meal_intent.reconciliation(self.db,1)['requirement_status'],'REQUIRES_RECONCILIATION')
        self.assertEqual({x['dish_id']:x['quantity'] for x in commerce.view(self.db,1,FIXTURE)['items']},{'d4':2,'d1':1})
        with self.assertRaises(commerce.Rejected): commerce.place(self.db,1,FIXTURE,old_preview,now=1001)
        with self.assertRaises(commerce.Rejected): commerce.preview(self.db,1,FIXTURE)
        repair=proposals.create(self.db,1,'meal_repair',meal_revision=6,expected_cart_version=7,
            meal_candidates={'first':['d4'],'second':['d1','d4'],'third':['d1','d4']})
        self.assertEqual(repair['status'],'FEASIBLE')
        token=repair['proposals'][0]['proposal_id']
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,2,token)
        proposals.apply(self.db,1,token)
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,token)
        with connect(self.db) as db:
            assignment=json.loads(db.execute('SELECT assignment FROM meal_allocations WHERE user_id=1').fetchone()[0])
        self.assertEqual(assignment,{'first':'d4','second':'d4','third':'d4'})
        self.assertTrue(meal_intent.read(self.db,1)['slots'][0]['locked'])
        self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'CONSISTENT')
        preview=commerce.preview(self.db,1,FIXTURE,now=1002)
        placed=commerce.place(self.db,1,FIXTURE,preview['confirmation_id'],now=1003)
        retry=commerce.place(self.db,1,FIXTURE,preview['confirmation_id'],now=1004)
        self.assertEqual((retry['order_id'],retry['retry']),(placed['order_id'],True))
        with connect(self.db) as db: self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)

    def test_reviewed_quantity_increase_and_decrease_require_separate_repair(self):
        self.edit(0,'add_slot','first',quantity=2); self.edit(1,'select','first',dish_id='d4')
        self.edit(2,'lock','first'); self.edit(3,'add_slot','second',quantity=1)
        token=proposals.create(self.db,1,'meal_allocation',meal_revision=4,expected_cart_version=4,
            meal_assignment={'first':'d4','second':'d1'})['proposals'][0]['proposal_id']
        proposals.apply(self.db,1,token)
        old=commerce.preview(self.db,1,FIXTURE,now=1000)['confirmation_id']
        def change_and_repair(revision,cart_version,new_quantity,old_quantity):
            data={'expected_revision':revision,'expected_cart_version':cart_version,'operations':[
                {'expected_revision':revision,'operation':'set_quantity','slot_id':'first','quantity':new_quantity}]}
            review=meal_intent.batch(self.db,1,data)
            impact=review['impact']['assignments'][0]
            self.assertEqual((impact['accepted_quantity'],impact['quantity'],impact['quantity_delta']),
                             (old_quantity,new_quantity,new_quantity-old_quantity))
            self.assertEqual(review['impact']['status'],'REQUIRES_RECONCILIATION')
            data['expected_impact_hash']=review['impact_hash']
            meal_intent.batch(self.db,1,data,apply=True)
            self.assertEqual({x['dish_id']:x['quantity'] for x in commerce.view(self.db,1,FIXTURE)['items']},
                             {'d4':old_quantity,'d1':1})
            status=meal_intent.reconciliation(self.db,1)
            self.assertEqual(status['status'],'REQUIRES_RECONCILIATION')
            self.assertEqual(status['quantity_changes'][0]['delta'],new_quantity-old_quantity)
            with self.assertRaises(commerce.Rejected): commerce.preview(self.db,1,FIXTURE)
            repair=proposals.create(self.db,1,'meal_repair',meal_revision=revision+1,
                expected_cart_version=cart_version+1,meal_candidates={'first':['d4'],'second':['d1','d4']})
            self.assertEqual(repair['status'],'FEASIBLE')
            impact=repair['proposals'][0]['review']['slot_impact'][0]
            self.assertEqual((impact['before_quantity'],impact['quantity_delta']),(old_quantity,new_quantity-old_quantity))
            token=repair['proposals'][0]['proposal_id']; proposals.apply(self.db,1,token)
            with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,token)
            self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'CONSISTENT')
            self.assertTrue(meal_intent.read(self.db,1)['slots'][0]['locked'])
            self.assertEqual({x['dish_id']:x['quantity'] for x in commerce.view(self.db,1,FIXTURE)['items']},
                             {'d4':new_quantity,'d1':1})
        change_and_repair(4,5,3,2)
        with self.assertRaises(commerce.Rejected): commerce.place(self.db,1,FIXTURE,old,now=1001)
        change_and_repair(5,7,1,3)

    def test_reviewed_unlock_resolves_a_locked_requirement_conflict(self):
        self.edit(0,'add_slot','meal',quantity=1); self.edit(1,'select','meal',dish_id='d4'); self.edit(2,'lock','meal')
        token=proposals.create(self.db,1,'meal_allocation',meal_revision=3,expected_cart_version=3,
                               meal_assignment={'meal':'d4'})['proposals'][0]['proposal_id']
        proposals.apply(self.db,1,token)
        with connect(self.db) as db:
            catalog=commerce.catalog(db); catalog[0]['dishes'][0]['price_paise']=15000
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        change={'expected_revision':3,'expected_cart_version':4,'operations':[{'expected_revision':3,
                'operation':'set_requirements','slot_id':'meal','requirements':{'budget_paise':19999}}]}
        review=meal_intent.batch(self.db,1,change); self.assertEqual(review['impact']['status'],'LOCKED_CONFLICT')
        change['expected_impact_hash']=review['impact_hash']; meal_intent.batch(self.db,1,change,apply=True)
        unlock={'expected_revision':4,'expected_cart_version':5,'operations':[{'expected_revision':4,
                'operation':'unlock','slot_id':'meal'}]}
        review=meal_intent.batch(self.db,1,unlock)
        self.assertTrue(meal_intent.read(self.db,1)['slots'][0]['locked'])
        unlock['expected_impact_hash']=review['impact_hash']; meal_intent.batch(self.db,1,unlock,apply=True)
        self.assertFalse(meal_intent.read(self.db,1)['slots'][0]['locked'])
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'][0]['dish_id'],'d4')
        repair=proposals.create(self.db,1,'meal_repair',meal_revision=5,expected_cart_version=6,
                                meal_candidates={'meal':['d4','d1']})
        self.assertEqual(repair['status'],'FEASIBLE')
        proposals.apply(self.db,1,repair['proposals'][0]['proposal_id'])
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'][0]['dish_id'],'d1')

    def test_legacy_allocation_safely_captures_quantities_on_reviewed_change(self):
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        with connect(self.db) as db: db.execute('ALTER TABLE meal_allocations DROP COLUMN accepted_quantities')
        change={'expected_revision':2,'expected_cart_version':3,'operations':[{'expected_revision':2,
                'operation':'set_quantity','slot_id':'first','quantity':1}]}
        review=meal_intent.batch(self.db,1,change)
        self.assertEqual(review['impact']['assignments'][0]['accepted_quantity'],2)
        change['expected_impact_hash']=review['impact_hash']; meal_intent.batch(self.db,1,change,apply=True)
        with connect(self.db) as db:
            stored=json.loads(db.execute('SELECT accepted_quantities FROM meal_allocations WHERE user_id=1').fetchone()[0])
        self.assertEqual(stored,{'first':2,'second':1})
        self.assertEqual(meal_intent.reconciliation(self.db,1)['quantity_changes'][0]['delta'],-1)

    def test_stale_legacy_allocation_does_not_guess_original_quantities(self):
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        with connect(self.db) as db: db.execute('ALTER TABLE meal_allocations DROP COLUMN accepted_quantities')
        self.edit(2,'set_requirements','second',requirements={'diet':'jain'})
        state=meal_intent.reconciliation(self.db,1)
        self.assertEqual((state['status'],state['reason']),('REQUIRES_RECONCILIATION','accepted_quantities_unavailable'))
        with self.assertRaises(commerce.Rejected):
            proposals.create(self.db,1,'meal_repair',meal_revision=3,expected_cart_version=4,
                             meal_candidates={'first':['d4'],'second':['d4','d1']})

    def test_review_graph_includes_real_owner_proposals_and_checkout_previews(self):
        from hashlib import sha256
        from backend import intent_graph
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        repair=proposals.create(self.db,1,'meal_repair',meal_revision=2,expected_cart_version=3,
                                meal_candidates={'first':['d4'],'second':['d1','d4']})
        preview=commerce.preview(self.db,1,FIXTURE)
        foreign_hash=sha256(b'foreign-proposal').hexdigest()
        with connect(self.db) as db:
            db.execute('INSERT INTO cart_proposals VALUES(?,?,?,?,?,0)',
                       (foreign_hash,2,'other',json.dumps({'kind':'meal_repair'}),9999999999))
        change={'expected_revision':2,'expected_cart_version':3,'operations':[{'expected_revision':2,
                'operation':'set_requirements','slot_id':'second','requirements':{'diet':'jain'}}]}
        review=meal_intent.batch(self.db,1,change)
        deps=review['impact']['dependencies']; affected=set(deps['affected'])
        expected_proposals={intent_graph.decision_id(1,'proposal',sha256(p['proposal_id'].encode()).hexdigest())
                            for p in repair['proposals']}
        expected_preview=intent_graph.decision_id(1,'preview',sha256(preview['confirmation_id'].encode()).hexdigest())
        self.assertTrue(expected_proposals.issubset(affected))
        self.assertIn(expected_preview,affected)
        self.assertNotIn(intent_graph.decision_id(2,'proposal',foreign_hash),affected)
        self.assertEqual(deps['persisted_decision_count'],len(expected_proposals)+1)
        self.assertEqual(deps['recomputed_decisions'],deps['persisted_decision_count'])
        self.assertEqual(deps['authorization'],'REVIEW_REQUIRED')
        self.assertEqual(deps['mode'],'conservative_evidence_only')
        # Creating another actual checkout decision after review invalidates the
        # impact binding, even when the cart and meal revisions are unchanged.
        commerce.preview(self.db,1,FIXTURE)
        change['expected_impact_hash']=review['impact_hash']
        with self.assertRaises(commerce.Rejected): meal_intent.batch(self.db,1,change,apply=True)
        self.assertEqual(meal_intent.read(self.db,1)['revision'],2)
        with connect(self.db) as db:
            catalog=commerce.catalog(db); catalog[0]['dishes'][0]['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        refreshed=meal_intent.batch(self.db,1,{k:v for k,v in change.items() if k!='expected_impact_hash'})
        self.assertEqual(refreshed['impact']['dependencies']['stale_bindings'],len(expected_proposals)+2)

    def test_requirement_review_detects_locked_conflict_and_stale_catalog(self):
        self.edit(0,'add_slot','first',quantity=1); self.edit(1,'select','first',dish_id='d4'); self.edit(2,'lock','first')
        token=proposals.create(self.db,1,'meal_allocation',meal_revision=3,meal_assignment={'first':'d4'},expected_cart_version=3)['proposals'][0]['proposal_id']
        proposals.apply(self.db,1,token)
        change={'expected_revision':3,'expected_cart_version':4,'operations':[{'expected_revision':3,
                'operation':'set_requirements','slot_id':'first','requirements':{'budget_paise':19999}}]}
        review=meal_intent.batch(self.db,1,change)
        self.assertEqual(review['impact']['status'],'LOCKED_CONFLICT')
        change['expected_impact_hash']=review['impact_hash']
        with connect(self.db) as db:
            catalog=commerce.catalog(db); catalog[0]['dishes'][0]['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        with self.assertRaises(commerce.Rejected): meal_intent.batch(self.db,1,change,apply=True)
        self.assertEqual(meal_intent.read(self.db,1)['revision'],3)
        review=meal_intent.batch(self.db,1,change); change['expected_impact_hash']=review['impact_hash']
        meal_intent.batch(self.db,1,change,apply=True)
        self.assertEqual(meal_intent.reconciliation(self.db,1)['requirement_status'],'LOCKED_CONFLICT')
        self.assertTrue(meal_intent.read(self.db,1)['slots'][0]['locked'])
        with self.assertRaises(commerce.Rejected): commerce.preview(self.db,1,FIXTURE)
        repair=proposals.create(self.db,1,'meal_repair',meal_revision=4,expected_cart_version=5,
                                meal_candidates={'first':['d4','d1']})
        self.assertEqual((repair['status'],repair['reason'],repair['locked_slot_ids']),
                         ('NEEDS_USER_DECISION','locked_selection_conflict',['first']))

    def test_review_and_atomic_application_do_not_place_order(self):
        token=self.reviewed_allocation()
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,2,token)
        result=proposals.apply(self.db,1,token)
        self.assertEqual({i['dish_id']:i['quantity'] for i in result['items']},{'d4':2,'d1':1})
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT intent_revision,cart_version FROM meal_allocations WHERE user_id=1').fetchone(),(2,3))
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,token)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['total_paise'],64900)

    def test_intent_or_catalog_changes_reject_review(self):
        token=self.reviewed_allocation(); self.edit(2,'set_quantity','first',quantity=1)
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,token)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
        token=proposals.create(self.db,1,'meal_allocation',meal_revision=3,
            meal_assignment={'first':'d4','second':'d1'},expected_cart_version=3)['proposals'][0]['proposal_id']
        with connect(self.db) as db:
            rows=commerce.catalog(db); rows[0]['dishes'][3]['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(rows),))
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,token)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])

    def test_transaction_failure_rolls_back_and_retry_is_safe(self):
        commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        self.edit(0,'add_slot','first',quantity=2); self.edit(1,'add_slot','second',quantity=1)
        token=proposals.create(self.db,1,'meal_allocation',meal_revision=2,
            meal_assignment={'first':'d4','second':'d1'},expected_cart_version=3)['proposals'][0]['proposal_id']
        with connect(self.db) as db:
            db.execute("CREATE TRIGGER fail_meal BEFORE INSERT ON cart_items BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception): proposals.apply(self.db,1,token)
        original=commerce.view(self.db,1,FIXTURE)['items']
        self.assertEqual([(i['dish_id'],i['quantity']) for i in original],[('d4',1)])
        with connect(self.db) as db: db.execute('DROP TRIGGER fail_meal')
        self.assertEqual(len(proposals.apply(self.db,1,token)['items']),2)

    def test_concurrent_review_application_has_one_transition(self):
        token=self.reviewed_allocation()
        def apply():
            try: proposals.apply(self.db,1,token); return 'applied'
            except commerce.Rejected: return 'rejected'
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(lambda _:apply(), range(2)))
        self.assertEqual(sorted(outcomes),['applied','rejected'])
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['cart_version'],3)

    def test_external_cart_change_and_policy_change_invalidate_review(self):
        token=self.reviewed_allocation()
        commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,token)
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'][0]['quantity'],1)
        review=proposals.create(self.db,1,'meal_allocation',meal_revision=2,
            meal_assignment={'first':'d4','second':'d1'},expected_cart_version=3)
        with connect(self.db) as db: db.execute('UPDATE users SET allergens=? WHERE id=1',(json.dumps(['peanut','milk']),))
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,review['proposals'][0]['proposal_id'])

    def test_reviewed_allocation_requires_fresh_checkout_preview(self):
        commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        old=commerce.preview(self.db,1,FIXTURE,now=1000)['confirmation_id']
        self.edit(0,'add_slot','meal',quantity=2)
        token=proposals.create(self.db,1,'meal_allocation',meal_revision=1,
            meal_assignment={'meal':'d4'},expected_cart_version=2)['proposals'][0]['proposal_id']
        proposals.apply(self.db,1,token,now=1001)
        with self.assertRaises(commerce.Rejected): commerce.place(self.db,1,FIXTURE,old,now=1002)
        fresh=commerce.preview(self.db,1,FIXTURE,now=1002)
        placed=commerce.place(self.db,1,FIXTURE,fresh['confirmation_id'],now=1003)
        retry=commerce.place(self.db,1,FIXTURE,fresh['confirmation_id'],now=1004)
        self.assertEqual(placed['order_id'],retry['order_id']); self.assertTrue(retry['retry'])

    def test_three_meal_draft_review_apply_and_separate_checkout(self):
        for revision,slot in enumerate(('first','second','third')):
            self.edit(revision,'add_slot',slot,quantity=1)
        candidates={'first':['d4'],'second':['d1'],'third':['d4']}
        draft=meal_intent.plan(self.db,1,{'expected_revision':3,'candidates':candidates})
        self.assertEqual(draft['verification']['status'],'VERIFIED')
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'],[])
        chosen=dict(zip(('first','second','third'),draft['slot_assignments']))
        review=proposals.create(self.db,1,'meal_allocation',meal_revision=3,
            meal_assignment=chosen,expected_cart_version=draft['cart_version'])
        applied=proposals.apply(self.db,1,review['proposals'][0]['proposal_id'])
        self.assertEqual(applied['total_paise'],64900)
        with connect(self.db) as db: self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
        preview=commerce.preview(self.db,1,FIXTURE)
        order=commerce.place(self.db,1,FIXTURE,preview['confirmation_id'])
        self.assertTrue(order['order_id'])

    def test_scoped_requirements_plan_repair_and_checkout(self):
        revision=0
        for slot in ('first','second','third'):
            self.edit(revision,'add_slot',slot,quantity=1); revision+=1
        for slot,requirements in [('first',{'diet':'veg','allergens':['peanut'],'budget_paise':30000}),
                                  ('second',{'diet':'jain','budget_paise':25000}),
                                  ('third',{'diet':'eggetarian','budget_paise':25000})]:
            self.edit(revision,'set_requirements',slot,requirements=requirements); revision+=1
        self.edit(revision,'select','second',dish_id='d4'); revision+=1
        self.edit(revision,'lock','second'); revision+=1
        request={'first':['d1'],'second':['d4'],'third':['d4']}
        draft=meal_intent.plan(self.db,1,{'expected_revision':revision,'candidates':request})
        self.assertEqual(draft['verification']['status'],'VERIFIED')
        assignment=dict(zip(('first','second','third'),draft['slot_assignments']))
        token=proposals.create(self.db,1,'meal_allocation',meal_revision=revision,meal_assignment=assignment,
            expected_cart_version=draft['cart_version'])['proposals'][0]['proposal_id']
        proposals.apply(self.db,1,token)
        self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'CONSISTENT')
        with connect(self.db) as db:
            catalog=commerce.catalog(db); catalog[0]['dishes'][0]['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'REQUIRES_REVALIDATION')
        version=commerce.view(self.db,1,FIXTURE)['cart_version']
        repair=proposals.create(self.db,1,'meal_repair',meal_revision=revision,expected_cart_version=version,
            meal_candidates={'first':['d1','d4'],'second':['d4'],'third':['d4','d1']})
        self.assertEqual(repair['status'],'FEASIBLE')
        proposal=repair['proposals'][0]; impact=proposal['review']['slot_impact']
        self.assertEqual([(x['slot_id'],x['before'],x['after']) for x in impact],
                         [('first','d1','d4'),('second','d4','d4'),('third','d4','d4')])
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'][0]['dish_id'],'d1')
        applied=proposals.apply(self.db,1,proposal['proposal_id'])
        self.assertEqual([(i['dish_id'],i['quantity']) for i in applied['items']],[('d4',3)])
        self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'CONSISTENT')
        preview=commerce.preview(self.db,1,FIXTURE); order=commerce.place(self.db,1,FIXTURE,preview['confirmation_id'])
        self.assertTrue(order['order_id'])

    def test_reconciliation_detects_external_cart_edit(self):
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'REQUIRES_RECONCILIATION')
        with self.assertRaises(commerce.Rejected):
            proposals.create(self.db,1,'meal_repair',meal_revision=2,expected_cart_version=4,
                meal_candidates={'first':['d4'],'second':['d1']})

    def test_slot_restriction_and_budget_cannot_override_account_policy(self):
        self.edit(0,'add_slot','meal',quantity=1)
        self.edit(1,'set_requirements','meal',requirements={'diet':'eggetarian','allergens':['milk'],'budget_paise':100})
        result=meal_intent.plan(self.db,1,{'expected_revision':2,'candidates':{'meal':['d5','d4']}})
        self.assertNotEqual(result['status'],'FEASIBLE')
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['requirements']['allergens'],['milk'])

    def test_repair_of_unavailable_locked_item_requires_decision(self):
        self.edit(0,'add_slot','meal',quantity=1); self.edit(1,'select','meal',dish_id='d4'); self.edit(2,'lock','meal')
        proposal=proposals.create(self.db,1,'meal_allocation',meal_revision=3,meal_assignment={'meal':'d4'},expected_cart_version=3)
        proposals.apply(self.db,1,proposal['proposals'][0]['proposal_id'])
        with connect(self.db) as db:
            catalog=commerce.catalog(db); catalog[0]['dishes'][3]['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        result=proposals.create(self.db,1,'meal_repair',meal_revision=3,expected_cart_version=4,meal_candidates={'meal':['d1','d4']})
        self.assertEqual((result['status'],result['locked_slot_ids']),('NEEDS_USER_DECISION',['meal']))
        self.assertEqual(commerce.view(self.db,1,FIXTURE)['items'][0]['dish_id'],'d4')

    def test_repair_proposal_rejects_later_catalog_change(self):
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        with connect(self.db) as db:
            catalog=commerce.catalog(db); catalog[0]['dishes'][0]['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        repair=proposals.create(self.db,1,'meal_repair',meal_revision=2,expected_cart_version=3,
             meal_candidates={'first':['d4'],'second':['d1','d4']})['proposals'][0]['proposal_id']
        with connect(self.db) as db:
            catalog=commerce.catalog(db); catalog[0]['dishes'][3]['price_paise']+=100
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,repair)
        self.assertEqual({i['dish_id']:i['quantity'] for i in commerce.view(self.db,1,FIXTURE)['items']},{'d1':1,'d4':2})

    def test_existing_intent_survives_repeated_additive_migration(self):
        from backend import accounts, recovery
        self.edit(0,'add_slot','old',quantity=1)
        recovery.setup(self.db)
        accounts.migration(self.db); accounts.migration(self.db)
        self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['id'],'old')
        with connect(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM schema_migrations WHERE name='012_meal_allocation_fingerprint.sql'").fetchone()[0],1)

    def test_unknown_slot_requirement_cannot_be_verified(self):
        user={'diet':'veg','allergens':[],'budget':1000,'city':'Pune','latitude':None,'longitude':None}
        constraints={'request_allergens':[],'request_diet':None,'budget_paise':None,'max_eta_minutes':None}
        result=allocation_verifier.verify(user,constraints,FIXTURE,
            [{'id':'meal','quantity':1,'locked':False,'requirements':{'category':'dessert'}}],['d4'])
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertIn('unsupported_slot_requirement',result['reasons'])

    def test_explicit_egg_class_is_not_satisfied_by_vegetarian_dish(self):
        user={'diet':'nonveg','allergens':[],'budget':1000,'city':'Pune','latitude':None,'longitude':None}
        constraints={'request_allergens':[],'request_diet':None,'budget_paise':None,'max_eta_minutes':None}
        slot={'id':'meal','quantity':1,'locked':False,'requirements':{'diet':'eggetarian','required_kind':'egg'}}
        veggie=allocation_verifier.verify(user,constraints,FIXTURE,[slot],['d4'])
        self.assertEqual(veggie['status'],'INVALID')
        self.assertIn('slot_kind_mismatch',veggie['reasons'])
        self.assertEqual(allocation_verifier.verify(user,constraints,FIXTURE,[slot],['d5'])['status'],'VERIFIED')
        user['diet']='veg'
        self.assertEqual(allocation_verifier.verify(user,constraints,FIXTURE,[slot],['d5'])['status'],'INVALID')

    def test_contradictory_slot_diet_and_class_rejected(self):
        with self.assertRaises(ValueError):
            meal_intent.Requirements(diet='jain',required_kind='egg')

    def test_batch_rejects_required_egg_under_vegetarian_account(self):
        data={'expected_revision':0,'expected_cart_version':0,'operations':[
            {'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1},
            {'expected_revision':0,'operation':'set_requirements','slot_id':'meal','requirements':{'required_kind':'egg'}}]}
        with self.assertRaises(commerce.Rejected): meal_intent.batch(self.db,1,data,apply=True)
        self.assertEqual(meal_intent.read(self.db,1)['slots'],[])

    def test_missing_class_does_not_satisfy_explicit_egg_request(self):
        import copy
        catalog=copy.deepcopy(FIXTURE); catalog[0]['dishes'][4]['kind']='unknown'
        user={'diet':'nonveg','allergens':[],'budget':1000,'city':'Pune','latitude':None,'longitude':None}
        constraints={'request_allergens':[],'request_diet':None,'budget_paise':None,'max_eta_minutes':None}
        slot={'id':'meal','quantity':1,'locked':False,'requirements':{'required_kind':'egg'}}
        result=allocation_verifier.verify(user,constraints,catalog,[slot],['d5'])
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertIn('dish_kind_unknown',result['reasons'])

    def test_concurrent_meal_repair_cannot_duplicate_cart(self):
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        with connect(self.db) as db:
            catalog=commerce.catalog(db); catalog[0]['dishes'][0]['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        repair=proposals.create(self.db,1,'meal_repair',meal_revision=2,expected_cart_version=3,
            meal_candidates={'first':['d4'],'second':['d1','d4']})['proposals'][0]['proposal_id']
        def apply():
            try: proposals.apply(self.db,1,repair); return 'applied'
            except commerce.Rejected: return 'rejected'
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(lambda _:apply(),range(2)))
        self.assertEqual(sorted(outcomes),['applied','rejected'])
        self.assertEqual([(i['dish_id'],i['quantity']) for i in commerce.view(self.db,1,FIXTURE)['items']],[('d4',3)])

    def test_repair_offers_distinct_verified_preservation_and_price_choices(self):
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        result=proposals.create(self.db,1,'meal_repair',meal_revision=2,expected_cart_version=3,
            meal_candidates={'first':['d4','d1'],'second':['d4','d1']})
        self.assertTrue(result['search_complete']); self.assertEqual(result['candidate_combinations'],4)
        options=result['proposals']
        for option in options:
            contract=option['review']['solver_contract']
            self.assertEqual(contract['solver_mode'],'EXACT_BRANCH_AND_BOUND')
            self.assertEqual(contract['declared_search_space'],4)
            self.assertFalse(contract['candidate_generation_complete'])
            self.assertEqual(option['review']['verification']['status'],'VERIFIED')
        identities=[tuple(sorted(p['review']['meal_assignment'].items())) for p in options]
        self.assertEqual(len(identities),len(set(identities)))
        self.assertGreaterEqual(len(options),2)
        preservation=next(p for p in options if 'maximum_preserved_quantities' in p['review']['objectives'])
        cheapest=next(p for p in options if 'lowest_known_subtotal' in p['review']['objectives'])
        self.assertEqual((preservation['review']['snapshot']['total_paise'],preservation['review']['preserved_quantities']),
                         (64900,3))
        self.assertEqual((cheapest['review']['snapshot']['total_paise'],cheapest['review']['preserved_quantities']),
                         (60000,2))
        self.assertTrue(all(p['review']['verification']['status']=='VERIFIED' for p in options))
        proposals.apply(self.db,1,cheapest['proposal_id'])
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,preservation['proposal_id'])
        self.assertEqual([(x['dish_id'],x['quantity']) for x in commerce.view(self.db,1,FIXTURE)['items']],[('d4',3)])

    def test_request_handler_requires_matching_review_and_checks_revision(self):
        from backend import genie
        from starlette.requests import Request
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/meal-intent/review/apply',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        async def exercise():
            session={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW',
                     'meal_operation_review':{'review_id':'private-review','expires_at':float('inf'),
                         'edit':{'expected_revision':0,'operation':'add_slot','slot_id':'meal1','quantity':1}}}
            genie.SESSIONS['synthetic-owner']=session
            try:
                with patch.object(genie,'DB',self.db), patch.object(genie,'require_resolved'):
                    bad=await genie.apply_meal_operation(genie.MealOperationReview(review_id='other'),request,'1','synthetic-owner')
                    self.assertEqual(bad['status'],'REJECTED')
                    self.assertEqual(meal_intent.read(self.db,1)['slots'],[])
                    session['meal_operation_review']={'review_id':'private-review','expires_at':float('inf'),
                         'edit':{'expected_revision':0,'operation':'add_slot','slot_id':'meal1','quantity':1}}
                    good=await genie.apply_meal_operation(genie.MealOperationReview(review_id='private-review'),request,'1','synthetic-owner')
                    self.assertEqual(good['status'],'OK')
                    self.assertEqual(meal_intent.read(self.db,1)['slots'][0]['id'],'meal1')
                    again=await genie.apply_meal_operation(genie.MealOperationReview(review_id='private-review'),request,'1','synthetic-owner')
                    self.assertEqual(again['status'],'REJECTED')
                    session['meal_operation_review']={'review_id':'stale-review','expires_at':float('inf'),
                         'edit':{'expected_revision':0,'operation':'add_slot','slot_id':'meal2','quantity':1}}
                    stale=await genie.apply_meal_operation(genie.MealOperationReview(review_id='stale-review'),request,'1','synthetic-owner')
                    self.assertEqual(stale['status'],'REJECTED')
                    self.assertEqual(len(meal_intent.read(self.db,1)['slots']),1)
            finally: genie.SESSIONS.pop('synthetic-owner',None)
        asyncio.run(exercise())

    def test_customer_requirement_edit_requires_review_for_accepted_basket(self):
        from backend import genie
        from fastapi import HTTPException
        from starlette.requests import Request
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/meal-intent',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        operation={'expected_revision':2,'operation':'set_requirements','slot_id':'second',
                   'requirements':{'diet':'jain'}}
        async def exercise():
            session={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
            genie.SESSIONS['synthetic-owner']=session
            try:
                with patch.object(genie,'DB',self.db), patch.object(genie,'require_resolved'):
                    with self.assertRaises(HTTPException):
                        await genie.edit_meal_intent(meal_intent.Edit.model_validate(operation),request,'1','synthetic-owner')
                    review=await genie.review_meal_batch(meal_intent.BatchEdit.model_validate(
                        {'expected_revision':2,'expected_cart_version':3,'operations':[operation]}),
                        request,'1','synthetic-owner')
                    self.assertEqual(review['after']['impact']['status'],'REQUIRES_RECONCILIATION')
                    self.assertEqual(meal_intent.read(self.db,1)['revision'],2)
                    applied=await genie.apply_meal_operation(genie.MealOperationReview(review_id=review['review_id']),
                                                             request,'1','synthetic-owner')
                    self.assertEqual(applied['status'],'OK')
                    self.assertEqual(meal_intent.read(self.db,1)['revision'],3)
            finally: genie.SESSIONS.pop('synthetic-owner',None)
        asyncio.run(exercise())

    def test_checkout_blocks_external_edit_until_explicit_exit(self):
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        old=commerce.preview(self.db,1,FIXTURE)
        commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        with self.assertRaises(commerce.Rejected): commerce.preview(self.db,1,FIXTURE)
        with self.assertRaises(commerce.Rejected): commerce.place(self.db,1,FIXTURE,old['confirmation_id'])
        with self.assertRaises(commerce.Rejected):
            meal_intent.exit_planning(self.db,1,{'expected_revision':2,'expected_cart_version':3,'confirm_exit':True})
        with self.assertRaises(ValueError):
            meal_intent.exit_planning(self.db,1,{'expected_revision':2,'expected_cart_version':4,'confirm_exit':1})
        result=meal_intent.exit_planning(self.db,1,{'expected_revision':2,'expected_cart_version':4,'confirm_exit':True})
        self.assertEqual(result['status'],'EXITED')
        cart=commerce.view(self.db,1,FIXTURE)
        self.assertEqual(cart['constraints']['profile_allergens'],['peanut'])
        self.assertEqual({i['dish_id']:i['quantity'] for i in cart['items']},{'d1':1,'d4':3})
        self.assertIn('confirmation_id',commerce.preview(self.db,1,FIXTURE))

    def test_final_placement_rechecks_active_allocation_and_preserves_retry(self):
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        preview=commerce.preview(self.db,1,FIXTURE)
        with connect(self.db) as db:
            state=json.loads(db.execute('SELECT state FROM meal_intents WHERE user_id=1').fetchone()[0])
            state['slots'][0]['requirements']={'allergens':['milk']}
            db.execute('UPDATE meal_intents SET revision=revision+1,state=? WHERE user_id=1',(json.dumps(state),))
        with self.assertRaises(commerce.Rejected): commerce.place(self.db,1,FIXTURE,preview['confirmation_id'])
        with connect(self.db) as db: self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)

    def test_scoped_intent_edit_can_be_repaired_without_silent_checkout(self):
        token=self.reviewed_allocation(); proposals.apply(self.db,1,token)
        self.edit(2,'set_requirements','second',requirements={'diet':'jain'})
        self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'SUPERSEDED')
        with self.assertRaises(commerce.Rejected): commerce.preview(self.db,1,FIXTURE)
        reviewed=proposals.create(self.db,1,'meal_repair',meal_revision=3,expected_cart_version=4,
            meal_candidates={'first':['d4'],'second':['d1','d4']})
        self.assertEqual(reviewed['status'],'FEASIBLE')
        applied=proposals.apply(self.db,1,reviewed['proposals'][0]['proposal_id'])
        self.assertEqual([(i['dish_id'],i['quantity']) for i in applied['items']],[('d4',3)])
        self.assertEqual(meal_intent.reconciliation(self.db,1)['status'],'CONSISTENT')

if __name__=='__main__': unittest.main()
