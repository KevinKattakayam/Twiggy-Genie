"""Stage a manifest-bound release and an integrity-checked SQLite backup."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

from tools.sqlite_backup import backup


def stage(source, destination, database, backup_path, expected):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    database = Path(database).resolve(strict=True)
    backup_path = Path(backup_path).absolute()
    manifest = source / 'source-manifest.sha256'
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('Source manifest digest does not match')
    if destination.exists() or destination.is_symlink() or backup_path.exists() or backup_path.is_symlink():
        raise ValueError('Release and backup destinations must be new')
    if destination.is_relative_to(source) or backup_path.is_relative_to(source):
        raise ValueError('Release and backup must be outside the source tree')
    if backup_path.is_relative_to(destination) or database.is_relative_to(destination):
        raise ValueError('Database and backup cannot be inside the release')
    entries = []
    for line in raw.decode('utf-8').splitlines():
        digest, separator, name = line.partition('  ')
        relative = Path(name)
        if (not separator or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest)
                or relative.is_absolute() or '..' in relative.parts or not name or name in entries):
            raise ValueError('Invalid manifest entry')
        file = source / relative
        if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(source):
            raise ValueError('Invalid source file')
        if hashlib.sha256(file.read_bytes()).hexdigest() != digest:
            raise ValueError('Source file does not match manifest')
        entries.append(name)
    destination.mkdir(mode=0o700)
    try:
        for name in entries:
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, target)
        (destination / 'source-manifest.sha256').write_bytes(raw)
        generated = subprocess.run([sys.executable, '-m', 'tools.source_manifest'], cwd=destination,
                                   env={**os.environ, 'PYTHONDONTWRITEBYTECODE':'1', 'PYTHONPATH':str(destination)},
                                   check=True, stdout=subprocess.PIPE).stdout
        if generated != raw:
            raise ValueError('Staged source manifest is incomplete')
        backup(database, backup_path)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return destination, backup_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--destination', required=True)
    parser.add_argument('--database', required=True)
    parser.add_argument('--backup', required=True)
    parser.add_argument('--manifest-sha256', required=True)
    args = parser.parse_args()
    stage(args.source, args.destination, args.database, args.backup, args.manifest_sha256)
    print('Release staged and database backup integrity checked.')


if __name__ == '__main__':
    main()
