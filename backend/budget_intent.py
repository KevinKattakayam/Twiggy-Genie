"""Conservative interpretation of explicit currency amounts, never authorization."""
from decimal import Decimal, InvalidOperation
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class BudgetIntent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['review', 'clarify']
    budget_paise: int | None = Field(default=None, strict=True, ge=0, le=1_000_000_000)
    per_item_budget_paise: int | None = Field(default=None, strict=True, ge=0, le=1_000_000_000)
    clear_per_item_budget: bool = False
    direction: Literal['increase', 'decrease'] | None = None
    pending_amount_paise: int | None = Field(default=None, strict=True, ge=0, le=1_000_000_000)
    continuation_required: bool = False
    reason: Literal['explicit_scopes', 'ambiguous', 'mixed_or_unsupported', 'scope_needed', 'whole_removal_unsupported', 'unsupported_change']
    source: Literal['user_text'] = 'user_text'


NUMBER = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?'
AMOUNT = re.compile(
    rf'(?i)(?:(?:₹|\brs\.?|\binr)\s*({NUMBER})(?!\d|,\d|\.\d)'
    rf'|\b({NUMBER})\s*(?:rupees|rs)\b'
    # The app and organizer catalog are INR-only. Accept an unmarked number
    # only when an explicit budget operator makes that reading clear. Leave
    # ordinary quantities and ETA numbers to their own parsers.
    rf'|\b(?:under|below|less\s+than|at\s+most|up\s+to|within)\s+({NUMBER})(?!\d|,\d|\.\d)(?!\s*(?:minutes?|mins?))'
    rf')')
CURRENCY = re.compile(r'(?i)₹|\b(?:rs\.?|inr|rupees)\b')
ITEM = re.compile(r'(?i)\b(?:each|per\s+(?:dish|item|portion))\b')
WHOLE = re.compile(r'(?i)\b(?:total|everything|whole\s+(?:order|cart)|entire\s+(?:order|cart)|order\s+total)\b')
SCOPE_WORDS = frozenset('a all an and at be below budget but cap cart ceiling change cost decrease dish each entire everything for from increase is it keep less limit lower make maximum most my of order per please portion price raise reduce set should than the to total under up want whole within'.split())


