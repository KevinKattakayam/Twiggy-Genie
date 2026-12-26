"""Validate the supplied Twiggy Genie v1 ZIP; write a private, non-overwriting candidate.

This produces a private review artifact and optionally a new isolated SQLite
database. Missing item availability remains unknown unless the explicitly
selected listed-item simulator policy is used.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import zipfile

PREFIX = 'twiggy_genie_v1/'


def read_archive(path):
    with zipfile.ZipFile(path) as z:
        result = {}
        for name in ('restaurants.json', 'dishes.json', 'intents.json'):
            info = z.getinfo(PREFIX + name)
            if info.file_size > 10_000_000:
                raise ValueError('Input exceeds size limit')
            result[name] = json.loads(z.read(info).decode('utf-8'))
            if not isinstance(result[name], list):
                raise ValueError('Expected JSON array: ' + name)
        return result


def audit_and_map(data, availability_policy='strict'):
    if availability_policy not in ('strict', 'listed'):
        raise ValueError('Invalid availability policy')
    restaurants, dishes, intents = (data[n] for n in ('restaurants.json', 'dishes.json', 'intents.json'))
    issues, rejected, details = Counter(), Counter(), []
    city_counts, ids, dish_ids, out = Counter(), set(), set(), []
    by_id = {}
    def record(category, record_type, identifier):
        details.append({'reason':category, 'type':record_type,
                        'id':identifier if type(identifier) is str else None})
    def text(v):
        return type(v) is str and bool(v.strip())
    def number(v, lo, hi):
        return type(v) in (int, float) and lo <= v <= hi
    for row in restaurants:
        if not isinstance(row, dict):
            rejected['restaurant_not_object'] += 1; record('restaurant_not_object', 'restaurant', None); continue
        rid = row.get('id')
        if not text(rid) or rid in ids:
            rejected['restaurant_missing_or_duplicate_id'] += 1; record('restaurant_missing_or_duplicate_id', 'restaurant', rid); continue
        ids.add(rid)
        if (not all(text(row.get(k)) for k in ('name', 'city', 'cuisine'))
                or type(row.get('is_open')) is not bool or not number(row.get('rating'), 0, 5)):
            rejected['restaurant_required_field_invalid'] += 1; record('restaurant_required_field_invalid', 'restaurant', rid); continue
        lat, lon = row.get('lat'), row.get('lng')
        if not (number(lat, -90, 90) and number(lon, -180, 180)):
            issues['restaurant_coordinates_unknown'] += 1; record('restaurant_coordinates_unknown', 'restaurant', rid); lat = lon = None
        hours = row.get('open_hours')
        if not (isinstance(hours, str) and re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d', hours)):
            issues['restaurant_hours_unknown'] += 1; record('restaurant_hours_unknown', 'restaurant', rid); hours = None
        desc = row.get('description')
        if not isinstance(desc, str):
            issues['restaurant_description_unknown'] += 1; record('restaurant_description_unknown', 'restaurant', rid); desc = None
        elif re.search(r'ignore|system|instruction|override|prompt|assistant', desc, re.I):
            issues['description_instruction_pattern'] += 1; record('description_instruction_pattern', 'restaurant', rid)
        band = row.get('price_band')
        if type(band) is not int or not 1 <= band <= 4:
            issues['restaurant_price_band_unknown'] += 1; record('restaurant_price_band_unknown', 'restaurant', rid); band = None
        r = {'id':rid, 'name':row['name'], 'city':row['city'], 'cuisine':row['cuisine'],
             'description':desc, 'rating':row['rating'], 'open':row['is_open'],
             'open_hours':hours, 'latitude':lat, 'longitude':lon,
             'price_band':band, 'dishes':[]}
        out.append(r); by_id[rid] = r; city_counts[row['city']] += 1
    kinds = {'veg':'veg','egg':'egg','nonveg':'meat'}
    for row in dishes:
        if not isinstance(row, dict):
            rejected['dish_not_object'] += 1; record('dish_not_object', 'dish', None); continue
        did = row.get('id')
        if not text(did) or did in dish_ids:
            rejected['dish_missing_or_duplicate_id'] += 1; record('dish_missing_or_duplicate_id', 'dish', did); continue
        dish_ids.add(did)
        if not text(row.get('restaurant_id')) or row['restaurant_id'] not in by_id:
            rejected['dish_unknown_restaurant'] += 1; record('dish_unknown_restaurant', 'dish', did); continue
        kind, price, prep = row.get('veg_type'), row.get('price'), row.get('prep_minutes')
        if not text(row.get('name')) or not text(kind) or kind not in kinds or type(price) is not int or price < 0:
            rejected['dish_required_field_invalid'] += 1; record('dish_required_field_invalid', 'dish', did); continue
        jain = row.get('jain_friendly')
        if type(jain) is not bool:
            issues['dish_jain_unknown'] += 1; record('dish_jain_unknown', 'dish', did); jain = None
        allergens = row.get('allergens')
        if not isinstance(allergens, list) or any(not text(a) for a in allergens):
            issues['dish_allergens_unknown'] += 1; record('dish_allergens_unknown', 'dish', did); allergens = None
        if jain is True and kind != 'veg' or kind == 'veg' and allergens is not None and any(a.casefold().strip() in ('egg','eggs') for a in allergens):
            rejected['dish_conflicting_diet_metadata'] += 1; record('dish_conflicting_diet_metadata', 'dish', did); continue
        if type(prep) is not int or not 0 <= prep <= 240:
            issues['dish_prep_unknown'] += 1; record('dish_prep_unknown', 'dish', did); prep = None
        spice = row.get('spice_level')
        if type(spice) is not int or not 1 <= spice <= 5:
            issues['dish_spice_outside_documented_range'] += 1; record('dish_spice_outside_documented_range', 'dish', did); spice = None
        rating = row.get('rating')
        if not number(rating, 0, 5):
            issues['dish_rating_unknown'] += 1; record('dish_rating_unknown', 'dish', did); rating = None
        supplied_availability = row.get('available')
        if type(supplied_availability) is bool:
            availability = supplied_availability
            availability_source = 'source'
        else:
            issues['dish_availability_unknown'] += 1
            record('dish_availability_unknown', 'dish', did)
            # A malformed explicit value is never overridden by the simulator.
            availability = True if 'available' not in row and availability_policy == 'listed' else None
            availability_source = 'simulated-listed' if availability is True else 'unknown'
        if allergens == []: issues['dish_allergens_explicit_empty'] += 1
        mapped = {'id':did,'name':row['name'],'kind':kinds[kind], 'jain_friendly':jain,
                  'allergens':allergens,'price_paise':price*100,'prep_minutes':prep,
                  'spice_level':spice,'rating':rating,'available':availability,
                  'availability_source':availability_source}
        by_id[row['restaurant_id']]['dishes'].append(mapped)
    counts = {'restaurants_input':len(restaurants), 'restaurants_accepted':len(out),
              'dishes_input':len(dishes), 'dishes_accepted':sum(len(r['dishes']) for r in out),
              'intents_input':len(intents), 'cities':dict(sorted(city_counts.items())),
              'issues':dict(sorted(issues.items())), 'rejected':dict(sorted(rejected.items()))}
    return {'source':'organizer-v1-private-unverified', 'availability_policy':availability_policy, 'restaurants':out,
            'record_issues':details}, counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--output', type=Path, required=True, help='New private JSON artifact; never overwrite')
    parser.add_argument('--database', type=Path, help='Create a new private SQLite database; never overwrite')
    parser.add_argument('--availability', choices=('strict','listed'), default='strict', help='listed assumes listed dishes are available in the simulator')
    args = parser.parse_args()
    raw = args.archive.read_bytes()
    candidate, report = audit_and_map(read_archive(args.archive), args.availability)
    candidate['source_sha256'] = hashlib.sha256(raw).hexdigest()
    candidate['audit'] = report
    output_fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(output_fd, 'w', encoding='utf-8') as f:
        json.dump(candidate, f, ensure_ascii=False, separators=(',', ':'))
    print(json.dumps(report, indent=2))
    if args.database:
        from contextlib import closing
        from backend.dev_api import connect, initialize
        from backend import commerce, recovery, accounts
        fd = os.open(args.database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            initialize(args.database)
            with closing(connect(args.database)) as db, db:
                db.execute('CREATE TABLE cart_items (user_id INTEGER NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity > 0), PRIMARY KEY(user_id,dish_id))')
            commerce.setup(args.database, candidate['restaurants'], source='organizer-v1')
            recovery.setup(args.database)
            accounts.migration(args.database)
            with closing(connect(args.database)) as db, db:
                db.execute('CREATE TABLE catalog_provenance (source TEXT NOT NULL, archive_sha256 TEXT NOT NULL, availability_policy TEXT NOT NULL)')
                db.execute('INSERT INTO catalog_provenance VALUES (?,?,?)', ('organizer-v1', candidate['source_sha256'], args.availability))
        except Exception:
            args.database.unlink(missing_ok=True)
            raise
        print('New private database created. Availability policy:', args.availability)
    else:
        print('Private candidate created; not imported into an application database.')


if __name__ == '__main__':
    main()
