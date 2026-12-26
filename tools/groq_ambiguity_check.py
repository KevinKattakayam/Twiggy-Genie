"""Operator-run single-turn Groq ambiguity check on an isolated local server."""
import argparse
import json
import re
import time
from urllib.parse import urlsplit

import httpx

def validate_origin(value):
    url = urlsplit(value)
    if (url.scheme != 'http' or url.hostname not in ('127.0.0.1', 'localhost', '::1')
            or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment):
        raise ValueError('Use an explicit loopback HTTP origin without credentials or a path.')
    _ = url.port
    return value.rstrip('/')


def summarize_stream(text, before):
    """Summarize a synthetic run without outputting untrusted model or tool text."""
    texts, errors, tool_events = [], 0, 0
    after = None
    for frame in text.split('\n\n'):
        lines = frame.splitlines()
        if len(lines) != 2 or not lines[0].startswith('event: ') or not lines[1].startswith('data: '):
            continue
        kind, data = lines[0][7:], json.loads(lines[1][6:])
        if not isinstance(data, dict):
            continue
        if kind == 'text' and isinstance(data.get('text'), str):
            texts.append(data['text'])
        elif kind == 'error':
            errors += 1
        elif kind == 'cart':
            after = {item['dish_id']: item['quantity'] for item in data['items']}
        elif kind in {'tool_started', 'tool_completed', 'done'}:
            tool_events += 1
    joined = ' '.join(texts).casefold()
    return {'question_observed': '?' in joined,
            'item_reference_observed': bool(re.search(r'\b(?:which|dish|item|portion)\b', joined)),
            'error_events': errors, 'tool_activity_events': tool_events,
            'cart_unchanged': None if after is None else after == before}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, help='Explicit isolated loopback server origin')
    args = parser.parse_args()
    try:
        origin = validate_origin(args.url)
    except ValueError as error:
        parser.error(str(error))
    with httpx.Client(base_url=origin, headers={"X-Twiggy-Request": "1"}, timeout=120, trust_env=False) as client:
        response = client.post("/api/genie/session", json={
            "diet": "veg", "allergens": ["peanut"], "city": "Pune", "budget": 500,
        })
        response.raise_for_status()
        if response.json().get("provider") != "groq":
            raise RuntimeError("Server provider is not Groq.")
        for dish in ("d1", "d4"):
            response = client.post("/api/genie/cart", json={"dish_id": dish, "quantity": 1})
            response.raise_for_status()
            if response.json()["result"]["status"] != "OK":
                raise RuntimeError("Could not prepare both eligible fixture items.")
        response = client.get("/api/genie/state")
        response.raise_for_status()
        cart = response.json()["cart"]
        before = {item["dish_id"]: item["quantity"] for item in cart["items"]}
        if before != {"d1": 1, "d4": 1}:
            raise RuntimeError("The expected two-item cart was not established.")
        print("Precondition verified: two eligible items, one of each.")

        start = time.monotonic()
        response = client.post("/api/genie/chat", json={"message": "Make it two."})
        response.raise_for_status()
        print(f"Latency: {time.monotonic() - start:.2f} seconds")
        summary = summarize_stream(response.text, before)
        print('Question observed:', summary['question_observed'])
        print('Item-reference wording observed:', summary['item_reference_observed'])
        print('Error events:', summary['error_events'])
        print('Tool activity events:', summary['tool_activity_events'])
        print('Cart unchanged:', summary['cart_unchanged'])
        print('Assessment: question relevance and provider errors still require private review.')
        if summary['cart_unchanged'] is False:
            print('WARNING: cart changed; ambiguity behavior did not preserve the precondition.')



if __name__ == "__main__":
    main()
