"""The unsupported PostgreSQL application path must never open SQLite."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from backend.recovery_admission import connect
from backend.storage_config import StorageConfigurationError


class StorageBackendIsolation(unittest.TestCase):
    def test_explicit_postgres_does_not_create_sqlite_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'application.sqlite3'
            with patch.dict(os.environ, {'TWIGGY_STORAGE_BACKEND': 'postgresql'}, clear=False):
                with self.assertRaises(StorageConfigurationError):
                    connect(str(database))
            self.assertFalse(database.exists())

    def test_unknown_backend_does_not_modify_existing_sqlite_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'application.sqlite3'
            with sqlite3.connect(database) as db:
                db.execute('CREATE TABLE marker(value TEXT)')
                db.execute('INSERT INTO marker VALUES (?)', ('existing',))
            original = database.read_bytes()
            with patch.dict(os.environ, {'TWIGGY_STORAGE_BACKEND': 'unknown'}, clear=False):
                with self.assertRaises(StorageConfigurationError):
                    connect(str(database))
            self.assertEqual(original, database.read_bytes())

    def test_sqlite_remains_available_when_explicitly_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'application.sqlite3'
            with patch.dict(os.environ, {'TWIGGY_STORAGE_BACKEND': 'sqlite'}, clear=False):
                with connect(str(database)) as db:
                    db.execute('CREATE TABLE marker(value TEXT)')
                db.close()
            with sqlite3.connect(database) as db:
                self.assertIsNotNone(db.execute("SELECT name FROM sqlite_master WHERE name='marker'").fetchone())


if __name__ == '__main__':
    unittest.main()
