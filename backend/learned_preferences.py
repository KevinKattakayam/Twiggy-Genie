"""Consent-gated, bounded and ephemeral signals from the owner's order history.

Only uncancelled, simulator-delivered orders placed after explicit opt-in and
within 90 days are considered. No inferred profile or order content is
persisted here. A reset or withdrawal advances the cutoff and prevents earlier
orders reappearing.
"""
from collections import Counter
from contextlib import closing
import json
import math
import time
from backend.dev_api import connect

WINDOW=90*86400
MAX_ORDERS=100

class Conflict(Exception):pass


def settings(db,uid):
    row=db.execute('SELECT revision,enabled,since FROM preference_learning_v1 WHERE user_id=?',(uid,)).fetchone()
    return {'revision':row[0],'enabled':bool(row[1]),'since':row[2]} if row else {'revision':0,'enabled':False,'since':None}


def change(path,uid,revision,enabled,*,now=None):
    if type(revision) is not int or revision<0 or type(enabled) is not bool:raise Conflict('Invalid preference settings')
    now=time.time() if now is None else now
    if not math.isfinite(now):raise Conflict('Invalid time')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():raise Conflict('Account unavailable')
        old=settings(db,uid)
        if old['revision']!=revision:raise Conflict('Settings changed')
        # Explicit changes reset the learning window, including withdrawing consent.
        db.execute('''INSERT INTO preference_learning_v1 VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
            revision=excluded.revision,enabled=excluded.enabled,since=excluded.since,updated_at=excluded.updated_at''',
            (uid,revision+1,int(enabled),now,now))
        return settings(db,uid)


def infer_in_transaction(db,uid,*,now=None):
    now=time.time() if now is None else now
    config=settings(db,uid)
    result={'settings':config,'source':'owner_completed_simulated_orders','window_days':90,'order_count':0,'frequent_dishes':[],'frequent_cuisines':[],'preferred_spice':None,'median_food_subtotal_paise':None}
    if not config['enabled']:return result
    # The SQLite simulator derives its authoritative delivery state from the
    # elapsed transition intervals. A just-placed or still-preparing order must
    # not be mistaken for completed history, and cancelled orders are excluded
    # even if enough time has subsequently elapsed.
    from backend import commerce
    delivered_before=now-(len(commerce.STATES)-1)*commerce.STEP_SECONDS
    rows=db.execute('''SELECT snapshot FROM orders WHERE user_id=? AND cancelled_at IS NULL AND placed_at>? AND placed_at<=?
        ORDER BY placed_at DESC,id DESC LIMIT ?''',(uid,max(config['since'],now-WINDOW),delivered_before,MAX_ORDERS)).fetchall()
    counts=Counter();cuisines=Counter();spices=Counter();totals=[]
    for (raw,) in rows:
        try: snapshot=json.loads(raw)
        except (TypeError,ValueError):continue
        if not isinstance(snapshot,dict):continue
        items=snapshot.get('items');total=snapshot.get('total_paise')
        if not isinstance(items,list) or len(items)>100:continue
        ids={item['dish_id'] for item in items if isinstance(item,dict) and isinstance(item.get('dish_id'),str) and 1<=len(item['dish_id'])<=120}
        if not ids:continue
        counts.update(ids)
        # Count each listed observation at most once per order. Historical
        # snapshots lacking a field remain unknown; never fill from today's catalog.
        cuisines.update({item['restaurant_cuisine'].strip().casefold() for item in items if isinstance(item,dict)
                         and isinstance(item.get('restaurant_cuisine'),str) and 1<=len(item['restaurant_cuisine'].strip())<=60})
        spices.update({item['spice_level'] for item in items if isinstance(item,dict)
                       and type(item.get('spice_level')) is int and 1<=item['spice_level']<=5})
        if type(total) is int and 0<=total<=1_000_000_000:totals.append(total)
        result['order_count']+=1
    result['frequent_dishes']=[{'dish_id':dish,'order_count':count} for dish,count in sorted(counts.items(),key=lambda x:(-x[1],x[0])) if count>=2][:10]
    result['frequent_cuisines']=[{'cuisine':cuisine,'order_count':count} for cuisine,count in sorted(cuisines.items(),key=lambda x:(-x[1],x[0])) if count>=2][:8]
    if spices:
        ranked=spices.most_common()
        if ranked[0][1]>=2 and (len(ranked)==1 or ranked[0][1]>ranked[1][1]):result['preferred_spice']=ranked[0][0]
    if len(totals)>=2:
        totals.sort();middle=len(totals)//2
        # Subtotals are integer paise. For an even sample, round a possible
        # half-paisa midpoint down rather than invent fractional currency.
        result['median_food_subtotal_paise']=(totals[middle] if len(totals)%2 else
                                             (totals[middle-1]+totals[middle])//2)
    return result


def read(path,uid):
    with closing(connect(path,mode='ro')) as db:return infer_in_transaction(db,uid)
