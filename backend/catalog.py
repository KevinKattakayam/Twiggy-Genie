"""Canonical catalog validation and explicit source adapters.

Adapters translate source vocabularies into the small commerce model. They do
not infer missing safety, stock, location, spice, or timing facts.
"""
from collections import Counter
from decimal import Decimal, DecimalException, localcontext
import re


class MappedCatalog(list):
    """Restaurant rows plus mapped dishes with no matching source owner."""
    def __init__(self):
        super().__init__()
        self.unassigned_dishes = []


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def validate_canonical(restaurants, *, source, availability_policy='strict'):
    """Validate normalized restaurants and return a redacted import audit."""
    if availability_policy not in ('strict', 'listed'):
        raise ValueError('Invalid availability policy')
    if not _text(source):
        raise ValueError('Catalog source label is required')
    issues, rejected, details = Counter(), Counter(), []
    accepted = []
    restaurant_counts=Counter(raw['id'] for raw in restaurants
                              if isinstance(raw,dict) and _text(raw.get('id')))
    def record(bucket, reason, kind, identifier=None):
        bucket[reason] += 1
        details.append({'reason':reason, 'type':kind, 'id':identifier if _text(identifier) else None})
    for raw in restaurants:
        if not isinstance(raw, dict):
            record(rejected, 'restaurant_not_object', 'restaurant'); continue
        rid = raw.get('id')
        if not _text(rid) or restaurant_counts[rid] != 1:
            record(rejected, 'restaurant_missing_or_duplicate_id', 'restaurant', rid); continue
        if not all(_text(raw.get(k)) for k in ('name','city','cuisine')) or type(raw.get('open')) is not bool:
            record(rejected, 'restaurant_required_field_invalid', 'restaurant', rid); continue
        if raw.get('rating') is not None and not _number(raw['rating'], 0, 5):
            record(issues, 'restaurant_rating_invalid', 'restaurant', rid)
        lat, lon = raw.get('latitude'), raw.get('longitude')
        if (lat is None) != (lon is None) or (lat is not None and not (_number(lat,-90,90) and _number(lon,-180,180))):
            record(issues, 'restaurant_coordinates_invalid', 'restaurant', rid); lat = lon = None
        elif lat is None:
            record(issues, 'restaurant_coordinates_missing', 'restaurant', rid)
        hours = raw.get('open_hours')
        if hours is not None and (not isinstance(hours, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d', hours)):
            record(issues, 'restaurant_hours_invalid', 'restaurant', rid); hours = None
        elif hours is None:
            record(issues, 'restaurant_hours_unknown', 'restaurant', rid)
        out = {k:raw.get(k) for k in ('id','name','city','cuisine','description','rating','open','latitude','longitude','price_band')}
        out['open_hours'] = hours
        out['rating'] = raw.get('rating') if _number(raw.get('rating'),0,5) else None
        out['dishes'] = []
        accepted.append(out)
    indexed = {r['id']:r for r in accepted}
    # Source adapters may provide nested dishes or a flat dish list.
    flat=[]
    for restaurant in restaurants:
        if isinstance(restaurant, dict):
            flat.extend(restaurant.get('dishes', []) if isinstance(restaurant.get('dishes', []), list) else [])
    if isinstance(restaurants,MappedCatalog):flat.extend(restaurants.unassigned_dishes)
    dish_counts = Counter(raw['id'] for raw in flat
                          if isinstance(raw, dict) and _text(raw.get('id')))
    for raw in flat:
        if not isinstance(raw, dict):
            record(rejected, 'dish_not_object', 'dish'); continue
        did, rid = raw.get('id'), raw.get('restaurant_id')
        if not _text(did) or dish_counts[did] != 1:
            record(rejected, 'dish_missing_or_duplicate_id', 'dish', did); continue
        if _text(rid) and restaurant_counts[rid] > 1:
            record(rejected, 'dish_ambiguous_restaurant', 'dish', did); continue
        if not _text(rid) or rid not in indexed:
            record(rejected, 'dish_unknown_restaurant', 'dish', did); continue
        if not _text(raw.get('name')):
            record(rejected, 'dish_required_field_invalid', 'dish', did); continue
        kind = raw.get('kind')
        if kind not in ('veg','egg','meat','unknown'):
            record(issues, 'dish_kind_missing' if kind is None else 'dish_kind_invalid', 'dish', did)
            kind = 'unknown'
        price = raw.get('price_paise')
        if type(price) is not int or price < 0:
            record(rejected, 'dish_price_invalid', 'dish', did); continue
        allergens = raw.get('allergens')
        if allergens is None:
            record(issues, 'dish_allergens_unknown', 'dish', did)
        elif type(allergens) is not list or any(not _text(a) for a in allergens):
            record(issues, 'dish_allergens_invalid', 'dish', did); allergens = None
        elif not allergens:
            record(issues, 'dish_allergens_explicit_empty', 'dish', did)
        jain = raw.get('jain_friendly')
        if jain is not None and type(jain) is not bool:
            record(issues, 'dish_jain_invalid', 'dish', did); jain = None
        prep = raw.get('prep_minutes')
        if prep is not None and (type(prep) is not int or not 0 <= prep <= 1440):
            record(issues, 'dish_prep_invalid', 'dish', did); prep = None
        spice = raw.get('spice_level')
        if spice is not None and (type(spice) is not int or not 1 <= spice <= 5):
            record(issues, 'dish_spice_invalid', 'dish', did); spice = None
        available = raw.get('available')
        availability_source = raw.get('availability_source', 'source')
        if type(available) is not bool:
            if 'available' in raw:
                record(issues, 'dish_availability_invalid', 'dish', did)
                available = None
                availability_source = 'unknown'
            else:
                record(issues, 'dish_availability_unknown', 'dish', did)
                available = True if availability_policy == 'listed' else None
                availability_source = 'simulated-listed' if available else 'unknown'
        rating = raw.get('rating')
        if rating is not None and not _number(rating, 0, 5):
            record(issues, 'dish_rating_invalid', 'dish', did); rating = None
        indexed[rid]['dishes'].append({'id':did,'name':raw['name'],'kind':kind,
            'jain_friendly':jain,'allergens':allergens,'price_paise':price,
            'prep_minutes':prep,'spice_level':spice,'rating':rating,
            'available':available,'availability_source':availability_source})
    return {'source':source, 'availability_policy':availability_policy, 'restaurants':accepted,
            'record_issues':details}, {'restaurants_input':len(restaurants), 'restaurants_accepted':len(accepted),
            'dishes_input':len(flat), 'dishes_accepted':sum(len(r['dishes']) for r in accepted),
            'cities':dict(sorted(Counter(r['city'] for r in accepted).items())),
            'issues':dict(sorted(issues.items())), 'rejected':dict(sorted(rejected.items()))}


def mapped_records(records, mapping):
    """Map field names and enum values explicitly; absent keys remain unknown."""
    entities = mapping['entities']
    unit = mapping.get('price_unit', 'paise')
    if unit not in ('paise', 'rupees'):
        raise ValueError('Invalid catalog price unit')
    def get(row, spec):
        if isinstance(spec, dict):
            value = row.get(spec.get('field'))
            value = spec.get('values', {}).get(str(value), value)
            if 'delimiter' in spec:
                if value == spec.get('empty_value'):
                    return []
                if value is None or value == '':
                    return None
                return [part.strip() for part in str(value).split(spec['delimiter']) if part.strip()]
            return value
        return row.get(spec) if spec else None
    restaurants = MappedCatalog()
    restaurant_index={}
    for row in records['restaurants']:
        if not isinstance(row,dict):
            restaurants.append(row)
            continue
        item = {target:get(row, source) for target,source in entities['restaurant'].items()}
        item['dishes'] = []
        restaurants.append(item)
        if _text(item.get('id')):
            restaurant_index.setdefault(item['id'],item)
    dish_map = entities['dish']
    for row in records['dishes']:
        if not isinstance(row,dict):
            restaurants.unassigned_dishes.append(row)
            continue
        item = {target:get(row, source) for target,source in dish_map.items()}
        if item.get('price_paise') is not None:
            try:
                raw_price = item['price_paise']
                if type(raw_price) not in (str, int, float) or len(str(raw_price)) > 64:
                    raise ValueError('Invalid price')
                with localcontext() as context:
                    context.prec = 80  # More digits than the bounded input can contain.
                    price = Decimal(str(raw_price)) * (100 if unit == 'rupees' else 1)
                if not price.is_finite() or price < 0 or price > 9223372036854775807 or price != price.to_integral_value():
                    raise ValueError('Price cannot be represented in paise')
                item['price_paise'] = int(price)
            except (DecimalException, TypeError, ValueError, OverflowError):
                item['price_paise'] = None
        for field in ('rating','latitude','longitude','prep_minutes','spice_level'):
            value = item.get(field)
            if isinstance(value, str) and value.strip():
                try:
                    number = float(value)
                    item[field] = int(number) if number.is_integer() else number
                except (ValueError, OverflowError):
                    pass
        owner=restaurant_index.get(item.get('restaurant_id')) if _text(item.get('restaurant_id')) else None
        if owner is not None:owner['dishes'].append(item)
        else:restaurants.unassigned_dishes.append(item)
    return restaurants


def parse_csv_pair(restaurants_path, dishes_path):
    import csv
    def read(path):
        with open(path, newline='', encoding='utf-8-sig') as f:
            return list(csv.DictReader(f))
    return {'restaurants':read(restaurants_path), 'dishes':read(dishes_path)}
