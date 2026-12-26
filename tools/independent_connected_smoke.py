"""Disposable independent-catalog HTTP smoke; deterministic demo, no model.

Run only with a fresh isolated imported independent-synthetic-v1 database and
loopback server. Mutates that disposable database to simulate stock loss.
"""
import argparse
import json
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit
import httpx


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url',required=True)
    parser.add_argument('--database',type=Path,required=True)
    args=parser.parse_args(); url=urlsplit(args.url)
    if url.scheme!='http' or url.hostname not in ('127.0.0.1','localhost','::1') or url.path not in ('','/') or url.query or url.fragment or url.username or url.password:
        parser.error('Use an isolated loopback HTTP origin.')
    path=args.database.resolve(strict=True)
    with sqlite3.connect(path) as db:
        source=db.execute('SELECT source FROM catalog_provenance').fetchone()
        users=db.execute('SELECT count(*) FROM users').fetchone()[0]
        if source != ('independent-synthetic-v1',) or users:
            raise RuntimeError('Requires a fresh independent synthetic database without users.')
    base=args.url.rstrip('/')
    with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30) as client:
        def post(path,body=None):
            response=client.post('/api/genie/'+path,json=body or {})
            response.raise_for_status(); return response.json()
        info=client.get('/api/catalog/source'); info.raise_for_status()
        if info.json().get('source')!='independent-synthetic-v1': raise RuntimeError('Wrong server catalog.')
        session=post('session',{'diet':'nonveg','allergens':['peanut'],'city':'Mysuru','budget':999})
        if session.get('provider')!='demo': raise RuntimeError('Requires deterministic demo provider.')
        with sqlite3.connect(path) as db:
            if db.execute("SELECT count(*) FROM users WHERE city='Mysuru' AND budget=999").fetchone()[0]!=1:
                raise RuntimeError('Server does not appear to use the supplied fresh database.')
        revision=0
        for slot in ('first','second','third'):
            value=post('meal-intent',{'expected_revision':revision,'operation':'add_slot','slot_id':slot,'quantity':1}); revision=value['revision']
        for slot,diet in [('first','veg'),('second','jain'),('third','eggetarian')]:
            value=post('meal-intent',{'expected_revision':revision,'operation':'set_requirements','slot_id':slot,'requirements':{'diet':diet}}); revision=value['revision']
        value=post('meal-intent',{'expected_revision':revision,'operation':'select','slot_id':'second','dish_id':'ck-103'}); revision=value['revision']
        value=post('meal-intent',{'expected_revision':revision,'operation':'lock','slot_id':'second'}); revision=value['revision']
        candidates={'first':['ck-100','ck-105'],'second':['ck-103'],'third':['ck-104']}
        draft=post('meal-intent/plan',{'expected_revision':revision,'candidates':candidates})
        assert draft['status']=='FEASIBLE' and draft['verification']['status']=='VERIFIED'
        # Require a specific source-backed initial choice to make disruption reproducible.
        assignment={'first':'ck-100','second':'ck-103','third':'ck-104'}
        result=post('proposals',{'kind':'meal_allocation','meal_revision':revision,'meal_assignment':assignment,'expected_cart_version':draft['cart_version']})
        assert result['status']=='FEASIBLE' and len(result['proposals'])==1
        state=client.get('/api/genie/state').json(); assert state['cart']['items']==[]
        applied=post('proposals/apply',{'proposal_id':result['proposals'][0]['proposal_id']})
        assert applied['status']=='OK'
        with sqlite3.connect(path) as db:
            uid=db.execute("SELECT id FROM users WHERE city='Mysuru' AND budget=999").fetchone()[0]
            assert dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,))) == {
                'ck-100':1,'ck-103':1,'ck-104':1}
            current=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            original=json.dumps(current,separators=(',',':'),sort_keys=True)
            found=[d for r in current for d in r['dishes'] if d['id']=='ck-100']
            assert len(found)==1
            found[0]['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(current),))
        try:
            state=client.get('/api/genie/state').json(); version=state['cart']['cart_version']
            repair=post('proposals',{'kind':'meal_repair','meal_revision':revision,'meal_candidates':candidates,'expected_cart_version':version})
            assert repair['status']=='FEASIBLE' and len(repair['proposals'])==1
            impact=repair['proposals'][0]['review']['slot_impact']
            assert {x['slot_id']:x['after'] for x in impact}=={'first':'ck-105','second':'ck-103','third':'ck-104'}
            result=post('proposals/apply',{'proposal_id':repair['proposals'][0]['proposal_id']}); assert result['status']=='OK'
            with sqlite3.connect(path) as db:
                assert dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,))) == {
                    'ck-105':1,'ck-103':1,'ck-104':1}
            state=client.get('/api/genie/meal-intent/allocation'); state.raise_for_status(); assert state.json()['status']=='CONSISTENT'
            preview=post('preview'); assert preview['status']=='OK'
            order=post('approve',{'stage':'order','review_id':preview['preview']['review_id']}); assert order['status']=='OK'
            with sqlite3.connect(path) as db:
                assert db.execute('SELECT count(*) FROM orders').fetchone()[0]==1
            print('PASS: connected deterministic typed meal allocation, reviewed repair, reconciliation and simulated checkout.')
            print('NOT COVERED: natural-language interpretation, mocked Groq, browser interaction and live-provider acceptance.')
        finally:
            with sqlite3.connect(path) as db: db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))

if __name__=='__main__': main()
