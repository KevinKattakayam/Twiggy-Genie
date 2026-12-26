"""Synthetic test-only barrier after group order commit and before response."""
import os
from pathlib import Path
import time
from backend import group_checkout
from backend.app import app

_gate=Path(os.environ['TWIGGY_TEST_GROUP_CHECKOUT_BARRIER'])
_approve=group_checkout.approve

def _gated(*args,**kwargs):
    result=_approve(*args,**kwargs)
    if result.get('status')=='COMMITTED' and (_gate/'armed').is_file():
        with (_gate/'committed').open('w',encoding='ascii') as handle:
            handle.write('committed');handle.flush();os.fsync(handle.fileno())
        while not (_gate/'release').is_file():time.sleep(.02)
    return result
group_checkout.approve=_gated
