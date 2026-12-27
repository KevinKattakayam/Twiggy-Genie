"""Narrow, read-only food intent extraction; never grants cart authority."""
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from backend.budget_intent import AMOUNT, CURRENCY, SCOPE_WORDS


class FoodContinuation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    food_query: str = Field(default='', max_length=80)
    restaurant_query: str = Field(default='', max_length=120)
    # These are policy classes, not ingredient preferences: nonveg permits
    # all listed classes and does not mean that meat is required.
    requested_diet: Literal['veg', 'jain', 'eggetarian', 'nonveg'] | None = None
    required_kind: Literal['veg', 'egg', 'meat'] | None = None
    budget_paise: int | None = Field(default=None, strict=True, ge=0, le=1_000_000_000)
    budget_scope: Literal['food_subtotal', 'per_item', 'unknown'] | None = None
    cuisine: str | None = Field(default=None, min_length=1, max_length=120)
    cuisine_hard: bool = True
    restaurant_requirement: str | None = Field(default=None, min_length=1, max_length=120)
    restaurant_hard: bool = True
    # Organizer catalog has no meal-occasion/category field. Retain this request
    # context for truthful disclosure while only browsing eligible menu items.
    catalog_context: Literal['breakfast', 'lunch', 'dinner', 'dessert'] | None = None
    quantity: int = Field(default=1, strict=True, ge=1, le=20)
    request_allergens: list[str] = Field(default_factory=list, max_length=20)
    max_eta_minutes: int | None = Field(default=None, strict=True, ge=0, le=1440)
    spice_required: bool = False
    min_spice_level: int | None = Field(default=None, strict=True, ge=1, le=5)
    max_spice_level: int | None = Field(default=None, strict=True, ge=1, le=5)

    @model_validator(mode='after')
    def valid_spice_interval(self):
        if (self.min_spice_level is not None and self.max_spice_level is not None
                and self.min_spice_level > self.max_spice_level):
            raise ValueError('minimum spice level exceeds maximum')
        if self.spice_required and self.min_spice_level is not None:
            raise ValueError('qualitative and numeric minimum spice requirements conflict')
        if (self.budget_paise is None) != (self.budget_scope is None):
            raise ValueError('A budget and its scope must be specified together')
        if self.cuisine is not None and not self.cuisine.strip():
            raise ValueError('Invalid cuisine')
        if self.restaurant_requirement is not None and not self.restaurant_requirement.strip():
            raise ValueError('Invalid restaurant')
        return self


def refine(previous: FoodContinuation, change: FoodContinuation) -> FoodContinuation:
    """Narrow a verified search without allowing omission to erase constraints."""
    values = previous.model_dump()
    patch = change.model_dump(exclude_unset=True)
    for field in ('food_query','restaurant_query','catalog_context','quantity'):
        if field in patch and patch[field] not in (None,''):
            values[field] = patch[field]
    for field in ('required_kind','cuisine','restaurant_requirement'):
        if patch.get(field) is not None:
            if values[field] not in (None,patch[field]):
                raise ValueError('Confirm the intended change to the earlier requirement')
            values[field] = patch[field]
    for field in ('cuisine_hard','restaurant_hard'):
        if field in patch:
            values[field] = values[field] or patch[field]
    values['request_allergens'] = sorted(set(previous.request_allergens) | set(change.request_allergens))
    ranks = {None:0,'nonveg':1,'eggetarian':2,'veg':3,'jain':4}
    if ranks[change.requested_diet] > ranks[previous.requested_diet]:
        values['requested_diet'] = change.requested_diet
    if change.budget_paise is not None:
        if previous.budget_paise is not None and change.budget_scope != previous.budget_scope:
            raise ValueError('Clarify the two budget scopes')
        values['budget_scope'] = change.budget_scope
    for field in ('budget_paise','max_eta_minutes','max_spice_level','min_spice_level'):
        proposed = patch.get(field)
        if proposed is not None:
            current = values[field]
            tighten = max if field=='min_spice_level' else min
            values[field] = proposed if current is None else tighten(current,proposed)
    values['spice_required'] = previous.spice_required or change.spice_required
    return FoodContinuation.model_validate(values)


