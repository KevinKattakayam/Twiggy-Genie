"""Conservative user-text evidence for reviewing an order restriction change.

This parser creates no authorization. Only a later explicit UI action can apply
an owner- and state-bound proposal. Unsupported wording remains a clarification.
"""
import re
from dataclasses import dataclass
from typing import Literal
from backend.policy import allergen_aliases, normalize_allergen


@dataclass(frozen=True)
class OrderChange:
    status: Literal['review', 'clarify']
    kind: Literal['clear_diet', 'remove_allergen'] | None = None
    target: str | None = None
    message: str = ''


def interpret(message: str, constraints: dict) -> OrderChange | None:
    text = message.casefold()
    if not re.search(r'\b(?:remove|clear|drop)\b', text):
        return None
    if not re.search(r'\b(?:allerg(?:y|ies|en|ens)|exclusions?|restrictions?|diets?)\b', text):
        return None
    if re.search(r"\b(?:not|never|unless|if|maybe|should|could|and|but|also|then|after|before|later|tomorrow|add|replace|swap|increase|decrease)\b|\bdon['’]t\b|\bdo not\b", text):
        return OrderChange('clarify', message='Please state clearly whether you want to review removing a current-order restriction.')
    if re.search(r'\bprofile\b', text) or not re.search(r"\b(?:this|current)[ -]+order\b|\border[- ]only\b", text):
        return OrderChange('clarify', message='Do you mean a restriction for this order or a profile setting?')
    requested = set(constraints.get('request_allergens', []))
    aliases = allergen_aliases()
    aliases.update({item:item for item in requested})
    matches = {normalize_allergen(canonical) for alias, canonical in aliases.items()
               if re.search(r'(?<!\w)' + re.escape(alias) + r'(?!\w)', text)}
    diet_words = bool(re.search(r'\b(?:diet|vegetarian|veg|jain|eggetarian)\b', text))
    if len(matches) > 1 or (matches and diet_words):
        return OrderChange('clarify', message='Which one current-order restriction should I review removing?')
    if matches:
        target = next(iter(matches))
        if target not in requested:
            return OrderChange('clarify', message='That exclusion is not set for this order. Profile restrictions can only be changed in profile settings.')
        return OrderChange('review', 'remove_allergen', target)
    if diet_words:
        current_diet = constraints.get('request_diet')
        if not current_diet:
            return OrderChange('clarify', message='No order-only diet is set. Your profile diet remains in force.')
        if re.search(r'\b(?:vegan|nonveg|non-veg|nonvegetarian|meat)\b', text):
            return OrderChange('clarify', message='That diet is not the saved current-order diet. Which restriction should I review?')
        named = set()
        if re.search(r'\b(?:veg|vegetarian)\b', text): named.add('veg')
        if re.search(r'\bjain\b', text): named.add('jain')
        if re.search(r'\beggetarian\b', text): named.add('eggetarian')
        if len(named) > 1 or (named and current_diet not in named):
            return OrderChange('clarify', message='That diet does not match the saved current-order diet. Which restriction should I review?')
        return OrderChange('review', 'clear_diet')
    return OrderChange('clarify', message='Which one current-order restriction should I review removing?')
