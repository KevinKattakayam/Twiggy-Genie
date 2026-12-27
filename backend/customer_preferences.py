"""Explicit, optional ranking preferences; never dietary or allergen policy."""
from contextlib import closing
import json
import math
import time
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from backend.dev_api import connect


class PreferenceConflict(Exception):
    pass


Cuisine=Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=60)]
DishIdentity=Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=120)]
class Preferences(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True,allow_inf_nan=False)
    expected_revision: int = Field(ge=0)
    enabled: bool
    cuisines: list[Cuisine] = Field(default_factory=list,max_length=8)
    preferred_spice: int | None = Field(default=None,ge=1,le=5)
    preferred_budget_paise: int | None = Field(default=None,ge=0,le=1_000_000_000)
    # None means an older client did not edit this field; [] explicitly clears it.
    favorite_dish_ids: list[DishIdentity] | None = Field(default=None,max_length=20)
    expires_at: float | None = None

    @model_validator(mode='after')
    def validate_values(self):
        normalized=[v.casefold() for v in self.cuisines]
        if len(set(normalized))!=len(normalized):raise ValueError('Duplicate cuisine preference')
        if self.favorite_dish_ids is not None and len(set(self.favorite_dish_ids))!=len(self.favorite_dish_ids):
            raise ValueError('Duplicate favorite dish identity')
        if self.expires_at is not None and (not math.isfinite(self.expires_at) or self.expires_at<=time.time() or self.expires_at>time.time()+366*86400):
            raise ValueError('Invalid preference expiration')
        return self


def read_in_transaction(db,uid,*,now=None):
    row=db.execute('SELECT revision,enabled,cuisines,preferred_spice,preferred_budget_paise,expires_at,favorite_dish_ids FROM customer_preferences_v1 WHERE user_id=?',(uid,)).fetchone()
    if not row:return {'revision':0,'enabled':False,'cuisines':[],'preferred_spice':None,'preferred_budget_paise':None,'favorite_dish_ids':[],'expires_at':None,'source':'explicit'}
    cuisines=json.loads(row[2])
    if not isinstance(cuisines,list) or any(not isinstance(c,str) or not 1<=len(c)<=60 for c in cuisines) or len(cuisines)>8:
        raise PreferenceConflict('Stored preferences unavailable')
    favorites=json.loads(row[6])
    if (not isinstance(favorites,list) or len(favorites)>20
        or any(not isinstance(d,str) or not 1<=len(d)<=120 for d in favorites)
        or len(set(favorites))!=len(favorites)):
        raise PreferenceConflict('Stored preferences unavailable')
    expired=row[5] is not None and (time.time() if now is None else now)>=row[5]
    return {'revision':row[0],'enabled':bool(row[1]) and not expired,'cuisines':cuisines,'preferred_spice':row[3],
            'preferred_budget_paise':row[4],'favorite_dish_ids':favorites,'expires_at':row[5],'source':'explicit','expired':expired}


def read(path,uid):
    with closing(connect(path,mode='ro')) as db:return read_in_transaction(db,uid)


def save(path,uid,body):
    body=body if isinstance(body,Preferences) else Preferences.model_validate(body)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():raise PreferenceConflict('Account unavailable')
        current=read_in_transaction(db,uid)
        if current['revision']!=body.expected_revision:raise PreferenceConflict('Preferences changed')
        revision=body.expected_revision+1
        favorites=current['favorite_dish_ids'] if body.favorite_dish_ids is None else body.favorite_dish_ids
        db.execute('''INSERT INTO customer_preferences_v1(user_id,revision,enabled,cuisines,preferred_spice,preferred_budget_paise,expires_at,updated_at,favorite_dish_ids) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
            revision=excluded.revision,enabled=excluded.enabled,cuisines=excluded.cuisines,
            preferred_spice=excluded.preferred_spice,preferred_budget_paise=excluded.preferred_budget_paise,
            expires_at=excluded.expires_at,updated_at=excluded.updated_at,favorite_dish_ids=excluded.favorite_dish_ids''',
            (uid,revision,int(body.enabled),json.dumps(body.cuisines,ensure_ascii=False,separators=(',',':')),
             body.preferred_spice,body.preferred_budget_paise,body.expires_at,time.time(),json.dumps(favorites,ensure_ascii=False,separators=(',',':'))))
        return read_in_transaction(db,uid)


def delete(path,uid,expected_revision):
    if type(expected_revision) is not int or expected_revision<1:raise PreferenceConflict('Invalid revision')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("""UPDATE customer_preferences_v1 SET revision=revision+1,enabled=0,cuisines='[]',
            preferred_spice=NULL,preferred_budget_paise=NULL,favorite_dish_ids='[]',expires_at=NULL,updated_at=?
            WHERE user_id=? AND revision=?""",(time.time(),uid,expected_revision)).rowcount!=1:
            raise PreferenceConflict('Preferences changed')
        return read_in_transaction(db,uid)
