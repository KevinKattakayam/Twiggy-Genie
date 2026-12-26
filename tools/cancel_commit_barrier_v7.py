"""Synthetic test-only post-commit/pre-response cancellation barrier."""
import os
from pathlib import Path
import time
from backend import order_cancel_journal
from backend.app import app

_gate=Path(os.environ['TWIGGY_TEST_CANCEL_BARRIER'])
_apply=order_cancel_journal.apply

def _gated(*args,**kwargs):
    result=_apply(*args,**kwargs)
    if (_gate/'armed').is_file():
        with (_gate/'committed').open('w',encoding='ascii') as handle:
            handle.write('committed');handle.flush();os.fsync(handle.fileno())
        while not (_gate/'release').is_file():time.sleep(.02)
    return result
order_cancel_journal.apply=_gated
