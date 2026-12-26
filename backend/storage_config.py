"""Explicit application storage selection; PostgreSQL is not yet supported.

The current application transaction spans identity, catalog and commerce in
one SQLite database. A split database would not preserve those guarantees.
"""
import os


class StorageConfigurationError(RuntimeError):
    pass


def require_sqlite():
    backend=os.environ.get('TWIGGY_STORAGE_BACKEND','sqlite').strip().lower()
    if backend!='sqlite':
        # Do not include configuration values: a mistaken URL can contain a secret.
        raise StorageConfigurationError('Unsupported storage backend. This application currently supports SQLite only.')
    return 'sqlite'
