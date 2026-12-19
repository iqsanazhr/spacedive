"use strict";

/**
 * Spacedive — Off-Main-Thread 16kHz Int16 PCM Capture AudioWorkletProcessor.
 * Emits 512-sample (32ms @ 16kHz) mono Int16 PCM frames via zero-copy Transferable ArrayBuffer:
 *   port.postMessage({ pcm: ArrayBuffer, rms: number }, [pcm])
 * Includes an anti-aliased 1-pole low-pass + linear-interpolated resampler if the host
 * AudioContext did not honor sampleRate: 16000.
 */
class SpacedivePcmCaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.targetRate = Number(opts.targetRate || 16000);
    this.frameSize = Number(opts.frameSize || 512);
    this.srcRate = typeof sampleRate === "number" && sampleRate > 0 ? sampleRate : 16000;
    this.ratio = this.srcRate / this.targetRate;
    this.outBuf = new Int16Array(this.frameSize);
    this.outOffset = 0;
    this.sumSq = 0;
    this.resamplePos = 0;
    this.prevSample = 0;
    this.lpState = 0;
    this.filteredBuf = new Float32Array(128);
    if (this.ratio > 1.01) {
      const fc = Math.min(this.targetRate * 0.45, 7200);
      const dt = 1.0 / this.srcRate;
      const rc = 1.0 / (2.0 * Math.PI * fc);
      this.lpAlpha = dt / (rc + dt);
    } else {
      this.lpAlpha = 1.0;
    }
  }

  _pushSample(s) {
    const finite = Number.isFinite(s) ? s : 0;
    const clamped = finite < -1 ? -1 : finite > 1 ? 1 : finite;
    this.sumSq += clamped * clamped;
    this.outBuf[this.outOffset++] = clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7fff);
    if (this.outOffset >= this.frameSize) {
      const rms = Math.sqrt(this.sumSq / this.frameSize);
      const transferBuf = this.outBuf.buffer;
      this.port.postMessage({ pcm: transferBuf, rms: Number.isFinite(rms) ? rms : 0 }, [transferBuf]);
      this.outBuf = new Int16Array(this.frameSize);
      this.outOffset = 0;
      this.sumSq = 0;
    }
  }

  process(inputs) {
    const input = inputs && inputs[0];
    if (!input || input.length === 0) return true;
    const ch = input[0];
    if (!ch || ch.length === 0) return true;

    if (Math.abs(this.ratio - 1.0) < 0.001) {
      for (let i = 0; i < ch.length; i++) {
        this._pushSample(ch[i]);
      }
      return true;
    }

    const alpha = this.lpAlpha;
    let lp = this.lpState;
    if (this.filteredBuf.length < ch.length) {
      this.filteredBuf = new Float32Array(ch.length);
    }
    const filtered = this.filteredBuf;
    const len = ch.length;
    for (let i = 0; i < len; i++) {
      const sample = Number.isFinite(ch[i]) ? ch[i] : 0;
      lp += alpha * (sample - lp);
      filtered[i] = lp;
    }
    this.lpState = lp;

    let pos = this.resamplePos;
    while (pos < len) {
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const s0 = idx === 0 ? this.prevSample : filtered[idx - 1];
      const s1 = filtered[idx];
      this._pushSample(s0 + (s1 - s0) * frac);
      pos += this.ratio;
    }
    this.prevSample = filtered[len - 1];
    this.resamplePos = pos - len;
    return true;
  }
}

registerProcessor("spacedive-pcm-capture", SpacedivePcmCaptureProcessor);
