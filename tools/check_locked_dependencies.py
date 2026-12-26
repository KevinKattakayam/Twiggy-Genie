"""Fail closed unless installed distributions match the repository lock."""
from importlib import metadata
from pathlib import Path
import sys


def main():
    mismatches=[]
    lock=Path(__file__).resolve().parents[1]/'requirements.lock'
    for line in lock.read_text().splitlines():
        line=line.strip()
        if not line or line.startswith('#'): continue
        if line.count('==') != 1: raise SystemExit('Unsupported lock entry; stop.')
        name, expected=line.split('==',1)
        try: actual=metadata.version(name)
        except metadata.PackageNotFoundError: actual=None
        if actual != expected: mismatches.append(name)
    if mismatches:
        print('Locked dependency versions unavailable:',', '.join(mismatches),file=sys.stderr)
        raise SystemExit(1)
    print('Locked distribution versions match.')


if __name__=='__main__': main()
