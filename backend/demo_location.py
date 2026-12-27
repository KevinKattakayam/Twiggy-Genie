"""Derive an explicitly opted-in synthetic point from current catalog facts.

A venue coordinate is only an anchor for simulator ETA; it is not the user's
address, a live delivery promise or evidence of restaurant opening hours.
"""
import math


def catalog_anchor(restaurants,city):
    if not isinstance(city,str) or not city.strip() or not isinstance(restaurants,list):
        return None
    candidates=[]
    for venue in restaurants:
        if not isinstance(venue,dict) or not isinstance(venue.get('city'),str) or venue['city'].strip().casefold()!=city.strip().casefold():
            continue
        identity=venue.get('id');lat=venue.get('latitude');lon=venue.get('longitude')
        if (not isinstance(identity,str) or not identity or type(lat) not in (int,float) or type(lon) not in (int,float)
            or not math.isfinite(lat) or not math.isfinite(lon) or not -90<=lat<=90 or not -180<=lon<=180):
            continue
        candidates.append((identity,float(lat),float(lon)))
    if not candidates:return None
    _,lat,lon=min(candidates)
    return lat,lon
