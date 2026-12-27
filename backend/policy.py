"""Conservative policy foundation shared by commerce and MCP.

Unknown allergen metadata remains distinct from an explicitly empty list.
"""
from dataclasses import dataclass
from typing import FrozenSet, Literal, Optional

Diet = Literal['veg', 'jain', 'eggetarian', 'nonveg']
Kind = Literal['veg', 'egg', 'meat', 'unknown']
_ALIASES = {
    'peanut': 'peanut', 'peanuts': 'peanut', 'groundnut': 'peanut',
    'groundnuts': 'peanut', 'moongphali': 'peanut', 'mungfali': 'peanut',
    'moong phali': 'peanut', 'mung phali': 'peanut', 'moongfali': 'peanut',
    'dairy': 'milk', 'milk': 'milk', 'cashew': 'cashew', 'cashews': 'cashew',
    'kaju': 'cashew', 'काजू': 'cashew', 'eggs': 'egg', 'egg': 'egg', 'अंडा': 'egg',
    'मूंगफली': 'peanut', 'मूँगफली': 'peanut', 'दूध': 'milk', 'doodh': 'milk',
    'sesame': 'sesame', 'sesame seeds': 'sesame', 'तिल': 'sesame', 'til': 'sesame',
}

@dataclass(frozen=True)
class DishFacts:
    kind: Kind
    jain_friendly: Optional[bool]
    allergens: Optional[FrozenSet[str]]

@dataclass(frozen=True)
class Verdict:
    allowed: bool
    reasons: tuple[str, ...]

def allergen_aliases():
    """Return the known exact synonyms without exposing mutable policy state."""
    return dict(_ALIASES)


def normalize_allergen(value: str) -> str:
    normalized = ' '.join(value.casefold().strip().split())
    return _ALIASES.get(normalized, normalized)

def catalog_facts(dish):
    """Read catalog data without interpreting strings or objects as allergen lists."""
    allergens = dish.get('allergens')
    if type(allergens) is not list or any(type(item) is not str or not item.strip() for item in allergens):
        allergens = None
    jain = dish.get('jain_friendly')
    return DishFacts(
        dish.get('kind', 'unknown'),
        jain if type(jain) is bool else None,
        frozenset(allergens) if allergens is not None else None,
    )


def valid_price(dish):
    price = dish.get('price_paise')
    return type(price) is int and price >= 0


def evaluate(diet: Diet, restricted_allergens: FrozenSet[str], dish: DishFacts) -> Verdict:
    """Reject unrecognized or insufficient facts; never infer from dish names."""
    reasons = []
    if diet not in {'veg', 'jain', 'eggetarian', 'nonveg'}:
        reasons.append('DIET_UNKNOWN')
    if dish.kind not in {'veg', 'egg', 'meat'}:
        reasons.append('DISH_DIET_UNKNOWN')
    elif diet in {'veg', 'jain'} and dish.kind != 'veg':
        reasons.append('DIET_MISMATCH')
    elif diet == 'eggetarian' and dish.kind not in {'veg', 'egg'}:
        reasons.append('DIET_MISMATCH')
    if diet == 'jain' and dish.jain_friendly is not True:
        reasons.append('JAIN_NOT_CONFIRMED')
    restricted = {normalize_allergen(a) for a in restricted_allergens if a.strip()}
    if restricted and dish.allergens is None:
        reasons.append('ALLERGEN_DATA_UNKNOWN')
    elif dish.allergens is not None:
        listed = {normalize_allergen(a) for a in dish.allergens}
        if restricted & listed:
            reasons.append('ALLERGEN_MATCH')
        # An explicitly vegetarian classification conflicts with an egg listing.
        # Do not let contradictory source data pass even for unrestricted users.
        if dish.kind == 'veg' and 'egg' in listed:
            reasons.append('DISH_METADATA_CONTRADICTORY')
    if dish.jain_friendly is True and dish.kind != 'veg':
        reasons.append('DISH_METADATA_CONTRADICTORY')
    return Verdict(not reasons, tuple(reasons))
