"""Typed request evidence and monotone composition for grounded discovery.

This module interprets no merchant text and grants no cart or checkout authority.
Request state is conversation-scoped; callers own its lifetime and revisions.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.policy import normalize_allergen

Scope = Literal['account', 'order', 'request', 'candidate']
Review = Literal['saved', 'reviewed', 'unreviewed']


class Requirement(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    field: Literal['diet', 'required_kind', 'allergens', 'quantity', 'budget_paise',
                   'budget_scope', 'min_spice_level', 'max_spice_level',
                   'max_eta_minutes', 'cuisine', 'restaurant']
    value: str | int | list[str]
    scope: Scope
    source: Literal['account', 'order', 'conversation', 'selection']
    revision: int = Field(strict=True, ge=0)
    review: Review
    hard: bool = True

    @model_validator(mode='before')
    @classmethod
    def reject_coerced_numeric_values(cls, raw):
        if isinstance(raw, dict) and raw.get('field') in {
            'quantity', 'budget_paise', 'min_spice_level', 'max_spice_level', 'max_eta_minutes'
        } and type(raw.get('value')) is not int:
            raise ValueError('Numeric requirements must be integers')
        return raw

    @model_validator(mode='after')
    def validate_value(self):
        value = self.value
        if not self.hard and self.field not in {'cuisine', 'restaurant', 'min_spice_level', 'max_spice_level'}:
            raise ValueError('This requirement cannot be represented as a soft preference')
        source_scope = {'account':'account', 'order':'order',
                        'conversation':'request', 'selection':'candidate'}
        if source_scope[self.source] != self.scope:
            raise ValueError('Requirement source and scope disagree')
        if self.review == 'saved' and self.scope != 'account':
            raise ValueError('Only account requirements may be saved')
        if self.review == 'reviewed' and self.scope not in {'account', 'order'}:
            raise ValueError('Request and candidate requirements are not reviewed order settings')
        if self.field in {'quantity', 'budget_paise', 'min_spice_level', 'max_spice_level', 'max_eta_minutes'}:
            bounds = {'quantity': (1, 20), 'budget_paise': (0, 1_000_000_000),
                      'min_spice_level': (1, 5), 'max_spice_level': (1, 5),
                      'max_eta_minutes': (0, 1440)}
            lo, hi = bounds[self.field]
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError('Invalid numeric requirement')
        elif self.field == 'allergens':
            if not isinstance(value, list) or len(value) > 20 or any(not isinstance(x, str) or not x.strip() or len(x) > 120 for x in value):
                raise ValueError('Invalid allergen requirement')
        else:
            if not isinstance(value, str) or not value.strip() or len(value) > 120:
                raise ValueError('Invalid text requirement')
            allowed = {'diet': {'veg', 'jain', 'eggetarian', 'nonveg'},
                       'required_kind': {'veg', 'egg', 'meat'},
                       'budget_scope': {'food_subtotal', 'per_item', 'unknown'}}
            if self.field in allowed and value not in allowed[self.field]:
                raise ValueError('Unsupported requirement value')
        return self


class SearchScope(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    food_query: str = Field(default='', max_length=80)
    restaurant_query: str = Field(default='', max_length=120)
    catalog_context: Literal['breakfast','lunch','dinner','dessert'] | None = None
    spice_required: bool = False


class RequestState(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    revision: int = Field(strict=True, ge=1)
    requirements: list[Requirement] = Field(default_factory=list, max_length=80)
    unresolved: list[str] = Field(default_factory=list, max_length=20)
    search: SearchScope | None = None

    @model_validator(mode='after')
    def revision_consistent(self):
        if any(item.revision > self.revision for item in self.requirements):
            raise ValueError('Requirement revision is in the future')
        if any(not x.strip() or len(x) > 120 for x in self.unresolved):
            raise ValueError('Invalid unresolved field')
        return self


def compose(user: dict, conf: dict, state: RequestState) -> dict:
    """Intersect hard restrictions; retain soft preferences separately.

    Order and account data remain authoritative. No requirements are persisted.
    A conflict or unresolved hard fact is never equivalent to a verified match.
    """
    diets = [x for x in (user.get('diet'), conf.get('request_diet')) if x]
    allergens = {normalize_allergen(a) for a in user.get('allergens', []) + conf.get('request_allergens', [])}
    minima = [x for x in [conf.get('min_spice_level')] if x is not None]
    maxima = [x for x in [conf.get('max_spice_level')] if x is not None]
    etas = [x for x in [conf.get('max_eta_minutes')] if x is not None]
    # Commerce treats the account budget as a default, overridden by the
    # reviewed order budget. Do not silently create a different policy here.
    order_budget = conf.get('budget_paise')
    budgets = [order_budget] if order_budget is not None else ([user['budget'] * 100] if user.get('budget') is not None else [])
    kinds, quantities, scopes = set(), set(), set()
    per_item = [x for x in [conf.get('per_item_budget_paise')] if x is not None]
    preferences = []
    pending_budgets = []
    for item in state.requirements:
        if not item.hard:
            preferences.append(item.model_dump())
            continue
        field, value = item.field, item.value
        if field == 'diet': diets.append(value)
        elif field == 'allergens': allergens.update(normalize_allergen(x) for x in value)
        elif field == 'required_kind': kinds.add(value)
        elif field == 'quantity': quantities.add(value)
        elif field == 'budget_scope': scopes.add(value)
        elif field == 'budget_paise': pending_budgets.append(value)
        elif field == 'min_spice_level': minima.append(value)
        elif field == 'max_spice_level': maxima.append(value)
        elif field == 'max_eta_minutes': etas.append(value)
    conflicts = []
    unresolved = list(state.unresolved)
    if len(kinds) > 1: conflicts.append('incompatible_dish_classes')
    if len(quantities) > 1: conflicts.append('incompatible_quantities')
    if len(scopes) > 1: conflicts.append('incompatible_budget_scopes')
    if minima and maxima and max(minima) > min(maxima): conflicts.append('incompatible_spice_range')
    if kinds & {'egg', 'meat'} and any(d in ('veg', 'jain') for d in diets): conflicts.append('dish_class_conflicts_with_diet')
    if 'meat' in kinds and 'eggetarian' in diets: conflicts.append('dish_class_conflicts_with_diet')
    if 'egg' in kinds and 'egg' in allergens: conflicts.append('dish_class_conflicts_with_allergen')
    if pending_budgets:
        if scopes == {'food_subtotal'}: budgets.extend(pending_budgets)
        elif scopes == {'per_item'}: per_item.extend(pending_budgets)
        else: unresolved.append('budget_scope')
    if conf.get('spice_required'): unresolved.append('qualitative_spice')
    return {'status': 'REJECTED' if conflicts else 'NEEDS_USER_DECISION' if unresolved else 'READY',
            'conflicts': sorted(set(conflicts)), 'unresolved': sorted(set(unresolved)),
            'diet_requirements': sorted(set(diets)), 'allergens': sorted(allergens),
            'required_kind': next(iter(kinds)) if len(kinds) == 1 else None,
            'quantity': next(iter(quantities)) if len(quantities) == 1 else None,
            'budget_paise': min(budgets) if budgets else None,
            'per_item_budget_paise': min(per_item) if per_item else None,
            'min_spice_level': max(minima) if minima else None,
            'max_spice_level': min(maxima) if maxima else None,
            'max_eta_minutes': min(etas) if etas else None,
            'preferences': preferences, 'revision': state.revision}


def from_food_continuation(intent, revision: int) -> RequestState:
    """Describe existing server-interpreted continuation without inventing provenance."""
    fields = {'diet': intent.requested_diet, 'allergens': intent.request_allergens or None,
              'quantity': intent.quantity, 'min_spice_level': intent.min_spice_level,
              'max_spice_level': intent.max_spice_level, 'max_eta_minutes': intent.max_eta_minutes,
              'required_kind':intent.required_kind, 'budget_paise':intent.budget_paise,
              'budget_scope':intent.budget_scope, 'cuisine':intent.cuisine,
              'restaurant':intent.restaurant_requirement}
    requirements = [Requirement(field=k, value=v, scope='request', source='conversation',
                                revision=revision, review='unreviewed',
                                hard=(intent.cuisine_hard if k=='cuisine' else intent.restaurant_hard if k=='restaurant' else True))
                    for k, v in fields.items() if v is not None]
    unresolved = ['quantity_provenance']
    if intent.spice_required: unresolved.append('qualitative_spice')
    if intent.catalog_context: unresolved.append('meal_category')
    return RequestState(revision=revision, requirements=requirements, unresolved=unresolved,
                        search=SearchScope(food_query=intent.food_query,restaurant_query=intent.restaurant_query,
                                           catalog_context=intent.catalog_context,spice_required=intent.spice_required))


def continuation_from_state(state: RequestState):
    """Restore only fields represented by the existing continuation verifier."""
    from backend.food_continuation import FoodContinuation
    if state.search is None:
        raise ValueError('Original search details are unavailable.')
    mapping={'diet':'requested_diet','allergens':'request_allergens','quantity':'quantity',
             'min_spice_level':'min_spice_level','max_spice_level':'max_spice_level',
             'max_eta_minutes':'max_eta_minutes','required_kind':'required_kind',
             'budget_paise':'budget_paise','budget_scope':'budget_scope','cuisine':'cuisine',
             'restaurant':'restaurant_requirement'}
    values=state.search.model_dump(); seen=set()
    for item in state.requirements:
        if item.field not in mapping or item.field in seen or (not item.hard and item.field not in ('cuisine','restaurant')):
            raise ValueError('This request needs a new search.')
        seen.add(item.field); values[mapping[item.field]]=item.value
        if item.field=='cuisine':values['cuisine_hard']=item.hard
        if item.field=='restaurant':values['restaurant_hard']=item.hard
    if 'quantity' not in seen:
        raise ValueError('Portion information is unavailable.')
    return FoodContinuation.model_validate(values)


def clarification(composition: dict) -> dict:
    """Pick one bounded, decision-relevant question without granting authority."""
    if composition['conflicts']:
        return {'status':'MANDATORY', 'reason':'conflicting_requirements',
                'question':'These requirements conflict. Which one would you like to change?',
                'blocks':['selection']}
    questions = {
        'budget_scope': ('Does the budget apply to the whole food subtotal or to each dish?', ['selection']),
        'quantity': ('How many portions should the food budget cover?', ['selection']),
        'quantity_provenance': ('How many portions would you like?', ['selection']),
        'qualitative_spice': ('What spice level from 1 to 5 do you require?', ['selection']),
        'meal_category': ('The catalog does not identify meal categories. Would you like to refine the request?', ['selection']),
    }
    for key in questions:
        if key in composition['unresolved']:
            question, blocks = questions[key]
            return {'status':'MANDATORY', 'reason':key, 'question':question, 'blocks':blocks}
    if composition['unresolved']:
        return {'status':'MANDATORY', 'reason':'unsupported_requirement',
                'question':'Please clarify the remaining request details before selecting.', 'blocks':['selection']}
    return {'status':'NONE', 'reason':None, 'question':None, 'blocks':[]}


class DraftRequirementEdit(BaseModel):
    """Explicit edits to a temporary search draft; never order authorization."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    operation: Literal['add', 'replace', 'remove']
    field: Literal['diet', 'allergens', 'quantity', 'min_spice_level', 'max_spice_level', 'max_eta_minutes', 'budget_paise', 'budget_scope', 'required_kind', 'cuisine', 'restaurant']
    value: str | int | list[str] | None = None

    @model_validator(mode='before')
    @classmethod
    def check_raw(cls, raw):
        if not isinstance(raw,dict): raise ValueError('An edit must be an object')
        if raw.get('operation') == 'remove' and 'value' in raw:
            raise ValueError('Remove edits must not include a value')
        if raw.get('operation') in {'add','replace'} and ('value' not in raw or raw['value'] is None):
            raise ValueError('An explicit requirement value is required')
        if raw.get('field') in {'quantity','min_spice_level','max_spice_level','max_eta_minutes','budget_paise'} and raw.get('operation') != 'remove' and type(raw.get('value')) is not int:
            raise ValueError('Numeric values must be integers')
        return raw


