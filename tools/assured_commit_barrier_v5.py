"""Test-only deterministic commit-before-response barrier; never imported by app."""
import os
from pathlib import Path
import time
from backend import commerce, proposals
from backend.app import app

_gate=Path(os.environ['TWIGGY_TEST_COMMIT_BARRIER'])
_place=commerce.place
_apply=proposals.apply


def _wait(kind):
    armed=_gate/'armed'
    if not armed.is_file() or armed.read_text(encoding='ascii') != kind:
        return
    marker=_gate/'committed'
    with marker.open('w',encoding='ascii') as handle:
        handle.write(kind);handle.flush();os.fsync(handle.fileno())
    while not (_gate/'release').is_file():time.sleep(.02)


def _gated_place(*args,**kwargs):
    result=_place(*args,**kwargs);_wait('order');return result


def _gated_apply(*args,**kwargs):
    result=_apply(*args,**kwargs);_wait('proposal');return result

commerce.place=_gated_place
proposals.apply=_gated_apply
