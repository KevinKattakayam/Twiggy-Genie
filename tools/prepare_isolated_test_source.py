"""Create a private allowlisted test snapshot without copying credentials or databases.

This is a test-source snapshot, not the comprehensive frozen acceptance
manifest. It deliberately omits user data, organizer datasets, and dotfiles.
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil

ROOT=Path(__file__).resolve().parents[1]
CODE_ROOTS=('backend','frontend','tools','evals')
CODE_SUFFIXES={'.py','.sql','.js','.mjs','.html','.css','.sh'}
FIXTURES=('data/fixtures/restaurants.json',
          'data/fixtures/independent_catalog/restaurants.json',
          'data/fixtures/independent_catalog/dishes.json',
          'data/fixtures/independent_catalog/mapping.json')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True,help='New private directory outside project')
    args=parser.parse_args()
    dest=args.output.absolute()
    if dest.resolve().is_relative_to(ROOT): parser.error('Output must be outside the project.')
    paths=[]
    for name in CODE_ROOTS:
        for path in (ROOT/name).rglob('*'):
            if path.is_file() and not path.is_symlink() and not any(p.startswith('.') or p=='__pycache__' for p in path.relative_to(ROOT).parts) and path.suffix in CODE_SUFFIXES:
                paths.append(path.relative_to(ROOT))
    paths.extend(Path(x) for x in FIXTURES)
    paths.extend(Path(x) for x in ('requirements.txt','requirements.lock'))
    for rel in paths:
        path=ROOT/rel
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
            raise RuntimeError('A required source file is unavailable or is a symlink.')
        if any((ROOT/Path(*rel.parts[:i])).is_symlink() for i in range(1,len(rel.parts))):
            raise RuntimeError('A source directory is a symlink.')
    os.umask(0o077); dest.mkdir(mode=0o700)
    manifest=[]
    for rel in sorted(set(paths)):
        target=dest/rel; target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/rel,target); target.chmod(0o600)
        digest=hashlib.sha256(target.read_bytes()).hexdigest()
        if digest != hashlib.sha256((ROOT/rel).read_bytes()).hexdigest():
            raise RuntimeError('Source changed while snapshotting; discard this snapshot.')
        manifest.append(f'{digest}  {rel.as_posix()}\n')
    (dest/'test-source.sha256').write_text(''.join(manifest))
    print(f'Private test-source snapshot: {dest}; files: {len(manifest)}')
    print('Test manifest SHA-256:',hashlib.sha256(''.join(manifest).encode()).hexdigest())


if __name__=='__main__': main()
