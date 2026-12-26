"""Actual HTTP restart of a bounded read-only recommendation review."""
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
import httpx
from backend.tests.test_request_checkpoint import make_db


class RecommendationCheckpointHTTPTest(unittest.TestCase):
    def test_server_kill_reauthentication_stale_authority_and_policy_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            db=str(Path(directory)/'catalog.sqlite');make_db(db)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={'PATH':os.environ.get('PATH',os.defpath),'HOME':directory,'NO_PROXY':'*','PYTHONDONTWRITEBYTECODE':'1',
                 'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo',
                 'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1'}
            process=None
            def start():
                child=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],
                    env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(150):
                    if child.poll() is not None:raise RuntimeError('Synthetic server exited')
                    try:
                        if httpx.get(base+'/ready',timeout=.3,trust_env=False).status_code==200:return child
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                child.kill();child.wait(timeout=5);raise RuntimeError('Synthetic server readiness timeout')
            owner={'username':'saved_review_owner','password':'synthetic-password-only'}
            other={'username':'saved_review_other','password':'synthetic-password-only'}
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','address':'Synthetic address','budget':500}
            headers={'X-Twiggy-Request':'1'}
            try:
                process=start()
                with httpx.Client(base_url=base,headers=headers,timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**owner,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=owner).status_code,200)
                    self.assertEqual(client.post('/api/genie/chat',json={'message':'find vegetarian Golden Lentil Millet without soy'}).status_code,200)
                    checkpoint=client.get('/api/genie/request-checkpoints').json()['checkpoints'][0]
                    request_id=checkpoint['request_id']
                    draft=client.get('/api/genie/requests/'+request_id).json()
                    fields={item['field'] for item in draft['state']['requirements']}
                    edits=[{'operation':'replace' if 'quantity' in fields else 'add','field':'quantity','value':1},
                           {'operation':'replace' if 'max_spice_level' in fields else 'add','field':'max_spice_level','value':2}]
                    changed=client.post('/api/genie/requests/'+request_id+'/refine',json={'expected_revision':draft['revision'],'edits':edits})
                    self.assertEqual(changed.status_code,200,changed.text)
                    checkpoint=client.get('/api/genie/request-checkpoints').json()['checkpoints'][0]
                    search=client.post('/api/genie/request-checkpoints/'+request_id+'/resume',json={'expected_checkpoint_revision':checkpoint['checkpoint_revision']})
                    self.assertEqual(search.status_code,200,search.text);evidence=search.json()
                    self.assertEqual(evidence['status'],'OK');self.assertEqual(evidence['saved_review']['status'],'SAVED')
                    old_context=evidence['context_id'];self.assertTrue(evidence['candidates'])
                    old_candidate=evidence['candidates'][0]['candidate_id']
                    review=client.get('/api/genie/recommendation-checkpoints').json()['reviews'][0]
                    self.assertEqual(review['request_id'],request_id)
                process.kill();process.wait(timeout=5);self.assertEqual(process.returncode,-signal.SIGKILL);process=None
                process=start()
                with httpx.Client(base_url=base,headers=headers,timeout=30,trust_env=False) as client:
                    self.assertEqual(client.get('/api/genie/recommendation-checkpoints').status_code,401)
                    self.assertEqual(client.post('/api/genie/login',json=owner).status_code,200)
                    restored=client.post('/api/genie/recommendation-checkpoints/'+request_id+'/resume',json={'expected_review_revision':review['review_revision']})
                    self.assertEqual(restored.status_code,200,restored.text);value=restored.json()
                    self.assertTrue(value['read_only']);self.assertFalse(value['selection_authorized'])
                    self.assertFalse(value['prior_approval_restored']);self.assertNotIn('context_id',value)
                    self.assertEqual(next(x['value'] for x in value['request_intelligence']['state']['requirements'] if x['field']=='max_spice_level'),2)
                    self.assertIn('peanut',value['request_intelligence']['composition']['allergens'])
                    stale=client.post('/api/genie/recommendations/verify',json={'context_id':old_context,'candidate_ids':[old_candidate],'quantity':1})
                    self.assertEqual(stale.status_code,200,stale.text);self.assertEqual(stale.json()['status'],'REJECTED')
                    review_revision=value['review_revision']
                    with sqlite3.connect(db) as sql:
                        sql.execute("UPDATE users SET allergens='[\"peanut\",\"milk\"]' WHERE id=(SELECT user_id FROM accounts WHERE username='saved_review_owner')")
                    stale=client.post('/api/genie/recommendation-checkpoints/'+request_id+'/resume',json={'expected_review_revision':review_revision})
                    self.assertEqual(stale.status_code,409,stale.text)
                    with sqlite3.connect(db) as sql:
                        sql.execute("UPDATE users SET allergens='[\"peanut\"]' WHERE id=(SELECT user_id FROM accounts WHERE username='saved_review_owner')")
                        raw=sql.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                        altered=json.loads(raw);altered[0]['dishes'][0]['price_paise']+=1
                        sql.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(altered),))
                        sql.execute('UPDATE development_catalog SET restaurants=?',(raw,))
                    stale=client.post('/api/genie/recommendation-checkpoints/'+request_id+'/resume',json={'expected_review_revision':review_revision})
                    self.assertEqual(stale.status_code,409,stale.text)
                    self.assertEqual(client.post('/api/genie/logout',json={}).status_code,200)
                    self.assertEqual(client.get('/api/genie/recommendation-checkpoints').status_code,401)
                with httpx.Client(base_url=base,headers=headers,timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**other,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=other).status_code,200)
                    self.assertEqual(client.get('/api/genie/recommendation-checkpoints').json()['reviews'],[])
                    self.assertEqual(client.post('/api/genie/recommendation-checkpoints/'+request_id+'/resume',json={'expected_review_revision':review_revision}).status_code,409)
                with sqlite3.connect(db) as sql:
                    self.assertEqual(sql.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
                    self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            finally:
                if process is not None and process.poll() is None:process.kill();process.wait(timeout=5)
