"""Acceptance-only worker which deliberately stalls after an outbox claim."""
import argparse
from pathlib import Path
import time
from backend import cart_outbox

p=argparse.ArgumentParser();p.add_argument('--database',required=True);p.add_argument('--marker',type=Path,required=True)
a=p.parse_args();claimed=cart_outbox.claim(a.database,lease_seconds=1)
if not claimed:raise SystemExit('No event available')
a.marker.write_text(claimed['event_id'],encoding='ascii')
time.sleep(30)
