"""Owner and revision assertions for persistent conversational drafts."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest

from backend import commerce, request_intelligence as ri, request_store
from backend.dev_api import initialize, connect


class RequestStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=str(Path(self.tmp.name)/'draft.sqlite')
        initialize(self.db)
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',
                           [(1,'veg','[]','Pune',500),(2,'veg','[]','Pune',500)])
        self.state=ri.RequestState(revision=1,requirements=[ri.Requirement(
            field='allergens',value=['soy'],scope='request',source='conversation',
            revision=1,review='unreviewed')]).model_dump()

    def tearDown(self): self.tmp.cleanup()

    def test_owner_revision_expiry_and_restart(self):
        draft=request_store.create(self.db,1,self.state,now=100)
        key=draft['request_id']
        self.assertEqual(request_store.read(self.db,1,key,now=101)['state'],self.state)
        with self.assertRaises(commerce.Rejected): request_store.read(self.db,2,key,now=101)
        updated={**self.state,'revision':2}
        request_store.revise(self.db,1,key,1,updated,now=102)
        with self.assertRaises(commerce.Rejected): request_store.revise(self.db,1,key,1,updated,now=103)
        self.assertEqual(request_store.read(self.db,1,key,now=104)['revision'],2)
        with self.assertRaises(commerce.Rejected): request_store.read(self.db,1,key,now=1900)

    def test_close_and_account_authority_cannot_be_forged(self):
        key=request_store.create(self.db,1,self.state,now=100)['request_id']
        with self.assertRaises(commerce.Rejected): request_store.close(self.db,2,key,1,now=101)
        request_store.close(self.db,1,key,1,now=101)
        with self.assertRaises(commerce.Rejected): request_store.read(self.db,1,key,now=102)
        forged={**self.state,'requirements':[{'field':'diet','value':'veg','scope':'account',
                  'source':'account','review':'saved','revision':1,'hard':True}]}
        with self.assertRaises(commerce.Rejected): request_store.create(self.db,1,forged,now=100)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT allergens FROM users WHERE id=1').fetchone()[0],'[]')

    def test_concurrent_edits_only_one_revision_wins(self):
        key=request_store.create(self.db,1,self.state,now=100)['request_id']
        updated={**self.state,'revision':2}
        def revise():
            try:
                request_store.revise(self.db,1,key,1,updated,now=101)
                return 'applied'
            except commerce.Rejected:
                return 'stale'
        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes=list(workers.map(lambda _:revise(), range(2)))
        self.assertEqual(sorted(outcomes),['applied','stale'])
        self.assertEqual(request_store.read(self.db,1,key,now=102)['revision'],2)
