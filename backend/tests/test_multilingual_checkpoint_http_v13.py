"""Actual app restart with a synthetic metered provider, not live model evidence."""
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
import httpx
from backend.tests.test_request_checkpoint import make_db

BOOTSTRAP = r'''
import json,sys,uvicorn
from backend import genie
async def synthetic_provider(http,key,model,messages,tools):
    text=messages[-1]['content']
    if 'teen' in text:
        item={'field':'quantity','value':3,'evidence':'teen','action':'replace'}
    else:
        item={'field':'quantity','value':2,'evidence':'do','action':'add'}
    assistant={'role':'assistant','tool_calls':[{'type':'function','function':{
      'name':'propose_customer_requirements','arguments':json.dumps({'requirements':[item],'clarifications':[]})}}]}
    return assistant,{'prompt_tokens':10,'completion_tokens':5}
genie.resilient_groq_complete=synthetic_provider
uvicorn.run('backend.app:app',host='127.0.0.1',port=int(sys.argv[1]),access_log=False,ws='none')
'''


class MultilingualCheckpointHTTPTest(unittest.TestCase):
    def test_review_survives_sigkill_and_requires_fresh_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            db=str(Path(directory)/'catalog.sqlite');make_db(db)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={'PATH':os.environ.get('PATH',os.defpath),'HOME':directory,'NO_PROXY':'*','PYTHONDONTWRITEBYTECODE':'1',
                 'PYTHONPATH':os.environ.get('PYTHONPATH',''),
                 'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'groq',
                 'GROQ_API_KEY':'synthetic-only','GROQ_MODEL':'synthetic-only',
                 'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1'}
            process=None
            def start():
                child=subprocess.Popen([sys.executable,'-c',BOOTSTRAP,str(port)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(150):
                    if child.poll() is not None:raise RuntimeError('Synthetic server exited')
                    try:
                        if httpx.get(base+'/ready',timeout=.3,trust_env=False).status_code==200:return child
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                child.kill();child.wait(timeout=5);raise RuntimeError('Synthetic server readiness timeout')
            owner={'username':'multi_review_owner','password':'synthetic-password-only'}
            other={'username':'multi_review_other','password':'synthetic-password-only'}
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','address':'Synthetic address','budget':500}
            headers={'X-Twiggy-Request':'1'}
            try:
                process=start()
                with httpx.Client(base_url=base,headers=headers,timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**owner,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=owner).status_code,200)
                    initial=client.post('/api/genie/multilingual/interpret',json={'message':'do portions'})
                    self.assertEqual(initial.status_code,200,initial.text)
                    created=client.post('/api/genie/multilingual/review',json={'review_id':initial.json()['review_id'],
                        'requirements':[{'field':'quantity','value':2},{'field':'allergens','value':['soy']},
                                        {'field':'max_spice_level','value':2}], 'food_query':'lentil'})
                    self.assertEqual(created.status_code,200,created.text);rid=created.json()['request_id']
                    follow=client.post('/api/genie/multilingual/interpret',json={'message':'teen portions','request_id':rid})
                    self.assertEqual(follow.status_code,200,follow.text)
                    applied=client.post('/api/genie/multilingual/followup-review',json={'review_id':follow.json()['review_id'],'approved_indices':[0]})
                    self.assertEqual(applied.status_code,200,applied.text)
                    self.assertFalse(applied.json()['cart_changed'])
                    review=client.get('/api/genie/multilingual-checkpoints').json()['reviews'][0]
                    self.assertEqual(review['request_id'],rid)
                process.kill();process.wait(timeout=5);self.assertEqual(process.returncode,-signal.SIGKILL);process=None
                process=start()
                with httpx.Client(base_url=base,headers=headers,timeout=30,trust_env=False) as client:
                    self.assertEqual(client.get('/api/genie/multilingual-checkpoints').status_code,401)
                    self.assertEqual(client.post('/api/genie/login',json=owner).status_code,200)
                    def resume_once():
                        return client.post('/api/genie/multilingual-checkpoints/'+rid+'/resume',json={'expected_review_revision':review['review_revision']})
                    with ThreadPoolExecutor(max_workers=2) as pool: attempts=list(pool.map(lambda _:resume_once(),range(2)))
                    self.assertEqual(sorted(x.status_code for x in attempts),[200,409])
                    value=next(x.json() for x in attempts if x.status_code==200)
                    self.assertTrue(value['read_only']);self.assertFalse(value['selection_authorized'])
                    self.assertFalse(value['prior_approval_restored']);self.assertFalse(value['cart_changed'])
                    fields={x['field']:x['value'] for x in value['state']['requirements']}
                    self.assertEqual((fields['quantity'],fields['allergens'],fields['max_spice_level']),(3,['soy'],2))
                    self.assertIn('peanut',value['composition']['allergens'])
                    self.assertEqual(client.post('/api/genie/multilingual-checkpoints/'+rid+'/resume',json={'expected_review_revision':review['review_revision']}).status_code,409)
                    with sqlite3.connect(db) as sql:
                        sql.execute('UPDATE multilingual_review_checkpoints_v1 SET expires_at=0 WHERE request_id=?',(rid,))
                    self.assertEqual(client.post('/api/genie/multilingual-checkpoints/'+rid+'/resume',json={'expected_review_revision':value['review_revision']}).status_code,409)
                    with sqlite3.connect(db) as sql:
                        sql.execute('UPDATE multilingual_review_checkpoints_v1 SET expires_at=? WHERE request_id=?',(review['expires_at'],rid))
                        workflow=sql.execute('SELECT interpretation_workflow_id FROM multilingual_review_checkpoints_v1 WHERE request_id=?',(rid,)).fetchone()[0]
                        sql.execute('INSERT INTO provider_workflow_controls_v1 VALUES(?,?)',(workflow,time.time()))
                    self.assertEqual(client.post('/api/genie/multilingual-checkpoints/'+rid+'/resume',json={'expected_review_revision':value['review_revision']}).status_code,409)
                    with sqlite3.connect(db) as sql:
                        sql.execute('DELETE FROM provider_workflow_controls_v1 WHERE workflow_id=?',(workflow,))
                        sql.execute('UPDATE cart_settings SET version=version+1 WHERE user_id=(SELECT user_id FROM accounts WHERE username=?)',('multi_review_owner',))
                    self.assertEqual(client.post('/api/genie/multilingual-checkpoints/'+rid+'/resume',json={'expected_review_revision':value['review_revision']}).status_code,409)
                    with sqlite3.connect(db) as sql:
                        sql.execute('UPDATE cart_settings SET version=version-1 WHERE user_id=(SELECT user_id FROM accounts WHERE username=?)',('multi_review_owner',))
                    with sqlite3.connect(db) as sql:sql.execute("UPDATE users SET allergens='[\"peanut\",\"milk\"]' WHERE id=(SELECT user_id FROM accounts WHERE username='multi_review_owner')")
                    self.assertEqual(client.post('/api/genie/multilingual-checkpoints/'+rid+'/resume',json={'expected_review_revision':value['review_revision']}).status_code,409)
                    with sqlite3.connect(db) as sql:
                        sql.execute("UPDATE users SET allergens='[\"peanut\"]' WHERE id=(SELECT user_id FROM accounts WHERE username='multi_review_owner')")
                        original=sql.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                        changed=json.loads(original);changed[0]['dishes'][0]['price_paise']+=1
                        sql.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(changed),))
                        sql.execute('UPDATE development_catalog SET restaurants=?',(original,))
                    self.assertEqual(client.post('/api/genie/multilingual-checkpoints/'+rid+'/resume',json={'expected_review_revision':value['review_revision']}).status_code,409)
                    correction=client.post('/api/genie/requests/'+rid+'/refine',json={'expected_revision':2,
                        'edits':[{'operation':'replace','field':'quantity','value':1}]})
                    self.assertEqual(correction.status_code,200,correction.text)
                    fields={x['field']:x['value'] for x in correction.json()['state']['requirements']}
                    self.assertEqual((fields['quantity'],fields['allergens'],fields['max_spice_level']),(1,['soy'],2))
                    self.assertEqual(client.get('/api/genie/multilingual-checkpoints').json()['reviews'],[])
                    fresh=client.post('/api/genie/requests/'+rid+'/resume',json={'expected_revision':3})
                    self.assertEqual(fresh.status_code,200,fresh.text);found=fresh.json()
                    self.assertEqual(found['status'],'OK')
                    review_req=client.post('/api/genie/recommendations/requirements/review',json={
                        'context_id':found['context_id'],'request_id':rid,'expected_revision':found['draft_revision'],
                        'expected_cart_version':found['cart_version']})
                    self.assertEqual(review_req.status_code,200,review_req.text)
                    proposal=review_req.json()['proposals'][0]['proposal_id']
                    applied=client.post('/api/genie/proposals/apply',json={'proposal_id':proposal})
                    self.assertEqual(applied.status_code,200,applied.text)
                    self.assertEqual(applied.json()['status'],'OK')
                    self.assertIn('soy',applied.json()['cart']['constraints']['request_allergens'])
                    self.assertEqual(applied.json()['cart']['constraints']['max_spice_level'],2)
                    retry=client.post('/api/genie/proposals/apply',json={'proposal_id':proposal})
                    self.assertEqual(retry.status_code,200,retry.text);self.assertEqual(retry.json()['status'],'REJECTED')
                with httpx.Client(base_url=base,headers=headers,timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**other,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=other).status_code,200)
                    self.assertEqual(client.get('/api/genie/multilingual-checkpoints').json()['reviews'],[])
                    self.assertEqual(client.post('/api/genie/multilingual-checkpoints/'+rid+'/resume',json={'expected_review_revision':value['review_revision']}).status_code,409)
                with sqlite3.connect(db) as sql:
                    self.assertEqual(sql.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
                    self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
                    stored=str(sql.execute('SELECT * FROM multilingual_review_checkpoints_v1').fetchall())
                    self.assertNotIn('teen portions',stored)
            finally:
                if process is not None and process.poll() is None:process.kill();process.wait(timeout=5)
