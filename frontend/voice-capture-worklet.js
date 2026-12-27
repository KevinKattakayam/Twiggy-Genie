class TwiggyVoiceCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.window = sampleRate;
    this.block = new Int16Array(1600);
    this.index = 0;
    this.sum = 0;
    this.weight = 0;
    this.port.onmessage = () => {
      this.port.postMessage({samples:this.block.slice(0, this.index), final:true});
    };
  }

  process(inputs) {
    const samples = inputs[0]?.[0];
    if (!samples) return true;
    for (const sample of samples) {
      // Average the source frames covered by each 16 kHz output sample.
      let remaining = 16000;
      while (remaining > 0) {
        const portion = Math.min(remaining, this.window - this.weight);
        this.sum += sample * portion;
        this.weight += portion;
        remaining -= portion;
        if (this.weight >= this.window) {
          const level = Math.min(1, Math.max(-1, this.sum / this.window));
          this.block[this.index++] = Math.round(level * (level < 0 ? 32768 : 32767));
          this.sum = 0;
          this.weight = 0;
          if (this.index === this.block.length) {
            this.port.postMessage({samples:this.block}, [this.block.buffer]);
            this.block = new Int16Array(1600);
            this.index = 0;
          }
        }
      }
    }
    return true;
  }
}

registerProcessor('twiggy-voice-capture', TwiggyVoiceCapture);
