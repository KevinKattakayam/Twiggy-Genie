"""Actual application initialization must not silently fall back to SQLite."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from backend.dev_api import connect, initialize
from backend.storage_config import StorageConfigurationError
from backend import recovery_admission


class StorageConfigTest(unittest.TestCase):
    def test_explicit_and_default_sqlite_remain_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            for setting in (None,'sqlite'):
                path=Path(directory)/f'{setting}.sqlite'
                env={} if setting is None else {'TWIGGY_STORAGE_BACKEND':setting}
                with patch.dict(os.environ,env,clear=True):initialize(path)
                with patch.dict(os.environ,env,clear=True):
                    db=connect(path,mode='ro')
                    try:self.assertIsNotNone(db.execute("SELECT name FROM sqlite_master WHERE name='users'").fetchone())
                    finally:db.close()

    def test_unsupported_backend_cannot_create_or_access_sqlite(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'must-not-exist.sqlite'
            with patch.dict(os.environ,{'TWIGGY_STORAGE_BACKEND':'postgresql'},clear=True):
                with self.assertRaises(StorageConfigurationError):initialize(path)
                with self.assertRaises(StorageConfigurationError):recovery_admission.connect(path)
            self.assertFalse(path.exists())
            env={**os.environ,'TWIGGY_STORAGE_BACKEND':'postgresql','TWIGGY_DEV_DB':str(path),'PYTHONDONTWRITEBYTECODE':'1'}
            result=subprocess.run([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port','0'],
                                  env=env,capture_output=True,text=True,timeout=20)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('currently supports SQLite only',result.stderr)
            self.assertFalse(path.exists())

    def test_mistaken_secret_in_backend_is_not_repeated(self):
        with patch.dict(os.environ,{'TWIGGY_STORAGE_BACKEND':'postgresql://synthetic-private-password'},clear=True):
            with self.assertRaises(StorageConfigurationError) as error:connect('/tmp/unused')
        self.assertNotIn('synthetic-private-password',str(error.exception))
