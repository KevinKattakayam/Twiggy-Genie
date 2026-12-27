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


class ModelOperation(Operation):
    evidence: str = Field(min_length=1, max_length=300)


class ModelDraft(BaseModel):
    """Untrusted provider interpretation; it never authorizes a mutation."""
    model_config = ConfigDict(extra='forbid', strict=True)
    operations: list[ModelOperation] = Field(min_length=1, max_length=8)
    requirements_evidence: str | None = Field(default=None, max_length=500)
    unresolved_requirements: list[str] = Field(default_factory=list, max_length=12)


MODEL_TOOL = {'type':'function','function':{'name':'review_compound_cart',
    'description':'Interpret every explicitly requested cart edit for customer review. Quote exact customer words for each edit. Use exact dish names from those words, or it/that only when the current cart has exactly one item. For restrictions, quote the entire explicit restriction phrase. List ambiguity or unsupported requirements as unresolved. Never apply or approve changes.',
    'parameters':ModelDraft.model_json_schema()}}


def validate_model_draft(message, raw, current_items, *, referenced_dish_id=None):
    """Bind model evidence to customer text and resolve only unique references.

    Quoted words are provenance, not semantic proof: the caller must show the
    complete independently verified proposal for explicit customer review.
    """
    from backend.search import normalized
    if not isinstance(message,str) or not isinstance(current_items,list): raise ValueError('Invalid evidence')
    draft=ModelDraft.model_validate(raw)
    if draft.unresolved_requirements: raise ValueError('Clarification required')
    operations=[]
    counts={'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10,
            'ek':1,'do':2,'teen':3,'char':4,'chaar':4,'paanch':5}
    spans=[]
    for item in draft.operations:
        evidence=item.evidence
        if evidence not in message or re.search(r"(?i)\b(?:not|never|don't|do not|mat|nahin|nahi)\b",evidence):
            raise ValueError('Unverified operation evidence')
        verbs={'add':{'add','put'},'remove':{'remove','take','hatao','hata'},
               'replace':{'replace','swap','badlo','badal'},'set':{'set','change','make'}}
        found=set(re.findall(r'(?i)\b(?:add|put|remove|take|replace|swap|set|change|make|hatao|hata|badlo|badal)\b',evidence.casefold()))
        if not found.intersection(verbs[item.operation]) or found-verbs[item.operation]:
            raise ValueError('Operation direction not established')
        if item.operation=='replace':
            text=normalized(evidence);old=normalized(item.target.strip());new=normalized(item.replacement.strip())
            if text.find(old)<0 or text.find(new)<=text.find(old):raise ValueError('Replacement direction not established')
        start=message.find(evidence)
        if any(start < end and prior < start+len(evidence) for prior,end in spans):raise ValueError('Overlapping operation evidence')
        spans.append((start,start+len(evidence)))
        residue=normalized(evidence)
        for literal in (item.target,item.replacement):
            if literal:residue=residue.replace(normalized(literal.strip()),' ',1)
        residue=re.sub(r'(?i)\b(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|ek|do|teen|char|chaar|paanch|add|put|remove|take|replace|swap|set|change|make|hatao|hata|badlo|badal|kar|karo|please|the|to|with|from|my|cart|of|portion|portions|plate|plates|ko|mein|mujhe)\b',' ',residue)
        if re.search(r'\w',residue):raise ValueError('Unrepresented operation words')
        target=item.target.strip()
        if normalized(target) in {'it','that','this','isko','ise','yeh','ye'}:
            if not re.search(r'(?<!\w)'+re.escape(normalized(target))+r'(?!\w)',normalized(evidence)):raise ValueError('Ambiguous reference')
            matches=([entry for entry in current_items if entry.get('dish_id')==referenced_dish_id]
                     if referenced_dish_id is not None else current_items)
            if len(matches)!=1:raise ValueError('Ambiguous reference')
            target=matches[0].get('name')
            if not isinstance(target,str) or not target.strip(): raise ValueError('Reference unavailable')
        elif normalized(target) not in normalized(evidence): raise ValueError('Target not in evidence')
        if item.replacement and normalized(item.replacement.strip()) not in normalized(evidence):
            raise ValueError('Replacement not in evidence')
        if item.quantity is not None:
            tokens=re.findall(r'(?i)\b(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|ek|do|teen|char|chaar|paanch)\b',evidence)
            values={int(token) if token.isdigit() else counts[token.casefold()] for token in tokens}
            if values!={item.quantity}: raise ValueError('Quantity not established')
        operations.append(Operation(operation=item.operation,target=target,quantity=item.quantity,replacement=item.replacement))
    requirements=None
    if draft.requirements_evidence is not None:
        evidence=draft.requirements_evidence
        if not evidence or evidence not in message: raise ValueError('Unverified requirement evidence')
        # Reuse the deterministic, narrowing-only requirement grammar; model
        # text alone cannot create a dietary, allergy, spice or budget fact.
        checked=extract('add 1 placeholder and '+evidence)
        if checked is None or checked.requirements is None or len(checked.operations)!=1:
            raise ValueError('Unverified requirements')
        requirements=checked.requirements
        start=message.find(evidence)
        if any(start < end and prior < start+len(evidence) for prior,end in spans):raise ValueError('Overlapping requirement evidence')
        spans.append((start,start+len(evidence)))
    leftover=list(message)
    for start,end in spans:leftover[start:end]=' '*(end-start)
    remainder=re.sub(r'(?i)\b(?:and|then|aur|phir|please|could|would|can|you|me)\b',' ',''.join(leftover))
    if re.search(r'[\w₹]',remainder):raise ValueError('Unrepresented request words')
    # Reject known edit and restriction cues not covered by the relevant
    # quoted evidence. This is a conservative guard, not semantic verification.
    def covered(match, excerpts):
        return any(any(start <= match.start() and match.end() <= start+len(excerpt)
                       for start in (m.start() for m in re.finditer(re.escape(excerpt),message)))
                   for excerpt in excerpts if excerpt)
    operation_quotes=[item.evidence for item in draft.operations]
    for match in re.finditer(r"(?i)\b(?:add|put|remove|take|replace|swap|set|change|make|hatao|hata|badlo|badal|karo)\b",message):
        if not covered(match,operation_quotes):raise ValueError('Uncovered edit')
    for match in re.finditer(r"(?i)\b(?:without|avoid|exclude|allerg\w*|budget|under|below|within|vegetarian|vegan|jain|eggetarian|spic\w*|diet|no|free|healthy|low|high|sugar|sodium|protein|minutes?|mins?|eta)\b|₹",message):
        if not covered(match,[draft.requirements_evidence]):raise ValueError('Uncovered restriction')
    return Intent(operations=operations,requirements=requirements)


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