def extract(message: str) -> FoodContinuation | None:
    """Extract literal dish [from restaurant] only when extra requirements are absent."""
    if re.search(r'(?i)\b(?:without|allerg\w*|avoid|exclude|excluding|free|spicy|mild|spice\s+level|minutes?|eta|vegan|eggetarian|nonveg|non-veg|meat|egg|no|healthy|low|high|keto|sugar|sodium|calorie\w*|protein|organic|halal)\b', message):
        return None
    currency = CURRENCY.search(message)
    if not currency:
        return None
    tail = AMOUNT.sub('', message[currency.start():])
    if re.search(r'\d', tail) or any(word not in SCOPE_WORDS for word in re.findall(r'[^\W\d_]+', tail.casefold())):
        return None
    head = message[:currency.start()].strip(' ,;')
    head = re.sub(r'(?i)\s+(?:under|below|less\s+than|up\s+to|at\s+most|within|budget(?:\s+of)?)\s*$', '', head).strip(' ,;')
    match = re.fullmatch(r'(?i)(?:(?:find|show|search\s+for)\s+)?(?:(vegetarian|veg|jain)\s+)?([a-z][a-z0-9 -]{0,79}?)(?:\s+(?:from|at)\s+([a-z][a-z0-9 -]{0,119}))?', head)
    if not match:
        return None
    diet, food, restaurant = match.groups()
    if re.search(r'(?i)\b(?:add|put|order|replace|swap|for|each|total|budget|portion|portions|dish|dishes|and|or|one|two|three|four|five|six|seven|eight|nine|ten|couple|few|pair|several|double|\d+)\b', food):
        return None
    diet = 'veg' if diet and diet.casefold() in {'veg', 'vegetarian'} else diet.casefold() if diet else None
    return FoodContinuation(food_query=food.strip(), restaurant_query=(restaurant or '').strip(), requested_diet=diet)


_SERVING_SEARCH=re.compile(
    r'(?i)\s*(?:(?:find|show|order|get)(?:\s+me)?\s+)?'
    r'([a-z][a-z -]{1,79}?)\s+for\s+([a-z]+|[0-9]{1,2})(?:\s+(people|diners|portions?|servings?|plates?))?\s*[.!?]?\s*')


def confirmed_search_quantity(message: str) -> int | None:
    """An explicit serving unit is distinct from a count of diners."""
    match=_SERVING_SEARCH.fullmatch(message)
    if match and match[3] and match[3].casefold() not in {'people','diners'}:
        return portion_count(match[2])
    return None


def ordinary_meal_discovery(message: str) -> bool:
    """A single unspecified meal occasion is a discovery request, not a meal plan."""
    return bool(re.fullmatch(
        r'(?i)\s*(?:find|show|get|suggest|recommend)\s+(?:me\s+)?(?:a\s+|some\s+)?'
        r'(?:(?:light|hearty|quick|simple)\s+)?'
        r'(?:(?:vegetarian|veg|jain|eggetarian|nonvegetarian|non-veg)\s+)?'
        r'(?:breakfast|lunch|dinner|dessert)(?:\s+please)?\s*[.!?]?\s*',message))


