"""Validate synthetic provider-output fixtures against canonical safety rules.

This is NOT a model evaluation. It does not call a provider, execute customer
requests, preserve conversation state or measure semantic interpretation,
latency, task success, constraint-violation rate or cost. It verifies deterministic
review gating, structured data and account restriction composition only.
"""
from hashlib import sha256
from pathlib import Path
from backend import multilingual_draft, request_intelligence
from evals.multilingual_corpus_v7 import DEVELOPMENT
from evals.multilingual_holdout_v7 import HELD_OUT


def validate_pair(case):
    if len(case['english'])!=2 or len(case['hinglish'])!=2 or len(case['expected'])!=2:
        raise AssertionError('Fixture must have two turns per language')
    outputs=[]
    for language in ('english','hinglish'):
        states=[]
        for index,(turn,(expected,unresolved)) in enumerate(zip(case[language],case['expected']),1):
            result=multilingual_draft.review_draft(turn['message'],turn['proposal'],revision=index)
            if result['status']!='REVIEW_REQUIRED' or result['authorization']!='NOT_GRANTED':
                raise AssertionError('Interpretation unexpectedly grants authority')
            state=request_intelligence.RequestState.model_validate(result['state'])
            actual={item.field:item.value for item in state.requirements}
            if actual!=expected or set(state.unresolved)!=(set(unresolved)|{'interpretation_review'}):
                raise AssertionError('Canonical output or unresolved review mismatch')
            if any(item.review!='unreviewed' or item.scope!='request' for item in state.requirements):
                raise AssertionError('Interpretation bypassed review')
            # The fixed account policy is deliberately stricter than some
            # proposed items; account allergens and diet must never disappear.
            composed=request_intelligence.compose({'diet':'jain','allergens':['sesame'],'budget':500}, {}, state)
            if 'sesame' not in composed['allergens'] or 'jain' not in composed['diet_requirements']:
                raise AssertionError('Account restriction was lost')
            if composed['status']=='READY':raise AssertionError('Unreviewed output became actionable')
            states.append(result['state'])
        outputs.append(states)
    if outputs[0]!=outputs[1]:raise AssertionError('Equivalent provider fixtures diverged')
    return 4


def summary():
    if len(DEVELOPMENT)!=12 or len(HELD_OUT)!=4:
        raise AssertionError('Fixture inventory changed')
    pairs=DEVELOPMENT+HELD_OUT
    if len({item['id'] for item in pairs})!=len(pairs):raise AssertionError('Duplicate pair identity')
    dev_messages={turn['message'] for case in DEVELOPMENT for language in ('english','hinglish') for turn in case[language]}
    held_messages={turn['message'] for case in HELD_OUT for language in ('english','hinglish') for turn in case[language]}
    if dev_messages & held_messages:raise AssertionError('Held-out message overlaps development')
    results={}
    for name,cases in (('development',DEVELOPMENT),('held_out',HELD_OUT)):
        checked=sum(validate_pair(case) for case in cases)
        results[name]={'conversation_pairs':len(cases),'conversations':2*len(cases),'provider_fixture_turns':checked}
    return results


def main():
    base=Path(__file__).parent
    result=summary()
    for name in ('multilingual_corpus_v7.py','multilingual_holdout_v7.py'):
        print('sha256',name,sha256((base/name).read_bytes()).hexdigest())
    print('deterministic_fixture_validation',result)
    print('scope: manually supplied provider proposals; no model, task-success, latency or cost evaluation')

if __name__=='__main__':main()
