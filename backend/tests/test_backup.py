import sqlite3
import tempfile
from pathlib import Path
import unittest

from tools.sqlite_backup import backup


class BackupTest(unittest.TestCase):
    def test_backup_is_restorable_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.sqlite3'
            destination = Path(directory) / 'backup.sqlite3'
            with sqlite3.connect(source) as db:
                db.execute('CREATE TABLE test_records (value TEXT)')
                db.execute('INSERT INTO test_records VALUES (?)', ('sample',))
            backup(source, destination)
            with sqlite3.connect(destination) as db:
                self.assertEqual(db.execute('SELECT value FROM test_records').fetchone(), ('sample',))
            with self.assertRaises(FileExistsError):
                backup(source, destination)
            with sqlite3.connect(destination) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM test_records').fetchone()[0], 1)

    def test_bad_source_does_not_leave_partial_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'bad.sqlite3'
            destination = Path(directory) / 'backup.sqlite3'
            source.write_text('not a database')
            with self.assertRaises(sqlite3.DatabaseError):
                backup(source, destination)
            self.assertFalse(destination.exists())
