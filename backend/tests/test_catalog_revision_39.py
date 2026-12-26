import multiprocessing
import os
import sqlite3
import tempfile
import unittest

from backend import catalog_revision


def update_worker(path, value):
    with sqlite3.connect(path, timeout=10) as db:
        db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (value,))


class CatalogRevisionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, 'catalog.sqlite')
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE development_catalog(id INTEGER PRIMARY KEY, restaurants TEXT NOT NULL, source TEXT NOT NULL)')
            db.execute("INSERT INTO development_catalog VALUES(1,'original','fixture')")
            catalog_revision.setup(db)

    def tearDown(self):
        self.temp.cleanup()

    def test_change_revert_noop_restart_and_replacement(self):
        with sqlite3.connect(self.path) as db:
            initial = catalog_revision.current(db)
            db.execute("UPDATE development_catalog SET restaurants='original'")
            self.assertEqual(initial, catalog_revision.current(db))
            db.execute("UPDATE development_catalog SET restaurants='changed'")
            db.execute("UPDATE development_catalog SET restaurants='original'")
            self.assertEqual(catalog_revision.current(db)['revision'], 2)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(catalog_revision.current(db)['revision'], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM catalog_revision_history').fetchone()[0], 3)
            db.execute('DELETE FROM development_catalog')
            db.execute("INSERT INTO development_catalog VALUES(1,'original','fixture')")
            current = catalog_revision.current(db)
            self.assertNotEqual(initial['generation'], current['generation'])
            self.assertEqual(current['revision'], 0)

    def test_failures_rollback_fact_and_revision(self):
        with sqlite3.connect(self.path) as db:
            before = catalog_revision.current(db)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('UPDATE development_catalog SET restaurants=NULL')
            self.assertEqual(before, catalog_revision.current(db))
            db.execute("CREATE TRIGGER fail_history BEFORE INSERT ON catalog_revision_history BEGIN SELECT RAISE(ABORT,'failure'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE development_catalog SET restaurants='changed'")
            self.assertEqual(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0], 'original')
            self.assertEqual(before, catalog_revision.current(db))

    def test_missing_history_is_not_recreated_as_complete(self):
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE development_catalog SET restaurants='changed'")
            db.execute('DELETE FROM catalog_revision_history WHERE revision=1')
            self.assertIsNone(catalog_revision.current(db))
            catalog_revision.setup(db)
            self.assertIsNone(catalog_revision.current(db))

    def test_separate_process_concurrent_updates(self):
        workers = [multiprocessing.Process(target=update_worker, args=(self.path, str(i))) for i in range(6)]
        for worker in workers: worker.start()
        for worker in workers:
            worker.join(15)
            self.assertEqual(worker.exitcode, 0)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(catalog_revision.current(db)['revision'], 6)
            rows = db.execute('SELECT revision,previous_revision FROM catalog_revision_history ORDER BY revision').fetchall()
            self.assertEqual(rows, [(0, None)] + [(i, i-1) for i in range(1, 7)])


if __name__ == '__main__':
    unittest.main()
