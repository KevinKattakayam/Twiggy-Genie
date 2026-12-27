import copy
import unittest
from backend import intent_graph


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.graph=intent_graph.build(42,7,11,[{'id':'a'},{'id':'b'},{'id':'c'}],
                                      {'a':'one','b':'two','c':'one'})

    def test_scope_and_transitive_dependencies_against_explicit_expectations(self):
        self.assertEqual(intent_graph.affected(self.graph,['requirement:b']),
                         ['assignment:b','basket','checkout'])
        self.assertEqual(intent_graph.affected(self.graph,['catalog:one']),
                         ['assignment:a','assignment:c','basket','checkout'])
        self.assertEqual(intent_graph.affected(self.graph,['order']),
                         ['assignment:a','assignment:b','assignment:c','basket','checkout'])
        self.assertEqual(intent_graph.affected(self.graph,['basket_budget']),['basket','checkout'])
        self.assertEqual(intent_graph.affected(self.graph,['lock:a','requirement:b']),
                         ['assignment:a','assignment:b','basket','checkout'])

    def test_canonical_reconstruction_and_fail_closed_invariants(self):
        rebuilt=intent_graph.build(42,7,11,[{'id':'c'},{'id':'a'},{'id':'b'}],
                                    {'c':'one','a':'one','b':'two'})
        self.assertEqual(intent_graph.serialize(self.graph),intent_graph.serialize(rebuilt))
        with self.assertRaises(ValueError): intent_graph.affected(self.graph,['catalog:unknown'])
        broken=copy.deepcopy(self.graph)
        broken['edges'].append({'source':'account','target':'checkout','type':'depends_on'})
        with self.assertRaises(ValueError): intent_graph.validate(broken)

    def test_synthetic_recomputation_slice_has_no_missed_changed_decisions(self):
        from evals.graph_recomputation_slice import run
        result=run()
        self.assertEqual(len(result['scenarios']),11)
        self.assertEqual(result['missed_changed_decisions'],0)
        self.assertEqual(result['total_recomputed'],55)
        with self.assertRaises(ValueError): intent_graph.build(42,7,11,[{'id':'a'}],{})
        with self.assertRaises(ValueError): intent_graph.affected(self.graph,['order'],meal_revision=8)
        with self.assertRaises(ValueError): intent_graph.affected(self.graph,['order'],owner=43)
        broken=copy.deepcopy(self.graph); broken['nodes'][0]['owner']=43
        with self.assertRaises(ValueError): intent_graph.validate(broken)
        broken=copy.deepcopy(self.graph)
        broken['edges']=[e for e in broken['edges'] if not (e['source']=='assignment:b' and e['target']=='requirement:b')]
        with self.assertRaises(ValueError): intent_graph.validate(broken)

class PersistedOrderGraphTest(unittest.TestCase):
    def test_owner_scoped_order_evidence_survives_reconstruction(self):
        import sqlite3
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('CREATE TABLE users(id INTEGER PRIMARY KEY);'
                         'CREATE TABLE orders(id TEXT,user_id INTEGER,snapshot TEXT,placed_at REAL);')
        db.executemany('INSERT INTO users VALUES(?)',[(1,),(2,)])
        db.executemany('INSERT INTO orders VALUES(?,?,?,?)',[
            ('owner-order',1,'{"items":[1]}',10),('other-order',2,'{"items":[2]}',11)])
        records=intent_graph.collect_order_page(db,1)['records']
        self.assertEqual(len(records),1)
        self.assertEqual(records[0]['type'],'order_decision')
        self.assertNotIn('owner-order',str(records))
        self.assertNotEqual(records[0]['id'],intent_graph.collect_order_page(db,2)['records'][0]['id'])
        graph=intent_graph.build(1,1,1,[{'id':'slot'}],{'slot':'dish'},decisions=records)
        self.assertEqual(intent_graph.serialize(graph),intent_graph.serialize(intent_graph.build(
            1,1,1,[{'id':'slot'}],{'slot':'dish'},decisions=intent_graph.collect_order_page(db,1)['records'])))
        self.assertNotIn(records[0]['id'],intent_graph.affected(graph,['order']))
        broken=copy.deepcopy(graph)
        broken['edges']=[e for e in broken['edges'] if e['source']!=records[0]['id']]
        with self.assertRaises(ValueError):intent_graph.validate(broken)

    def test_order_evidence_digest_must_match(self):
        record={'id':'order:x','type':'order_decision','source_digest':'a'*64}
        graph=intent_graph.build(1,1,1,[{'id':'slot'}],{'slot':'dish'},decisions=[record])
        next(n for n in graph['nodes'] if n['type']=='order_evidence')['source_digest']='b'*64
        with self.assertRaises(ValueError):intent_graph.validate(graph)

    def test_active_graph_independent_of_paginated_order_history(self):
        import sqlite3
        db=sqlite3.connect(':memory:');self.addCleanup(db.close)
        db.executescript('CREATE TABLE users(id INTEGER PRIMARY KEY);CREATE TABLE orders(id TEXT,user_id INTEGER,snapshot TEXT,placed_at REAL);')
        db.executemany('INSERT INTO users VALUES(?)',[(1,),(2,)])
        self.assertTrue(intent_graph.collect_order_page(db,1)['complete'])
        db.executemany('INSERT INTO orders VALUES(?,?,?,?)',[(f'o{i:04}',1,'{}',i) for i in range(300)]+[('other',2,'{}',1)])
        self.assertEqual(intent_graph.collect_decisions(db,1,now=1000),[])
        first=intent_graph.collect_order_page(db,1,limit=256)
        self.assertEqual(len(first['records']),256);self.assertFalse(first['complete'])
        second=intent_graph.collect_order_page(db,1,after=first['next_cursor'],limit=256)
        self.assertEqual(len(second['records']),44);self.assertTrue(second['complete'])
        self.assertEqual(len({x['id'] for x in first['records']+second['records']}),300)
        self.assertEqual(len(intent_graph.collect_order_page(db,2)['records']),1)
        db.execute("UPDATE orders SET snapshot='not-json' WHERE id='o0000'")
        with self.assertRaises(ValueError):intent_graph.collect_order_page(db,1)
        self.assertEqual(intent_graph.collect_decisions(db,1,now=1000),[])
