"""Explicit customer-supplied soft ranking rules for fresh context.

Rules name a listed restaurant cuisine. Time/weather never establish dish
attributes, opening hours, delivery effects, safety, or checkout authorization.
"""
from datetime import datetime, timezone
import math
import time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

TTL_SECONDS=900
RAIN_CODES=frozenset({51,53,55,56,57,61,63,65,66,67,80,81,82,95,96,99})
Cuisine=Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=60)]

class ContextRule(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    trigger: Literal['breakfast','lunch','afternoon','dinner','late_night','rain']
    cuisine: Cuisine

class ContextRules(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    rules: list[ContextRule]=Field(max_length=6)


def active_rules(context, rules, *, now=None):
    """Return only rules supported by fresh server-sourced context.

    ``context`` must originate in describe_context, not provider/model output.
    Malformed, stale, revoked or conflicting inputs produce no ranking signal.
    """
    from backend.contextual_intelligence import _meal_period, MAX_WEATHER_AGE_SECONDS, MAX_FUTURE_SKEW_SECONDS
    now=time.time() if now is None else now
    if type(now) not in (int,float) or not math.isfinite(now) or not isinstance(context,dict):return []
    try:
        submitted=ContextRules.model_validate({'rules':rules}).rules
        timestamp=datetime.fromisoformat(context['local_time'])
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:return []
        age=now-timestamp.timestamp()
        if age<0 or age>TTL_SECONDS:return []
        zone=ZoneInfo(context['timezone'])
        if _meal_period(timestamp.astimezone(zone).hour)!=context['meal_period']:return []
        current=_meal_period(datetime.fromtimestamp(now,timezone.utc).astimezone(zone).hour)
        weather=context.get('weather',{})
        rain=False
        if isinstance(weather,dict) and weather.get('status')=='FRESH' and weather.get('usable_for_context') is True:
            valid=datetime.fromisoformat(weather['valid_at'])
            if valid.tzinfo is not None and valid.utcoffset() is not None:
                weather_age=now-valid.timestamp(); precipitation=weather.get('precipitation_mm'); code=weather.get('weather_code')
                rain=(-MAX_FUTURE_SKEW_SECONDS<=weather_age<=MAX_WEATHER_AGE_SECONDS and type(precipitation) in (int,float)
                      and math.isfinite(precipitation) and 0<precipitation<=1000 and type(code) is int and code in RAIN_CODES)
        return [{'trigger':rule.trigger,'cuisine':rule.cuisine.casefold()} for rule in submitted
                if rule.trigger==current or (rule.trigger=='rain' and rain)]
    except (ValueError,TypeError,KeyError,ZoneInfoNotFoundError,OverflowError):return []
