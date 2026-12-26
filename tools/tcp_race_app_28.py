"""Isolated acceptance-only app; test gate never loaded by production entrypoint."""
import os
from pathlib import Path
import time
from backend import meal_intent
from backend.app import app

_gate=Path(os.environ['TWIGGY_TEST_RACE_DIR'])
_original_batch=meal_intent.batch

def gated_batch(db_path,uid,request,*,apply=False,counterfactual=None):
    if apply and (_gate/'armed').is_file():
        (_gate/('arrived-'+str(os.getpid()))).write_text('ready',encoding='ascii')
        deadline=time.monotonic()+10
        while len(list(_gate.glob('arrived-*')))<2:
            if time.monotonic()>=deadline:raise RuntimeError('Test transaction gate timed out')
            time.sleep(.01)
    return _original_batch(db_path,uid,request,apply=apply,counterfactual=counterfactual)

meal_intent.batch=gated_batch
