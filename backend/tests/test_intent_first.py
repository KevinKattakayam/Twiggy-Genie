"""Synthetic provider MockTransport and real SQLite intent/planner checks."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from backend import commerce, genie, meal_intent, proposals, recovery, accounts
from backend.catalog import mapped_records, validate_canonical
from backend.dev_api import connect, initialize
from backend.tests import test_groq as groq_tests
from tools.connected_flagship_acceptance import db_state
from tools.live_flagship_acceptance import verify_allocation_review

FIXTURES=Path(__file__).parents[2]/'data/fixtures/independent_catalog'

class IntentFirstTest(unittest.IsolatedAsyncioTestCase):
    def test_allocation_only_typed_fixture_and_reviewed_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            path=str(Path(directory)/'fixture.sqlite3')
            raw={'restaurants':json.loads((FIXTURES/'restaurants.json').read_text()),'dishes':json.loads((FIXTURES/'dishes.json').read_text())}
            catalog,_=validate_canonical(mapped_records(raw,json.loads((FIXTURES/'mapping.json').read_text())),source='synthetic-stage')
            initialize(path)
            with connect(path) as db:
                db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id),dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
                db.execute('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',(1,'nonveg','["peanut"]','Mysuru',999))
            commerce.setup(path,catalog['restaurants'],source='synthetic-stage');recovery.setup(path);accounts.migration(path)
            revision=0
            for slot,diet,kind,qty in [('first','veg',None,1),('second','jain',None,1),('third','eggetarian','egg',2)]:
                result=meal_intent.edit(path,1,{'expected_revision':revision,'operation':'add_slot','slot_id':slot,'quantity':qty});revision=result['revision']
                requirement={'diet':diet}
                if kind: requirement['required_kind']=kind
                result=meal_intent.edit(path,1,{'expected_revision':revision,'operation':'set_requirements','slot_id':slot,'requirements':requirement});revision=result['revision']
            cart=commerce.view(path,1,[])
            review=proposals.create(path,1,'budgets',budget_change={'budget_paise':90000,'expected_cart_version':cart['cart_version']})
            self.assertEqual(review['status'],'FEASIBLE')
            proposals.apply(path,1,review['proposals'][0]['proposal_id'])
            result=meal_intent.edit(path,1,{'expected_revision':revision,'operation':'select','slot_id':'second','dish_id':'ck-103'});revision=result['revision']
            result=meal_intent.edit(path,1,{'expected_revision':revision,'operation':'lock','slot_id':'second'});revision=result['revision']
            plan=meal_intent.plan(path,1,{'expected_revision':revision,'candidates':{s:['ck-100','ck-103','ck-104','ck-105'] for s in ('first','second','third')}})
            self.assertEqual((plan['status'],plan['verification']['status']),('FEASIBLE','VERIFIED'))
            self.assertTrue(plan['search_complete'])  # Complete only within these supplied candidates.
            proposal=proposals.create(path,1,'meal_allocation',meal_revision=revision,
                meal_assignment=dict(zip(('first','second','third'),plan['slot_assignments'])),expected_cart_version=plan['cart_version'])
            # Proposal creation verifies one assignment; it does not rerun the planner.
            self.assertFalse(proposal['search_complete'])
            self.assertEqual(proposal['checked'],1)
            assignment=verify_allocation_review(path,1,db_state(path,1),proposal['proposals'][0])
            self.assertEqual(assignment['second'],'ck-103')
            self.assertEqual(db_state(path,1)['cart'],{})
            self.assertEqual(db_state(path,1)['orders'],0)
            # Explicit fixture approval precedes an isolated stock disruption.
            proposals.apply(path,1,proposal['proposals'][0]['proposal_id'])
            before=db_state(path,1);target=assignment['first']
            self.assertNotIn(target,(assignment['second'],assignment['third']))
            with connect(path) as db:
                stored=json.loads(db.execute('select restaurants from development_catalog where id=1').fetchone()[0])
                next(d for restaurant in stored for d in restaurant['dishes'] if d['id']==target)['available']=False
                db.execute('update development_catalog set restaurants=? where id=1',(json.dumps(stored),))
            repair=proposals.create(path,1,'meal_repair',meal_revision=revision,
                meal_candidates={s:['ck-100','ck-103','ck-104','ck-105'] for s in ('first','second','third')},
                expected_cart_version=before['allocation'][1])
            self.assertEqual(repair['status'],'FEASIBLE')
            candidate=repair['proposals'][0]
            repaired=verify_allocation_review(path,1,db_state(path,1),candidate)
            self.assertNotEqual(repaired['first'],target)
            self.assertEqual((repaired['second'],repaired['third']),(assignment['second'],assignment['third']))
            impact={entry['slot_id']:entry for entry in candidate['review']['slot_impact']}
            self.assertEqual((impact['second']['before'],impact['second']['after'],impact['second']['locked']),('ck-103','ck-103',True))
            self.assertEqual((impact['third']['quantity'],impact['third']['before'],impact['third']['after']),(2,assignment['third'],assignment['third']))
            self.assertEqual(db_state(path,1),before)
            self.assertEqual(db_state(path,1)['orders'],0)

    async def test_abstract_review_then_explicit_application_and_verified_allocation(self):
        with tempfile.TemporaryDirectory() as directory:
            path=str(Path(directory)/'intent.sqlite3')
            raw={'restaurants':json.loads((FIXTURES/'restaurants.json').read_text()),'dishes':json.loads((FIXTURES/'dishes.json').read_text())}
            catalog,_=validate_canonical(mapped_records(raw,json.loads((FIXTURES/'mapping.json').read_text())),source='intent-first-synthetic')
            initialize(path)
            with connect(path) as db:
                db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id),dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
                db.execute('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',(1,'nonveg','["peanut"]','Mysuru',999))
            commerce.setup(path,catalog['restaurants'],source='intent-first-synthetic');recovery.setup(path);accounts.migration(path)
            operations=[{'operation':'add_slot','quantity':1,'requirements':{'diet':'veg'}},
                        {'operation':'add_slot','quantity':1,'requirements':{'diet':'jain','allergens':['peanuts']}},
                        {'operation':'add_slot','quantity':2,'requirements':{'diet':'eggetarian','required_kind':'egg'}}]
            payload=json.dumps({'operations':operations,'budget_paise':90000,'request_allergens':['peanuts']})
            cart=commerce.view(path,1,[])
            session={'uid':1,'token':'synthetic-session-credential','history':[]}
            client=groq_tests.GroqTest(methodName='runTest')
            with patch.object(genie,'DB',path):
                events, requests, _=await client.run_turn([groq_tests.reply(groq_tests.tool_call('review_meal_batch',payload,'synthetic'))],
                    message='Make a three-slot meal plan: one vegetarian, one Jain, and two portions of an egg dish; total 900 rupees maximum and no peanuts.',
                    session=session,call=AsyncMock(return_value={'status':'OK','data':cart}))
            review=next(value for kind,value in events if kind=='meal_batch_review')
            slots=review['after']['slots']
            self.assertEqual(meal_intent.read(path,1)['slots'],[])
            self.assertEqual(commerce.view(path,1,[])['items'],[])
            self.assertEqual([s['dish_id'] for s in slots],[None,None,None])
            self.assertEqual([s['quantity'] for s in slots],[1,1,2])
            self.assertEqual([s['requirements']['diet'] for s in slots],['veg','jain','eggetarian'])
            self.assertEqual(slots[2]['requirements']['required_kind'],'egg')
            self.assertEqual(slots[1]['requirements']['allergens'],['peanut'])
            self.assertEqual((review['after']['budget_paise'],review['after']['request_allergens']),(90000,['peanut']))
            tool=next(t for t in requests[0]['tools'] if t['function']['name']=='review_meal_batch')
            self.assertIn('does not need a selected dish',tool['function']['description'])
            self.assertFalse(any(t['function']['name']=='place_order' for t in requests[0]['tools']))
            # Emulate explicit approval using the exact reviewed batch. Handler-level
            # approval and revision checks have separate regression coverage.
            applied=meal_intent.batch(path,1,session['meal_operation_review']['batch'],apply=True)
            ids=[slot['id'] for slot in applied['slots']]
            selected=meal_intent.edit(path,1,{'expected_revision':applied['revision'],'operation':'select','slot_id':ids[1],'dish_id':'ck-103'})
            locked=meal_intent.edit(path,1,{'expected_revision':selected['revision'],'operation':'lock','slot_id':ids[1]})
            candidates={slot_id:['ck-100','ck-103','ck-104','ck-105'] for slot_id in ids}
            plan=meal_intent.plan(path,1,{'expected_revision':locked['revision'],'candidates':candidates})
            self.assertEqual((plan['status'],plan['verification']['status']),('FEASIBLE','VERIFIED'))
            self.assertEqual(commerce.view(path,1,[])['items'],[])
            cart=commerce.view(path,1,[])
            with patch.object(genie,'DB',path):
                events, requests, _=await client.run_turn([groq_tests.reply(groq_tests.tool_call('review_meal_basket','{"action":"allocation"}','allocation'))],
                    message='Find a complete basket for these meals.',session=session,
                    call=AsyncMock(return_value={'status':'OK','data':cart}))
            allocation=next(data for kind,data in events if kind=='meal_basket_review')
            self.assertEqual(allocation['status'],'FEASIBLE')
            self.assertEqual(allocation['proposals'][0]['review']['verification']['status'],'VERIFIED')
            self.assertEqual(allocation['proposals'][0]['review']['meal_assignment'][ids[1]],'ck-103')
            provider_context=requests[0]['messages'][-1]['content']
            self.assertIn('Persisted meal requirements',provider_context)
            self.assertIn('"food_budget_paise": 90000',provider_context)
            self.assertIn('"order_allergens": ["peanut"]',provider_context)
            self.assertNotIn('address',provider_context)
            self.assertEqual(commerce.view(path,1,[])['items'],[])
            with connect(path) as db: self.assertEqual(db.execute('select count(*) from orders').fetchone()[0],0)

    async def test_mock_clarification_does_not_create_review_for_incomplete_or_named_dish(self):
        cases=[('Please arrange meals for my group.','How many portions should each meal have?'),
               ('Make a meal plan with the restaurant special.','Which restaurant and dish do you mean?')]
        for request,clarification in cases:
            with self.subTest(request=request):
                session={'uid':1,'token':'synthetic','history':[]}
                with patch.object(genie.meal_intent,'read',return_value={'revision':0,'slots':[]}), \
                     patch.object(genie.meal_intent,'batch') as batch:
                    events, _, _=await groq_tests.GroqTest(methodName='runTest').run_turn([groq_tests.reply(text=clarification)],message=request,session=session)
                    batch.assert_not_called()
                self.assertFalse(any(kind=='meal_batch_review' for kind,_ in events))
                self.assertNotIn('meal_operation_review',session)
