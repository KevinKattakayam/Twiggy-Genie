"""Executable synthetic receipt validation; not a representative accuracy study."""
from copy import deepcopy
from backend import decision_receipt
from evals.receipt_reference_26 import check


def cases():
    payload={'version':1,'decision_type':'MEAL_ALLOCATION','owner':17,'intent_revision':3,'state_fingerprint':'invented-state',
      'policy':{'diet':'veg','allergens':['peanut'],'budget':10,'city':'Vedar'},
      'constraints':{'request_allergens':[],'budget_paise':900,'max_eta_minutes':None,'request_diet':None},
      'slots':[{'id':'lunch','quantity':2,'requirements':{},'locked':False}],
      'assignment':{'lunch':'cedar'},'catalog_evidence':[{'id':'grove','city':'Vedar','open':True,'dishes':[
      {'id':'cedar','kind':'veg','jain_friendly':True,'allergens':[],'available':True,'price_paise':300,'spice_level':3}]}],
      'food_subtotal_paise':600}
    edits=[('baseline',lambda p:None),('quantity',lambda p:p['slots'][0].update(quantity=3)),
      ('price',lambda p:p['catalog_evidence'][0]['dishes'][0].update(price_paise=350)),
      ('subtotal',lambda p:p.update(food_subtotal_paise=599)),
      ('shared_budget',lambda p:p['constraints'].update(budget_paise=500)),
      ('scoped_budget',lambda p:p['slots'][0]['requirements'].update(budget_paise=550)),
      ('allergen_conflict',lambda p:p['catalog_evidence'][0]['dishes'][0].update(allergens=['peanut'])),
      ('unknown_allergen',lambda p:p['catalog_evidence'][0]['dishes'][0].update(allergens=None)),
      ('unknown_price',lambda p:p['catalog_evidence'][0]['dishes'][0].update(price_paise=None)),
      ('diet_conflict',lambda p:p['catalog_evidence'][0]['dishes'][0].update(kind='meat',jain_friendly=False)),
      ('jain_unknown',lambda p:(p['policy'].update(diet='jain'),p['catalog_evidence'][0]['dishes'][0].update(jain_friendly=None))),
      ('spice_conflict',lambda p:p['slots'][0]['requirements'].update(min_spice_level=4)),
      ('spice_unknown',lambda p:(p['slots'][0]['requirements'].update(max_spice_level=4),p['catalog_evidence'][0]['dishes'][0].update(spice_level=None))),
      ('locked_conflict',lambda p:p['slots'][0].update(locked=True,dish_id='other')),
      ('missing_identity',lambda p:p['assignment'].update(lunch='missing')),
      ('duplicate_identity',lambda p:p['catalog_evidence'][0]['dishes'].append(deepcopy(p['catalog_evidence'][0]['dishes'][0])))]
    for name,edit in edits:
        item=deepcopy(payload);edit(item);yield name,item


def main():
    from collections import Counter
    counts=Counter(); mismatches=[]
    mapping={'VERIFIED_AGAINST_CAPTURED_EVIDENCE':'CONSISTENT','INCONSISTENT_DECISION':'INCONSISTENT',
             'INCONSISTENT_EVIDENCE':'INCONSISTENT','UNKNOWN_EVIDENCE':'UNKNOWN'}
    for name,payload in cases():
        expected=check(payload); receipt={'payload':payload,'sha256':decision_receipt.digest(payload)}
        actual=decision_receipt.verify(receipt,17)['status']; observed=mapping.get(actual,'UNSUPPORTED')
        counts[expected]+=1
        if expected!=observed:mismatches.append((name,expected,actual))
    print({'suite':'invented-one-slot-receipts-v1','cases':sum(counts.values()),'reference':dict(counts),
           'agreement':sum(counts.values())-len(mismatches),'mismatches':mismatches,
           'scope':'captured selected evidence; shared and scoped budgets; no authenticity claim'})
    return bool(mismatches)

if __name__=='__main__':raise SystemExit(main())
