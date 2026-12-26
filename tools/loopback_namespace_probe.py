"""Fail-closed network-namespace preflight for an operator-side regression.

Run only inside the isolated network namespace created by the companion shell
script. No provider endpoints are contacted. A successful probe by itself is
not proof that a surrounding shell created the intended namespace.
"""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import errno
import socket
import threading
from urllib.request import ProxyHandler, build_opener


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'local-only')

    def log_message(self, *args):
        pass


def main():
    names = {name for _, name in socket.if_nameindex()}
    if names != {'lo'}:
        raise SystemExit('Isolation check failed: network namespace has interfaces besides loopback')
    # These documentation-only addresses have no route in a loopback-only
    # namespace. Require an immediate routing error, not a timeout/refusal.
    for family, address in [(socket.AF_INET, ('192.0.2.1', 443)),
                            (socket.AF_INET6, ('2001:db8::1', 443))]:
        try:
            with closing(socket.socket(family, socket.SOCK_STREAM)) as sock:
                sock.settimeout(1)
                outcome = sock.connect_ex(address)
        except OSError as exc:
            outcome = exc.errno
        if outcome not in {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EAFNOSUPPORT}:
            raise SystemExit('Isolation check failed: external routing was not conclusively blocked')
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with build_opener(ProxyHandler({})).open('http://127.0.0.1:%d/' % server.server_port, timeout=3) as response:
                if response.read() != b'local-only':
                    raise SystemExit('Loopback HTTP preflight failed')
        finally:
            server.shutdown()
            worker.join(timeout=3)
    print('Network namespace preflight: loopback HTTP available; external routes unavailable.')


if __name__ == '__main__':
    main()
