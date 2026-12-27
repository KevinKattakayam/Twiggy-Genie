/* Voice is an optional browser capability. Nothing here sends or approves a
   message: recognized speech is placed in the editable composer for review. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory;
  else root.createTwiggyVoice = factory;
})(typeof globalThis === 'object' ? globalThis : this, function createTwiggyVoice(options) {
  'use strict';
  const {elements, Recognition, synthesis, Utterance, lastReply, secureContext = true,
         capture, serverOptions, transcribe, sessionScope = () => null} = options;
  const {start, stop, cancel, play, stopPlayback, language, message, status, partial, composer, mode, panel} = elements;
  let active = null, recording = null, finals = new Map(), reading = false, generation = 0, playbackGeneration = 0;
  let serverReady = false, recordingBinding = null, manualMode = false, optionGeneration = 0, limitTimer = null;
  const announce = text => { status.textContent = text; };
  const browserInput = typeof Recognition === 'function' && secureContext;
  const serverInput = Boolean(capture?.supported && secureContext);
  const supportedOutput = Boolean(synthesis && typeof synthesis.speak === 'function' && typeof Utterance === 'function');
  const serverMode = () => mode?.value === 'groq';
  const supportedInput = () => serverMode() ? serverInput && serverReady : browserInput;

  function refreshControls() {
    const busy = Boolean(active || recording);
    start.disabled = busy || !supportedInput();
    stop.disabled = !active && !recording?.handle || Boolean(recording?.processing);
    language.disabled = busy;
    if (cancel) cancel.disabled = !busy;
    if (mode) {
      mode.disabled = busy;
      stop.textContent = serverMode() ? 'Transcribe recording' : 'Finish listening';
      start.textContent = serverMode() ? 'Record for Groq' : 'Start listening';
      for (const entry of mode.options) entry.disabled = entry.value === 'groq' ? !serverReady : !browserInput;
      for (const entry of language.options) if (entry.value === 'auto') entry.disabled = !serverMode();
      if (!serverMode() && language.value === 'auto') language.value = 'en-IN';
    }
  }

  function appendText(text) {
    const existing = message.value.trim();
    // The single-line composer strips line breaks, so retain the word boundary.
    const transcript = text.replace(/[\r\n]+/g, ' ').trim();
    const combined = existing ? existing + ' ' + transcript : transcript;
    if ([...combined].length > 4000) {
      announce('The transcript will not fit. Shorten the message or record a shorter request. Your draft is unchanged.');
      return false;
    }
    message.value = combined;
    message.dispatchEvent(new Event('input', {bubbles:true}));
    return true;
  }

  function resetListening(preserve) {
    const text = [...finals.entries()].sort((a,b) => a[0]-b[0]).map(entry => entry[1]).join(' ').trim();
    const appended = !preserve || !text || appendText(text);
    clearTimeout(limitTimer);
    finals = new Map(); partial.textContent = ''; active = null;
    refreshControls();
    return appended;
  }

  function discardRecognition(preserve = false) {
    generation += 1;
    const current = active;
    const appended = resetListening(preserve);
    if (current) { try { current.abort(); } catch (_) { /* Already stopped. */ } }
    return appended;
  }

  function endRecording() {
    const current = recording;
    if (!current) return;
    recording = null;
    clearTimeout(limitTimer);
    current.controller.abort();
    refreshControls();
  }

  async function finishRecording() {
    const current = recording;
    if (!current?.handle || current.processing) return;
    if (current.scope !== sessionScope()) { endRecording(); return; }
    current.processing = true;
    refreshControls();
    announce('Processing recording with Groq. You can cancel or type your request.');
    try {
      const audio = await current.handle.stop();
      if (recording !== current || current.scope !== sessionScope()) return;
      if (audio.size < 46) { announce('No audio was recorded. Try again or type your request.'); return; }
      const result = await transcribe(audio, current.language, current.controller.signal, current.binding);
      if (recording !== current || current.scope !== sessionScope()) return;
      if (appendText(result.text)) announce('Voice text added. Check quantities, budget and restrictions before sending.');
    } catch (error) {
      if (recording !== current || current.scope !== sessionScope()) return;
      if (error?.status === 429) {
        const delay = error.retryAfter;
        announce(delay > 0 ? 'Transcription is rate limited. Try again in ' + delay + ' seconds, or type your request.' :
          'Transcription is rate limited. Try again later or type your request.');
      } else if (error?.status === 408 || error?.status === 504 || error?.name === 'TimeoutError') {
        announce('Transcription timed out. Try again or type your request.');
      } else if ([401,403,409,410].includes(error?.status)) {
        announce('The session changed. Sign in and start a new recording, or type your request.');
      } else if (error?.status === 422) {
        announce('No usable speech was detected. Try again or type your request.');
      } else {
        announce('Groq transcription did not complete. Choose browser speech if available or type your request.');
      }
    } finally {
      if (recording === current) endRecording();
    }
  }

  async function startRecording() {
    const current = {controller:new AbortController(), scope:sessionScope(), binding:recordingBinding,
      language:language.value === 'auto' ? 'auto' : language.value.split('-')[0]};
    recording = current;
    refreshControls();
    announce('Waiting for microphone permission.');
    try {
      current.handle = await capture.start(current.controller.signal);
      if (recording !== current || current.scope !== sessionScope()) {
        if (recording === current) endRecording();
        return;
      }
      refreshControls();
      announce('Recording, up to 30 seconds. Select Transcribe recording to send it to Groq.');
      limitTimer = setTimeout(() => {
        if (recording !== current || current.processing) return;
        endRecording();
        announce('Recording limit reached. Record a shorter message or type your request.');
      }, 30_000);
    } catch (error) {
      if (recording !== current) return;
      endRecording();
      announce(error?.name === 'NotAllowedError' ? 'Microphone access was denied. You can type your request.' :
        error?.name === 'NotFoundError' ? 'No microphone is available. You can type your request.' :
        'Could not start recording. Choose browser speech if available or type your request.');
    }
  }

  async function configureServer() {
    if (!serverInput || !serverOptions) return;
    const scope = sessionScope();
    const check = ++optionGeneration;
    let binding = null;
    try {
      const settings = await serverOptions();
      if (settings.server_transcription === true && settings.provider === 'groq' &&
          typeof settings.recording_binding === 'string' && /^[0-9a-f]{64}$/.test(settings.recording_binding)) {
        binding = settings.recording_binding;
      }
    } catch (_) { /* Keep the existing browser or typed fallback. */ }
    if (check !== optionGeneration || scope !== sessionScope()) return;
    recordingBinding = binding;
    const available = serverReady = binding !== null;
    if (!active && !recording) {
      if (available && (!manualMode || !browserInput)) {
        mode.value = 'groq';
        if (!manualMode) language.value = 'auto';
        announce('Groq speech is configured. Audio is sent only when you select Transcribe recording.');
      } else if (!available) {
        mode.value = 'browser';
        if (!browserInput) announce('Voice input is unavailable. You can type your request.');
      }
      refreshControls();
    }
  }

  refreshControls();
  play.disabled = !supportedOutput; stopPlayback.disabled = true;
  if (!browserInput) announce(secureContext ? 'Browser speech is unavailable. You can type your request.' : 'Voice input requires a secure connection. You can type your request.');
  else if (!supportedOutput) announce('Voice playback is unavailable in this browser. You can read responses.');
  panel?.addEventListener('toggle', () => { if (panel.open) configureServer(); });
  mode?.addEventListener('change', () => {
    manualMode = true;
    refreshControls();
    announce(serverMode() ? 'Audio is sent to Groq only when you select Transcribe recording.' :
      'Your browser may send speech to its speech provider.');
  });
  cancel?.addEventListener('click', () => {
    if (recording) endRecording();
    if (active) discardRecognition();
    announce('Voice input canceled. You can type your request.');
  });

  start.addEventListener('click', () => {
    if (!supportedInput() || active || recording) return;
    // Prevent spoken responses feeding back into an active microphone session.
    if (supportedOutput && reading) {
      playbackGeneration += 1; synthesis.cancel(); reading = false; stopPlayback.disabled = true;
    }
    if (serverMode()) { startRecording(); return; }
    const currentGeneration = ++generation;
    let recognition;
    try {
      recognition = new Recognition();
      recognition.lang = language.value;
      recognition.interimResults = true;
      recognition.continuous = false;
      recognition.maxAlternatives = 1;
      active = recognition; finals = new Map();
      refreshControls();
      recognition.onstart = () => { if (currentGeneration === generation) announce('Listening. Stop when finished, then review the text before sending.'); };
      recognition.onresult = event => {
        if (currentGeneration !== generation) return;
        let interim = [];
        for (let i = event.resultIndex; i < event.results.length; i++) {
          const result = event.results[i];
          const text = String(result?.[0]?.transcript || '').trim();
          if (result.isFinal && text) finals.set(i, text);
          else if (!result.isFinal && text) interim.push(text);
        }
        partial.textContent = interim.length ? 'Hearing: ' + interim.join(' ') : '';
      };
      recognition.onerror = event => {
        if (currentGeneration !== generation) return;
        const kind = event?.error;
        const text = kind === 'not-allowed' || kind === 'service-not-allowed' ? 'Microphone access was denied. You can type your request.' :
          kind === 'no-speech' ? 'No speech was detected. Try again or type your request.' :
          kind === 'audio-capture' ? 'No microphone is available. You can type your request.' :
          kind === 'network' ? 'Speech recognition needs a connection. You can type your request.' :
          'Voice input stopped. You can type your request.';
        const appended = resetListening(true);
        generation += 1;
        if (appended) announce(text);
      };
      recognition.onend = () => {
        if (currentGeneration !== generation) return;
        const hasFinal = finals.size > 0;
        const appended = resetListening(true);
        generation += 1;
        if (appended) announce(hasFinal ? 'Voice text added. Review and edit it before sending.' : 'Listening stopped. You can type your request.');
      };
      recognition.start();
      limitTimer = setTimeout(() => {
        if (currentGeneration === generation) {
          if (discardRecognition(true)) announce('Listening limit reached. Review any voice text or type your request.');
        }
      },30_000);
    } catch (_) {
      resetListening(false); generation += 1;
      announce('Could not start voice input. Check microphone permissions or type your request.');
    }
  });
  stop.addEventListener('click', () => {
    if (recording) { finishRecording(); return; }
    if (!active) return;
    try { active.stop(); announce('Finishing voice input. Review the text before sending.'); }
    catch (_) {
      const appended = resetListening(true);
      generation += 1;
      if (appended) announce('Voice input stopped. Review the text before sending.');
    }
  });
  play.addEventListener('click', () => {
    if (!supportedOutput) return;
    const text = String(lastReply() || '').trim();
    if (!text) { announce('There is no assistant response to read yet.'); return; }
    try {
      // Keep finalized speech editable, then invalidate late recognition
      // callbacks before starting playback. Interim text is not submitted.
      if (active && !discardRecognition(true)) return;
      if (recording) endRecording();
      const currentPlayback = ++playbackGeneration;
      synthesis.cancel();
      const utterance = new Utterance(text.slice(0,8000));
      const hindi = /[\u0900-\u097f]/.test(text);
      utterance.lang = hindi ? 'hi-IN' : language.value === 'auto' ? 'en-IN' : language.value;
      const voices = synthesis.getVoices?.() || [];
      const sameLanguage = voice => voice.lang.toLowerCase().split('-')[0] === utterance.lang.toLowerCase().split('-')[0];
      const match = voices.find(voice => voice.lang.toLowerCase() === utterance.lang.toLowerCase()) || voices.find(sameLanguage);
      if (match) utterance.voice = match;
      utterance.onstart = () => { if (currentPlayback !== playbackGeneration) return; reading = true; stopPlayback.disabled = false; announce(text.length > 8000 ? 'Reading the first part of the latest response.' : 'Reading the latest response.'); };
      utterance.onend = () => { if (currentPlayback !== playbackGeneration) return; reading = false; stopPlayback.disabled = true; announce('Voice playback finished.'); };
      utterance.onerror = () => { if (currentPlayback !== playbackGeneration) return; reading = false; stopPlayback.disabled = true; announce('Voice playback is unavailable. You can read the response.'); };
      synthesis.speak(utterance);
      reading = true; stopPlayback.disabled = false;
    } catch (_) { reading = false; stopPlayback.disabled = true; announce('Voice playback is unavailable. You can read the response.'); }
  });
  stopPlayback.addEventListener('click', () => {
    if (!supportedOutput) return;
    playbackGeneration += 1; synthesis.cancel(); reading = false; stopPlayback.disabled = true; announce('Voice playback stopped.');
  });
  composer.addEventListener('submit', () => {
    if (active) discardRecognition();
    if (recording) endRecording();
  }, true);
  function dispose() {
    optionGeneration += 1;
    discardRecognition();
    endRecording();
    playbackGeneration += 1;
    if (supportedOutput && reading) synthesis.cancel();
    reading = false;
    stopPlayback.disabled = true;
  }
  return {dispose, sessionChanged() {
    dispose();
    serverReady = false;
    recordingBinding = null;
    manualMode = false;
    if (mode) mode.value = 'browser';
    refreshControls();
    if (panel?.open) configureServer();
  }};
});
