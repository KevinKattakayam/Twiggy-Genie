"""Copy selected synthetic release evidence to a private, new directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat


SOURCES = {
    'connected': ['result.json', 'import-audit.json'],
    'repair': ['summary.json', 'events.jsonl', 'source-diagnostics.jsonl', 'import-audit.json'],
    'hybrid_full': ['summary.json', 'events.jsonl', 'source-diagnostics.jsonl', 'import-audit.json'],
    'prior_browser': ['browser-results.json'] + [
        f'{view}-{stage}.png' for view in ('desktop', 'mobile') for stage in
        ('entry', 'intent-review', 'allocation-review', 'repair-review', 'checkout-review', 'order')],
}
CLASSIFICATIONS = {
    'connected': 'mocked Groq; authenticated HTTP and MCP',
    'repair': 'deterministic workflow; no provider inference',
    'hybrid_full': 'live Groq intent; deterministic allocation and repair',
    'prior_browser': 'historical mocked-provider browser; not current-revision acceptance',
}

FINAL_SOURCES = {
    'ordinary_synthetic': ['results.json'],
    'organizer_intent3': ['result.json','provider.jsonl','evaluation.jsonl'],
    'organizer_previous_pilot': ['result.json'],
}
FINAL_CLASSIFICATIONS = {
    'ordinary_synthetic': 'independent synthetic live observations; question relevance requires review',
    'organizer_intent3': 'private organizer local judge; deterministic guard, no provider completion recorded',
    'organizer_previous_pilot': 'private historical five-case organizer local judge, including failure and indeterminate outcomes',
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path, help='New directory under an existing private directory outside the project')
    parser.add_argument('--final-organizer', action='store_true', help='Copy only the five explicitly allowlisted final ordinary and organizer evidence files')
    parser.add_argument('--source', action='append', default=[], metavar='LABEL=DIR',
                        help='Explicit owner-selected evidence directory for an allowlisted label; repeat for every label')
    args = parser.parse_args()
    sources = FINAL_SOURCES if args.final_organizer else SOURCES
    directories = {}
    for value in args.source:
        label, separator, directory = value.partition('=')
        if not separator or label not in sources or label in directories or not directory:
            parser.error('Each --source must use a unique supported LABEL=DIR.')
        directories[label] = Path(directory)
    if set(directories) != set(sources):
        parser.error('Provide one --source LABEL=DIR for each selected evidence label: ' + ', '.join(sorted(sources)))
    dest = args.destination.absolute()
    project = Path(__file__).resolve().parents[1]
    parent = dest.parent.resolve(strict=True)
    if parent == project or project in parent.parents or dest.is_symlink():
        raise SystemExit('Destination must be outside the project and not a symlink.')
    info = parent.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise SystemExit('Destination parent must be owner-only and owned by the current user.')
    dest.mkdir(mode=0o700)  # Exclusive: never overwrite a prior backup.
    if stat.S_IMODE(dest.stat().st_mode) & 0o077:
        dest.rmdir()
        raise SystemExit('Filesystem cannot enforce private directory permissions.')
    classifications = FINAL_CLASSIFICATIONS if args.final_organizer else CLASSIFICATIONS
    manifest = {'classification': classifications, 'sha256': {},
                'scope': 'Allowlisted private results only; no database, archive, server log or credentials.'}
    for label, names in sources.items():
        target = dest / label
        target.mkdir(mode=0o700)
        for name in names:
            source = directories[label] / name
            if source.is_symlink() or not source.is_file():
                raise SystemExit(f'Missing or unsafe source: {source}; partial backup left at {dest}')
            data = source.read_bytes()
            path = target / name
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as out:
                out.write(data)
            if stat.S_IMODE(path.stat().st_mode) & 0o077:
                raise SystemExit(f'Cannot enforce private file permissions: {path}')
            digest = hashlib.sha256(data).hexdigest()
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise SystemExit(f'Copy verification failed: {path}')
            manifest['sha256'][str(path.relative_to(dest))] = digest
    fd = os.open(dest / 'manifest.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as out:
        json.dump(manifest, out, indent=2)
        out.write('\n')
    print(f'Private evidence backup: {dest}; verified files: {len(manifest["sha256"])}')


if __name__ == '__main__':
    main()
