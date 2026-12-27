"""Real PostgreSQL worker integration; use only a disposable synthetic DB."""
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import threading
import time
import unittest
from unittest.mock import patch

from backend import postgres_app_storage as storage, postgres_order_outbox as outbox
from backend.app import ProfileIn
from backend.postgres_workflow_pilot import connection,transaction

DSN=os.environ.get('TWIGGY_TEST_POSTGRES_DSN')
W1='synthetic-worker-identity-one';W2='synthetic-worker-identity-two'

@unittest.skipUnless(DSN,'Requires disposable PostgreSQL DSN')
class PostgreSQLOrderOutboxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env=patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':DSN,'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1'},clear=False)
        cls.env.start()
        os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None)
        fixtures=json.loads((Path(__file__).resolve().parents[2]/'data/fixtures/restaurants.json').read_text())['restaurants']
        storage.setup(fixtures,'synthetic-development-only');storage.setup(fixtures,'synthetic-development-only')

    @classmethod
    def tearDownClass(cls): cls.env.stop()

    def setUp(self):
        # One isolated DB for this focused suite. Remove prior test state only
        # from its outbox; other account data is left untouched.
        with connection(DSN) as db,transaction(db):
            db.static('DELETE FROM twiggy_app_v1.order_event_projection_v1; DELETE FROM twiggy_app_v1.order_event_delivery_v1; DELETE FROM twiggy_app_v1.order_events')
        token=storage.issue_eval(ProfileIn(diet='veg',allergens=['peanut'],city='Pune',budget=1000))
        self.token=token;self.uid=storage.token_profile(token)['id'];self.digest=sha256(token.encode()).hexdigest()
        storage.add(self.uid,self.digest,'d4',1,secrets.token_hex(16),0)
        preview=storage.preview(self.uid,self.digest)
        self.order=storage.place(self.uid,self.digest,preview['confirmation_id'],None)['order_id']

    def test_placement_projection_ack_and_ordered_cancellation(self):
        self.assertEqual(outbox.customer_status(self.uid,self.digest,self.order),{'status':'pending'})
        other_token=storage.issue_eval(ProfileIn(diet='veg',allergens=[],city='Pune',budget=1000))
        other_uid=storage.token_profile(other_token)['id'];other_digest=sha256(other_token.encode()).hexdigest()
        self.assertEqual(outbox.customer_status(other_uid,other_digest,self.order),{'status':'unknown'})
        storage.cancel(self.uid,self.digest,self.order,secrets.token_hex(16))
        first=outbox.claim(W1);self.assertEqual(first['status'],'CLAIMED')
        self.assertIsNone(outbox.claim(W2))
        with self.assertRaises(outbox.Conflict):outbox.acknowledge(first['event_id'],W1,first['fence'])
        self.assertFalse(outbox.deliver_local(first['event_id'],W1,first['fence'])['replayed'])
        self.assertTrue(outbox.deliver_local(first['event_id'],W1,first['fence'])['replayed'])
        self.assertEqual(outbox.acknowledge(first['event_id'],W1,first['fence'])['status'],'DONE')
        second=outbox.claim(W2);self.assertNotEqual(first['event_id'],second['event_id'])
        self.assertEqual(outbox.deliver_local(second['event_id'],W2,second['fence'])['sequence'],2)
        self.assertEqual(outbox.acknowledge(second['event_id'],W2,second['fence'])['status'],'DONE')
        self.assertEqual(outbox.customer_status(self.uid,self.digest,self.order),{'status':'recorded'})
        self.assertIsNone(outbox.claim(W1))
        with connection(DSN) as db:
            self.assertEqual(db.params('SELECT sequence,kind FROM twiggy_app_v1.order_event_projection_v1 WHERE order_id=$1 ORDER BY sequence',(self.order,)),[('1','PLACED'),('2','CANCELLED')])

    def test_expired_claim_fences_stale_worker_and_recovers_projection(self):
        first=outbox.claim(W1);outbox.deliver_local(first['event_id'],W1,first['fence'])
        with connection(DSN) as db,transaction(db):
            db.params('UPDATE twiggy_app_v1.order_event_delivery_v1 SET lease_until=0 WHERE event_id=$1',(first['event_id'],))
        second=outbox.claim(W2);self.assertGreater(second['fence'],first['fence'])
        with self.assertRaises(outbox.Conflict):outbox.acknowledge(first['event_id'],W1,first['fence'])
        self.assertTrue(outbox.deliver_local(second['event_id'],W2,second['fence'])['replayed'])
        self.assertEqual(outbox.acknowledge(second['event_id'],W2,second['fence'])['status'],'DONE')

    def test_recovery_fence_and_privacy(self):
        first=outbox.claim(W1)
        with connection(DSN) as db,transaction(db):
            db.params('UPDATE twiggy_app_v1.order_event_delivery_v1 SET recovery_epoch=2 WHERE event_id=$1',(first['event_id'],))
        with self.assertRaises(outbox.Conflict):outbox.deliver_local(first['event_id'],W1,first['fence'])
        with connection(DSN) as db:
            stored=db.params('SELECT worker_digest FROM twiggy_app_v1.order_event_delivery_v1 WHERE event_id=$1',(first['event_id'],))[0][0]
        self.assertEqual(stored,sha256(W1.encode()).hexdigest());self.assertNotIn(W1,stored)

    def test_customer_http_status_is_owner_scoped_and_private(self):
        from fastapi.testclient import TestClient
        from backend.app import app
        other=storage.issue_eval(ProfileIn(diet='veg',allergens=[],city='Pune',budget=1000))
        with patch.dict(os.environ,{'TWIGGY_STORAGE_BACKEND':'postgresql'}):
            client=TestClient(app)
            url='/api/orders/'+self.order+'/local-event'
            self.assertEqual(client.get(url).status_code,401)
            response=client.get(url,headers={'Authorization':'Bearer '+self.token})
            self.assertEqual(response.json(),{'status':'pending'});self.assertEqual(response.headers['cache-control'],'no-store')
            self.assertEqual(client.get(url,headers={'Authorization':'Bearer '+other}).json(),{'status':'unknown'})
            claim=outbox.claim(W1);outbox.deliver_local(claim['event_id'],W1,claim['fence']);outbox.acknowledge(claim['event_id'],W1,claim['fence'])
            self.assertEqual(client.get(url,headers={'Authorization':'Bearer '+self.token}).json(),{'status':'recorded'})
            storage.revoke(self.token)
            self.assertEqual(client.get(url,headers={'Authorization':'Bearer '+self.token}).status_code,401)

    def test_retry_and_invalid_inputs(self):
        first=outbox.claim(W1);self.assertEqual(outbox.defer(first['event_id'],W1,first['fence'])['status'],'RETRY')
        self.assertIsNone(outbox.claim(W2))
        with self.assertRaises(ValueError):outbox.claim('short')
        with self.assertRaises(ValueError):outbox.claim(W1,lease_seconds=float('nan'))
        with self.assertRaises(ValueError):outbox.deliver_local(first['event_id'],W1,0)

    def test_competing_workers_cannot_claim_the_same_event(self):
        gate=threading.Barrier(2);results=[];errors=[]
        def attempt(worker):
            try:gate.wait(timeout=5);results.append(outbox.claim(worker))
            except Exception as error:errors.append(type(error).__name__)
        threads=[threading.Thread(target=attempt,args=(worker,)) for worker in (W1,W2)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(5)
        self.assertFalse(any(thread.is_alive() for thread in threads));self.assertEqual(errors,[])
        self.assertEqual(sum(item is not None for item in results),1)

    def test_lease_must_still_be_live_after_waiting_for_lock(self):
        first=outbox.claim(W1);result=[];started=threading.Event()
        def deliver():
            started.set()
            try:outbox.deliver_local(first['event_id'],W1,first['fence']);result.append('DELIVERED')
            except outbox.Conflict:result.append('REJECTED')
        with connection(DSN) as db,transaction(db):
            db.params('''UPDATE twiggy_app_v1.order_event_delivery_v1
                SET lease_until=EXTRACT(EPOCH FROM clock_timestamp())+0.5 WHERE event_id=$1''',(first['event_id'],))
            thread=threading.Thread(target=deliver);thread.start();self.assertTrue(started.wait(2));time.sleep(1)
        thread.join(5);self.assertFalse(thread.is_alive());self.assertEqual(result,['REJECTED'])

class SQLiteIsolationTest(unittest.TestCase):
    def test_new_postgres_route_does_not_open_sqlite_database(self):
        from fastapi.testclient import TestClient
        from backend.app import app
        with patch.dict(os.environ,{'TWIGGY_STORAGE_BACKEND':'sqlite'}):
            self.assertEqual(TestClient(app).get('/api/orders/synthetic-order/local-event').status_code,404)

if __name__=='__main__':unittest.main()
