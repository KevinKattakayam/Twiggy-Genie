"""Fail-closed preflight unit checks; real network namespace requires operator execution."""
import errno
import unittest
from unittest.mock import patch

from tools import loopback_namespace_probe as probe


class IsolationProbeTest(unittest.TestCase):
    def test_rejects_namespace_with_external_interface_before_opening_socket(self):
        with patch.object(probe.socket,'if_nameindex',return_value=[(1,'lo'),(2,'eth0')]), \
             patch.object(probe.socket,'socket') as sock:
            with self.assertRaisesRegex(SystemExit,'interfaces besides loopback'):
                probe.main()
            sock.assert_not_called()

    def test_rejects_inconclusive_external_connect_result(self):
        class FakeSocket:
            def settimeout(self, value): pass
            def connect_ex(self, address): return errno.ECONNREFUSED
            def close(self): pass
        with patch.object(probe.socket,'if_nameindex',return_value=[(1,'lo')]), \
             patch.object(probe.socket,'socket',side_effect=lambda *args: FakeSocket()):
            with self.assertRaisesRegex(SystemExit,'not conclusively blocked'):
                probe.main()
