"""Apply the configured storage schema and seeding as application startup."""
from backend.app import postgres_enabled, setup


if __name__ == '__main__':
    setup()
    print(f"{'PostgreSQL' if postgres_enabled() else 'SQLite'} schema available.")
