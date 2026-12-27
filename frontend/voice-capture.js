(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory;
  else root.twiggyVoiceCapture = factory;
})(typeof globalThis === 'object' ? globalThis : this, function voiceCapture(environment) {
  'use strict';
  const Context = environment.AudioContext || environment.webkitAudioContext;
  const media = environment.navigator?.mediaDevices;
  const Worklet = environment.AudioWorkletNode;
  const rate = 16000;
  const maxSamples = rate * 30;
  const supported = typeof Context === 'function' && typeof Worklet === 'function' && typeof media?.getUserMedia === 'function';

  function wave(samples) {
    const view = new DataView(new ArrayBuffer(44 + samples.length * 2));
    function word(name, offset) {
      for (const [index, letter] of [...name].entries()) view.setUint8(offset + index, letter.charCodeAt(0));
    }
    word('RIFF',0);
    view.setUint32(4, view.byteLength - 8, true);
    word('WAVEfmt ',8);
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, rate, true);
    view.setUint32(28, rate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    word('data',36);
    view.setUint32(40, samples.length * 2, true);
    for (const [index, sample] of samples.entries()) view.setInt16(44 + index*2, sample, true);
    return new Blob([view.buffer], {type:'audio/wav'});
  }

  async function start(signal) {
    const context = new Context();
    let stream, source, processor, count = 0, finish, closed = false;
    const samples = new Int16Array(maxSamples);

    function close() {
      if (closed) return;
      closed = true;
      source?.disconnect();
      processor?.disconnect();
      stream?.getTracks().forEach(track => track.stop());
      context.close().catch(() => {});
      signal.removeEventListener('abort', abort);
    }

    function abort() {
      close();
      finish?.reject(new DOMException('Voice input canceled', 'AbortError'));
    }

    if (signal.aborted) {
      close();
      throw new DOMException('Voice input canceled', 'AbortError');
    }
    signal.addEventListener('abort', abort, {once:true});
    // Resume on the original click, before the microphone permission prompt.
    const resumed = context.resume();
    resumed.catch(() => {});
    try {
      stream = await media.getUserMedia({audio:{channelCount:1, echoCancellation:true}, video:false});
      if (signal.aborted) {
        stream.getTracks().forEach(track => track.stop());
        throw new DOMException('Voice input canceled', 'AbortError');
      }
      if (!context.audioWorklet) throw new DOMException('Audio worklet unavailable', 'NotSupportedError');
      await context.audioWorklet.addModule('/assets/voice-capture-worklet.js');
      await resumed;
      if (signal.aborted) throw new DOMException('Voice input canceled', 'AbortError');
      source = context.createMediaStreamSource(stream);
      processor = new Worklet(context, 'twiggy-voice-capture', {channelCount:1, channelCountMode:'explicit'});
      processor.port.onmessage = ({data}) => {
        if (closed) return;
        const block = data.samples.subarray(0, maxSamples - count);
        samples.set(block, count);
        count += block.length;
        if (data.final) finish?.resolve();
      };
      // The worklet emits silence to the output while passing PCM to the main thread.
      source.connect(processor);
      processor.connect(context.destination);
    } catch (error) {
      close();
      throw error;
    }

    return {
      async stop() {
        let deadline;
        try {
          await new Promise((resolve, reject) => {
            finish = {resolve, reject};
            deadline = setTimeout(() => reject(new Error('Could not finish microphone recording')), 1000);
            processor.port.postMessage('finish');
          });
          return wave(samples.subarray(0, count));
        } finally {
          clearTimeout(deadline);
          close();
        }
      }
    };
  }

  return {supported, start};
});
