"""Bounded user-authored compound cart edits; never supplies approval."""
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from backend.food_continuation import FoodContinuation


class Operation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    operation: Literal['add', 'set', 'remove', 'replace']
    target: str = Field(min_length=1, max_length=120)
    quantity: int | None = Field(default=None, ge=1, le=20)
    replacement: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode='after')
    def validate_fields(self):
        if (self.operation in ('add', 'set')) != (self.quantity is not None):
            raise ValueError('A quantity is required only for add or set')
        if (self.operation == 'replace') != (self.replacement is not None):
            raise ValueError('A replacement is required only for replace')
        return self


class Intent(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    operations: list[Operation] = Field(min_length=1, max_length=8)
    requirements: FoodContinuation | None = None


def extract(message):
    """Interpret complete explicit clauses only; unknown text is never discarded."""
    parts = re.split(r'(?i)\s+(?:and|then)\s+', message.strip().rstrip('.!'))
    if not 2 <= len(parts) <= 8:
        return None
    numbers = {'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10,
               'ek':1,'do':2,'teen':3,'char':4,'chaar':4,'paanch':5}
    num = r'(?:one|two|three|four|five|six|seven|eight|nine|ten|ek|do|teen|char|chaar|paanch|\d{1,2})'
    output=[]; requirements={}; allergens=[]
    for part in parts:
        part = re.sub(r'(?i)^\s*please\s+', '', part).strip()
        diet=re.fullmatch(r'(?i)(?:(?:use|require)\s+)?(?:diet\s+)?(vegetarian|veg|jain|eggetarian)(?:\s+only)?',part)
        allergen=re.fullmatch(r'(?i)(?:avoid|exclude|without|no)\s+([\w -]{1,80})',part)
        if diet:
            if 'requested_diet' in requirements:return None
            value=diet.group(1).casefold();requirements['requested_diet']='veg' if value in ('veg','vegetarian') else value
            continue
        if allergen:
            name=allergen.group(1).strip()
            if re.search(r'(?i)\b(?:and|or|but|also|then|allerg\w*|budget|spic\w*)\b',name):return None
            from backend.policy import normalize_allergen
            allergens.append(normalize_allergen(name));continue
        from backend.combined_request import explicit_spice_bounds
        spice=explicit_spice_bounds(part)
        if spice is not None:
            if 'min_spice_level' in requirements or 'max_spice_level' in requirements:return None
            requirements['min_spice_level'],requirements['max_spice_level']=spice;continue
        if re.search(r'(?i)\b(?:budget|under|below|within|per\s+(?:dish|item)|total)\b|₹',part):
            from backend.budget_intent import interpret_budget
            budget=interpret_budget(part)
            if (budget is None or budget.status!='review' or budget.direction is not None or budget.clear_per_item_budget
                or budget.continuation_required or 'budget_paise' in requirements
                or (budget.budget_paise is None)==(budget.per_item_budget_paise is None)):return None
            requirements['budget_paise']=budget.budget_paise if budget.budget_paise is not None else budget.per_item_budget_paise
            requirements['budget_scope']='food_subtotal' if budget.budget_paise is not None else 'per_item'
            continue
        patterns = [
            ('replace', rf'(?:replace|swap)\s+(?:the\s+)?(.+?)\s+with\s+(?:the\s+)?(.+)'),
            ('set', rf'(?:set|make|change)\s+(?:the\s+)?(.+?)\s+to\s+({num})'),
            ('add', rf'add\s+({num})\s+(?:portions?\s+of\s+)?(?:the\s+)?(.+)'),
            ('remove', r'(?:remove|take)\s+(?:the\s+)?(.+?)(?:\s+from\s+(?:my|the)\s+cart)?')]
        match=None
        for kind, pattern in patterns:
            match=re.fullmatch(pattern, part, flags=re.I)
            if match: break
        if not match: return None
        if kind=='replace': target,replacement=match.groups(); quantity=None
        elif kind=='set':
            target,value=match.groups();replacement=None;quantity=numbers.get(value.casefold(),int(value) if value.isdigit() else 0)
        elif kind=='add':
            value,target=match.groups();replacement=None;quantity=numbers.get(value.casefold(),int(value) if value.isdigit() else 0)
        else: target=match.group(1);replacement=None;quantity=None
        # Extra qualifiers must never become silently ignored catalog names.
        if any(re.search(r'(?i)\b(?:without|avoid|except|budget|under|below|within|allerg\w*|spic\w*|diet\w*|or|but|also)\b|₹', x)
               for x in (target, replacement or '')): return None
        try: output.append(Operation(operation=kind,target=target.strip(),quantity=quantity,replacement=replacement.strip() if replacement else None))
        except ValueError: return None
    if not output:return None
    if allergens:requirements['request_allergens']=sorted(set(allergens))
    try:return Intent(operations=output,requirements=FoodContinuation.model_validate(requirements) if requirements else None)
    except ValueError:return None
