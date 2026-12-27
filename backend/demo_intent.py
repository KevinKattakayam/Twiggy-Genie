"""Small, conservative request parsing for the explicitly labelled demo provider.

This is not an NLP parser. It extracts only literal food-name and cuisine
phrases from a few common request frames. The commerce API remains the
authority for eligibility.
"""
import re
import unicodedata


def unspecified_meal(message):
    """Recognize a meal request that supplies neither a choice nor a hard limit."""
    return bool(re.fullmatch(
        r"(?i)\s*(?:(?:please\s+)?(?:suggest|find|recommend|show)(?:\s+me)?\s+|"
        r"(?:i want|i would like|i'd like)\s+)?"
        r"(?:something|anything)(?:\s+(?:good|nice|tasty|delicious|to eat))?\s*[.!?]?\s*",message))


def literal_food_query(message):
    text = ' '.join(message.casefold().strip().split())
    if (re.search(r'\b(?:spicy|mild|spice|minute|minutes|mins?|under|within|allergic|allergy|no|without|free from|vegetarian|vegan|jain|eggetarian|non-veg|budget)\b', text)
            or re.search(r'₹|\b(?:rs\.?|inr)\s*\d|\b\d+\s*(?:rupees?|minutes?|mins?)\b', text)):
        return None
    frames = (
        r"(?:i want|i'd like|i would like|can i have|could i get|please show me)\s+(?:some\s+|a\s+|an\s+)?(.+)",
        r"(.+?)\s+please",
    )
    candidate = None
    for frame in frames:
        match = re.fullmatch(frame, text)
        if match:
            candidate = match.group(1).strip(' .!?')
            break
    if not candidate:
        return None
    candidate = re.split(r"\s+(?:under|within|arriving|that arrives|i am allergic|i'm allergic|with no|without)\b|,", candidate, maxsplit=1)[0].strip()
    candidate = re.sub(r'^(?:something|anything|food|a dish)\s+', '', candidate)
    if not candidate or candidate in {'something', 'anything', 'food'} or len(candidate) > 100:
        return None
    return candidate


def literal_cuisine_query(message):
    """Extract only an explicit '<cuisine> food/cuisine' phrase, without guessing synonyms."""
    text = ' '.join(message.casefold().split())
    if (re.search(r'\b(?:under|within|minute|minutes|mins?|spicy|mild|spice|budget)\b', text)
            or re.search(r'₹|\b(?:rs\.?|inr)\s*\d|\b\d+\s*(?:rupees?|minutes?|mins?)\b', text)):
        return None
    if not re.search(r'\b(?:food|cuisine)\b', text):
        return None
    prefix = re.split(r'\b(?:food|cuisine)\b', text, maxsplit=1)[0].strip(' ,.!?')
    prefix = re.sub(r"^(?:show\s+me|show|find|search\s+for|browse|recommend(?:\s+me)?|i\s+want|i'd\s+like|i\s+would\s+like|some)\s*", '', prefix)
    if not prefix or len(prefix) > 80 or re.search(r'\b(?:allergic|under|within|from|restaurant|please)\b', prefix):
        return None
    if prefix in {'veg', 'vegetarian', 'vegan', 'jain', 'eggetarian', 'nonveg', 'non-veg'}:
        return None
    return prefix


def literal_restaurant_query(message):
    """Extract a restaurant only from an explicit from/at ordering frame."""
    text = ' '.join(message.casefold().strip().split())
    match = re.fullmatch(
        r'(?:order|find|search|show|browse|recommend)(?:\s+me)?(?:\s+(?:something|options|the\s+menu|menu|dishes|food))?\s+'
        r'(?:from|at)\s+([^,!?]{1,120}?)(?:,?\s+(?:whatever\s+they\s+recommend|anything\s+they\s+suggest))?[.!?]?',
        text)
    if not match:
        return None
    name = match.group(1).strip(' ,.!?')
    if (not name or name in {'a restaurant', 'restaurants'}
            or not name[0].isalnum()
            or any(char not in " &.'’()-" and unicodedata.category(char)[0] not in 'LMN' for char in name)):
        return None
    # A suffix that states a requirement needs a full interpretation. A
    # literal venue lookup must not swallow its wording as part of the name.
    if re.search(r'\s(?:without|with no|no|allerg\w* to|if|unless|and then)\s+|'
                 r'\s(?:under|within|for)\s+\d|\s(?:for|deliver in)\s+(?:one|two|three|four|five)\b', name):
        return None
    return name


def explicit_allergen_request(message):
    """Return allergen wording after an explicit allergy statement, if present."""
    text = ' '.join(message.casefold().split())
    match = re.search(r'\b(?:allergic|allergy)\s+to\s+([a-z][a-z -]{0,35})', text)
    if not match:
        return None
    if re.search(r'\b(?:and|or)\b|,', match.group(1)):
        return None
    value = re.split(r'\s+(?:and|but|under|within|from)\b|,', match.group(1), maxsplit=1)[0].strip()
    return value or None
