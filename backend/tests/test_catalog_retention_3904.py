import copy
import json
import multiprocessing
import tempfile
from pathlib import Path
import sqlite3
import unittest
from backend import catalog_revision as revisions


def compact_worker(path):
    with sqlite3.connect(path,timeout=10) as db:
        db.execute('BEGIN IMMEDIATE');revisions.compact_change_details(db,2)


def mutate_worker(path):
    with sqlite3.connect(path,timeout=10) as db:
        db.execute('BEGIN IMMEDIATE');menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
        menu[0]['dishes'][0]['price_paise']=102;revisions.replace_catalog(db,menu)


class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'db'
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE development_catalog(id INTEGER PRIMARY KEY,restaurants TEXT NOT NULL,source TEXT NOT NULL)')
            db.execute('INSERT INTO development_catalog VALUES(1,?,?)',(json.dumps([{'id':'r','open':True,'dishes':[{'id':'d','price_paise':100}]}]),'synthetic'))
            revisions.setup(db)
    def tearDown(self):self.tmp.cleanup()
    def test_concurrent_processes_serialize_mutation_and_compaction(self):
        with sqlite3.connect(self.path) as db:
            start=revisions.current(db);menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            menu[0]['dishes'][0]['price_paise']=101
            db.execute('BEGIN IMMEDIATE');first=revisions.replace_catalog(db,menu);db.commit()
        workers=[multiprocessing.Process(target=compact_worker,args=(self.path,)),multiprocessing.Process(target=mutate_worker,args=(self.path,))]
        for worker in workers:worker.start()
        for worker in workers:worker.join(15);self.assertEqual(worker.exitcode,0)
        with sqlite3.connect(self.path) as db:
            end=revisions.current(db)
            self.assertEqual(end['revision'],2)
            self.assertIsNone(revisions.changes_between(db,start,end))
            self.assertEqual(len(revisions.changes_between(db,first['binding'],end)),1)

    def test_configured_bound_with_concurrent_mutation_and_compaction(self):
        with sqlite3.connect(self.path) as db:
            menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            db.execute('BEGIN IMMEDIATE');revisions.configure_history_retention(db,2);db.commit()
            menu[0]['dishes'][0]['price_paise']=101
            db.execute('BEGIN IMMEDIATE');revisions.replace_catalog(db,menu);db.commit()
        workers=[multiprocessing.Process(target=compact_worker,args=(self.path,)),multiprocessing.Process(target=mutate_worker,args=(self.path,))]
        for worker in workers:worker.start()
        for worker in workers:worker.join(15);self.assertEqual(worker.exitcode,0)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(revisions.current(db)['revision'],2)
            self.assertLessEqual(db.execute('SELECT count(*) FROM catalog_revision_history').fetchone()[0],2)

    def test_configured_total_history_bound_and_generation_replacement(self):
        with sqlite3.connect(self.path) as db:
            start=revisions.current(db)
            menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            db.execute('BEGIN IMMEDIATE');revisions.configure_history_retention(db,3);db.commit()
            for price in range(101,108):
                menu[0]['dishes'][0]['price_paise']=price
                db.execute('BEGIN IMMEDIATE');revisions.replace_catalog(db,menu);db.commit()
                self.assertLessEqual(db.execute('SELECT count(*) FROM catalog_revision_history').fetchone()[0],3)
            current=revisions.current(db);self.assertEqual(current['revision'],7)
            self.assertIsNone(revisions.changes_between(db,start,current))
            self.assertEqual(len(revisions.changes_between(db,{'generation':current['generation'],'revision':4},current)),3)
            db.execute('DELETE FROM development_catalog')
            db.execute('INSERT INTO development_catalog VALUES(1,?,?)',(json.dumps(menu),'synthetic'));db.commit()
            replacement=revisions.current(db)
            self.assertNotEqual(replacement['generation'],current['generation'])
            self.assertEqual(db.execute('SELECT count(DISTINCT generation) FROM catalog_revision_history').fetchone()[0],1)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(revisions.current(db),replacement)
            self.assertIsNone(revisions.changes_between(db,current,replacement))

    def test_full_history_compaction_keeps_monotonic_identity_and_fallback(self):
        with sqlite3.connect(self.path) as db:
            first=revisions.current(db);menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            for price in (101,102,100):
                menu[0]['dishes'][0]['price_paise']=price
                db.execute('BEGIN IMMEDIATE');revisions.replace_catalog(db,menu);db.commit()
            current=revisions.current(db)
            db.execute('BEGIN IMMEDIATE');out=revisions.compact_revision_history(db,2);db.commit()
            self.assertEqual((out['earliest_revision'],out['latest_revision']),(2,3))
            self.assertEqual(revisions.current(db),current)
            self.assertIsNone(revisions.changes_between(db,first,current))
            self.assertEqual(len(revisions.changes_between(db,{'generation':current['generation'],'revision':1},current)),2)
            self.assertEqual(db.execute('SELECT count(*) FROM catalog_revision_history').fetchone()[0],2)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(revisions.current(db),current)
            menu[0]['dishes'][0]['price_paise']=103
            db.execute('BEGIN IMMEDIATE');next_binding=revisions.replace_catalog(db,menu)['binding'];db.commit()
            self.assertEqual(next_binding['revision'],4)
            db.execute('DELETE FROM development_catalog');db.execute('INSERT INTO development_catalog VALUES(1,?,?)',(json.dumps(menu),'synthetic'));db.commit()
            new=revisions.current(db);self.assertNotEqual(new['generation'],current['generation'])
            db.execute('BEGIN IMMEDIATE');revisions.compact_revision_history(db,0,discard_previous_generations=True);db.commit()
            self.assertEqual(db.execute('SELECT count(DISTINCT generation) FROM catalog_revision_history').fetchone()[0],1)
            self.assertIsNone(revisions.changes_between(db,current,new))

    def test_compaction_boundaries_restart_and_reversion(self):
        with sqlite3.connect(self.path) as db:
            start=revisions.current(db);menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]);original=copy.deepcopy(menu)
            for value in (101,102,100):
                menu[0]['dishes'][0]['price_paise']=value;db.execute('BEGIN IMMEDIATE');revisions.replace_catalog(db,menu);db.commit()
            self.assertEqual(menu,original);end=revisions.current(db)
            self.assertEqual(len(revisions.changes_between(db,start,end)),3)
            db.execute('BEGIN IMMEDIATE');out=revisions.compact_change_details(db,2);db.commit()
            self.assertEqual(out['earliest_revision'],2)
            self.assertIsNone(revisions.changes_between(db,start,end))
            self.assertEqual(len(revisions.changes_between(db,{'generation':end['generation'],'revision':1},end)),2)
            self.assertEqual(db.execute('SELECT count(*) FROM catalog_revision_history').fetchone()[0],4)
            db.execute('BEGIN IMMEDIATE')
            with self.assertRaises(ValueError):revisions.compact_change_details(db,1)
            db.commit()
        with sqlite3.connect(self.path) as db:
            self.assertEqual(revisions.current(db),end)
            self.assertIsNone(revisions.changes_between(db,start,end))
            db.execute('DELETE FROM development_catalog');db.execute('INSERT INTO development_catalog VALUES(1,?,?)',(json.dumps(original),'synthetic'));db.commit()
            self.assertIsNone(revisions.changes_between(db,end,revisions.current(db)))
