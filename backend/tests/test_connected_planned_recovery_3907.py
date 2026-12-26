"""Actual synthetic HTTP/MCP and operator-controlled planned-restore pilot."""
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
from backend import planned_recovery,restore_lab


class ConnectedPlannedRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.pilot=patch.dict(os.environ,{'TWIGGY_PLANNED_RECOVERY_PILOT':'synthetic-only'});self.pilot.start()
        self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name);self.db=root/'db';self.ref=root/'reference'
        env={**os.environ,'TWIGGY_DEV_DB':str(self.db),'TWIGGY_PROVIDER':'demo','PYTHONDONTWRITEBYTECODE':'1','NO_PROXY':'*'}
        env.pop('TWIGGY_RECOVERY_REFERENCE',None)
        subprocess.run([sys.executable,'-c','from backend.app import setup; setup()'],env=env,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.identity=restore_lab.initialize(self.db,self.ref)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        self.base=f'http://127.0.0.1:{port}'
        self.proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],
          env={**env,'TWIGGY_RECOVERY_REFERENCE':str(self.ref),'TWIGGY_MCP_URL':self.base+'/mcp'},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(100):
            if self.proc.poll() is not None:raise RuntimeError('Server exited')
            try:
                if httpx.get(self.base+'/ready',timeout=.3,trust_env=False).status_code==200:break
            except httpx.HTTPError:time.sleep(.05)
        else:raise RuntimeError('Server failed readiness')
        r=httpx.post(self.base+'/api/eval/token',json={'diet':'veg','allergens':[],'city':'Pune','budget':500},trust_env=False)
        self.assertEqual(r.status_code,201);self.token=r.json()['token']

    def tearDown(self):
        self.proc.terminate()
        try:self.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:self.proc.kill();self.proc.wait()
        self.tmp.cleanup();self.pilot.stop()

    def call(self,name,args):
        async def run():
            async with AsyncExitStack() as stack:
                client=await stack.enter_async_context(httpx.AsyncClient(headers={'Authorization':'Bearer '+self.token},trust_env=False))
                read,write,_=await stack.enter_async_context(streamable_http_client(self.base+'/mcp',http_client=client))
                session=await stack.enter_async_context(ClientSession(read,write));await session.initialize()
                result=await session.call_tool(name,args)
                if result.isError:raise AssertionError(str(result))
                return result.structuredContent
        return asyncio.run(run())

    def recover_by_cancelling_rollback(self,backup):
        prepared=planned_recovery.prepare(self.db,self.ref,backup['name']);self.assertEqual(prepared['epoch'],1)
        installed=planned_recovery.install(self.db,self.ref);self.assertEqual(installed['state'],'RECONCILIATION_REQUIRED')
        self.assertEqual(httpx.get(self.base+'/ready',trust_env=False).status_code,503)
        return prepared

    def test_identified_cart_commit_review_and_fresh_operation(self):
        backup=planned_recovery.create_backup(self.db,self.ref)
        args={'dish_id':'d4','quantity':1,'expected_cart_version':0,'operation_id':'cart_recovery_op_0001','workflow_id':'workflow_recovery_0001'}
        added=self.call('add_to_cart',args);self.assertEqual(added['status'],'OK')
        self.assertEqual(self.call('view_cart',{'operation_id':args['operation_id'],'reconcile':True})['data']['status'],'COMMITTED')
        preview=self.call('preview_order',{})['data']['confirmation_id']
        prepared=self.recover_by_cancelling_rollback(backup)
        with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
        review=planned_recovery.review(self.db,self.ref)
        self.assertEqual((review['can_apply'],review['plan']['post_backup_commits']),(True,1))
        with self.assertRaises(restore_lab.RecoveryBlocked):planned_recovery.cancel_rollback_and_adopt(self.db,self.ref,'unreviewed')
        planned_recovery.cancel_rollback_and_adopt(self.db,self.ref,review['review_digest'])
        self.assertEqual(httpx.get(self.base+'/ready',trust_env=False).status_code,200)
        self.assertEqual(self.call('place_order',{'confirmation_id':preview})['status'],'REJECTED')
        retry=self.call('add_to_cart',args);self.assertTrue(retry['data']['operation']['replayed'])
        fresh={**args,'expected_cart_version':1,'operation_id':'cart_recovery_op_0002','workflow_id':'workflow_recovery_0002'}
        self.assertEqual(self.call('add_to_cart',fresh)['status'],'OK')
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT sum(quantity) FROM cart_items').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1').fetchone()[0],2)
        print('synthetic planned cart',self.identity['deployment'],self.identity['database'],backup['name'],'epochs',self.identity['epoch'],prepared['epoch'],'operation',args['operation_id'])

    def test_known_order_preserved_and_retry_does_not_duplicate(self):
        self.assertEqual(self.call('add_to_cart',{'dish_id':'d4'})['status'],'OK')
        backup=planned_recovery.create_backup(self.db,self.ref)
        confirmation=self.call('preview_order',{})['data']['confirmation_id']
        order=self.call('place_order',{'confirmation_id':confirmation});self.assertEqual(order['status'],'OK')
        order_id=order['data']['order_id']
        prepared=self.recover_by_cancelling_rollback(backup)
        with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
        review=planned_recovery.review(self.db,self.ref)
        self.assertEqual((review['can_apply'],review['plan']['post_backup_orders']),(True,1))
        planned_recovery.cancel_rollback_and_adopt(self.db,self.ref,review['review_digest'])
        retry=self.call('place_order',{'confirmation_id':confirmation})
        self.assertEqual((retry['status'],retry['data']['order_id'],retry['data']['retry']),('OK',order_id,True))
        with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
        self.assertEqual(self.call('add_to_cart',{'dish_id':'d4'})['status'],'OK')
        next_confirmation=self.call('preview_order',{})['data']['confirmation_id']
        self.assertEqual(self.call('place_order',{'confirmation_id':next_confirmation})['status'],'OK')
        with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],2)
        print('synthetic planned order',self.identity['deployment'],self.identity['database'],backup['name'],'epochs',self.identity['epoch'],prepared['epoch'],'order',order_id)
