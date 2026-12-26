"""Operate the synthetic-only planned-recovery pilot; never use on real data."""
import argparse
import json
import os
from backend import planned_recovery


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('backup','prepare','install','review','cancel-rollback'))
    parser.add_argument('--database',required=True)
    parser.add_argument('--reference',required=True)
    parser.add_argument('--backup-name')
    parser.add_argument('--review-digest')
    parser.add_argument('--synthetic-only',action='store_true',required=True)
    args=parser.parse_args()
    os.environ['TWIGGY_PLANNED_RECOVERY_PILOT']='synthetic-only'
    if args.action=='backup':result=planned_recovery.create_backup(args.database,args.reference)
    elif args.action=='prepare':
        if not args.backup_name:parser.error('--backup-name is required')
        result=planned_recovery.prepare(args.database,args.reference,args.backup_name)
    elif args.action=='install':result=planned_recovery.install(args.database,args.reference)
    elif args.action=='review':result=planned_recovery.review(args.database,args.reference)
    else:
        if not args.review_digest:parser.error('--review-digest is required')
        result=planned_recovery.cancel_rollback_and_adopt(args.database,args.reference,args.review_digest)
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__':main()
