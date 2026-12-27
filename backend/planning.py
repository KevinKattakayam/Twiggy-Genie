"""Bounded, read-only proposals using the commerce snapshot as authority.

This module does not mutate a cart and is not exposed as an MCP tool.
"""
from itertools import product
import heapq
from math import prod
import re
from collections import Counter

from backend import commerce
from backend.policy import catalog_facts, evaluate, valid_price
from backend.search import query_match, rating_matches


def _catalog_index(restaurants):
    counts=Counter(dish['id'] for restaurant in restaurants for dish in restaurant['dishes'])
    return {dish['id']: (restaurant, dish) for restaurant in restaurants for dish in restaurant['dishes']
            if counts[dish['id']] == 1}


def _numeric_spice_bound(constraints):
    return constraints.get('min_spice_level') is not None or constraints.get('max_spice_level') is not None


def _known_spice(dish):
    value = dish.get('spice_level') if isinstance(dish, dict) else None
    return type(value) is int and 1 <= value <= 5


def _comparison(old, new):
    """Rank only recorded facts; shared words are literal, not food semantics."""
    if old is None or new is None:
        return (0, 0, 0, 0, 0, 0, 0), {'shared_words':[], 'same_restaurant':False, 'same_cuisine':False, 'unit_price_change_paise':None}
    old_r, old_d = old
    new_r, new_d = new
    def words(dish):
        name = dish.get('name')
        if not isinstance(name, str): return set()
        return {w for w in re.findall(r'[^\W\d_]+', name[:200].casefold()) if len(w) >= 3 and w not in {'the', 'and', 'with'}}
    shared = sorted(words(old_d) & words(new_d))[:10]
    same_restaurant = old_r.get('id') == new_r.get('id')
    old_cuisine, new_cuisine = old_r.get('cuisine'), new_r.get('cuisine')
    same_cuisine = bool(isinstance(old_cuisine, str) and old_cuisine.strip() and isinstance(new_cuisine, str)
                        and old_cuisine.casefold() == new_cuisine.casefold())
    old_price, new_price = old_d.get('price_paise'), new_d.get('price_paise')
    price_change = new_price - old_price if type(old_price) is int and type(new_price) is int and old_price >= 0 and new_price >= 0 else None
    old_spice, new_spice = old_d.get('spice_level'), new_d.get('spice_level')
    known_spice = (type(old_spice) is int and 1 <= old_spice <= 5 and type(new_spice) is int and 1 <= new_spice <= 5)
    score = (len(shared), int(same_restaurant), int(same_cuisine), int(known_spice),
             -abs(new_spice-old_spice) if known_spice else 0, int(price_change is not None),
             -abs(price_change) if price_change is not None else 0)
    facts = {'shared_words':shared, 'same_restaurant':same_restaurant, 'same_cuisine':same_cuisine,
             'unit_price_change_paise':price_change}
    if known_spice:
        facts['original_spice_level'] = old_spice
        facts['replacement_spice_level'] = new_spice
    return score, facts


def repair_comparisons(original, proposed, restaurants):
    """Compare each added dish to its strongest recorded removed-dish match.

    Comparisons are independent hints, not an inferred ingredient mapping.
    Quantity-change minimization remains the primary planner objective.
    """
    indexed = _catalog_index(restaurants)
    removed = sorted(d for d, qty in original.items() if qty > proposed.get(d, 0))
    added = sorted(d for d, qty in proposed.items() if qty > original.get(d, 0))
    total = [0] * 7
    evidence = []
    for dish_id in added:
        best = None
        for old_id in removed:
            score, facts = _comparison(indexed.get(old_id), indexed.get(dish_id))
            if best is None or score > best[0]:
                best = (score, old_id, facts)
        if best is None:
            score, facts = _comparison(None, indexed.get(dish_id))
            best = (score, None, facts)
        quantity = proposed[dish_id] - original.get(dish_id, 0)
        for i, value in enumerate(best[0]): total[i] += value * quantity
        evidence.append({'original_dish_id':best[1], 'replacement_dish_id':dish_id,
                         'quantity_added':quantity, **best[2]})
    return tuple(total), evidence


