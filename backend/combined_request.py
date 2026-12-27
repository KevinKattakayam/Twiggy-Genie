"""Bounded explicit combined-request evidence; unknown wording fails closed."""
import re
from pydantic import BaseModel, ConfigDict, Field
from backend.budget_intent import NUMBER
from backend.food_continuation import FoodContinuation
from backend.policy import normalize_allergen


class CombinedRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    budget_text: str = Field(min_length=1, max_length=200)
    food: FoodContinuation


MONEY = rf'(?:₹|\brs\.?|\binr)\s*{NUMBER}(?!\d|,\d|\.\d)'
BUDGET = re.compile(rf'(?i)(?:'
    rf'(?:(?:under|below|less\s+than|at\s+most|up\s+to|within)\s+)?{MONEY}'
    rf'|(?:under|below|less\s+than|at\s+most|up\s+to|within)\s+{NUMBER}(?!\d|,\d|\.\d)(?!\s*(?:minutes?|mins?))'
    rf')(?:\s+(?:total|per\s+(?:dish|item|portion)|each|for\s+(?:the\s+)?(?:whole\s+order|everything)))?')
ETA = re.compile(r'(?i)\b(?:arrives?\s+)?(within|in|under|at\s+most)\s+(\d{1,4})\s*(?:minutes?|mins?)\b')
ALLERGEN = re.compile(r'(?i)\b(?:no|without|avoid)\s+(peanuts?|groundnuts?|moongphali|moong\s+phali|milk|dairy|cashews?|eggs?)\b')
QUANTITY = re.compile(r'(?i)\b(one|two|three|four|five|\d{1,2})\s+(?:portions?|plates?|items?|dishes?)\b')
DIET = re.compile(r'(?i)\b(vegetarian|veg|jain)\b')
SPICE = re.compile(r'(?i)\b(?:spicy|mild|less\s+spicy)\b')
CATALOG_CONTEXT = re.compile(r'(?i)\b(breakfast|lunch|dinner|dessert)\b')
SPICE_RANGE = re.compile(r'(?i)\b(?:spice(?:\s+level)?\s+(?:between\s+)?|between\s+)([1-5])\s*(?:-|to|and)\s*([1-5])\s*(?:/\s*5)?\b')
SPICE_MIN = re.compile(r'(?i)\b(?:(?:minimum|min(?:imum)?\s+spice(?:\s+level)?|spice(?:\s+level)?\s+(?:at\s+least|minimum))\s*)([1-5])\s*(?:/\s*5)?\b|\bspice\s+level\s+([1-5])\s*(?:/\s*5)?\s*(?:or\s+above)?\b')
SPICE_MAX = re.compile(r'(?i)\b(?:maximum|max(?:imum)?\s+spice(?:\s+level)?|spice(?:\s+level)?\s+(?:at\s+most|maximum))\s*([1-5])\s*(?:/\s*5)?\b')


def _spice_matches(message):
    ranges=list(SPICE_RANGE.finditer(message))
    maxes=list(SPICE_MAX.finditer(message))
    mins=[match for match in SPICE_MIN.finditer(message)
          if not any(bound.start()<=match.start() and match.end()<=bound.end() for bound in ranges+maxes)]
    return ranges,mins,maxes


def explicit_spice_bounds(message: str):
    """Recognize only a clear, user-written numeric 1–5 limit or interval."""
    ranges,mins,maxes = _spice_matches(message)
    if len(ranges) + len(mins) + len(maxes) != 1:
        return None
    match = (ranges + mins + maxes)[0]
    if ranges:
        low, high = int(match.group(1)), int(match.group(2))
        if low > high: return None
    elif mins:
        low, high = next(int(value) for value in match.groups() if value is not None), None
    else:
        low, high = None, int(match.group(1))
    remainder = message[:match.start()] + ' ' + message[match.end():]
    remainder = re.sub(r'(?i)\b(?:please|set|keep|make|the|current|order|restriction|limit|requirement|spice|level|to|at|and|between)\b', ' ', remainder)
    if re.search(r'[\w₹]', remainder):
        return None
    return low, high


def has_qualitative_spice(message: str) -> bool:
    return bool(SPICE.search(message)) and explicit_spice_bounds(message) is None


