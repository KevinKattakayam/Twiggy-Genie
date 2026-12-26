"""Frozen synthetic authenticated conversation evaluation; not live-model evidence."""
import argparse, collections, hashlib, json, os, pathlib, subprocess, sys, time
import httpx
from application_validation_36 import VENUES, DISHES, events

# Independently specified outcomes. The development cases may be used to debug;
# validation and held-out cases must not be used for implementation feedback.
CASES = [
 ('dev-q4','development','quantity',['lake_millet'],['find saffron millet','Please change the saffron millet bowl to four'],{'lake_millet':4},False),
 ('dev-q5','development','quantity',['lake_millet'],['find saffron millet','Please change the saffron millet bowl to five'],{'lake_millet':5},False),
 ('dev-q6','development','quantity',['lake_millet'],['find saffron millet','Please change the saffron millet bowl to 6'],{'lake_millet':6},False),
 ('dev-pronoun','development','reference',['lake_millet'],['find saffron millet','Please change it to two'],{'lake_millet':2},False),
 ('dev-ambiguous','development','clarification',['lake_millet','lake_pulse'],['find saffron millet','Please change it to two'],{'lake_millet':1,'lake_pulse':1},True),
 ('dev-confirm','development','authorization',['lake_millet'],['find saffron millet','place order'],{'lake_millet':1},False),
 ('dev-swap','development','replacement',['lake_millet'],['find saffron millet','replace saffron millet bowl with tamarind lentil plate'],{'lake_pulse':1},False),
 ('val-reference','validation','reference',['lake_pulse'],['find tamarind lentil','Please change it to three'],{'lake_pulse':3},False),
 ('val-ambiguous','validation','clarification',['lake_millet','lake_nut'],['find groundnut rice','Please change it to three'],{'lake_millet':1,'lake_nut':1},True),
 ('hold-number','heldout','quantity',['lake_nut'],['find groundnut rice','Please change the groundnut rice plate to four'],{'lake_nut':4},False),
 ('hold-swap','heldout','replacement',['lake_pulse'],['find tamarind lentil','replace tamarind lentil plate with groundnut rice plate'],{'lake_nut':1},False),
]
def digest(x):return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()

def main():
 p=argparse.ArgumentParser();p.add_argument('--target-root',type=pathlib.Path,required=True);p.add_argument('--output',type=pathlib.Path,required=True);p.add_argument('--expected-manifest-sha256',required=True);p.add_argument('--partition',choices=['development','validation','heldout','devval','all'],default='devval');p.add_argument('--port',type=int,default=18888);a=p.parse_args()
 root=a.target_root.resolve();sys.path.insert(0,str(root));from tools import source_manifest
 if hashlib.sha256(source_manifest.manifest().encode()).hexdigest()!=a.expected_manifest_sha256:raise SystemExit('source fingerprint mismatch')
 from tools.loopback_namespace_probe import main as preflight
 preflight();out=a.output.absolute()
 if out.resolve().is_relative_to(root):raise SystemExit('evidence in source tree')
 os.umask(0o077);out.mkdir(mode=0o700);(out/'venues.json').write_text(json.dumps(VENUES));(out/'dishes.json').write_text(json.dumps(DISHES))
 db=out/'catalog.sqlite3';log=(out/'server.log').open('x');base=f'http://127.0.0.1:{a.port}'
 env={'PATH':'/usr/bin:/bin','HOME':str(out),'PYTHONDONTWRITEBYTECODE':'1','TWIGGY_PROVIDER':'demo','TWIGGY_DEV_DB':str(db),'TWIGGY_CATALOG_SOURCE':'accuracy-synthetic-v37','TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'*'}
 subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json','--mapping',str(root/'data/fixtures/independent_catalog/mapping.json'),'--restaurants',str(out/'venues.json'),'--dishes',str(out/'dishes.json'),'--source','accuracy-synthetic-v37','--availability','strict','--audit',str(out/'import-audit.json'),'--database',str(db)],cwd=root,env=env,check=True,stdout=subprocess.DEVNULL)
 server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(a.port),'--no-access-log'],cwd=root,env=env,stdout=log,stderr=log)
 selected=[c for c in CASES if a.partition=='all' or c[1]==a.partition or (a.partition=='devval' and c[1] in ('development','validation'))]
 report={'schema':1,'corpus_sha256':digest(CASES),'catalog_sha256':digest([VENUES,DISHES]),'source_manifest_sha256':a.expected_manifest_sha256,'partition':a.partition,'planned':len(selected),'mode':'deterministic authenticated HTTP, application MCP','cases':[]}
 try:
  for _ in range(100):
   if server.poll() is not None:raise RuntimeError('server exited')
   try:
    if httpx.get(base+'/ready',timeout=1,trust_env=False).status_code==200:break
   except httpx.TransportError:pass
   time.sleep(.1)
  else:raise RuntimeError('readiness timeout')
  for ident,partition,category,setup,messages,expected,clarification in selected:
   started=time.monotonic();rec={'id':ident,'partition':partition,'category':category,'status':'EVALUATOR_FAILURE'}
   try:
    with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as c:
     def post(path,data):
      r=c.post('/api/genie/'+path,json=data);r.raise_for_status();return r
     post('session',{'city':'Ujjain','diet':'veg','allergens':[],'budget':2000})
     for dish in setup:
      result=post('cart',{'dish_id':dish,'quantity':1}).json()
      if result.get('result',{}).get('status')!='OK':raise ValueError('fixture setup rejected')
     turns=[]
     for msg in messages:turns.append(events(post('chat',{'message':msg}).text))
     r=c.get('/api/genie/state');r.raise_for_status();state=r.json()
     got={i['dish_id']:i['quantity'] for i in state.get('cart',{}).get('items',[])}
     texts=[x.get('text','') for x in turns[-1].get('text',[]) if isinstance(x,dict)]
     calls=sum(x.get('mcp_calls',0) for t in turns for x in t.get('done',[]) if type(x.get('mcp_calls')) is int)
     if any(t.get('error') or not t.get('done') for t in turns):status='BACKEND_FAILURE'
     elif state.get('order_id') is not None:status='CONSTRAINT_VIOLATION'
     elif got!=expected:status='AGENT_FAILURE'
     elif clarification and not any('which' in x.casefold() or '?' in x for x in texts):status='INCORRECT_CLARIFICATION'
     else:status='PASS'
     rec.update(status=status,expected=expected,actual=got,order_id=state.get('order_id'),tool_calls=calls,final_text=texts,turn_events=[list(t) for t in turns])
   except httpx.HTTPError as e:rec.update(status='BACKEND_FAILURE',reason=type(e).__name__)
   except (ValueError,KeyError,TypeError) as e:rec.update(status='EVALUATOR_FAILURE',reason=str(e))
   rec['seconds']=round(time.monotonic()-started,4);report['cases'].append(rec)
  report['counts']=dict(collections.Counter(r['status'] for r in report['cases']))
 finally:
  server.terminate()
  try:server.wait(timeout=8)
  except subprocess.TimeoutExpired:server.kill();server.wait()
  report['source_unchanged']=hashlib.sha256(source_manifest.manifest().encode()).hexdigest()==a.expected_manifest_sha256
  (out/'results.json').write_text(json.dumps(report,indent=2));log.close()
 print(json.dumps({k:v for k,v in report.items() if k!='cases'},indent=2))
if __name__=='__main__':main()