def extract_constrained_discovery(message: str) -> FoodContinuation | None:
    """Recognize a small literal read-only search frame with an optional exclusion.

    Anything outside the entire grammar falls back to existing handling. This
    does not interpret merchant text or grant authority to edit an order.
    """
    from backend.policy import normalize_allergen
    # A diner count is a proposed search quantity. The recommendation
    # confirmation still asks the customer to confirm the number of portions.
    serving=_SERVING_SEARCH.fullmatch(message)
    if serving:
        name, count, _=serving.groups()
        quantity=portion_count(count)
        if quantity and not re.search(
                r'(?i)\b(?:no|not|without|only|or|and|allerg\w*|free|veg(?:etarian)?|jain|spic\w*|'
                r'mild|in|within|under|at|from|for|food|something|anything|breakfast|lunch|dinner|'
                r'dessert|add|replace|remove|put|swap|set|show|order|find|get|search|want|budget)\b',name):
            return FoodContinuation(food_query=name.strip(),quantity=quantity)
    broad=re.fullmatch(r'(?i)\s*(?:(?:find|show|browse|search\s+for)(?:\s+me)?\s+)?'
        r'(vegetarian|veg|jain)\s+(?:food|dishes|options)(?:\s*,\s*|\s+)'
        r'(?:without\s+([a-z][a-z -]{0,28})|([a-z][a-z -]{0,28})[ -]+free)\s*[.!?]?\s*',message)
    if broad:
        diet,without,free=broad.groups()
        ingredient=(without or free).strip()
        if re.search(r'(?i)\b(?:and|or|if|with|without|except|under|before|for|only)\b',ingredient):
            return None
        return FoodContinuation(requested_diet='jain' if diet.casefold()=='jain' else 'veg',
                                request_allergens=[normalize_allergen(ingredient)])
    match=re.fullmatch(r'(?i)\s*(?:find|show|search\s+for)(?:\s+me)?\s+'
        r'(vegetarian|veg|jain)\s+([a-z][a-z0-9 -]{0,79}?)'
        r'(?:\s+(?:from|at)\s+([a-z][a-z0-9 -]{0,79}?))?'
        r'(?:\s+(?:without|no)\s+(soy|milk|dairy|peanut|peanuts|egg|eggs))?\s*[.!?]?\s*', message)
    if not match: return None
    diet,food,restaurant,allergen=match.groups()
    if not restaurant and food.casefold() in {'food','dish','dishes','options','meals'}:
        food=''
    if any(re.search(r'(?i)\b(?:without|with|no|not|except|exclude|excluding|avoid|free|allerg\w*|spicy|mild|spice|vegan|egg|meat|budget|under|within|minutes?|and|or|from|at|for|portion\w*)\b', value)
           for value in (food,restaurant or '')):
        return None
    return FoodContinuation(food_query=food.strip(),restaurant_query=(restaurant or '').strip(),
        requested_diet='veg' if diet.casefold() in {'veg','vegetarian'} else 'jain',
        request_allergens=[normalize_allergen(allergen)] if allergen else [])


def portion_count(value: str) -> int | None:
    value = value.casefold()
    if re.fullmatch(r'\d{1,2}', value):
        count = int(value)
    else:
        count = next((index for index, names in enumerate((
            ('one','ek','एक'), ('two','do','दो'), ('three','teen','तीन'),
            ('four','char','chaar','चार'), ('five','paanch','panch','पाँच','पांच'),
            ('six','chhe','छह'), ('seven','saat','सात'), ('eight','aath','आठ'),
            ('nine','nau','नौ'), ('ten','das','दस'),
        ), 1) if value in names), 0)
    return count if 1<=count<=20 else None


def portion_answer(message: str) -> int | None:
    match=re.fullmatch(r'(?i)\s*(?:(?:i\s+mean|confirm|use|mujhe|मुझे)\s+)?([^\s]+)\s+'
                       r'(?:portions?|servings?|plates?|hisse|हिस्से|प्लेट)'
                       r'(?:\s+(?:please|chahiye|चाहिए))?\s*[.!।]?\s*',message)
    return portion_count(match[1]) if match else None


def unambiguous(intent: FoodContinuation, user: dict, catalog: list) -> bool:
    """Avoid treating a restaurant-name match as a dish name."""
    if not intent.food_query or intent.restaurant_query:
        return True  # Explicit “dish from/at restaurant” relationship.
    query = intent.food_query.casefold()
    return not any(query in restaurant.get('name', '').casefold()
                   for restaurant in catalog if restaurant.get('city', '').casefold() == user['city'].casefold())
