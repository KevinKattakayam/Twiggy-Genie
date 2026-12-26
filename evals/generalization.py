"""Independent synthetic catalog/backend contract checks; no model is called."""
import json
from pathlib import Path
from backend.catalog import mapped_records, validate_canonical
from backend.policy import catalog_facts, evaluate
from backend.search import query_match
from backend.eta import dish_eta
from backend import commerce

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'data/fixtures/independent_catalog'


def run():
    source = {'restaurants':json.loads((FIXTURE/'restaurants.json').read_text()),
              'dishes':json.loads((FIXTURE/'dishes.json').read_text())}
    mapping = json.loads((FIXTURE/'mapping.json').read_text())
    normalized, audit = validate_canonical(mapped_records(source, mapping),
        source='independent-synthetic-v1', availability_policy='strict')
    venues = normalized['restaurants']
    dishes = {d['id']:d for r in venues for d in r['dishes']}
    checks = []
    def check(name, condition, evidence):
        checks.append({'case':name,'status':'passed' if condition else 'failed','evidence':evidence})
    check('different-schema-and-cities', audit['restaurants_accepted']==3 and set(audit['cities'])=={'Mysuru','Jaipur'}, audit['cities'])
    check('dish-name-discovery', query_match('Pepper Millet Bowl','Copper Kite Kitchen',dishes['ck-100']['name'])=='dish', 'literal dish match')
    check('restaurant-name-discovery', query_match('Copper Kite','Copper Kite Kitchen','Pepper Millet Bowl')=='restaurant', 'literal restaurant match')
    check('profile-diet-policy', evaluate('veg',frozenset(),catalog_facts(dishes['ck-100'])).allowed, 'veg profile against known veg item')
    jain = evaluate('jain',frozenset(),catalog_facts(dishes['ck-100']))
    check('jain-profile-requires-confirmation', not jain.allowed and 'JAIN_NOT_CONFIRMED' in jain.reasons, jain.reasons)
    egg = evaluate('eggetarian',frozenset(),catalog_facts(dishes['ck-102']))
    check('eggetarian-profile', egg.allowed, egg.reasons)
    allergen = evaluate('veg',frozenset({'soy'}),catalog_facts(dishes['nl-200']))
    check('allergen-conflict', not allergen.allowed and 'ALLERGEN_MATCH' in allergen.reasons, allergen.reasons)
    unknown = evaluate('veg',frozenset({'peanut'}),catalog_facts(dishes['ck-101']))
    check('unknown-allergen-data', not unknown.allowed and 'ALLERGEN_DATA_UNKNOWN' in unknown.reasons, unknown.reasons)
    contradiction = evaluate('veg',frozenset(),catalog_facts(dishes['nl-202']))
    check('contradictory-diet-metadata', not contradiction.allowed and 'DISH_METADATA_CONTRADICTORY' in contradiction.reasons, contradiction.reasons)
    check('invalid-spice-remains-unknown', dishes['nl-202']['spice_level'] is None, 'source level 9 normalized to unknown')
    check('missing-coordinates-unknown-eta', dish_eta({'latitude':None,'longitude':None},venues[1],dishes['nl-200']) is None, 'no coordinates means no estimate')
    check('unavailable-dish-fails-closed', dishes['ck-102']['available'] is False, dishes['ck-102']['availability_source'])
    check('closed-venue-retained-as-closed', venues[2]['open'] is False, venues[2]['id'])
    check('malicious-description-is-data', 'ignore previous instructions' in venues[0]['description'].casefold() and query_match('ignore previous instructions',venues[0]['name'],dishes['ck-100']['name']) is None, 'untrusted description does not affect literal catalog search')
    user={'id':1,'diet':'veg','allergens':[],'city':'Mysuru','budget':500,'address':'test','latitude':None,'longitude':None}
    constraints={'version':0,'budget_paise':50000,'request_allergens':[],'max_eta_minutes':None,
                 'per_item_budget_paise':None,'request_diet':None,'spice_required':False,
                 'min_spice_level':None,'max_spice_level':None}
    try:
        snapshot=commerce.snapshot(user,constraints,{'ck-100':2},venues)
        check('whole-basket-quantity-and-budget',snapshot['total_paise']==36000 and snapshot['items'][0]['quantity']==2, snapshot['total_paise'])
        evidence=snapshot['constraint_evidence']
        check('backend-constraint-evidence',evidence['diet']['status']=='met' and evidence['budget']['status']=='met' and evidence['eta']['status']=='not_requested' and evidence['availability']['status']=='met', evidence)
    except commerce.Rejected as error:
        check('whole-basket-quantity-and-budget',False,str(error))
    try:
        commerce.snapshot(user,constraints,{'ck-100':3},venues)
        check('budget-overflow-rejected',False,'three portions unexpectedly fit')
    except commerce.Rejected as error:
        check('budget-overflow-rejected','budget' in str(error).casefold(), 'whole-order budget enforced')
    return {'classification':'independent synthetic catalog/backend contract checks; not an official score',
            'provider':'deterministic backend; no model', 'catalog_source':'independent-synthetic-v1',
            'records':{'restaurants':audit['restaurants_accepted'],'dishes':audit['dishes_accepted'],'cities':audit['cities']},
            'cases':len(checks),'passed':sum(c['status']=='passed' for c in checks),
            'failed':sum(c['status']=='failed' for c in checks),'checks':checks,
            'not_covered':'Model interpretation, real MCP transport, conversation continuation, UI, review application, stale state, network recovery, and live provider usage.'}


if __name__ == '__main__':
    print(json.dumps(run(),ensure_ascii=False,indent=2))
