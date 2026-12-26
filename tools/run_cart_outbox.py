"""Bounded local projection worker for the cart-add outbox; no external effects."""
import argparse
from pathlib import Path
from backend import cart_outbox


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,required=True)
    parser.add_argument('--max-events',type=int,default=10)
    parser.add_argument('--lease-seconds',type=int,default=30)
    args=parser.parse_args()
    if not args.database.is_file() or not 1<=args.max_events<=100 or not 1<=args.lease_seconds<=300:
        parser.error('Existing database and bounded limits are required.')
    completed=0
    for _ in range(args.max_events):
        claim=cart_outbox.claim(str(args.database),lease_seconds=args.lease_seconds)
        if claim is None:break
        try:
            if not cart_outbox.complete(str(args.database),claim['event_id'],claim['lease_token']):
                raise RuntimeError('Event lease expired')
            completed+=1
        except Exception:
            cart_outbox.fail(str(args.database),claim['event_id'],claim['lease_token'],retryable=True)
            raise
    print('Internal cart-event projections completed:',completed)

if __name__=='__main__':main()
