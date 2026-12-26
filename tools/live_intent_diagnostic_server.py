"""Private single-session synthetic diagnostic server; never used by normal app startup."""
import argparse
import asyncio
from http.cookies import SimpleCookie
from pathlib import Path
import re
import sqlite3
import uvicorn
from backend import diagnostics

def bind_one_synthetic_session(inner,database,journal,correlation,sessions,stages=('intent',)):
    index=0; owner_sid=None; capture_lock=asyncio.Lock()
    class Collector:
        def __init__(self,stage): self.stage=stage
        def append(self,record): journal.append({'correlation_id':correlation,'evaluation_stage':self.stage,**record})
    async def isolated(scope,receive,send):
        nonlocal index,owner_sid
        if scope['type']!='http' or scope['path']!='/api/genie/chat' or scope['method']!='POST':
            return await inner(scope,receive,send)
        headers=dict(scope.get('headers',[]));cookie=SimpleCookie()
        try: cookie.load(headers.get(b'cookie',b'').decode('latin1'))
        except Exception: cookie=SimpleCookie()
        sid=cookie.get('twiggy_session');session=sessions.get(sid.value) if sid else None
        with sqlite3.connect(database) as db:
            owners=db.execute('select id from users').fetchall()
        if not session or owners!=[(session['uid'],)]:
            return await inner(scope,receive,send)
        async with capture_lock:
            if index>=len(stages) or (owner_sid is not None and owner_sid!=sid.value):
                return await inner(scope,receive,send)
            owner_sid=sid.value;stage=stages[index];index+=1
            token=diagnostics.COLLECTOR.set(Collector(stage))
            try: return await inner(scope,receive,send)
            finally: diagnostics.COLLECTOR.reset(token)
    return isolated


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--database',required=True,type=Path);p.add_argument('--journal',required=True,type=Path)
    p.add_argument('--correlation',required=True);p.add_argument('--port',required=True,type=int)
    p.add_argument('--stages',default='intent')
    args=p.parse_args()
    if not re.fullmatch('[0-9a-f]{32}',args.correlation): p.error('Invalid correlation ID')
    stages=args.stages.split(',')
    if not stages or len(stages)>3 or len(set(stages))!=len(stages) or any(x not in {'intent','allocation','repair'} for x in stages): p.error('Invalid stage sequence')
    if args.database.resolve().parent!=args.journal.parent.resolve(): p.error('Database and evidence must share the private directory')
    with sqlite3.connect(args.database) as db:
        if db.execute('select source,availability_policy from catalog_provenance').fetchone()!=('independent-synthetic-v1','strict') or db.execute('select count(*) from users').fetchone()[0]:
            raise RuntimeError('Requires a fresh strict independent synthetic database')
    journal=diagnostics.PrivateJournal(args.journal)
    from backend import app,genie
    isolated=bind_one_synthetic_session(app.app,args.database,journal,args.correlation,genie.SESSIONS,stages)
    try: uvicorn.run(isolated,host='127.0.0.1',port=args.port,workers=1,access_log=False,log_level='warning')
    finally: journal.close()

if __name__=='__main__': main()
