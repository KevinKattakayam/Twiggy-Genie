"""Optional, source-labelled context for informational recommendations.

Time requires an explicit IANA time zone. Weather requires explicit consent,
coordinates and an injected provider; this module never obtains location or
makes a network request by default. Context is not a safety or delivery fact.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

MAX_WEATHER_AGE_SECONDS = 3 * 60 * 60
MAX_FUTURE_SKEW_SECONDS = 120
MAX_WEATHER_BODY_BYTES = 32768


class WeatherUnavailable(Exception):
    """The provider did not supply usable, bounded evidence."""


@dataclass(frozen=True)
class WeatherEvidence:
    source: str
    valid_at: datetime
    temperature_c: float
    precipitation_mm: float
    weather_code: int


class WeatherProvider(Protocol):
    async def current(self, latitude: float, longitude: float) -> WeatherEvidence: ...


def _coordinate(value: object, minimum: float, maximum: float) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum


class OpenMeteoWeather:
    """Explicitly configured Open-Meteo adapter; no arbitrary URL or redirects.

    The provider's current conditions can be model-derived. They are labelled
    provider-reported, not a verified station observation. Tests inject an HTTPX
    transport; an operator must authorize network use and location disclosure.
    """
    URL = 'https://api.open-meteo.com/v1/forecast'

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport

    async def current(self, latitude: float, longitude: float) -> WeatherEvidence:
        if not _coordinate(latitude, -90, 90) or not _coordinate(longitude, -180, 180):
            raise WeatherUnavailable('Invalid location')
        params = {'latitude': latitude, 'longitude': longitude,
                  'current': 'temperature_2m,precipitation,weather_code',
                  'temperature_unit': 'celsius', 'precipitation_unit': 'mm',
                  'timeformat': 'unixtime', 'timezone': 'GMT'}
        try:
            async with asyncio.timeout(8):
                async with httpx.AsyncClient(transport=self._transport, timeout=4.0,
                                             follow_redirects=False, trust_env=False) as client:
                    async with client.stream('GET', self.URL, params=params,
                                             headers={'Accept': 'application/json'}) as response:
                        if response.status_code != 200:
                            raise WeatherUnavailable('Weather provider unavailable')
                        payload = bytearray()
                        async for chunk in response.aiter_bytes():
                            payload.extend(chunk)
                            if len(payload) > MAX_WEATHER_BODY_BYTES:
                                raise WeatherUnavailable('Weather response too large')
            import json
            data = json.loads(payload)
            current, units = data['current'], data['current_units']
            stamp, temp = current['time'], current['temperature_2m']
            rain, code = current['precipitation'], current['weather_code']
            if (type(stamp) is not int or type(code) is not int or not 0 <= code <= 99
                    or type(temp) not in (int, float) or not math.isfinite(temp) or not -100 <= temp <= 70
                    or type(rain) not in (int, float) or not math.isfinite(rain) or not 0 <= rain <= 1000
                    or units.get('temperature_2m') != '°C' or units.get('precipitation') != 'mm'):
                raise WeatherUnavailable('Weather evidence invalid')
            return WeatherEvidence('Open-Meteo', datetime.fromtimestamp(stamp, timezone.utc),
                                   float(temp), float(rain), code)
        except WeatherUnavailable:
            raise
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
            # Do not include provider bodies, URLs with location, or exception
            # text in logs or customer-visible errors.
            raise WeatherUnavailable('Weather provider unavailable') from None


def _meal_period(hour: int) -> str:
    if 5 <= hour < 11: return 'breakfast'
    if 11 <= hour < 15: return 'lunch'
    if 15 <= hour < 18: return 'afternoon'
    if 18 <= hour < 23: return 'dinner'
    return 'late_night'


async def describe_context(*, timezone_name: str, now: datetime | None = None,
                           weather_consent: bool = False, latitude: float | None = None,
                           longitude: float | None = None,
                           weather_provider: WeatherProvider | None = None) -> dict:
    """Return bounded context, never a recommendation or authorization.

    No coordinates, prompts or account identifiers are included in the result.
    The caller owns consent, identity, and any ranking or policy decisions.
    """
    if not isinstance(timezone_name, str) or not 1 <= len(timezone_name) <= 80:
        raise ValueError('A valid IANA time zone is required')
    if type(weather_consent) is not bool:
        raise ValueError('Weather consent must be explicit')
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError('A valid IANA time zone is required') from None
    instant = now or datetime.now(timezone.utc)
    if not isinstance(instant, datetime) or instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError('An aware current time is required')
    utc_now = instant.astimezone(timezone.utc)
    local = utc_now.astimezone(zone)
    result = {'timezone': timezone_name, 'local_time': local.isoformat(),
              'meal_period': _meal_period(local.hour), 'time_source': 'system_clock',
              'weather': {'status': 'NOT_ENABLED'}, 'usage': 'INFORMATIONAL_ONLY',
              'authorization': 'NOT_GRANTED', 'restaurant_hours': 'NOT_ESTABLISHED',
              'delivery_effect': 'NOT_ESTABLISHED'}
    if not weather_consent:
        return result
    if not _coordinate(latitude, -90, 90) or not _coordinate(longitude, -180, 180):
        result['weather'] = {'status': 'LOCATION_REQUIRED'}
        return result
    if weather_provider is None:
        result['weather'] = {'status': 'PROVIDER_NOT_CONFIGURED'}
        return result
    try:
        evidence = await weather_provider.current(latitude, longitude)
        if not isinstance(evidence, WeatherEvidence) or not isinstance(evidence.source, str) or not evidence.source.strip() or len(evidence.source) > 80:
            raise WeatherUnavailable('Weather evidence invalid')
        if not isinstance(evidence.valid_at, datetime) or evidence.valid_at.tzinfo is None or evidence.valid_at.utcoffset() is None:
            raise WeatherUnavailable('Weather evidence invalid')
        if (not _coordinate(evidence.temperature_c, -100, 70)
                or not _coordinate(evidence.precipitation_mm, 0, 1000)
                or type(evidence.weather_code) is not int or not 0 <= evidence.weather_code <= 99):
            raise WeatherUnavailable('Weather evidence invalid')
        valid_at = evidence.valid_at.astimezone(timezone.utc)
        age = (utc_now - valid_at).total_seconds()
        if age < -MAX_FUTURE_SKEW_SECONDS:
            raise WeatherUnavailable('Weather timestamp invalid')
        status = 'FRESH' if age <= MAX_WEATHER_AGE_SECONDS else 'STALE'
        result['weather'] = {'status': status, 'source': evidence.source,
            'valid_at': valid_at.isoformat(), 'age_seconds': max(0, int(age)),
            'evidence_type': 'PROVIDER_REPORTED_CURRENT',
            'temperature_c': evidence.temperature_c, 'precipitation_mm': evidence.precipitation_mm,
            'weather_code': evidence.weather_code,
            'usable_for_context': status == 'FRESH'}
    except Exception:
        # Provider failures should not interrupt ordinary commerce. asyncio
        # cancellation remains propagating because it is a BaseException.
        result['weather'] = {'status': 'UNAVAILABLE'}
    return result
