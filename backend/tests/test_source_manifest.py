"""The candidate inventory excludes private data and detects source changes."""
from pathlib import Path
import tempfile
import unittest
import io
import contextlib
from unittest.mock import patch
from tools import source_manifest
from tools import checkpoint_candidate


class SourceManifestTest(unittest.TestCase):
    def test_inventory_excludes_private_files_and_changes_when_source_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            for name in source_manifest.ROOT_FILES+source_manifest.FIXTURES:
                path=root/name; path.parent.mkdir(parents=True,exist_ok=True); path.write_text('synthetic')
            for directory in source_manifest.SCOPES: (root/directory).mkdir(exist_ok=True)
            (root/'backend'/'service.py').write_text('first')
            (root/'backend'/'private.sqlite3').write_text('not a source')
            (root/'private_inputs').mkdir(); (root/'private_inputs'/'secret.py').write_text('not a source')
            (root/'docs'/'ORGANIZER_DATA.md').write_text('excluded')
            with patch.object(source_manifest,'ROOT',root):
                before=source_manifest.manifest()
                self.assertIn('backend/service.py',before)
                self.assertNotIn('private.sqlite3',before)
                self.assertNotIn('private_inputs',before)
                self.assertNotIn('ORGANIZER_DATA.md',before)
                (root/'backend'/'service.py').write_text('second')
                self.assertNotEqual(before,source_manifest.manifest())

    def test_private_checkpoint_matches_manifest_and_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp); root=base/'project'; root.mkdir()
            for name in source_manifest.ROOT_FILES+source_manifest.FIXTURES:
                path=root/name; path.parent.mkdir(parents=True,exist_ok=True); path.write_text('synthetic')
            for directory in source_manifest.SCOPES: (root/directory).mkdir(exist_ok=True)
            (root/'backend'/'service.py').write_text('source')
            dest=base/'checkpoint'
            with patch.object(source_manifest,'ROOT',root),patch('sys.argv',['checkpoint','--destination',str(dest)]),contextlib.redirect_stdout(io.StringIO()):
                checkpoint_candidate.main()
                self.assertEqual((dest/'source-manifest.sha256').read_text(),source_manifest.manifest())
                self.assertEqual((dest/'backend'/'service.py').read_text(),'source')
                self.assertEqual(dest.stat().st_mode & 0o077,0)
                with self.assertRaises(FileExistsError): checkpoint_candidate.main()
