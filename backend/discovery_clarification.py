"""Non-authorizing clarification for a read-only discovery request."""
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend import budget_intent, combined_request, food_continuation, multilingual_draft


Language = Literal['en', 'hi', 'hinglish']
PRIORITY = ('allergens', 'diet', 'negation', 'correction', 'reference', 'delivery_time',
            'quantity', 'budget_scope', 'qualitative_spice', 'other')


class PendingDiscovery(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    criteria: food_continuation.FoodContinuation
    unresolved: list[multilingual_draft.Clarification] = Field(min_length=1, max_length=12)
    fingerprint: str
    deadline: float
    language: Language
    quantity_confirmed: bool = False


def language_for(message: str) -> Language:
    if re.search(r'[\u0900-\u097f]', message):
        return 'hi'
    if re.search(r'(?i)\b(?:chahiye|dikhao|batao|mujhe|kitne|karo|wala|wali|ke liye|ke bina)\b', message):
        return 'hinglish'
    return 'en'


QUESTIONS = {
    'allergens': ('Which allergens should I exclude? Name each ingredient, or write “allergens:” and the labels.',
                  'किन एलर्जन को हटाना है? हर सामग्री का नाम बताइए या “एलर्जी:” के बाद नाम लिखिए।',
                  'Kaun se allergens hataane hain? Naam bataiye ya “allergens:” ke baad labels likhiye.'),
    'diet': ('Which diet should I use: vegetarian, Jain, eggetarian or nonvegetarian?',
             'कौन सा आहार रखें: शाकाहारी, जैन, एगेटेरियन या मांसाहारी?',
             'Kaunsi diet rakhein: veg, Jain, eggetarian ya nonveg?'),
    'reference': ('Which dish or restaurant did you mean? Reply with “dish:” or “restaurant:” and the name.',
                  'कौन सी डिश या रेस्तरां? “डिश:” या “रेस्तरां:” के बाद नाम लिखिए।',
                  'Kaunsi dish ya restaurant? “dish:” ya “restaurant:” ke baad naam likhiye.'),
    'delivery_time': ('What is the maximum delivery time in minutes?',
                      'डिलीवरी के लिए अधिकतम कितने मिनट रखूँ?',
                      'Delivery ke liye zyada se zyada kitne minute?'),
    'quantity': ('How many portions should I search for?',
                 'कितने हिस्सों के लिए खोजूँ?',
                 'Kitne portions ke liye search karun?'),
    'budget_scope': ('Is that budget for the whole order or for each dish?',
                     'यह बजट पूरे ऑर्डर का है या हर डिश का?',
                     'Budget poore order ka hai ya har dish ka?'),
    'qualitative_spice': ('What listed spice level or range from 1 to 5 should I use?',
                          '1 से 5 तक तीखेपन का कौन सा स्तर या दायरा रखें?',
                          '1 se 5 tak kaunsa spice level ya range rakhein?'),
}
RESTATE = (
    'Send /new, then restate the full search with the restrictions you want to keep.',
    'पहले /new भेजिए, फिर सभी ज़रूरी शर्तों के साथ पूरी खोज लिखिए।',
    'Pehle /new bhejiye, phir puri search aur uski shartein dobara likhiye.',
)


def budget_scope_equivalent(criteria, cart) -> bool:
    """The saved subtotal ceiling can prove both readings redundant.

    The same proof holds for every quantity. An empty cart and one proposed
    portion alone are insufficient because the customer can change the count.
    """
    ceiling = cart['constraints']['budget_paise']
    return type(ceiling) is int and 0 <= ceiling <= criteria.budget_paise


def assess(criteria, unresolved, cart):
    reasons = set(unresolved)
    if criteria.spice_required:
        reasons.add('qualitative_spice')
    if criteria.budget_scope == 'unknown':
        reasons.add('budget_scope')
    if ('budget_scope' in reasons and criteria.budget_paise is not None
            and budget_scope_equivalent(criteria, cart)):
        # Keep the amount in the resulting request so a later explicit review
        # does not accidentally loosen it. Approvals remain revision-bound.
        criteria = criteria.model_copy(update={'budget_scope': 'food_subtotal'})
        reasons.remove('budget_scope')
    return criteria, [key for key in PRIORITY if key in reasons]


def question(pending):
    reason = pending.unresolved[0]
    localized = QUESTIONS.get(reason, RESTATE)
    if reason == 'budget_scope' and pending.criteria.budget_paise is None:
        localized = ('What is the budget amount and scope? For example, “₹500 total”.',
                     'बजट की राशि और दायरा क्या है? जैसे “₹500 पूरे ऑर्डर का”।',
                     'Budget kitna hai aur kis liye? Jaise “₹500 poore order ka”.')
    return localized[('en', 'hi', 'hinglish').index(pending.language)]


def cancelled(message):
    # A bare "no" can be an attempted answer to a diet or exclusion question.
    return budget_intent.scope_answer(message) == 'cancel' and message.casefold().strip().rstrip('.!?।') != 'no'


def answer(pending, message, *, known_allergens):
    """Apply one explicit answer and preserve every unrelated typed criterion.

    A correction or arbitrary statement cannot silently remove a hard rule.
    Unrecognized answers leave the question pending.
    """
    reason = pending.unresolved[0]
    text = ' '.join(unicodedata.normalize('NFC', message).casefold().split()).rstrip('.!?।').strip()
    changes = {}
    criteria = pending.criteria
    if reason == 'budget_scope':
        scope = budget_intent.scope_answer(text)
        if criteria.budget_paise is not None and scope in ('whole', 'item'):
            changes['budget_scope'] = 'food_subtotal' if scope == 'whole' else 'per_item'
        elif criteria.budget_paise is None:
            stated = re.fullmatch(rf'(₹\s*{budget_intent.NUMBER})\s+(.+)', text)
            if stated and (scope := budget_intent.scope_answer(stated[2])) in ('whole', 'item'):
                parsed = budget_intent.interpret_budget(f"{stated[1]} {'total' if scope == 'whole' else 'each'}")
                if parsed and parsed.status == 'review':
                    changes.update(
                        budget_paise=parsed.budget_paise if scope == 'whole' else parsed.per_item_budget_paise,
                        budget_scope='food_subtotal' if scope == 'whole' else 'per_item',
                    )
    elif reason == 'quantity':
        quantity = food_continuation.portion_answer(text) or food_continuation.portion_count(text)
        if quantity is not None:
            changes['quantity'] = quantity
    elif reason == 'delivery_time':
        bound = re.fullmatch(r'(?:at most |maximum |अधिकतम |zyada se zyada )?(\d{1,4})'
                             r'(?:\s*(?:mins?|minutes?|मिनट))?', text)
        if bound and int(bound[1]) <= 1440:
            limit = int(bound[1])
            changes['max_eta_minutes'] = min(limit, criteria.max_eta_minutes) if criteria.max_eta_minutes is not None else limit
    elif reason == 'qualitative_spice':
        explicit = combined_request.explicit_spice_bounds(text)
        if explicit is None:
            level = re.fullmatch(r'(?:spice level |तीखापन |मिर्च स्तर )?([1-5१-५])'
                                 r'(?:\s*(?:-|to|से)\s*([1-5१-५]))?', text)
            if level:
                explicit = (int(level[1]), int(level[2])) if level[2] else (int(level[1]), int(level[1]))
        if explicit is not None:
            low, high = explicit
            minima = [value for value in (low, criteria.min_spice_level) if value is not None]
            maxima = [value for value in (high, criteria.max_spice_level) if value is not None]
            changes.update(spice_required=False, min_spice_level=max(minima, default=None),
                           max_spice_level=min(maxima, default=None))
    elif reason == 'diet':
        diet = {
            'vegetarian':'veg', 'veg':'veg', 'शाकाहारी':'veg', 'shakahari':'veg',
            'jain':'jain', 'जैन':'jain', 'eggetarian':'eggetarian', 'एगेटेरियन':'eggetarian',
            'nonveg':'nonveg', 'nonvegetarian':'nonveg', 'non veg':'nonveg',
            'मांसाहारी':'nonveg', 'maansahari':'nonveg',
        }.get(text)
        if diet:
            rank = {None:0, 'nonveg':1, 'eggetarian':2, 'veg':3, 'jain':4}
            if rank[diet] >= rank[criteria.requested_diet]:
                changes['requested_diet'] = diet
    elif reason == 'allergens':
        from backend.policy import normalize_allergen
        explicit = re.match(r'^(?:allergens?|एलर्जी)\s*:\s*', text)
        clean = text[explicit.end():] if explicit else re.sub(r'^(?:exclude |avoid |without |no )', '', text)
        names = {normalize_allergen(item) for item in re.split(r'\s*(?:[,;،]|\band\b|\baur\b|\bऔर\b)\s*', clean)}
        literal_names = (explicit and all(1 <= len(name) <= 120 and any(char.isalpha() for char in name)
                         and not re.search(r'\b(?:or|ya|या|except|allow|maybe)\b|[:!?]', name) for name in names))
        if names and '' not in names and (names <= known_allergens or literal_names):
            changes['request_allergens'] = sorted(set(criteria.request_allergens) | names)
    elif reason == 'reference':
        reference = re.fullmatch(r'(?i)(dish|restaurant|डिश|रेस्तरां)\s*:\s*(.+)', message.strip())
        if reference:
            field = 'food_query' if reference[1].casefold() in ('dish', 'डिश') else 'restaurant_query'
            changes[field] = reference[2].strip()
    if not changes:
        return None
    return food_continuation.FoodContinuation.model_validate(criteria.model_dump() | changes), pending.unresolved[1:]
