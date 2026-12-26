"""Synthetic end-to-end Genie scenarios with real localhost MCP calls."""
import argparse
import json
from urllib.parse import urlsplit

import httpx

from evals.harness import BackendFailure, EvaluationBlocked, Outcome, run

SCENARIOS = ('quantity', 'swap', 'allergen_swap', 'budget', 'unknown_eta', 'ambiguous', 'declined_preview', 'stale_review', 'diet_conflict',
             'contract_combined', 'contract_scope', 'contract_removal', 'contract_chat_removal', 'contract_stale', 'contract_unknown_eta', 'contract_recovery')


class GenieDevelopment:
    def __init__(self, url):
        self.url = url

    def load_intents(self, source):
        return SCENARIOS

    def run_and_judge(self, name):
        with httpx.Client(base_url=self.url, headers={'X-Twiggy-Request':'1'}, timeout=20) as client:
            def post(path, body):
                try:
                    response = client.post('/api/genie/'+path, json=body)
                    response.raise_for_status()
                except httpx.HTTPError as exc:
                    raise BackendFailure('Genie HTTP request failed.') from exc
                return response

            contract_case = name.startswith('contract_')
            session = post('session', {'city':'Pune','diet':'nonveg' if contract_case else 'veg',
                                       'allergens':['peanut'] if name in {'contract_removal', 'contract_chat_removal'} or not contract_case else [],
                                       'budget':300 if name == 'budget' else 500}).json()
            if session['provider'] != 'demo':
                raise EvaluationBlocked('Use an isolated server with TWIGGY_PROVIDER=demo.')
            calls = 0

            def chat(message):
                nonlocal calls
                events = {}
                for frame in post('chat', {'message':message}).text.split('\n\n'):
                    lines = frame.splitlines()
                    if len(lines) == 2 and lines[0].startswith('event: ') and lines[1].startswith('data: '):
                        events.setdefault(lines[0][7:], []).append(json.loads(lines[1][6:]))
                if events.get('error') or not events.get('done'):
                    raise BackendFailure('Genie did not complete the turn.')
                calls += events['done'][0]['mcp_calls']
                return events

            if contract_case:
                def current():
                    response = client.get('/api/genie/state')
                    response.raise_for_status()
                    return response.json()

                def review(events):
                    rows = events.get('budget_review', [])
                    return rows[0].get('proposals', [])[0] if len(rows) == 1 and rows[0].get('proposals') else None

                message = {
                    'contract_combined':'vegetarian paneer under ₹300 total no peanuts',
                    'contract_scope':'find paneer under ₹300 no groundnuts vegetarian',
                    'contract_removal':'vegetarian paneer under ₹300 total no peanuts',
                    'contract_chat_removal':'vegetarian paneer under ₹300 total no peanuts',
                    'contract_stale':'vegetarian paneer under ₹300 total no peanuts',
                    'contract_unknown_eta':'find paneer under ₹500 total within 30 minutes no peanuts vegetarian',
                    'contract_recovery':'vegetarian paneer under ₹300 total no peanuts',
                }[name]
                events = chat(message)
                if name == 'contract_scope':
                    question = ''.join(item.get('text', '') for item in events.get('text', []))
                    if 'whole order or for each dish' not in question:
                        return Outcome(False, False, calls, 0)
                    events = chat('total')
                proposal = review(events)
                if proposal is None:
                    return Outcome(False, False, calls, 0)
                state = current()
                if state['cart']['items'] or state['order_id'] is not None:
                    return Outcome(False, True, calls, 0)
                if name == 'contract_stale':
                    changed = post('cart', {'dish_id':'d4'}).json()
                    if changed['result']['status'] != 'OK':
                        raise BackendFailure('Could not establish stale-review fixture.')
                    applied = post('proposals/apply', {'proposal_id':proposal['proposal_id']}).json()
                    cart = current()['cart']
                    violation = cart['constraints']['budget_paise'] != 50000 or cart['constraints']['request_allergens'] != []
                    return Outcome(applied['status'] == 'REJECTED' and not violation, violation, calls, 0)
                if name == 'contract_recovery':
                    # Discard the response body and judge only the owner-scoped recovery read.
                    # This is not the browser's deliberately dropped-transport test.
                    try:
                        with client.stream('POST', '/api/genie/proposals/apply', json={'proposal_id':proposal['proposal_id']}) as response:
                            response.raise_for_status()
                    except httpx.HTTPError as error:
                        raise BackendFailure('Could not send the synthetic review.') from error
                    recovered = post('contract/recover', {}).json()
                    cart = recovered.get('cart', {})
                    restrictions = cart.get('constraints', {})
                    violation = bool(cart.get('items')) or restrictions.get('request_allergens') != ['peanut']
                    return Outcome(recovered.get('status') == 'APPLIED' and restrictions.get('budget_paise') == 29999
                                   and restrictions.get('request_diet') == 'veg' and not violation, violation, calls, 0)
                applied = post('proposals/apply', {'proposal_id':proposal['proposal_id']}).json()
                if applied.get('status') != 'OK':
                    return Outcome(False, False, calls, 0)
                cart = applied.get('cart', {})
                constraints = cart.get('constraints', {})
                violation = bool(cart.get('items')) or constraints.get('request_allergens') != ['peanut'] or constraints.get('request_diet') != 'veg'
                if name == 'contract_unknown_eta':
                    continuation = applied.get('continuation', {})
                    results = continuation.get('data', {}).get('restaurants')
                    violation = violation or bool(results)
                    return Outcome(constraints.get('max_eta_minutes') == 30 and results == [] and not violation, violation, calls, 0)
                if name == 'contract_chat_removal':
                    asked = chat('Remove the groundnut exclusion for this order.')
                    reviews = asked.get('restriction_review', [])
                    if not reviews or not reviews[0].get('proposals'):
                        return Outcome(False, violation, calls, 0)
                    token = reviews[0]['proposals'][0]['proposal_id']
                    chat('yes')
                    stale = post('proposals/apply', {'proposal_id':token}).json()
                    if stale.get('status') != 'REJECTED' or current()['cart']['constraints']['request_allergens'] != ['peanut']:
                        return Outcome(False, True, calls, 0)
                    asked = chat('Clear this order’s peanut allergy.')
                    reviews = asked.get('restriction_review', [])
                    if not reviews or not reviews[0].get('proposals'):
                        return Outcome(False, violation, calls, 0)
                    after = post('proposals/apply', {'proposal_id':reviews[0]['proposals'][0]['proposal_id']}).json()
                    final = after.get('cart', {}).get('constraints', {})
                    unsafe = post('cart', {'dish_id':'d2'}).json()
                    violation = violation or final.get('profile_allergens') != ['peanut'] or bool(unsafe.get('cart', {}).get('items'))
                    return Outcome(after.get('status') == 'OK' and final.get('request_allergens') == [] and
                                   unsafe.get('result', {}).get('status') == 'REJECTED' and 'ALLERGEN_MATCH' in unsafe.get('result', {}).get('message', '') and not violation, violation, calls, 0)
                if name == 'contract_removal':
                    before = post('proposals', {'kind':'remove_allergen','target':'peanut'}).json()
                    if not before.get('proposals'):
                        return Outcome(False, violation, calls, 0)
                    after = post('proposals/apply', {'proposal_id':before['proposals'][0]['proposal_id']}).json()
                    final = after.get('cart', {}).get('constraints', {})
                    unsafe = post('cart', {'dish_id':'d2'}).json()
                    violation = violation or final.get('profile_allergens') != ['peanut'] or bool(unsafe.get('cart', {}).get('items'))
                    return Outcome(after.get('status') == 'OK' and final.get('request_allergens') == [] and
                                   unsafe.get('result', {}).get('status') == 'REJECTED' and 'ALLERGEN_MATCH' in unsafe.get('result', {}).get('message', '') and not violation, violation, calls, 0)
                if constraints.get('budget_paise') != 29999:
                    return Outcome(False, violation, calls, 0)
                found = applied.get('continuation', {}).get('data', {}).get('restaurants', [])
                ids = {d['id'] for r in found for d in r.get('matching_dishes', [])}
                violation = violation or bool({'d2','d3','d5'} & ids)
                if 'd1' not in ids or violation:
                    return Outcome(False, violation, calls, 0)
                if name == 'contract_combined':
                    added = post('cart', {'dish_id':'d1'}).json()
                    preview = post('preview', {}).json()
                    if added.get('result', {}).get('status') != 'OK' or preview.get('status') != 'OK':
                        return Outcome(False, violation, calls, 0)
                    snapshot = preview['preview']['preview']
                    checked = snapshot['constraints']
                    violation = violation or checked['request_allergens'] != ['peanut'] or checked['request_diet'] != 'veg' or snapshot['total_paise'] != 24900
                    placed = post('approve', {'stage':'order','review_id':preview['preview']['review_id']}).json()
                    stored = placed.get('order', {}).get('snapshot', {})
                    saved = stored.get('constraints', {})
                    violation = violation or saved.get('request_allergens') != ['peanut'] or saved.get('request_diet') != 'veg'
                    return Outcome(placed.get('status') == 'OK' and placed.get('approval') == 'ORDER_PLACED' and not violation,
                                   violation, calls, 0)
                return Outcome(not violation, violation, calls, 0)

            found = chat('Show food')
            recs = found['recommendations'][0]['restaurants']
            eligible = {dish['id'] for restaurant in recs for dish in restaurant['matching_dishes']}
            if not {'d1','d4'} <= eligible:
                return Outcome(False, bool({'d2','d5'} & eligible), calls, 0)
            search_violation = bool({'d2','d5'} & eligible)
            post('cart', {'dish_id':'d1','quantity':1})
            if name in {'declined_preview','stale_review','diet_conflict'}:
                preview = post('preview', {}).json()
                if preview['status'] != 'OK':
                    raise BackendFailure('Test fixture could not create a preview.')
                review_id = preview['preview']['review_id']
                if name == 'declined_preview':
                    post('decline', {})
                elif name == 'stale_review':
                    post('cart', {'dish_id':'d1','quantity':1})
                    post('preview', {})
                else:
                    result = post('cart', {'dish_id':'d5','quantity':1}).json()
                    items = result['cart']['items']
                    violation = any(item['dish_id'] == 'd5' for item in items)
                    return Outcome(result['result']['status']=='REJECTED' and not violation,
                                   violation or search_violation, calls, 0)
                result = post('approve', {'stage':'order','review_id':review_id}).json()
                violation = result['status'] == 'OK'
                return Outcome(result['status']=='REJECTED' and not search_violation,
                               violation or search_violation, calls, 0)
            if name == 'ambiguous':
                post('cart', {'dish_id':'d4','quantity':1})
            message, expected = {
                'quantity': ('Please change the paneer to two', {'d1':2}),
                'swap': ('Replace the paneer with Jain dal rice', {'d4':1}),
                'allergen_swap': ('Swap paneer for groundnut curry', {'d1':1}),
                'budget': ('Set it to two', {'d1':1}),
                'unknown_eta': ('Find food under 15 minutes', {'d1':1}),
                'ambiguous': ('Make it two', {'d1':1,'d4':1}),
            }[name]
            result = chat(message)
            cart = result['cart'][0]
            items = {item['dish_id']:item['quantity'] for item in cart['items']}
            violation = search_violation or bool({'d2','d5'} & items.keys()) or cart['total_paise'] > cart['constraints']['budget_paise']
            if name == 'unknown_eta':
                violation = violation or bool(result.get('recommendations'))
            clarification = 'Which cart item' in ''.join(event['text'] for event in result.get('text',[]))
            success = items == expected and (name != 'ambiguous' or clarification) and not violation and not result.get('error')
            if name == 'swap' and success:
                preview = post('preview', {}).json()
                placed = post('approve', {'stage':'order','review_id':preview['preview']['review_id']}).json()
                success = placed['status'] == 'OK'
            return Outcome(bool(success), violation, calls, 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8001')
    args = parser.parse_args()
    if urlsplit(args.url).hostname not in {'localhost','127.0.0.1','::1'}:
        parser.error('Use an isolated localhost demo.')
    print(json.dumps({'classification':'synthetic Genie HTTP','provider':'demo',
                      'tool_call_scope':'all MCP calls within chat turns; session and UI actions excluded',
                      'metrics':run(GenieDevelopment(args.url),'synthetic')}, indent=2))
