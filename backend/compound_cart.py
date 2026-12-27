"""Bounded user-authored compound cart edits; never supplies approval."""
import re
from unicodedata import category
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from backend.food_continuation import FoodContinuation


class Operation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    operation: Literal['add', 'increase', 'decrease', 'set', 'remove', 'replace']
    target: str = Field(min_length=1, max_length=120)
    quantity: int | None = Field(default=None, ge=1, le=20)
    replacement: str | None = Field(default=None, min_length=1, max_length=120)
    negated: bool = False

    @model_validator(mode='after')
    def validate_fields(self):
        quantity_operation = self.operation in ('add','increase','decrease','set')
        if (self.quantity is not None and not quantity_operation) or (
                not self.negated and quantity_operation and self.quantity is None):
            raise ValueError('Invalid quantity for this operation')
        if (self.replacement is not None and self.operation!='replace') or (
                not self.negated and self.operation=='replace' and self.replacement is None):
            raise ValueError('A replacement is required only for replace')
        return self


class ResolvedOperation(Operation):
    target_id: str | None = None
    replacement_id: str | None = None
    target_reference: str | None = None
    replacement_reference: str | None = None


class Intent(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    operations: list[ResolvedOperation] = Field(max_length=8)
    requirements: FoodContinuation | None = None
    remove_order_allergens: list[str] = Field(default_factory=list,max_length=20)

    @model_validator(mode='after')
    def require_a_change(self):
        if not self.operations and not self.requirements and not self.remove_order_allergens:
            raise ValueError('A cart edit or order requirement is required')
        return self


class ModelOperation(Operation):
    evidence: str = Field(min_length=1, max_length=300)


class ModelDraft(BaseModel):
    """Untrusted provider interpretation; it never authorizes a mutation."""
    model_config = ConfigDict(extra='forbid', strict=True)
    operations: list[ModelOperation] = Field(min_length=1, max_length=8)
    requirements_evidence: str | None = Field(default=None, max_length=500)
    unresolved_requirements: list[str] = Field(default_factory=list, max_length=12)


MODEL_TOOL = {'type':'function','function':{'name':'review_compound_cart',
    'description':'Interpret all cart edits, including explicitly negated edits. Set negated=true only for a prohibition, and quote its negative words. Quote the exact words of each edit and the exact item name, pronoun, or option number phrase. Never supply a dish ID. Use increase or decrease for relative quantities and set for absolute quantities. Quote all restrictions and conditions. List unsupported requirements as unresolved. Never approve changes.',
    'parameters':ModelDraft.model_json_schema()}}


# A conservative vocabulary for validating structured operation evidence,
# independent of word order. Unknown semantic words require clarification.
_QUANTITIES = {
    **dict(zip('one two three four five six seven eight nine ten'.split(), range(1, 11))),
    **dict(zip('ek do teen char paanch chhe saat aath nau das'.split(), range(1, 11))),
    **dict(zip('एक दो तीन चार पाँच छह सात आठ नौ दस'.split(), range(1, 11))),
    'chaar': 4, 'पांच': 5,
}
_OPERATION_WORDS = {
    'add': set('add put include jodo जोड़ें जोड़ो जोड़िए डालें डालो'.split()),
    'increase': set('increase increment badhao बढ़ाएँ बढ़ाएं बढ़ाओ'.split()),
    'decrease': set('decrease reduce subtract kam ghatao कम घटाएँ घटाएं घटाओ घटाइए'.split()),
    'remove': set('remove take hatao hata हटाएँ हटाएं हटाओ हटाइए निकालें निकालो'.split()),
    'replace': set('replace swap badlo badal बदलें बदलो बदलिए'.split()),
    'set': set('set change make rakho रखें रखो करें'.split()),
}
_RELATIVE_INCREASE = {'more', 'extra', 'additional', 'और', 'अधिक', 'aur'}
_GLUE = set(('please the to with from my cart of portion portions plate plates serving servings by off out '
             'ko mein mujhe kar karo कृपया का की के को में से लिए कर दीजिए दोबारा '
             'मात्रा हिस्सा हिस्से परोस प्लेट जगह बदले कीजिए').split())
_CONNECTORS = set('and then but aur phir lekin please could would can you me और फिर लेकिन कृपया'.split())
_REFERENCES = set('it that this isko ise yeh ye इसे इसको उसको उसे यह ये वह वो'.split())
_REFERENCE_PATTERN = re.compile(r'(?<!\w)(?:' + '|'.join(sorted(_REFERENCES, key=len, reverse=True)) + r')(?!\w)')
_SET_PHRASE = r'(?:kar\s+(?:do|dijiye)|कर\s+(?:दो|दीजिए))'
_QUANTITY_PATTERN = r'(?:\d{1,4}|' + '|'.join(_QUANTITIES) + ')'
_HINDI_ABSOLUTE = re.compile(
    rf'(?:please\s+|कृपया\s+)?(.+?)(?:\s+(?:ko|को))?\s+({_QUANTITY_PATTERN})\s+{_SET_PHRASE}[.!।]?'
)
_HINDI_RELATIVE = re.compile(
    rf'(?:please\s+|कृपया\s+)?({_QUANTITY_PATTERN})\s+(aur|kam|और|कम)'
    r'(?:\s+(?:of\s+)?(?:the\s+)?(.+?))?(?:\s+please)?[.!।]?'
)
_NEGATION = re.compile(r"(?i)(?<!\w)(?:do\s+not|don['’]t|never|not|mat|nahi|nahin|मत|नहीं)(?!\w)")


def literal_hindi_quantity(text):
    absolute = _HINDI_ABSOLUTE.fullmatch(text)
    if absolute:
        target, quantity = absolute.groups()
        if target.endswith(('-', '−', '–', '—', '+')):
            return None
        operation = 'set'
    else:
        relative = _HINDI_RELATIVE.fullmatch(text)
        if not relative:
            return None
        quantity, direction, target = relative.groups()
        operation = 'add' if direction in {'aur','और'} else 'subtract'
    value = int(quantity) if quantity.isdecimal() else _QUANTITIES[quantity]
    return operation, value, target, target in _REFERENCES


def contains_condition(text):
    return bool(set(_words(text.casefold())) & {'if','unless','provided','agar','yadi','अगर','यदि'})


def condition_on_cart_action(text):
    words = set(_words(text.casefold()))
    return contains_condition(text) and any(words & actions for actions in _OPERATION_WORDS.values())


def mixed_polarity_candidate(text):
    return (_NEGATION.search(text) is not None
            and any(set(_words(text.casefold())) & actions for actions in _OPERATION_WORDS.values()))


def correction_reference(text):
    """Read a correction selector without interpreting its replacement."""
    match=re.fullmatch(r'(?is)\s*(?:edit|revise|correct|सुधार|बदलाव|badlav)\s+([^:\n]{1,120})\s*:\s*(.*)',text)
    if match:
        return match[1].strip(),match[2].strip()
    applied=re.fullmatch(r'(?is)\s*(?:(?:update|revise|change)\s+(?:my\s+|the\s+)?(?:current\s+)?(?:order\s+)?'
                         r'(?:requirements|restrictions)\s+to|(?:इस ऑर्डर की )?शर्तें बदलें|(?:order ki )?shartein badlo)\s+(.+)',text)
    if applied:
        return 'requirements',applied[1].strip()
    instead=re.fullmatch(r'(?is)\s*(?:actually|instead|बल्कि|असल में|balki)\s*[, :]\s*(.+)',text)
    return ('',instead[1].strip()) if instead else None


def correction_index(selector, operations):
    from backend.search import normalized
    name=normalized(selector)
    if name.isdecimal():
        index=int(name)-1
        return index if 0<=index<len(operations) else None
    if not name:
        return 0 if len(operations)==1 else None
    matches=[i for i,op in enumerate(operations) if name in {
        normalized(value) for value in (op.target,op.replacement,op.target_reference,op.replacement_reference) if value}]
    return matches[0] if len(matches)==1 else None


def requirement_revision(selector):
    from backend.search import normalized
    return normalized(selector) in {'requirements','restrictions','शर्तें','पाबंदियां','shartein'}


def search_revision(selector):
    from backend.search import normalized
    return normalized(selector) in {'search','recommendations','खोज','सुझाव','khoj','sujhav'}


def revise_requirements(previous, change):
    """Replace only explicitly stated draft fields; exclusions are additive."""
    if previous is None:
        return change
    update=change.model_dump(exclude_unset=True)
    if previous.budget_paise is not None and 'budget_scope' in update and previous.budget_scope!=update['budget_scope']:
        raise ValueError('Specify whether to keep or replace the previous budget scope.')
    if previous.cuisine and previous.cuisine_hard and change.cuisine and not change.cuisine_hard:
        raise ValueError('State explicitly if the earlier required cuisine should change.')
    if 'request_allergens' in update:
        update['request_allergens']=sorted(set(previous.request_allergens)|set(update['request_allergens']))
    return FoodContinuation.model_validate(previous.model_dump() | update)


# Word boundaries must include combining marks, e.g. Devanagari vowel signs.
def _words(value):
    word = []
    for char in value:
        if category(char)[0] in {'L', 'M', 'N'}:
            word.append(char)
        elif word:
            yield ''.join(word)
            word.clear()
    if word:
        yield ''.join(word)


def verify_checkout_evidence(message, quote):
    """Confirm intent to inspect checkout without dropping a condition or edit."""
    from backend.search import normalized
    quote = quote.strip()
    if not quote or quote not in message:
        raise ValueError('Missing checkout evidence')
    words = set(_words(normalized(message)))
    objects = set('checkout cart basket order total subtotal चेकआउट कार्ट ऑर्डर कुल टोटल'.split())
    actions = set('review preview show check see समीक्षा दिखाओ दिखाएं दिखाइए बताओ बताइए dikhao dikhaao dikhaie batao'.split())
    glue = set('can could may i we you please me my the before a for of mujhe mera meri ka ki ko karein करें का की को मेरा मेरी मुझे जरा ज़रा कृपया'.split())
    if not (objects & words and actions & words) or words - (objects | actions | glue):
        raise ValueError('Checkout request contains unrepresented intent')


def _evidence_span(message, evidence, cursor):
    start = message.find(evidence, cursor)
    if start < 0:
        raise ValueError('Operation evidence is missing, repeated or reordered')
    return start, start + len(evidence)


def _hide_spans(text, spans):
    masked = list(text)
    for start, end in spans:
        masked[start:end] = ' ' * (end - start)
    return ''.join(masked)


def _literal_span(text, literal, cursor=0):
    def word_char(char):
        return category(char)[0] in {'L', 'M', 'N'}
    start = text.find(literal, cursor)
    while start >= 0:
        end = start + len(literal)
        left_bound = start == 0 or not word_char(text[start-1]) or not word_char(literal[0])
        right_bound = end == len(text) or not word_char(text[end]) or not word_char(literal[-1])
        if left_bound and right_bound:
            return start, end
        start = text.find(literal, start+1)
    raise ValueError('Dish name must be quoted as a complete entity')


def _verify_operation_words(operation, residue, quantity, *, negated=False):
    if re.search(r'[-−–—]\s*\d', residue):
        raise ValueError('A signed quantity needs clarification')
    residue, count = _NEGATION.subn(' ',residue)
    if count!=int(negated):
        raise ValueError('The wording and proposed operation polarity differ')
    if operation == 'set':
        residue = re.sub(rf'(?<!\w){_SET_PHRASE}(?!\w)', ' set ', residue)
    words = set(_words(residue))
    directions = {kind for kind, recognized in _OPERATION_WORDS.items() if recognized & words}
    relative_increase = bool(_RELATIVE_INCREASE & words)
    if operation == 'increase':
        valid_direction = directions == {'increase'} or relative_increase and directions in (set(), {'add'})
    elif operation == 'decrease':
        valid_direction = directions in ({'decrease'}, {'remove'})
    else:
        valid_direction = directions == {operation}
    if (
        not valid_direction
        or (relative_increase and operation != 'increase')
        or (operation in {'increase','decrease'} and 'to' in words)
        or (operation == 'set' and 'by' in words)
    ):
        raise ValueError('Operation direction not established')
    numbers = [int(word) if word.isdecimal() else _QUANTITIES[word]
               for word in _words(residue) if word.isdecimal() or word in _QUANTITIES]
    if numbers != ([] if quantity is None else [quantity]):
        raise ValueError('Quantity not independently established')
    consumed = set().union(*_OPERATION_WORDS.values(), _GLUE, _RELATIVE_INCREASE, _QUANTITIES,
                           _CONNECTORS)
    if {word for word in words if not word.isdecimal()} - consumed or any(
            category(char) == 'Sc' for char in residue):
        raise ValueError('Operation contains unrepresented requirements')


def quantity_target_has_requirements(target):
    from backend.search import normalized
    words=set(_words(normalized(target)))
    return bool(contains_condition(target) or _NEGATION.search(target)
                or words & {'only','until','when','without','avoid','budget','allergy','delivery','minutes','सिर्फ','बिना'}
                or any(category(char)=='Sc' for char in target))


def verify_quantity_wording(message, operation, quantity, target, reference):
    """Independently check the complete older quantity grammar before dispatch."""
    from backend.search import normalized
    text=normalized(message)
    if target:
        if quantity_target_has_requirements(target):
            raise ValueError('The target includes unrepresented requirements')
        text=_hide_spans(text,[_literal_span(text,normalized(target))])
    elif reference:
        text=_REFERENCE_PATTERN.sub(' ',text,count=1)
    else:
        text=re.sub(r'(?<!\w)(?:the quantity|quantity|the total|total)(?!\w)',' ',text,count=1)
    direction={'add':'increase','subtract':'decrease'}.get(operation,operation)
    _verify_operation_words(direction,text,None if direction=='remove' else quantity)


def verify_single_edit(message, item_name, operation, quantity, *, has_reference=False):
    """Check a legacy tool against all customer words, not the tool's claims."""
    from backend.search import normalized
    text = normalized(message)
    try:
        span = _literal_span(text,normalized(item_name))
    except ValueError:
        ref = re.search(r'(?<!\w)(?:that item|this item|it|isko|ise|इसे|इसको)(?!\w)',text)
        if not has_reference or not ref:
            raise ValueError('Which current item should I change?') from None
        span = ref.span()
    residue = _hide_spans(text,[span])
    words = list(_words(residue))
    if operation == 'add' and quantity == 1 and not any(w.isdecimal() or w in _QUANTITIES for w in words):
        quantity = None
    _verify_operation_words(operation,residue,quantity)


def verify_replacement(message, items, *, referenced_id=None, cuisine=''):
    """Resolve an exact target or safe cart reference and consume each filter."""
    from backend.search import normalized
    text = normalized(message)
    matches = []
    for item in items:
        try:
            matches.append((item['dish_id'],_literal_span(text,normalized(item['name']))))
        except ValueError:
            continue
    if not matches:
        reference = re.search(r'(?<!\w)(?:that item|this item|it|isko|ise|इसे|इसको)(?!\w)',text)
        if reference:
            matches = [(item['dish_id'],reference.span()) for item in items if item['dish_id']==referenced_id]
        elif len(items)==1:
            matches = [(items[0]['dish_id'],(0,0))]
    if len(matches)>1:
        return None, None
    dish_id,span = matches[0] if matches else (None,(0,0))
    residue = _hide_spans(text,[span])
    if cuisine:
        selector = re.compile(r'(?<!\w)(?:in|from)\s+'+re.escape(normalized(cuisine))+r'(?:\s+cuisine)?(?!\w)')
        residue, matched = selector.subn(' ',residue)
        if matched != 1:
            raise ValueError('Please clarify the cuisine for the replacement.')
    variants = {
        'lower_price':r'\b(?:cheaper|less costly|less expensive|lower[ -]priced|lower price|sasta|सस्ता|सस्ती)\b',
        'lower_spice':r'\b(?:milder|less spicy|less hot|lower spice|kam teekha|कम तीखा|कम तीखी)\b',
    }
    filters = {}
    for field,pattern in variants.items():
        filters[field] = bool(re.search(pattern,residue))
        residue = re.sub(pattern,' ',residue)
    words = set(_words(residue))
    verbs = set('find show suggest replace swap substitute replacement alternative बदलें बदलिए badlo'.split())
    glue = _GLUE | _CONNECTORS | set('a an for instead option choice dish find show suggest replacement substitute alternative swap replace'.split())
    if not words & verbs or words - (verbs | glue):
        raise ValueError('Please clarify the remaining replacement requirements.')
    return dish_id,{**filters,'cuisine':cuisine}


def verify_requirements(message, interpreted_fields):
    """Compare every submitted field with independently parsed requirements."""
    text = re.sub(r'(?i)^\s*(?:for (?:this|the) order\s+)?(?:please\s+)?','',message)
    text = re.sub(r'(?i)\b((?:require|use) (?:vegetarian|veg|jain|eggetarian))\s+dishes\b',r'\1',text)
    checked = extract(text,requirements_only=True)
    if checked is None or checked.requirements is None:
        raise ValueError('Please clarify the unverified restrictions.')
    expected = checked.requirements
    fields = type(expected)(**interpreted_fields)
    if expected != fields:
        raise ValueError('A proposed requirement is missing or differs from your request.')
    return expected


def recommendation_position(text, count):
    """Interpret only explicit ordinal or option references, using visible order."""
    from backend.search import normalized
    text = normalized(text)
    if text in _REFERENCES:
        if count != 1:
            raise ValueError('Ambiguous recommendation')
        return 0
    ordinal_words = {
        'first':1, 'second':2, 'third':3, 'fourth':4, 'fifth':5,
        'पहला':1, 'पहली':1, 'दूसरा':2, 'दूसरी':2, 'तीसरा':3, 'तीसरी':3,
        'pehla':1, 'pehli':1, 'dusra':2, 'doosra':2, 'teesra':3,
    }
    parts = list(_words(text))
    selectors = {'option', 'choice', 'one', 'विकल्प', 'वाला', 'वाली', 'wala', 'wali'}
    words = [word for word in parts if word not in selectors]
    explicit = bool(set(parts) & selectors)
    if len(words)==1 and words[0] in ordinal_words:
        return ordinal_words[words[0]] - 1
    if len(words)==1 and explicit and words[0].isdecimal():
        return int(words[0]) - 1
    return None


def validate_model_draft(message, raw, current_items, *, referenced_dish_id=None,
                         resolve_recommendation=None):
    """Verify full evidence coverage, operation direction and unique references."""
    from backend.search import normalized
    if not isinstance(message, str) or not isinstance(current_items, list):
        raise ValueError('Invalid evidence')
    draft = ModelDraft.model_validate(raw)
    if draft.unresolved_requirements:
        raise ValueError('Clarification required')

    operations = []
    spans = []
    cursor = 0
    for item in draft.operations:
        span = _evidence_span(message, item.evidence, cursor)
        spans.append(span)
        cursor = span[1]
        text = normalized(item.evidence)
        target = item.target.strip()
        replacement = item.replacement.strip() if item.replacement is not None else None
        if not target or (item.replacement is not None and not replacement):
            raise ValueError('Dish reference is empty')
        entity_spans = [_literal_span(text, normalized(target))]
        if replacement:
            entity_spans.append(_literal_span(text, normalized(replacement), entity_spans[0][1]))
        _verify_operation_words(item.operation, _hide_spans(text, entity_spans), item.quantity,
                                negated=item.negated)

        target_id = replacement_id = target_reference = replacement_reference = None
        if item.operation == 'add' and resolve_recommendation:
            resolved = resolve_recommendation(target)
            if resolved:
                target_reference=target
                target, target_id = resolved
        elif cart_position(target) is not None:
            index=cart_position(target)
            if item.operation=='add' or not 0<=index<len(current_items):
                raise ValueError('Cart position unavailable')
            target_reference=target
            target=current_items[index].get('name')
            target_id=current_items[index].get('dish_id')
            if not target or not target_id:
                raise ValueError('Reference unavailable')
        elif normalized(target) in _REFERENCES:
            matches = ([entry for entry in current_items if entry.get('dish_id') == referenced_dish_id]
                       if referenced_dish_id is not None else current_items)
            if len(matches) != 1:
                raise ValueError('Ambiguous reference')
            target = matches[0].get('name')
            target_id = matches[0].get('dish_id')
            if not isinstance(target, str) or not target.strip():
                raise ValueError('Reference unavailable')
        if replacement and resolve_recommendation:
            resolved = resolve_recommendation(replacement)
            if resolved:
                replacement_reference=replacement
                replacement, replacement_id = resolved
        operations.append(ResolvedOperation(operation=item.operation, target=target,
            quantity=item.quantity, replacement=replacement, negated=item.negated, target_id=target_id,
            replacement_id=replacement_id,target_reference=target_reference,
            replacement_reference=replacement_reference))

    requirements = None
    if draft.requirements_evidence is not None:
        evidence = draft.requirements_evidence
        if not evidence:
            raise ValueError('Unverified requirements')
        start, end = _evidence_span(message, evidence, 0)
        if any(start < right and left < end for left, right in spans):
            raise ValueError('Overlapping requirement evidence')
        # Only deterministic, narrowing constraints can enter the transaction.
        condition = re.sub(r'(?i)^\s*only\s+if\s+', '', evidence)
        checked = extract(condition,requirements_only=True)
        if checked is None or checked.requirements is None:
            raise ValueError('Unverified requirements')
        requirements = checked.requirements
        spans.append((start, end))
    remainder = normalized(_hide_spans(message, spans))
    if set(_words(remainder)) - _CONNECTORS or any(category(char) == 'Sc' for char in remainder):
        raise ValueError('Unrepresented request words')
    return Intent(operations=operations, requirements=requirements)


def requirement_clause(part):
    """Normalize independently understood full clauses before policy parsing."""
    part=re.sub(r'(?i)^\s*(?:only\s+if|केवल\s+अगर|सिर्फ\s+अगर|sirf\s+agar)\s+','',part)
    if re.fullmatch(r'(?i)(?:केवल\s+|sirf\s+)?(?:शाकाहारी|shakahari)(?:\s+ही)?',part):
        return 'vegetarian'
    exclusion=re.fullmatch(r'(?i)(?:बिना|bina)\s+([\w\u0900-\u097f -]{1,60})',part)
    if exclusion:
        name=exclusion[1]
        if set(_words(name.casefold())) & {'aur','ya','और','या','मिनट','minute','minutes','बजट','budget','अगर','agar'}:
            return part
        return 'avoid '+{'मूंगफली':'peanut','मूँगफली':'peanut','दूध':'milk','अंडा':'egg'}.get(name,name)
    eta=re.fullmatch(r'(?i)([0-9]{1,4})\s+(?:मिनट\s+के\s+अंदर|minutes?\s+ke\s+andar)',part)
    if eta:
        return f'within {eta[1]} minutes'
    spice=re.fullmatch(r'(?i)(अधिकतम|न्यूनतम|adhiktam|nyuntam)\s+(?:मसाला\s+स्तर|spice\s+level)\s+([1-5])',part)
    if spice:
        bound='maximum' if spice[1].casefold() in ('अधिकतम','adhiktam') else 'minimum'
        return f'{bound} spice level {spice[2]}'
    budget=re.fullmatch(r'(?i)(?:कुल बजट|kul budget|प्रति डिश बजट|per dish budget)\s+(₹\s*[0-9]+(?:\.[0-9]{1,2})?)',part)
    if budget:
        scope='per dish' if part.casefold().startswith(('प्रति','per')) else 'total'
        return f'budget {budget[1]} {scope}'
    return part


def cart_position(text):
    """Disambiguate explicit cart ordinals from recommendation ordinals."""
    from backend.search import normalized
    name=normalized(text)
    match=re.fullmatch(r'(?:cart item|item in cart|कार्ट आइटम|cart ka item)\s+(\d{1,2})',name)
    return int(match[1])-1 if match else None


def extract(message, *, requirements_only=False, allow_single=False, applied_revision=False):
    """Interpret complete explicit clauses only; unknown text is never discarded."""
    text=re.sub(r'(?i)(\b(?:spice(?:\s+level)?\s+)?between\s+[1-5])\s+and\s+([1-5]\b)',
                r'\1 to \2',message.strip().rstrip('.!'))
    connectors=r'and|then|but|और|फिर|लेकिन|aur|phir|lekin' if requirements_only or applied_revision else r'and|then|but'
    parts = re.split(rf'(?i)\s*,?\s+(?:{connectors})\s+',text)
    if not (1 if requirements_only or allow_single else 2) <= len(parts) <= 8:
        return None
    numbers = {'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10,
               'ek':1,'do':2,'teen':3,'char':4,'chaar':4,'paanch':5}
    num = r'(?:one|two|three|four|five|six|seven|eight|nine|ten|ek|do|teen|char|chaar|paanch|\d{1,2})'
    output=[]; requirements={}; allergens=[]; removed=[]
    for part in parts:
        part = re.sub(r'(?i)^\s*please\s+', '', part).strip()
        prefix=re.match(r"(?i)^(?:do\s+not|don['’]t|never)\s+",part)
        if prefix:
            negative=re.fullmatch(r'(?i)(add|remove|replace|swap)\s+(?:the\s+)?(.+)',part[prefix.end():])
            if not negative:
                return None
            action,target=negative.groups()
            if re.search(r'(?i)\b(?:with|without|if|unless|instead|or|only|under|above|not)\b|[₹?:]',target):
                return None
            kind='replace' if action.casefold()=='swap' else action.casefold()
            if kind=='add':
                amount=re.fullmatch(rf'(?i)({num})\s+(?:portions?\s+of\s+)?(?:the\s+)?(.+)',target)
                if amount:
                    target=amount[2]
            try:
                output.append(ResolvedOperation(operation=kind,target=target.strip(),negated=True))
            except ValueError:
                return None
            continue
        part=requirement_clause(part)
        if applied_revision:
            withdrawal=re.fullmatch(r'(?i)(?:allow|permit|अब अनुमति दें|ab allow karo)\s+([\w\u0900-\u097f -]{1,60})',part)
            if withdrawal:
                name=withdrawal[1].strip()
                if set(_words(name.casefold())) & {'only','if','or','except','budget','under','above','without','minutes','spice','अगर','या','agar','bina'}:
                    return None
                from backend.policy import normalize_allergen
                removed.append(normalize_allergen({'मूंगफली':'peanut','दूध':'milk','अंडा':'egg'}.get(name,name)))
                continue
        if requirements_only:
            cuisine=re.fullmatch(r'(?i)(?:prefer|पसंद|pasand)\s+([\w -]{1,80})\s+(?:cuisine|व्यंजन)',part)
            if cuisine:
                if 'cuisine' in requirements:return None
                requirements.update(cuisine=cuisine[1].strip(),cuisine_hard=False)
                continue
        diet=re.fullmatch(r'(?i)(?:(?:use|require)\s+)?(?:diet\s+)?(vegetarian|veg|jain|eggetarian|nonveg)(?:\s+only)?',part)
        allergen=re.fullmatch(r'(?i)(?:avoid|exclude|without|no)\s+([\w\u0900-\u097f -]{1,80})',part)
        if diet:
            if 'requested_diet' in requirements:return None
            value=diet.group(1).casefold();requirements['requested_diet']='veg' if value in ('veg','vegetarian') else value
            continue
        if allergen:
            name=allergen.group(1).strip()
            if (contains_condition(name) or re.search(
                    r'(?i)\b(?:and|or|but|also|then|only|except|no|avoid|without|under|within|delivery|mins?|minutes?|allerg\w*|budget|spic\w*)\b',name)):
                return None
            from backend.policy import normalize_allergen
            allergens.append(normalize_allergen(name));continue
        from backend.combined_request import ETA, SPICE_MAX, SPICE_MIN, SPICE_RANGE, explicit_spice_bounds
        eta = ETA.fullmatch(part)
        if eta:
            if 'max_eta_minutes' in requirements:
                return None
            minutes = int(eta.group(2)) - (eta.group(1).casefold() == 'under')
            if not 0 <= minutes <= 1440:
                return None
            requirements['max_eta_minutes'] = minutes
            continue
        spice=explicit_spice_bounds(part)
        if spice is not None:
            if (not any(pattern.fullmatch(part) for pattern in (SPICE_RANGE,SPICE_MIN,SPICE_MAX))
                    or 'min_spice_level' in requirements or 'max_spice_level' in requirements):
                return None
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
            ('replace', rf'(?:replace|swap)\s+(?:the\s+)?(.+?)\s+(?:with|for)\s+(?:the\s+)?(.+)'),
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
        if any(re.search(r'(?i)\b(?:without|avoid|except|no|if|unless|budget|under|below|within|allerg\w*|spic\w*|diet\w*|or|but|also)\b|₹', x)
               for x in (target, replacement or '')): return None
        try: output.append(ResolvedOperation(operation=kind,target=target.strip(),quantity=quantity,replacement=replacement.strip() if replacement else None))
        except ValueError: return None
    if requirements_only and output:return None
    if set(allergens)&set(removed):return None
    if allergens:requirements['request_allergens']=sorted(set(allergens))
    try:return Intent(operations=output,requirements=FoodContinuation.model_validate(requirements) if requirements else None,
                      remove_order_allergens=sorted(set(removed)))
    except ValueError:return None