class DraftRequirementBatch(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    expected_revision: int = Field(strict=True,ge=1)
    edits: list[DraftRequirementEdit] = Field(min_length=1,max_length=12)

    @model_validator(mode='after')
    def unique_fields(self):
        if len({item.field for item in self.edits}) != len(self.edits):
            raise ValueError('Edit each field at most once per batch')
        return self


def apply_draft_edits(state: RequestState, batch: DraftRequirementBatch) -> RequestState:
    """Build a validated next draft; caller enforces CAS and account policy."""
    if state.revision != batch.expected_revision:
        raise ValueError('Request changed')
    next_revision=state.revision+1
    requirements=list(state.requirements)
    unresolved=list(state.unresolved)
    search=state.search
    for edit in batch.edits:
        matches=[x for x in requirements if x.field == edit.field]
        if len(matches)>1 or (edit.operation=='add' and matches) or (edit.operation in {'replace','remove'} and len(matches)!=1):
            raise ValueError('Edit does not match current request')
        if matches: requirements.remove(matches[0])
        if edit.operation!='remove':
            requirements.append(Requirement(field=edit.field,value=edit.value,scope='request',
                source='conversation',revision=next_revision,review='unreviewed',hard=matches[0].hard if matches else True))
        if edit.field=='quantity':
            unresolved=[x for x in unresolved if x!='quantity_provenance']
            if edit.operation=='remove': unresolved.append('quantity_provenance')
        # An explicit minimum answers the draft's pending qualitative-spice
        # question. A maximum alone must not silently discard a request for
        # spiciness. Account and reviewed order constraints are never edited.
        if (edit.field=='min_spice_level' and edit.operation in {'add','replace'}
                and search is not None and search.spice_required):
            search=search.model_copy(update={'spice_required':False})
            unresolved=[x for x in unresolved if x!='qualitative_spice']
    if any(edit.field in ('budget_paise','budget_scope') for edit in batch.edits):
        values={item.field:item.value for item in requirements}
        unresolved=[item for item in unresolved if item!='budget_scope']
        if 'budget_paise' in values and values.get('budget_scope') not in ('food_subtotal','per_item'):
            unresolved.append('budget_scope')
    return RequestState(revision=next_revision,requirements=requirements,unresolved=unresolved,search=search)
