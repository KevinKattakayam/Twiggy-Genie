"""Bounded, non-mutating liveness/readiness probe for an authorized origin."""
import argparse
import asyncio
from urllib.parse import urlsplit

import httpx


def validate_origin(origin, allow_loopback_http=False):
    url = urlsplit(origin)
    if (not url.hostname or url.username or url.password or url.query or url.fragment
            or url.path not in ('', '/')):
        raise ValueError('Provide an origin without credentials or a path.')
    _ = url.port  # Validate numeric port without printing the supplied origin.
    if url.scheme != 'https' and not (allow_loopback_http and url.scheme == 'http'
                                      and url.hostname in {'127.0.0.1', 'localhost', '::1'}):
        raise ValueError('HTTPS is required except for explicitly enabled loopback.')
    return origin.rstrip('/')


async def check(origin, allow_loopback_http=False, *, transport=None):
    base = validate_origin(origin, allow_loopback_http)
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, transport=transport) as client:
        for path, expected in [('/health', 'ok'), ('/ready', 'ready')]:
            response = await client.get(base + path)
            if response.status_code != 200:
                return False
            try:
                body = response.json()
            except ValueError:
                return False
            if not isinstance(body, dict) or body.get('status') != expected:
                return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('origin', help='Authorized HTTPS origin')
    parser.add_argument('--allow-loopback-http', action='store_true')
    args = parser.parse_args()
    try:
        if asyncio.run(check(args.origin, args.allow_loopback_http)):
            print('PASS: liveness and readiness.')
            return
    except (ValueError, httpx.HTTPError, httpx.InvalidURL):
        pass
    parser.exit(1, 'FAIL: liveness or readiness unavailable.\n')


if __name__ == '__main__':
    main()
