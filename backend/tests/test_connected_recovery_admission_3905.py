"""Actual local HTTP/MCP admission using only a disposable enrolled database."""
import asyncio
from contextlib import AsyncExitStack
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from backend import restore_lab, cart_outbox


class ConnectedRecoveryAdmissionTest(unittest.TestCase):
    def test_http_mcp_two_process_and_worker_fence(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);db=root/'catalog.sqlite';ref=root/'reference';backup=root/'backup.sqlite'
            env={**os.environ,'TWIGGY_DEV_DB':str(db),'TWIGGY_PROVIDER':'demo','PYTHONDONTWRITEBYTECODE':'1','NO_PROXY':'*'}
            env.pop('TWIGGY_RECOVERY_REFERENCE',None)
            subprocess.run([sys.executable,'-c','from backend.app import setup; setup()'],env=env,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            initialized=restore_lab.initialize(db,ref)
            ports=[]
            for _ in range(2):
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1',0));ports.append(sock.getsockname()[1])
            processes=[]
            try:
                for port in ports:
                    proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],
                        env={**env,'TWIGGY_RECOVERY_REFERENCE':str(ref),'TWIGGY_MCP_URL':f'http://127.0.0.1:{port}/mcp'},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    processes.append(proc)
                    base=f'http://127.0.0.1:{port}'
                    for _ in range(100):
                        if proc.poll() is not None:raise RuntimeError('Server failed to start')
                        try:
                            if httpx.get(base+'/ready',timeout=.3,trust_env=False).status_code==200:break
                        except httpx.HTTPError:time.sleep(.05)
                    else:raise RuntimeError('Server readiness timeout')
                base=f'http://127.0.0.1:{ports[0]}'
                response=httpx.post(base+'/api/eval/token',json={'diet':'veg','allergens':[],'city':'Pune','budget':500},trust_env=False)
                self.assertEqual(response.status_code,201);token=response.json()['token']
                async def add():
                    async with AsyncExitStack() as stack:
                        client=await stack.enter_async_context(httpx.AsyncClient(headers={'Authorization':'Bearer '+token},trust_env=False))
                        read,write,_=await stack.enter_async_context(streamable_http_client(base+'/mcp',http_client=client))
                        session=await stack.enter_async_context(ClientSession(read,write));await session.initialize()
                        return (await session.call_tool('add_to_cart',{'dish_id':'d4'})).structuredContent
                self.assertEqual(asyncio.run(add())['status'],'OK')
                with sqlite3.connect(db) as raw:
                    before=raw.execute('SELECT count(*) FROM cart_items').fetchone()[0]
                restore_lab.backup(db,ref,backup)
                # This committed mutation is deliberately newer than the backup.
                self.assertEqual(asyncio.run(add())['status'],'OK')
                with sqlite3.connect(db) as raw:
                    self.assertEqual(raw.execute('SELECT sum(quantity) FROM cart_items').fetchone()[0],2)
                advanced=restore_lab.prepare(db,ref,backup)
                self.assertEqual((initialized['epoch'],advanced['epoch']),(0,1))
                for port in ports:
                    self.assertEqual(httpx.get(f'http://127.0.0.1:{port}/ready',trust_env=False).status_code,503)
                    self.assertNotEqual(httpx.post(f'http://127.0.0.1:{port}/api/eval/token',json={'diet':'veg','allergens':[],'city':'Pune','budget':500},trust_env=False).status_code,201)
                with self.assertRaises(Exception):asyncio.run(add())
                with patch.dict(os.environ,{'TWIGGY_RECOVERY_REFERENCE':str(ref)}):
                    with self.assertRaises(restore_lab.RecoveryBlocked):cart_outbox.claim(db)
                with sqlite3.connect(db) as raw:
                    self.assertEqual(raw.execute('SELECT count(*) FROM cart_items').fetchone()[0],before)
                    self.assertEqual(raw.execute('SELECT sum(quantity) FROM cart_items').fetchone()[0],2)
                restored=restore_lab.resume(db,ref,backup)
                self.assertEqual(restored['state'],'RECONCILIATION_REQUIRED')
                # The older snapshot lacks the second committed mutation. Absence
                # is not a noncommit result, and both app processes stay fenced.
                with sqlite3.connect(db) as raw:
                    self.assertEqual(raw.execute('SELECT sum(quantity) FROM cart_items').fetchone()[0],1)
                for port in ports:
                    self.assertEqual(httpx.get(f'http://127.0.0.1:{port}/ready',trust_env=False).status_code,503)
                with self.assertRaises(Exception):asyncio.run(add())
                print('synthetic recovery identity',initialized['deployment'],initialized['database'],'epochs',initialized['epoch'],advanced['epoch'],'postrestore',restored['state'])
            finally:
                for proc in processes:proc.terminate()
                for proc in processes:
                    try:proc.wait(timeout=8)
                    except subprocess.TimeoutExpired:proc.kill();proc.wait()
