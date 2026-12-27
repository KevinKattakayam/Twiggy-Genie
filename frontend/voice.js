/* Voice is an optional browser capability. Nothing here sends or approves a
   message: recognized speech is placed in the editable composer for review. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory;
  else root.createTwiggyVoice = factory;
})(typeof globalThis === 'object' ? globalThis : this, function createTwiggyVoice(options) {
  'use strict';
  const {elements, Recognition, synthesis, Utterance, lastReply, secureContext = true} = options;
  const {start, stop, play, stopPlayback, language, message, status, partial, composer} = elements;
  let active = null, finals = new Map(), reading = false, generation = 0, playbackGeneration = 0;
  const announce = text => { status.textContent = text; };
  const supportedInput = typeof Recognition === 'function' && secureContext;
  const supportedOutput = Boolean(synthesis && typeof synthesis.speak === 'function' && typeof Utterance === 'function');
  start.disabled = !supportedInput; stop.disabled = true;
  play.disabled = !supportedOutput; stopPlayback.disabled = true;
  if (!supportedInput) announce(secureContext ? 'Voice input is unavailable in this browser. You can type your request.' : 'Voice input requires a secure connection. You can type your request.');
  else if (!supportedOutput) announce('Voice playback is unavailable in this browser. You can read responses.');

  function resetListening(preserve) {
    const text = [...finals.entries()].sort((a,b) => a[0]-b[0]).map(entry => entry[1]).join(' ').trim();
    if (preserve && text) {
      const existing = message.value.trim();
      message.value = existing ? existing + ' ' + text : text;
      message.dispatchEvent(new Event('input', {bubbles:true}));
    }
    finals = new Map(); partial.textContent = ''; active = null;
    start.disabled = !supportedInput; stop.disabled = true; language.disabled = false;
  }
  function discardRecognition(preserve = false) {
    generation += 1;
    const current = active;
    resetListening(preserve);
    if (current) { try { current.abort(); } catch (_) { /* Already stopped. */ } }
  }
  start.addEventListener('click', () => {
    if (!supportedInput || active) return;
    // Prevent spoken responses feeding back into an active microphone session.
    if (supportedOutput && reading) {
      playbackGeneration += 1; synthesis.cancel(); reading = false; stopPlayback.disabled = true;
    }
    const currentGeneration = ++generation;
    let recognition;
    try {
      recognition = new Recognition();
      recognition.lang = language.value;
      recognition.interimResults = true;
      recognition.continuous = false;
      recognition.maxAlternatives = 1;
      active = recognition; finals = new Map();
      start.disabled = true; stop.disabled = false; language.disabled = true;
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
        resetListening(true); generation += 1; announce(text);
      };
      recognition.onend = () => {
        if (currentGeneration !== generation) return;
        const hasFinal = finals.size > 0;
        resetListening(true); generation += 1;
        announce(hasFinal ? 'Voice text added. Review and edit it before sending.' : 'Listening stopped. You can type your request.');
      };
      recognition.start();
    } catch (_) {
      resetListening(false); generation += 1;
      announce('Could not start voice input. Check microphone permissions or type your request.');
    }
  });
  stop.addEventListener('click', () => {
    if (!active) return;
    try { active.stop(); announce('Finishing voice input. Review the text before sending.'); }
    catch (_) { resetListening(true); generation += 1; announce('Voice input stopped. Review the text before sending.'); }
  });
  play.addEventListener('click', () => {
    if (!supportedOutput) return;
    const text = String(lastReply() || '').trim();
    if (!text) { announce('There is no assistant response to read yet.'); return; }
    try {
      // Keep finalized speech editable, then invalidate late recognition
      // callbacks before starting playback. Interim text is not submitted.
      if (active) discardRecognition(true);
      const currentPlayback = ++playbackGeneration;
      synthesis.cancel();
      const utterance = new Utterance(text.slice(0,8000));
      utterance.lang = language.value;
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
  composer.addEventListener('submit', () => { if (active) discardRecognition(); }, true);
  return {dispose() { discardRecognition(); playbackGeneration += 1; if (supportedOutput && reading) synthesis.cancel(); reading = false; stopPlayback.disabled = true; }};
});
