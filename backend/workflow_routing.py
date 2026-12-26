"""Conservative grammar for explicit, read-only current-basket review requests.

This is not a language classifier: unmatched text must go through normal
interpretation. In particular, no extra restrictions or named items are lost.
"""
from dataclasses import dataclass
import re

@dataclass(frozen=True)
class WorkflowRequest:
    action: str
    asserted_unavailable_items: int | None = None
    preserve_unaffected: bool = False

_BASKET = r'(?:basket|meal plan|allocation)'
_MEALS = r'(?:meal slots|meals|basket|meal plan|allocation|order)'
_REPAIR_TARGET = r'(?:meal slots|meals|basket|meal plan|allocation)'
_PREFIX = r'(?:(?:please|kindly)\s+)?'
_ALLOCATE = re.compile(_PREFIX+r'(?:find|build|prepare|create|show|plan)\s+(?:(?:a|the|one)\s+)?(?:(?:complete|full|whole)\s+)?'+_BASKET+r'\s+for\s+(?:(?:all|each)\s+)?(?:(?:the|these|my|our|current)\s+)?'+_MEALS+r'\Z')
_REPAIR = re.compile(_PREFIX+r'(?:repair|fix)\s+(?:(?:all|the|my|current|our)\s+)?'+_REPAIR_TARGET+r'(?:\s+(?:preserving|keeping|while preserving|while keeping)\s+(?:(?:the|my|our)\s+)?(?:locked\s+(?:choice|choices|selection|selections|meals|items)(?:\s+and\s+(?:all\s+)?(?:other\s+)?unaffected\s+(?:selections|choices|meals|items))?|(?:all\s+)?(?:the\s+)?unaffected\s+(?:selections|choices|meals|items)|everything\s+else\s+(?:the\s+)?same))?\Z')
_UNAVAILABLE = re.compile(r'(?P<count>one|a|an|the|some)\s+(?:(?:selected|current|ordered)\s+)?(?:dish|dishes|item|items|meal|meals)\s+(?:is|are|has become|have become)\s+(?:unavailable|out of stock)\Z')
_AFTER = re.compile(r'(?P<action>.+?)\s+after\s+(?:the|an?)\s+(?:unavailable|out of stock)\s+(?:dish|item|meal)\Z')

def qualitative_spice(message):
    """Recognize a narrow explicit single-meal request; never infer a number."""
    if not isinstance(message,str):return False
    text=' '.join(message.casefold().split()).strip(' .!')
    return bool(re.fullmatch(r'(?:(?:please )?make (?:my|this) meal spicy|i want a spicier meal)',text))

def basket_blocker(message):
    """Fail closed when a model basket call could omit new constraints or a decision."""
    text=' '.join(message.casefold().split())
    if re.search(r"\b(?:not|never|don't|dont|do not|if|whether|would|hypothetically|hypothetical|imagine|suppose|place|checkout|pay|purchase|confirm)\b",text): return 'decision'
    if re.match(r'^(?:what|why|how|when|where|whether)\b',text): return 'decision'
    if '?' in text and re.search(r'\b(?:why|what|how|whether|could|should)\b',text): return 'decision'
    if re.search(r"\b(?:without|avoid|exclude|excluding|except|allerg\w*|no|free|vegan|vegetarian|jain|eggetarian|halal|gluten|dairy|milk|peanuts?|nuts?|eggs?|spic\w*|budget|under|above|below|maximum|minimum|minutes?|eta|portions?|quantit\w*|low|high|sodium|sugar|calories|protein|keto|organic|ingredients?|cheaper)\b|₹|\d",text): return 'constraints'
    if re.search(r'\b(?:this|that|first|second|third|fourth|expensive|cheapest|swap|replace|remove)\b',text): return 'reference'
    return None


def classify(message):
    if not isinstance(message,str) or len(message)>600 or '?' in message: return None
    text=' '.join(message.casefold().split())
    if re.search(r"\b(?:not|no|never|don't|dont|do not|without|unless|if|whether|would|could|should|maybe|might|hypothetically)\b",text): return None
    parts=[part.strip(' ,.!') for part in text.split('.') if part.strip(' ,.!')]
    if len(parts)==1:
        clause=parts[0].replace(',',' ')
        clause=' '.join(clause.split())
        if _ALLOCATE.fullmatch(clause): return WorkflowRequest('allocation')
        if _REPAIR.fullmatch(clause): return WorkflowRequest('repair',preserve_unaffected=bool(re.search(r'\b(?:unaffected|everything else)\b',clause)))
        after=_AFTER.fullmatch(clause)
        if after and _REPAIR.fullmatch(after['action']): return WorkflowRequest('repair',1,bool(re.search(r'\b(?:unaffected|everything else)\b',after['action'])))
    if len(parts)==2:
        prefix=_UNAVAILABLE.fullmatch(parts[0])
        clause=' '.join(parts[1].replace(',',' ').split())
        if prefix and _REPAIR.fullmatch(clause):
            return WorkflowRequest('repair',1 if prefix['count'] in {'one','a','an'} else None,
                                   bool(re.search(r'\b(?:unaffected|everything else)\b',clause)))
    return None
