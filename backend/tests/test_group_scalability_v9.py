"""Bounded larger-group selection, review and local simulated checkout."""
from hashlib import sha256
import itertools
import time
import unittest
from backend import collaborative_groups as groups, group_allocation, group_allocation_verifier, group_checkout, group_proposals
from backend.dev_api import connect
from backend.tests import test_collaborative_groups as fixture


class GroupScalabilityTest(unittest.TestCase):
    def setUp(self):
        fixture.CollaborativeGroupsTest.setUp(self)
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',
                           [(n,'veg','[]','Pune',500) for n in range(4,21)])
            db.executemany('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',
                           [(sha256(f'synthetic-larger-token-{n}'.encode()).hexdigest(),n) for n in range(1,21)])
        state=groups.inspect(self.db,1,self.gid)
        groups.set_budget(self.db,1,self.gid,state['revision'],1000000,shared=True)

    def tearDown(self):fixture.CollaborativeGroupsTest.tearDown(self)

    def _members(self,count):
        for uid in range(2,count+1):fixture.CollaborativeGroupsTest.add(self,uid)
        state=groups.inspect(self.db,1,self.gid)
        return state,[{'member_id':m['member_id'],'quantity':1,'candidates':['d1','d4']} for m in state['members']]

    def test_five_member_exact_reference_review_checkout_and_lock(self):
        state,slots=self._members(5)
        locked=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,locked['revision'],locked['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
        revision=groups.inspect(self.db,1,self.gid)['revision'];started=time.perf_counter()
        result=group_allocation.plan(self.db,1,self.gid,revision,slots)
        elapsed=time.perf_counter()-started
        self.assertEqual(result['status'],'FEASIBLE');self.assertEqual(result['independent_verification'],'VERIFIED')
        self.assertEqual(len(result['assignments']),5);self.assertEqual(result['solver_contract']['solver_mode'],'EXACT_BRANCH_AND_BOUND')
        self.assertTrue(result['solver_contract']['search_complete']);self.assertLess(elapsed,10)
        # Separate small-domain oracle: the known synthetic catalog has no
        # extra constraints for these users, so enumerate prices and the one
        # explicit lock without using either application verifier or solver.
        from backend import commerce
        with connect(self.db) as db:
            catalog=commerce.catalog(db)
        prices={d['id']:d['price_paise'] for r in catalog for d in r['dishes']}
        participant=groups.inspect(self.db,2,self.gid)['member_id']
        locked_index=next(i for i,slot in enumerate(slots) if slot['member_id']==participant)
        ref=[]
        for candidate in itertools.product(*(slot['candidates'] for slot in slots)):
            if candidate[locked_index]=='d4':ref.append(sum(prices[dish] for dish in candidate))
        self.assertEqual(result['subtotal_paise'],min(ref))
        self.assertEqual(group_allocation_verifier.verify(self.db,1,self.gid,revision,slots,[x['dish_id'] for x in result['assignments']])['status'],'VERIFIED')
        self.assertEqual(next(x['dish_id'] for x in result['assignments'] if x['member_id']==participant),'d4')
        assignment=[item['dish_id'] for item in result['assignments']]
        proposal=group_proposals.create(self.db,1,'synthetic-larger-token-1',self.gid,revision,slots,assignment,result['bindings'])
        for uid in (1,3,4,5):group_proposals.approve(self.db,uid,f'synthetic-larger-token-{uid}',self.gid,proposal['proposal_id'])
        outcome=group_proposals.apply(self.db,1,'synthetic-larger-token-1',self.gid,proposal['proposal_id'])
        self.assertEqual(outcome['status'],'COMMITTED')
        preview=group_checkout.preview(self.db,1,'synthetic-larger-token-1','synthetic-session',self.gid,outcome['result_revision'])
        placed=group_checkout.approve(self.db,1,'synthetic-larger-token-1','synthetic-session',self.gid,preview['checkout_id'],'order')
        self.assertEqual(placed['status'],'COMMITTED')
        self.assertEqual(group_checkout.track(self.db,5,self.gid,placed['order_id'])['state'],'PLACED')
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM group_order_members_v1').fetchone()[0],5)

    def test_ten_member_bounded_search_is_honest(self):
        state,slots=self._members(10)
        result=group_allocation.plan(self.db,1,self.gid,state['revision'],slots,max_combinations=10)
        self.assertEqual(result['status'],'FEASIBLE');self.assertEqual(len(result['assignments']),10)
        contract=result['solver_contract']
        self.assertEqual(contract['solver_mode'],'BOUNDED_BEST_FIRST')
        self.assertEqual(contract['declared_search_space'],1024)
        self.assertFalse(contract['search_complete']);self.assertEqual(contract['optimality_scope'],'NOT_PROVEN')
        self.assertLessEqual(contract['explored_combinations'],10)

    def test_five_member_repair_preserves_lock_and_requires_affected_approval(self):
        import json
        self._members(5)
        for uid in range(1,6):
            state=groups.inspect(self.db,uid,self.gid)
            groups.select(self.db,uid,self.gid,state['revision'],state['selection_revision'],
                          [{'dish_id':'d1' if uid==3 else 'd4','quantity':1,'locked':uid==2}])
        with connect(self.db) as db:
            data=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for restaurant in data:
                for dish in restaurant['dishes']:
                    if dish['id']=='d1':dish['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(data),))
        state=groups.inspect(self.db,1,self.gid);slots=[{'member_id':m['member_id'],'quantity':1,'candidates':['d4']} for m in state['members']]
        repair=group_allocation.repair(self.db,1,self.gid,state['revision'],slots)
        self.assertEqual((repair['status'],repair['independent_verification']),('FEASIBLE','VERIFIED'))
        locked_id=groups.inspect(self.db,2,self.gid)['member_id'];affected_id=groups.inspect(self.db,3,self.gid)['member_id']
        self.assertEqual(next(x for x in repair['repair_review']['changes'] if x['member_id']==locked_id)['outcome'],'PRESERVED')
        self.assertEqual(next(x for x in repair['repair_review']['changes'] if x['member_id']==affected_id)['outcome'],'REPLACED')
        proposal=group_proposals.create(self.db,1,'synthetic-larger-token-1',self.gid,state['revision'],slots,
            [x['dish_id'] for x in repair['assignments']],repair['bindings'])
        with self.assertRaises(groups.GroupConflict):group_proposals.apply(self.db,1,'synthetic-larger-token-1',self.gid,proposal['proposal_id'])
        group_proposals.approve(self.db,3,'synthetic-larger-token-3',self.gid,proposal['proposal_id'])
        self.assertEqual(group_proposals.apply(self.db,1,'synthetic-larger-token-1',self.gid,proposal['proposal_id'])['status'],'COMMITTED')
        locked=next(member for member in groups.inspect(self.db,2,self.gid)['members'] if member['mine'])
        self.assertEqual([(x['dish_id'],x['locked']) for x in locked['items']],[('d4',True)])

    def test_twenty_members_can_review_and_checkout_with_distinct_high_value_approval(self):
        state,slots=self._members(20)
        for slot in slots:slot['candidates']=['d4']
        revision=state['revision'];result=group_allocation.plan(self.db,1,self.gid,revision,slots,max_combinations=10)
        self.assertEqual((result['status'],len(result['assignments'])),('FEASIBLE',20))
        self.assertTrue(result['solver_contract']['search_complete'])
        proposal=group_proposals.create(self.db,1,'synthetic-larger-token-1',self.gid,revision,slots,
            [x['dish_id'] for x in result['assignments']],result['bindings'])
        for uid in range(1,21):group_proposals.approve(self.db,uid,f'synthetic-larger-token-{uid}',self.gid,proposal['proposal_id'])
        outcome=group_proposals.apply(self.db,1,'synthetic-larger-token-1',self.gid,proposal['proposal_id'])
        preview=group_checkout.preview(self.db,1,'synthetic-larger-token-1','synthetic-session',self.gid,outcome['result_revision'])
        self.assertTrue(preview['high_value_approval_required'])
        response=group_checkout.approve(self.db,1,'synthetic-larger-token-1','synthetic-session',self.gid,preview['checkout_id'],'order')
        self.assertEqual(response['status'],'HIGH_VALUE_APPROVAL_REQUIRED')
        placed=group_checkout.approve(self.db,1,'synthetic-larger-token-1','synthetic-session',self.gid,
                                      preview['checkout_id'],'high_value',response['total_paise'])
        self.assertEqual(placed['status'],'COMMITTED')
        self.assertEqual(group_checkout.track(self.db,20,self.gid,placed['order_id'])['state'],'PLACED')

    def test_large_matching_preserves_locks_and_reports_impossibility(self):
        slots=[{'quantity':1,'candidates':[f'd{i}',f'd{i+1}']} for i in range(8)]
        selected=[(f'd{i+1}',1,True) for i in range(7)]
        positions=group_allocation._bounded_assignment(selected,list(range(8)),slots)
        self.assertEqual(len(set(positions)),7)
        for (dish,quantity,locked),i in zip(selected,positions):
            self.assertTrue(locked);self.assertIn(dish,slots[i]['candidates']);self.assertEqual(quantity,slots[i]['quantity'])
        impossible=[('absent',1,True),*selected]
        self.assertIsNone(group_allocation._bounded_assignment(impossible,list(range(8)),slots))

    def test_large_existing_selection_matching_does_not_claim_global_repair_optimum(self):
        import copy,json
        self._members(3)
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            base=next(d for restaurant in catalog for d in restaurant['dishes'] if d['id']=='d4')
            for i in range(7):
                dish=copy.deepcopy(base);dish['id']=f'synthetic-extra-{i}';dish['name']=f'Synthetic extra {i}';dish['price_paise']=1000
                catalog[0]['dishes'].append(dish)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        owner=groups.inspect(self.db,2,self.gid)
        choices=[{'dish_id':f'synthetic-extra-{i}','quantity':1,'locked':True} for i in range(7)]
        groups.select(self.db,2,self.gid,owner['revision'],owner['selection_revision'],choices)
        state=groups.inspect(self.db,1,self.gid);owner_id=groups.inspect(self.db,2,self.gid)['member_id'];slots=[]
        for member in state['members']:
            names=[choice['dish_id'] for choice in choices] if member['member_id']==owner_id else ['d4']
            slots.extend({'member_id':member['member_id'],'quantity':1,'candidates':[name]} for name in names)
        result=group_allocation.repair(self.db,1,self.gid,state['revision'],slots)
        self.assertEqual(result['status'],'FEASIBLE')
        self.assertEqual(result['solver_contract']['original_slot_matching'],'BOUNDED_HEURISTIC_NOT_GLOBALLY_OPTIMIZED')
        self.assertEqual(result['solver_contract']['optimality_scope'],'FIXED_SLOT_MAPPING_ONLY')
        self.assertFalse(result['repair_review']['minimum_change_proven'])
        self.assertEqual(sum(x['outcome']=='PRESERVED' for x in result['repair_review']['changes']),7)
