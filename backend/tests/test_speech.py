"""Voice adapter and authenticated browser route, with an isolated upstream fixture."""

from collections import deque
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx

from backend import accounts, app as app_module, genie, speech
from backend.app import app
from backend.dev_api import connect


def recording(seconds=1, *, sample=1):
    data = struct.pack('<h', sample) * (speech.SAMPLE_RATE * seconds)
    return struct.pack('<4sI4s4sIHHIIHH4sI', b'RIFF', len(data)+36, b'WAVE',
                       b'fmt ', 16, 1, 1, speech.SAMPLE_RATE, 2*speech.SAMPLE_RATE,
                       2, 16, b'data', len(data)) + data


class SpeechRouteTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        database = str(Path(temp) / 'speech.sqlite3')
        with patch.object(app_module, 'DB', database), patch.dict(speech.os.environ, {
            'TWIGGY_STORAGE_BACKEND':'sqlite', 'TWIGGY_CATALOG_SOURCE':'synthetic-development-only',
        }):
            app_module.setup()
        token = 'account-test-credential'
        expires = time.time()+60
        with closing(connect(database)) as db, db:
            user = db.execute("INSERT INTO users(diet,allergens,city,budget) VALUES('veg','[]','Lake City',500)").lastrowid
            db.execute('INSERT INTO accounts VALUES(?,?,?)', (user,'speech-test','unused'))
            digest = sha256(token.encode()).hexdigest()
            db.execute('INSERT INTO tokens VALUES(?,?)', (digest,user))
            db.execute('INSERT INTO account_sessions VALUES(?,?)', (digest,expires))
        self.enterContext(patch.object(genie, 'DB', database))
        self.enterContext(patch.object(genie, 'SESSIONS', {
            'signed-in': {'uid':user, 'token':token, 'expires_at':expires},
            'temporary': {'uid':user, 'token':token}
        }))
        self.enterContext(patch.object(speech, '_admissions', deque()))
        self.enterContext(patch.object(speech, '_in_flight', set()))
        self.enterContext(patch.object(speech, '_groq_provider', None))
        self.enterContext(patch.dict(speech.os.environ, {
            'TWIGGY_SPEECH_PROVIDER':'groq', 'GROQ_API_KEY':'upstream-test-key',
            'TWIGGY_GROQ_SPEECH_MODEL':speech.MODEL,
        }))
        self.http_class = httpx.AsyncClient
        self.client = self.http_class(transport=httpx.ASGITransport(app=app), base_url='http://testserver')
        self.addAsyncCleanup(self.client.aclose)
        self.audio = recording()

    async def request(self, body=None, *, cookie='signed-in', language='auto', content_type='audio/wav',
                      marker='1', origin='http://testserver', binding=None):
        self.client.cookies.set('twiggy_session', cookie)
        return await self.client.post('/api/genie/voice/transcribe', content=self.audio if body is None else body,
                                headers={'X-Twiggy-Request':marker, 'Origin':origin, 'Content-Type':content_type,
                                         'X-Twiggy-Voice-Language':language, 'X-Twiggy-Voice-Binding':binding or speech.recording_binding(cookie)})

    def use_provider(self, handler):
        class Stream(httpx.AsyncByteStream):
            def __init__(self, payload):
                self.payload = payload

            async def __aiter__(self):
                yield self.payload

        def streaming_handler(request):
            result = handler(request)
            return httpx.Response(result.status_code, headers=result.headers, stream=Stream(result.content))

        self.enterContext(patch.object(speech.httpx, 'AsyncClient', side_effect=lambda **kwargs:
                                        self.http_class(transport=httpx.MockTransport(streaming_handler), **kwargs)))

    async def test_authenticated_transcription_verifies_model_and_sends_only_audio(self):
        requests = []
        def upstream(request):
            self.assertEqual(request.headers['authorization'], 'Bearer upstream-test-key')
            if request.method == 'GET':
                self.assertEqual(request.url.path, '/openai/v1/models/whisper-large-v3-turbo')
                requests.append('model')
                return httpx.Response(200,json={'id':speech.MODEL})
            self.assertEqual(request.url.path, '/openai/v1/audio/transcriptions')
            body = request.read()
            self.assertIn(self.audio, body)
            self.assertNotIn(b'account-test-credential', body)
            self.assertNotIn(b'signed-in', body)
            requests.append(body)
            return httpx.Response(200,json={'text':'  दो wraps चाहिए  ', 'irrelevant':'private-upstream-value'})
        self.use_provider(upstream)
        self.client.cookies.set('twiggy_session','signed-in')
        options = await self.client.get('/api/genie/voice/options',headers={'X-Twiggy-Request':'1'})
        self.assertEqual(options.json(), {'server_transcription':True,'provider':'groq',
                                          'recording_binding':speech.recording_binding('signed-in')})
        auto = await self.request()
        self.assertEqual(auto.json(), {'text':'दो wraps चाहिए'})
        self.assertEqual(auto.headers['cache-control'], 'no-store')
        self.assertNotIn(b'name="language"', requests[1])
        self.assertEqual((await self.request(language='hi')).status_code, 200)
        self.assertIn(b'name="language"\r\n\r\nhi', requests[2])
        self.assertEqual((await self.request(language='en')).status_code, 200)
        self.assertIn(b'name="language"\r\n\r\nen', requests[3])
        self.assertEqual(requests.count('model'), 1)

    async def test_auth_origin_raw_type_and_duration_are_enforced_before_provider(self):
        self.use_provider(lambda _: self.fail('Malformed or unauthenticated audio reached provider'))
        self.assertEqual((await self.request(cookie='')).status_code, 401)
        self.assertEqual((await self.request(cookie='temporary')).status_code, 403)
        self.assertEqual((await self.request(origin='https://other.example')).status_code, 403)
        self.assertEqual((await self.request(marker='')).status_code, 403)
        self.assertEqual((await self.request(binding=speech.recording_binding('stale-session'))).status_code, 409)
        self.assertEqual((await self.request(content_type='audio/webm')).status_code, 415)
        self.assertEqual((await self.request(body=recording(31))).status_code, 413)
        self.assertEqual((await self.request(body=self.audio[:-2])).status_code, 422)
        self.assertEqual((await self.request(language='unsupported')).status_code, 422)
        self.assertEqual((await self.request(body=b'bad')).status_code, 422)
        self.assertEqual((await self.request()).status_code, 429)
        self.assertFalse(speech._in_flight)
        accounts.revoke(genie.DB, 'account-test-credential')
        self.assertEqual((await self.request()).status_code, 401)

    async def test_disabled_unavailable_and_rate_limited_provider_do_not_fallback(self):
        methods = []
        state = {'status':404}
        def upstream(request):
            methods.append(request.method)
            if request.method == 'GET':
                return (httpx.Response(200,json={'id':speech.MODEL}) if state['status']==200 else
                        httpx.Response(state['status'],json={'detail':'sensitive upstream details'}))
            return httpx.Response(429,headers={'Retry-After':'17'},json={'detail':'sensitive upstream details'})
        self.use_provider(upstream)
        with patch.dict(speech.os.environ, {'TWIGGY_SPEECH_PROVIDER':''}):
            self.assertEqual((await self.request()).status_code, 503)
            self.assertEqual(methods, [])
        no_model = await self.request()
        self.assertEqual(no_model.status_code, 503)
        self.assertNotIn('sensitive', no_model.text)
        self.assertEqual(methods, ['GET'])
        state['status'] = 200
        limited = await self.request()
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers['retry-after'], '17')
        self.assertNotIn('sensitive', limited.text)
        cooldown = await self.request()
        self.assertEqual(cooldown.status_code, 429)
        self.assertLessEqual(int(cooldown.headers['retry-after']), 17)
        self.assertEqual(methods, ['GET','GET','POST'])

    async def test_accuracy_model_is_explicit_and_silence_never_reaches_upstream(self):
        calls = []

        def upstream(request):
            if request.method == 'GET':
                self.assertEqual(request.url.path, '/openai/v1/models/whisper-large-v3')
                calls.append('model')
                return httpx.Response(200, json={'id':'whisper-large-v3'})
            calls.append('transcription')
            self.assertIn(b'name="model"\r\n\r\nwhisper-large-v3\r\n', request.read())
            return httpx.Response(200, json={'text':'तीन wraps, no peanuts'})

        self.use_provider(upstream)
        with patch.dict(speech.os.environ, {'TWIGGY_GROQ_SPEECH_MODEL':'arbitrary/model'}):
            self.assertEqual((await self.request()).status_code, 503)
        with patch.dict(speech.os.environ, {'TWIGGY_GROQ_SPEECH_MODEL':'whisper-large-v3'}):
            self.assertEqual((await self.request(body=recording(sample=0))).status_code, 422)
            self.assertEqual(calls, [])
            result = await self.request(language='hi')
            self.assertEqual(result.json(), {'text':'तीन wraps, no peanuts'})
            self.assertEqual(calls, ['model','transcription'])

    async def test_provider_timeout_is_bounded_and_releases_admission(self):
        def upstream(request):
            raise httpx.ReadTimeout('private upstream detail', request=request)
        self.use_provider(upstream)
        timed_out = await self.request()
        self.assertEqual(timed_out.status_code, 504)
        self.assertNotIn('private upstream', timed_out.text)
        self.assertFalse(speech._in_flight)
