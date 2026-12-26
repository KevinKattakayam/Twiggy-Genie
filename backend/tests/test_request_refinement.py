"""Owner-bound draft refinement assertions using independent fixture data."""
import json
import asyncio
from hashlib import sha256
from unittest.mock import patch
from fastapi import HTTPException
from starlette.requests import Request
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
from pydantic import ValidationError
from backend import commerce,genie,proposals,request_store,recommendation_assurance as assurance,food_continuation,request_intelligence as ri
from backend.catalog import mapped_records,validate_canonical
from backend.dev_api import connect
from tools.import_catalog import _database

FIXTURE=Path(__file__).resolve().parents[2]/'data/fixtures/independent_catalog'
class DraftRefinementTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.db=str(Path(self.tmp.name)/'data.sqlite3')
        raw={x:json.loads((FIXTURE/(x+'.json')).read_text()) for x in ('restaurants','dishes')}
        mapping=json.loads((FIXTURE/'mapping.json').read_text())
        catalog=validate_canonical(mapped_records(raw,mapping),source='independent-synthetic-v1',availability_policy='strict')[0]
        _database(self.db,catalog,'independent-synthetic-v1','synthetic')
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'jain','["peanut"]','Mysuru',500),(2,'veg','[]','Mysuru',500)])
        state=ri.RequestState(revision=1,requirements=[ri.Requirement(field='quantity',value=1,scope='request',source='conversation',revision=1,review='unreviewed')],search=ri.SearchScope(food_query='lentil'))
        self.key=request_store.create(self.db,1,state.model_dump(),now=100)['request_id']
    def read(self):return request_store.read(self.db,1,self.key,now=101)
    def test_numeric_spice_resolves_only_the_qualitative_draft_question(self):
        original=food_continuation.FoodContinuation(food_query='lentil',request_allergens=['soy'],spice_required=True)
        draft=request_store.create(self.db,1,ri.from_food_continuation(original,1).model_dump(),now=100)
        with connect(self.db) as db: before=commerce.settings(db,1); items=commerce.rows(db,1)
        result=request_store.edit_draft(self.db,1,draft['request_id'],{'expected_revision':1,'edits':[
            {'operation':'add','field':'min_spice_level','value':3}]},now=101)
        revised=ri.RequestState.model_validate(result['state'])
        self.assertNotIn('qualitative_spice',revised.unresolved)
        self.assertIn('quantity_provenance',revised.unresolved)
        continuation=ri.continuation_from_state(revised)
        self.assertEqual((continuation.spice_required,continuation.min_spice_level),(False,3))
        self.assertEqual(continuation.request_allergens,['soy'])
        self.assertIn('peanut',result['composition']['allergens'])
        with connect(self.db) as db:
            self.assertEqual(commerce.settings(db,1),before);self.assertEqual(commerce.rows(db,1),items)
    def test_maximum_alone_does_not_clear_qualitative_spice(self):
        original=food_continuation.FoodContinuation(food_query='lentil',spice_required=True)
        draft=request_store.create(self.db,1,ri.from_food_continuation(original,1).model_dump(),now=100)
        result=request_store.edit_draft(self.db,1,draft['request_id'],{'expected_revision':1,'edits':[
            {'operation':'add','field':'max_spice_level','value':4}]},now=101)
        self.assertIn('qualitative_spice',result['state']['unresolved'])
        self.assertTrue(result['state']['search']['spice_required'])
    def test_batch_preserves_account_and_does_not_mutate_cart(self):
        with connect(self.db) as db: before=commerce.settings(db,1); items=commerce.rows(db,1)
        result=request_store.edit_draft(self.db,1,self.key,{'expected_revision':1,'edits':[
            {'operation':'replace','field':'quantity','value':2},
            {'operation':'add','field':'allergens','value':['soy']},
            {'operation':'add','field':'max_spice_level','value':2}]},now=101)
        self.assertEqual(result['revision'],2);self.assertEqual(result['composition']['quantity'],2)
        self.assertEqual(result['composition']['diet_requirements'],['jain'])
        self.assertEqual(result['composition']['allergens'],['peanut','soy'])
        self.assertEqual({x['field']:x['value'] for x in result['state']['requirements']},{'quantity':2,'allergens':['soy'],'max_spice_level':2})
        with connect(self.db) as db:
            self.assertEqual(commerce.settings(db,1),before);self.assertEqual(commerce.rows(db,1),items)
    def test_revised_draft_rejects_previously_issued_candidate_context(self):
        with connect(self.db) as db:
            restaurant=commerce.catalog(db)[0]
        results={'restaurants':[{'id':restaurant['id'],'matching_dishes':[{'id':restaurant['dishes'][0]['id']}]}]}
        session={'uid':1}
        request=food_continuation.FoodContinuation(food_query='lentil',quantity=1)
        ref=assurance.issue(self.db,session,results,requirements=request)
        before=assurance.verify(self.db,session,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']})
        request_store.edit_draft(self.db,1,before['request_id'],{'expected_revision':before['draft_revision'],'edits':[{'operation':'replace','field':'quantity','value':2}]})
        after=assurance.verify(self.db,session,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']})
        self.assertIn(after['status'],('STALE','REJECTED'))

    def test_draft_edit_does_not_create_cart_settings(self):
        with connect(self.db) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM cart_settings WHERE user_id=1').fetchone())
        request_store.edit_draft(self.db,1,self.key,{'expected_revision':1,'edits':[{'operation':'replace','field':'quantity','value':2}]},now=101)
        with connect(self.db) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM cart_settings WHERE user_id=1').fetchone())

    def test_reordered_draft_can_be_reviewed_and_applied_without_cart_loss(self):
        # Independently construct a draft, then edit its first field so that
        # its storage order differs from the request projection's order.
        original=food_continuation.FoodContinuation(requested_diet='veg',request_allergens=['soy'],quantity=1)
        initial=ri.from_food_continuation(original,1).model_copy(update={'unresolved':[]})
        draft=request_store.create(self.db,1,initial.model_dump(),now=100)
        changed=request_store.edit_draft(self.db,1,draft['request_id'],{'expected_revision':1,'edits':[
            {'operation':'replace','field':'diet','value':'jain'}]},now=101)
        revised=ri.RequestState.model_validate(changed['state'])
        req=ri.continuation_from_state(revised)
        self.assertEqual([r.field for r in revised.requirements],['allergens','quantity','diet'])
        with connect(self.db) as db:
            catalog=commerce.catalog(db); commerce.settings(db,1)
            db.execute('INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(1,?,1)',('ck-103',))
        preview=commerce.preview(self.db,1,catalog,now=101)
        review=proposals.create(self.db,1,'request_requirements',now=102,recommendation={
            'request_id':draft['request_id'],'request_revision':2,'requirements':req.model_dump()})
        token=review['proposals'][0]['proposal_id']
        impact=review['proposals'][0]['review']['requirement_impact']
        self.assertEqual(impact['whole_cart']['status'],'VERIFIED')
        self.assertEqual(impact['individual_items'][0]['quantity'],1)
        self.assertEqual(impact['replacement_search'],'NOT_SEARCHED')
        self.assertEqual(impact['lock_status'],'NOT_EVALUATED')
        with connect(self.db) as db:
            self.assertEqual(commerce.rows(db,1),{'ck-103':1})
            self.assertEqual(commerce.settings(db,1)['request_allergens'],[])
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,2,token,now=103)
        result=proposals.apply(self.db,1,token,now=103)
        self.assertEqual(result['constraints']['request_diet'],'jain')
        self.assertEqual(result['constraints']['request_allergens'],['soy'])
        with connect(self.db) as db:
            self.assertEqual(commerce.rows(db,1),{'ck-103':1})
            self.assertEqual(commerce.profile(db,1)['allergens'],['peanut'])
        with self.assertRaises(commerce.Rejected):commerce.place(self.db,1,catalog,preview['confirmation_id'],now=104)
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,token,now=104)

    def test_modified_impact_is_rejected_atomically(self):
        request=food_continuation.FoodContinuation(requested_diet='jain',quantity=1)
        initial=ri.from_food_continuation(request,1).model_copy(update={'unresolved':[]})
        draft=request_store.create(self.db,1,initial.model_dump(),now=100)
        review=proposals.create(self.db,1,'request_requirements',now=101,recommendation={
            'request_id':draft['request_id'],'request_revision':1,'requirements':request.model_dump()})
        token=review['proposals'][0]['proposal_id']; digest=sha256(token.encode()).hexdigest()
        with connect(self.db) as db:
            raw=json.loads(db.execute('SELECT proposal FROM cart_proposals WHERE token_hash=?',(digest,)).fetchone()[0])
            raw['requirement_impact']['outcome']='COMPATIBLE'
            db.execute('UPDATE cart_proposals SET proposal=? WHERE token_hash=?',(json.dumps(raw),digest))
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,token,now=102)
        with connect(self.db) as db:
            self.assertEqual(commerce.rows(db,1),{})
            self.assertIsNone(commerce.settings(db,1)['request_diet'])
            self.assertEqual(db.execute('SELECT consumed FROM cart_proposals WHERE token_hash=?',(digest,)).fetchone()[0],0)

    def test_invalid_batch_rolls_back_every_edit(self):
        before=self.read()
        with self.assertRaises(commerce.Rejected):
            request_store.edit_draft(self.db,1,self.key,{'expected_revision':1,'edits':[
                {'operation':'replace','field':'quantity','value':3},
                {'operation':'add','field':'min_spice_level','value':5},
                {'operation':'add','field':'max_spice_level','value':2}]},now=101)
        self.assertEqual(self.read(),before)
    def test_removal_requires_fresh_quantity_and_preserves_account_allergen(self):
        result=request_store.edit_draft(self.db,1,self.key,{'expected_revision':1,'edits':[{'operation':'remove','field':'quantity'}]},now=101)
        self.assertIn('quantity_provenance',result['state']['unresolved']);self.assertIn('peanut',result['composition']['allergens'])
    def test_cross_account_stale_and_concurrent_requests(self):
        change={'expected_revision':1,'edits':[{'operation':'replace','field':'quantity','value':2}]}
        with self.assertRaises(commerce.Rejected):request_store.edit_draft(self.db,2,self.key,change,now=101)
        def worker():
            try:request_store.edit_draft(self.db,1,self.key,change,now=101);return 'ok'
            except commerce.Rejected:return 'stale'
        with ThreadPoolExecutor(max_workers=2) as pool: outcomes=list(pool.map(lambda _:worker(),range(2)))
        self.assertEqual(sorted(outcomes),['ok','stale']);self.assertEqual(self.read()['revision'],2)
    def test_authenticated_endpoint_invalidates_old_reference(self):
        async def scenario():
            owner={'uid':1,'lock':asyncio.Lock(),'recommendation_context':{'request_id':self.key,'id':'old'}}
            other={'uid':2,'lock':asyncio.Lock()}
            request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/requests/x/refine','query_string':b'','headers':[]})
            body=ri.DraftRequirementBatch.model_validate({'expected_revision':1,'edits':[{'operation':'replace','field':'quantity','value':2}]})
            with patch.object(request_store.time,'time',return_value=101),patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'require_resolved'),patch.object(genie,'session_for',side_effect=lambda key:owner if key=='owner' else other):
                with self.assertRaises(HTTPException) as denied:
                    await genie.refine_commerce_request(self.key,body,request,'1','other')
                self.assertEqual(denied.exception.status_code,409)
                result=await genie.refine_commerce_request(self.key,body,request,'1','owner')
                self.assertEqual(result['revision'],2);self.assertFalse(result['cart_changed'])
                self.assertFalse(result['selection_authorized']);self.assertNotIn('recommendation_context',owner)
                with self.assertRaises(HTTPException):await genie.refine_commerce_request(self.key,body,request,'1','owner')
        asyncio.run(scenario())
    def test_malformed_and_scope_forgery_are_rejected(self):
        for edit in ({'operation':'replace','field':'quantity','value':'2'}, {'operation':'remove','field':'quantity','value':1}, {'operation':'add','field':'diet','value':'veg','scope':'account'}):
            with self.subTest(edit=edit),self.assertRaises(ValidationError):ri.DraftRequirementBatch.model_validate({'expected_revision':1,'edits':[edit]})
        self.assertEqual(self.read()['revision'],1)
if __name__=='__main__': unittest.main()
