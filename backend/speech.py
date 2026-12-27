"""Bounded, opt-in audio transcription. This route has no commerce authority."""

import asyncio
from collections import deque
from contextlib import closing
from hashlib import sha256
from hmac import compare_digest
import json
from math import ceil
import os
import struct
import time
from typing import Protocol

import httpx
from fastapi import APIRouter, Cookie, Header, HTTPException, Request
from starlette.requests import ClientDisconnect

from backend import genie, transaction_authority
from backend.dev_api import connect

router = APIRouter(prefix='/api/genie/voice')
MODEL = 'whisper-large-v3-turbo'
SUPPORTED_MODELS = {MODEL, 'whisper-large-v3'}
GROQ_API = 'https://api.groq.com/openai/v1'
SAMPLE_RATE = 16_000
MAX_SECONDS = 30
MAX_BYTES = 44 + 2 * SAMPLE_RATE * MAX_SECONDS
MIN_BYTES = 44 + 2 * SAMPLE_RATE // 100
CALLS_PER_ACCOUNT = 4
CALLS_PER_SERVER = 12
MAX_IN_FLIGHT = 2
WINDOW = 60
LANGUAGES = {'auto', 'en', 'hi'}


class Transcriber(Protocol):
    provider: str

    async def transcribe(self, audio: bytes, language: str) -> dict:
        ...


class GroqTranscriber:
    provider = 'groq'

    def __init__(self, credential: str, model: str = MODEL):
        self.credential = credential
        self.model = model
        self.verified_until = 0.0
        self.cooldown_until = 0.0

    def ensure_available(self):
        remaining = ceil(self.cooldown_until - time.monotonic())
        if remaining > 0:
            self.rate_limited(remaining)

    @staticmethod
    def rate_limited(seconds):
        raise HTTPException(429, 'Speech provider rate limit reached. Try again later or type your request.',
                            headers={'Retry-After': str(seconds)})

    async def response(self, http, method, path, **kwargs):
        self.ensure_available()
        async with http.stream(method, GROQ_API + path, **kwargs) as upstream:
            if upstream.status_code == 429:
                retry = upstream.headers.get('retry-after', '')
                seconds = min(max(int(retry), 1), 300) if retry.isascii() and retry.isdigit() and len(retry) <= 6 else WINDOW
                self.cooldown_until = max(self.cooldown_until, time.monotonic() + seconds)
                self.rate_limited(seconds)
            if upstream.status_code in (401, 403, 404):
                self.verified_until = 0
                raise HTTPException(503, 'The configured speech model is unavailable. Use browser speech or type.')
            if upstream.status_code != 200 or upstream.headers.get('content-encoding', 'identity') != 'identity':
                raise HTTPException(502, 'Transcription did not complete. Try again or type your request.')
            body = bytearray()
            async for chunk in upstream.aiter_raw(chunk_size=4096):
                if len(body) + len(chunk) > 32_768:
                    raise ValueError('Speech response too large')
                body.extend(chunk)
        result = json.loads(body)
        if not isinstance(result, dict):
            raise ValueError('Invalid speech response')
        return result

    async def transcribe(self, audio: bytes, language: str) -> dict:
        headers = {'Authorization': 'Bearer ' + self.credential, 'Accept-Encoding': 'identity'}
        try:
            async with asyncio.timeout(18), httpx.AsyncClient(
                headers=headers, timeout=httpx.Timeout(12, connect=5), follow_redirects=False
            ) as http:
                if self.verified_until <= time.monotonic():
                    model = await self.response(http, 'GET', '/models/' + self.model)
                    if model.get('id') != self.model:
                        raise HTTPException(503, 'The configured speech model is unavailable. Use browser speech or type.')
                    self.verified_until = time.monotonic() + 300
                fields = {'model': self.model, 'response_format': 'json', 'temperature': '0'}
                if language != 'auto':
                    fields['language'] = language
                result = await self.response(http, 'POST', '/audio/transcriptions', data=fields,
                                             files={'file': ('recording.wav', audio, 'audio/wav')})
        except (TimeoutError, httpx.TimeoutException):
            raise HTTPException(504, 'Speech processing timed out. Try again or type your request.') from None
        except (ValueError, httpx.HTTPError):
            raise HTTPException(502, 'Transcription did not complete. Try again or type your request.') from None
        text = result.get('text')
        if not isinstance(text, str) or not (0 < len(text.strip()) <= 4000):
            raise HTTPException(422, 'No usable speech was detected. Try again or type your request.')
        return {'text': text.strip()}


_groq_provider: GroqTranscriber | None = None
_admissions = deque()
_in_flight: set[int] = set()


