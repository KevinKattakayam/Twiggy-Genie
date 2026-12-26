"""Apply the same SQLite schema and seeding as application startup."""
from backend.app import setup


if __name__ == '__main__':
    setup()
    print('SQLite schema available.')
