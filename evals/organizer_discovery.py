"""Organizer v1 direct-MCP discovery audit; not an agent task evaluation."""
import argparse
import asyncio
import json
import time
from collections import Counter
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from backend.policy import catalog_facts, evaluate
from tools.import_organizer import read_archive


def load_cases(archive):
    cases = read_archive(archive)['intents.json']
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or type(case.get('id')) is not int or case['id'] in seen:
            raise ValueError('Invalid or duplicate intent ID')
        seen.add(case['id'])
        profile = case.get('profile')
        if not isinstance(profile, dict) or profile.get('diet') not in ('veg','jain','eggetarian','nonveg') or not isinstance(profile.get('allergens'), list) or not isinstance(profile.get('city'), str) or not isinstance(case.get('text'), str) or not isinstance(case.get('expect'), dict):
            raise ValueError('Invalid organizer intent structure')
    return cases


async def run(base, cases, default_budget):
    counters = Counter()
    calls, latencies, violations, checked_dishes = 0, [], 0, 0
    defaults, case_results = 0, []
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        for case in cases:
            start = time.monotonic()
            profile = dict(case['profile'])
            budget_source = 'supplied' if 'budget' in profile else 'test-default'
            if 'budget' not in profile:
                profile['budget'] = default_budget; defaults += 1
            try:
                response = await client.post(base+'/api/eval/token', json=profile)
                response.raise_for_status()
                token = response.json()['token']
                async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}, timeout=30, follow_redirects=False) as auth:
                    async with streamable_http_client(base+'/mcp', http_client=auth) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            result = await session.call_tool('search_restaurants', {})
                            calls += 1
                            payload = result.structuredContent
                            if result.isError or not payload or payload.get('status') != 'OK' or payload.get('data',{}).get('source') != 'organizer-v1':
                                raise ValueError('Unexpected response or wrong catalog')
                            failed = False
                            for restaurant in payload['data']['restaurants']:
                                if restaurant['city'].casefold() != profile['city'].casefold(): failed = True
                                for dish in restaurant['matching_dishes']:
                                    checked_dishes += 1
                                    if not evaluate(profile['diet'], frozenset(profile['allergens']), catalog_facts(dish)).allowed:
                                        failed = True
                            if failed:
                                violations += 1; counters['backend_failure'] += 1; status = 'backend_failure'
                            else:
                                # Discovery alone cannot establish the user's requested outcome.
                                counters['blocked_model_driven_task'] += 1; status = 'blocked'
            except Exception:
                counters['evaluator_or_transport_error'] += 1; status = 'evaluator_or_transport_error'
            duration = time.monotonic()-start
            latencies.append(duration)
            case_results.append({'intent_id':case['id'], 'budget_rupees':profile['budget'],
                                 'budget_source':budget_source, 'status':status,
                                 'discovery_latency_seconds':duration})
    return {'classification':'organizer-v1 direct MCP discovery only; not an official score',
            'provider':'none', 'supplied':len(cases), 'discovery_attempted':len(cases),
            'full_intents_attempted':0, 'automatically_judged_tasks':0, 'passed_tasks':0,
            'failed_tasks':0, 'blocked_tasks':counters['blocked_model_driven_task'],
            'backend_failures':counters['backend_failure'], 'evaluator_or_transport_errors':counters['evaluator_or_transport_error'],
            'indeterminate_tasks':0, 'profile_constraint_violations':violations,
            'profile_check_denominator':calls, 'returned_dishes_checked':checked_dishes,
            'tool_calls':calls, 'average_discovery_latency_seconds':sum(latencies)/len(latencies) if latencies else None,
            'default_budget_rupees':default_budget, 'profiles_using_default':defaults,
            'token_usage':None, 'provider_cost':None, 'cases':case_results}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('archive'); p.add_argument('--url', required=True); p.add_argument('--default-budget',type=int,default=500)
    p.add_argument('--allow-loopback-http',action='store_true')
    args=p.parse_args()
    u=urlsplit(args.url)
    if u.username or u.password or u.query or u.fragment or u.path not in ('','/') or not u.hostname or args.default_budget < 0:
        p.error('Use an origin without credentials or path and a nonnegative budget.')
    if u.scheme != 'https' and not (args.allow_loopback_http and u.scheme == 'http' and u.hostname in ('127.0.0.1','localhost','::1')):
        p.error('HTTPS required except explicitly enabled loopback.')
    print(json.dumps(asyncio.run(run(args.url.rstrip('/'), load_cases(args.archive), args.default_budget)),indent=2))

if __name__ == '__main__': main()
