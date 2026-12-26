"""Allowlist and symlink checks for the operator test snapshot."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import prepare_isolated_test_source as snapshot


class TestSnapshot(unittest.TestCase):
    def test_copies_only_allowlisted_files_and_synthetic_fixtures(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); root=base/'project'; root.mkdir()
            for name in snapshot.CODE_ROOTS: (root/name).mkdir()
            for name in snapshot.FIXTURES+('requirements.txt','requirements.lock','backend/app.py'):
                path=root/name; path.parent.mkdir(parents=True,exist_ok=True); path.write_text('fixture')
            (root/'.env').write_text('do-not-copy')
            (root/'backend'/'private.sqlite3').write_text('do-not-copy')
            (root/'backend'/'.hidden.py').write_text('do-not-copy')
            dest=base/'safe'
            with patch.object(snapshot,'ROOT',root),patch('sys.argv',['snapshot','--output',str(dest)]),contextlib.redirect_stdout(io.StringIO()):
                snapshot.main()
            self.assertTrue((dest/'backend/app.py').is_file())
            self.assertFalse((dest/'.env').exists())
            self.assertFalse((dest/'backend/private.sqlite3').exists())
            self.assertFalse((dest/'backend/.hidden.py').exists())
            self.assertTrue((dest/'test-source.sha256').is_file())
            self.assertEqual(dest.stat().st_mode & 0o077,0)
