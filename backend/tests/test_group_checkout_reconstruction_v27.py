"""Synthetic same-host group checkout reconstruction; not independent DR."""
from contextlib import closing
from hashlib import sha256
import copy,json,os,sqlite3,unittest
from pathlib import Path
from unittest.mock import patch
from backend import collaborative_groups as groups,group_shared_basket as basket,group_fractional_checkout as checkout,commerce
from backend import group_checkout_reconstruction as evidence,evidence_auth_v14 as auth,order_evidence_export,restore_lab
from backend.dev_api import connect
from backend.tests import test_shared_basket_v22 as basket_fixture
from backend.tests import test_group_checkout_v7 as checkout_fixture


class GroupReconstructionTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{},clear=False);self.env.start();os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None)
        basket_fixture.BasketTests.setUp(self)
        root=Path(self.tmp.name);self.ref=root/'reference.json';self.backup=root/'backup.sqlite'
        self.dest=root/'evidence';self.dest.mkdir(mode=0o700);self.keys=root/'keys';self.keys.mkdir(mode=0o700)
        restore_lab.initialize(self.db,self.ref);os.environ['TWIGGY_RECOVERY_REFERENCE']=str(self.ref)
        with closing(connect(self.db)) as db,db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]);restaurant=copy.deepcopy(catalog[0])
            restaurant['id']='restore-unfamiliar-venue';restaurant['name']='Restoration test venue'
            dish=copy.deepcopy(next(d for d in restaurant['dishes'] if d['id']=='d4'));dish.update(id='restore-unfamiliar-dish',name='Restoration plate',price_paise=20003)
            restaurant['dishes']=[dish];catalog.append(restaurant);db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        state=groups.inspect(self.db,1,self.gid,bearer_digest=self.digests[1]);groups.set_restaurant_policy(self.db,1,self.gid,state['revision'],True,bearer_digest=self.digests[1])
        state=groups.inspect(self.db,1,self.gid,bearer_digest=self.digests[1]);groups.select(self.db,1,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}],bearer_digest=self.digests[1])
        state=groups.inspect(self.db,1,self.gid,bearer_digest=self.digests[1]);members=[m['member_id'] for m in state['members']]
        items=[{'selection_id':None,'dish_id':'d4','quantity':1,'shares':[{'member_id':members[0],'weight':1},{'member_id':members[1],'weight':2}]},
               {'selection_id':None,'dish_id':'restore-unfamiliar-dish','quantity':1,'shares':[{'member_id':members[1],'weight':3},{'member_id':members[2],'weight':7}]}]
        review=basket.propose(self.db,1,self.gid,state['revision'],items,bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        self.draft=checkout.preview(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,applied['group_revision'])
        self.other_group=groups.create(self.db,1,100000,bearer_digest=self.digests[1])['group_id']
        for uid in (2,3):
            other=groups.inspect(self.db,1,self.other_group,bearer_digest=self.digests[1])
            invite=groups.invite(self.db,1,self.other_group,other['revision'],bearer_digest=self.digests[1])
            groups.join(self.db,uid,invite['token'],bearer_digest=self.digests[uid])
        other=groups.inspect(self.db,1,self.other_group,bearer_digest=self.digests[1]);ids=[m['member_id'] for m in other['members']]
        item={'selection_id':None,'dish_id':'d4','quantity':1,'shares':[{'member_id':ids[0],'weight':2},{'member_id':ids[1],'weight':5}]}
        other_review=basket.propose(self.db,1,self.other_group,other['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.other_group,other_review,bearer_digest=self.digests[uid])
        other_applied=basket.apply(self.db,1,self.other_group,other_review,bearer_digest=self.digests[1])
        self.other_draft=checkout.preview(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.other_group,other_applied['group_revision'])
        from backend.tests.test_commerce import FIXTURE
        with closing(connect(self.db)) as db,db:
            db.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(4,'veg','[]','Pune',500)")
        commerce.update_cart(self.db,4,FIXTURE,'d4',1,'add',None,None,None,None,False)
        self.individual_confirmation=commerce.preview(self.db,4,FIXTURE)['confirmation_id']
        restore_lab.backup(self.db,self.ref,self.backup)
        order_evidence_export.configure(self.db,str(self.dest),'group-reconstruction-synthetic')
        auth.configure(self.ref,str(self.keys),'synthetic-producer',evidence_directory=str(self.dest))
        os.environ['TWIGGY_EVIDENCE_KEY_DIRECTORY']=str(self.keys)
        self.assertEqual(evidence.enable(self.db,str(self.backup),str(self.ref),str(self.keys))['status'],'ENABLED')

    def tearDown(self):
        self.env.stop();basket_fixture.BasketTests.tearDown(self)

    def captured(self):
        order=checkout.approve(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,self.draft['checkout_id'],'order')
        result=evidence.export(self.db,1,self.gid,self.draft['checkout_id'],str(self.ref),str(self.keys))
        self.assertEqual(result['status'],'EXPORTED')
        return order,self.dest/(result['evidence_id']+'.json')

    def restore(self):
        Path(self.db).unlink()
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref);record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=restore_lab._hash(self.backup));restore_lab._write(ref,record)
        restore_lab.resume(self.db,self.ref,self.backup)

    def test_reconstructs_committed_group_checkout_without_replay(self):
        order,path=self.captured();self.assertNotIn(checkout_fixture.TOKENS[1],path.read_text());self.restore()
        with patch.object(checkout,'approve',side_effect=AssertionError('must not replay checkout')):
            result=evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
            self.assertEqual(result['status'],'RECONSTRUCTED');self.assertEqual(result['admission'],'BLOCKED')
            self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))['status'],'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM group_order_members_v1 WHERE order_id=?',(order['order_id'],)).fetchone()[0],3)
            self.assertEqual(db.execute('SELECT count(*) FROM group_order_partitions_v1 WHERE parent_order_id=?',(order['order_id'],)).fetchone()[0],2)
            captured=json.loads(db.execute('SELECT evidence FROM group_fractional_checkouts_v1 WHERE checkout_id=?',(self.draft['checkout_id'],)).fetchone()[0])
            self.assertTrue(checkout.verify(captured))
            self.assertEqual(sum(share['cost_paise'] for selection in captured['selections'] for share in selection['shares']),40003)
            self.assertEqual(captured['snapshot']['total_paise'],60003)
            self.assertEqual(sum(i['quantity'] for i in captured['snapshot']['items']),3)
            self.assertEqual(db.execute('SELECT state,last_error FROM group_outbox_delivery_v1').fetchone(),('DEAD','RECOVERY_DELIVERY_UNKNOWN'))
            self.assertEqual(db.execute('SELECT state,last_error FROM order_lifecycle_outbox_v1 WHERE order_id=?',(order['order_id'],)).fetchone(),('DEAD','RECOVERY_DELIVERY_UNKNOWN'))
        with self.assertRaises(restore_lab.RecoveryBlocked):
            with connect(self.db):pass

    def test_group_stream_rejects_missing_interior_evidence(self):
        first,first_path=self.captured()
        second=checkout.approve(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.other_group,self.other_draft['checkout_id'],'order')
        exported=evidence.export(self.db,1,self.other_group,self.other_draft['checkout_id'],str(self.ref),str(self.keys))
        self.assertEqual(exported['sequence'],2);second_path=self.dest/(exported['evidence_id']+'.json');self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,str(self.ref),second_path,str(self.backup),str(self.keys))
        self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),first_path,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),second_path,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id IN (?,?)',(first['order_id'],second['order_id'])).fetchone()[0],2)

    def test_checkout_created_after_backup_records_gap_without_blocking_order(self):
        fresh=checkout.preview(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,groups.inspect(self.db,1,self.gid,bearer_digest=self.digests[1])['revision'])
        order=checkout.approve(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,fresh['checkout_id'],'order')
        result=evidence.export(self.db,1,self.gid,fresh['checkout_id'],str(self.ref),str(self.keys))
        self.assertEqual(result['status'],'GAP_RECORDED');path=self.dest/(result['evidence_id']+'.json');self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:self.assertFalse(db.execute('SELECT 1 FROM orders WHERE id=?',(order['order_id'],)).fetchone())

    def test_signature_and_owner_protection(self):
        order,path=self.captured()
        with self.assertRaises(order_evidence_export.EvidenceError):evidence.export(self.db,2,self.gid,self.draft['checkout_id'],str(self.ref),str(self.keys))
        self.restore();signature=next(self.dest.glob('*.signature.json'));payload=json.loads(signature.read_text())
        payload['signature']='0'*128;signature.write_text(json.dumps(payload));os.chmod(signature,0o600)
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:self.assertFalse(db.execute('SELECT 1 FROM orders WHERE id=?',(order['order_id'],)).fetchone())

    def test_tampered_evidence_and_wrong_backup_fail_closed(self):
        order,path=self.captured();self.restore();wrong=self.backup.with_name('wrong.sqlite');wrong.write_bytes(self.backup.read_bytes()+b'x')
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,str(self.ref),path,str(wrong),str(self.keys))
        payload=json.loads(path.read_text());payload['body']['order_id']='forged-order-identity';path.write_text(json.dumps(payload));os.chmod(path,0o600)
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:self.assertFalse(db.execute('SELECT 1 FROM orders WHERE id=?',(order['order_id'],)).fetchone())
