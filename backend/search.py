"""Literal catalog search semantics shared by MCP discovery and proposals."""
import unicodedata


def normalized(value):
    """Compare equivalent Unicode spellings without transliteration or guessing."""
    return unicodedata.normalize('NFC', value.casefold())


def literal_contains(value, query):
    return normalized(query) in normalized(value)


def rating_matches(rating, minimum):
    """An unknown rating is eligible only when no rating filter was requested."""
    if minimum is None:
        return True
    return type(rating) in (int, float) and 0 <= rating <= 5 and rating >= minimum


def query_match(query, restaurant_name, dish_name):
    """Return what matched, preserving the existing combined-name behavior."""
    if not query:
        return 'all'
    query = normalized(query)
    restaurant = normalized(restaurant_name)
    dish = normalized(dish_name)
    restaurant_match = query in restaurant
    dish_match = query in dish
    if restaurant_match and dish_match:
        return 'both'
    if dish_match:
        return 'dish'
    if restaurant_match:
        return 'restaurant'
    if query in restaurant + ' ' + dish:
        return 'combined'
    return None