def extract(message: str) -> CombinedRequest | None:
    budgets = list(BUDGET.finditer(message))
    etas = list(ETA.finditer(message))
    allergens = list(ALLERGEN.finditer(message))
    quantities = list(QUANTITY.finditer(message))
    diets = list(DIET.finditer(message))
    contexts = list(CATALOG_CONTEXT.finditer(message))
    spices = list(SPICE.finditer(message))
    spice_ranges,spice_mins,spice_maxes = _spice_matches(message)
    if not 1 <= len(budgets) <= 2 or len(etas) > 1 or len(quantities) > 1 or len(contexts) > 1 or len(spices) > 1 or len(spice_ranges) > 1 or len(spice_mins) > 1 or len(spice_maxes) > 1:
        return None
    if not (etas or allergens or quantities or contexts or spices or spice_ranges or spice_mins or spice_maxes):
        return None  # Existing literal continuation remains authoritative.
    if len({m.group(1).casefold() for m in diets} - {'veg', 'vegetarian'}) > 1:
        return None
    diet_values = {m.group(1).casefold() for m in diets}
    if 'jain' in diet_values and diet_values & {'veg', 'vegetarian'}:
        return None
    quantity = 1
    if quantities:
        number = quantities[0].group(1).casefold()
        quantity = {'one':1,'two':2,'three':3,'four':4,'five':5}.get(number, int(number) if number.isdigit() else 0)
        if not 1 <= quantity <= 20:
            return None
    eta = None
    if etas:
        eta = int(etas[0].group(2))
        if etas[0].group(1).casefold() == 'under': eta -= 1
        if not 0 <= eta <= 1440: return None
    numeric_spice = bool(spice_ranges or spice_mins or spice_maxes)
    if numeric_spice and spices:
        return None
    min_spice = max_spice = None
    spice_matches = spice_ranges + spice_mins + spice_maxes
    if spice_ranges:
        low, high = int(spice_ranges[0].group(1)), int(spice_ranges[0].group(2))
        if low > high: return None
        min_spice, max_spice = low, high
    if spice_mins:
        parsed_min = next(int(group) for group in spice_mins[0].groups() if group is not None)
        min_spice = max(min_spice or 1, parsed_min)
    if spice_maxes:
        parsed_max = int(spice_maxes[0].group(1))
        max_spice = min(max_spice or 5, parsed_max)
    if min_spice is not None and max_spice is not None and min_spice > max_spice: return None
    spans = [(m.start(), m.end()) for m in budgets + etas + allergens + quantities + diets + contexts + spices + spice_matches]
    if any(a < d and c < b for i,(a,b) in enumerate(spans) for c,d in spans[i+1:]):
        return None
    chars = list(message)
    for start, end in spans:
        chars[start:end] = ' ' * (end - start)
    remainder = ''.join(chars).casefold().replace("i'm", ' ')
    # Any extra negation, qualifier, number or dietary requirement is unknown.
    if re.search(r'(?i)\b(?:no|not|without|avoid|allerg\w*|free|mild|spice|minutes?|mins?|eta|vegan|egg|meat|nonveg|healthy|low|high|keto|sugar|calorie\w*|protein|or|keeping|whole|total|limit|each|per|my|add|put|replace|swap|\d+)\b', remainder):
        return None
    remainder = re.sub(r'(?i)\b(?:order|find|show|search|please|me|i|am|want|something|some|a|an|that|arrives?|dish|food|budget|and|the|of|for)\b', ' ', remainder)
    remainder = ' '.join(remainder.strip(' ,;.!?').split())
    catalog_context = contexts[0].group(1).casefold() if contexts else None
    food, restaurant = '', ''
    if remainder:
        parts = re.split(r'\s+(?:from|at)\s+', remainder)
        if len(parts) > 2 or any(not re.fullmatch(r'[a-z][a-z0-9 -]{0,79}', part) for part in parts):
            return None
        food = parts[0].strip()
        restaurant = parts[1].strip() if len(parts) == 2 else ''
        if re.search(r'\b(?:in|at|from)\b', food): return None
    diet = 'jain' if 'jain' in diet_values else 'veg' if diet_values else None
    return CombinedRequest(budget_text=' and '.join(m.group(0) for m in budgets),
        food=FoodContinuation(food_query=food, restaurant_query=restaurant, requested_diet=diet,
                              catalog_context=catalog_context,
                              quantity=quantity, request_allergens=sorted({normalize_allergen(m.group(1)) for m in allergens}),
                              max_eta_minutes=eta, spice_required=bool(spices), min_spice_level=min_spice,
                              max_spice_level=max_spice))
