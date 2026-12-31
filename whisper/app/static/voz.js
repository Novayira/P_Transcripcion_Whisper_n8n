// Transcriptor — micrófono cortado en frases para la transcripción en directo (llamadas y grabación de reuniones).
// Un AudioWorklet pasa el micrófono a 16 kHz; aquí se detecta cuándo se habla (por energía, con un umbral que se
// adapta al ruido de fondo) y cada frase, al terminar, se entrega como audio PCM de 16 bits para enviarla al servidor.
'use strict';

const TX_FRAME = 320;            // 20 ms a 16 kHz
const TX_PREROLL = 25;           // 500 ms antes de que se detecte la voz (el principio de la primera palabra)
const TX_END_SILENCE = 35;       // 700 ms de silencio cierran la frase
const TX_MAX = 1000;             // 20 s: una frase más larga se corta
const TX_MIN_VOICE = 15;         // menos de 300 ms de voz es un ruido, no una frase

const TX_WORKLET = `
class Muestreo extends AudioWorkletProcessor {
  constructor() { super(); this.step = sampleRate / 16000; this.next = this.step; this.pos = 0; this.sum = 0; this.n = 0;
    this.out = new Int16Array(${TX_FRAME}); this.o = 0; }
  process(inputs) {
    const x = inputs[0] && inputs[0][0];
    if (!x) return true;
    for (let i = 0; i < x.length; i++) {
      this.sum += x[i]; this.n++; this.pos++;
      if (this.pos >= this.next) {                 // media de las muestras de cada intervalo: filtra y reduce a 16 kHz
        this.next += this.step;
        const v = Math.max(-1, Math.min(1, this.sum / this.n));
        this.sum = 0; this.n = 0;
        this.out[this.o++] = v < 0 ? v * 32768 : v * 32767;
        if (this.o === ${TX_FRAME}) { this.port.postMessage(this.out.buffer, [this.out.buffer]); this.out = new Int16Array(${TX_FRAME}); this.o = 0; }
      }
    }
    if (this.pos > 1e9) { this.pos -= 1e9; this.next -= 1e9; }
    return true;
  }
}
registerProcessor('muestreo-16k', Muestreo);`;

// Empieza a escuchar una pista de micrófono. opts.onPhrase(ArrayBuffer) recibe cada frase; opts.muted() dice si
// está silenciado (entonces no se entrega nada: solo lo dicho justo antes de silenciar). Devuelve { stop() }.
async function phraseCapture(track, opts) {
  if (!track || !window.AudioWorkletNode) throw new Error('Este navegador no puede enviar la voz a la transcripción');
  const cap = { ctx: new AudioContext(), frames: [], preroll: [], active: false, voiced: 0, silence: 0, floor: 0.005, stopped: false, level: 0 };
  const stop = () => {
    if (cap.stopped) return;
    if (cap.active) flush(0);
    cap.stopped = true;
    cap.ctx.close();
  };
  const flush = (trim) => {
    const frames = trim ? cap.frames.slice(0, -trim) : cap.frames;
    const voiced = cap.voiced;
    cap.active = false; cap.frames = []; cap.voiced = 0; cap.silence = 0;
    if (voiced < TX_MIN_VOICE || cap.stopped) return;
    const pcm = new Int16Array(frames.length * TX_FRAME);
    frames.forEach((f, i) => pcm.set(f, i * TX_FRAME));
    opts.onPhrase(pcm.buffer);
  };
  const onFrame = (frame) => {
    if (cap.stopped) return;
    if (opts.muted && opts.muted()) {
      if (cap.active) flush(0);
      cap.preroll = [];
      cap.level = 0;
      return;
    }
    let sum = 0;
    for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
    const rms = Math.sqrt(sum / frame.length) / 32768;
    cap.level = rms;
    const speech = rms > Math.max(0.01, cap.floor * 3);
    // Ruido de fondo: baja enseguida y sube despacio (para no tomar la voz por ruido)
    if (!speech) cap.floor = rms < cap.floor ? cap.floor * 0.9 + rms * 0.1 : cap.floor * 0.995 + rms * 0.005;
    if (!cap.active) {
      cap.preroll.push(frame);
      if (cap.preroll.length > TX_PREROLL) cap.preroll.shift();
      if (speech) { cap.active = true; cap.frames = cap.preroll; cap.preroll = []; cap.voiced = 1; cap.silence = 0; }
      return;
    }
    cap.frames.push(frame);
    if (speech) { cap.voiced++; cap.silence = 0; } else cap.silence++;
    if (cap.silence >= TX_END_SILENCE) flush(TX_END_SILENCE - 10);   // deja 200 ms de silencio al final
    else if (cap.frames.length >= TX_MAX) flush(0);
  };
  try {
    const url = URL.createObjectURL(new Blob([TX_WORKLET], { type: 'application/javascript' }));
    await cap.ctx.audioWorklet.addModule(url);
    URL.revokeObjectURL(url);
    const source = cap.ctx.createMediaStreamSource(new MediaStream([track]));
    const node = new AudioWorkletNode(cap.ctx, 'muestreo-16k');
    const mute = cap.ctx.createGain();
    mute.gain.value = 0;                                       // conectado a la salida para que procese, sin sonar
    source.connect(node).connect(mute).connect(cap.ctx.destination);
    node.port.onmessage = (ev) => onFrame(new Int16Array(ev.data));
    if (cap.ctx.state === 'suspended') await cap.ctx.resume();
  } catch (err) {
    stop();
    throw err;
  }
  return { stop, level: () => cap.level };
}