def order_repair_candidates(choices, original, restaurants):
    """Prioritize the bounded candidate list by its best original comparison."""
    indexed = _catalog_index(restaurants)
    original_ids = sorted(original)
    def key(choice):
        scores = [_comparison(indexed.get(old), indexed.get(choice['id']))[0] for old in original_ids]
        score = max(scores, default=(0, 0, 0, 0, 0, 0, 0))
        return tuple(-n for n in score) + (choice['id'],)
    return sorted(choices, key=key)


class _HybridSearch:
    """Bounded best-first or exact depth-first food-budget branch search.

    Zero is used as a lower bound for unknown, invalid or ambiguous prices.
    A branch is eliminated only when its proven nonnegative subtotal lower
    bound exceeds the authoritative food budget. No preference pruning occurs.
    """
    def __init__(self, slots, quantities, indexed, occurrences, budget, limit, original=None):
        self.slots=slots; self.quantities=quantities; self.budget=budget; self.limit=limit
        self.space=prod(len(slot) for slot in slots)
        self.exact=self.space<=limit; self.visited=0; self.pruned=0; self.expanded=0
        self.stop_reason=None; self.max_nodes=max(50,limit*5); self.max_frontier=20000
        self.costs=[]
        for options,quantity in zip(slots,quantities):
            self.costs.append({key:(indexed[key]['price_paise']*quantity if occurrences.get(key)==1 and valid_price(indexed[key]) else 0) for key in options})
        self.suffix=[0]*(len(slots)+1)
        self.changes=[{key:(quantity if original is not None and key != original[index] else 0)
                       for key in options} for index,(options,quantity) in enumerate(zip(slots,quantities))]
        self.change_suffix=[0]*(len(slots)+1)
        for index in range(len(slots)-1,-1,-1):
            self.suffix[index]=self.suffix[index+1]+min(self.costs[index].values())
            self.change_suffix[index]=self.change_suffix[index+1]+min(self.changes[index].values())

    def choices(self):
        # In bounded repair, explore the fewest disturbed portions first,
        # then the cheapest known lower bound among equally disruptive paths.
        frontier=[(self.change_suffix[0],self.suffix[0],(),0,0,0)]
        while frontier:
            if not self.exact and self.expanded>=self.max_nodes:
                self.stop_reason='NODE_BUDGET_REACHED'; return
            if not self.exact and self.visited>=self.limit:
                self.stop_reason='SEARCH_BUDGET_REACHED'; return
            _,bound,prefix,depth,known,changed=(frontier.pop() if self.exact else heapq.heappop(frontier))
            self.expanded+=1
            if self.budget is not None and bound>self.budget:
                self.pruned+=prod(len(slot) for slot in self.slots[depth:]);continue
            if depth==len(self.slots):
                self.visited+=1;yield prefix;continue
            options=self.slots[depth]
            if not self.exact and len(frontier)+len(options)>self.max_frontier:
                self.stop_reason='FRONTIER_BUDGET_REACHED';return
            children=[]
            for key in options:
                total=known+self.costs[depth][key]
                delta=changed+self.changes[depth][key]
                children.append((delta+self.change_suffix[depth+1],total+self.suffix[depth+1],
                                 prefix+(key,),depth+1,total,delta))
            if self.exact: frontier.extend(reversed(children))
            else:
                for child in children: heapq.heappush(frontier,child)
        self.stop_reason='DECLARED_SPACE_EXHAUSTED'


