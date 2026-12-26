"""Synthetic handler workflow: mocked Groq and MCP transport, real SQLite services."""
import asyncio
import copy
from contextlib import asynccontextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace
from starlette.requests import Request
from backend import accounts, commerce, diagnostics, genie, groq, meal_intent, proposals, recovery
from backend.catalog import mapped_records, validate_canonical
from backend.dev_api import connect, initialize
from evals.organizer_tasks import parse_events
from tools.connected_flagship_acceptance import db_state
from tools.live_flagship_acceptance import PilotStop, verify_allocation_review

ROOT=Path(__file__).parents[2]/'data/fixtures/independent_catalog'

class MealGroqWorkflowTest(unittest.IsolatedAsyncioTestCase):
    async def test_mock_groq_reviewed_batch_allocation_repair_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path=str(Path(directory)/'workflow.sqlite3')
            raw={'restaurants':json.loads((ROOT/'restaurants.json').read_text()),'dishes':json.loads((ROOT/'dishes.json').read_text())}
            catalog,_=validate_canonical(mapped_records(raw,json.loads((ROOT/'mapping.json').read_text())),source='synthetic-workflow')
            initialize(db_path)
            with connect(db_path) as db:
                db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id),dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
                db.execute('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',(1,'nonveg','["peanut"]','Mysuru',999))
                db.execute('INSERT INTO tokens VALUES(?,?)',(sha256(b'synthetic-token').hexdigest(),1))
            commerce.setup(db_path,catalog['restaurants'],source='synthetic-workflow')
            recovery.setup(db_path); accounts.migration(db_path)
            mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
            @asynccontextmanager
            async def fake_client(_token): yield mcp
            async def fake_call(_mcp,name,args):
                try:
                    if name=='view_cart': data=commerce.view(db_path,1,[])
                    elif name=='add_to_cart' and args.get('proposal_id'): data=proposals.apply(db_path,1,args['proposal_id'])
                    elif name=='preview_order': data=commerce.preview(db_path,1,[])
                    elif name=='place_order': data=commerce.place(db_path,1,[],args['confirmation_id'],args.get('high_value_acknowledged_total_paise'))
                    else: raise AssertionError('Unexpected mocked MCP tool')
                    return {'status':'OK','data':data}
                except commerce.Rejected as error: return {'status':'REJECTED','message':str(error)}
            def model(name,args):
                return ({'role':'assistant','content':None,'tool_calls':[{'id':'synthetic-call','type':'function',
                    'function':{'name':name,'arguments':json.dumps(args)}}]}, {'prompt_tokens':20,'completion_tokens':10})
            operations=[]
            for slot,diet in [('first','veg'),('second','jain'),('third','eggetarian')]:
                requirement={'diet':diet}
                if slot=='third': requirement.update(required_kind='egg',allergens=['peanuts'])
                # Synthetic variant of the observed shape; the redacted live
                # journal does not establish whether its slot IDs were present.
                entry={'operation':'add_slot','quantity':2 if slot=='third' else 1,'requirements':requirement}
                if slot=='second': entry['slot_id']=slot  # Referenced by the explicit lock below.
                operations.append(entry)
            operations.extend([{'operation':'select','slot_id':'second','dish_id':'ck-103'},
                               {'operation':'lock','slot_id':'second'}])
            replies=[model('review_meal_batch',{'operations':operations,'budget_paise':90000,'request_allergens':['peanut']}),
                     model('review_meal_basket',{'action':'allocation'}),model('review_meal_basket',{'action':'repair'})]
            async def provider(*args): return replies.pop(0)
            session={'uid':1,'token':'synthetic-token','history':[],'pending':None,'approval':'NO_PENDING_PREVIEW',
                     'lock':asyncio.Lock(),'order_id':None}
            sid='synthetic-workflow-session'; genie.SESSIONS[sid]=session
            request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/chat',
                             'query_string':b'','headers':[(b'host',b'localhost')]})
            async def chat(message):
                response=await genie.chat(genie.Chat(message=message),request,'1',sid)
                frames=[chunk async for chunk in response.body_iterator]
                return parse_events(''.join(x.decode() if isinstance(x,bytes) else x for x in frames))
            records=[]; diagnostic_token=diagnostics.COLLECTOR.set(records)
            try:
                with patch.object(genie,'DB',db_path), patch.object(genie,'client',fake_client), patch.object(genie,'call',side_effect=fake_call), \
                     patch.object(groq,'complete',side_effect=provider) as model_calls, patch.dict(os.environ,{'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'synthetic-key','GROQ_MODEL':'synthetic-model'}):
                    initial=await chat('Plan three meals: vegetarian, Jain and two portions of an egg dish, under 900 total without peanuts. Lock the Jain choice to ck-103.')
                    batch=initial['meal_batch_review'][0]
                    observed={item['event'] for item in records}
                    self.assertTrue({'meal_review_invocation','meal_review_validation','meal_review_constructed','public_review_serialized'} <= observed)
                    self.assertEqual(meal_intent.read(db_path,1)['slots'],[])
                    self.assertIn('ck-103',batch['selected_names'])
                    self.assertTrue(batch['after']['slots'][1]['locked'])
                    self.assertEqual(batch['after']['slots'][2]['requirements']['required_kind'],'egg')
                    self.assertEqual(batch['after']['slots'][2]['requirements']['allergens'],['peanut'])
                    self.assertEqual(batch['after']['request_allergens'],['peanut'])
                    self.assertEqual(batch['after']['budget_paise'],90000)
                    saved=await genie.apply_meal_operation(genie.MealOperationReview(review_id=batch['review_id']),request,'1',sid)
                    self.assertEqual(saved['status'],'OK')
                    self.assertEqual(len(meal_intent.read(db_path,1)['slots']),3)
                    self.assertTrue(meal_intent.read(db_path,1)['slots'][1]['locked'])
                    self.assertEqual(meal_intent.read(db_path,1)['slots'][2]['requirements']['required_kind'],'egg')
                    unavailable=await chat('Repair my basket.')
                    self.assertFalse(unavailable.get('meal_basket_review'))
                    self.assertEqual(unavailable['workflow_route'][0]['source'],'deterministic_guard')
                    self.assertEqual(commerce.view(db_path,1,[])['items'],[])
                    self.assertEqual(model_calls.await_count,1)
                    basket=await chat('Find a complete basket for these meals.')
                    review=basket['meal_basket_review'][0]
                    self.assertEqual(review['orchestration_source'],'deterministic_workflow')
                    self.assertEqual(commerce.view(db_path,1,[])['items'],[])
                    assignment=verify_allocation_review(db_path,1,db_state(db_path,1),review['proposals'][0])
                    self.assertEqual(len(assignment),3)
                    self.assertEqual(assignment['second'],'ck-103')
                    altered=copy.deepcopy(review['proposals'][0]);altered['review']['snapshot']['total_paise']-=1
                    with self.assertRaises(PilotStop): verify_allocation_review(db_path,1,db_state(db_path,1),altered)
                    altered=copy.deepcopy(review['proposals'][0]);altered['review']['meal_assignment']['second']='ck-100'
                    with self.assertRaises(PilotStop): verify_allocation_review(db_path,1,db_state(db_path,1),altered)
                    self.assertEqual(commerce.view(db_path,1,[])['items'],[])
                    self.assertTrue(any(x['event']=='meal_planner_result' and x['status']=='FEASIBLE' and x['verification']=='VERIFIED' for x in records))
                    self.assertTrue(any(x['event']=='meal_basket_proposal' and x['action']=='allocation' for x in records))
                    applied=await genie.approve_proposal(genie.ProposalApproval(proposal_id=review['proposals'][0]['proposal_id']),request,'1',sid)
                    self.assertEqual(applied['status'],'OK')
                    before={i['dish_id']:i['quantity'] for i in commerce.view(db_path,1,[])['items']}
                    self.assertEqual(before,{'ck-103':1,'ck-104':2,'ck-105':1})
                    with connect(db_path) as db:
                        stored=commerce.catalog(db)
                        next(d for r in stored for d in r['dishes'] if d['id']=='ck-105')['available']=False
                        db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(stored),))
                    real_create=genie.proposals.create
                    def altered_impact(*args,**kwargs):
                        result=real_create(*args,**kwargs)
                        if args[2]=='meal_repair' and result['proposals']:
                            next(item for item in result['proposals'][0]['review']['slot_impact'] if item['slot_id']=='second')['after']='ck-100'
                        return result
                    with patch.object(genie.proposals,'create',side_effect=altered_impact):
                        refused=await chat('One selected dish is unavailable. Repair the meals, preserving the locked choice and all other unaffected selections.')
                    self.assertFalse(refused.get('meal_basket_review'))
                    self.assertIn('preserving the other selections', ''.join(x['text'] for x in refused.get('text',[])))
                    self.assertEqual({i['dish_id']:i['quantity'] for i in commerce.view(db_path,1,[])['items']},before)
                    repair=await chat('Please repair the meals after the unavailable item.')
                    repair_review=repair['meal_basket_review'][0]
                    self.assertEqual(repair_review['orchestration_source'],'deterministic_workflow')
                    self.assertEqual(model_calls.await_count,1)
                    self.assertTrue(any(x['event']=='meal_basket_proposal' and x['action']=='repair' for x in records))
                    impact=repair_review['proposals'][0]['review']['slot_impact']
                    self.assertEqual([x['after'] for x in impact],['ck-100','ck-103','ck-104'])
                    self.assertEqual({i['dish_id']:i['quantity'] for i in commerce.view(db_path,1,[])['items']},before)
                    fixed=await genie.approve_proposal(genie.ProposalApproval(proposal_id=repair_review['proposals'][0]['proposal_id']),request,'1',sid)
                    self.assertEqual(fixed['status'],'OK')
                    self.assertEqual(meal_intent.reconciliation(db_path,1)['status'],'CONSISTENT')
                    self.assertEqual({i['dish_id']:i['quantity'] for i in commerce.view(db_path,1,[])['items']},{'ck-100':1,'ck-103':1,'ck-104':2})
                    saved_cart=db_state(db_path,1)
                    with connect(db_path) as db:
                        stored=commerce.catalog(db);next(d for r in stored for d in r['dishes'] if d['id']=='ck-103')['available']=False
                        db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(stored),))
                    locked=await chat('Repair my basket.')
                    self.assertEqual(locked['meal_basket_review'][0]['status'],'NEEDS_USER_DECISION')
                    self.assertEqual(locked['meal_basket_review'][0]['orchestration_source'],'deterministic_workflow')
                    self.assertEqual(db_state(db_path,1),saved_cart)
                    self.assertEqual(model_calls.await_count,1)
                    with connect(db_path) as db:
                        stored=commerce.catalog(db);next(d for r in stored for d in r['dishes'] if d['id']=='ck-103')['available']=True
                        db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(stored),))
                    self.assertEqual(meal_intent.reconciliation(db_path,1)['status'],'REQUIRES_REVALIDATION')
                    refreshed=await chat('Repair my basket.')
                    renewed_review=refreshed['meal_basket_review'][0]
                    self.assertEqual(renewed_review['orchestration_source'],'deterministic_workflow')
                    self.assertTrue(renewed_review['proposals'])
                    self.assertEqual(db_state(db_path,1),saved_cart)
                    renewed=renewed_review['proposals'][0]['proposal_id']
                    approved=await genie.approve_proposal(genie.ProposalApproval(proposal_id=renewed),request,'1',sid)
                    self.assertEqual(approved['status'],'OK')
                    self.assertEqual(meal_intent.reconciliation(db_path,1)['status'],'CONSISTENT')
                    preview=await genie.preview(request,'1',sid); self.assertEqual(preview['status'],'OK')
                    placed=await genie.approve(genie.Approval(stage='order',review_id=preview['preview']['review_id']),request,'1',sid)
                    self.assertEqual(placed['status'],'OK')
                    with connect(db_path) as db: self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
            finally:
                diagnostics.COLLECTOR.reset(diagnostic_token)
                genie.SESSIONS.pop(sid,None)
