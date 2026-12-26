"""Synthetic test server barrier, disabled unless explicitly configured."""
import os
from pathlib import Path
import time
from backend import app as application, commerce

_original=commerce.update_cart
_original_user=application.user_for

def _before_user(ctx):
    folder=os.environ.get('TWIGGY_TEST_AUTH_PRE_USER_BARRIER')
    if folder and (Path(folder)/'armed').is_file():
        (Path(folder)/'arrived').touch()
        while not (Path(folder)/'continue').is_file():time.sleep(.01)
    return _original_user(ctx)

def _blocked(*args,**kwargs):
    folder=os.environ.get('TWIGGY_TEST_AUTH_BARRIER')
    if folder and (Path(folder)/'armed').is_file():
        (Path(folder)/'arrived').touch()
        while not (Path(folder)/'continue').is_file():time.sleep(.01)
    return _original(*args,**kwargs)

commerce.update_cart=_blocked
application.user_for=_before_user
app=application.app
