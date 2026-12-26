"""Acceptance-only MCP response-loss hook; never used by production entrypoint."""
import os
from pathlib import Path
from backend import genie
from backend.app import app

_marker=Path(os.environ['TWIGGY_TEST_CART_LOSS_MARKER'])
_phase=os.environ['TWIGGY_TEST_CART_LOSS_PHASE']
_original=genie.call

async def injected(session,name,args):
    if name=='add_to_cart' and _marker.is_file() and _phase=='BEFORE':
        _marker.unlink();raise RuntimeError('synthetic pre-dispatch failure')
    result=await _original(session,name,args)
    if name=='add_to_cart' and _marker.is_file() and _phase=='AFTER' and result.get('status')=='OK':
        _marker.unlink();raise RuntimeError('synthetic post-commit response loss')
    return result

genie.call=injected
