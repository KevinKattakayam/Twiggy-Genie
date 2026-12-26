"""Actual opt-in local SDK export; synthetic data and local loopback only."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import httpx
from backend.tests.test_multilingual_checkpoint_http_v13 import BOOTSTRAP


def sdk_available():
    try:return importlib.util.find_spec('opentelemetry.sdk') is not None
    except ModuleNotFoundError:return False


@unittest.skipUnless(sdk_available(),'Optional OpenTelemetry SDK not installed')
class LocalTraceExportHTTPTest(unittest.TestCase):
    def test_application_exports_bounded_spans_without_private_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);traces=root/'traces';traces.mkdir(mode=0o700)
            db=str(root/'synthetic.sqlite')
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={'PATH':os.environ.get('PATH',os.defpath),'HOME':directory,'NO_PROXY':'*','PYTHONDONTWRITEBYTECODE':'1',
                 'PYTHONPATH':os.environ.get('PYTHONPATH',''),'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp',
                 'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'synthetic-only','GROQ_MODEL':'synthetic-only',
                 'TWIGGY_OTEL_ENABLED':'1','TWIGGY_OTEL_EXPORT_DIRECTORY':str(traces),
                 'TWIGGY_OTEL_METRIC_INTERVAL_SECONDS':'1'}
            child=subprocess.Popen([sys.executable,'-c',BOOTSTRAP,str(port)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                for _ in range(150):
                    if child.poll() is not None:raise RuntimeError('Synthetic server exited')
                    try:
                        if httpx.get(base+'/ready',timeout=.3,trust_env=False).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                else:raise RuntimeError('Synthetic server readiness timeout')
                profile={'diet':'veg','allergens':['sensitive-canary-allergen'],'city':'Pune','address':'Synthetic','budget':1000}
                account={'username':'otel_test_owner','password':'synthetic-password-only'}
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**account,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=account).status_code,200)
                    interpreted=client.post('/api/genie/multilingual/interpret',json={'message':'do sensitive-canary-prompt'})
                    self.assertEqual(interpreted.status_code,200,interpreted.text)
                    added=client.post('/api/genie/cart',json={'dish_id':'d4'})
                    self.assertEqual(added.status_code,200,added.text)
                    self.assertEqual(added.json()['result']['status'],'OK')
                files=list(traces.iterdir());self.assertEqual(len(files),2)
                for file in files:self.assertEqual(stat.S_IMODE(file.stat().st_mode),0o600)
                trace_file=next(p for p in files if p.name.startswith('twiggy-traces-'))
                metric_file=next(p for p in files if p.name.startswith('twiggy-metrics-'))
                deadline=time.monotonic()+6
                expected={'twiggy.http.requests','twiggy.http.duration','twiggy.runtime.calls','twiggy.runtime.duration'}
                while time.monotonic()<deadline:
                    try:
                        observed={json.loads(line)['name'] for line in metric_file.read_text().splitlines()}
                        if expected<=observed:break
                    except (OSError,ValueError,KeyError):pass
                    time.sleep(.05)
                raw=trace_file.read_text();metric_raw=metric_file.read_text()
                self.assertNotIn('sensitive-canary',raw+metric_raw)
                self.assertNotIn('synthetic-password-only',raw);self.assertNotIn('/api/',raw)
                rows=[json.loads(line) for line in raw.splitlines()]
                self.assertTrue({'twiggy.http.request','twiggy.provider.call','twiggy.mcp.call'}.issubset({r['name'] for r in rows}))
                for row in rows:
                    self.assertEqual(set(row),{'name','trace_id','span_id','parent_span_id','duration_ms','attributes'})
                    self.assertTrue(set(row['attributes'])<={'twiggy.method','twiggy.category','twiggy.provider','twiggy.tool'})
                self.assertTrue(any(r['name']=='twiggy.provider.call' and r['parent_span_id'] for r in rows))
                measures=[json.loads(line) for line in metric_raw.splitlines()]
                self.assertTrue(expected <= {m['name'] for m in measures})
                self.assertNotIn('synthetic-password-only',metric_raw);self.assertNotIn('/api/',metric_raw)
                for measure in measures:
                    self.assertIn(measure['kind'],('counter','histogram'))
                    self.assertTrue(set(measure['attributes']) <= {'twiggy.method','twiggy.category','twiggy.status_family','twiggy.kind','twiggy.name','twiggy.outcome'})
            finally:
                if child.poll() is None:child.terminate();child.wait(timeout=10)