def configured_provider() -> Transcriber | None:
    global _groq_provider
    key = os.environ.get('GROQ_API_KEY')
    model = os.environ.get('TWIGGY_GROQ_SPEECH_MODEL', MODEL).strip()
    if os.environ.get('TWIGGY_SPEECH_PROVIDER', '').strip().lower() != 'groq' or not key or model not in SUPPORTED_MODELS:
        return None
    if _groq_provider is None or (_groq_provider.credential, _groq_provider.model) != (key, model):
        _groq_provider = GroqTranscriber(key, model)
    return _groq_provider


def speech_owner(cookie):
    session = genie.session_for(cookie)
    genie.ensure_active(session)
    if 'expires_at' not in session:
        raise HTTPException(403, 'Server transcription requires a signed-in account.')
    uid, token = session['uid'], session['token']
    if os.environ.get('TWIGGY_STORAGE_BACKEND', '').strip().lower() == 'postgresql':
        from backend import postgres_genie_v19
        postgres_genie_v19.owner(session)
    else:
        with closing(connect(genie.DB)) as db:
            if not transaction_authority.valid(db, uid, sha256(token.encode()).hexdigest()):
                raise HTTPException(401, 'Session unavailable.')
    return uid


def admit(uid):
    # No await occurs between admission and marking the request as in flight.
    now = time.monotonic()
    while _admissions and _admissions[0][0] <= now - WINDOW:
        _admissions.popleft()
    if (uid in _in_flight or len(_in_flight) >= MAX_IN_FLIGHT or len(_admissions) >= CALLS_PER_SERVER
            or sum(account == uid for _, account in _admissions) >= CALLS_PER_ACCOUNT):
        raise HTTPException(429, 'Voice input is busy. Try again shortly or type your request.',
                            headers={'Retry-After': str(WINDOW)})
    _admissions.append((now, uid))
    _in_flight.add(uid)


async def read_recording(request):
    if request.headers.get('content-type', '').strip().lower() != 'audio/wav':
        raise HTTPException(415, 'Expected a PCM WAV recording.')
    length = request.headers.get('content-length')
    if length is not None:
        if not length.isascii() or not length.isdigit() or len(length) > 10 or int(length) > MAX_BYTES:
            raise HTTPException(413, 'Voice recordings are limited to 30 seconds.')
    data = bytearray()
    try:
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(data) + len(chunk) > MAX_BYTES:
                    raise HTTPException(413, 'Voice recordings are limited to 30 seconds.')
                data.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, 'The voice recording upload timed out.') from None
    except ClientDisconnect:
        raise HTTPException(400, 'The voice recording upload ended.') from None
    # The browser emits a fixed 44-byte, little-endian PCM header. Reject extra
    # chunks and inconsistent lengths, so duration is verified from the payload.
    if len(data) < 46 or len(data) % 2 or struct.unpack_from(
        '<4sI4s4sIHHIIHH4sI', data
    ) != (b'RIFF', len(data)-8, b'WAVE', b'fmt ', 16, 1, 1, SAMPLE_RATE,
          2*SAMPLE_RATE, 2, 16, b'data', len(data)-44):
        raise HTTPException(422, 'Use a supported 16 kHz mono PCM recording.')
    if len(data) < MIN_BYTES or not any(memoryview(data)[44:]):
        raise HTTPException(422, 'No usable speech was detected. Try again or type your request.')
    return bytes(data)


def recording_binding(cookie):
    return sha256(('twiggy-voice:' + cookie).encode()).hexdigest()


@router.get('/options')
async def options(request: Request, x_twiggy_request: str | None = Header(default=None),
                  twiggy_session: str | None = Cookie(default=None)):
    genie.guard(request, x_twiggy_request)
    provider = configured_provider()
    if provider is None:
        return {'server_transcription': False}
    speech_owner(twiggy_session)
    return {'server_transcription': True, 'provider': provider.provider,
            'recording_binding': recording_binding(twiggy_session)}


@router.post('/transcribe')
async def transcribe(request: Request, x_twiggy_request: str | None = Header(default=None),
                     twiggy_session: str | None = Cookie(default=None),
                     x_twiggy_voice_language: str = Header(default='auto'),
                     x_twiggy_voice_binding: str = Header(default='')):
    genie.guard(request, x_twiggy_request)
    uid = speech_owner(twiggy_session)
    provider = configured_provider()
    if provider is None:
        raise HTTPException(503, 'Server transcription is unavailable. Use browser speech or type.')
    if (len(x_twiggy_voice_binding) != 64 or not x_twiggy_voice_binding.isascii()
            or not compare_digest(x_twiggy_voice_binding, recording_binding(twiggy_session))):
        raise HTTPException(409, 'The recording belongs to a different session. Start a new recording.')
    if x_twiggy_voice_language not in LANGUAGES:
        raise HTTPException(422, 'Choose automatic, English, or Hindi transcription.')
    admit(uid)
    try:
        audio = await read_recording(request)
        speech_owner(twiggy_session)
        result = await provider.transcribe(audio, x_twiggy_voice_language)
        speech_owner(twiggy_session)
        return result
    finally:
        _in_flight.discard(uid)
