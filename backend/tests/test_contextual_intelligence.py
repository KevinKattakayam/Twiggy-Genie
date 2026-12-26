"""Independent fixtures for optional time and weather evidence."""
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock

import httpx
from backend.contextual_intelligence import (describe_context, OpenMeteoWeather,
                                               WeatherEvidence, WeatherUnavailable)

NOW = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)


class ContextIntelligenceTest(unittest.IsolatedAsyncioTestCase):
    async def test_time_is_explicit_local_and_not_transaction_authority(self):
        result = await describe_context(timezone_name='Asia/Kolkata', now=NOW)
        self.assertEqual(result['local_time'], '2026-12-26T13:30:00+05:30')
        self.assertEqual(result['meal_period'], 'lunch')
        self.assertEqual(result['weather']['status'], 'NOT_ENABLED')
        self.assertEqual(result['authorization'], 'NOT_GRANTED')
        self.assertEqual(result['restaurant_hours'], 'NOT_ESTABLISHED')
        self.assertEqual(result['delivery_effect'], 'NOT_ESTABLISHED')

    async def test_timezone_dst_and_boundaries(self):
        a = await describe_context(timezone_name='America/New_York', now=datetime(2026, 3, 8, 6, 59, tzinfo=timezone.utc))
        b = await describe_context(timezone_name='America/New_York', now=datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc))
        self.assertTrue(a['local_time'].endswith('01:59:00-05:00'))
        self.assertTrue(b['local_time'].endswith('03:00:00-04:00'))
        for hour, expected in [(4, 'late_night'), (5, 'breakfast'), (11, 'lunch'),
                               (15, 'afternoon'), (18, 'dinner'), (23, 'late_night')]:
            result = await describe_context(timezone_name='UTC', now=NOW.replace(hour=hour))
            self.assertEqual(result['meal_period'], expected)

    async def test_invalid_clock_timezone_and_consent_rejected(self):
        for kwargs in ({'timezone_name': 'bad/time', 'now': NOW},
                       {'timezone_name': '../UTC', 'now': NOW},
                       {'timezone_name': 'UTC', 'now': datetime(2026, 1, 1)},
                       {'timezone_name': 'UTC', 'now': NOW, 'weather_consent': 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                await describe_context(**kwargs)

    async def test_no_consent_or_location_never_contacts_provider(self):
        provider = type('Provider', (), {})()
        provider.current = AsyncMock(side_effect=AssertionError('network must not run'))
        result = await describe_context(timezone_name='UTC', now=NOW, latitude=12, longitude=76,
                                        weather_provider=provider)
        self.assertEqual(result['weather']['status'], 'NOT_ENABLED')
        self.assertEqual((await describe_context(timezone_name='UTC', now=NOW, weather_consent=True,
                           latitude=None, longitude=76, weather_provider=provider))['weather']['status'], 'LOCATION_REQUIRED')
        self.assertEqual((await describe_context(timezone_name='UTC', now=NOW, weather_consent=True,
                           latitude=12, longitude=76))['weather']['status'], 'PROVIDER_NOT_CONFIGURED')
        provider.current.assert_not_awaited()

    async def test_fresh_stale_future_and_unavailable_are_distinct(self):
        provider = type('Provider', (), {})()
        for delta, status, usable in [(timedelta(minutes=4), 'FRESH', True),
                                      (timedelta(hours=4), 'STALE', False)]:
            provider.current = AsyncMock(return_value=WeatherEvidence('Synthetic', NOW-delta, 20, 1, 3))
            result = await describe_context(timezone_name='UTC', now=NOW, weather_consent=True,
                                            latitude=12, longitude=76, weather_provider=provider)
            self.assertEqual(result['weather']['status'], status)
            self.assertEqual(result['weather']['usable_for_context'], usable)
            self.assertNotIn('latitude', str(result))
            self.assertNotIn('longitude', str(result))
            self.assertEqual(result['weather']['evidence_type'], 'PROVIDER_REPORTED_CURRENT')
        provider.current = AsyncMock(return_value=WeatherEvidence('Synthetic', NOW+timedelta(hours=1), 20, 1, 3))
        self.assertEqual((await describe_context(timezone_name='UTC', now=NOW, weather_consent=True,
                          latitude=12, longitude=76, weather_provider=provider))['weather']['status'], 'UNAVAILABLE')
        provider.current = AsyncMock(side_effect=RuntimeError('private failure text'))
        result = await describe_context(timezone_name='UTC', now=NOW, weather_consent=True,
                                        latitude=12, longitude=76, weather_provider=provider)
        self.assertEqual(result['weather'], {'status':'UNAVAILABLE'})
        self.assertNotIn('private failure', str(result))

    async def test_open_meteo_adapter_has_fixed_endpoint_and_validates_units(self):
        requests=[]
        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={'current_units':{'temperature_2m':'°C','precipitation':'mm'},
                'current':{'time':int(NOW.timestamp()),'temperature_2m':21.5,'precipitation':0.2,'weather_code':3}})
        provider=OpenMeteoWeather(transport=httpx.MockTransport(handler))
        result=await describe_context(timezone_name='UTC', now=NOW, weather_consent=True,
                                      latitude=12.2, longitude=76.3, weather_provider=provider)
        self.assertEqual(result['weather']['status'],'FRESH')
        self.assertEqual(result['weather']['source'],'Open-Meteo')
        self.assertEqual((requests[0].url.scheme,requests[0].url.host,requests[0].url.path),
                         ('https','api.open-meteo.com','/v1/forecast'))
        self.assertEqual(requests[0].url.params['timeformat'],'unixtime')
        self.assertNotIn('authorization',requests[0].headers)
        invalid=OpenMeteoWeather(transport=httpx.MockTransport(lambda _:httpx.Response(200,json={
            'current_units':{'temperature_2m':'°F','precipitation':'mm'},
            'current':{'time':int(NOW.timestamp()),'temperature_2m':70,'precipitation':0,'weather_code':1}})))
        with self.assertRaises(WeatherUnavailable): await invalid.current(12,76)

    async def test_invalid_provider_data_and_redirect_fail_closed(self):
        for response in (httpx.Response(302,headers={'Location':'https://example.com'}),
                         httpx.Response(200,content=b'x'*32769),
                         httpx.Response(200,json={'current':{},'current_units':{}})):
            provider=OpenMeteoWeather(transport=httpx.MockTransport(lambda _, r=response:r))
            with self.subTest(status=response.status_code), self.assertRaises(WeatherUnavailable):
                await provider.current(12,76)
        provider=type('Provider',(),{})()
        provider.current=AsyncMock(return_value=WeatherEvidence('Synthetic',NOW,float('nan'),0,1))
        result=await describe_context(timezone_name='UTC',now=NOW,weather_consent=True,latitude=12,longitude=76,weather_provider=provider)
        self.assertEqual(result['weather']['status'],'UNAVAILABLE')
