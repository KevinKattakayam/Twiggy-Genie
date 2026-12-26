"""Keep SQLite connections isolated from the PostgreSQL application slice.

The PostgreSQL slice selects its own coherent transaction domain; unsupported
paths must never silently open SQLite while PostgreSQL is selected.
"""
import os


class StorageConfigurationError(RuntimeError):
    pass


def require_sqlite():
    backend=os.environ.get('TWIGGY_STORAGE_BACKEND','sqlite').strip().lower()
    if backend!='sqlite':
        # Do not include configuration values: a mistaken URL can contain a secret.
        raise StorageConfigurationError('The SQLite connector is unavailable for the selected storage backend.')
    return 'sqlite'
