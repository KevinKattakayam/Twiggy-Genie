"""Literal catalog search semantics shared by MCP discovery and proposals."""


def rating_matches(rating, minimum):
    """An unknown rating is eligible only when no rating filter was requested."""
    if minimum is None:
        return True
    return type(rating) in (int, float) and 0 <= rating <= 5 and rating >= minimum


def query_match(query, restaurant_name, dish_name):
    """Return what matched, preserving the existing combined-name behavior."""
    if not query:
        return 'all'
    query = query.casefold()
    restaurant = restaurant_name.casefold()
    dish = dish_name.casefold()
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