def plan_basket(user, constraints, restaurants, slots, *, max_combinations=1000, original=None, quantities=None, slot_validator=None, original_assignment=None, original_quantities=None, return_alternatives=False, return_pareto=False, max_frontier_options=20, hybrid=False, max_slots=4, multiple_restaurants=False):
    """Find a same-restaurant basket for explicit lists of dish IDs.

    Every combination is checked by commerce.snapshot. The search stops at
    max_combinations. Missing policy/ETA facts make an unsuccessful search
    unknown rather than an infeasibility claim.
    """
    if (type(max_slots) is not int or max_slots not in (4,20) or (max_slots>4 and slot_validator is None)
            or not isinstance(slots, list) or not 1 <= len(slots) <= max_slots
            or type(max_combinations) is not int or not 1 <= max_combinations <= 1000
            or type(max_frontier_options) is not int or not 1<=max_frontier_options<=1000
            or (return_pareto and (not return_alternatives or original is None or original_assignment is None or slot_validator is None))
            or (original_assignment is not None and (not isinstance(original_assignment,(list,tuple))
                or len(original_assignment)!=len(slots)))
            or any(not isinstance(slot, list) or not 1 <= len(slot) <= (
                       21 if original_assignment is not None and original_assignment[index] in slot else 20)
                   or any(not isinstance(dish_id, str) or not dish_id for dish_id in slot)
                   for index,slot in enumerate(slots))):
        raise ValueError('Supply nonempty slots within the authorized capacity, each with at most 20 dish IDs.')
    if type(hybrid) is not bool or type(multiple_restaurants) is not bool or (multiple_restaurants and slot_validator is None): raise ValueError('Invalid solver policy.')
    slots = [sorted(set(slot)) for slot in slots]
    if quantities is None: quantities = [1] * len(slots)
    if (not isinstance(quantities,list) or len(quantities)!=len(slots)
            or any(type(q) is not int or not 1 <= q <= 20 for q in quantities) or sum(quantities)>20):
        raise ValueError('Supply one valid quantity per slot, with at most 20 portions in total.')
    indexed = {dish['id']: dish for restaurant in restaurants for dish in restaurant['dishes']}
    restrictions = frozenset(user['allergens'] + constraints['request_allergens'])
    numeric_spice = _numeric_spice_bound(constraints)
    unknown = bool(constraints.get('spice_required'))
    best = None
    winners = {}
    frontier=[]
    if original_quantities is None: original_quantities=quantities
    if len(original_quantities)!=len(quantities) or any(type(q) is not int or q<1 or q>20 for q in original_quantities):
        raise ValueError('Invalid accepted slot quantities.')
    checked = 0
    pruned = 0
    verified_feasible = 0
    conflicts = Counter()
    # A known nonnegative food subtotal above the whole-food limit cannot
    # become feasible. This applies to a complete combination only; it is not
    # preference or Pareto pruning. Missing, duplicated or invalid prices are
    # never pruned and remain subject to the ordinary verifier.
    occurrences=Counter(dish['id'] for restaurant in restaurants for dish in restaurant['dishes'])
    effective_budget=constraints.get('budget_paise')
    if effective_budget is None and type(user.get('budget')) is int:
        effective_budget=user['budget']*100
    if type(effective_budget) is not int or effective_budget<0: effective_budget=None
    declared_space=prod(len(slot) for slot in slots)
    search=_HybridSearch(slots,quantities,indexed,occurrences,effective_budget,max_combinations,original_assignment) if hybrid else None
    choices=search.choices() if search else product(*slots)
    for choice in choices:
        if not hybrid and checked >= max_combinations:
            break
        checked += 1
        if (not hybrid and return_pareto and effective_budget is not None and all(
                occurrences.get(dish_id)==1 and valid_price(indexed.get(dish_id)) for dish_id in choice)):
            subtotal=sum(indexed[dish_id]['price_paise']*quantity for dish_id,quantity in zip(choice,quantities))
            if subtotal>effective_budget:
                pruned+=1;conflicts['budget']+=1;continue
        if slot_validator is not None:
            verified = slot_validator(choice)
            if verified['status'] != 'VERIFIED':
                if verified['status']=='UNKNOWN': unknown = True
                reasons=verified.get('reasons',[])
                category=('budget' if 'budget' in reasons else 'eta_unknown' if 'eta_unknown' in reasons else
                          'eta_limit' if 'eta_limit' in reasons else 'restaurant_intersection' if 'restaurant_intersection' in reasons else
                          'availability' if 'availability' in reasons else 'slot_requirements')
                conflicts[category] += 1
                continue
        items = {}
        for dish_id, quantity in zip(choice, quantities):
            items[dish_id] = items.get(dish_id, 0) + quantity
        for dish_id in items:
            dish = indexed.get(dish_id)
            if numeric_spice and not _known_spice(dish):
                unknown = True
            if dish is not None:
                if not valid_price(dish):
                    unknown = True
                verdict = evaluate(user['diet'], restrictions, catalog_facts(dish))
                order_verdict = evaluate(constraints['request_diet'], restrictions, catalog_facts(dish)) if constraints.get('request_diet') else verdict
                if any(reason in {'ALLERGEN_DATA_UNKNOWN', 'DISH_DIET_UNKNOWN', 'JAIN_NOT_CONFIRMED'}
                       for reason in verdict.reasons + order_verdict.reasons):
                    unknown = True
        try:
            if multiple_restaurants:
                from backend import group_multi_snapshot
                snapshot = group_multi_snapshot.snapshot(user,constraints,items,restaurants)
            else:snapshot = commerce.snapshot(user, constraints, items, restaurants)
        except commerce.Rejected as error:
            message = str(error)
            if 'ETA is unavailable' in message:
                unknown = True
                conflicts['eta_unknown'] += 1
            elif 'Estimated delivery exceeds' in message:
                conflicts['eta_limit'] += 1
            elif 'budget' in message.casefold():
                conflicts['budget'] += 1
            elif 'one restaurant' in message:
                conflicts['restaurant_intersection'] += 1
            elif 'unavailable' in message or 'no longer available' in message:
                conflicts['availability'] += 1
            elif 'dietary restrictions' in message:
                conflicts['diet_or_allergen'] += 1
            elif 'spice' in message.casefold():
                conflicts['spice'] += 1
            else:
                conflicts['other'] += 1
            continue
        if slot_validator is not None:
            verified_feasible+=1
        changes = sum(abs(items.get(dish_id, 0) - (original or {}).get(dish_id, 0))
                      for dish_id in set(items) | set(original or {}))
        comparison, evidence = repair_comparisons(original, items, restaurants) if original is not None else ((0, 0, 0, 0, 0, 0, 0), [])
        slot_changes = sum(quantities[i] for i, dish in enumerate(choice) if original_assignment is not None and dish != original_assignment[i])
        rank = (slot_changes, changes if original is not None else 0, *(-value for value in comparison), snapshot['total_paise'], tuple(sorted(items.items())))
        if best is None or rank < best[0]:
            best = (rank, snapshot, evidence, list(choice))
        if return_alternatives and original is not None and original_assignment is not None:
            preserved=sum(min(q,items.get(dish_id,0)) for dish_id,q in original.items())
            preserved_assignments=sum(dish==original_assignment[i] for i,dish in enumerate(choice))
            preserved_assigned_quantities=sum(min(quantities[i],original_quantities[i])
                for i,dish in enumerate(choice) if dish==original_assignment[i])
            changed_assignments=len(choice)-preserved_assignments
            tie=tuple(choice)
            keys={'maximum_preserved_quantities':(-preserved,-preserved_assignments,snapshot['total_paise'],tie),
                  'fewest_changed_assignments':(changed_assignments,-preserved,snapshot['total_paise'],tie),
                  'lowest_known_subtotal':(snapshot['total_paise'],-preserved,changed_assignments,tie)}
            entry={'snapshot':snapshot,'repair_evidence':evidence,'slot_assignments':list(choice),
                   'preserved_quantities':preserved,'preserved_assignments':preserved_assignments,
                   'preserved_assigned_quantities':preserved_assigned_quantities,'changed_assignments':changed_assignments}
            if return_pareto:
                # Every component is minimized. Unknown objectives are not
                # invented: this slice compares portions, assignments and food
                # subtotal only. Equal vectors do not dominate one another.
                vector=(-preserved,-preserved_assignments,changed_assignments,snapshot['total_paise'])
                def dominates(a,b): return all(x<=y for x,y in zip(a,b)) and any(x<y for x,y in zip(a,b))
                if not any(dominates(other[0],vector) for other in frontier):
                    frontier=[other for other in frontier if not dominates(vector,other[0])]
                    frontier.append((vector,entry))
            if rank==best[0]: winners['existing_bounded_repair']=(rank,entry)
            for objective,key in keys.items():
                if objective not in winners or key<winners[objective][0]: winners[objective]=(key,entry)
    if search:
        pruned=search.pruned
        conflicts['budget']+=pruned
    complete = checked + (pruned if hybrid else 0) == declared_space
    contract={'version':1,'candidate_generation_policy':'caller_supplied_per_slot',
              'candidate_generation_complete':False,'candidate_counts':[len(slot) for slot in slots],
              'declared_search_space':declared_space,
              'solver_mode':(('EXACT_BRANCH_AND_BOUND' if search.exact else 'BOUNDED_BEST_FIRST') if search else ('EXACT_DECLARED_SPACE' if declared_space<=max_combinations else 'BOUNDED_ENUMERATION')),
              'search_budget':max_combinations,'explored_combinations':checked,
              'pruned_combinations':pruned,'pruning_rule':('partial_known_food_budget_lower_bound' if search else 'known_complete_combination_food_subtotal_exceeds_limit'),
              'expanded_nodes':search.expanded if search else None,
              'node_budget':search.max_nodes if search and not search.exact else None,
              'frontier_budget':search.max_frontier if search and not search.exact else None,
              'independently_verified_feasible_combinations':verified_feasible,
              'search_complete':complete,'unknown_facts_observed':unknown,
              'optimality_scope':'DECLARED_SPACE_ONLY' if complete and not unknown and slot_validator is not None else 'NOT_PROVEN',
              'unsupported_objectives':['preference_deviation','timing_impact'],
              'pareto_completeness':'NOT_REQUESTED',
              'termination_reason':('DECLARED_SPACE_EXHAUSTED' if complete else (search.stop_reason or 'SEARCH_BUDGET_REACHED') if search else 'SEARCH_BUDGET_REACHED')}
    if best is not None:
        result={'status': 'FEASIBLE', 'snapshot': best[1], 'repair_evidence':best[2], 'checked': checked, 'slot_assignments':best[3],
                'search_complete': complete, 'candidate_combinations':prod(len(slot) for slot in slots),
                'minimum_change_proven': complete and not unknown and original is not None}
        result['solver_contract']=contract
        if winners:
            alternatives=[]
            for objective in ('existing_bounded_repair','maximum_preserved_quantities','fewest_changed_assignments','lowest_known_subtotal'):
                entry=winners[objective][1]
                found=next((item for item in alternatives if item['slot_assignments']==entry['slot_assignments']),None)
                if found: found['objectives'].append(objective)
                else: alternatives.append({**entry,'objectives':[objective]})
            result['alternatives']=alternatives
        if return_pareto:
            ordered=sorted(frontier,key=lambda item:(item[0],tuple(item[1]['slot_assignments'])))
            truncated=len(ordered)>max_frontier_options
            contract['pareto_completeness']=('COMPLETE_WITHIN_DECLARED_SPACE' if complete and not unknown and not truncated else 'INCOMPLETE')
            result['pareto']={'status':('COMPLETE_PARETO_FRONTIER_WITHIN_DECLARED_SPACE'
                if complete and not unknown and not truncated else 'NONDOMINATED_DISCOVERED'),
                'candidate_generation_complete':False,'candidate_space':'supplied_slot_candidates',
                'solver_search_complete':complete,'unknown_feasibility_seen':unknown,
                'returned_truncated':truncated,'frontier_size_discovered':len(ordered),
                'objectives':['maximize_preserved_quantities','maximize_preserved_assignments',
                              'minimize_changed_assignments','minimize_known_subtotal'],
                'alternatives':[item[1] for item in ordered[:max_frontier_options]]}
        return result
    result={'status': 'INFEASIBLE' if complete and not unknown else 'UNKNOWN',
            'checked': checked, 'search_complete': complete,
            'conflicts':dict(sorted(conflicts.items())), 'missing_evidence':unknown,
            'candidate_combinations':prod(len(slot) for slot in slots)}
    result['solver_contract']=contract
    if return_pareto:
        contract['pareto_completeness']='EMPTY_PROVEN_WITHIN_DECLARED_SPACE' if complete and not unknown else 'INCOMPLETE'
        result['pareto']={'status':('PROVEN_INFEASIBLE_WITHIN_DECLARED_SPACE' if complete and not unknown
                                    else 'NO_VERIFIED_SOLUTION_FOUND'),
                          'candidate_generation_complete':False,'candidate_space':'supplied_slot_candidates',
                          'solver_search_complete':complete,'unknown_feasibility_seen':unknown,
                          'returned_truncated':False,'frontier_size_discovered':0,'alternatives':[]}
    return result


