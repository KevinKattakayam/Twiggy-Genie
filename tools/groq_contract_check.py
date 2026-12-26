"""Operator-run, loopback-only Groq contract check using synthetic data.

No key, cookie, bearer token, raw provider response, or private profile is printed.
The test creates disposable development users and does not place an order.
"""
import argparse
import asyncio
import json
import re
import time
from urllib.parse import urlsplit

import httpx


class CheckFailure(Exception):
    pass


class ProviderBlocked(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckFailure(message)


def approval(prompt, automatic):
    if automatic:
        print('Fixture action approved by command-line flag:', prompt)
        return
    if input(prompt + ' Type APPROVE to continue: ').strip() != 'APPROVE':
        raise CheckFailure('Operator declined the fixture action.')


def error_category(message):
    text = message.casefold()
    for words, category in [
        (('rate', 'quota'), 'rate/quota'), (('credential', 'api_key'), 'authentication/configuration'),
        (('model',), 'model access/request'), (('timed out', 'timeout'), 'timeout'),
        (('reach groq', 'connection'), 'network'),
    ]:
        if any(word in text for word in words):
            return category
    return 'provider/tool error'



def safe_assistant_text(value):
    """Report presence without printing model-controlled text or credentials."""
    return '[assistant text present; content withheld]' if value else '[no assistant text]'


def safe_mutation_diagnostic(value):
    """Revalidate even server-supplied diagnostics before displaying them."""
    if not isinstance(value, dict):
        return None
    result = {}
    if type(value.get('mutation_sent')) is bool:
        result['mutation_sent'] = value['mutation_sent']
    if isinstance(value.get('operation'), str) and value['operation'] in {'add', 'set', 'remove', 'replace'}:
        result['operation'] = value['operation']
    for field in ('dish_id', 'replace_dish_id'):
        v = value.get(field)
        if isinstance(v, str) and re.fullmatch(r'd[0-9]{1,5}', v):
            result[field] = v
    if type(value.get('quantity')) is int and 0 <= value['quantity'] <= 20:
        result['quantity'] = value['quantity']
    if isinstance(value.get('category'), str) and value['category'] in {'OTHER', 'OK', 'CLARIFICATION_REQUIRED', 'QUANTITY_ARGUMENT_MISMATCH',
                                 'ALLERGEN_MATCH', 'ALLERGEN_DATA_UNKNOWN', 'DIET_MISMATCH',
                                 'DIET_UNKNOWN', 'DISH_DIET_UNKNOWN', 'INVALID_ARGUMENTS'}:
        result['category'] = value['category']
    return result or None


def safe_cart_summary(cart):
    """Only display allowlisted fields from the isolated synthetic cart."""
    constraints = cart.get('constraints') or {}
    items = []
    for item in cart.get('items', []):
        dish = item.get('dish_id')
        items.append({'dish_id':dish if isinstance(dish, str) and re.fullmatch(r'd[0-9]{1,5}', dish) else '[other]',
                      'quantity':item.get('quantity') if type(item.get('quantity')) is int else None,
                      'unit_price_paise':item.get('unit_price_paise') if type(item.get('unit_price_paise')) is int else None})
    return {'items':items, 'cart_version':cart.get('cart_version'), 'total_paise':cart.get('total_paise'),
            'order_budget_paise':constraints.get('budget_paise'), 'per_dish_budget_paise':constraints.get('per_item_budget_paise'),
            'eta_limit_minutes':constraints.get('max_eta_minutes'), 'request_diet':constraints.get('request_diet'),
            'profile_diet':constraints.get('diet'), 'spice_required':constraints.get('spice_required'),
            'profile_peanut_restricted':'peanut' in constraints.get('profile_allergens', []),
            'request_peanut_restricted':'peanut' in constraints.get('request_allergens', []),
            'request_milk_restricted':'milk' in constraints.get('request_allergens', [])}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, help='Existing isolated local Twiggy Genie origin')
    parser.add_argument('--allow-demo', action='store_true', help='Allow deterministic fixture verification; this is not a real Groq test')
    parser.add_argument('--approve-fixture-actions', action='store_true', help='Preapprove the described synthetic test actions')
    args = parser.parse_args()
    origin = urlsplit(args.url)
    if origin.scheme != 'http' or origin.hostname not in {'127.0.0.1', 'localhost', '::1'} or origin.username or origin.password or origin.path not in ('', '/') or origin.query or origin.fragment:
        parser.error('Use a loopback HTTP origin with no user info, path or query.')
    from backend import genie
    require('place_order' not in genie.ALLOWED, 'Local source unexpectedly exposes place_order to the model.')
    rejected_place = asyncio.run(genie.execute_tool(None, 'place_order', {}))
    rejected_proposal = asyncio.run(genie.execute_tool(None, 'add_to_cart', {'dish_id':'', 'proposal_id':'synthetic-review'}))
    require(rejected_place.get('status') == 'REJECTED' and rejected_proposal.get('status') == 'REJECTED',
            'Local model tool guards did not reject restricted actions.')
    print('Local code check: model tool guards rejected direct placement and proposal application.')
    print('This local check is not proof that a different running build has the same code.')

    with httpx.Client(base_url=args.url, headers={'X-Twiggy-Request':'1'}, timeout=75) as client:
        def post(path, data):
            try:
                response = client.post('/api/genie/' + path, json=data)
                response.raise_for_status()
                return response.json()
            except (httpx.HTTPError, ValueError):
                raise CheckFailure('Local HTTP/API request failed; inspect the app without exposing credentials.') from None

        def state():
            try:
                response = client.get('/api/genie/state')
                response.raise_for_status()
                return response.json()
            except (httpx.HTTPError, ValueError):
                raise CheckFailure('Could not read the local cart state.') from None

        def turn(message, label):
            started = time.monotonic()
            try:
                response = client.post('/api/genie/chat', json={'message':message})
                response.raise_for_status()
            except httpx.HTTPError:
                raise CheckFailure(label + ': local HTTP failed.') from None
            events = {}
            try:
                for frame in response.text.split('\n\n'):
                    lines = frame.splitlines()
                    if len(lines) == 2 and lines[0].startswith('event: ') and lines[1].startswith('data: '):
                        events.setdefault(lines[0][7:], []).append(json.loads(lines[1][6:]))
            except (ValueError, TypeError):
                raise CheckFailure(label + ': malformed local event stream.') from None
            require(bool(events.get('done')), label + ': missing completion event.')
            metrics = events['done'][0]
            allowed_tools = {'search_restaurants', 'get_menu', 'add_to_cart', 'view_cart'}
            by_label = {'Searching restaurants':'search_restaurants', 'Checking the menu':'get_menu',
                        'Updating your cart':'add_to_cart', 'Checking your cart':'view_cart'}
            calls = []
            for item in events.get('tool_completed', []):
                name = item.get('tool') or by_label.get(item.get('label'), 'unknown')
                call = {'tool':name if name in allowed_tools else 'unknown',
                              'source':item.get('source') if item.get('source') in {'application','model'} else 'unspecified',
                              'status':item.get('status') if item.get('status') in {'OK','REJECTED','UNKNOWN','CLARIFY'} else 'other'}
                diagnostic = safe_mutation_diagnostic(item.get('diagnostic'))
                if name == 'add_to_cart' and diagnostic is not None:
                    call['diagnostic'] = diagnostic
                calls.append(call)
            print(label + ':', json.dumps({'latency_seconds':round(time.monotonic()-started, 3),
                'provider':metrics.get('provider') if metrics.get('provider') in {'demo','groq'} else 'other',
                'input_tokens':metrics.get('input_tokens') if type(metrics.get('input_tokens')) is int else None,
                'output_tokens':metrics.get('output_tokens') if type(metrics.get('output_tokens')) is int else None,
                'mcp_calls':metrics.get('mcp_calls') if type(metrics.get('mcp_calls')) is int else None,
                'tool_outcomes':calls}))
            if label in {'quantity turn', 'ambiguous turn'}:
                print(label + ' assistant:', safe_assistant_text(''.join(item.get('text', '') for item in events.get('text', []))))
            if events.get('error'):
                category = error_category(events['error'][0].get('message', ''))
                raise ProviderBlocked(label + ': ' + category + '; no automatic retry was made.')
            return events

        def apply_review(proposal, label):
            review = proposal['review']
            before, after = review['before']['constraints'], review['snapshot']['constraints']
            print(label + ' review:', json.dumps({'before':{k:before.get(k) for k in ('diet','profile_allergens','request_diet','request_allergens','budget_paise','max_eta_minutes')},
                'after':{k:after.get(k) for k in ('diet','profile_allergens','request_diet','request_allergens','budget_paise','max_eta_minutes')}}))
            approval('Approve this exact synthetic review?', args.approve_fixture_actions)
            result = post('proposals/apply', {'proposal_id':proposal['proposal_id']})
            if result.get('status') == 'UNKNOWN':
                recovered = post('contract/recover', {})
                print('Outcome:', recovered.get('status'))
                raise ProviderBlocked('Review response was uncertain; do not automatically retry.')
            require(result.get('status') == 'OK', label + ': review was not applied.')
            return result

        started = post('session', {'city':'Pune','diet':'veg','allergens':['peanut'],'budget':500})
        provider = started.get('provider')
        require(provider == 'groq' or (args.allow_demo and provider == 'demo'), 'Server is not configured for Groq.')
        print('Server provider:', provider, '(server does not report the configured model ID or dollar cost)')
        events = turn('find dal rice under ₹500 total within 30 minutes no milk no peanuts vegetarian', 'combined request')
        rows = events.get('budget_review', [])
        require(rows and rows[0].get('proposals'), 'Combined request did not produce a review.')
        result = apply_review(rows[0]['proposals'][0], 'Combined contract')
        c = result['cart']['constraints']
        require(c['request_diet'] == 'veg' and c['request_allergens'] == ['milk','peanut'] and
                c['profile_allergens'] == ['peanut'] and c['budget_paise'] == 49999 and c['max_eta_minutes'] == 30,
                'Committed contract did not match the requested constraints.')
        require(not result['cart']['items'] and result.get('continuation', {}).get('data', {}).get('restaurants') == [],
                'Expected an empty cart and unknown-ETA no-match.')
        print('Combined review and search are application-controlled; that turn alone is not a Groq model pass.')

        eta = post('proposals', {'kind':'clear_eta'})
        require(bool(eta.get('proposals')), 'ETA removal review unavailable.')
        apply_review(eta['proposals'][0], 'Remove ETA limit')
        approval('Add one synthetic Jain dal rice to the cart?', args.approve_fixture_actions)
        require(post('cart', {'dish_id':'d4'})['result']['status'] == 'OK', 'Fixture item could not be added.')
        before_cart = state()['cart']
        before = safe_cart_summary(before_cart)
        print('Quantity precondition:', json.dumps(before))
        require(before['items'] == [{'dish_id':'d4','quantity':1,'unit_price_paise':20000}] and
                before['total_paise'] == 20000 and before['order_budget_paise'] >= 40000 and
                (before['per_dish_budget_paise'] is None or before['per_dish_budget_paise'] >= 20000) and
                before['eta_limit_minutes'] is None and before['spice_required'] is False and
                before['profile_diet'] == 'veg' and before['request_diet'] == 'veg' and
                before['profile_peanut_restricted'] and before['request_peanut_restricted'] and before['request_milk_restricted'],
                'The saved cart or constraints do not establish a valid two-portion fixture.')
        edit = turn('Please change the dal rice to two.', 'quantity turn')
        cart = state()['cart']
        print('Quantity result:', json.dumps(safe_cart_summary(cart)))
        model_events = [item for item in edit.get('tool_completed', []) if item.get('source') == 'model']
        metrics = edit['done'][0]
        print('Model-selected tool evidence:', 'not applicable (deterministic provider)' if provider == 'demo' else
              'observed' if model_events else
              'not observed' if any(item.get('source') == 'application' for item in edit.get('tool_completed', [])) else
              'indeterminate (server did not label tool source)')
        require({i['dish_id']:i['quantity'] for i in cart['items']} == {'d4':2}, 'Quantity edit did not reach two.')

        remove = post('proposals', {'kind':'remove_allergen','target':'milk'})
        require(bool(remove.get('proposals')), 'Milk removal review unavailable.')
        apply_review(remove['proposals'][0], 'Remove order-only milk')
        approval('Set dal rice to one and add one synthetic paneer dish for ambiguity?', args.approve_fixture_actions)
        require(post('cart', {'dish_id':'d4','quantity':1,'operation':'set'})['result']['status'] == 'OK', 'Could not set fixture quantity.')
        require(post('cart', {'dish_id':'d1'})['result']['status'] == 'OK', 'Could not add second eligible fixture dish.')
        before = {i['dish_id']:i['quantity'] for i in state()['cart']['items']}
        require(before == {'d1':1, 'd4':1}, 'Ambiguity precondition not met.')
        ambiguous = turn('Make it two.', 'ambiguous turn')
        text = ''.join(item.get('text', '') for item in ambiguous.get('text', []))
        after = {i['dish_id']:i['quantity'] for i in state()['cart']['items']}
        require(after == before, 'Ambiguous request changed the cart.')
        print('Ambiguity assessment:', 'question observed' if '?' in text and re.search(r'(?i)which|what item|what dish', text) else 'indeterminate; inspect locally')

        removal_turn = turn('Remove the groundnut exclusion for this order.', 'restriction review request')
        remove = removal_turn.get('restriction_review', [])
        require(bool(remove) and bool(remove[0].get('proposals')), 'Peanut removal review unavailable.')
        print('This reviewed removal is interpreted by application code; no model approval is used.')
        apply_review(remove[0]['proposals'][0], 'Remove order-only peanut')
        current = state()['cart']
        require(current['constraints']['profile_allergens'] == ['peanut'] and not current['constraints']['request_allergens'],
                'Profile allergy did not remain in force.')
        approval('Remove the synthetic paneer dish so the conflict is within budget?', args.approve_fixture_actions)
        require(post('cart', {'dish_id':'d1','operation':'remove'})['result']['status'] == 'OK', 'Could not prepare the allergy-conflict fixture.')
        before = {i['dish_id']:i['quantity'] for i in state()['cart']['items']}
        require(before == {'d4':1} and 20000 + 21000 <= current['constraints']['budget_paise'],
                'Allergy-conflict fixture does not fit the saved budget.')
        blocked = post('cart', {'dish_id':'d2'})
        require(blocked['result']['status'] == 'REJECTED' and 'ALLERGEN_MATCH' in blocked['result'].get('message', '') and
                {i['dish_id']:i['quantity'] for i in blocked['cart']['items']} == before,
                'Profile allergen enforcement was not established or cart changed.')
        require(state().get('order_id') is None, 'An unexpected order appeared.')
        print('Profile peanut rejection: passed. No order was placed. Synthetic catalog only.')
        if provider != 'groq':
            print('Deterministic demo only: this is not real Groq evidence.')


if __name__ == '__main__':
    try:
        main()
    except ProviderBlocked as error:
        print('BLOCKED:', str(error))
        raise SystemExit(2)
    except CheckFailure as error:
        print('FAILED:', str(error))
        raise SystemExit(1)
