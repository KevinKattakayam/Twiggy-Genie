import copy
import json
import multiprocessing
import os
import sqlite3
import tempfile
import unittest
from backend import catalog_revision


def update(path, price):
    with sqlite3.connect(path,timeout=10) as db:
        db.execute('BEGIN IMMEDIATE')
        menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
        menu[0]['dishes'][0]['price_paise']=price
        catalog_revision.replace_catalog(db,menu)


class EntityEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.path=os.path.join(self.temp.name,'db')
        self.menu=[{'id':'r','open':True,'city':'X','dishes':[{'id':'d','price_paise':100,'available':True,'allergens':[],'spice_level':2}]}]
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE development_catalog(id INTEGER PRIMARY KEY,restaurants TEXT NOT NULL,source TEXT NOT NULL)')
            db.execute('INSERT INTO development_catalog VALUES(1,?,?)',(json.dumps(self.menu),'fixture'))
            catalog_revision.setup(db)

    def tearDown(self): self.temp.cleanup()

    def change(self,db,menu):
        db.execute('BEGIN IMMEDIATE')
        result=catalog_revision.replace_catalog(db,menu)
        db.commit()
        return result

    def test_semantic_classification_reversion_and_restart(self):
        with sqlite3.connect(self.path) as db:
            start=catalog_revision.current(db)
            changed=copy.deepcopy(self.menu);changed[0]['dishes'][0]['price_paise']=120
            first=self.change(db,changed);second=self.change(db,self.menu)
            evidence=catalog_revision.changes_between(db,start,second['binding'])
            self.assertEqual([x['revision'] for x in evidence],[1,2])
            self.assertIn(('dish','d','field:dish:price_paise'),evidence[0]['details'])
            self.assertEqual(evidence[0]['details'],evidence[1]['details'])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(catalog_revision.current(db),second['binding'])
            self.assertEqual(len(catalog_revision.changes_between(db,start,second['binding'])),2)

    def test_serialization_only_and_add_remove(self):
        with sqlite3.connect(self.path) as db:
            before=catalog_revision.current(db)
            outcome=self.change(db,self.menu)
            self.assertEqual(outcome['completeness'],'complete')
            self.assertEqual(outcome['details'],[])
            changed=copy.deepcopy(self.menu);changed[0]['dishes']=[{'id':'new','available':False}]
            outcome=self.change(db,changed)
            self.assertIn(('dish','d','removed'),outcome['details'])
            self.assertIn(('dish','new','added'),outcome['details'])
            self.assertIsNotNone(catalog_revision.changes_between(db,before,outcome['binding']))

    def test_uncontrolled_mutation_and_missing_details_fail_closed(self):
        with sqlite3.connect(self.path) as db:
            before=catalog_revision.current(db)
            db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(self.menu,indent=2),));db.commit()
            self.assertIsNone(catalog_revision.changes_between(db,before,catalog_revision.current(db)))
            before=catalog_revision.current(db)
            changed=copy.deepcopy(self.menu);changed[0]['open']=False
            after=self.change(db,changed)['binding']
            db.execute('DELETE FROM catalog_change_detail WHERE generation=? AND revision=?',(after['generation'],after['revision']));db.commit()
            self.assertIsNone(catalog_revision.changes_between(db,before,after))

    def test_evidence_failure_rolls_back_catalog_and_revision(self):
        with sqlite3.connect(self.path) as db:
            before=catalog_revision.current(db)
            db.execute("CREATE TRIGGER fail_detail BEFORE INSERT ON catalog_change_detail BEGIN SELECT RAISE(ABORT,'injected'); END")
            db.commit();db.execute('BEGIN IMMEDIATE')
            changed=copy.deepcopy(self.menu);changed[0]['open']=False
            with self.assertRaises(sqlite3.IntegrityError): catalog_revision.replace_catalog(db,changed)
            # A caller that catches the error must not accidentally commit a
            # catalog change without its detailed evidence.
            db.commit()
            self.assertEqual(catalog_revision.current(db),before)
            self.assertEqual(json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]),self.menu)

    def test_multiple_transactions_and_concurrency(self):
        with sqlite3.connect(self.path) as db: before=catalog_revision.current(db)
        workers=[multiprocessing.Process(target=update,args=(self.path,n)) for n in range(101,105)]
        for p in workers:p.start()
        for p in workers:p.join(15);self.assertEqual(p.exitcode,0)
        with sqlite3.connect(self.path) as db:
            after=catalog_revision.current(db)
            self.assertEqual(after['revision'],before['revision']+4)
            self.assertEqual(len(catalog_revision.changes_between(db,before,after)),4)

    def test_ambiguous_catalog_and_generation_replacement_fallback(self):
        with sqlite3.connect(self.path) as db:
            before=catalog_revision.current(db)
            changed=copy.deepcopy(self.menu);changed[0]['dishes'].append(copy.deepcopy(changed[0]['dishes'][0]))
            after=self.change(db,changed)
            self.assertEqual(after['completeness'],'incomplete')
            self.assertIsNone(catalog_revision.changes_between(db,before,after['binding']))
            db.execute('DELETE FROM development_catalog')
            db.execute('INSERT INTO development_catalog VALUES(1,?,?)',(json.dumps(self.menu),'fixture'));db.commit()
            self.assertIsNone(catalog_revision.changes_between(db,before,catalog_revision.current(db)))
