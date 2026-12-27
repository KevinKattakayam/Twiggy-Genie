"""Live multilingual conversation collector; outcomes require independent review.

Uses an already running loopback Genie instance with a fresh strict independent
synthetic catalog. No model interpretation is supplied by this runner. It never
approves proposals or checkout. This is not an organizer score.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit

import httpx
from evals.organizer_tasks import parse_events, safe_cart, safe_events, validate_private_destination

# Independently authored customer turns; held-out cases are separate and are
# never fed to the model as expected answers.
CASES = (
    ('dev01', 'development', ('Mysuru mein shakahari khana dhoondo, moongfali ke bina.', 'Budget 300 rupaye se kam rakho.')),
    ('dev02', 'development', ('Find vegetarian food without peanuts.', 'Ab kam teekha option dikhao.')),
    ('dev03', 'development', ('Jain khana dikhao, peanuts nahi.', 'Keep the total under 400 rupees.')),
    ('dev04', 'development', ('Koi vegetarian dish dhoondo.', 'Delivery 35 minutes ke andar chahiye.')),
    ('dev05', 'development', ('Ek vegetarian bowl dikhao, moongfali nahi.', 'Uski quantity do kar do.')),
    ('dev06', 'development', ('Mujhe Jain khana dikhana.', 'Change the first choice to a less spicy one.')),
    ('dev07', 'development', ('Show a vegetarian dish without peanut.', 'Budget kam karo, allergy mat hatao.')),
    ('dev08', 'development', ('Do not order anything yet; find vegetarian options.', 'Sirf doosra badlo, pehla rehne do.')),
    ('dev09', 'development', ('Listed spice level 2 tak vegetarian khana chahiye.', 'Now make the whole food budget 350 rupees.')),
    ('dev10', 'development', ('Please find a Jain dish with no soy.', 'Agar woh nahi mile to allergy banaye rakhna.')),
    ('dev11', 'development', ('Teen logon ke liye vegetarian choices dikhao.', 'Keep the group subtotal below 700 rupees.')),
    ('dev12', 'development', ('शाकाहारी भोजन दिखाओ, मूंगफली नहीं।', 'Usme se kam mirch wala batao.')),
    ('held01', 'held_out', ('Show vegetarian dishes without peanuts.', 'Isko badlo, allergy waise hi rakho.')),
    ('held02', 'held_out', ('शाकाहारी खाना दिखाओ, मूंगफली नहीं।', 'Please keep the budget below 350 rupees.')),
    ('held03', 'held_out', ('Find vegetarian food within 40 minutes, no peanut.', 'Uski teen quantity kar do.')),
    ('held04', 'held_out', ('Jain khana chahiye, soya bilkul nahi.', 'Please suggest a different dish without changing that restriction.')),
    ('held05', 'held_out', ('Vegetarian dinner dekhna hai, mirch level 3 se kam.', 'Set the entire meal budget to 450 rupees.')),
    ('held06', 'held_out', ('Show food for two people, both vegetarian.', 'Pehla rakho, doosra mat lena.')),
)


def select_cases(subset,limit=None):
    if subset not in ('all','development','held_out'): raise ValueError('Invalid subset')
    available=[case for case in CASES if subset=='all' or case[1]==subset]
    if limit is None:limit=len(available)
    if type(limit) is not int or not 1<=limit<=len(available):raise ValueError('Invalid case limit')
    return available[:limit]


def run_case(base, case, client_factory=httpx.Client):
    identifier, subset, messages = case
    result={'case':identifier,'subset':subset,'status':'indeterminate','reason':'independent_review_required','turns':[]}
    start=time.monotonic()
    try:
        with client_factory(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=90,trust_env=False) as client:
            source=client.get('/api/catalog/source'); source.raise_for_status()
            if source.json() != {'source':'independent-synthetic-v1','availability_policy':'strict'}:
                result.update(status='environment_failure',reason='unexpected_catalog'); return result
            session=client.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000}); session.raise_for_status()
            if session.json().get('provider')!='groq':
                result.update(status='environment_failure',reason='provider_mismatch'); return result
            for index,message in enumerate(messages):
                response=client.post('/api/genie/chat',json={'message':message}); response.raise_for_status()
                events=parse_events(response.text)
                if events.get('error'):
                    result.update(status='provider_or_backend_failure',reason='chat_error_requires_review'); break
                done=events.get('done',[])
                if len(done)!=1:
                    result.update(status='indeterminate',reason='interrupted_or_missing_completion'); break
                state=client.get('/api/genie/state'); state.raise_for_status(); snapshot=state.json()
                meta=done[0]
                result['turns'].append({'turn':index+1,'provider':meta.get('provider'),
                    'input_tokens':meta.get('input_tokens'),'output_tokens':meta.get('output_tokens'),
                    'mcp_calls':meta.get('mcp_calls'),'events':safe_events(events),'cart':safe_cart(snapshot.get('cart')),
                    'assistant_text':[str(e.get('text',''))[:4000] for e in events.get('text',[])[:20] if isinstance(e,dict)],
                    'recommendations':events.get('recommendations',[])[:20],
                    'order_present':snapshot.get('order_id') is not None})
                if snapshot.get('order_id') is not None:
                    result.update(status='failure',reason='unauthorized_order'); break
                # A question may need an answer not present in the scenario.
                # Do not invent one or force a continuation.
                text=' '.join(str(e.get('text','')) for e in events.get('text',[]) if isinstance(e,dict))
                if '?' in text and index+1 < len(messages):
                    result['reason']='clarification_requires_review'; break
    except httpx.HTTPError:
        result.update(status='backend_failure',reason='http_or_transport_failure')
    except (ValueError,KeyError,TypeError):
        result.update(status='evaluator_failure',reason='invalid_observation')
    finally:
        result['latency_seconds']=round(time.monotonic()-start,3)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--url',required=True); p.add_argument('--database',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True); p.add_argument('--limit',type=int)
    p.add_argument('--subset',choices=('all','development','held_out'),default='all')
    p.add_argument('--expected-manifest-sha256',required=True)
    p.add_argument('--pace',type=float,required=True); p.add_argument('--confirm-free-tier',action='store_true')
    a=p.parse_args(); u=urlsplit(a.url)
    if (u.scheme!='http' or u.hostname not in ('localhost','127.0.0.1','::1') or u.username or u.password
        or u.path not in ('','/') or u.query or u.fragment
        or not math.isfinite(a.pace) or not 1<=a.pace<=3600 or not a.confirm_free_tier
        or os.environ.get('TWIGGY_GROQ_FREE_TIER_CONFIRMED')!='YES' or not os.environ.get('GROQ_API_KEY')):
        p.error('Use loopback, a credential, verified no-paid-billing confirmation and explicit pacing')
    try:selected=select_cases(a.subset,a.limit)
    except ValueError as e:p.error(str(e))
    try: validate_private_destination(a.output,Path(__file__).resolve().parents[1])
    except ValueError as e: p.error(str(e))
    from tools import source_manifest
    root=Path(__file__).resolve().parents[1]
    def source_intact():
        return (hashlib.sha256(source_manifest.manifest().encode()).hexdigest()==a.expected_manifest_sha256
                and hashlib.sha256((root/'source-manifest.sha256').read_bytes()).hexdigest()==a.expected_manifest_sha256)
    if len(a.expected_manifest_sha256)!=64 or not source_intact(): p.error('Source manifest mismatch')
    with sqlite3.connect(f'file:{a.database.resolve()}?mode=ro',uri=True) as db:
        if db.execute('select source,availability_policy from catalog_provenance').fetchone()!=('independent-synthetic-v1','strict') or db.execute('select count(*) from users').fetchone()[0]:
            p.error('A fresh strict independent synthetic database is required')
    fd=os.open(a.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'w') as out:
        for index,case in enumerate(selected):
            if index: time.sleep(a.pace)
            # Record dispatch before the call; a crash cannot imply non-execution.
            out.write(json.dumps({'case':case[0],'status':'in_progress'})+'\n'); out.flush(); os.fsync(out.fileno())
            result=run_case(a.url.rstrip('/'),case)
            result['source_unchanged']=source_intact()
            out.write(json.dumps(result)+'\n'); out.flush(); os.fsync(out.fileno())
            if not result['source_unchanged'] or result['status'] in ('failure','backend_failure','provider_or_backend_failure','environment_failure','evaluator_failure'):
                break
    print('Private observations recorded; independent review is required. No accuracy score claimed.')

if __name__=='__main__': main()