def single_limit_alternatives(user, constraints, restaurants, items, *, max_candidates=200, query="", cuisine="", min_rating=None, quantity=1, food_query="", restaurant_query=""):
    """Read-only one-item proposals that relax exactly one saved order limit."""
    if type(max_candidates) is not int or not 1 <= max_candidates <= 200:
        raise ValueError('Invalid candidate limit.')
    if type(quantity) is not int or not 1 <= quantity <= 20:
        raise ValueError('Invalid candidate quantity.')
    if min_rating is not None and (type(min_rating) not in (int, float) or not 0 <= min_rating <= 5):
        raise ValueError('Invalid minimum rating.')
    relevant = [(restaurant, dish) for restaurant in restaurants
                      if (not cuisine or cuisine.casefold() in restaurant.get('cuisine', '').casefold())
                      and (not restaurant_query or restaurant_query.casefold() in restaurant.get('name', '').casefold())
                      for dish in restaurant['dishes']
                      if (not food_query or food_query.casefold() in dish.get('name', '').casefold())
                      if query_match(query, restaurant.get('name', ''), dish.get('name', '')) is not None]
    entries = sorted((restaurant['id'],dish['id']) for restaurant,dish in relevant
                     if rating_matches(restaurant.get('rating'),min_rating))
    candidates = []
    exact = False
    indexed_dishes = {dish['id']:dish for restaurant in restaurants for dish in restaurant['dishes']}
    numeric_spice = _numeric_spice_bound(constraints)
    unknown_rating = min_rating is not None and any(
        not rating_matches(restaurant.get('rating'),0) for restaurant,_ in relevant)
    unknown = unknown_rating or bool(constraints.get('spice_required')) or any(
        dish_id in indexed_dishes and not valid_price(indexed_dishes[dish_id]) for dish_id in items)
    if numeric_spice and any(not _known_spice(indexed_dishes.get(dish_id)) for dish_id in items):
        unknown = True
    for restaurant_id, dish_id in entries[:max_candidates]:
        proposed = dict(items)
        proposed[dish_id] = proposed.get(dish_id, 0) + quantity
        dish = next(d for restaurant in restaurants if restaurant['id'] == restaurant_id
                    for d in restaurant['dishes'] if d['id'] == dish_id)
        if numeric_spice and not _known_spice(dish):
            unknown = True
        if not valid_price(dish):
            unknown = True
        restrictions = frozenset(user['allergens'] + constraints['request_allergens'])
        verdict = evaluate(user['diet'], restrictions, catalog_facts(dish))
        order_verdict = evaluate(constraints['request_diet'], restrictions, catalog_facts(dish)) if constraints.get('request_diet') else verdict
        if any(reason in {'ALLERGEN_DATA_UNKNOWN', 'DISH_DIET_UNKNOWN', 'JAIN_NOT_CONFIRMED'}
               for reason in verdict.reasons + order_verdict.reasons):
            unknown = True
        try:
            commerce.snapshot(user, constraints, proposed, restaurants)
            exact = True
            continue
        except commerce.Rejected as error:
            if 'unavailable, so the requested time limit' in str(error):
                unknown = True
        for field in ('budget_paise', 'max_eta_minutes'):
            current = constraints.get(field)
            if current is None and field == 'budget_paise':
                current = user['budget'] * 100
            if current is None:
                continue
            trial = {**constraints, field: None}
            if field == 'budget_paise':
                trial[field] = 1_000_000_000
            try:
                snapshot = commerce.snapshot(user, trial, proposed, restaurants)
            except commerce.Rejected as error:
                if 'unavailable, so the requested time limit' in str(error):
                    unknown = True
                continue
            new_limit = snapshot['total_paise'] if field == 'budget_paise' else snapshot['eta_minutes']
            if new_limit is not None and new_limit > current:
                candidates.append({'restaurant_id': restaurant_id, 'dish_id': dish_id,
                                   'limit': field, 'current': current, 'proposed': new_limit,
                                   'total_paise': snapshot['total_paise'],
                                   'quantity': quantity, 'eta_minutes': snapshot['eta_minutes'],
                                   'query_match': query_match(query, next(r['name'] for r in restaurants if r['id'] == restaurant_id), dish['name'])})
    complete = len(entries) <= max_candidates
    candidates.sort(key=lambda item: (item['limit'], item['proposed'] - item['current'],
                                      item['total_paise'], item['restaurant_id'], item['dish_id']))
    return {'status': 'EXACT_MATCH' if exact else 'ALTERNATIVES' if candidates else
            'UNKNOWN' if unknown or not complete else 'NO_ALTERNATIVE',
            'alternatives': [] if exact else candidates[:3],
            'search_complete': complete, 'insufficient_data_observed': unknown}
