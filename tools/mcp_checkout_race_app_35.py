"""Acceptance-only MCP checkout overlap and response-loss hooks."""
import os
from pathlib import Path
import time
from backend import commerce
from backend.app import app

_gate=Path(os.environ['TWIGGY_TEST_CHECKOUT_GATE'])
_loss=Path(os.environ['TWIGGY_TEST_CHECKOUT_LOSS'])
_original=commerce.place

def place(*args,**kwargs):
    if (_gate/'armed').is_file():
        (_gate/('arrived-'+str(os.getpid()))).write_text('ready',encoding='ascii')
        deadline=time.monotonic()+10
        while len(list(_gate.glob('arrived-*')))<2:
            if time.monotonic()>=deadline:raise RuntimeError('Checkout gate timed out')
            time.sleep(.01)
    result=_original(*args,**kwargs)
    if _loss.is_file():
        _loss.unlink();raise RuntimeError('synthetic response loss after committed order')
    return result

commerce.place=place
