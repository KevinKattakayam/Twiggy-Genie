"""Create a verified SQLite backup without overwriting an existing file."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from backend.dev_api import connect


def backup(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    if not source.is_file():
        raise ValueError('Source must be an existing file')
    # Exclusive creation prevents replacing an existing backup or following a symlink.
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(connect(source, mode='ro')) as src:
            with closing(sqlite3.connect(destination.as_uri() + '?mode=rw', uri=True)) as dst:
                src.backup(dst)
                result = dst.execute('PRAGMA integrity_check').fetchone()
                if result != ('ok',):
                    raise ValueError('Backup integrity check failed')
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source')
    parser.add_argument('destination')
    args = parser.parse_args()
    try:
        backup(args.source, args.destination)
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        parser.exit(1, 'Backup failed. Check source, destination, and filesystem permissions.\n')
    print('Backup created and integrity checked.')


if __name__ == '__main__':
    main()
