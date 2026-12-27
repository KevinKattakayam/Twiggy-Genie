"""Same-host synthetic recovery; no independent disaster-recovery claim."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from backend import commerce, evidence_auth_v14 as auth, order_evidence_export, proposal_reconstruction_evidence as evidence, proposals, restore_lab
from backend.dev_api import connect
from backend.tests.test_targeted_repair_v20 import TargetedRepairTest


class ProposalReconstructionTest(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{},clear=False);self.env.start();os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None)
        TargetedRepairTest.setUp(self)
        root=Path(self.tmp.name);self.ref=root/'reference.json';self.backup=root/'backup.sqlite'
        self.dest=root/'evidence';self.dest.mkdir(mode=0o700);self.keys=root/'keys';self.keys.mkdir(mode=0o700)
        restore_lab.initialize(self.db,self.ref);os.environ['TWIGGY_RECOVERY_REFERENCE']=str(self.ref)

    def tearDown(self):self.env.stop();TargetedRepairTest.tearDown(self)

    def prepare(self,kind='cart_edit'):
        if kind=='cart_edit':return proposals.create(self.db,1,'cart_edit',target='sun',cart_edit={'operation':'set','quantity':2})['proposals'][0]['proposal_id']
        if kind=='repair':return proposals.create(self.db,1,'targeted_repair',target='sun',targeted_filters={'lower_price':True})['proposals'][0]['proposal_id']
        return proposals.create(self.db,1,'conversational_requirements',order_restrictions={'requested_diet':'jain','request_allergens':['sesame'],'budget_paise':70000,'budget_scope':'food_subtotal','max_spice_level':3})['proposals'][0]['proposal_id']

    def enroll(self):
        restore_lab.backup(self.db,self.ref,self.backup)
        order_evidence_export.configure(self.db,str(self.dest),'proposal-synthetic')
        auth.configure(self.ref,str(self.keys),'proposal-producer',evidence_directory=str(self.dest))
        os.environ['TWIGGY_EVIDENCE_KEY_DIRECTORY']=str(self.keys)
        self.assertEqual(evidence.enable(self.db,str(self.backup),str(self.ref),str(self.keys))['status'],'ENABLED')

    def capture(self,token,uid=1):
        before=commerce.view(self.db,uid,self.catalog);proposals.apply(self.db,uid,token)
        after=commerce.view(self.db,uid,self.catalog);ident=sha256(token.encode()).hexdigest()
        result=evidence.export(self.db,uid,ident,str(self.ref),str(self.keys))
        return before,after,result,self.dest/(result['evidence_id']+'.json')

    def restore(self):
        Path(self.db).unlink()
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref);record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=restore_lab._hash(self.backup));restore_lab._write(ref,record)
        restore_lab.resume(self.db,self.ref,self.backup)

    def test_cart_edit_reconstructs_without_replaying_proposal(self):
        token=self.prepare();self.enroll();before,after,result,path=self.capture(token)
        self.assertEqual(result['status'],'EXPORTED');self.assertNotIn(token,path.read_text())
        self.restore()
        with patch.object(proposals,'apply',side_effect=AssertionError('must not replay proposal')):
            value=evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
            self.assertEqual(value['status'],'RECONSTRUCTED');self.assertEqual(value['admission'],'BLOCKED')
            self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))['status'],'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=1')),{'sun':2,'fern':1})
            self.assertEqual(db.execute('SELECT result_cart_version FROM proposal_operation_outcomes_v1 WHERE user_id=1').fetchone(),(after['cart_version'],))
            self.assertEqual(db.execute('SELECT consumed FROM cart_proposals WHERE token_hash=?',(sha256(token.encode()).hexdigest(),)).fetchone(),(1,))
        with self.assertRaises(restore_lab.RecoveryBlocked):
            with connect(self.db):pass

    def test_reviewed_replacement_and_combined_restrictions_restore(self):
        token=self.prepare('repair');self.enroll();_,after,result,path=self.capture(token)
        self.assertEqual(result['status'],'EXPORTED');self.restore()
        self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:self.assertEqual(dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=1')),{i['dish_id']:i['quantity'] for i in after['items']})

    def test_reviewed_removal_is_reconstructed(self):
        review=proposals.create(self.db,1,'cart_edit',target='sun',cart_edit={'operation':'remove','quantity':None})
        token=review['proposals'][0]['proposal_id'];self.enroll();_,_,result,path=self.capture(token)
        self.assertEqual(result['status'],'EXPORTED');self.restore()
        self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:self.assertEqual(dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=1')) ,{'fern':1})

    def test_combined_restrictions_restore_actual_committed_facts(self):
        token=self.prepare('requirements');self.enroll();_,after,result,path=self.capture(token)
        self.assertEqual(result['status'],'EXPORTED');self.restore()
        self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT request_diet FROM cart_order_diet WHERE user_id=1').fetchone(),('jain',))
            self.assertEqual(json.loads(db.execute('SELECT request_allergens FROM cart_settings WHERE user_id=1').fetchone()[0]),['sesame'])
            self.assertEqual(db.execute('SELECT max_spice_level FROM cart_spice_levels WHERE user_id=1').fetchone(),(3,))
            self.assertEqual(db.execute('SELECT budget_paise FROM cart_settings WHERE user_id=1').fetchone(),(70000,))

    def test_compound_cart_and_restrictions_restore_without_replaying_approval(self):
        operations=[{'operation':'set','target':'Menu fern','quantity':2,'replacement':None},
                    {'operation':'replace','target':'Menu sun','quantity':None,'replacement':'Menu cloud'}]
        requirements={'requested_diet':'jain','request_allergens':['sesame'],
                      'budget_paise':70000,'budget_scope':'food_subtotal','max_spice_level':3}
        review=proposals.create(self.db,1,'compound_cart',compound_operations=operations,compound_requirements=requirements)
        token=review['proposals'][0]['proposal_id'];self.enroll();_,after,result,path=self.capture(token)
        self.assertEqual(result['status'],'EXPORTED');self.restore()
        with patch.object(proposals,'apply',side_effect=AssertionError('must not replay proposal')):
            self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
            self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))['status'],'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=1')),
                             {i['dish_id']:i['quantity'] for i in after['items']})
            self.assertEqual(db.execute('SELECT budget_paise,request_allergens FROM cart_settings WHERE user_id=1').fetchone(),(70000,'["sesame"]'))
            self.assertEqual(db.execute('SELECT request_diet FROM cart_order_diet WHERE user_id=1').fetchone(),('jain',))
            self.assertEqual(db.execute('SELECT max_spice_level FROM cart_spice_levels WHERE user_id=1').fetchone(),(3,))

    def test_compound_records_gap_when_backup_has_different_meal_guard(self):
        operations=[{'operation':'set','target':'Menu fern','quantity':2,'replacement':None},
                    {'operation':'remove','target':'Menu sun','quantity':None,'replacement':None}]
        token=proposals.create(self.db,1,'compound_cart',compound_operations=operations)['proposals'][0]['proposal_id']
        from backend import meal_intent
        with closing(connect(self.db)) as db,db:
            meal_intent.setup(db)
            db.execute('INSERT INTO meal_intents VALUES(?,?,?)',(1,0,json.dumps({'slots':[]})))
        self.enroll()
        with closing(connect(self.db)) as db,db: db.execute('DELETE FROM meal_intents WHERE user_id=1')
        _,_,result,path=self.capture(token)
        self.assertEqual(result['status'],'GAP_RECORDED')
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))

    def test_compound_recovery_rejects_restored_meal_state_change(self):
        operations=[{'operation':'set','target':'Menu fern','quantity':2,'replacement':None},
                    {'operation':'remove','target':'Menu sun','quantity':None,'replacement':None}]
        token=proposals.create(self.db,1,'compound_cart',compound_operations=operations)['proposals'][0]['proposal_id']
        self.enroll();_,_,result,path=self.capture(token)
        self.assertEqual(result['status'],'EXPORTED');self.restore()
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS meal_intents (user_id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, state TEXT NOT NULL)')
            db.execute('INSERT INTO meal_intents VALUES(?,?,?)',(1,0,json.dumps({'slots':[]})))
        with self.assertRaises(restore_lab.RecoveryBlocked):
            evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=1')),{'sun':1,'fern':1})

    def test_reviewed_recommendation_selection_is_reconstructed(self):
        from backend import food_continuation,request_intelligence,request_store
        intent=food_continuation.FoodContinuation(quantity=1)
        state=request_intelligence.from_food_continuation(intent,1).model_dump();state['unresolved']=[]
        draft=request_store.create(self.db,1,state)
        review=proposals.create(self.db,1,'recommendation_selection',recommendation={'candidate_id':'cloud','quantity':1,
            'request_id':draft['request_id'],'request_revision':1,'requirements':intent.model_dump(),'intent_revision':0})
        token=review['proposals'][0]['proposal_id'];self.enroll();_,after,result,path=self.capture(token)
        self.assertEqual(result['status'],'EXPORTED');self.restore()
        self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:self.assertEqual(dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=1')),{i['dish_id']:i['quantity'] for i in after['items']})

    def test_later_proposal_records_gap_without_blocking_customer(self):
        self.prepare();self.enroll();token=self.prepare();_,_,result,path=self.capture(token)
        self.assertEqual(result['status'],'GAP_RECORDED');self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))

    def test_tampering_and_cross_owner_are_rejected(self):
        token=self.prepare();self.enroll();_,_,result,path=self.capture(token)
        with self.assertRaises(order_evidence_export.EvidenceError):evidence.export(self.db,2,sha256(token.encode()).hexdigest(),str(self.ref),str(self.keys))
        signed=next(self.dest.glob('*.signature.json'));body=json.loads(signed.read_text());body['signature']='0'*128;signed.write_text(json.dumps(body));os.chmod(signed,0o600)
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:self.assertEqual(dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=1')),{'sun':1,'fern':1})

    def test_changed_backup_rolls_back_application(self):
        token=self.prepare();self.enroll()
        with closing(sqlite3.connect(self.backup)) as db:db.execute('UPDATE users SET budget=budget+1 WHERE id=1');db.commit()
        with self.assertRaises(order_evidence_export.EvidenceError):proposals.apply(self.db,1,token)
        with closing(connect(self.db)) as db:
            self.assertEqual(dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=1')),{'sun':1,'fern':1})
            self.assertEqual(db.execute('SELECT consumed FROM cart_proposals WHERE token_hash=?',(sha256(token.encode()).hexdigest(),)).fetchone(),(0,))
            self.assertEqual(db.execute('SELECT count(*) FROM proposal_reconstruction_evidence_v1').fetchone(),(0,))

    def test_ordered_evidence_requires_prior_reconstruction(self):
        first=self.prepare()
        commerce.update_cart(self.db,2,self.catalog,'fern',1,'add',None,None,None,None,False)
        second=proposals.create(self.db,2,'cart_edit',target='fern',cart_edit={'operation':'set','quantity':2})['proposals'][0]['proposal_id']
        self.enroll();_,_,one,first_path=self.capture(first);_,_,two,second_path=self.capture(second,2)
        self.assertEqual((one['status'],two['status'],two['sequence']),('EXPORTED','EXPORTED',2));self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,str(self.ref),second_path,str(self.backup),str(self.keys))
        self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),first_path,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        self.assertEqual(evidence.reconstruct_fenced(self.db,str(self.ref),second_path,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=2 AND dish_id=?',('fern',)).fetchone(),(2,))

    def test_anchored_gap_blocks_later_reconstruction(self):
        self.prepare();commerce.update_cart(self.db,2,self.catalog,'fern',1,'add',None,None,None,None,False)
        second=proposals.create(self.db,2,'cart_edit',target='fern',cart_edit={'operation':'set','quantity':2})['proposals'][0]['proposal_id']
        self.enroll();later=self.prepare();_,_,gap,_=self.capture(later);_,_,result,path=self.capture(second,2)
        self.assertEqual((gap['status'],result['status'],result['sequence']),('GAP_RECORDED','EXPORTED',2));self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))


if __name__=='__main__':unittest.main()
