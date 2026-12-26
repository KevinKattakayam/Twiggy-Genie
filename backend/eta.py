"""Illustrative travel estimates for explicit demo coordinates."""
import math

SPEED_KMH = 20
EARTH_RADIUS_KM = 6371


def coordinates(lat, lon):
    return (type(lat) in (float, int) and type(lon) in (float, int)
            and -90 <= lat <= 90 and -180 <= lon <= 180)


def estimate_minutes(origin, destination, prep_minutes):
    if (not coordinates(*origin) or not coordinates(*destination)
            or type(prep_minutes) is not int or not 0 <= prep_minutes <= 240):
        return None
    lat1, lon1, lat2, lon2 = map(math.radians, (*origin, *destination))
    haversine = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    distance_km = 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(min(1, max(0, haversine))))
    return math.ceil(prep_minutes + 60 * distance_km / SPEED_KMH)


def dish_eta(user, restaurant, dish):
    return estimate_minutes(
        (restaurant.get('latitude'), restaurant.get('longitude')),
        (user.get('latitude'), user.get('longitude')), dish.get('prep_minutes'))
