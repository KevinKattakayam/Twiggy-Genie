"""Make a new private checkpoint of the current candidate source manifest."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil

from tools import source_manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination',type=Path,required=True,help='New private directory outside project')
    args=parser.parse_args()
    dest=args.destination.absolute()
    if dest.resolve().is_relative_to(source_manifest.ROOT): parser.error('Destination must be outside the project.')
    initial=source_manifest.manifest()
    rows=initial.splitlines()
    os.umask(0o077); dest.mkdir(mode=0o700)
    for row in rows:
        expected, name=row.split('  ',1)
        rel=Path(name); target=dest/rel
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source_manifest.ROOT/rel,target); target.chmod(0o600)
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
            raise RuntimeError('Source changed during checkpoint; discard the incomplete destination.')
    if source_manifest.manifest() != initial:
        raise RuntimeError('Source changed during checkpoint; discard the incomplete destination.')
    manifest_path=dest/'source-manifest.sha256'
    manifest_path.write_text(initial,encoding='utf-8'); manifest_path.chmod(0o600)
    print('Checkpoint:',dest)
    print('Files:',len(rows))
    print('Manifest SHA-256:',hashlib.sha256(initial.encode()).hexdigest())


if __name__=='__main__': main()
