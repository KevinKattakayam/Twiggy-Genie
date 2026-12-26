"""Acceptance-only post-commit response-loss injector; never a production entrypoint."""
import os
from pathlib import Path
from backend import genie
from backend.app import app

_marker=Path(os.environ['TWIGGY_TEST_LOSS_MARKER'])
_original_call=genie.call

async def injected_call(session,name,args):
    result=await _original_call(session,name,args)
    if name=='place_order' and result.get('status')=='OK' and _marker.is_file():
        _marker.unlink()
        raise RuntimeError('synthetic response loss after confirmed MCP placement')
    return result

genie.call=injected_call
