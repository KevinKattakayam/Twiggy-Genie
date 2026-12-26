"""Reviewed search fields survive continuation and are independently checked."""
import asyncio
from contextlib import asynccontextmanager, closing
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch, AsyncMock
from starlette.requests import Request
from backend import commerce, genie, proposals, request_store, request_intelligence as ri, recommendation_assurance as assurance
from backend.dev_api import connect
from backend.tests import test_customer_preferences as fixture


def requirement(field,value,*,hard=True):
    return ri.Requirement(field=field,value=value,scope='request',source='conversation',revision=1,review='unreviewed',hard=hard)

class ReviewedContinuationTest(TestCase):
    def setUp(self):fixture.PreferencesTest.setUp(self)
    def tearDown(self):fixture.PreferencesTest.tearDown(self)
    def state(self,scope='per_item',**extra):
        fields={'quantity':1,'budget_paise':18500,'budget_scope':scope,'required_kind':'veg','cuisine':'South Indian','restaurant':'Copper Kite',**extra}
        return ri.RequestState(revision=1,requirements=[requirement(k,v) for k,v in fields.items()],search=ri.SearchScope())
    def test_reviewed_fields_round_trip_and_scope_correction(self):
        state=self.state();intent=ri.continuation_from_state(state)
        self.assertEqual((intent.budget_paise,intent.budget_scope,intent.required_kind,intent.cuisine,intent.restaurant_requirement),(18500,'per_item','veg','South Indian','Copper Kite'))
        self.assertEqual({(r.field,str(r.value),r.hard) for r in ri.from_food_continuation(intent,1).requirements}, {(r.field,str(r.value),r.hard) for r in state.requirements})
        unresolved=self.state('unknown').model_copy(update={'unresolved':['budget_scope']})
        revised=ri.apply_draft_edits(unresolved,ri.DraftRequirementBatch(expected_revision=1,edits=[{'operation':'replace','field':'budget_scope','value':'food_subtotal'}]))
        self.assertNotIn('budget_scope',revised.unresolved)
        self.assertEqual(ri.continuation_from_state(revised).budget_scope,'food_subtotal')
    def test_reverified_candidate_cannot_bypass_scoped_budget_or_identity(self):
        state=self.state();intent=ri.continuation_from_state(state);draft=request_store.create(self.db,1,state.model_dump())
        session={'uid':1};results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':'ck-100'},{'id':'ck-103'}]}]}
        ref=assurance.issue(self.db,session,results,requirements=intent,allow_selection=True,existing_request=draft,now=10)
        output=assurance.verify(self.db,session,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']},now=11)
        rows={row['candidate_id']:row for row in output['candidates']}
        self.assertEqual(rows['ck-100']['status'],'CONDITIONAL')
        self.assertEqual(rows['ck-103']['status'],'REJECTED')
        self.assertTrue(output['read_only'])
        forged=self.state(restaurant='Another Restaurant');draft=request_store.create(self.db,1,forged.model_dump())
        intent=ri.continuation_from_state(forged);ref=assurance.issue(self.db,session,results,requirements=intent,allow_selection=True,existing_request=draft,now=12)
        output=assurance.verify(self.db,session,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']},now=13)
        self.assertTrue(all(row['status']=='REJECTED' for row in output['candidates']))
        with closing(connect(self.db)) as db:
            self.assertEqual(commerce.rows(db,1),{});self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
    def test_reviewed_per_item_budget_persists_only_after_proposal_approval(self):
        state=ri.RequestState(revision=1,requirements=[requirement('quantity',1),requirement('budget_paise',18500),requirement('budget_scope','per_item')],search=ri.SearchScope())
        intent=ri.continuation_from_state(state);draft=request_store.create(self.db,1,state.model_dump(),now=100)
        review=proposals.create(self.db,1,'request_requirements',now=101,recommendation={'request_id':draft['request_id'],'request_revision':1,'requirements':intent.model_dump()})
        with closing(connect(self.db)) as db:self.assertIsNone(commerce.settings(db,1)['per_item_budget_paise'])
        proposals.apply(self.db,1,review['proposals'][0]['proposal_id'],now=102)
        with closing(connect(self.db)) as db:self.assertEqual(commerce.settings(db,1)['per_item_budget_paise'],18500)

class ResumeClarificationTest(IsolatedAsyncioTestCase):
    def setUp(self):fixture.PreferencesTest.setUp(self)
    def tearDown(self):fixture.PreferencesTest.tearDown(self)
    async def test_unscoped_budget_asks_before_mcp_dispatch(self):
        state=ri.RequestState(revision=1,requirements=[requirement('quantity',1),requirement('budget_paise',18500)],unresolved=['budget_scope'],search=ri.SearchScope())
        draft=request_store.create(self.db,1,state.model_dump())
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/','query_string':b'','headers':[]})
        owner={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=owner),patch.object(genie,'search_continuation',new_callable=AsyncMock) as search:
            result=await genie.resume_commerce_request(draft['request_id'],genie.ResumeRequest(expected_revision=1),request,'1','owner')
        self.assertEqual(result['status'],'CLARIFY');self.assertEqual(result['reason'],'budget_scope');search.assert_not_called()

class ReviewedConstraintSafetyTest(TestCase):
    def test_reviewed_budget_never_raises_account_default(self):
        from backend import proposals
        conf={'request_diet':None,'request_allergens':[],'budget_paise':None,'per_item_budget_paise':None,
              'max_eta_minutes':None,'min_spice_level':None,'max_spice_level':None,'spice_required':False}
        intent={'quantity':1,'budget_paise':90000,'budget_scope':'food_subtotal'}
        self.assertEqual(proposals.narrow_order_constraints(conf,intent,user={'budget':500})['budget_paise'],50000)
        with self.assertRaises(commerce.Rejected):proposals.narrow_order_constraints(conf,intent)
    def test_maximum_only_does_not_resolve_qualitative_spice(self):
        from backend import proposals
        conf={'request_diet':None,'request_allergens':[],'budget_paise':None,'per_item_budget_paise':None,
              'max_eta_minutes':None,'min_spice_level':None,'max_spice_level':None,'spice_required':True}
        result=proposals.narrow_order_constraints(conf,{'quantity':1,'max_spice_level':3,'spice_required':True},user={'budget':500})
        self.assertTrue(result['spice_required']);self.assertEqual(result['max_spice_level'],3)
