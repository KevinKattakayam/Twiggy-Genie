"""Emit a deterministic SHA-256 manifest of bounded release-candidate sources.

Includes executable source, tests, migrations, synthetic fixtures, templates,
frontend and project documentation. Excludes private inputs, databases, real
credentials, local environments, logs, research originals and evidence.
"""
import hashlib
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
ROOT_FILES=('.gitignore','.env.example','ARCHITECTURE.md','README.md','RESEARCH_DECISIONS.md',
            'app.js','index.html','styles.css','requirements.txt','requirements.lock')
SCOPES={'backend':{'.py','.sql'},'frontend':{'.js','.html','.css','.webp'},
        'tools':{'.py','.mjs','.cjs','.sh'},'evals':{'.py','.md'},
        'docs':{'.md','.txt'},'deploy':{'.example'}}
EXCLUDED_DOCS={'docs/ORGANIZER_DATA.md','docs/RELEASE_CANDIDATE_2026-12-22.md'}
FIXTURES=('data/fixtures/restaurants.json','data/fixtures/independent_catalog/README.md',
          'data/fixtures/independent_catalog/restaurants.json','data/fixtures/independent_catalog/dishes.json',
          'data/fixtures/independent_catalog/mapping.json')
SCREENSHOTS=('docs/screenshots/desktop-home.png','docs/screenshots/mobile-home.png')


def paths():
    selected={Path(name) for name in ROOT_FILES+FIXTURES+SCREENSHOTS}
    for root,suffixes in SCOPES.items():
        for path in (ROOT/root).rglob('*'):
            rel=path.relative_to(ROOT)
            if any(part.startswith('.') or part=='__pycache__' for part in rel.parts): continue
            if rel.as_posix() in EXCLUDED_DOCS or path.suffix not in suffixes: continue
            if path.is_file(): selected.add(rel)
    for rel in sorted(selected):
        path=ROOT/rel
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
            raise RuntimeError('Required source missing or symlinked: '+rel.as_posix())
        if any((ROOT/Path(*rel.parts[:i])).is_symlink() for i in range(1,len(rel.parts))):
            raise RuntimeError('Source directory is symlinked: '+rel.as_posix())
        yield rel


def manifest():
    return ''.join(hashlib.sha256((ROOT/rel).read_bytes()).hexdigest()+'  '+rel.as_posix()+'\n' for rel in paths())


def main():
    print(manifest(),end='')


if __name__=='__main__': main()