def interpret_budget(message: str) -> BudgetIntent | None:
    """Interpret explicit per-clause currency and scope; ambiguous means no action."""
    if re.fullmatch(r'(?i)\s*(?:please\s+)?(?:remove|clear)\s+(?:the\s+)?per[ -](?:dish|item|portion)\s+(?:budget|limit)(?:\s+please)?[.!]?\s*', message):
        return BudgetIntent(status='review', reason='explicit_scopes', clear_per_item_budget=True)
    if re.search(r'(?i)\b(?:remove|clear)\b.*\b(?:budget|limit)\b', message):
        return BudgetIntent(status='clarify', reason='whole_removal_unsupported')
    unclear = BudgetIntent(status='clarify', reason='ambiguous')
    # Relative changes and negations cannot safely be turned into absolute limits.
    budget_context = bool(CURRENCY.search(message) or AMOUNT.search(message) or
        re.search(r'(?i)\b(?:budget|price|cost|spend|money)\b', message))
    if budget_context and (re.search(r"(?i)\b(?:don't|not|never|without)\b", message)
            or re.search(r'(?i)\b(?:at\s+least|minimum|more\s+than|greater\s+than|above|over)\b', message)
            or re.search(r'(?i)\b(?:increase|raise|lower|decrease|reduce)\b.*\bby\b', message)
            or (re.search(r'(?i)\b(?:increase|raise|lower|decrease|reduce)\b', message)
                and not re.search(r'(?i)\bto\b', message))):
        return BudgetIntent(status='clarify', reason='unsupported_change')
    values = {}
    clauses = re.split(r'(?i)\s*(?:,\s*(?=but\b|and\b)|;|\bbut\b|\band\b)\s*', message)
    all_amounts = list(AMOUNT.finditer(message))
    if not all_amounts:
        if re.search(r'(?i)\b(?:under|below|less\s+than|within|in)\s+\d{1,4}\s*(?:minutes?|mins?)\b', message):
            return None
        return unclear if CURRENCY.search(message) or re.search(
            r'(?i)\b(?:under|below|less\s+than|at\s+most|up\s+to|within)\b', message) else None
    if not 1 <= len(all_amounts) <= 2:
        return unclear
    increasing = bool(re.search(r'(?i)\b(?:increase|raise)\b', message))
    decreasing = bool(re.search(r'(?i)\b(?:lower|decrease|reduce)\b', message))
    if (increasing and decreasing) or ((increasing or decreasing) and len(all_amounts) != 1):
        return unclear
    remainder = AMOUNT.sub('', message)
    # A visible food quantity is not another monetary amount; it will not be
    # acted on, and the user must repeat the food request after approval.
    quantity_removed = re.sub(r'(?i)\b\d+\s+(?:portions?|plates?|dishes?|items?)\b', '', remainder)
    if re.search(r'\d', quantity_removed):
        return BudgetIntent(status='clarify', reason='mixed_or_unsupported')
    # Do not discard food targets, quantity requests, or other instructions
    # when translating an utterance into a global order constraint.
    words = re.findall(r'[^\W\d_]+', remainder.casefold(), flags=re.UNICODE)
    mixed = any(word not in SCOPE_WORDS for word in words)
    for clause in clauses:
        amounts = list(AMOUNT.finditer(clause))
        if not amounts:
            continue
        if len(amounts) != 1:
            return unclear
        item, whole = bool(ITEM.search(clause)), bool(WHOLE.search(clause))
        if not item and not whole and len(all_amounts) == 1 and not (increasing or decreasing):
            number = next(value for value in amounts[0].groups() if value is not None).replace(',', '')
            try:
                amount = Decimal(number) * 100
            except InvalidOperation:
                return unclear
            if amount != amount.to_integral_value() or not 0 <= amount <= 1_000_000_000:
                return unclear
            if re.search(r'(?i)\b(?:under|below|less\s+than)\b', clause):
                if amount == 0:
                    return unclear
                amount -= 1
            return BudgetIntent(status='clarify', reason='scope_needed', pending_amount_paise=int(amount),
                                continuation_required=mixed)
        if item == whole:
            return unclear
        scope = 'per_item_budget_paise' if item else 'budget_paise'
        if scope in values:
            return unclear
        number = next(value for value in amounts[0].groups() if value is not None).replace(',', '')
        try:
            amount = Decimal(number) * 100
        except InvalidOperation:
            return unclear
        if amount != amount.to_integral_value() or not 0 <= amount <= 1_000_000_000:
            return unclear
        # Money is stored in integer paise, so a strict upper bound is one
        # paise below the stated amount. Do not silently treat it as inclusive.
        if re.search(r'(?i)\b(?:under|below|less\s+than)\b', clause):
            if amount == 0:
                return unclear
            amount -= 1
        values[scope] = int(amount)
    if len(values) != len(all_amounts):
        return unclear
    return BudgetIntent(status='review', reason='explicit_scopes',
                        direction='increase' if increasing else 'decrease' if decreasing else None,
                        continuation_required=mixed, **values)


def scope_answer(message: str) -> Literal['whole', 'item', 'cancel'] | None:
    """Only an immediate, explicit scope answer resolves a pending amount."""
    text = ' '.join(message.casefold().replace('’', "'").split()).rstrip('.!?।').strip()
    text = re.sub(r"^(?:please )?(?:(?:i meant|i mean|it is|it's|that is|that's|the budget is) )?"
                  r'(?:for )?(?:the )?', '', text)
    text = re.sub(r'\s+please$', '', text).strip()
    if text in {'total', 'total budget', 'whole budget', 'whole order', 'whole cart', 'entire order', 'entire cart', 'order total', 'everything',
                'पूरे ऑर्डर', 'पूरे ऑर्डर का', 'पूरे ऑर्डर के लिए', 'कुल बजट',
                'poore order', 'poore order ka', 'poore order ke liye', 'pura order', 'total ka'}:
        return 'whole'
    if text in {'each', 'per dish', 'per item', 'per portion', 'each dish', 'each item', 'each portion', 'each dish budget', 'per item budget', 'per dish budget',
                'हर डिश', 'हर डिश का', 'हर डिश के लिए', 'प्रति डिश', 'प्रति आइटम',
                'har dish', 'har dish ka', 'har dish ke liye', 'har item ka', 'ek dish ka'}:
        return 'item'
    if text in {'cancel', 'no', 'never mind', 'nevermind', 'रद्द करें', 'छोड़िए', 'rehne do', 'chhodo'}:
        return 'cancel'
    return None


def pending_is_valid(pending: dict, uid: int, now: float) -> bool:
    """Pending questions are user-bound and fail closed at their deadline."""
    expiry = pending.get('expires_at')
    return pending.get('uid') == uid and type(expiry) in (float, int) and now < expiry
