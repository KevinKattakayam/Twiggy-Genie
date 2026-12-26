"""Saved recommendation references are read-only and revision-bound."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import json
import multiprocessing
import tempfile
import time
import unittest

from backend import (approval_workflow_fences, commerce, recommendation_assurance,
                     recommendation_checkpoint, request_intelligence, request_store)
from backend.dev_api import connect
from backend.tests.test_request_checkpoint import make_db

TOKEN='synthetic-review-owner-token';SESSION='synthetic-review-owner-session'


def _compete_review(path,request_id,authority,barrier,queue):
    barrier.wait(10)
    try:
        recommendation_checkpoint.resume(path,1,request_id,1,bearer=TOKEN,session=SESSION,authority=authority)
        queue.put('accepted')
    except commerce.Rejected:queue.put('rejected')


class RecommendationCheckpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=str(Path(self.tmp.name)/'review.sqlite');make_db(self.db)
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',
                [(1,'veg','["peanut"]','Mysuru',500),(2,'veg','[]','Mysuru',500)])
            db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,1)',(sha256(TOKEN.encode()).hexdigest(),))
        items=[request_intelligence.Requirement(field='quantity',value=1,scope='request',source='conversation',revision=1,review='unreviewed'),
               request_intelligence.Requirement(field='max_spice_level',value=2,scope='request',source='conversation',revision=1,review='unreviewed')]
        state=request_intelligence.RequestState(revision=1,requirements=items,search=request_intelligence.SearchScope(food_query='lentil'))
        self.draft=request_store.create(self.db,1,state.model_dump())
        self.session={'uid':1,'token':TOKEN}
        ref=recommendation_assurance.issue(self.db,self.session,{'restaurants':[{'id':'v-21','matching_dishes':[{'id':'ck-103'}]}]},
              allow_selection=False,requirements=request_intelligence.continuation_from_state(state),existing_request=self.draft)
        checked=recommendation_assurance.verify(self.db,self.session,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids'],'quantity':1})
        self.assertEqual(checked['status'],'OK')
        self.saved=recommendation_checkpoint.capture(self.db,self.session,verified_candidates=['ck-103'])

    def authority(self):return approval_workflow_fences.start(self.db,1,SESSION)
    def resume(self,revision=1,**kwargs):
        return recommendation_checkpoint.resume(self.db,kwargs.get('uid',1),self.draft['request_id'],revision,
                  bearer=kwargs.get('token',TOKEN),session=kwargs.get('session',SESSION),authority=kwargs.get('authority') or self.authority())

    def test_saved_review_reverifies_without_restoring_authority(self):
        with self.assertRaises(commerce.Rejected):recommendation_checkpoint.list_owner(self.db,2,bearer=TOKEN)
        self.assertEqual(recommendation_checkpoint.list_owner(self.db,1,bearer=TOKEN)[0]['review_revision'],1)
        result=self.resume()
        self.assertTrue(result['resumed_review']);self.assertTrue(result['read_only'])
        self.assertFalse(result['selection_authorized']);self.assertFalse(result['prior_approval_restored'])
        self.assertNotIn('context_id',result);self.assertEqual(result['review_revision'],2)
        self.assertEqual(next(x['value'] for x in result['request_intelligence']['state']['requirements'] if x['field']=='max_spice_level'),2)
        self.assertIn('peanut',result['request_intelligence']['composition']['allergens'])
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
        with self.assertRaises(commerce.Rejected):self.resume()
        self.assertEqual(self.resume(revision=2)['review_revision'],3)

    def test_capture_only_server_verified_subset_and_rejects_empty(self):
        context=self.session['recommendation_context']
        context['candidates'].append('ck-101');context['restaurant_ids']['ck-101']='v-21'
        saved=recommendation_checkpoint.capture(self.db,self.session,verified_candidates=['ck-103'])
        with connect(self.db) as db:
            refs=json.loads(db.execute('SELECT candidates FROM recommendation_review_checkpoints_v1 WHERE request_id=?',(self.draft['request_id'],)).fetchone()[0])
        self.assertEqual(refs,[{'dish_id':'ck-103','restaurant_id':'v-21'}]);self.assertEqual(saved['review_revision'],2)
        with self.assertRaises(commerce.Rejected):recommendation_checkpoint.capture(self.db,self.session,verified_candidates=[])
        with self.assertRaises(commerce.Rejected):recommendation_checkpoint.capture(self.db,self.session,verified_candidates=['synthetic-forged'])

    def test_changed_profile_and_catalog_change_revert_fail_closed(self):
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=1',('["peanut","milk"]',))
        with self.assertRaises(commerce.Rejected):self.resume()
        with connect(self.db) as db:
            db.execute('UPDATE users SET allergens=? WHERE id=1',('["peanut"]',))
            raw=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
            changed=json.loads(raw);changed[0]['dishes'][0]['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(changed),))
            db.execute('UPDATE development_catalog SET restaurants=?',(raw,))
        with self.assertRaises(commerce.Rejected):self.resume()

    def test_owner_session_token_and_lease_are_required(self):
        auth=self.authority()
        for values in ({'uid':2},{'session':'different-session'},{'token':'wrong-token'}):
            with self.subTest(values=values),self.assertRaises(commerce.Rejected):self.resume(authority=auth,**values)
        with connect(self.db) as db:db.execute('UPDATE workflow_leases_v1 SET expires_at=0 WHERE workflow_id=?',(auth[0],))
        with self.assertRaises(commerce.Rejected):self.resume(authority=auth)

    def test_expired_changed_draft_and_concurrent_revision(self):
        authorities=[self.authority(),self.authority()]
        def work(auth):
            try:self.resume(authority=auth);return 'accepted'
            except commerce.Rejected:return 'rejected'
        with ThreadPoolExecutor(max_workers=2) as pool:outcomes=list(pool.map(work,authorities))
        self.assertEqual(sorted(outcomes),['accepted','rejected'])
        with connect(self.db) as db:db.execute('UPDATE recommendation_review_checkpoints_v1 SET expires_at=0 WHERE request_id=?',(self.draft['request_id'],))
        with self.assertRaises(commerce.Rejected):self.resume(revision=2)

    def test_review_disappears_when_draft_changes(self):
        request_store.edit_draft(self.db,1,self.draft['request_id'],{'expected_revision':1,'edits':[{'operation':'replace','field':'quantity','value':2}]})
        self.assertEqual(recommendation_checkpoint.list_owner(self.db,1,bearer=TOKEN),[])
        with self.assertRaises(commerce.Rejected):self.resume()

    def test_unresolved_placement_and_cancellation_never_replay(self):
        from backend import recovery
        recovery.setup(self.db)
        with connect(self.db) as db:
            db.execute('INSERT INTO genie_recovery VALUES(?,?,?,?)',('synthetic-session-hash',1,'synthetic-confirmation-hash',time.time()+60))
        with self.assertRaises(commerce.Rejected):self.resume()
        with connect(self.db) as db:
            db.execute('DELETE FROM genie_recovery')
            db.execute('INSERT INTO order_cancellation_operations_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (1,'synthetic-operation-id','synthetic-workflow-id','synthetic-order','synthetic-hash',None,
                 'synthetic-worker',1,'synthetic-bearer','DISPATCH_PENDING',None,time.time(),time.time()))
        with self.assertRaises(commerce.Rejected):self.resume()
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state FROM order_cancellation_operations_v1').fetchone()[0],'DISPATCH_PENDING')
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)

    def test_revoked_bearer_cannot_list_or_resume(self):
        authority=self.authority()
        with connect(self.db) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(sha256(TOKEN.encode()).hexdigest(),))
        with self.assertRaises(commerce.Rejected):recommendation_checkpoint.list_owner(self.db,1,bearer=TOKEN)
        with self.assertRaises(commerce.Rejected):self.resume(authority=authority)

    def test_competing_processes_respect_review_revision(self):
        ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
        workers=[ctx.Process(target=_compete_review,args=(self.db,self.draft['request_id'],self.authority(),barrier,queue)) for _ in range(2)]
        for worker in workers:worker.start()
        try:
            for worker in workers:worker.join(15)
            self.assertTrue(all(worker.exitcode==0 for worker in workers))
            self.assertEqual(sorted([queue.get(timeout=3),queue.get(timeout=3)]),['accepted','rejected'])
        finally:
            for worker in workers:
                if worker.is_alive():worker.kill();worker.join(5)
            queue.close()
